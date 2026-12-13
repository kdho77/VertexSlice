"""VERTEXSLICE_APEXLIGHT_NATIVE. Off leaves the Orca chain. On is the fixed gyroid."""
from __future__ import annotations

import hashlib
import math
import os
import struct
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "validation"))
sys.path.insert(0, str(REPO / "experiments" / "native_slicer_handoff" / "engine"))
sys.path.insert(0, str(REPO / "scripts" / "g2b_heelmod"))

SAMPLE = REPO / "validation" / "test_models" / "orthocad_sample_top_insole.stl"
# Soft-zone box used by the ApexCore native regional tests. Model frame, before belt prep.
PAD_BOX = (110.0, -50.0, 2.4, 140.0, 50.0, 6.8)
PRESETS = (14, 20, 26, 32, 38)
LABELS = {14: "Extra Soft", 20: "Soft", 26: "Medium", 32: "Hard", 38: "Extra Hard"}


class FlagTest(unittest.TestCase):
    def _stl(self, work: Path) -> Path:
        stl = work / "raw.stl"
        tri = struct.pack("<12fH", 0, 0, 1, 0, 0, 0, 10, 0, 1, 0, 20, 2, 0)
        stl.write_bytes(b"\0" * 80 + struct.pack("<I", 1) + tri)
        return stl

    def test_default_off(self):
        from server.chains.apex_light import apexlight_native_enabled

        old = os.environ.pop("VERTEXSLICE_APEXLIGHT_NATIVE", None)
        try:
            self.assertFalse(apexlight_native_enabled())
            os.environ["VERTEXSLICE_APEXLIGHT_NATIVE"] = ""
            self.assertFalse(apexlight_native_enabled())
            os.environ["VERTEXSLICE_APEXLIGHT_NATIVE"] = "0"
            self.assertFalse(apexlight_native_enabled())
            os.environ["VERTEXSLICE_APEXLIGHT_NATIVE"] = "1"
            self.assertTrue(apexlight_native_enabled())
        finally:
            if old is None:
                os.environ.pop("VERTEXSLICE_APEXLIGHT_NATIVE", None)
            else:
                os.environ["VERTEXSLICE_APEXLIGHT_NATIVE"] = old

    def test_flag_off_calls_the_orca_chain(self):
        from server.chains.apex_light import run_apex_light

        old = os.environ.pop("VERTEXSLICE_APEXLIGHT_NATIVE", None)
        try:
            with tempfile.TemporaryDirectory() as td:
                work = Path(td)
                stl = self._stl(work)
                seen = []

                def fake_run(cmd, **_kwargs):
                    seen.append(Path(cmd[1]).name)
                    Path(cmd[2]).write_text("; orca stand-in\nG1 X1 Y1 E0.01 F600\n", encoding="utf-8")
                    return mock.Mock(returncode=0, stdout="", stderr="")

                with mock.patch("server.chains.apex_light.subprocess.run", fake_run), mock.patch(
                    "server.chains.apex_light.finalize_apex_light", side_effect=lambda text: text
                ), mock.patch(
                    "server.chains.apex_light_forefoot_fill.fill_forefoot_hollow",
                    side_effect=lambda text: (text, {}),
                ):
                    # fill is imported inside the function. Patch the module attribute it binds.
                    with mock.patch.dict(sys.modules):
                        out, stats = run_apex_light(stl, work_dir=work)
                self.assertEqual(seen, ["h_curaE.py"])
                self.assertNotIn("native", stats)
                self.assertEqual(stats["chain"], "apex_light-pr17q-postedit")
                self.assertIn("orca stand-in", out.read_text(encoding="utf-8"))
        finally:
            if old is None:
                os.environ.pop("VERTEXSLICE_APEXLIGHT_NATIVE", None)
            else:
                os.environ["VERTEXSLICE_APEXLIGHT_NATIVE"] = old

    def test_flag_on_does_not_call_orca(self):
        from server.chains.apex_core import NativeSliceFailed
        from server.chains.apex_light import run_apex_light

        old = os.environ.get("VERTEXSLICE_APEXLIGHT_NATIVE")
        os.environ["VERTEXSLICE_APEXLIGHT_NATIVE"] = "1"
        try:
            with tempfile.TemporaryDirectory() as td:
                work = Path(td)
                stl = self._stl(work)

                def boom(*_args, **_kwargs):
                    raise AssertionError("Orca stage ran with VERTEXSLICE_APEXLIGHT_NATIVE=1")

                with mock.patch("server.chains.apex_light.subprocess.run", boom):
                    with self.assertRaises(NativeSliceFailed):
                        run_apex_light(stl, work_dir=work)
        finally:
            if old is None:
                os.environ.pop("VERTEXSLICE_APEXLIGHT_NATIVE", None)
            else:
                os.environ["VERTEXSLICE_APEXLIGHT_NATIVE"] = old


class TableTest(unittest.TestCase):
    def test_locked_table_and_no_speed_cap(self):
        import native_orthotic
        from extrusion import bead_area

        shown = {14: 0.482, 20: 0.619, 26: 0.769, 32: 1.0, 38: 1.231}
        for percent, expect in shown.items():
            self.assertEqual(native_orthotic.apexlight_hardness_multiplier(percent), expect)
        self.assertEqual(native_orthotic.apexlight_hardness_multiplier(26) / shown[26], 1.0)
        ratios = {percent: shown[percent] / shown[26] for percent in shown}
        self.assertAlmostEqual(ratios[14], 0.482 / 0.769, places=6)
        self.assertAlmostEqual(ratios[38], 1.231 / 0.769, places=6)
        # Absolute plastic, not a fraction of the 1.00 mm bead. 0.753 mm^3/mm
        # at 26 mm/s stays under 35. The 57 mm/s cap is ApexCore's.
        stated = {14: 0.295, 20: 0.379, 26: 0.471, 32: 0.612, 38: 0.753}
        for percent, target in stated.items():
            volume = bead_area(1.0) * 0.72 * native_orthotic.apexlight_sparse_scale(percent, 0.72)
            self.assertAlmostEqual(volume, native_orthotic.APEXLIGHT_REFERENCE_MM3_PER_MM * shown[percent], places=6)
            self.assertLess(abs(volume - target) / target, 0.01, percent)
        self.assertLess(stated[38] * 26.0, 35.0)
        self.assertEqual(native_orthotic.capped_sparse_speed(1.231, 26.0), 26.0)
        self.assertEqual(native_orthotic.capped_sparse_speed(38 / 26, 60.0), 57.0)
        profile = native_orthotic._LightProfile()
        self.assertFalse(profile.cap_sparse)
        self.assertEqual(profile.infill_mm_s, 26.0)
        self.assertEqual(profile.temp_c, 260)
        self.assertEqual(profile.filament_flow, 0.72)
        self.assertEqual(profile.outer_mm_s, 26.0)
        self.assertEqual(profile.belt_mm_s, 20.0)
        self.assertEqual(profile.retract_mm, 1.5)
        self.assertAlmostEqual(
            bead_area(1.0) * profile.filament_flow * profile.sparse_scale(32),
            0.612,
            places=5,
        )


def _near_segment(x: float, y: float, segments, tol: float) -> bool:
    """True when (x, y) is within tol of a planner segment."""
    for (ax, ay), (bx, by) in segments:
        abx, aby = bx - ax, by - ay
        ab2 = abx * abx + aby * aby
        if ab2 <= 1e-18:
            dist = math.hypot(x - ax, y - ay)
        else:
            blend = max(0.0, min(1.0, ((x - ax) * abx + (y - ay) * aby) / ab2))
            dist = math.hypot(x - (ax + blend * abx), y - (ay + blend * aby))
        if dist <= tol:
            return True
    return False


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _extrusion_moves(text: str) -> str:
    """Positive-E G1 lines that also move X or Y. Travels and retracts are omitted."""
    lines = []
    for raw in text.splitlines():
        body = raw.split(";", 1)[0].strip()
        if not body.startswith("G1"):
            continue
        xy = False
        e_word = None
        for word in body.split():
            if word[:1] in "XY":
                xy = True
            elif word[:1] == "E":
                e_word = word
        if not xy or e_word is None:
            continue
        try:
            if float(e_word[1:]) > 0:
                lines.append(body)
        except ValueError:
            continue
    return "\n".join(lines) + "\n"


def _layer1_g1(gcode: str, count: int) -> list[str]:
    """The first `count` G1 lines after the first ;Z: marker."""
    seen = False
    lines = []
    for raw in gcode.splitlines():
        if raw.startswith(";Z:"):
            seen = True
            continue
        if not seen:
            continue
        head = raw.split(";", 1)[0].strip()
        if head.startswith("G1"):
            lines.append(head)
            if len(lines) >= count:
                break
    return lines


def _first_extrude(gcode: str) -> str:
    y, _feed, head = _first_extrude_start(gcode)
    return head if y is not None else ""


def _first_extrude_start(gcode: str) -> tuple[float | None, int | None, str]:
    """Y and feed at the first positive-E move. Y is the nozzle position then.

    The F word may follow E on the same line. That line's F is the move's feed.
    """
    y = None
    feed = None
    for line in gcode.splitlines():
        head = line.split(";", 1)[0].strip()
        if not head.startswith("G1"):
            continue
        line_y = None
        line_f = None
        line_e = None
        for word in head.split():
            if len(word) < 2 or word[0] not in "YFE":
                continue
            value = float(word[1:])
            if word[0] == "Y":
                line_y = value
            elif word[0] == "F":
                line_f = int(value)
            elif word[0] == "E":
                line_e = value
        if line_y is not None:
            y = line_y
        if line_f is not None:
            feed = line_f
        if line_e is not None and line_e > 0:
            return y, feed, head
    return None, None, ""


def _toe_first(gcode: str) -> tuple[bool, float | None, float | None]:
    layers = []
    layer_z = None
    ys: list[float] = []

    def flush() -> None:
        if layer_z is not None:
            layers.append((layer_z, list(ys)))

    for raw in gcode.splitlines():
        if raw.startswith(";Z:"):
            flush()
            layer_z = float(raw.split(":", 1)[1])
            ys = []
            continue
        if layer_z is None:
            continue
        head = raw.split(";", 1)[0].strip()
        if not head.startswith("G1") or " E" not in head:
            continue
        for part in head.split()[1:]:
            if part.startswith("Y") and len(part) > 1:
                ys.append(float(part[1:]))
    flush()
    if not layers:
        return False, None, None
    z0 = min(item[0] for item in layers)
    z1 = max(item[0] for item in layers)
    span = max(z1 - z0, 1e-6)
    low: list[float] = []
    high: list[float] = []
    for item_z, item_ys in layers:
        if item_z <= z0 + 0.15 * span:
            low.extend(item_ys)
        elif item_z >= z1 - 0.15 * span:
            high.extend(item_ys)
    if not low or not high:
        return False, None, None
    height_low = max(low)
    height_high = max(high)
    return height_low + 2.0 < height_high, height_low, height_high


def _wall_lines(gcode: str) -> list[str]:
    return [line for _feature, line in _tagged_wall_lines(gcode)]


def _tagged_wall_lines(gcode: str) -> list[tuple[str, str]]:
    feature = ""
    kept = []
    for raw in gcode.splitlines():
        if raw.startswith(";TYPE:"):
            feature = raw.split(":", 1)[1].strip()
            continue
        if feature in ("Outer wall", "Inner wall", "Internal solid infill"):
            head = raw.split(";", 1)[0].strip()
            if head.startswith("G1") and " E" in head and (" X" in head or " Y" in head):
                kept.append((feature, head))
    return kept


def _without_e(line: str) -> str:
    return " ".join(part for part in line.split() if not part.startswith("E"))


def _assert_wall_flow(test, text: str, percent: int, soft_tagged: list[tuple[str, str]], label: str) -> None:
    """X/Y/F and solid infill stay on the Extra Soft path. Outer and inner E scale."""
    import native_orthotic

    tagged = _tagged_wall_lines(text)
    test.assertEqual([_without_e(line) for _feature, line in tagged], [_without_e(line) for _feature, line in soft_tagged], label)
    for (feature, line), (soft_feature, soft_line) in zip(tagged, soft_tagged):
        test.assertEqual(feature, soft_feature, label)
        if feature == "Internal solid infill":
            test.assertEqual(line, soft_line, label)
            continue
        old_e = next(float(part[1:]) for part in soft_line.split() if part.startswith("E"))
        new_e = next(float(part[1:]) for part in line.split() if part.startswith("E"))
        if old_e <= 0:
            test.assertEqual(new_e, old_e, label)
            continue
        scale = native_orthotic.apexlight_wall_flow(percent, inner=feature == "Inner wall")
        test.assertAlmostEqual(new_e, round(old_e * scale + 1e-12, 5), delta=0.00002, msg=label)


def _sparse_segments(gcode: str) -> list[tuple[float, float]]:
    """Sparse moves as (path mm, filament mm per path mm)."""
    feature = ""
    x = y = None
    segments = []
    for raw in gcode.splitlines():
        if raw.startswith(";TYPE:"):
            feature = raw.split(":", 1)[1].strip()
            continue
        head = raw.split(";", 1)[0].strip()
        if not head.startswith("G1"):
            continue
        words = {}
        for part in head.split()[1:]:
            if len(part) > 1 and part[0] in "XYE":
                try:
                    words[part[0]] = float(part[1:])
                except ValueError:
                    pass
        nx = words.get("X", x)
        ny = words.get("Y", y)
        if feature == "Sparse infill" and "E" in words and x is not None and nx is not None and ny is not None:
            dist = math.hypot(nx - x, ny - y)
            if dist > 0.05:
                segments.append((dist, words["E"] / dist))
        if nx is not None:
            x, y = nx, ny
    return segments


def _length_weighted_median(segments: list[tuple[float, float]]) -> float:
    ordered = sorted(segments, key=lambda item: item[1])
    half = sum(dist for dist, _rate in ordered) / 2.0
    walked = 0.0
    for dist, rate in ordered:
        walked += dist
        if walked >= half:
            return rate
    return ordered[-1][1]


def _interior_rate(gcode: str, percent: int) -> float:
    """Filament mm per path mm on the sparse field.

    The wall-bond band is about a tenth of the sparse length and sits at the
    native bead. The length-weighted median is the field. ``percent`` is unused;
    the five presets share this measurement.
    """
    del percent
    return _length_weighted_median(_sparse_segments(gcode))


def _first_layer_extrusion(gcode: str) -> tuple[set[int], list[float], list[str]]:
    """Positive-E moves on the first printed layer: feeds, destination Y, lines."""
    seen = False
    feeds: set[int] = set()
    ys: list[float] = []
    lines: list[str] = []
    x = y = None
    modal_f = None
    for raw in gcode.splitlines():
        if raw.startswith(";Z:"):
            if seen:
                break
            seen = True
        head = raw.split(";", 1)[0].strip()
        if not head.startswith("G1"):
            continue
        nx, ny, ne, nf = x, y, None, None
        has_xy = False
        for word in head.split():
            if len(word) < 2:
                continue
            if word[0] == "X":
                nx = float(word[1:])
                has_xy = True
            elif word[0] == "Y":
                ny = float(word[1:])
                has_xy = True
            elif word[0] == "E":
                ne = float(word[1:])
            elif word[0] == "F":
                nf = int(float(word[1:]))
        if nf is not None:
            modal_f = nf
        if not seen:
            if nx is not None:
                x, y = nx, ny
            continue
        # An unretract is E-only. It keeps the nozzle where it is and is not an extrusion.
        if ne is not None and ne > 0 and has_xy:
            feeds.add(nf if nf is not None else modal_f)
            ys.append(ny)
            lines.append(head)
        if nx is not None:
            x, y = nx, ny
    return feeds, ys, lines


def _wall_lines_excluding(gcode: str, skip_z: set[str]) -> list[str]:
    """Outer, inner, and solid extrusion lines on every layer except ``skip_z``."""
    feature = ""
    z = None
    kept = []
    for raw in gcode.splitlines():
        if raw.startswith(";Z:"):
            z = raw.split(":", 1)[1]
            continue
        if z is None or z in skip_z:
            continue
        if raw.startswith(";TYPE:"):
            feature = raw.split(":", 1)[1].strip()
            continue
        if feature in ("Outer wall", "Inner wall", "Internal solid infill"):
            head = raw.split(";", 1)[0].strip()
            if head.startswith("G1") and " E" in head and (" X" in head or " Y" in head):
                kept.append(head)
    return kept


def _sparse_centerlines(gcode: str) -> list[str]:
    """Sparse G1 lines with the E word removed. Spacing and speed, not volume."""
    feature = ""
    kept = []
    for raw in gcode.splitlines():
        if raw.startswith(";TYPE:"):
            feature = raw.split(":", 1)[1].strip()
            continue
        if feature != "Sparse infill":
            continue
        head = raw.split(";", 1)[0].strip()
        if not head.startswith("G1"):
            continue
        parts = head.split()
        e_word = next((part for part in parts if part.startswith("E")), None)
        if e_word is None or not any(part[:1] in "XY" for part in parts):
            continue
        try:
            if float(e_word[1:]) <= 0:
                continue
        except ValueError:
            continue
        words = [part for part in parts if not part.startswith("E")]
        kept.append(" ".join(words))
    return kept


class SampleSliceTest(unittest.TestCase):
    """Public OrthoCAD sample. Five hardnesses, plain and with an Extra Soft pad."""

    def test_five_hardnesses_plain_and_pad(self):
        from server.chains.apex_light import run_apex_light
        from check_travel_wall_crossings import apply_production_flags

        apply_production_flags()
        old = os.environ.get("VERTEXSLICE_APEXLIGHT_NATIVE")
        os.environ["VERTEXSLICE_APEXLIGHT_NATIVE"] = "1"
        artifact = os.environ.get("APEXLIGHT_ARTIFACT_DIR", "")
        rows = []
        try:
            from meshio import read_stl
            from tests.test_apexcore_native import _write_soft_pad_3mf

            tris = [tuple(map(tuple, tri)) for tri in read_stl(SAMPLE)]
            with tempfile.TemporaryDirectory() as td:
                work = Path(td)
                plain = {}
                padded = {}
                for percent in PRESETS:
                    out, stats = run_apex_light(
                        SAMPLE,
                        work_dir=work / f"plain-{percent}",
                        process_overrides={"sparse_infill_density": str(percent)},
                    )
                    text = out.read_text(encoding="utf-8")
                    plain[percent] = (text, stats)
                    src = work / f"pad-{percent}.3mf"
                    _write_soft_pad_3mf(src, tris, PAD_BOX, density="14%")
                    pout, pstats = run_apex_light(
                        src,
                        work_dir=work / f"pad-{percent}",
                        process_overrides={"sparse_infill_density": str(percent)},
                    )
                    padded[percent] = (pout.read_text(encoding="utf-8"), pstats)
                medium_interior = _interior_rate(plain[26][0], 26)
                wall_ref = _wall_lines(plain[26][0])
                soft_walls = _tagged_wall_lines(plain[14][0])
                self.assertGreater(len(wall_ref), 100)
                self.assertGreater(len(soft_walls), 100)
                centerlines = _sparse_centerlines(plain[26][0])
                self.assertGreater(len(centerlines), 100)
                # Z 1.952 is the toe tip. Its section stays above the belt, so it
                # is not printed. The first emitted layer is the next slice,
                # which does meet the belt. The seam is the midpoint of that
                # belt span.
                layer1 = _layer1_g1(plain[26][0], 12)
                self.assertGreaterEqual(len(layer1), 3)
                self.assertIn("Y0.090", layer1[0])
                self.assertIn("F600", layer1[0])
                self.assertNotIn(" E", layer1[0])
                self.assertTrue(layer1[1].startswith("G1 Z"))
                first_feeds, first_ys, first_lines = _first_layer_extrusion(plain[26][0])
                self.assertEqual(first_feeds, {600})
                self.assertAlmostEqual(first_ys[0], 0.090, places=3)
                self.assertIn("Y0.090", first_lines[0])
                self.assertIn("F600", first_lines[0])
                belt_x = []
                seen_z = False
                nozzle_x = nozzle_y = None
                for raw in plain[26][0].splitlines():
                    if raw.startswith(";Z:"):
                        if seen_z:
                            break
                        seen_z = True
                        continue
                    if not seen_z:
                        continue
                    head = raw.split(";", 1)[0].strip()
                    if not head.startswith("G1"):
                        continue
                    line_x = line_y = None
                    for word in head.split()[1:]:
                        if len(word) < 2:
                            continue
                        if word[0] == "X":
                            line_x = float(word[1:])
                        elif word[0] == "Y":
                            line_y = float(word[1:])
                    if line_x is not None:
                        nozzle_x = line_x
                    if line_y is not None:
                        nozzle_y = line_y
                    if nozzle_x is not None and nozzle_y is not None and abs(nozzle_y - 0.090) <= 0.001:
                        belt_x.append(nozzle_x)
                self.assertGreaterEqual(len(belt_x), 2)
                seam_x = belt_x[0]
                mid_x = (min(belt_x) + max(belt_x)) * 0.5
                self.assertAlmostEqual(seam_x, mid_x, delta=0.6)
                self.assertGreater(seam_x - min(belt_x), 1.0)
                self.assertNotIn("G1 X149.535 Y0.090 E0.12410 F600", plain[26][0])
                self.assertNotIn("G1 X149.535 Y1.528 E0.17844 F600", plain[26][0])
                self.assertRegex(plain[26][0], r"M73 P0 R[1-9]")
                import native_orthotic
                from server.chains.apex_core import prepare_belt_stl

                placed, _meta = prepare_belt_stl(SAMPLE)
                sections = native_orthotic.sections_of(native_orthotic.read_stl(placed), 0.0)
                skip = native_orthotic._leading_off_belt(sections)
                self.assertGreater(skip, 0)
                self.assertGreater(float(sections[0]["polys"][0].bounds[1]), 0.11)
                skipped_z = {f"{section['c']:.3f}" for section in sections[:skip]}
                first_z = f"{sections[skip]['c']:.3f}"
                self.assertEqual(first_z, "2.602")
                # Coast, the centered seam, and gyroid chaining change wall and
                # sparse lines versus the a3ee5463 engine. Later layers still
                # have to be present: the off-belt tip is the only skip.
                kept_walls = _wall_lines_excluding(plain[26][0], skipped_z | {first_z})
                self.assertGreater(len(kept_walls), 100)
                self.assertTrue(skipped_z.isdisjoint(
                    raw.split(":", 1)[1] for raw in plain[26][0].splitlines() if raw.startswith(";Z:")
                ))
                from constants import FILAMENT_AREA

                stated = {14: 0.295, 20: 0.379, 26: 0.471, 32: 0.612, 38: 0.753}
                for percent in PRESETS:
                    text, stats = plain[percent]
                    label = LABELS[percent]
                    self.assertLess(stats["elapsed_s"], 120.0, label)
                    self.assertEqual(stats["chain"], "native ApexLight")
                    start_y, start_f, first_e = _first_extrude_start(text)
                    self.assertAlmostEqual(start_y, 0.090, places=3, msg=first_e)
                    self.assertEqual(start_f, 600, first_e)
                    self.assertIn("Y0.090", first_e)
                    feeds, ys, _lines = _first_layer_extrusion(text)
                    self.assertEqual(feeds, {600}, label)
                    self.assertAlmostEqual(ys[0], 0.090, places=3)
                    # The floating toe tip is not a printed layer. The first
                    # slice that meets the belt is.
                    self.assertNotIn(";Z:1.952", text)
                    self.assertIn(";Z:2.602", text)
                    self.assertNotIn(";Z:0.651", text)
                    mult = {14: 0.482, 20: 0.619, 26: 0.769, 32: 1.0, 38: 1.231}[percent]
                    self.assertIn("sparse infill fixed 26% gyroid.", text)
                    self.assertIn(f"hardness {mult:.3f} ({percent}% preset).", text)
                    self.assertNotIn("M73 P0 R0", text)
                    self.assertIn("M109 S260", text)
                    self.assertIn("filament_flow_ratio = 0.72", text)
                    self.assertNotIn("\nM562", "\n" + text)
                    self.assertNotIn("\nM567", "\n" + text)
                    # This sample is one island. Foaming filament does not pump
                    # a retract on travels that stay inside it, including the
                    # layer change back onto the next outer wall.
                    self.assertEqual(text.count("G1 E-1.5 F1800"), 0, label)
                    self.assertEqual(text.count("G1 E1.50 F1800"), 0, label)
                    self.assertEqual(text.count("G1 E-0.5 F1800"), 0, label)
                    self.assertEqual(text.count("G1 E0.50 F1800"), 0, label)
                    toe, low, high = _toe_first(text)
                    self.assertTrue(toe, f"{label} toe-first low={low} high={high}")
                    _assert_wall_flow(self, text, percent, soft_walls, label)
                    self.assertEqual(_sparse_centerlines(text), centerlines, label)
                    interior = _interior_rate(text, percent)
                    mm3 = interior * FILAMENT_AREA
                    self.assertLess(
                        abs(mm3 - stated[percent]) / stated[percent],
                        0.01,
                        f"{label} {mm3:.4f} mm^3/mm vs {stated[percent]}",
                    )
                    ratio = interior / medium_interior
                    expect = {14: 0.482, 20: 0.619, 26: 0.769, 32: 1.0, 38: 1.231}[percent] / 0.769
                    self.assertAlmostEqual(ratio, expect, delta=0.02, msg=f"{label} ratio {ratio} vs {expect}")
                    pad_text, pad_stats = padded[percent]
                    self.assertEqual(_wall_lines(pad_text), _wall_lines(text), f"{label} pad walls")
                    self.assertLess(pad_stats["elapsed_s"], 120.0, label)
                    self.assertEqual(pad_stats.get("native_leaders"), stats.get("native_leaders"))
                    digest = _sha(text)
                    pad_digest = _sha(pad_text)
                    row = (
                        f"{label} {percent}% sha256={digest} time={stats['elapsed_s']}s "
                        f"g={stats.get('filament_g')} mm3_per_mm={mm3:.4f} first={_first_extrude(text)} "
                        f"toe={low:.2f}->{high:.2f} ratio_vs_medium={ratio:.4f} "
                        f"pad_sha256={pad_digest} pad_time={pad_stats['elapsed_s']}s pad_g={pad_stats.get('filament_g')}"
                    )
                    print(row, flush=True)
                    if percent == 26:
                        print("LAYER1_G1", flush=True)
                        for line in _layer1_g1(text, 5):
                            print(line, flush=True)
                    rows.append(row)
                    if artifact:
                        dest = Path(artifact)
                        dest.mkdir(parents=True, exist_ok=True)
                        (dest / f"apexlight_{percent}_plain.gcode").write_text(text, encoding="utf-8")
                        (dest / f"apexlight_{percent}_pad14.gcode").write_text(pad_text, encoding="utf-8")
                if artifact:
                    (Path(artifact) / "summary.txt").write_text("\n".join(rows) + "\n", encoding="utf-8")
        finally:
            if old is None:
                os.environ.pop("VERTEXSLICE_APEXLIGHT_NATIVE", None)
            else:
                os.environ["VERTEXSLICE_APEXLIGHT_NATIVE"] = old


def _with_toe_blade(path: Path, z0: float = 0.0, z1: float = 4.0) -> None:
    """The public sample plus a closed blade past the toe.

    The blade is in the STL the slicer reads. The slicer does not build it.
    High raw X is the toe after the toe-first rotation. ``z0`` of 0 sits on
    the plantar face. A ``z0`` above that leaves the tip off the belt.
    """
    data = bytearray(SAMPLE.read_bytes())
    count = struct.unpack_from("<I", data, 80)[0]
    x0, x1, y0, y1 = 268.0, 290.0, -6.0, 6.0
    corners = {
        "z0": [((x0, y0, z0), (x1, y0, z0), (x1, y1, z0)), ((x0, y0, z0), (x1, y1, z0), (x0, y1, z0))],
        "z1": [((x0, y0, z1), (x1, y1, z1), (x1, y0, z1)), ((x0, y0, z1), (x0, y1, z1), (x1, y1, z1))],
        "y0": [((x0, y0, z0), (x0, y0, z1), (x1, y0, z1)), ((x0, y0, z0), (x1, y0, z1), (x1, y0, z0))],
        "y1": [((x0, y1, z0), (x1, y1, z0), (x1, y1, z1)), ((x0, y1, z0), (x1, y1, z1), (x0, y1, z1))],
        "x0": [((x0, y0, z0), (x0, y1, z0), (x0, y1, z1)), ((x0, y0, z0), (x0, y1, z1), (x0, y0, z1))],
        "x1": [((x1, y0, z0), (x1, y0, z1), (x1, y1, z1)), ((x1, y0, z0), (x1, y1, z1), (x1, y1, z0))],
    }
    extra = b""
    added = 0
    for pair in corners.values():
        for tri in pair:
            flat = [0.0, 0.0, 1.0]
            for vert in tri:
                flat.extend(vert)
            extra += struct.pack("<12fH", *flat, 0)
            added += 1
    blob = bytearray(data[:84]) + data[84:] + extra
    struct.pack_into("<I", blob, 80, count + added)
    path.write_bytes(blob)


class RoundBladeStartTest(unittest.TestCase):
    """Round sample grind with a CAD blade on the toe. First extrusion is on the belt."""

    def test_blade_is_sliced_and_starts_on_the_belt(self):
        from server.chains.apex_light import run_apex_light

        from check_travel_wall_crossings import apply_production_flags

        apply_production_flags()
        old = os.environ.get("VERTEXSLICE_APEXLIGHT_NATIVE")
        os.environ["VERTEXSLICE_APEXLIGHT_NATIVE"] = "1"
        try:
            with tempfile.TemporaryDirectory() as td:
                work = Path(td)
                src = work / "round_blade.stl"
                _with_toe_blade(src)
                out, stats = run_apex_light(
                    src,
                    work_dir=work / "out",
                    process_overrides={"sparse_infill_density": "26%"},
                )
                text = out.read_text(encoding="utf-8")
            self.assertLess(stats["elapsed_s"], 120.0)
            self.assertEqual(stats["chain"], "native ApexLight")
            self.assertGreater(stats.get("native_leaders") or 0, 0)
            start_y, start_f, first_e = _first_extrude_start(text)
            self.assertAlmostEqual(start_y, 0.090, places=3, msg=first_e)
            self.assertEqual(start_f, 600, first_e)
            feeds, ys, _lines = _first_layer_extrusion(text)
            self.assertEqual(feeds, {600})
            self.assertTrue(ys)
            self.assertLessEqual(max(ys), 0.11)
            self.assertIn(";Z:0.651", text)
            self.assertIn("sparse infill fixed 26% gyroid.", text)
            self.assertIn("hardness 0.769 (26% preset).", text)
            self.assertNotIn("M73 P0 R0", text)
            self.assertNotIn("\nM562", "\n" + text)
            self.assertNotIn("\nM567", "\n" + text)
            toe, low, high = _toe_first(text)
            self.assertTrue(toe, f"toe-first low={low} high={high}")
            print(
                f"round blade sha256={_sha(text)} time={stats['elapsed_s']}s "
                f"g={stats.get('filament_g')} leaders={stats.get('native_leaders')} "
                f"first={first_e}",
                flush=True,
            )
        finally:
            if old is None:
                os.environ.pop("VERTEXSLICE_APEXLIGHT_NATIVE", None)
            else:
                os.environ["VERTEXSLICE_APEXLIGHT_NATIVE"] = old

    def test_floating_toe_is_skipped_until_the_belt(self):
        """A CAD toe tip whose first slices miss the belt is not printed.

        The blade is raised off the plantar face, so the leading sections
        float. The first printed layer is the first section that meets the
        belt, started at Y 0.090 and run at F600. Extrusion stays on the
        points the section already had.
        """
        from server.chains.apex_light import run_apex_light

        from check_travel_wall_crossings import apply_production_flags

        apply_production_flags()
        old = os.environ.get("VERTEXSLICE_APEXLIGHT_NATIVE")
        os.environ["VERTEXSLICE_APEXLIGHT_NATIVE"] = "1"
        try:
            with tempfile.TemporaryDirectory() as td:
                work = Path(td)
                src = work / "floating_toe.stl"
                _with_toe_blade(src, z0=1.6, z1=4.0)
                out, stats = run_apex_light(
                    src,
                    work_dir=work / "out",
                    process_overrides={"sparse_infill_density": "26%"},
                )
                text = out.read_text(encoding="utf-8")
                self._assert_on_the_section(text, src)
            self.assertLess(stats["elapsed_s"], 120.0)
            self.assertEqual(stats["chain"], "native ApexLight")
            start_y, start_f, first_e = _first_extrude_start(text)
            self.assertAlmostEqual(start_y, 0.090, places=3, msg=first_e)
            self.assertEqual(start_f, 600, first_e)
            feeds, ys, lines = _first_layer_extrusion(text)
            self.assertEqual(feeds, {600})
            self.assertAlmostEqual(ys[0], 0.090, places=3)
            self.assertNotIn("\nM562", "\n" + text)
            self.assertNotIn("\nM567", "\n" + text)
            print(
                f"floating toe sha256={_sha(text)} time={stats['elapsed_s']}s "
                f"first={first_e} layer_lines={len(lines)}",
                flush=True,
            )
        finally:
            if old is None:
                os.environ.pop("VERTEXSLICE_APEXLIGHT_NATIVE", None)
            else:
                os.environ["VERTEXSLICE_APEXLIGHT_NATIVE"] = old

    def _assert_on_the_section(self, gcode: str, stl: Path) -> None:
        import native_orthotic
        from server.chains.apex_core import prepare_belt_stl

        placed, _meta = prepare_belt_stl(stl)
        sections = native_orthotic.sections_of(native_orthotic.read_stl(placed), 0.0)
        skip = native_orthotic._leading_off_belt(sections)
        self.assertGreater(skip, 0)
        self.assertGreater(float(sections[0]["polys"][0].bounds[1]), 0.11)
        first = sections[skip]
        plan = native_orthotic._plan_layer(
            first,
            bottom_shell=skip < native_orthotic.BOTTOM_SHELL_LAYERS,
            density_percent=26,
            modifiers=[],
            material_profile=native_orthotic._LightProfile(),
        )
        native_orthotic._seat_first_wall_on_belt(plan)
        def q(value) -> float:
            return float(f"{float(value):.3f}")

        segments = []
        for _feature, pts, _width, _speed in plan["walls"]:
            printed = [(q(point[0]), q(point[1])) for point in pts]
            segments.extend(zip(printed, printed[1:]))
        for pts in plan["infill"]:
            printed = [(q(point[0]), q(point[1])) for point in pts]
            segments.extend(zip(printed, printed[1:]))
        _feeds, _ys, lines = _first_layer_extrusion(gcode)
        self.assertGreater(len(lines), 0)
        for line in lines:
            x = y = None
            for word in line.split():
                if word.startswith("X"):
                    x = float(word[1:])
                elif word.startswith("Y"):
                    y = float(word[1:])
            # Wall simplify may replace a vertex with a point on the chord.
            # That point stays within the 0.025 mm deviation of the planner path.
            self.assertTrue(_near_segment(x, y, segments, 0.03), line)
        zs = [raw.split(":", 1)[1] for raw in gcode.splitlines() if raw.startswith(";Z:")]
        skipped = {f"{section['c']:.3f}" for section in sections[:skip]}
        self.assertTrue(skipped.isdisjoint(zs))
        self.assertEqual(zs[0], f"{first['c']:.3f}")


class ApexCoreBytesTest(unittest.TestCase):
    """Fixed gyroid on and off keep the same ApexCore extrusion bytes.

    Coast, the centered belt seam, and gyroid chaining are always on, so the
    bytes are not the a3ee5463 engine. The fixed-gyroid flag still must not
    move them.
    """

    def test_fixed_gyroid_flag_does_not_move_extrusion(self):
        import native_orthotic
        from server.chains.apex_core import prepare_belt_stl
        from check_travel_wall_crossings import apply_production_flags

        apply_production_flags()
        placed, _meta = prepare_belt_stl(SAMPLE)
        gyroid_names = ("VERTEXSLICE_APEXCORE_FIXED_GYROID", "VERTEXSLICE_FIXED_GYROID")
        saved = {name: os.environ.get(name) for name in gyroid_names}
        moves = {}
        try:
            for percent, fixed in ((26, None), (26, "1"), (38, "1")):
                if fixed is None:
                    for name in gyroid_names:
                        os.environ.pop(name, None)
                else:
                    for name in gyroid_names:
                        os.environ[name] = fixed
                current, report = native_orthotic.slice_stl(placed, density_percent=percent)
                self.assertTrue(report["ok"], f"percent={percent} fixed={fixed}")
                moves[(percent, fixed)] = _extrusion_moves(current)
                print(f"ApexCore extrusion percent={percent} fixed={fixed} sha256={_sha(current)}", flush=True)
            self.assertEqual(moves[(26, None)], moves[(26, "1")])
            self.assertNotEqual(moves[(38, "1")], moves[(26, "1")])
        finally:
            for name, value in saved.items():
                if value is None:
                    os.environ.pop(name, None)
                else:
                    os.environ[name] = value
