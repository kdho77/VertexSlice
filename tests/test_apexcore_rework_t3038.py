"""t3038 ApexCore rework. The golden reproduction reads the stored Orca file.

Patient slices are opt-in (``VS_APEX_REWORK_PATIENTS=1``) because each one
runs the full ApexCore chain.
"""

from __future__ import annotations

import hashlib
import os
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "validation"))

from server.chains.apex_core_rework import (  # noqa: E402
    GYROID_INPUT_SHA256,
    T3038_SHA256,
    apply_t3038,
    rework_enabled,
    wall_loop_census,
)

PHASE1 = REPO / "experiments" / "native_slicer_handoff" / "phase1"
GYROID = PHASE1 / "ApexCore_Single_Insole_Gyroid_Test.gcode"
GOLDEN = PHASE1 / "ApexCore_Single_Insole_Retract1p5_t3038.gcode"
ORTHOCAD = REPO / "validation" / "test_models" / "orthocad_sample_top_insole.stl"
ANATOMICAL = PHASE1 / "ApexCore_Single_Insole.stl"


def _sha_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _square(x0, y0, x1, y1, feature: str) -> str:
    """Closed wall. A non-extruding move places the nozzle so loops stay separate."""
    return "\n".join(
        [
            f";TYPE:{feature}",
            f"G1 X{x0:.3f} Y{y0:.3f} F12000",
            f"G1 X{x1:.3f} Y{y0:.3f} E0.10000",
            f"G1 X{x1:.3f} Y{y1:.3f} E0.10000",
            f"G1 X{x0:.3f} Y{y1:.3f} E0.10000",
            f"G1 X{x0:.3f} Y{y0:.3f} E0.10000",
        ]
    )


class FlagTest(unittest.TestCase):
    def test_default_off(self):
        old = os.environ.pop("VS_APEX_CORE_REWORK", None)
        try:
            self.assertFalse(rework_enabled())
            os.environ["VS_APEX_CORE_REWORK"] = ""
            self.assertFalse(rework_enabled())
            os.environ["VS_APEX_CORE_REWORK"] = "t3037"
            self.assertFalse(rework_enabled())
            os.environ["VS_APEX_CORE_REWORK"] = "t3038"
            self.assertTrue(rework_enabled())
        finally:
            if old is None:
                os.environ.pop("VS_APEX_CORE_REWORK", None)
            else:
                os.environ["VS_APEX_CORE_REWORK"] = old

    def _run_chain(self, work: Path, body: str) -> tuple[bytes, dict, list[str]]:
        import subprocess as subprocess_mod

        from server.chains.apex_core import run_apex_core

        stl = work / "raw.stl"
        tri = struct.pack("<12fH", 0, 0, 1, 0, 0, 0, 10, 0, 1, 0, 20, 2, 0)
        stl.write_bytes(b"\0" * 80 + struct.pack("<I", 1) + tri)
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
        return path.read_bytes(), stats, seen

    def test_flag_off_fixture_bytes_unchanged(self):
        body = (
            "; CONFIG_BLOCK_START\n"
            "; print_direction = toe_first\n"
            "; slow_down_layer_time = 4\n"
            "; CONFIG_BLOCK_END\n"
            "G1 X1.000 Y2.000 E0.01000\n"
        )
        old = os.environ.pop("VS_APEX_CORE_REWORK", None)
        try:
            with tempfile.TemporaryDirectory() as td:
                raw, stats, seen = self._run_chain(Path(td), body)
            self.assertEqual(raw, body.encode("utf-8"))
            self.assertNotIn("rework", stats)
            self.assertEqual(seen[-1], "check_gcode.py")
            self.assertIn("topfix_apexcore.py", seen)
        finally:
            if old is None:
                os.environ.pop("VS_APEX_CORE_REWORK", None)
            else:
                os.environ["VS_APEX_CORE_REWORK"] = old

    def test_flag_on_runs_before_check(self):
        body = "G1 X0 Y0\n"
        old = os.environ.get("VS_APEX_CORE_REWORK")
        os.environ["VS_APEX_CORE_REWORK"] = "t3038"
        try:
            with tempfile.TemporaryDirectory() as td:
                with mock.patch(
                    "server.chains.apex_core_rework.apply_t3038",
                    return_value=(body + "; rework\n", {"stopped": None, "output_sha256": "abc"}),
                ):
                    raw, stats, seen = self._run_chain(Path(td), body)
            self.assertEqual(raw, (body + "; rework\n").encode("utf-8"))
            self.assertEqual(stats["rework"], "t3038")
            self.assertLess(seen.index("topfix_apexcore.py"), seen.index("check_gcode.py"))
        finally:
            if old is None:
                os.environ.pop("VS_APEX_CORE_REWORK", None)
            else:
                os.environ["VS_APEX_CORE_REWORK"] = old


class CensusTest(unittest.TestCase):
    def test_two_outer_loops_are_counted(self):
        text = "\n".join(
            [
                ";LAYER_CHANGE",
                _square(0, 0, 40, 20, "Outer wall"),
                _square(0, 0, 30, 10, "Inner wall"),
                _square(100, 0, 110, 8, "Outer wall"),
                "G1 X1 Y1 F12000",
            ]
        )
        census = wall_loop_census(text + "\n")
        self.assertEqual(census["max_outer"], 2)
        self.assertEqual(census["max_inner"], 1)

    def test_one_loop_is_one_component(self):
        text = "\n".join(
            [
                ";LAYER_CHANGE",
                _square(0, 0, 40, 20, "Outer wall"),
                _square(2, 2, 38, 18, "Inner wall"),
            ]
        )
        census = wall_loop_census(text + "\n")
        self.assertEqual(census["max_outer"], 1)
        self.assertEqual(census["max_inner"], 1)
        self.assertEqual(census["multi_count"], 0)


class MultiLoopRouteTest(unittest.TestCase):
    def test_separate_islands_keep_the_orca_travel_and_the_extrusion(self):
        text = "\n".join(
            [
                ";LAYER_CHANGE",
                _square(0, 0, 40, 20, "Outer wall"),
                _square(2, 2, 38, 18, "Inner wall"),
                _square(100, 0, 120, 12, "Outer wall"),
                ";TYPE:Gap infill",
                "G1 X10.000 Y10.000 F12000",
                "G1 X110.000 Y6.000 E0.20000",
                "",
            ]
        )
        rewritten, report = apply_t3038(text)
        self.assertIsNone(report["stopped"])
        self.assertGreater(report["loop_layers"], 0)
        self.assertEqual(_xy_extrusions(text), _xy_extrusions(rewritten))
        # The gap between the two islands is not part of either section.
        self.assertIn("G1 X110.000 Y6.000 E0.20000", rewritten)
        self.assertIn("G1 X10.000 Y10.000 F12000", rewritten)

    def test_one_loop_matches_comb_and_the_heel_route(self):
        text = "\n".join(
            [
                ";LAYER_CHANGE",
                _square(0, 0, 40, 20, "Outer wall"),
                _square(2, 2, 38, 18, "Inner wall"),
                ";TYPE:Sparse infill",
                "G1 X6.000 Y2.200 F12000",
                "G1 X34.000 Y2.200 E0.20000",
                "",
            ]
        )
        sys.path.insert(0, str(REPO / "experiments" / "native_slicer_handoff" / "engine"))
        sys.path.insert(0, str(REPO / "experiments" / "native_slicer_handoff" / "postprocess"))
        import comb_travel
        import continuous_walls

        from server.chains.apex_core_rework import _retract, _rewrite_travels

        walled, _wall_report = continuous_walls.rewrite_text(text, require_closed_wall_loops=False)
        expected, comb_report = comb_travel.rewrite_text(walled)
        expected, _heel = comb_travel.rewrite_listed(expected, comb_report.get("unrouted", []))
        import add_travel_retract_1p5 as retract

        expected, _added = _retract(expected, retract)
        rewritten, report = apply_t3038(text)
        self.assertEqual(report["loop_layers"], 0)
        self.assertEqual(rewritten, expected)

    def test_travel_between_inner_islands_stays_inside_the_outer_wall(self):
        text = "\n".join(
            [
                ";LAYER_CHANGE",
                _square(0, 0, 100, 30, "Outer wall"),
                _square(5, 5, 40, 25, "Inner wall"),
                _square(60, 5, 95, 25, "Inner wall"),
                ";TYPE:Sparse infill",
                "G1 X20.000 Y15.000 E0.05000",
                "G1 X50.000 Y50.000 F12000",
                "G1 X80.000 Y15.000 F12000",
                "G1 X81.000 Y15.000 E0.05000",
                "",
            ]
        )
        rewritten, report = apply_t3038(text)
        self.assertIsNone(report["stopped"])
        self.assertGreater(report["loop_layers"], 0)
        self.assertEqual(_xy_extrusions(text), _xy_extrusions(rewritten))
        self.assertGreater(report["interior_routed"] + report["heel_routed"] + report["comb_rerouted"], 0)
        _assert_travels_inside(rewritten, _square_polygon(0, 0, 100, 30))

    def test_travel_across_a_hole_does_not_enter_the_hole(self):
        text = "\n".join(
            [
                ";LAYER_CHANGE",
                _square(0, 0, 40, 20, "Outer wall"),
                _square(12, 6, 28, 14, "Outer wall"),
                ";TYPE:Sparse infill",
                "G1 X5.000 Y10.000 E0.05000",
                "G1 X35.000 Y10.000 F12000",
                "G1 X36.000 Y10.000 E0.05000",
                "",
            ]
        )
        rewritten, report = apply_t3038(text)
        self.assertIsNone(report["stopped"])
        self.assertEqual(_xy_extrusions(text), _xy_extrusions(rewritten))
        hole = _square_polygon(12, 6, 28, 14)
        section = _square_polygon(0, 0, 40, 20).difference(hole)
        _assert_travels_inside(rewritten, section)
        self.assertEqual(_travel_through(rewritten, hole), 0)


class RetractShapeTest(unittest.TestCase):
    def test_long_travel_gains_relative_retract_only(self):
        text = "\n".join(
            [
                "M83",
                "G1 X0.000 Y0.000 E0.10000",
                "G1 X0.000 Y10.000 F12000",
                "G1 X1.000 Y10.000 E0.05000",
                "G1 X1.200 Y10.000 F12000",
                "G1 X2.000 Y10.000 E0.04000",
                "",
            ]
        )
        sys.path.insert(0, str(REPO / "experiments" / "native_slicer_handoff" / "postprocess"))
        import add_travel_retract_1p5 as retract

        from server.chains.apex_core_rework import _retract

        out, added = _retract(text, retract)
        self.assertEqual(added, 1)
        self.assertIn("G1 E-1.5 F1800\n", out)
        self.assertIn("G1 E1.50 F1800\n", out)
        self.assertIn("G1 X0.000 Y10.000 F12000", out)
        self.assertIn("G1 X1.000 Y10.000 E0.05000", out)
        self.assertNotIn("E-1.5", out.split("G1 X1.200")[0].split("G1 X0.000 Y10")[-1])


class FixtureHashTest(unittest.TestCase):
    def test_stored_orca_and_golden_match_the_locked_hashes(self):
        self.assertEqual(_sha_file(GYROID), GYROID_INPUT_SHA256)
        self.assertEqual(_sha_file(GOLDEN), T3038_SHA256)
        sidecar = GOLDEN.with_suffix(GOLDEN.suffix + ".sha256")
        self.assertEqual(sidecar.read_text(encoding="utf-8").strip(), T3038_SHA256)


class GoldenReproductionTest(unittest.TestCase):
    def test_gyroid_orca_file_rewrites_to_t3038(self):
        text = GYROID.read_text(encoding="utf-8")
        rewritten, report = apply_t3038(text)
        self.assertEqual(report["path"], "gyroid_t3038")
        self.assertIsNone(report["stopped"])
        self.assertEqual(report["output_sha256"], T3038_SHA256)
        self.assertEqual(rewritten.encode("utf-8"), GOLDEN.read_bytes())


class PatientSliceTest(unittest.TestCase):
    def test_three_patient_stls(self):
        if os.environ.get("VS_APEX_REWORK_PATIENTS", "").strip() != "1":
            self.skipTest("set VS_APEX_REWORK_PATIENTS=1 to slice three insoles")
        from server.chains.apex_core_rework import apply_t3038 as rewrite
        from server.profile_registry import get_profile
        from server.slice_engine import slice_stl

        profile = get_profile("apex-v2-insole-medium", material="apex_core")
        self.assertIsNotNone(profile)
        right = _y_mirror(ORTHOCAD)
        cases = [
            ("orthocad_left", ORTHOCAD),
            ("orthocad_right_ymirror", right),
            ("apexcore_single_insole", ANATOMICAL),
        ]
        old = os.environ.get("VS_APEX_CORE_REWORK")
        try:
            for name, stl in cases:
                os.environ.pop("VS_APEX_CORE_REWORK", None)
                with tempfile.TemporaryDirectory() as td:
                    work = Path(td)
                    off_path, _off_stats = slice_stl(
                        stl,
                        profile,
                        work_dir=work / "off",
                        timeout_s=2400,
                        material="apex_core",
                        belt_insole_place=True,
                        print_direction="toe_first",
                    )
                    off_bytes = off_path.read_bytes()
                os.environ["VS_APEX_CORE_REWORK"] = "t3038"
                with tempfile.TemporaryDirectory() as td:
                    work = Path(td)
                    t0 = __import__("time").perf_counter()
                    on_path, on_stats = slice_stl(
                        stl,
                        profile,
                        work_dir=work / "on",
                        timeout_s=2400,
                        material="apex_core",
                        belt_insole_place=True,
                        print_direction="toe_first",
                    )
                    # slice_stl time includes the rework. The chain also reports it.
                    on_bytes = on_path.read_bytes()
                self.assertNotEqual(off_bytes, on_bytes)
                self.assertEqual(on_stats.get("rework"), "t3038")
                self.assertIsNone(on_stats.get("rework_stopped"))
                off_text = off_bytes.decode("utf-8", "replace")
                on_text = on_bytes.decode("utf-8", "replace")
                self.assertEqual(_xy_extrusions(off_text), _xy_extrusions(on_text))
                self.assertEqual(_leader_present(off_text), _leader_present(on_text))
                self.assertTrue(_leader_present(on_text))
                self.assertEqual(_hand(off_bytes), _hand(on_bytes))
                self.assertIn(_hand(on_bytes), ("LEFT", "RIGHT"))
                self.assertLessEqual(_outside_travels(on_text), _outside_travels(off_text))
                report = _patient_report(name, off_bytes, on_bytes, on_stats)
                print(report, flush=True)
        finally:
            if old is None:
                os.environ.pop("VS_APEX_CORE_REWORK", None)
            else:
                os.environ["VS_APEX_CORE_REWORK"] = old
            if right.exists():
                right.unlink()


def _y_mirror(src: Path) -> Path:
    """True-right fixture: Y mirror of the stored left OrthoCAD sample (H1)."""
    data = src.read_bytes()
    count = struct.unpack_from("<I", data, 80)[0]
    out = bytearray(b"vertexslice right fixture" + b"\0" * 80)
    out = out[:80]
    out += struct.pack("<I", count)
    for index in range(count):
        nums = struct.unpack_from("<12fH", data, 84 + index * 50)
        verts = [nums[3:6], nums[6:9], nums[9:12]]
        verts = [(x, -y, z) for x, y, z in reversed(verts)]
        out += struct.pack("<3f", 0.0, 0.0, 1.0)
        for vert in verts:
            out += struct.pack("<3f", *vert)
        out += struct.pack("<H", 0)
    dest = Path(tempfile.gettempdir()) / "orthocad_sample_top_insole_right.stl"
    dest.write_bytes(bytes(out))
    return dest


def _patient_report(name: str, off: bytes, on: bytes, stats: dict) -> str:
    off_text = off.decode("utf-8", "replace")
    on_text = on.decode("utf-8", "replace")
    layers = on_text.count("\n;LAYER_CHANGE") + on_text.count("\n; LAYER_CHANGE")
    if ";LAYER_CHANGE" in on_text.splitlines()[0]:
        layers += 1
    layers = sum(1 for line in on_text.splitlines() if line.startswith(";LAYER_CHANGE"))
    leader = _leader_present(on_text)
    name_ok = _wall_extrusion_unchanged(off_text, on_text)
    hand_off = _hand(off)
    hand_on = _hand(on)
    outside_off = _outside_travels(off_text)
    outside_on = _outside_travels(on_text)
    return (
        f"{name} rework_s={stats.get('rework_elapsed_s')} layers={layers} "
        f"leader={leader} extrusions_identical={name_ok} hand={hand_off}/{hand_on} "
        f"outside_before={outside_off} outside_after={outside_on} "
        f"loop_layers={stats.get('rework_loop_layers')} "
        f"comb_layers={stats.get('rework_comb_layers')} "
        f"heel_layers={stats.get('rework_heel_layers')} "
        f"interior_layers={stats.get('rework_interior_layers')} "
        f"comb_rerouted={stats.get('rework_comb_rerouted')} "
        f"heel_routed={stats.get('rework_heel_routed')} "
        f"interior_routed={stats.get('rework_interior_routed')} "
        f"stopped={stats.get('rework_stopped')}"
    )


def _wall_extrusion_unchanged(before: str, after: str) -> bool:
    return _xy_extrusions(before) == _xy_extrusions(after)


def _xy_extrusions(text: str) -> list[str]:
    """Every extruding XY move, walls and infill included."""
    kept = []
    for raw in text.splitlines():
        code = raw.split(";", 1)[0].strip()
        if not code.startswith("G0") and not code.startswith("G1"):
            continue
        if "E" in code and ("X" in code or "Y" in code):
            kept.append(code)
    return kept


def _square_polygon(x0, y0, x1, y1):
    from shapely.geometry import Polygon

    return Polygon([(x0, y0), (x1, y0), (x1, y1), (x0, y1)])


def _assert_travels_inside(text: str, section) -> None:
    sys.path.insert(0, str(REPO / "experiments" / "native_slicer_handoff" / "engine"))
    from comb_travel import load
    from shapely.geometry import LineString

    _layers, chains = load(text.splitlines())
    zone = section.buffer(0.6)
    for chain in chains:
        for start, end in zip(chain["pts"], chain["pts"][1:]):
            if not zone.covers(LineString([start, end])):
                raise AssertionError(f"travel {start} -> {end} leaves the section")


def _travel_through(text: str, hole) -> int:
    sys.path.insert(0, str(REPO / "experiments" / "native_slicer_handoff" / "engine"))
    from comb_travel import load
    from shapely.geometry import LineString

    _layers, chains = load(text.splitlines())
    count = 0
    for chain in chains:
        for start, end in zip(chain["pts"], chain["pts"][1:]):
            if LineString([start, end]).intersects(hole.buffer(-0.05)):
                count += 1
    return count


def _wall_extrusions(text: str) -> list[str]:
    feature = ""
    kept = []
    for raw in text.splitlines():
        if raw.startswith(";TYPE:"):
            feature = raw.split(":", 1)[1].strip()
            continue
        if feature not in ("Outer wall", "Inner wall"):
            continue
        code = raw.split(";", 1)[0]
        if "E" in code and ("X" in code or "Y" in code):
            kept.append(code.strip())
    return kept


def _leader_present(text: str) -> bool:
    """A flat outer loop on the belt (no dorsal face) is the leader tab."""
    feature = ""
    points: list[tuple[float, float]] = []
    loops: list[list[tuple[float, float]]] = []

    def close():
        if len(points) >= 4:
            loops.append(list(points))

    for raw in text.splitlines():
        if raw.startswith(";TYPE:"):
            if feature == "Outer wall":
                close()
            feature = raw.split(":", 1)[1].strip()
            points = []
            continue
        if feature != "Outer wall":
            continue
        code = raw.split(";", 1)[0]
        if "X" not in code and "Y" not in code:
            continue
        words = {}
        token = ""
        for part in code.split():
            if part[:1] in "XYZEF" and len(part) > 1:
                words[part[0]] = part[1:]
        if "E" not in words:
            continue
        if "X" in words and "Y" in words:
            points.append((float(words["X"]), float(words["Y"])))
    if feature == "Outer wall":
        close()
    for loop in loops:
        ys = [point[1] for point in loop]
        if max(ys) - min(ys) <= 1.2 and max(ys) <= 1.2 and len(loop) >= 4:
            return True
    return False


def _hand(gcode: bytes) -> str:
    sys.path.insert(0, str(REPO / "validation" / "handedness_gates"))
    from hand_classify import classify_points, extrusions

    with tempfile.NamedTemporaryFile(suffix=".gcode", delete=False) as handle:
        handle.write(gcode)
        path = handle.name
    try:
        # extrusions() reads a path. classify_points wants the point list.
        return classify_points(extrusions(path)).get("foot", "INCONCLUSIVE")
    finally:
        Path(path).unlink(missing_ok=True)


def _outside_travels(text: str) -> int:
    """Travel segments outside the enclosed outer wall, holes included.

    The zone is the union of the outer-wall faces (a void inside a loop is
    not part of it), expanded by 0.6 mm so a point on the bead still counts
    as inside. A layer with no closed outer wall is not scored.
    """
    sys.path.insert(0, str(REPO / "experiments" / "native_slicer_handoff" / "engine"))
    from comb_travel import load
    from shapely.geometry import LineString
    from shapely.ops import unary_union
    from shapely.prepared import prep

    from server.chains.apex_core_rework import _faces, _material_outers

    layers, chains = load(text.splitlines())
    geoms = {}
    count = 0
    for chain in chains:
        index = chain["layer"]
        if index not in geoms:
            layer = layers[index] if 0 <= index < len(layers) else None
            faces = _material_outers(_faces(layer["outer"])) if layer else []
            geoms[index] = prep(unary_union(faces).buffer(0.6)) if faces else None
        zone = geoms[index]
        if zone is None:
            continue
        points = chain["pts"]
        for start, end in zip(points, points[1:]):
            if not zone.covers(LineString([start, end])):
                count += 1
    return count


if __name__ == "__main__":
    unittest.main()
