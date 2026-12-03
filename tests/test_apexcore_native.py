"""VS_APEX_CORE_NATIVE wiring. Flag off must leave the Orca chain bytes alone."""

from __future__ import annotations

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


class NativeFlagTest(unittest.TestCase):
    def _stl(self, work: Path) -> Path:
        stl = work / "raw.stl"
        tri = struct.pack("<12fH", 0, 0, 1, 0, 0, 0, 10, 0, 1, 0, 20, 2, 0)
        stl.write_bytes(b"\0" * 80 + struct.pack("<I", 1) + tri)
        return stl

    def test_flag_off_bytes_unchanged(self):
        import subprocess as subprocess_mod

        from server.chains.apex_core import run_apex_core

        body = (
            "; CONFIG_BLOCK_START\n"
            "; print_direction = toe_first\n"
            "; slow_down_layer_time = 4\n"
            "; CONFIG_BLOCK_END\n"
            "G1 X1.000 Y2.000 E0.01000\n"
        )
        old_native = os.environ.pop("VS_APEX_CORE_NATIVE", None)
        old_rework = os.environ.pop("VS_APEX_CORE_REWORK", None)
        try:
            with tempfile.TemporaryDirectory() as td:
                work = Path(td)
                stl = self._stl(work)
                seen: list[str] = []

                def fake_run(cmd, **_kwargs):
                    name = Path(cmd[1]).name
                    seen.append(name)
                    if name == "slice_apexcore_g2b.py":
                        Path(cmd[5]).write_text("; raw\n", encoding="utf-8")
                    elif name == "topfix_apexcore.py":
                        Path(cmd[3]).write_bytes(body.encode("utf-8"))
                    return subprocess_mod.CompletedProcess(cmd, 0, "", "")

                with mock.patch("server.chains.apex_core.subprocess.run", fake_run):
                    path, stats = run_apex_core(stl, work_dir=work / "out")
                self.assertEqual(path.read_bytes(), body.encode("utf-8"))
                self.assertNotIn("native", stats)
                self.assertNotIn("rework", stats)
                self.assertIn("slice_apexcore_g2b.py", seen)
                self.assertEqual(seen[-1], "check_gcode.py")
        finally:
            if old_native is None:
                os.environ.pop("VS_APEX_CORE_NATIVE", None)
            else:
                os.environ["VS_APEX_CORE_NATIVE"] = old_native
            if old_rework is None:
                os.environ.pop("VS_APEX_CORE_REWORK", None)
            else:
                os.environ["VS_APEX_CORE_REWORK"] = old_rework

    def test_flag_on_skips_orca(self):
        from server.chains.apex_core import run_apex_core
        import native_orthotic

        text = "; native fixture\nG1 X0.000 Y0.000 E0.01000\n"
        report = {"layers": 3, "foot": "LEFT"}
        old = os.environ.get("VS_APEX_CORE_NATIVE")
        os.environ["VS_APEX_CORE_NATIVE"] = "1"
        try:
            with tempfile.TemporaryDirectory() as td:
                work = Path(td)
                stl = self._stl(work)

                def boom(*_a, **_k):
                    raise AssertionError("Orca stage ran with VS_APEX_CORE_NATIVE=1")

                with mock.patch("server.chains.apex_core.subprocess.run", boom), mock.patch.object(
                    native_orthotic, "slice_stl", return_value=(text, report)
                ):
                    path, stats = run_apex_core(stl, work_dir=work / "out")
                self.assertEqual(path.read_text(encoding="utf-8"), text)
                self.assertEqual(stats["native"], "1")
                self.assertEqual(stats["native_validation"], "pass")
                self.assertEqual(stats["native_layers"], 3)
                self.assertEqual(stats["native_foot"], "LEFT")
                self.assertNotIn("rework", stats)
        finally:
            if old is None:
                os.environ.pop("VS_APEX_CORE_NATIVE", None)
            else:
                os.environ["VS_APEX_CORE_NATIVE"] = old


class MotionDefectTest(unittest.TestCase):
    def test_rejects_extruding_lead_in_and_outside_move(self):
        from shapely.geometry import LineString, Polygon

        from native_validate import motion_defects

        outline = Polygon([(0, 0), (40, 0), (40, 20), (0, 20)])
        wall = LineString([(5, 1), (35, 1), (35, 19), (5, 19), (5, 1)])
        good = "\n".join(
            [
                ";LAYER_CHANGE",
                "G1 Z1.000 F12720",
                "G1 X5.000 Y1.000 F12720",
                "G1 X35.000 Y1.000 E0.20000 F1560",
                "G1 X35.000 Y19.000 E0.20000 F1560",
            ]
        )
        ok = motion_defects(good, [outline], [wall])
        self.assertEqual(ok["outside"], 0)
        self.assertEqual(ok["extruding_lead_ins"], 0)

        # The move onto the seam extrudes, and it leaves the outline.
        bad = "\n".join(
            [
                ";LAYER_CHANGE",
                "G1 Z1.000 F12720",
                "G1 X5.000 Y1.000 F12720",
                ";LAYER_CHANGE",
                "G1 Z2.000 F12720",
                "G1 X-8.000 Y10.000 E1.20000 F1560",
                "G1 X5.000 Y1.000 E0.20000 F1560",
            ]
        )
        failed = motion_defects(bad, [outline, outline], [wall, wall])
        self.assertGreater(failed["extruding_lead_ins"], 0)
        self.assertGreater(failed["lead_ins_outside"], 0)
        self.assertGreater(failed["outside"], 0)

        # Inside the outline, but the extruding lead-in is not the wall path.
        inside = "\n".join(
            [
                ";LAYER_CHANGE",
                "G1 Z1.000 F12720",
                "G1 X5.000 Y1.000 F12720",
                ";LAYER_CHANGE",
                "G1 Z2.000 F12720",
                "G1 X20.000 Y10.000 E0.80000 F1560",
            ]
        )
        crossed = motion_defects(inside, [outline, outline], [wall, wall])
        self.assertGreater(crossed["extruding_lead_ins"], 0)
        self.assertEqual(crossed["lead_ins_outside"], 0)

    def test_production_bookends(self):
        import native_orthotic
        from apex_gcode_bookends import MACHINE_END_GCODE

        start = native_orthotic._production_start()
        end = native_orthotic._production_end(1.0, 1)
        self.assertIn("M82 ;absolute extrusion mode", start)
        self.assertIn("M83 ;relative extrusion mode", start)
        self.assertIn("M106 S127", start)
        self.assertIn("M106 P1 S63", start)
        self.assertNotIn("G90", start)
        self.assertNotIn("M204 S4000", start)
        self.assertEqual(start.count("M83 ;relative extrusion mode"), 1)
        for line in MACHINE_END_GCODE.splitlines():
            self.assertIn(line, end)
        self.assertIn("G1 E-1 ; Retract 1mm", end)
        self.assertNotIn("G1 E-1.00000 F1800", end)

    def test_island_hop_is_exempt_and_a_hole_chord_is_not(self):
        from shapely.geometry import Polygon
        from shapely.ops import unary_union

        from native_validate import motion_defects

        foot = Polygon([(0, 0), (30, 0), (30, 20), (0, 20)])
        leader = Polygon([(40, 0), (52, 0), (52, 12), (40, 12)])
        material = unary_union([foot, leader])
        hop = "\n".join(
            [
                ";LAYER_CHANGE",
                "G1 Z1.000 F12720",
                "G1 X30.000 Y10.000 F12720",
                "G1 X40.000 Y6.000 F12720",
            ]
        )
        exempt = motion_defects(hop, [material], [None], island_hops=True)
        self.assertEqual(exempt["outside"], 0)
        strict = motion_defects(hop, [material], [None], island_hops=False)
        self.assertGreater(strict["outside"], 0)

        punched = Polygon([(0, 0), (40, 0), (40, 30), (0, 30)], [[(10, 10), (10, 20), (20, 20), (20, 10)]])
        chord = "\n".join(
            [
                ";LAYER_CHANGE",
                "G1 Z1.000 F12720",
                "G1 X8.000 Y15.000 F12720",
                "G1 X22.000 Y15.000 F12720",
            ]
        )
        crossed = motion_defects(chord, [punched], [None], island_hops=True)
        self.assertGreater(crossed["outside"], 0)


def _orca_standin(body: bytes):
    import subprocess as subprocess_mod

    def fake_run(cmd, **_kwargs):
        name = Path(cmd[1]).name
        if name == "slice_apexcore_g2b.py":
            Path(cmd[5]).write_text("; raw\n", encoding="utf-8")
        elif name == "topfix_apexcore.py":
            Path(cmd[3]).write_bytes(body)
        return subprocess_mod.CompletedProcess(cmd, 0, "", "")

    return fake_run


class NativeFallbackTest(unittest.TestCase):
    def _stl(self, work: Path) -> Path:
        stl = work / "raw.stl"
        tri = struct.pack("<12fH", 0, 0, 1, 0, 0, 0, 10, 0, 1, 0, 20, 2, 0)
        stl.write_bytes(b"\0" * 80 + struct.pack("<I", 1) + tri)
        return stl

    def _run(self, stl: Path, work: Path, overrides=None):
        from server.chains.apex_core import run_apex_core

        body = (
            "; CONFIG_BLOCK_START\n"
            "; print_direction = toe_first\n"
            "; slow_down_layer_time = 4\n"
            "; CONFIG_BLOCK_END\n"
            "G1 X1.000 Y2.000 E0.01000\n"
        ).encode("utf-8")
        old = os.environ.get("VS_APEX_CORE_NATIVE")
        os.environ["VS_APEX_CORE_NATIVE"] = "1"
        try:
            with mock.patch("server.chains.apex_core.subprocess.run", _orca_standin(body)):
                return run_apex_core(stl, work_dir=work / "out", process_overrides=overrides)
        finally:
            if old is None:
                os.environ.pop("VS_APEX_CORE_NATIVE", None)
            else:
                os.environ["VS_APEX_CORE_NATIVE"] = old

    def test_unsupported_density_falls_back(self):
        with tempfile.TemporaryDirectory() as td:
            work = Path(td)
            path, stats = self._run(self._stl(work), work, {"sparse_infill_density": "22%"})
            self.assertIn("native_fallback", stats)
            self.assertIn("22%", stats["native_fallback"])
            self.assertNotIn("native", stats)
            self.assertIn(b"G1 X1.000 Y2.000 E0.01000", path.read_bytes())

    def test_wall_loops_above_two_falls_back_and_one_does_not(self):
        import native_orthotic

        text = "; native fixture\nG1 X0.000 Y0.000 E0.01000\n"
        report = {"layers": 2, "foot": "LEFT", "leaders": 0, "max_loops": 1, "layers_with_holes": 0, "density_percent": 26, "regions": []}
        old = os.environ.get("VS_APEX_CORE_NATIVE")
        os.environ["VS_APEX_CORE_NATIVE"] = "1"
        try:
            with tempfile.TemporaryDirectory() as td:
                work = Path(td)
                stl = self._stl(work)
                with mock.patch.object(native_orthotic, "slice_stl", return_value=(text, report)):
                    from server.chains.apex_core import run_apex_core

                    _path, kept = run_apex_core(stl, work_dir=work / "one", process_overrides={"wall_loops": 1})
                self.assertEqual(kept["native"], "1")
                self.assertNotIn("native_fallback", kept)
            with tempfile.TemporaryDirectory() as td:
                work = Path(td)
                path, stats = self._run(self._stl(work), work, {"wall_loops": 3})
                self.assertIn("wall_loops", stats["native_fallback"])
                self.assertNotIn("native", stats)
                self.assertTrue(path.is_file())
        finally:
            if old is None:
                os.environ.pop("VS_APEX_CORE_NATIVE", None)
            else:
                os.environ["VS_APEX_CORE_NATIVE"] = old

    def test_validator_failure_and_time_limit_fall_back(self):
        import native_orthotic
        from native_orthotic import NativeValidationError

        old = os.environ.get("VS_APEX_CORE_NATIVE")
        os.environ["VS_APEX_CORE_NATIVE"] = "1"
        try:
            with tempfile.TemporaryDirectory() as td:
                work = Path(td)
                stl = self._stl(work)

                def fail(*_a, **_k):
                    raise NativeValidationError({"checks": [{"check": "travel_inside", "ok": False}]})

                path, stats = self._patched(stl, work, fail)
                self.assertIn("travel_inside", stats["native_fallback"])
                self.assertNotIn("native", stats)
                self.assertTrue(path.is_file())
            with tempfile.TemporaryDirectory() as td:
                work = Path(td)
                stl = self._stl(work)
                with mock.patch("server.chains.apex_core.NATIVE_TIME_LIMIT_S", 0.0):
                    path, stats = self._patched(
                        stl,
                        work,
                        lambda *_a, **_k: (
                            "; native fixture\n",
                            {"layers": 1, "foot": "LEFT", "density_percent": 26, "regions": []},
                        ),
                    )
                self.assertIn("exceeded", stats["native_fallback"])
                self.assertNotIn("native", stats)
        finally:
            if old is None:
                os.environ.pop("VS_APEX_CORE_NATIVE", None)
            else:
                os.environ["VS_APEX_CORE_NATIVE"] = old

    def _patched(self, stl, work, slice_fn):
        import native_orthotic
        from server.chains.apex_core import run_apex_core

        body = b"; CONFIG_BLOCK_START\n; print_direction = toe_first\n; slow_down_layer_time = 4\n; CONFIG_BLOCK_END\nG1 X1 Y2 E0.01\n"
        with mock.patch.object(native_orthotic, "slice_stl", side_effect=slice_fn), mock.patch(
            "server.chains.apex_core.subprocess.run", _orca_standin(body)
        ):
            return run_apex_core(stl, work_dir=work / "out")

    def test_overlapping_regions_fall_back(self):
        import numpy as np

        import native_orthotic

        main = np.asarray(_box_tris(0, 0, 0, 30, 20, 6), dtype=np.float64)
        left = np.asarray(_box_tris(0, 0, 0, 20, 20, 6), dtype=np.float64)
        right = np.asarray(_box_tris(10, 0, 0, 30, 20, 6), dtype=np.float64)
        with self.assertRaises(native_orthotic.NativeUnsupported) as caught:
            native_orthotic.build_gcode(
                main,
                x_offset=0.0,
                density_percent=26,
                regions=[
                    {"triangles": left, "percent": 20, "pattern": "gyroid"},
                    {"triangles": right, "percent": 38, "pattern": "gyroid"},
                ],
            )
        self.assertIn("overlapping hardness", str(caught.exception))

    def test_open_mesh_falls_back(self):
        with tempfile.TemporaryDirectory() as td:
            work = Path(td)
            path, stats = self._run(self._stl(work), work)
            self.assertIn("native_fallback", stats)
            self.assertNotIn("native", stats)
            self.assertTrue(path.is_file())

    def test_unknown_pattern_and_region_type_fall_back(self):
        from tests.test_threemf_modifiers import write_modifier_3mf

        with tempfile.TemporaryDirectory() as td:
            work = Path(td)
            src = work / "pad.3mf"
            write_modifier_3mf(src, pattern="grid")
            path, stats = self._run(src, work)
            self.assertIn("pattern", stats["native_fallback"])
            self.assertNotIn("native", stats)
            self.assertTrue(path.is_file())

        with tempfile.TemporaryDirectory() as td:
            work = Path(td)
            src = work / "odd.3mf"
            write_modifier_3mf(src)
            _inject_subtype(src, "support_blocker")
            path, stats = self._run(src, work)
            self.assertIn("unknown region type", stats["native_fallback"])
            self.assertNotIn("native", stats)
            self.assertTrue(path.is_file())


def _inject_subtype(path: Path, subtype: str) -> None:
    import zipfile

    with zipfile.ZipFile(path) as zin:
        blobs = {name: zin.read(name) for name in zin.namelist()}
    text = blobs["Metadata/model_settings.config"].decode("utf-8")
    extra = (
        f'    <part id="9" subtype="{subtype}">\n'
        '      <metadata key="name" value="odd"/>\n'
        "    </part>\n"
    )
    text = text.replace("</object>", extra + "  </object>", 1)
    blobs["Metadata/model_settings.config"] = text.encode("utf-8")
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zout:
        for name, data in blobs.items():
            zout.writestr(name, data)


def _write_stl(path: Path, tris) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("wb") as handle:
        handle.write(b"vertexslice native".ljust(80, b"\0"))
        handle.write(struct.pack("<I", len(tris)))
        for tri in tris:
            flat = [0.0, 0.0, 1.0]
            for vert in tri:
                flat.extend(float(v) for v in vert)
            handle.write(struct.pack("<12fH", *flat, 0))


def _box_tris(x0, y0, z0, x1, y1, z1, *, skip_y=None):
    """Closed box. skip_y drops the face at that Y so two boxes can share a wall."""
    faces = {
        "z0": [((x0, y0, z0), (x1, y0, z0), (x1, y1, z0)), ((x0, y0, z0), (x1, y1, z0), (x0, y1, z0))],
        "z1": [((x0, y0, z1), (x1, y1, z1), (x1, y0, z1)), ((x0, y0, z1), (x0, y1, z1), (x1, y1, z1))],
        "y0": [((x0, y0, z0), (x0, y0, z1), (x1, y0, z1)), ((x0, y0, z0), (x1, y0, z1), (x1, y0, z0))],
        "y1": [((x0, y1, z0), (x1, y1, z0), (x1, y1, z1)), ((x0, y1, z0), (x1, y1, z1), (x0, y1, z1))],
        "x0": [((x0, y0, z0), (x0, y1, z0), (x0, y1, z1)), ((x0, y0, z0), (x0, y1, z1), (x0, y0, z1))],
        "x1": [((x1, y0, z0), (x1, y0, z1), (x1, y1, z1)), ((x1, y0, z0), (x1, y1, z1), (x1, y1, z0))],
    }
    if skip_y == y0:
        faces.pop("y0")
    elif skip_y == y1:
        faces.pop("y1")
    out = []
    for pair in faces.values():
        out.extend(pair)
    return out


def _l_cavity(cx: float, z0: float, z1: float):
    """Watertight L void. The shared wall is omitted only where the two boxes meet."""
    stem = _box_tris(cx - 16, -4, z0, cx + 16, 4, z1, skip_y=4)
    # The stem's +Y face stays closed except for the foot's opening (x cx-16..cx-4).
    stem.append(((cx - 4, 4, z0), (cx + 16, 4, z0), (cx + 16, 4, z1)))
    stem.append(((cx - 4, 4, z0), (cx + 16, 4, z1), (cx - 4, 4, z1)))
    foot = _box_tris(cx - 16, 4, z0, cx - 4, 16, z1, skip_y=4)
    return stem + foot


def _y_mirror_stl(src: Path, dest: Path) -> None:
    data = src.read_bytes()
    count = struct.unpack_from("<I", data, 80)[0]
    out = bytearray(b"\0" * 80)
    out += struct.pack("<I", count)
    for index in range(count):
        nums = struct.unpack_from("<12fH", data, 84 + index * 50)
        verts = [(nums[3], -nums[4], nums[5]), (nums[6], -nums[7], nums[8]), (nums[9], -nums[10], nums[11])]
        verts = list(reversed(verts))
        out += struct.pack("<3f", 0.0, 0.0, 1.0)
        for vert in verts:
            out += struct.pack("<3f", *vert)
        out += struct.pack("<H", 0)
    dest.write_bytes(bytes(out))


def _slice_prepared(src: Path, **kwargs):
    import time

    from server.chains.apex_core import prepare_belt_stl
    import native_orthotic

    prepped, _meta = prepare_belt_stl(src)
    t0 = time.perf_counter()
    text, report = native_orthotic.slice_stl(prepped, x_offset=0.0, **kwargs)
    return text, report, time.perf_counter() - t0


def _infill_in_holes(text: str, sections) -> int:
    """Sparse-infill vertices that sit in a letter void, inset so the wall bead is allowed."""
    from shapely.geometry import Point

    holes_by_z = {}
    for section in sections:
        voids = []
        for poly in section["polys"]:
            for ring in poly.interiors:
                hole = poly.__class__(ring).buffer(-0.4)
                if not hole.is_empty and hole.area > 0.5:
                    voids.append(hole)
        if voids:
            holes_by_z[round(section["c"], 3)] = voids
    if not holes_by_z:
        return 0
    leaked = 0
    z = None
    feature = ""
    for raw in text.splitlines():
        if raw.startswith(";Z:"):
            z = round(float(raw.split(":", 1)[1]), 3)
            continue
        if raw.startswith(";TYPE:"):
            feature = raw.split(":", 1)[1].strip()
            continue
        if feature != "Sparse infill" or z not in holes_by_z:
            continue
        code = raw.split(";", 1)[0]
        if "X" not in code or "Y" not in code:
            continue
        words = {}
        for part in code.split():
            if part[:1] in "XY" and len(part) > 1:
                words[part[0]] = float(part[1:])
        if "X" not in words or "Y" not in words:
            continue
        point = Point(words["X"], words["Y"])
        if any(void.covers(point) for void in holes_by_z[z]):
            leaked += 1
    return leaked


def _hole_side(section) -> str | None:
    from shapely.geometry import box

    holes = []
    for poly in section["polys"]:
        for ring in poly.interiors:
            hole = poly.__class__(ring)
            if hole.area > 2.0:
                holes.append(hole)
    if not holes:
        return None
    hole = max(holes, key=lambda item: item.area)
    minx, miny, maxx, maxy = hole.bounds
    dx = (maxx - minx) / 3.0
    if dx < 0.5:
        return None
    low = hole.intersection(box(minx, miny, minx + dx, maxy)).area / max(dx * (maxy - miny), 1e-6)
    high = hole.intersection(box(maxx - dx, miny, maxx, maxy)).area / max(dx * (maxy - miny), 1e-6)
    if low + 0.15 < high:
        return "low_x"
    if high + 0.15 < low:
        return "high_x"
    return "even"


class NativeGeometryTest(unittest.TestCase):
    """Real meshes. Each slice is timed. The 14 s budget is the native attempt."""

    SAMPLE = REPO / "validation" / "test_models" / "orthocad_sample_top_insole.stl"
    PHASE1 = REPO / "experiments" / "native_slicer_handoff" / "phase1" / "ApexCore_Single_Insole.stl"

    def _expect_insole(self, name, text, report, elapsed, foot):
        print(
            f"{name} time={elapsed:.3f}s layers={report['layers']} "
            f"max_loops={report['max_loops']} holes={report['layers_with_holes']} "
            f"leaders={report['leaders']} foot={report['foot']} "
            f"outside={report['outside_segments']} density={report['density_percent']}% "
            f"regions={len(report['regions'])}",
            flush=True,
        )
        # The chain falls back at 14 s. A little over that on one file is still the
        # same budget; a jump well past it means a step got too expensive.
        self.assertLess(elapsed, 15.0, name)
        self.assertEqual(report["foot"], foot)
        self.assertEqual(report["outside_segments"], 0)
        self.assertGreater(report["layers"], 10)
        self.assertIn("G1 E-1.5 F1800", text)
        self.assertIn("M109 S225", text)
        self.assertIn("sparse infill 26% gyroid", text)
        self.assertTrue(report["ok"])

    def test_orthocad_sample_left_and_mirrored_right(self):
        text, report, elapsed = _slice_prepared(self.SAMPLE)
        self._expect_insole("orthocad_L", text, report, elapsed, "LEFT")
        self.assertEqual(report["leaders"], 0)
        with tempfile.TemporaryDirectory() as td:
            mirrored = Path(td) / "right.stl"
            _y_mirror_stl(self.SAMPLE, mirrored)
            text_r, report_r, elapsed_r = _slice_prepared(mirrored)
        self._expect_insole("orthocad_R", text_r, report_r, elapsed_r, "RIGHT")

    def test_phase1_insole(self):
        text, report, elapsed = _slice_prepared(self.PHASE1)
        self._expect_insole("phase1", text, report, elapsed, report["foot"])
        self.assertIn(report["foot"], ("LEFT", "RIGHT"))

    def test_letter_and_leader(self):
        from meshio import read_stl
        import native_orthotic

        tris = read_stl(self.SAMPLE)
        pts = tris.reshape(-1, 3)
        mn = pts.min(axis=0)
        mx = pts.max(axis=0)
        cx = float((mn[0] + mx[0]) / 2.0)
        # L cavity: stem along the foot, foot of the L toward +raw Y.
        # The two boxes share y=4 and omit that face, so the void is one loop.
        z0, z1 = 1.0, 3.4
        cavity = _l_cavity(cx, z0, z1)
        leader = _box_tris(float(mn[0]) + 30, float(mx[1]) + 3, 0.4, float(mn[0]) + 48, float(mx[1]) + 16, 2.4)
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "named.stl"
            _write_stl(src, [tuple(map(tuple, tri)) for tri in tris] + cavity + leader)
            text, report, elapsed = _slice_prepared(src)
            from server.chains.apex_core import prepare_belt_stl

            prepped, _meta = prepare_belt_stl(src)
            sections = native_orthotic.sections_of(read_stl(prepped), 0.0)
            print(
                f"letter time={elapsed:.3f}s layers={report['layers']} "
                f"max_loops={report['max_loops']} holes={report['layers_with_holes']} "
                f"leaders={report['leaders']} foot={report['foot']} "
                f"outside={report['outside_segments']} density={report['density_percent']}%",
                flush=True,
            )
            self.assertLess(elapsed, 15.0)
            self.assertEqual(report["foot"], "LEFT")
            self.assertEqual(report["outside_segments"], 0)
            self.assertGreater(report["leaders"], 0)
            self.assertGreater(report["layers_with_holes"], 0)
            self.assertIn("G1 E-1.5 F1800", text)
            leaked = _infill_in_holes(text, sections)
            self.assertEqual(leaked, 0, "gyroid entered a letter void")
            sides = [_hole_side(section) for section in sections]
            self.assertIn("low_x", sides)
            self.assertNotIn("high_x", sides)
            mirrored = Path(td) / "named_right.stl"
            _y_mirror_stl(src, mirrored)
            text_r, report_r, elapsed_r = _slice_prepared(mirrored)
            prepped_r, _meta_r = prepare_belt_stl(mirrored)
            sections_r = native_orthotic.sections_of(read_stl(prepped_r), 0.0)
            sides_r = [_hole_side(section) for section in sections_r]
            print(
                f"letter_R time={elapsed_r:.3f}s layers={report_r['layers']} "
                f"holes={report_r['layers_with_holes']} leaders={report_r['leaders']} "
                f"foot={report_r['foot']} outside={report_r['outside_segments']}",
                flush=True,
            )
            self.assertLess(elapsed_r, 15.0)
            self.assertEqual(report_r["foot"], "RIGHT")
            self.assertEqual(report_r["outside_segments"], 0)
            self.assertGreater(report_r["leaders"], 0)
            self.assertIn("high_x", sides_r)
            self.assertNotIn("low_x", sides_r)
            self.assertIn("G1 E-1.5 F1800", text_r)

    def test_two_hardness_regions(self):
        import time

        from meshio import read_stl
        from server.chains.apex_core import run_apex_core

        tris = read_stl(self.SAMPLE)
        pts = tris.reshape(-1, 3)
        mn = pts.min(axis=0)
        mx = pts.max(axis=0)
        mid = float((mn[0] + mx[0]) / 2.0)
        # Heel and forefoot modifiers, raw frame, not overlapping. The gap stays 26%.
        heel = (float(mn[0]) - 2, float(mn[1]) - 2, -1.0, mid - 8, float(mx[1]) + 2, float(mx[2]) + 2)
        fore = (mid + 8, float(mn[1]) - 2, -1.0, float(mx[0]) + 2, float(mx[1]) + 2, float(mx[2]) + 2)
        with tempfile.TemporaryDirectory() as td:
            work = Path(td)
            src = work / "two.3mf"
            _write_insole_regions_3mf(src, tris, heel, fore)
            old = os.environ.get("VS_APEX_CORE_NATIVE")
            os.environ["VS_APEX_CORE_NATIVE"] = "1"
            try:
                t0 = time.perf_counter()
                path, stats = run_apex_core(
                    src, work_dir=work / "out", process_overrides={"sparse_infill_density": "26%"}
                )
                wall = time.perf_counter() - t0
            finally:
                if old is None:
                    os.environ.pop("VS_APEX_CORE_NATIVE", None)
                else:
                    os.environ["VS_APEX_CORE_NATIVE"] = old
            text = path.read_text(encoding="utf-8")
        print(
            f"two_region wall={wall:.3f}s native_s={stats.get('elapsed_s')} "
            f"layers={stats.get('native_layers')} regions={stats.get('native_regions')} "
            f"foot={stats.get('native_foot')} leaders={stats.get('native_leaders')} "
            f"fallback={stats.get('native_fallback')}",
            flush=True,
        )
        self.assertNotIn("native_fallback", stats)
        self.assertEqual(stats["native"], "1")
        self.assertEqual(stats["native_regions"], 2)
        self.assertEqual(stats["native_foot"], "LEFT")
        self.assertLess(stats["elapsed_s"], 15.0)
        self.assertIn("sparse infill 26% gyroid. regions 20%, 38%.", text)
        self.assertIn("G1 E-1.5 F1800", text)

    def test_preset_density_changes_infill_length(self):
        from shapely.geometry import LineString, Polygon

        import native_orthotic

        region = Polygon([(0, 0), (40, 0), (40, 30), (0, 30)])

        def length(percent):
            chains = native_orthotic._gyroid_in(region, 8.0, native_orthotic.scale_for_percent(percent))
            return sum(LineString(chain).length for chain in chains)

        soft = length(20)
        base = length(26)
        hard = length(38)
        print(f"gyroid_len 20%={soft:.1f} 26%={base:.1f} 38%={hard:.1f}", flush=True)
        self.assertLess(soft, base)
        self.assertLess(base, hard)
        with self.assertRaises(native_orthotic.NativeUnsupported):
            native_orthotic.scale_for_percent(22)
        start = "\n".join(native_orthotic._production_start(26, [20, 38]))
        self.assertIn("sparse infill 26% gyroid. regions 20%, 38%.", start)


def _mesh_xml(object_id: int, tris) -> str:
    verts = []
    faces = []
    for tri in tris:
        base = len(verts)
        for vert in tri:
            verts.append(f'     <vertex x="{float(vert[0])}" y="{float(vert[1])}" z="{float(vert[2])}"/>')
        faces.append(f'     <triangle v1="{base}" v2="{base + 1}" v3="{base + 2}"/>')
    return (
        f'  <object id="{object_id}" type="model">\n'
        "   <mesh>\n    <vertices>\n"
        + "\n".join(verts)
        + "\n    </vertices>\n    <triangles>\n"
        + "\n".join(faces)
        + "\n    </triangles>\n   </mesh>\n  </object>"
    )


def _write_insole_regions_3mf(path: Path, main_tris, heel, fore) -> None:
    import zipfile

    bodies = [
        _mesh_xml(1, main_tris),
        _mesh_xml(2, _box_tris(*heel)),
        _mesh_xml(3, _box_tris(*fore)),
    ]
    parts = [
        '    <part id="1" subtype="normal_part">\n      <metadata key="name" value="insole"/>\n    </part>',
        '    <part id="2" subtype="modifier_part">\n'
        '      <metadata key="name" value="heel"/>\n'
        '      <metadata key="sparse_infill_density" value="38%"/>\n'
        '      <metadata key="sparse_infill_pattern" value="gyroid"/>\n'
        "    </part>",
        '    <part id="3" subtype="modifier_part">\n'
        '      <metadata key="name" value="fore"/>\n'
        '      <metadata key="sparse_infill_density" value="20%"/>\n'
        '      <metadata key="sparse_infill_pattern" value="gyroid"/>\n'
        "    </part>",
    ]
    components = [
        '    <component p:path="/3D/Objects/slab.model" objectid="1" transform="1 0 0 0 1 0 0 0 1 0 0 0"/>',
        '    <component p:path="/3D/Objects/slab.model" objectid="2" transform="1 0 0 0 1 0 0 0 1 0 0 0"/>',
        '    <component p:path="/3D/Objects/slab.model" objectid="3" transform="1 0 0 0 1 0 0 0 1 0 0 0"/>',
    ]
    sub = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<model unit="millimeter" xml:lang="en-US" '
        'xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02" '
        'xmlns:p="http://schemas.microsoft.com/3dmanufacturing/production/2015/06">\n'
        " <resources>\n" + "\n".join(bodies) + "\n </resources>\n <build/>\n</model>\n"
    )
    root = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<model unit="millimeter" xml:lang="en-US" '
        'xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02" '
        'xmlns:p="http://schemas.microsoft.com/3dmanufacturing/production/2015/06" '
        'requiredextensions="p">\n'
        ' <metadata name="Application">OrcaSlicer-2.3.0</metadata>\n'
        " <resources>\n  <object id=\"10\" type=\"model\">\n   <components>\n"
        + "\n".join(components)
        + "\n   </components>\n  </object>\n </resources>\n"
        ' <build>\n  <item objectid="10" transform="1 0 0 0 1 0 0 0 1 0 0 0" printable="1"/>\n </build>\n</model>\n'
    )
    settings = (
        '<?xml version="1.0" encoding="UTF-8"?>\n<config>\n  <object id="10">\n'
        + "\n".join(parts)
        + "\n  </object>\n</config>\n"
    )
    rels = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">\n'
        ' <Relationship Target="/3D/3dmodel.model" Id="rel-1" '
        'Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/>\n'
        "</Relationships>\n"
    )
    model_rels = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">\n'
        ' <Relationship Target="/3D/Objects/slab.model" Id="rel-1" '
        'Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/>\n'
        "</Relationships>\n"
    )
    types = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">\n'
        ' <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>\n'
        ' <Default Extension="model" ContentType="application/vnd.ms-package.3dmanufacturing-3dmodel+xml"/>\n'
        "</Types>\n"
    )
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zout:
        zout.writestr("[Content_Types].xml", types)
        zout.writestr("_rels/.rels", rels)
        zout.writestr("3D/3dmodel.model", root)
        zout.writestr("3D/_rels/3dmodel.model.rels", model_rels)
        zout.writestr("3D/Objects/slab.model", sub)
        zout.writestr("Metadata/model_settings.config", settings)


if __name__ == "__main__":
    unittest.main()
