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
        self.assertEqual(profile.retract_mm, 0.0)
        self.assertAlmostEqual(
            bead_area(1.0) * profile.filament_flow * profile.sparse_scale(32),
            0.612,
            places=5,
        )


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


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
    feature = ""
    kept = []
    for raw in gcode.splitlines():
        if raw.startswith(";TYPE:"):
            feature = raw.split(":", 1)[1].strip()
            continue
        if feature in ("Outer wall", "Inner wall", "Internal solid infill"):
            head = raw.split(";", 1)[0].strip()
            if head.startswith("G1") and " E" in head:
                kept.append(head)
    return kept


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
        words = [part for part in head.split() if not part.startswith("E")]
        kept.append(" ".join(words))
    return kept


# Outer, inner, and solid lines of the Medium sample at 38df978a, before the
# sparse volume change. Walls and solids must stay on these lines.
WALLS_AT_BELT_START = "d58290d592cd87ac3c18c08bf7966e863f4387c4f611fb5d806f4589bab5b89e"


class SampleSliceTest(unittest.TestCase):
    """Public OrthoCAD sample. Five hardnesses, plain and with an Extra Soft pad."""

    def test_five_hardnesses_plain_and_pad(self):
        from server.chains.apex_light import run_apex_light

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
                self.assertGreater(len(wall_ref), 100)
                self.assertEqual(
                    hashlib.sha256("\n".join(wall_ref).encode()).hexdigest(),
                    WALLS_AT_BELT_START,
                )
                centerlines = _sparse_centerlines(plain[26][0])
                self.assertGreater(len(centerlines), 100)
                self.assertEqual(
                    _layer1_g1(plain[26][0], 5),
                    [
                        "G1 X148.535 Y0.090 F600",
                        "G1 Z1.952 F12720",
                        "G1 X149.535 Y0.090 E0.12410 F600",
                        "G1 X149.535 Y1.528 E0.17844 F600",
                        "G1 X149.092 Y1.597 E0.05572 F600",
                    ],
                )
                self.assertIn("M73 P0 R94", plain[26][0])
                from constants import FILAMENT_AREA

                stated = {14: 0.295, 20: 0.379, 26: 0.471, 32: 0.612, 38: 0.753}
                for percent in PRESETS:
                    text, stats = plain[percent]
                    label = LABELS[percent]
                    self.assertLess(stats["elapsed_s"], 120.0, label)
                    start_y, start_f, first_e = _first_extrude_start(text)
                    self.assertAlmostEqual(start_y, 0.090, places=3, msg=first_e)
                    self.assertEqual(start_f, 600, first_e)
                    self.assertIn("Y0.090", first_e)
                    # The sample's first slice is still the toe cap. The belt bead
                    # is the start of that layer, not an added leader layer.
                    self.assertIn(";Z:1.952", text)
                    self.assertNotIn(";Z:0.651", text)
                    mult = {14: 0.482, 20: 0.619, 26: 0.769, 32: 1.0, 38: 1.231}[percent]
                    self.assertIn("sparse infill fixed 26% gyroid.", text)
                    self.assertIn(f"hardness {mult:.3f} ({percent}% preset).", text)
                    self.assertNotIn("M73 P0 R0", text)
                    self.assertIn("M109 S260", text)
                    self.assertIn("filament_flow_ratio = 0.72", text)
                    self.assertNotIn("\nM562", "\n" + text)
                    self.assertNotIn("\nM567", "\n" + text)
                    self.assertNotIn("G1 E-1.5", text)
                    toe, low, high = _toe_first(text)
                    self.assertTrue(toe, f"{label} toe-first low={low} high={high}")
                    self.assertEqual(_wall_lines(text), wall_ref, label)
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
                    self.assertEqual(_wall_lines(pad_text), wall_ref, f"{label} pad walls")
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


def _with_toe_blade(path: Path) -> None:
    """The public sample plus a closed blade past the toe, on the plantar face.

    The blade is in the STL the slicer reads. The slicer does not build it.
    High raw X is the toe after the toe-first rotation.
    """
    data = bytearray(SAMPLE.read_bytes())
    count = struct.unpack_from("<I", data, 80)[0]
    x0, x1, y0, y1, z0, z1 = 268.0, 290.0, -6.0, 6.0, 0.0, 4.0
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
            self.assertGreater(stats.get("native_leaders") or 0, 0)
            start_y, start_f, first_e = _first_extrude_start(text)
            self.assertAlmostEqual(start_y, 0.090, places=3, msg=first_e)
            self.assertEqual(start_f, 600, first_e)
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


class ApexCoreBytesTest(unittest.TestCase):
    """The ApexCore engine at c71e2446, flag off and fixed-gyroid on, stays byte-identical."""

    BASE = "c71e244680a2e91c217ac88bd2205c7c9a580d1e"

    def test_sample_matches_base_engine(self):
        import importlib.util
        import subprocess

        import native_orthotic
        from server.chains.apex_core import prepare_belt_stl

        source = subprocess.check_output(
            ["git", "show", f"{self.BASE}:experiments/native_slicer_handoff/engine/native_orthotic.py"],
            cwd=REPO,
        ).decode("utf-8")
        # The base file resolves the repo from its own path. The extracted copy
        # is not inside the tree, so point those two lines at the real repo.
        # Sibling modules (constants, extrusion, gyroid) are unchanged at this base.
        engine = REPO / "experiments" / "native_slicer_handoff" / "engine"
        needle = "ENGINE = Path(__file__).resolve().parent\nREPO = ENGINE.parents[2]\n"
        self.assertIn(needle, source)
        source = source.replace(
            needle,
            f"ENGINE = Path({str(engine)!r})\nREPO = Path({str(REPO)!r})\n",
            1,
        )
        path = Path(tempfile.mkdtemp()) / "native_orthotic_c71e2446.py"
        path.write_text(source, encoding="utf-8")
        spec = importlib.util.spec_from_file_location("native_orthotic_c71e2446", path)
        base = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(base)
        placed, _meta = prepare_belt_stl(SAMPLE)
        old_fixed = os.environ.get("VERTEXSLICE_APEXCORE_FIXED_GYROID")
        try:
            for percent, fixed in ((26, None), (26, "1"), (38, "1")):
                if fixed is None:
                    os.environ.pop("VERTEXSLICE_APEXCORE_FIXED_GYROID", None)
                else:
                    os.environ["VERTEXSLICE_APEXCORE_FIXED_GYROID"] = fixed
                current, _report = native_orthotic.slice_stl(placed, density_percent=percent)
                previous, _old_report = base.slice_stl(placed, density_percent=percent)
                self.assertEqual(current, previous, f"percent={percent} fixed={fixed}")
                print(f"ApexCore byte match percent={percent} fixed={fixed} sha256={_sha(current)}", flush=True)
        finally:
            if old_fixed is None:
                os.environ.pop("VERTEXSLICE_APEXCORE_FIXED_GYROID", None)
            else:
                os.environ["VERTEXSLICE_APEXCORE_FIXED_GYROID"] = old_fixed
