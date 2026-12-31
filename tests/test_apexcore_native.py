"""VS_APEX_CORE_NATIVE wiring. Flag off must leave the Orca chain bytes alone."""

from __future__ import annotations

import math
import os

os.environ.setdefault("VERTEXSLICE_SLICE_WORKERS", "1")
os.environ.setdefault("VERTEXSLICE_SLICE_EXECUTOR", "thread")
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



class InteriorContourRecoveryTest(unittest.TestCase):
    def test_retry_stops_at_first_valid_nominal_cut(self):
        import native_orthotic as native
        from shapely.geometry import box

        good = ([box(0, 0, 10, 3)], [], 1, [0., 3.], [0.])
        bad = ([], [], 0, [], [0.])
        reconstruct = mock.Mock(side_effect=[bad, good])
        self.assertIs(native._recover_interior_plane(reconstruct, 87.172), good)
        self.assertEqual(reconstruct.call_args_list, [
            mock.call(87.172, stitch_tol=1e-4),
            mock.call(87.172, stitch_tol=1e-3),
        ])

    def test_offset_recovery_requires_agreement(self):
        import native_orthotic as native
        from shapely.geometry import box

        good = ([box(0, 0, 10, 3)], [], 1, [0., 3.], [0.])
        bad = ([], [], 0, [], [0.])
        different = ([box(0, 0, 11, 3)], [], 1, [0., 3.], [0.])
        for right, expected in ((good, good), (different, None), (bad, None)):
            with self.subTest(right=right):
                reconstruct = mock.Mock(side_effect=[bad, bad, good, right])
                self.assertIs(native._recover_interior_plane(reconstruct, 87.172), expected)

    def test_recovery_keeps_nominal_layer_index(self):
        import numpy as np
        import native_orthotic as native
        from shapely.geometry import box

        triangles = np.array([[[0., 0., 0.], [10., 0., 0.],
                               [0., native.plane_z(4), 0.]]])
        good = ([box(0, 0, 10, 3)], [], 1, [0., 3.], [0.])
        bad = ([], [], 0, [], [0.])
        with mock.patch.object(native, "_shells", return_value=[triangles]), mock.patch.object(
            native, "_reconstruct_plane", side_effect=[good, bad, good, good, good]
        ) as cut:
            sections = native.sections_of(triangles, 0.0)
        self.assertEqual([s["index"] for s in sections], [1, 2, 3, 4])
        self.assertEqual([s["c"] for s in sections], [native.plane_z(i) for i in range(1, 5)])
        self.assertEqual(cut.call_count, 5)

    def test_modifier_open_chain_interior_plane_recovers(self):
        import numpy as np
        import native_orthotic as native
        from shapely.geometry import box

        triangles = np.array([[[0., 0., 0.], [10., 0., 0.],
                               [0., native.plane_z(4), 0.]]])
        good = ([box(0, 0, 10, 3)], [], 1, [0., 3.], [0.])
        open_chain = [np.array([[0., 0., 0.], [44.851, 0., 0.]])]
        bad_open = ([], open_chain, 0, [], [0.])
        with mock.patch.object(native, "_shells", return_value=[triangles]), mock.patch.object(
            native, "_reconstruct_plane", side_effect=[good, bad_open, good, good, good]
        ):
            sections = native.sections_of(triangles, 0.0, physical_endpoint=False)
        self.assertEqual([s["index"] for s in sections], [1, 2, 3, 4])
        self.assertEqual([s["open_chains"] for s in sections], [0, 0, 0, 0])

    def test_modifier_partial_open_chain_interior_plane_recovers(self):
        import numpy as np
        import native_orthotic as native
        from shapely.geometry import box

        triangles = np.array([[[0., 0., 0.], [10., 0., 0.],
                               [0., native.plane_z(4), 0.]]])
        good = ([box(0, 0, 10, 3)], [], 1, [0., 3.], [0.])
        open_chain = [np.array([[0., 0., 0.], [12.0, 0., 0.]])]
        partial_open = ([box(0, 0, 10, 3)], open_chain, 1, [0., 3.], [0.])
        with mock.patch.object(native, "_shells", return_value=[triangles]), mock.patch.object(
            native, "_reconstruct_plane", side_effect=[good, partial_open, good, good, good]
        ):
            sections = native.sections_of(triangles, 0.0, physical_endpoint=False)
        self.assertEqual([s["index"] for s in sections], [1, 2, 3, 4])
        self.assertEqual([s["open_chains"] for s in sections], [0, 0, 0, 0])

    def test_modifier_genuine_open_chain_still_refused(self):
        import numpy as np
        import native_orthotic as native
        from shapely.geometry import box

        triangles = np.array([[[0., 0., 0.], [10., 0., 0.],
                               [0., native.plane_z(4), 0.]]])
        good = ([box(0, 0, 10, 3)], [], 1, [0., 3.], [0.])
        open_chain = [np.array([[0., 0., 0.], [44.851, 0., 0.]])]
        bad_open = ([], open_chain, 0, [], [0.])
        with mock.patch.object(native, "_shells", return_value=[triangles]), mock.patch.object(
            native, "_reconstruct_plane", side_effect=[good, bad_open, bad_open, bad_open, bad_open, bad_open, good, good]
        ):
            with self.assertRaisesRegex(native.NativeUnsupported, "is an open chain"):
                native.sections_of(triangles, 0.0, physical_endpoint=False)


class InteriorLayerGapTest(unittest.TestCase):
    def test_empty_interior_plane_is_refused(self):
        import numpy as np
        import native_orthotic as native
        from shapely.geometry import box

        # One synthetic shell spans three planes. Simulate a failed contour
        # reconstruction on plane two, while planes one and three survive.
        triangles = np.array([[[0., 0., 0.], [10., 0., 0.],
                               [0., native.plane_z(3), 0.]]])
        polygon = box(0, 0, 10, 3)
        with mock.patch.object(native, "_shells", return_value=[triangles]), \
             mock.patch.object(native, "_cut_shell", return_value=([[np.array([0., 0., 0.])]], [])), \
             mock.patch.object(native, "_nest", side_effect=[[polygon], [], [polygon]]), mock.patch.object(native, "_recover_interior_plane", return_value=None):
            with self.assertRaises(native.NativeValidationError):
                native.sections_of(triangles, 0.0)

    def test_consecutive_planes_are_retained(self):
        import numpy as np
        import native_orthotic as native
        from shapely.geometry import box

        triangles = np.array([[[0., 0., 0.], [10., 0., 0.],
                               [0., native.plane_z(3), 0.]]])
        polygon = box(0, 0, 10, 3)
        with mock.patch.object(native, "_shells", return_value=[triangles]), \
             mock.patch.object(native, "_cut_shell", return_value=([[np.array([0., 0., 0.])]], [])), \
             mock.patch.object(native, "_nest", return_value=[polygon]):
            sections = native.sections_of(triangles, 0.0)
        self.assertEqual([s["index"] for s in sections], [1, 2, 3])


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

    def test_overlap_unions_and_letter_counter_stays_solid(self):
        import math

        import native_orthotic
        from shapely.geometry import Point
        from shapely.ops import unary_union

        scale = math.sqrt(2)

        def loop(pts):
            return [(x, 0.0, y / scale) for x, y in pts]

        foot = loop([(0, 0), (80, 0), (80, 40), (0, 40)])
        # Overlaps the toe side and sticks out past it. That stick-out is the neck.
        leader = loop([(70, 10), (100, 5), (100, 30), (70, 25)])
        letter = loop([(10, 10), (30, 10), (30, 28), (10, 28)])
        counter = loop([(16, 16), (24, 16), (24, 22), (16, 22)])
        material = unary_union(native_orthotic._nest([foot, leader, letter, counter], 0.0))
        self.assertTrue(material.covers(Point(75, 18)), "overlap punched out")
        self.assertTrue(material.covers(Point(90, 18)), "leader neck dropped")
        self.assertFalse(material.covers(Point(12, 20)), "letter stroke filled")
        self.assertTrue(material.covers(Point(20, 19)), "letter counter punched out")
        apart = loop([(120, 0), (140, 0), (140, 12), (120, 12)])
        separate = native_orthotic._nest([foot, apart], 0.0)
        self.assertEqual(len(separate), 2)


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

    def test_unsupported_density_is_refused(self):
        from server.chains.apex_core import NativeSliceFailed

        with tempfile.TemporaryDirectory() as td:
            work = Path(td)
            with self.assertRaises(NativeSliceFailed) as caught:
                self._run(self._stl(work), work, {"sparse_infill_density": "22%"})
            self.assertIn("22%", str(caught.exception))
            self.assertFalse((work / "out" / "apex_core.gcode").is_file())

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
                from server.chains.apex_core import NativeSliceFailed

                with self.assertRaises(NativeSliceFailed) as caught:
                    self._run(self._stl(work), work, {"wall_loops": 3})
                self.assertIn("wall_loops", str(caught.exception))
                self.assertFalse((work / "out" / "apex_core.gcode").is_file())
        finally:
            if old is None:
                os.environ.pop("VS_APEX_CORE_NATIVE", None)
            else:
                os.environ["VS_APEX_CORE_NATIVE"] = old

    def test_validator_failure_and_time_limit_fall_back(self):
        import native_orthotic
        from native_orthotic import NativeValidationError
        from server.chains.apex_core import NativeSliceFailed

        old = os.environ.get("VS_APEX_CORE_NATIVE")
        os.environ["VS_APEX_CORE_NATIVE"] = "1"
        try:
            with tempfile.TemporaryDirectory() as td:
                work = Path(td)
                stl = self._stl(work)

                def fail(*_a, **_k):
                    raise NativeValidationError({"checks": [{"check": "travel_inside", "ok": False}]})

                with self.assertRaises(NativeSliceFailed) as caught:
                    self._patched(stl, work, fail)
                self.assertIn("travel_inside", str(caught.exception))
                self.assertFalse((work / "out" / "apex_core.gcode").is_file())
            with tempfile.TemporaryDirectory() as td:
                work = Path(td)
                stl = self._stl(work)
                with mock.patch("server.chains.apex_core.NATIVE_TIME_LIMIT_S", 0.0):
                    with self.assertRaises(NativeSliceFailed) as caught:
                        self._patched(
                            stl,
                            work,
                            lambda *_a, **_k: (
                                "; native fixture\n",
                                {"layers": 1, "foot": "LEFT", "density_percent": 26, "regions": []},
                            ),
                        )
                self.assertIn("exceeded", str(caught.exception))
                self.assertFalse((work / "out" / "apex_core.gcode").is_file())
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

    def test_native_timeout_env_overrides_the_default(self):
        """VS_APEX_CORE_NATIVE_TIMEOUT_S sets the refusal. Unset stays 25 s."""
        from server.chains.apex_core import native_time_limit_s

        key = "VS_APEX_CORE_NATIVE_TIMEOUT_S"
        old_limit = os.environ.get(key)
        old_native = os.environ.get("VS_APEX_CORE_NATIVE")
        os.environ["VS_APEX_CORE_NATIVE"] = "1"
        report = {
            "layers": 1,
            "foot": "RIGHT",
            "leaders": 0,
            "max_loops": 1,
            "layers_with_holes": 0,
            "density_percent": 26,
            "regions": [],
        }

        def keep(*_a, **_k):
            return "; native fixture\nG1 X0.000 Y0.000 E0.01000\n", report

        try:
            os.environ.pop(key, None)
            self.assertEqual(native_time_limit_s(), 25.0)
            os.environ[key] = "18"
            self.assertEqual(native_time_limit_s(), 18.0)
            os.environ[key] = "nope"
            self.assertEqual(native_time_limit_s(), 25.0)
            os.environ[key] = "-1"
            self.assertEqual(native_time_limit_s(), 25.0)
            with tempfile.TemporaryDirectory() as td:
                work = Path(td)
                stl = self._stl(work)
                os.environ[key] = "25"
                _path, kept = self._patched(stl, work, keep)
                self.assertEqual(kept["native"], "1")
                self.assertNotIn("native_fallback", kept)
                self.assertEqual(kept["native_foot"], "RIGHT")
            with tempfile.TemporaryDirectory() as td:
                work = Path(td)
                stl = self._stl(work)
                os.environ[key] = "0"
                from server.chains.apex_core import NativeSliceFailed

                with self.assertRaises(NativeSliceFailed) as caught:
                    self._patched(stl, work, keep)
                self.assertIn("exceeded 0s", str(caught.exception))
                self.assertFalse((work / "out" / "apex_core.gcode").is_file())
        finally:
            if old_limit is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = old_limit
            if old_native is None:
                os.environ.pop("VS_APEX_CORE_NATIVE", None)
            else:
                os.environ["VS_APEX_CORE_NATIVE"] = old_native

    def test_overlapping_regions_are_partitioned(self):
        """Different-hardness overlap is disjoint. The earlier modifier keeps it."""
        import numpy as np
        from shapely.geometry import Point

        import native_orthotic

        main = np.asarray(_box_tris(0, 0, 0, 30, 20, 6), dtype=np.float64)
        left = np.asarray(_box_tris(0, 0, 0, 20, 20, 6), dtype=np.float64)
        right = np.asarray(_box_tris(10, 0, 0, 30, 20, 6), dtype=np.float64)
        regions = [
            {"triangles": left, "percent": 20, "pattern": "gyroid"},
            {"triangles": right, "percent": 38, "pattern": "gyroid"},
        ]
        sections = native_orthotic.sections_of(main, 0.0)
        layers, telemetry = native_orthotic._modifier_layers(sections, regions, 0.0)
        self.assertIsNotNone(telemetry)
        self.assertGreater(telemetry["overlap_count"], 0)
        self.assertEqual(telemetry["sliver_count"], 0)
        self.assertEqual(telemetry["priority_rule"], "orthocad_modifier_order")
        self.assertGreaterEqual(telemetry["elapsed_ms"], 0.0)
        checked = 0
        for mods in layers:
            if len(mods) < 2:
                continue
            first, second = mods[0][0], mods[1][0]
            self.assertLess(first.intersection(second).area, 1e-4)
            self.assertEqual(mods[0][1], 20)
            self.assertEqual(mods[1][1], 38)
            # x=15 is inside both meshes. List order, not the smaller pad, owns it.
            probe = Point(15.0, float(first.centroid.y))
            if first.buffer(0.2).covers(probe):
                self.assertTrue(first.covers(probe) or first.buffer(1e-6).covers(probe))
                self.assertFalse(second.buffer(-0.05).covers(probe))
                checked += 1
        self.assertGreater(checked, 0)

    def test_open_mesh_is_refused(self):
        from server.chains.apex_core import NativeSliceFailed

        with tempfile.TemporaryDirectory() as td:
            work = Path(td)
            with self.assertRaises(NativeSliceFailed) as caught:
                self._run(self._stl(work), work)
            self.assertIn("native ApexCore failed", str(caught.exception))
            self.assertFalse((work / "out" / "apex_core.gcode").is_file())

    def test_unknown_pattern_and_region_type_are_refused(self):
        from server.chains.apex_core import NativeSliceFailed
        from tests.test_threemf_modifiers import write_modifier_3mf

        with tempfile.TemporaryDirectory() as td:
            work = Path(td)
            src = work / "pad.3mf"
            write_modifier_3mf(src, pattern="grid")
            with self.assertRaises(NativeSliceFailed) as caught:
                self._run(src, work)
            self.assertIn("pattern", str(caught.exception))
            self.assertFalse((work / "out" / "apex_core.gcode").is_file())

        with tempfile.TemporaryDirectory() as td:
            work = Path(td)
            src = work / "odd.3mf"
            write_modifier_3mf(src)
            _inject_subtype(src, "support_blocker")
            with self.assertRaises(NativeSliceFailed) as caught:
                self._run(src, work)
            self.assertIn("unknown region type", str(caught.exception))
            self.assertFalse((work / "out" / "apex_core.gcode").is_file())

    def test_jobs_path_returns_the_native_refusal(self):
        """POST /v1/slice/jobs names the native refusal. Orca does not run."""
        import time

        from fastapi.testclient import TestClient

        from server.app import app

        old = os.environ.get("VS_APEX_CORE_NATIVE")
        os.environ["VS_APEX_CORE_NATIVE"] = "1"
        try:
            with tempfile.TemporaryDirectory() as td:
                work = Path(td)
                payload = self._stl(work).read_bytes()
                client = TestClient(app)
                accepted = client.post(
                    "/v1/slice/jobs",
                    data={"profile_id": "apex-v2-insole-medium", "material": "apex_core", "infill_density": "22"},
                    files={"model": ("open.stl", payload, "model/stl")},
                )
                self.assertEqual(accepted.status_code, 202, accepted.text)
                job_id = accepted.json()["job_id"]
                deadline = time.monotonic() + 60
                body = {}
                while time.monotonic() < deadline:
                    body = client.get(f"/v1/slice/jobs/{job_id}").json()
                    if body["status"] in ("succeeded", "failed"):
                        break
                    time.sleep(0.05)
                self.assertEqual(body.get("status"), "failed", body)
                self.assertIn("22%", body.get("error") or "")
                result = client.get(f"/v1/slice/jobs/{job_id}/result")
                self.assertEqual(result.status_code, 422, result.text)
                self.assertIn("22%", result.json()["detail"])
                self.assertNotIn("G1 X1", result.text)
                sync = client.post(
                    "/v1/slice",
                    data={"profile_id": "apex-v2-insole-medium", "material": "apex_core", "infill_density": "22"},
                    files={"model": ("open.stl", payload, "model/stl")},
                )
                self.assertEqual(sync.status_code, 422, sync.text)
                self.assertIn("22%", sync.json()["detail"])
        finally:
            if old is None:
                os.environ.pop("VS_APEX_CORE_NATIVE", None)
            else:
                os.environ["VS_APEX_CORE_NATIVE"] = old


class RegionalScaleTest(unittest.TestCase):
    """Flag off keeps the spacing period. Flag on is preset/26 on one gyroid."""

    def test_preset_pairs(self):
        import native_orthotic
        from server.chains.apex_core import REGIONAL_SOFT_PAD_SCALE, regional_infill_scale

        presets = (14, 20, 26, 32, 38)
        old = os.environ.pop("VERTEXSLICE_APEXCORE_FIXED_GYROID", None)
        try:
            for base in presets:
                for element in presets:
                    scale = regional_infill_scale(base, element)
                    self.assertIsNone(native_orthotic.flow_multiplier(base, element))
                    if element == base:
                        self.assertIsNone(scale)
                        continue
                    if base == 26 and element == 20:
                        self.assertEqual(scale, REGIONAL_SOFT_PAD_SCALE)
                        continue
                    expect = native_orthotic.scale_for_percent(base) * (base / float(element))
                    self.assertAlmostEqual(scale, expect, places=6)
        finally:
            if old is not None:
                os.environ["VERTEXSLICE_APEXCORE_FIXED_GYROID"] = old

    def test_fixed_gyroid_multiplier_is_preset_over_26(self):
        import native_orthotic
        from server.chains.apex_core import regional_infill_scale

        shown = {14: 0.5385, 20: 0.7692, 26: 1.0, 32: 1.2308, 38: 1.4615}
        old = os.environ.get("VERTEXSLICE_APEXCORE_FIXED_GYROID")
        os.environ["VERTEXSLICE_APEXCORE_FIXED_GYROID"] = "1"
        try:
            for base in shown:
                for element, expect in shown.items():
                    self.assertIsNone(regional_infill_scale(base, element))
                    self.assertAlmostEqual(native_orthotic.flow_multiplier(base, element), expect, places=4)
                    self.assertAlmostEqual(native_orthotic.hardness_multiplier(element), expect, places=4)
            # 38% at 60 mm/s is over 35 mm^3/s. The cap is 57 mm/s, F3420.
            per_mm = native_orthotic.sparse_mm3_per_mm(shown[38])
            self.assertGreater(per_mm * 60.0, 35.0)
            self.assertEqual(native_orthotic.capped_sparse_speed(shown[38], 60.0), 57.0)
            self.assertAlmostEqual(per_mm * 57.0, 34.6, delta=0.15)
            for percent in (14, 20, 26, 32):
                self.assertEqual(native_orthotic.capped_sparse_speed(shown[percent], 60.0), 60.0)
        finally:
            if old is None:
                os.environ.pop("VERTEXSLICE_APEXCORE_FIXED_GYROID", None)
            else:
                os.environ["VERTEXSLICE_APEXCORE_FIXED_GYROID"] = old


class SoftFlowTest(unittest.TestCase):
    """Fixed gyroid: one 26% field, extrusion preset/26, bond at the reference bead."""

    def setUp(self):
        self._fixed = os.environ.get("VERTEXSLICE_APEXCORE_FIXED_GYROID")
        os.environ["VERTEXSLICE_APEXCORE_FIXED_GYROID"] = "1"

    def tearDown(self):
        if self._fixed is None:
            os.environ.pop("VERTEXSLICE_APEXCORE_FIXED_GYROID", None)
        else:
            os.environ["VERTEXSLICE_APEXCORE_FIXED_GYROID"] = self._fixed

    def _section(self):
        from shapely.geometry import Polygon

        poly = Polygon([(110, 5), (190, 5), (190, 45), (110, 45)])
        return {"c": 12.0, "polys": [poly]}, poly

    def test_rectangle_splits_scales_and_bonds(self):
        from shapely.geometry import LineString, Point, box

        import native_orthotic
        from extrusion import extrusion_length

        section, _poly = self._section()
        # Stripe through both walls so the existing bond band is inside the pad.
        pad = box(140, 0, 165, 50)
        base = native_orthotic._plan_layer(section, bottom_shell=False, density_percent=26)
        soft = native_orthotic._plan_layer(
            section, bottom_shell=False, density_percent=26, modifiers=[(pad, 20, None)]
        )
        same = native_orthotic._plan_layer(
            section, bottom_shell=False, density_percent=26, modifiers=[(pad, 26, None)]
        )
        self.assertEqual(same["infill"], base["infill"])
        mult = 20 / 26
        bond = native_orthotic._bond_ring(soft["bond_region"])
        base_lines = [LineString(chain) for chain in base["infill"]]
        soft_lines = [LineString(chain) for chain in soft["infill"]]
        from shapely.ops import unary_union

        base_field = unary_union(base_lines)
        soft_field = unary_union(soft_lines)
        self.assertLess(soft_field.difference(base_field.buffer(0.002)).length, 0.05)
        self.assertLess(base_field.difference(soft_field.buffer(0.002)).length, 0.05)
        self.assertLess(abs(soft_field.length - base_field.length), 0.05)
        interior_e = 0.0
        interior_full = 0.0
        bond_e = 0.0
        bond_full = 0.0
        boundary_hits = 0
        split_chains = 0
        for chain in soft["infill"]:
            flow = getattr(chain, "flow", None)
            width = soft["gyroid_w"]
            self.assertLessEqual(width, 1.0 + 1e-9)
            if flow and min(flow) < 0.9 and max(flow) > 0.95:
                split_chains += 1
            for index in range(len(chain) - 1):
                start, end = chain[index], chain[index + 1]
                segment = LineString([start, end])
                if segment.length < 1e-6:
                    continue
                applied = 1.0 if flow is None else float(flow[index])
                self.assertLessEqual(applied, 1.0 + 1e-9)
                full = extrusion_length(width, segment.length)
                mid = segment.interpolate(0.5, normalized=True)
                mid_pt = Point(mid.x, mid.y)
                if pad.covers(mid_pt) and bond.covers(mid_pt):
                    self.assertAlmostEqual(applied, 1.0, places=6)
                    bond_e += full * applied
                    bond_full += full
                elif pad.buffer(-0.4).covers(mid_pt):
                    self.assertAlmostEqual(applied, mult, places=6)
                    interior_e += full * applied
                    interior_full += full
            if flow:
                for point in chain:
                    if pad.boundary.distance(Point(point)) <= 0.002:
                        boundary_hits += 1
        self.assertGreater(interior_full, 1.0)
        self.assertAlmostEqual(interior_e / interior_full, mult, places=4)
        self.assertGreater(bond_full, 0.2, "the pad reaches the wall bond on this rectangle")
        self.assertAlmostEqual(bond_e / bond_full, 1.0, places=6)
        self.assertGreater(split_chains, 0)
        self.assertGreater(boundary_hits, 0)
        base_moves = native_orthotic._emit_paths(section, base)
        soft_moves = native_orthotic._emit_paths(section, soft)
        def travels(moves):
            return [pts for kind, pts, _w, _s, _tag in moves if kind == "travel"]
        self.assertEqual(travels(soft_moves), travels(base_moves))
        hard = native_orthotic._plan_layer(
            section, bottom_shell=False, density_percent=26, modifiers=[(pad, 38, None)]
        )
        hard_lines = [LineString(chain) for chain in hard["infill"]]
        hard_field = unary_union(hard_lines)
        self.assertLess(hard_field.difference(base_field.buffer(0.002)).length, 0.05)
        self.assertLess(base_field.difference(hard_field.buffer(0.002)).length, 0.05)
        hard_mult = 38 / 26
        saw_hard = False
        for chain in hard["infill"]:
            flow = getattr(chain, "flow", None)
            self.assertLessEqual(hard["gyroid_w"], 1.0 + 1e-9)
            for index in range(len(chain) - 1):
                segment = LineString([chain[index], chain[index + 1]])
                if segment.length < 1e-6:
                    continue
                applied = 1.0 if flow is None else float(flow[index])
                mid = segment.interpolate(0.5, normalized=True)
                mid_pt = Point(mid.x, mid.y)
                if pad.buffer(-0.4).covers(mid_pt) and not bond.covers(mid_pt):
                    self.assertAlmostEqual(applied, hard_mult, places=6)
                    saw_hard = True
                elif bond.covers(mid_pt):
                    self.assertAlmostEqual(applied, 1.0, places=6)
        self.assertTrue(saw_hard)
        self.assertEqual(native_orthotic.capped_sparse_speed(hard_mult, native_orthotic.PROD_INFILL), 57.0)

    def test_sample_soft_pad_centerlines_and_outside_bytes(self):
        """26% base, 20% pad: centerlines match, outside extrusion text matches, only E changes inside."""
        import native_orthotic
        from meshio import read_stl

        from server.region_infill import verify_sliced_regions
        from server.threemf_modifiers import prepare_belt_3mf

        tris = [tuple(map(tuple, tri)) for tri in read_stl(NativeGeometryTest.SAMPLE)]
        box = (110.0, -50.0, 2.4, 140.0, 50.0, 6.8)
        with tempfile.TemporaryDirectory() as td:
            work = Path(td)
            src = work / "model.3mf"
            _write_soft_pad_3mf(src, tris, box, density="20%")
            _dest, meta = prepare_belt_3mf(
                src, dest_dir=work / "prep", x_center_mm=140, print_direction="toe_first"
            )
            regions = [{
                "triangles": meta["placed_modifiers"][0]["triangles"],
                "percent": 20,
                "pattern": "gyroid",
            }]
            text, report = native_orthotic.slice_stl(
                meta["placed_main_stl"], density_percent=26, regions=regions
            )
            base, base_report = native_orthotic.slice_stl(meta["placed_main_stl"], density_percent=26)
            self.assertEqual(report["foot"], base_report["foot"])
            self.assertLess(_centerline_gap(text, base), 0.05)
            self.assertEqual(_travel_lines(text), _travel_lines(base))
            self.assertEqual(_wall_xy(text), _wall_xy(base))
            only_mod, only_base = _outside_sparse_diff(text, base, meta["placed_modifiers"][0])
            self.assertEqual(only_mod, [])
            for seg in only_base:
                self.assertLess(_seg_len(seg), 0.05, seg)
            self.assertEqual(_outside_extrusion_bytes(text, meta["placed_modifiers"][0]), _outside_extrusion_bytes(base, meta["placed_modifiers"][0]))
            ratios = _interior_e_ratios(text, base, meta["placed_modifiers"][0])
            mult = 20 / 26
            scaled = [value for value in ratios if abs(value - mult) <= 0.01]
            full_e = [value for value in ratios if abs(value - 1.0) <= 0.01]
            self.assertEqual(len(scaled) + len(full_e), len(ratios))
            self.assertGreater(len(scaled), 1000)
            self.assertAlmostEqual(sum(scaled) / len(scaled), mult, places=3)
            measured = verify_sliced_regions(
                src, text, material="apex_core", global_density_pct=26, engine="native"
            )["regions"][0]
            self.assertTrue(measured["verified"], measured)
            self.assertLessEqual(abs(measured["measured_pct"] - 20.0), 3.5)
            self.assertEqual(_first_extrude_feed(text), "600")
            self.assertIn("Y0.090", text)
            toe, low, high = _toe_first_toolpath(text)
            self.assertTrue(toe, f"toe-first low={low} high={high}")
            self.assertNotIn("\nM562", "\n" + text)
            self.assertNotIn("\nM567", "\n" + text)
            self.assertIn("; print_direction = toe_first", text)
            self.assertEqual(report.get("leaders"), base_report.get("leaders"))
            feeds = _sparse_feeds(text)
            self.assertEqual(set(feeds), set(_sparse_feeds(base)))


class RegionalPresetMatrixTest(unittest.TestCase):
    """Base x element over 14/20/26/32/38, both feet, through POST /v1/slice/jobs."""

    def setUp(self):
        self._fixed = os.environ.get("VERTEXSLICE_APEXCORE_FIXED_GYROID")
        os.environ["VERTEXSLICE_APEXCORE_FIXED_GYROID"] = "1"

    def tearDown(self):
        if self._fixed is None:
            os.environ.pop("VERTEXSLICE_APEXCORE_FIXED_GYROID", None)
        else:
            os.environ["VERTEXSLICE_APEXCORE_FIXED_GYROID"] = self._fixed

    SAMPLE = REPO / "validation" / "test_models" / "orthocad_sample_top_insole.stl"
    PRESETS = (14, 20, 26, 32, 38)
    PROFILES = {
        14: "apex-v2-insole-extra-soft",
        20: "apex-v2-insole-soft",
        26: "apex-v2-insole-medium",
        32: "apex-v2-insole-hard",
        38: "apex-v2-insole-extra-hard",
    }
    BOX = (110.0, -50.0, 2.4, 140.0, 50.0, 6.8)
    _base_gcode: dict = {}

    def _base(self, foot: str, percent: int, stl: Path) -> str:
        import native_orthotic
        from server.chains.apex_core import prepare_belt_stl

        key = (foot, percent)
        if key not in self._base_gcode:
            placed, _meta = prepare_belt_stl(stl)
            text, _report = native_orthotic.slice_stl(placed, density_percent=percent)
            self._base_gcode[key] = text
        return self._base_gcode[key]

    def _job(self, client, filename: str, payload: bytes, profile: str, mime: str):
        import time

        accepted = client.post(
            "/v1/slice/jobs",
            data={"profile_id": profile, "material": "apex_core"},
            files={"model": (filename, payload, mime)},
        )
        self.assertEqual(accepted.status_code, 202, accepted.text[:500])
        job_id = accepted.json()["job_id"]
        deadline = time.monotonic() + 180
        body = {}
        while time.monotonic() < deadline:
            body = client.get(f"/v1/slice/jobs/{job_id}").json()
            if body["status"] in ("succeeded", "failed"):
                break
            time.sleep(0.2)
        result = client.get(f"/v1/slice/jobs/{job_id}/result")
        if result.status_code == 200:
            return 200, result.text, ""
        try:
            detail = result.json().get("detail", result.text)
        except Exception:
            detail = result.text
        return result.status_code, "", str(detail)

    def _shell(self, text: str, base_text: str) -> None:
        self.assertEqual(_wall_xy(text), _wall_xy(base_text))
        self.assertEqual(_header_through_start(text), _header_through_start(base_text))
        self.assertEqual(_end_block(text), _end_block(base_text))
        self.assertEqual(_first_extrude_feed(text), "600")
        self.assertEqual(_first_extrude_feed(base_text), "600")
        self.assertIn("Y0.090", text)
        self.assertIn("Y0.090", base_text)
        toe, low, high = _toe_first_toolpath(text)
        self.assertTrue(toe, f"toe-first low={low} high={high}")
        self.assertIn("; print_direction = toe_first", text)

    def test_jobs_matrix_both_feet(self):
        import time

        from fastapi.testclient import TestClient
        from meshio import read_stl

        from server.app import app
        from server.region_infill import verify_sliced_regions
        from server.threemf_modifiers import prepare_belt_3mf

        left = [tuple(map(tuple, tri)) for tri in read_stl(self.SAMPLE)]
        feet = (("LEFT", left, self.SAMPLE),)
        old = os.environ.get("VS_APEX_CORE_NATIVE")
        os.environ["VS_APEX_CORE_NATIVE"] = "1"
        rows = []
        failures = []
        Path("/tmp/matrix_results.txt").write_text("", encoding="utf-8")
        try:
            with tempfile.TemporaryDirectory() as td:
                work = Path(td)
                right_stl = work / "right.stl"
                _y_mirror_stl(self.SAMPLE, right_stl)
                feet = (("LEFT", left, self.SAMPLE), ("RIGHT", _mirror_y(left), right_stl))
                client = TestClient(app)
                for foot, mesh, stl in feet:
                    for base in self.PRESETS:
                        base_text = self._base(foot, base, stl)
                        for element in self.PRESETS:
                            src = work / f"{foot}_{base}_{element}.3mf"
                            _write_soft_pad_3mf(src, mesh, self.BOX, density=f"{element}%")
                            t0 = time.perf_counter()
                            code, text, detail = self._job(
                                client, src.name, src.read_bytes(), self.PROFILES[base], "model/3mf"
                            )
                            wall = time.perf_counter() - t0
                            label = f"{foot} base {base} element {element}"
                            if code != 200:
                                rows.append((foot, base, element, None, detail[:180]))
                                failures.append(f"{label} HTTP {code}: {detail[:300]}")
                                line = f"MATRIX {label} FAIL {code} {detail[:180]}"
                                print(line, flush=True)
                                with open("/tmp/matrix_results.txt", "a", encoding="utf-8") as handle:
                                    handle.write(line + "\n")
                                continue
                            report = verify_sliced_regions(
                                src, text, material="apex_core", global_density_pct=base, engine="native"
                            )
                            region = report["regions"][0]
                            measured = region["measured_pct"]
                            rows.append((foot, base, element, measured, region["reason"]))
                            gap = _centerline_gap(text, self._base(foot, 26, stl))
                            line = (
                                f"MATRIX {label} measured={measured} verified={region['verified']} "
                                f"centerline_gap={gap:.4f} wall={wall:.1f}s"
                            )
                            print(line, flush=True)
                            with open("/tmp/matrix_results.txt", "a", encoding="utf-8") as handle:
                                handle.write(line + "\n")
                            if not region["verified"]:
                                failures.append(f"{label} {region['reason']}")
                            # Extra Soft and Soft are one wall. Their infill
                            # reaches the outer wall, so it is not the 26% field.
                            if base > 20 and gap >= 0.05:
                                failures.append(f"{label} centerline gap {gap:.4f} mm")
                                continue
                            try:
                                self._shell(text, base_text)
                                _placed, meta = prepare_belt_3mf(
                                    src, dest_dir=work / f"prep_{foot}_{base}_{element}",
                                    x_center_mm=140, print_direction="toe_first",
                                )
                                only_mod, only_base = _outside_sparse_diff(
                                    text, base_text, meta["placed_modifiers"][0]
                                )
                                if only_mod:
                                    failures.append(f"{label} sparse outside the pad changed")
                                for seg in only_base:
                                    if _seg_len(seg) >= 0.05:
                                        failures.append(f"{label} base sparse missing {seg}")
                                        break
                            except AssertionError as exc:
                                failures.append(f"{label} {exc}")
        finally:
            if old is None:
                os.environ.pop("VS_APEX_CORE_NATIVE", None)
            else:
                os.environ["VS_APEX_CORE_NATIVE"] = old
        print("MATRIX_TABLE foot base element measured", flush=True)
        with open("/tmp/matrix_results.txt", "a", encoding="utf-8") as handle:
            handle.write("MATRIX_TABLE foot base element measured\n")
            for foot, base, element, measured, reason in rows:
                shown = "FAIL" if measured is None else f"{measured:.2f}"
                line = f"MATRIX_CELL {foot} {base} {element} {shown} {reason}"
                print(line, flush=True)
                handle.write(line + "\n")
        self.assertFalse(failures, "\n".join(failures))

    def test_two_elements_different_densities(self):
        import time

        from fastapi.testclient import TestClient
        from meshio import read_stl

        from server.app import app
        from server.region_infill import verify_sliced_regions
        from server.threemf_modifiers import prepare_belt_3mf

        left = [tuple(map(tuple, tri)) for tri in read_stl(self.SAMPLE)]
        old = os.environ.get("VS_APEX_CORE_NATIVE")
        os.environ["VS_APEX_CORE_NATIVE"] = "1"
        try:
            with tempfile.TemporaryDirectory() as td:
                work = Path(td)
                right_stl = work / "right.stl"
                _y_mirror_stl(self.SAMPLE, right_stl)
                client = TestClient(app)
                # Two partial pads inside the box that already leaves a baseline.
                # A heel/fore pair that spans the whole section covers the sparse
                # interior, and the validator refuses it for lack of a same-layer
                # outside. These two do not overlap.
                hard = (110.0, -50.0, 2.4, 122.0, 50.0, 6.8)
                soft = (128.0, -50.0, 2.4, 140.0, 50.0, 6.8)
                for foot, mesh, stl in (
                    ("LEFT", left, self.SAMPLE),
                    ("RIGHT", _mirror_y(left), right_stl),
                ):
                    src = work / f"two_{foot}.3mf"
                    _write_insole_regions_3mf(src, mesh, hard, soft)
                    t0 = time.perf_counter()
                    code, text, detail = self._job(
                        client, src.name, src.read_bytes(), self.PROFILES[26], "model/3mf"
                    )
                    wall = time.perf_counter() - t0
                    self.assertEqual(code, 200, f"{foot} {detail[:400]}")
                    report = verify_sliced_regions(
                        src, text, material="apex_core", global_density_pct=26, engine="native"
                    )
                    by_id = {item["id"]: item for item in report["regions"]}
                    line = (
                        f"TWO {foot} wall={wall:.1f}s "
                        + " ".join(
                            f"id={item['id']} req={item['requested_pct']} measured={item['measured_pct']}"
                            for item in report["regions"]
                        )
                    )
                    print(line, flush=True)
                    with open("/tmp/matrix_results.txt", "a", encoding="utf-8") as handle:
                        handle.write(line + "\n")
                    self.assertEqual(len(report["regions"]), 2)
                    for item in report["regions"]:
                        self.assertTrue(item["verified"], item)
                    self.assertEqual({item["requested_pct"] for item in report["regions"]}, {20, 38})
                    base_text = self._base(foot, 26, stl)
                    self._shell(text, base_text)
                    gap = _centerline_gap(text, base_text)
                    print(f"TWO {foot} centerline_gap={gap:.4f}", flush=True)
                    self.assertLess(gap, 0.05, f"{foot} centerlines left the 26% gyroid")
                    _placed, meta = prepare_belt_3mf(
                        src, dest_dir=work / f"prep_{foot}", x_center_mm=140, print_direction="toe_first"
                    )
                    self.assertEqual(len(meta["placed_modifiers"]), 2)
                    only_mods = []
                    only_bases = []
                    for box in meta["placed_modifiers"]:
                        only_mod, only_base = _outside_sparse_diff(text, base_text, box)
                        only_mods.append(set(only_mod))
                        only_bases.append(set(only_base))
                    # A rounded stub shorter than 0.05 mm is the same dust the
                    # single-pad check ignores on the base side.
                    changed = {seg for seg in set.intersection(*only_mods) if _seg_len(seg) >= 0.05}
                    self.assertEqual(changed, set(), f"{foot} sparse outside both pads changed")
                    for seg in set.intersection(*only_bases):
                        self.assertLess(_seg_len(seg), 0.05, seg)
                    self.assertIn("regions 20%, 38%.", text)
                    self.assertTrue(by_id)
        finally:
            if old is None:
                os.environ.pop("VS_APEX_CORE_NATIVE", None)
            else:
                os.environ["VS_APEX_CORE_NATIVE"] = old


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


def _prism(ring, z0, z1):
    """Closed prism. `ring` is an open polygon in raw XY."""
    count = len(ring)
    tris = []
    for index in range(1, count - 1):
        tris.append(((*ring[0], z0), (*ring[index + 1], z0), (*ring[index], z0)))
        tris.append(((*ring[0], z1), (*ring[index], z1), (*ring[index + 1], z1)))
    for index in range(count):
        nxt = (index + 1) % count
        a = (*ring[index], z0)
        b = (*ring[nxt], z0)
        c = (*ring[nxt], z1)
        d = (*ring[index], z1)
        tris.append((a, b, c))
        tris.append((a, c, d))
    return tris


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


def _ring_area(ring) -> float:
    from shapely.geometry import Polygon

    hole = Polygon(ring)
    return 0.0 if hole.is_empty else float(hole.area)


def _paths_by_z(text: str):
    """Extrusion and travel centerlines keyed by the layer Z comment."""
    from shapely.geometry import LineString
    from shapely.ops import unary_union

    extrude = {}
    travel = {}
    z = None
    pos = None
    ex_segs = []
    tr_segs = []

    def flush():
        nonlocal ex_segs, tr_segs
        if z is None:
            return
        key = round(z, 3)

        def bundle(segs):
            lines = [LineString(seg) for seg in segs if LineString(seg).length > 1e-6]
            if not lines:
                return None
            return unary_union(lines)

        extrude[key] = bundle(ex_segs)
        travel[key] = bundle(tr_segs)

    for raw in text.splitlines():
        if raw.startswith(";LAYER_CHANGE"):
            flush()
            ex_segs = []
            tr_segs = []
            z = None
            continue
        if raw.startswith(";Z:"):
            z = float(raw.split(":", 1)[1])
            continue
        code = raw.split(";", 1)[0].strip()
        if not code.startswith("G0") and not code.startswith("G1"):
            continue
        words = {}
        for part in code.split():
            if len(part) > 1 and part[0] in "XYZE":
                try:
                    words[part[0]] = float(part[1:])
                except ValueError:
                    continue
        if "X" not in words and "Y" not in words:
            continue
        if pos is None:
            if "X" in words and "Y" in words:
                pos = (words["X"], words["Y"])
            continue
        nxt = (words.get("X", pos[0]), words.get("Y", pos[1]))
        if "E" in words and words["E"] > 0:
            ex_segs.append((pos, nxt))
        else:
            tr_segs.append((pos, nxt))
        pos = nxt
    flush()
    return extrude, travel


def _outline_leaks(sliced_by, extrude, travel, bridge_by=None, foot_by=None):
    """Moves more than 0.35 mm outside that layer's material.

    A hop between two islands is allowed when its leak stays more than 2.1 mm
    from a letter and does not cross the toe/leader overlap. A notch chord and
    a hop across the neck are not.
    """
    from shapely.geometry import Polygon
    from shapely.prepared import prep

    leaks = 0
    leak_mm = 0.0
    extrude_leaks = 0
    notch_hops = 0
    neck_hops = 0
    bridge_by = bridge_by or {}
    foot_by = foot_by or {}
    for height, poly in sliced_by.items():
        if poly is None or poly.is_empty:
            continue
        grown = poly.buffer(0.35)
        ready = prep(grown)
        holes = []
        parts = list(poly.geoms) if poly.geom_type == "MultiPolygon" else [poly]
        for part in parts:
            for ring in part.interiors:
                hole = Polygon(ring)
                if not hole.is_empty and hole.area >= 0.2:
                    holes.append(hole)
        neck = None
        if height in bridge_by and height in foot_by:
            overlap = foot_by[height].intersection(bridge_by[height])
            if not overlap.is_empty and overlap.area >= 1.0:
                neck = overlap
        for kind, lines in (("extrude", extrude.get(height)), ("travel", travel.get(height))):
            if lines is None or lines.is_empty:
                continue
            geoms = list(lines.geoms) if hasattr(lines, "geoms") else [lines]
            for line in geoms:
                if line.geom_type != "LineString" or line.length < 1e-4:
                    continue
                if ready.covers(line):
                    continue
                leaked = line.difference(grown)
                length = 0.0 if leaked.is_empty else float(leaked.length)
                if length <= 0.15:
                    continue
                if kind == "extrude":
                    extrude_leaks += 1
                    leaks += 1
                    leak_mm += length
                    continue
                near_hole = any(float(leaked.distance(hole)) <= 2.1 for hole in holes)
                crosses_neck = False
                if neck is not None and leaked.intersects(neck):
                    crosses_neck = float(leaked.intersection(neck).length) > 0.15
                if near_hole:
                    notch_hops += 1
                if crosses_neck:
                    neck_hops += 1
                if near_hole or crosses_neck:
                    leaks += 1
                    leak_mm += length
    return leaks, leak_mm, extrude_leaks, notch_hops, neck_hops


def _feature_feeds(text: str):
    """Feed numbers on extruding outer-wall and sparse-infill moves."""
    outer = set()
    infill = set()
    feature = ""
    for raw in text.splitlines():
        if raw.startswith(";TYPE:"):
            feature = raw.split(":", 1)[1].strip()
            continue
        if feature not in ("Outer wall", "Sparse infill"):
            continue
        code = raw.split(";", 1)[0]
        if "E" not in code or ("X" not in code and "Y" not in code):
            continue
        for part in code.split():
            if part.startswith("F") and len(part) > 1:
                try:
                    value = int(round(float(part[1:])))
                except ValueError:
                    continue
                if feature == "Outer wall":
                    outer.add(value)
                else:
                    infill.add(value)
    return outer, infill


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


def _wall_solid_moves(gcode: str) -> list[str]:
    """Outer wall, inner wall, and solid-infill lines, including E and F.

    Sparse infill and the hops that enter or leave it are not in this list.
    """
    feature = ""
    kept = []
    for raw in gcode.splitlines():
        if raw.startswith(";TYPE:"):
            feature = raw.split(":", 1)[1].strip()
            if feature != "Sparse infill":
                kept.append(raw)
            continue
        if raw.startswith(";WIDTH:") and feature != "Sparse infill":
            kept.append(raw)
            continue
        head = raw.split(";", 1)[0].strip()
        if feature == "Sparse infill" or not (head.startswith("G0") or head.startswith("G1")):
            continue
        words = head.split()
        has_xy = any(word.startswith("X") or word.startswith("Y") for word in words)
        has_e = any(word.startswith("E") for word in words)
        if has_e and has_xy:
            kept.append(raw)
    return kept


def _between_wall_travels(gcode: str) -> list[str]:
    """Travels that connect two wall or solid extrusions inside one layer.

    The hop from the last wall into sparse infill, and the return from that
    infill to the seam, sit after the last wall extrusion and are omitted.
    A layer the spacing gyroid leaves empty still closes from the wall to the
    seam; that close is omitted too, so it is not compared with a layer that
    gained infill.
    """
    kept = []
    for chunk in gcode.split(";LAYER_CHANGE")[1:]:
        feature = ""
        pending: list[str] = []
        for raw in chunk.splitlines():
            if raw.startswith(";TYPE:"):
                feature = raw.split(":", 1)[1].strip()
                continue
            head = raw.split(";", 1)[0].strip()
            if not (head.startswith("G0") or head.startswith("G1")):
                continue
            words = head.split()
            has_xy = any(word.startswith("X") or word.startswith("Y") for word in words)
            has_e = any(word.startswith("E") for word in words)
            if has_e and has_xy and feature != "Sparse infill":
                kept.extend(pending)
                pending = []
            elif has_e and has_xy:
                pending = []
            else:
                pending.append(raw)
    return kept


def _sparse_feed_by_layer(gcode: str) -> dict[int, set[str]]:
    layer = -1
    feature = ""
    feeds: dict[int, set[str]] = {}
    for raw in gcode.splitlines():
        if raw.startswith(";LAYER_CHANGE"):
            layer += 1
            continue
        if raw.startswith(";TYPE:"):
            feature = raw.split(":", 1)[1].strip()
            continue
        head = raw.split(";", 1)[0].strip()
        if feature != "Sparse infill" or not head.startswith("G1") or "E" not in head:
            continue
        if "X" not in head and "Y" not in head:
            continue
        for word in head.split():
            if word.startswith("F"):
                feeds.setdefault(layer, set()).add(word[1:])
    return feeds


def _sparse_ratio_feeds(gcode: str) -> dict[int, list[tuple[float, int]]]:
    """Per layer, (E per mm over the reference bead, feed) for each sparse segment."""
    from extrusion import extrusion_length

    ref = extrusion_length(1.0, 1.0)
    layer = -1
    feature = ""
    x = y = None
    found: dict[int, list[tuple[float, int]]] = {}
    for raw in gcode.splitlines():
        if raw.startswith(";LAYER_CHANGE"):
            layer += 1
            continue
        if raw.startswith(";TYPE:"):
            feature = raw.split(":", 1)[1].strip()
            continue
        head = raw.split(";", 1)[0].strip()
        if not head.startswith("G1"):
            continue
        words = {}
        for part in head.split()[1:]:
            if len(part) > 1 and part[0] in "XYEF":
                try:
                    words[part[0]] = float(part[1:])
                except ValueError:
                    pass
        nx = words.get("X", x)
        ny = words.get("Y", y)
        if (
            feature == "Sparse infill"
            and "E" in words
            and "F" in words
            and x is not None
            and nx is not None
            and ny is not None
        ):
            dist = math.hypot(nx - x, ny - y)
            # Shorter than 0.05 mm is a rounded stub. Its E/mm is not a bead.
            if dist >= 0.05:
                found.setdefault(layer, []).append(((words["E"] / dist) / ref, int(words["F"])))
        if "X" in words or "Y" in words:
            x, y = nx, ny
    return found


def _interior_preset(gcode: str) -> tuple[float, float]:
    """Equivalent percent from interior sparse E, and the bond-segment E/mm ratio.

    Bond segments stay at the reference bead, so they are left out of the
    interior mean. A 26% file has no separate bond rate and the mean is 26.
    """
    from extrusion import extrusion_length

    ref = extrusion_length(1.0, 1.0)
    feature = ""
    x = y = None
    interior_len = interior_e = 0.0
    bond_len = bond_e = 0.0
    for raw in gcode.splitlines():
        if raw.startswith(";TYPE:"):
            feature = raw.split(":", 1)[1].strip()
            continue
        head = raw.split(";", 1)[0].strip()
        if not head.startswith("G1"):
            continue
        words = {}
        for part in head.split()[1:]:
            if len(part) > 1 and part[0] in "XYEF":
                try:
                    words[part[0]] = float(part[1:])
                except ValueError:
                    pass
        nx = words.get("X", x)
        ny = words.get("Y", y)
        if feature == "Sparse infill" and "E" in words and x is not None and nx is not None and ny is not None:
            dist = math.hypot(nx - x, ny - y)
            if dist > 1e-6:
                ratio = (words["E"] / dist) / ref
                if abs(ratio - 1.0) <= 0.03:
                    bond_len += dist
                    bond_e += words["E"]
                else:
                    interior_len += dist
                    interior_e += words["E"]
        if "X" in words or "Y" in words:
            x, y = nx, ny
    if interior_len < 1.0:
        # Medium has one rate. The bond bucket is the whole field.
        if bond_len < 1.0:
            return 0.0, 0.0
        return 26.0 * ((bond_e / bond_len) / ref), 1.0
    bond_ratio = 1.0 if bond_len < 1.0 else (bond_e / bond_len) / ref
    return 26.0 * ((interior_e / interior_len) / ref), bond_ratio


def _overlap_mm(report: dict) -> float | None:
    for item in report.get("checks", []):
        if item.get("check") == "skin_bond" and "min_overlap_mm=" in item.get("detail", ""):
            return float(item["detail"].split("min_overlap_mm=")[1].split()[0])
    return None


class FixedGyroidProofTest(unittest.TestCase):
    """Unchanged presets match the main engine. Flag on keeps that shell.

    Extra Soft and Soft are one wall, so their flag-off files differ from
    main. Medium, Hard, and Extra Hard stay on main's two-wall bytes.
    de83e057 is not the lock: later engine commits moved layer-entry
    travels on every preset, including on main.
    """

    SAMPLE = REPO / "validation" / "test_models" / "orthocad_sample_top_insole.stl"
    PRESETS = (14, 20, 26, 32, 38)
    BASE = "e480dd2e98aa828eef5d0298af5d66fe547203cf"

    def _keep(self, sections, plans, moves, text):
        return {"checks": [], "layers": len(sections), "foot": "LEFT", "leaders": 0, "ok": True}

    def _assert_same_lines(self, left: str, right: str, label: str):
        if left == right:
            return
        left_lines = left.splitlines()
        right_lines = right.splitlines()
        count = min(len(left_lines), len(right_lines))
        for index in range(count):
            if left_lines[index] != right_lines[index]:
                self.fail(
                    f"{label} first difference at line {index + 1}\n"
                    f" current: {left_lines[index]}\n"
                    f" base:    {right_lines[index]}"
                )
        self.fail(f"{label} line count {len(left_lines)} vs {len(right_lines)}")

    def test_circle_phase_miss_passes_on_the_26_gyroid(self):
        """A circle whose 32% gyroid misses the wall passes on the 26% field."""
        from shapely.geometry import Point

        import native_orthotic

        poly = Point(0.35, 1.1).buffer(6, resolution=32)
        section = {"c": 0.9, "polys": [poly]}

        def overlap(plan):
            gap = native_orthotic._bond_gap(plan)
            self.assertIsNotNone(gap)
            return (plan["wall_w"] + (plan["gyroid_w"] or plan["wall_w"])) / 2.0 - gap

        old = os.environ.pop("VERTEXSLICE_APEXCORE_FIXED_GYROID", None)
        try:
            off32 = overlap(native_orthotic._plan_layer(section, bottom_shell=False, density_percent=32))
            off26 = overlap(native_orthotic._plan_layer(section, bottom_shell=False, density_percent=26))
            os.environ["VERTEXSLICE_APEXCORE_FIXED_GYROID"] = "1"
            on32 = overlap(native_orthotic._plan_layer(section, bottom_shell=False, density_percent=32))
            on26 = overlap(native_orthotic._plan_layer(section, bottom_shell=False, density_percent=26))
        finally:
            if old is None:
                os.environ.pop("VERTEXSLICE_APEXCORE_FIXED_GYROID", None)
            else:
                os.environ["VERTEXSLICE_APEXCORE_FIXED_GYROID"] = old
        print(
            f"PHASE circle r=6 z=0.9 off32={off32:.3f} off26={off26:.3f} on32={on32:.3f} on26={on26:.3f}",
            flush=True,
        )
        self.assertLess(off32, 0.15)
        self.assertGreaterEqual(off26, 0.15)
        self.assertGreaterEqual(on32, 0.15)
        self.assertAlmostEqual(on32, on26, places=3)
        self.assertAlmostEqual(on32, off26, places=3)

    def test_flag_off_bytes_and_flag_on_shell(self):
        """Five presets, both feet. Unchanged flag-off files match main. Flag on changes sparse E only."""
        import importlib.util
        import subprocess

        import native_orthotic
        from server.chains.apex_core import prepare_belt_stl

        self.assertEqual(native_orthotic.DENSITY_SCALE[14], 3.664)
        self.assertEqual(native_orthotic.DENSITY_SCALE[26], 2.12)
        self.assertEqual(native_orthotic.DENSITY_SCALE[32], 2.018)
        self.assertEqual(native_orthotic.DENSITY_SCALE[38], 1.523)
        per_mm = native_orthotic.sparse_mm3_per_mm(38 / 26)
        print(
            f"FLOW m=1.4615 per_mm={per_mm:.4f} at_60={per_mm * 60:.2f} at_57={per_mm * 57:.2f} ceiling=35",
            flush=True,
        )
        self.assertGreater(per_mm * 60.0, 35.0)
        self.assertLess(per_mm * 57.0, 35.0)
        self.assertEqual(native_orthotic.capped_sparse_speed(38 / 26, 60.0), 57.0)

        source = subprocess.check_output(
            ["git", "show", f"{self.BASE}:experiments/native_slicer_handoff/engine/native_orthotic.py"]
        )
        path = REPO / "experiments" / "native_slicer_handoff" / "engine" / "_native_orthotic_main.py"
        path.write_bytes(source)
        old_flag = os.environ.pop("VERTEXSLICE_APEXCORE_FIXED_GYROID", None)
        try:
            spec = importlib.util.spec_from_file_location("native_orthotic_main", path)
            baseline = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(baseline)
            saved = native_orthotic._validate
            saved_base = baseline._validate
            native_orthotic._validate = self._keep
            baseline._validate = self._keep
            try:
                with tempfile.TemporaryDirectory() as td:
                    work = Path(td)
                    right = work / "right.stl"
                    _y_mirror_stl(self.SAMPLE, right)
                    feet = (("LEFT", self.SAMPLE), ("RIGHT", right))
                    for foot, stl in feet:
                        placed, _meta = prepare_belt_stl(stl)
                        on_text = {}
                        for percent in self.PRESETS:
                            label = f"{foot} {percent}"
                            print(f"PROOF {label}", flush=True)
                            current_off, _off = native_orthotic.slice_stl(placed, density_percent=percent)
                            previous, _prev = baseline.slice_stl(placed, density_percent=percent)
                            if percent <= 20:
                                # Extra Soft and Soft are one wall. main is two walls.
                                self.assertNotEqual(current_off, previous, f"flag-off {label}")
                            else:
                                # Two-wall presets match main. Native Core may
                                # only raise post-layer-5 wall feeds and the header note.
                                from tests.approved_wall_feeds import assert_only_approved_wall_delta

                                assert_only_approved_wall_delta(self, current_off, previous, f"flag-off {label}")
                            native_orthotic._validate = saved
                            os.environ["VERTEXSLICE_APEXCORE_FIXED_GYROID"] = "1"
                            try:
                                current_on, report = native_orthotic.slice_stl(placed, density_percent=percent)
                            except native_orthotic.NativeValidationError as exc:
                                self.fail(f"flag-on {label} checks failed: {exc}")
                            finally:
                                os.environ.pop("VERTEXSLICE_APEXCORE_FIXED_GYROID", None)
                                native_orthotic._validate = self._keep
                            on_text[percent] = current_on
                            if percent == 26:
                                self._assert_same_lines(current_on, current_off, f"flag-on 26 {foot}")
                            else:
                                from tests.approved_wall_feeds import assert_wall_moves_match_except_approved_feeds

                                assert_wall_moves_match_except_approved_feeds(
                                    self, current_on, current_off, f"walls {label}"
                                )
                                self._assert_same_lines(
                                    "\n".join(_between_wall_travels(current_on)),
                                    "\n".join(_between_wall_travels(current_off)),
                                    f"wall travels {label}",
                                )
                            off_feeds = _sparse_feed_by_layer(current_off)
                            on_feeds = _sparse_feed_by_layer(current_on)
                            only_on = sorted(set(on_feeds) - set(off_feeds))
                            only_off = sorted(set(off_feeds) - set(on_feeds))
                            if only_on or only_off:
                                print(f"SPARSE_LAYERS {label} only_on={only_on} only_off={only_off}", flush=True)
                            ratio_feeds = _sparse_ratio_feeds(current_on) if percent == 38 else {}
                            for layer in set(off_feeds) & set(on_feeds):
                                feeds = on_feeds[layer]
                                if percent == 38 and layer > 0:
                                    pairs = ratio_feeds.get(layer, [])
                                    interior = [pair for pair in pairs if pair[0] > 1.2]
                                    if not pairs:
                                        continue
                                    for ratio, feed in pairs:
                                        if ratio > 1.2:
                                            self.assertLessEqual(feed, 3420, f"{label} layer {layer}")
                                            if off_feeds[layer] == {"3600"}:
                                                self.assertEqual(feed, 3420, f"{label} layer {layer}")
                                        elif abs(ratio - 1.0) <= 0.03:
                                            # The wall-bond bead stays at the reference feed.
                                            self.assertEqual({str(feed)}, off_feeds[layer], f"{label} layer {layer}")
                                else:
                                    self.assertEqual(feeds, off_feeds[layer], f"{label} layer {layer}")
                            measured, bond_ratio = _interior_preset(current_on)
                            overlap = _overlap_mm(report)
                            self.assertIsNotNone(overlap, label)
                            self.assertGreaterEqual(overlap, 0.15, label)
                            self.assertAlmostEqual(bond_ratio, 1.0, places=2)
                            self.assertAlmostEqual(measured, float(percent), delta=0.6, msg=label)
                            self.assertEqual(_first_extrude_feed(current_on), "600")
                            self.assertIn("Y0.090", current_on)
                            toe, low, high = _toe_first_toolpath(current_on)
                            self.assertTrue(toe, f"{label} toe-first low={low} high={high}")
                            self.assertNotIn("\nM562", "\n" + current_on)
                            self.assertNotIn("\nM567", "\n" + current_on)
                            line = (
                                f"WHOLE {foot} requested={percent} measured={measured:.2f} "
                                f"overlap={overlap:.3f} bond_ratio={bond_ratio:.3f} shell_diff=0"
                            )
                            print(line, flush=True)
                            with open("/tmp/matrix_results.txt", "a", encoding="utf-8") as handle:
                                handle.write(line + "\n")
                        for percent, text in on_text.items():
                            if percent == 26 or percent <= 20:
                                # 14% and 20% clip infill out to the outer wall.
                                # That band is not in the two-wall 26% file.
                                continue
                            gap = _centerline_gap(text, on_text[26])
                            print(f"CENTERLINE {foot} {percent} vs 26 gap={gap:.4f}", flush=True)
                            self.assertLess(gap, 0.05, f"{foot} {percent} centerline gap {gap}")
            finally:
                native_orthotic._validate = saved
                baseline._validate = saved_base
        finally:
            path.unlink(missing_ok=True)
            if old_flag is None:
                os.environ.pop("VERTEXSLICE_APEXCORE_FIXED_GYROID", None)
            else:
                os.environ["VERTEXSLICE_APEXCORE_FIXED_GYROID"] = old_flag


class NativeGeometryTest(unittest.TestCase):
    """Real meshes. Each slice is timed. The production fallback default is 25 s."""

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
        # Production falls back at VS_APEX_CORE_NATIVE_TIMEOUT_S (default 25 s).
        # This 15 s check is the existing per-file regression.
        self.assertLess(elapsed, 15.0, name)
        self.assertEqual(report["foot"], foot)
        self.assertEqual(report["outside_segments"], 0)
        self.assertGreater(report["layers"], 10)
        self.assertIn("G1 E-1.5 F1800", text)
        self.assertIn("M109 S230", text)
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

    def test_soft_pad_modifier_passes_production_validator(self):
        """POST /v1/slice of a 20% pad on the 26% profile must satisfy the regional check.

        The pad is the production failure window: OrthoCAD inline 3MF, part id 3,
        sparse infill 20%, overlapping the sample insole around Z 2.4–6.8.
        The right foot is the same mesh mirrored in Y. Output outside the pad
        matches a no-modifier slice of the same placed mesh.
        """
        import time

        from fastapi.testclient import TestClient
        from meshio import read_stl

        import native_orthotic
        from server.app import app
        from server.region_infill import verify_sliced_regions
        from server.threemf_modifiers import prepare_belt_3mf

        tris = [tuple(map(tuple, tri)) for tri in read_stl(self.SAMPLE)]
        box = (110.0, -50.0, 2.4, 140.0, 50.0, 6.8)
        feet = (("LEFT", tris), ("RIGHT", _mirror_y(tris)))
        old = os.environ.get("VS_APEX_CORE_NATIVE")
        os.environ["VS_APEX_CORE_NATIVE"] = "1"
        try:
            client = TestClient(app)
            for foot, mesh in feet:
                with tempfile.TemporaryDirectory() as td:
                    work = Path(td)
                    src = work / "model.3mf"
                    _write_soft_pad_3mf(src, mesh, box)
                    t0 = time.perf_counter()
                    response = client.post(
                        "/v1/slice",
                        data={"profile_id": "apex-v2-insole-medium", "material": "apex_core"},
                        files={"model": ("model.3mf", src.read_bytes(), "model/3mf")},
                    )
                    wall = time.perf_counter() - t0
                    self.assertEqual(response.status_code, 200, response.text[:800])
                    text = response.text
                    self.assertEqual(response.headers.get("x-vertexslice-regions-verified"), "1")
                    self.assertEqual(response.headers.get("x-infill-density"), "26%")
                    report = verify_sliced_regions(
                        src, text, material="apex_core", global_density_pct=26, engine="native"
                    )
                    region = report["regions"][0]
                    print(
                        f"soft_pad {foot} wall={wall:.2f}s measured={region['measured_pct']} "
                        f"requested={region['requested_pct']} spacing={region['spacing_mm']} "
                        f"base={region['base_spacing_mm']} layers={region['layers']} "
                        f"z={region['z_min_mm']}-{region['z_max_mm']} "
                        f"overlap={region['overlap_fraction']}",
                        flush=True,
                    )
                    self.assertTrue(region["verified"], region["reason"])
                    self.assertLessEqual(abs(region["measured_pct"] - 20.0), 3.5)
                    self.assertEqual(region["id"], "3")
                    self.assertGreater(region["overlap_fraction"], 0.9)
                    _placed, meta = prepare_belt_3mf(
                        src, dest_dir=work / "prep", x_center_mm=140, print_direction="toe_first"
                    )
                    base_text, base_report = native_orthotic.slice_stl(
                        meta["placed_main_stl"], density_percent=26
                    )
                    self.assertEqual(base_report["foot"], foot)
                    self.assertEqual(_wall_xy(text), _wall_xy(base_text))
                    only_mod, only_base = _outside_sparse_diff(text, base_text, meta["placed_modifiers"][0])
                    self.assertEqual(only_mod, [], f"{foot} sparse outside the pad is not the base slice")
                    for seg in only_base:
                        self.assertLess(_seg_len(seg), 0.05, seg)
                    self.assertEqual(_header_through_start(text), _header_through_start(base_text))
                    self.assertEqual(_end_block(text), _end_block(base_text))
                    self.assertEqual(_first_extrude_feed(text), "600")
                    self.assertNotIn("\nM562", "\n" + text)
                    self.assertNotIn("\nM567", "\n" + text)
                    self.assertIn("sparse infill 26% gyroid. regions 20%.", text)
                    # In-layer 1.5 mm retracts fire only when a travel leaves the
                    # part. This sample is one island, so the count matches the
                    # no-modifier slice. The end-of-file retract stays.
                    self.assertEqual(text.count("G1 E-1.5 F1800"), base_text.count("G1 E-1.5 F1800"))
                    self.assertIn("G1 E-1 ; Retract 1mm", text)
                    ignored = verify_sliced_regions(
                        src, base_text, material="apex_core", global_density_pct=26, engine="native"
                    )
                    ignored_region = ignored["regions"][0]
                    print(
                        f"soft_pad {foot} ignored measured={ignored_region['measured_pct']} "
                        f"verified={ignored_region['verified']}",
                        flush=True,
                    )
                    self.assertFalse(ignored_region["verified"], ignored_region)
                    self.assertAlmostEqual(ignored_region["measured_pct"], 26.0, delta=2.0)
                    self.assertEqual(_reject_gcode(client, src, base_text), 422)
                    missing = _drop_region_sparse(text, meta["placed_modifiers"][0])
                    self.assertEqual(_reject_gcode(client, src, missing), 422)
                    partial = _drop_region_sparse(text, meta["placed_modifiers"][0], even_layers=True)
                    self.assertEqual(_reject_gcode(client, src, partial), 422)
        finally:
            if old is None:
                os.environ.pop("VS_APEX_CORE_NATIVE", None)
            else:
                os.environ["VS_APEX_CORE_NATIVE"] = old

    def test_curved_forefoot_pad_measures_near_requested(self):
        """A 20% gyroid pad on a thin curved insole, not the flat sample.

        The mesh is synthetic: about 239 mm, a tapering forefoot a few
        millimetres thick, a curved crown, and one arch flange so the toolpath
        has a hand. No name and no leader. One pad sits in the solid forefoot.
        One pad also covers air past the thin toe and the side walls. The right
        foot is the Y mirror. A pad left at the global 26% is refused.
        """
        import native_orthotic
        from server.region_infill import load_stl_triangles, verify_sliced_regions
        from server.threemf_modifiers import prepare_belt_3mf

        left = _curved_forefoot_tris()
        boxes = {
            # One side wall and the air beyond it. The other side of the
            # section stays outside the pad, so every layer has a baseline.
            "air": _forefoot_pad_box(15.0, 80.0, 160.0, 210.0),
            "solid": _forefoot_pad_box(80.0, 110.0, 115.0, 165.0),
        }
        for foot_name, mesh in (("built", left), ("mirrored", _mirror_y(left))):
            for label, box in boxes.items():
                with tempfile.TemporaryDirectory() as td:
                    work = Path(td)
                    src = work / "model.3mf"
                    _write_soft_pad_3mf(src, mesh, box)
                    _dest, meta = prepare_belt_3mf(
                        src, dest_dir=work / "prep", x_center_mm=140, print_direction="toe_first"
                    )
                    mod = meta["placed_modifiers"][0]
                    from server.chains.apex_core import regional_infill_scale

                    regions = [{
                        "triangles": mod["triangles"],
                        "percent": 20,
                        "pattern": "gyroid",
                        "scale": regional_infill_scale(26, 20),
                    }]
                    text, report = native_orthotic.slice_stl(
                        meta["placed_main_stl"], density_percent=26, regions=regions
                    )
                    base, _base_report = native_orthotic.slice_stl(
                        meta["placed_main_stl"], density_percent=26
                    )
                    measured = verify_sliced_regions(
                        src, text, material="apex_core", global_density_pct=26, engine="native"
                    )["regions"][0]
                    ignored = verify_sliced_regions(
                        src, base, material="apex_core", global_density_pct=26, engine="native"
                    )["regions"][0]
                    print(
                        f"curved {foot_name} {label} foot={report.get('foot')} "
                        f"measured={measured['measured_pct']} ignored={ignored['measured_pct']}",
                        flush=True,
                    )
                    self.assertIn(report.get("foot"), ("LEFT", "RIGHT"))
                    self.assertTrue(measured["verified"], measured["reason"])
                    self.assertLessEqual(abs(measured["measured_pct"] - 20.0), 3.5)
                    self.assertFalse(ignored["verified"], ignored)
                    self.assertAlmostEqual(ignored["measured_pct"], 26.0, delta=2.0)
                    self.assertEqual(_wall_xy(text), _wall_xy(base))
                    only_mod, only_base = _outside_sparse_diff(text, base, mod)
                    self.assertEqual(only_mod, [], f"{foot_name} {label} sparse outside the pad changed")
                    for seg in only_base:
                        self.assertLess(_seg_len(seg), 0.05, seg)
                    self.assertEqual(_first_extrude_feed(text), "600")
                    self.assertEqual(_header_through_start(text), _header_through_start(base))
                    self.assertIn("; print_direction = toe_first", text)
                    self.assertEqual(report.get("leaders"), 0)
                    self.assertEqual(report.get("outside_segments"), 0)
                    self.assertNotIn("\nM562", "\n" + text)
                    self.assertNotIn("\nM567", "\n" + text)
                    self.assertIn("sparse infill 26% gyroid. regions 20%.", text)
                    gap = _seam_gap(text, load_stl_triangles(meta["placed_main_stl"]), mod["triangles"])
                    print(
                        f"curved {foot_name} {label} seam max_gap={gap['max_gap_mm']:.3f} "
                        f"reach_in={gap['reach_in_mm']:.3f} reach_out={gap['reach_out_mm']:.3f}",
                        flush=True,
                    )
                    self.assertLess(gap["reach_in_mm"], 0.15, gap)
                    self.assertLess(gap["reach_out_mm"], 0.15, gap)

    def test_flat_slab_pad_on_both_feet(self):
        """A flat-crowned slab, both hands, a pad in the solid and a pad over one wall and air.

        The crown drops 12% at the edges. The curved forefoot drops 25%.
        A lower crown leaves travels outside the mirrored foot, so this is
        the flattest slab that still slices on both feet.
        """
        import native_orthotic
        from server.chains.apex_core import regional_infill_scale
        from server.region_infill import load_stl_triangles, verify_sliced_regions
        from server.threemf_modifiers import prepare_belt_3mf

        left = _curved_forefoot_tris(length=180.0, crown=0.12)
        boxes = {
            "solid": _forefoot_pad_box(70.0, 110.0, 120.0, 160.0, length=180.0),
            "air": _forefoot_pad_box(15.0, 70.0, 160.0, 210.0, length=180.0),
        }
        scale = regional_infill_scale(26, 20)
        for foot_name, mesh in (("built", left), ("mirrored", _mirror_y(left))):
            for label, box in boxes.items():
                with tempfile.TemporaryDirectory() as td:
                    work = Path(td)
                    src = work / "model.3mf"
                    _write_soft_pad_3mf(src, mesh, box)
                    _dest, meta = prepare_belt_3mf(
                        src, dest_dir=work / "prep", x_center_mm=140, print_direction="toe_first"
                    )
                    mod = meta["placed_modifiers"][0]
                    regions = [{"triangles": mod["triangles"], "percent": 20, "pattern": "gyroid", "scale": scale}]
                    text, report = native_orthotic.slice_stl(
                        meta["placed_main_stl"], density_percent=26, regions=regions
                    )
                    base, _base_report = native_orthotic.slice_stl(meta["placed_main_stl"], density_percent=26)
                    measured = verify_sliced_regions(
                        src, text, material="apex_core", global_density_pct=26, engine="native"
                    )["regions"][0]
                    ignored = verify_sliced_regions(
                        src, base, material="apex_core", global_density_pct=26, engine="native"
                    )["regions"][0]
                    gap = _seam_gap(text, load_stl_triangles(meta["placed_main_stl"]), mod["triangles"])
                    print(
                        f"slab {foot_name} {label} foot={report.get('foot')} "
                        f"measured={measured['measured_pct']} ignored={ignored['measured_pct']} "
                        f"max_gap={gap['max_gap_mm']:.3f} reach_in={gap['reach_in_mm']:.3f} "
                        f"reach_out={gap['reach_out_mm']:.3f}",
                        flush=True,
                    )
                    self.assertTrue(measured["verified"], measured["reason"])
                    self.assertLessEqual(abs(measured["measured_pct"] - 20.0), 3.5)
                    self.assertFalse(ignored["verified"], ignored)
                    self.assertAlmostEqual(ignored["measured_pct"], 26.0, delta=2.0)
                    self.assertEqual(_wall_xy(text), _wall_xy(base))
                    self.assertLess(gap["reach_in_mm"], 0.15, gap)
                    self.assertLess(gap["reach_out_mm"], 0.15, gap)
                    self.assertNotIn(";TYPE:Internal wall", text)

    def test_split_density_keeps_each_undersized_fragment(self):
        """A fragment is accepted on its own area, not the sum of the pieces.

        Two islands of 0.6 mm² add up to more than 1 mm² and still both stay
        in the base. A normal pad is removed; its 0.64 mm² neighbour is not.
        """
        from shapely.geometry import box

        import native_orthotic

        region = box(0, 0, 80, 50)
        pad = box(5, 5, 30, 25)
        neighbour = box(40, 10, 40.8, 10.8)
        pieces = native_orthotic._split_density(region, [(pad.union(neighbour), 20, 3.0)])
        accepted = [piece for piece, percent, _scale in pieces if percent is not None]
        base = [piece for piece, percent, _scale in pieces if percent is None]
        self.assertEqual(len(accepted), 1)
        self.assertEqual(len(base), 1)
        self.assertAlmostEqual(accepted[0].intersection(neighbour).area, 0.0, places=6)
        self.assertAlmostEqual(base[0].intersection(neighbour).area, neighbour.area, places=6)
        self.assertAlmostEqual(accepted[0].intersection(pad).area, pad.area, places=6)
        first = box(12, 8, 12.6, 9.0)
        second = box(30, 8, 30.6, 9.0)
        self.assertGreaterEqual(first.area + second.area, 1.0)
        self.assertLess(first.area, 1.0)
        self.assertLess(second.area, 1.0)
        only = native_orthotic._split_density(region, [(first.union(second), 20, 3.0)])
        self.assertTrue(all(percent is None for _piece, percent, _scale in only))
        self.assertAlmostEqual(only[0][0].intersection(first).area, first.area, places=6)
        self.assertAlmostEqual(only[0][0].intersection(second).area, second.area, places=6)

    def test_undersized_fragment_stays_in_the_base_field(self):
        """A disconnected 0.5–1.0 mm² overlap stays in the 26% gyroid.

        The main pad still reads inside 16.5–23.5% on both feet. A slice with
        no modifier matches the main engine at 26%. Soft is one wall, so it
        does not match da258489. The same pad alone keeps that base
        centerline and only changes E. The sliver still differs from the
        da258489 field, which cut the fragment out.
        """
        import importlib.util
        import subprocess

        import numpy as np
        from shapely.geometry import Point

        import native_orthotic
        from server.chains.apex_core import prepare_belt_stl, regional_infill_scale
        from server.region_infill import verify_sliced_regions
        from server.threemf_modifiers import prepare_belt_3mf

        length = 180.0
        side = math.sqrt(0.72)
        scale = regional_infill_scale(26, 20)
        pad_box = _forefoot_pad_box(70.0, 110.0, 120.0, 160.0, length=length)
        mesh = _curved_forefoot_tris(length=length, crown=0.12)
        source = subprocess.check_output(
            ["git", "show", "da2584892470eebe036ee60e8fdac76a4838555c:experiments/native_slicer_handoff/engine/native_orthotic.py"]
        )
        path = REPO / "experiments" / "native_slicer_handoff" / "engine" / "_native_orthotic_da258489.py"
        path.write_bytes(source)
        main_path = REPO / "experiments" / "native_slicer_handoff" / "engine" / "_native_orthotic_main_ref.py"
        try:
            spec = importlib.util.spec_from_file_location("native_orthotic_da258489", path)
            reference = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(reference)
            main_source = subprocess.check_output(
                [
                    "git",
                    "show",
                    "e480dd2e98aa828eef5d0298af5d66fe547203cf:experiments/native_slicer_handoff/engine/native_orthotic.py",
                ]
            )
            main_path.write_bytes(main_source)
            main_spec = importlib.util.spec_from_file_location("native_orthotic_main_ref", main_path)
            main_engine = importlib.util.module_from_spec(main_spec)
            main_spec.loader.exec_module(main_engine)

            def _keep_text(sections, plans, moves, text):
                return {"checks": [], "layers": len(sections), "foot": "LEFT", "leaders": 0, "outside_segments": 0, "ok": True}

            saved = native_orthotic._validate
            saved_old = reference._validate
            saved_main = main_engine._validate
            native_orthotic._validate = _keep_text
            reference._validate = _keep_text
            main_engine._validate = _keep_text
            try:
                placed, _meta = prepare_belt_stl(self.SAMPLE)
                for percent in (20, 26):
                    current, _report = native_orthotic.slice_stl(placed, density_percent=percent)
                    previous, _old = reference.slice_stl(placed, density_percent=percent)
                    if percent == 20:
                        # Soft is one wall. da258489 is two walls, so the
                        # deposited lines are not that file.
                        self.assertNotEqual(_extruding_lines(current), _extruding_lines(previous))
                    else:
                        # Medium matches main. da258489 predates the layer-entry
                        # travels, so that older file is not the byte lock.
                        main_text, _main = main_engine.slice_stl(placed, density_percent=percent)
                        from tests.approved_wall_feeds import assert_restored_motion_matches

                        assert_restored_motion_matches(
                            self,
                            current,
                            main_text,
                            f"undersized base {percent}",
                            _extrusion_paths,
                            _path_difference,
                        )
            finally:
                native_orthotic._validate = saved
                reference._validate = saved_old
                main_engine._validate = saved_main

            fixed = os.environ.get("VERTEXSLICE_APEXCORE_FIXED_GYROID")
            os.environ["VERTEXSLICE_APEXCORE_FIXED_GYROID"] = "1"
            try:
                for foot_name, solid in (("built", mesh), ("mirrored", _mirror_y(mesh))):
                    with tempfile.TemporaryDirectory() as td:
                        work = Path(td)
                        plain = work / "plain.3mf"
                        _write_soft_pad_3mf(plain, solid, pad_box)
                        _dest, meta = prepare_belt_3mf(
                            plain, dest_dir=work / "plain", x_center_mm=140, print_direction="toe_first"
                        )
                        base_text, _base_report = native_orthotic.slice_stl(meta["placed_main_stl"], density_percent=26)
                        main_base, _main_base = main_engine.slice_stl(meta["placed_main_stl"], density_percent=26)
                        from tests.approved_wall_feeds import assert_restored_motion_matches

                        assert_restored_motion_matches(
                            self,
                            base_text,
                            main_base,
                            f"sliver base {foot_name}",
                            _extrusion_paths,
                            _path_difference,
                        )
                        pad_regions = [{
                            "triangles": meta["placed_modifiers"][0]["triangles"],
                            "percent": 20,
                            "pattern": "gyroid",
                            "scale": scale,
                        }]
                        pad_text, _pad_report = native_orthotic.slice_stl(
                            meta["placed_main_stl"], density_percent=26, regions=pad_regions
                        )
                        self.assertLess(_centerline_gap(pad_text, base_text), 0.05)
                        travel_diff = _path_difference(_travel_lines(pad_text), _travel_lines(base_text))
                        self.assertIsNone(travel_diff, travel_diff)
                        plane, mid, placed_y = _fragment_anchor(_sparse_infill_by_z(base_text))
                        placed = np.asarray(meta["placed_modifiers"][0]["triangles"], dtype=float).reshape(-1, 3)
                        shift = float(placed[:, 0].max()) + pad_box[1]
                        raw = _fragment_raw_box(length, shift, plane, mid, placed_y, side)
                        src = work / "sliver.3mf"
                        _write_soft_pad_3mf(src, solid, pad_box, extra_boxes=(raw,))
                        _sliver_dest, sliver_meta = prepare_belt_3mf(
                            src, dest_dir=work / "sliver", x_center_mm=140, print_direction="toe_first"
                        )
                        modifier = sliver_meta["placed_modifiers"][0]
                        regions = [{
                            "triangles": modifier["triangles"],
                            "percent": 20,
                            "pattern": "gyroid",
                            "scale": scale,
                        }]
                        text, _report = native_orthotic.slice_stl(
                            sliver_meta["placed_main_stl"], density_percent=26, regions=regions
                        )
                        previous_text, _old_report = reference.slice_stl(
                            sliver_meta["placed_main_stl"], density_percent=26, regions=regions
                        )
                        fragment = _fragment_polygon(modifier["triangles"], plane)
                        self.assertIsNotNone(fragment)
                        self.assertGreaterEqual(fragment.area, 0.5)
                        self.assertLess(fragment.area, 1.0)
                        self.assertTrue(fragment.covers(Point(*mid)))
                        covered = _sparse_lines_in(text, fragment, plane)
                        field = _sparse_lines_in(base_text, fragment, plane)
                        previous_lines = _sparse_lines_in(previous_text, fragment, plane)
                        print(
                            f"sliver {foot_name} area={fragment.area:.3f} "
                            f"field={field.length:.3f} now={covered.length:.3f} "
                            f"da258489={previous_lines.length:.3f}",
                            flush=True,
                        )
                        self.assertGreater(field.length, 0.2)
                        # A boundary vertex is rounded to 0.001 mm, so it can sit
                        # a fraction of that off the chord. It is still that chord.
                        self.assertLess(covered.difference(field.buffer(0.002)).length, 0.02)
                        self.assertLess(field.difference(covered.buffer(0.002)).length, 0.02)
                        self.assertGreater(previous_lines.symmetric_difference(field).length, 0.02)
                        part = native_orthotic.read_stl(sliver_meta["placed_main_stl"])
                        sections = native_orthotic.sections_of(part, 0.0)
                        modifiers, _partition = native_orthotic._modifier_layers(sections, regions, 0.0)
                        layer = next(pair for pair in zip(sections, modifiers) if abs(pair[0]["c"] - plane) < 0.05)
                        plan = native_orthotic._plan_layer(
                            layer[0], bottom_shell=False, density_percent=26, modifiers=layer[1]
                        )
                        pieces = native_orthotic._split_density(plan["bond_region"], layer[1])
                        base_piece = next(piece for piece, percent, _scale in pieces if percent is None)
                        pad_piece = next(piece for piece, percent, _scale in pieces if percent is not None)
                        # The square hangs into the wall inset. The overlap that
                        # could have been cut out of the gyroid is the part in
                        # the sparse interior, and that part stays in the base.
                        inside = fragment.intersection(plan["bond_region"])
                        self.assertGreaterEqual(inside.area, 0.5)
                        self.assertLess(inside.area, 1.0)
                        self.assertAlmostEqual(base_piece.intersection(inside).area, inside.area, places=3)
                        self.assertAlmostEqual(pad_piece.intersection(inside).area, 0.0, places=3)
                        measured = verify_sliced_regions(
                            src, text, material="apex_core", global_density_pct=26, engine="native"
                        )["regions"][0]
                        print(
                            f"sliver {foot_name} measured={measured['measured_pct']} verified={measured['verified']}",
                            flush=True,
                        )
                        self.assertTrue(measured["verified"], measured["reason"])
                        self.assertGreaterEqual(measured["measured_pct"], 16.5)
                        self.assertLessEqual(measured["measured_pct"], 23.5)
            finally:
                if fixed is None:
                    os.environ.pop("VERTEXSLICE_APEXCORE_FIXED_GYROID", None)
                else:
                    os.environ["VERTEXSLICE_APEXCORE_FIXED_GYROID"] = fixed
        finally:
            path.unlink(missing_ok=True)
            main_path.unlink(missing_ok=True)

    def test_global_presets_match_c3b5927_engine(self):
        """Whole-part Medium matches main. Soft is one wall, so it does not.

        c3b5927 still supplies the two-wall Soft file this is compared
        against. Medium's travels moved in later commits, on main as well,
        so Medium is locked to main (e480dd2e) rather than that older file.
        """
        import importlib.util
        import subprocess

        import native_orthotic

        self.assertEqual(native_orthotic.DENSITY_SCALE[20], 4.0)
        self.assertEqual(native_orthotic.DENSITY_SCALE[26], 2.12)
        source = subprocess.check_output(
            ["git", "show", "c3b5927fbd:experiments/native_slicer_handoff/engine/native_orthotic.py"]
        )
        # The reference module resolves the repo from its own path, so it has
        # to sit in the engine directory. It is not left there.
        path = REPO / "experiments" / "native_slicer_handoff" / "engine" / "_native_orthotic_c3b5927.py"
        path.write_bytes(source)
        main_path = REPO / "experiments" / "native_slicer_handoff" / "engine" / "_native_orthotic_main_ref.py"
        main_source = subprocess.check_output(
            [
                "git",
                "show",
                "e480dd2e98aa828eef5d0298af5d66fe547203cf:experiments/native_slicer_handoff/engine/native_orthotic.py",
            ]
        )
        main_path.write_bytes(main_source)
        try:
            spec = importlib.util.spec_from_file_location("native_orthotic_c3b5927", path)
            old = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(old)
            main_spec = importlib.util.spec_from_file_location("native_orthotic_main_ref", main_path)
            main_engine = importlib.util.module_from_spec(main_spec)
            main_spec.loader.exec_module(main_engine)
            self.assertEqual(old.DENSITY_SCALE[20], 4.0)
            from server.chains.apex_core import prepare_belt_stl

            placed, _meta = prepare_belt_stl(self.SAMPLE)

            def _keep_text(sections, plans, moves, text):
                return {
                    "checks": [],
                    "layers": len(sections),
                    "foot": "LEFT",
                    "leaders": 0,
                    "outside_segments": 0,
                    "ok": True,
                }

            # A whole-part 20% slice of this sample is refused by the shared
            # validator (travel_inside) on this engine and on c3b5927. The
            # extrusion text is built before that refusal, and that text is
            # what has to match.
            saved = native_orthotic._validate
            saved_old = old._validate
            saved_main = main_engine._validate
            native_orthotic._validate = _keep_text
            old._validate = _keep_text
            main_engine._validate = _keep_text
            try:
                for percent in (20, 26):
                    current, _report = native_orthotic.slice_stl(placed, density_percent=percent)
                    reference, _old_report = old.slice_stl(placed, density_percent=percent)
                    if percent == 26:
                        main_text, _main = main_engine.slice_stl(placed, density_percent=percent)
                        from tests.approved_wall_feeds import assert_restored_motion_matches

                        assert_restored_motion_matches(
                            self,
                            current,
                            main_text,
                            "global medium vs e480dd2e",
                            _extrusion_paths,
                            _path_difference,
                        )
                        continue
                    # Soft is one wall. The deposited lines are not the
                    # two-wall c3b5927 file.
                    self.assertNotEqual(_extruding_lines(current), _extruding_lines(reference))
            finally:
                native_orthotic._validate = saved
                old._validate = saved_old
                main_engine._validate = saved_main
        finally:
            path.unlink(missing_ok=True)
            main_path.unlink(missing_ok=True)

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

    def test_overlapping_leader_neck_is_printed(self):
        """Leader overlaps the toe on purpose. The neck and the toe strip print.

        Before the union this OrthoCAD-dimension leader (15x3 bridge, 20 deep,
        10 high, width 20 to 30) left 94.7 mm² of the toe strip out of the
        sliced section (3 layers, 41.0 mm² on the worst) and 106.7 mm² of the
        leader solid. The engraved L stays a hole.
        """
        from meshio import read_stl
        from shapely.ops import unary_union

        import native_orthotic

        tris = read_stl(self.SAMPLE)
        pts = tris.reshape(-1, 3)
        toe = float(pts[:, 0].max())
        cx = float((pts[:, 0].min() + pts[:, 0].max()) / 2.0)
        # The sample toe tip sits around raw Y -19..-4, not on the centerline.
        yc = -11.5
        bridge = [(toe - 3, yc - 7.5), (toe, yc - 7.5), (toe, yc + 7.5), (toe - 3, yc + 7.5)]
        block = [(toe - 1, yc - 10), (toe + 19, yc - 15), (toe + 19, yc + 15), (toe - 1, yc + 10)]
        leader = _prism(bridge, 0.05, 10.0) + _prism(block, 0.05, 10.0)
        cavity = _l_cavity(cx, 1.0, 3.4)
        foot_n = len(tris)
        bridge_n = 12
        leader_n = len(leader)
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "order.stl"
            _write_stl(src, [tuple(map(tuple, tri)) for tri in tris] + leader + cavity)
            text, report, elapsed = _slice_prepared(src)
            from server.chains.apex_core import prepare_belt_stl

            prepped, _meta = prepare_belt_stl(src)
            placed = read_stl(prepped)
            sections = native_orthotic.sections_of(placed, 0.0)
            foot = native_orthotic.sections_of(placed[:foot_n], 0.0)
            bridge_s = native_orthotic.sections_of(placed[foot_n : foot_n + bridge_n], 0.0)
            lead = native_orthotic.sections_of(placed[foot_n : foot_n + leader_n], 0.0)
        foot_by = {round(item["c"], 3): unary_union(item["polys"]) for item in foot}
        bridge_by = {round(item["c"], 3): unary_union(item["polys"]) for item in bridge_s}
        lead_by = {round(item["c"], 3): unary_union(item["polys"]) for item in lead}
        sliced_by = {round(item["c"], 3): unary_union(item["polys"]) for item in sections}
        extrude, travel = _paths_by_z(text)
        neck_layers = 0
        unprinted = 0.0
        worst = 0.0
        leader_gap = 0.0
        leader_worst = 0.0
        for height, neck_bridge in bridge_by.items():
            foot_poly = foot_by.get(height)
            if foot_poly is None:
                continue
            neck = foot_poly.intersection(neck_bridge)
            if neck.is_empty or neck.area < 1.0:
                continue
            sliced = sliced_by.get(height)
            gap = neck if sliced is None else neck.difference(sliced)
            area = 0.0 if gap.is_empty else float(gap.area)
            unprinted += area
            worst = max(worst, area)
            neck_layers += 1
            self.assertLessEqual(area, 1.0, f"unprinted neck at z {height}: {area:.2f} mm^2")
            inner = neck.buffer(-0.4)
            lines = extrude.get(height)
            if not inner.is_empty and inner.area > 1.0:
                # A punched neck keeps the wall on the far side of the bead.
                # A unioned neck has a centerline in the overlap.
                self.assertIsNotNone(lines, f"no extrusion at neck z {height}")
                self.assertLess(float(lines.distance(inner)), 0.75, f"neck not tooled at z {height}")
        for height, leader_poly in lead_by.items():
            sliced = sliced_by.get(height)
            gap = leader_poly if sliced is None else leader_poly.difference(sliced)
            area = 0.0 if gap.is_empty else float(gap.area)
            leader_gap += area
            leader_worst = max(leader_worst, area)
            self.assertLessEqual(area, 1.0, f"leader missing at z {height}: {area:.2f} mm^2")
        print(
            f"neck time={elapsed:.3f}s layers={report['layers']} neck_layers={neck_layers} "
            f"unprinted={unprinted:.2f} worst={worst:.2f} leader_gap={leader_gap:.2f} "
            f"leader_worst={leader_worst:.2f} "
            f"holes={report['layers_with_holes']} outside={report['outside_segments']} "
            f"foot={report['foot']}",
            flush=True,
        )
        self.assertGreater(neck_layers, 0)
        self.assertLess(elapsed, 15.0)
        self.assertTrue(report["ok"])
        self.assertEqual(report["outside_segments"], 0)
        self.assertGreater(report["layers_with_holes"], 0)
        self.assertEqual(_infill_in_holes(text, sections), 0)
        self.assertEqual(report["foot"], "LEFT")
        hole_area = 0.0
        for poly in sliced_by.values():
            parts = list(poly.geoms) if poly.geom_type == "MultiPolygon" else [poly]
            for part in parts:
                for ring in part.interiors:
                    hole_area = max(hole_area, _ring_area(ring))
        self.assertGreater(hole_area, 20.0, "engraved letter did not stay a hole")
        leaks, leak_mm, extrude_leaks, notch_hops, neck_hops = _outline_leaks(
            sliced_by, extrude, travel, bridge_by, foot_by
        )
        self.assertEqual(extrude_leaks, 0, "extrusion left the outline")
        self.assertEqual(notch_hops, 0, "a retracted hop cut a letter notch")
        self.assertEqual(neck_hops, 0, "a hop crossed the unprinted neck")
        self.assertEqual(leaks, 0, f"travel left the outline ({leak_mm:.2f} mm)")
        outer_f, infill_f = _feature_feeds(text)
        self.assertIn(2100, outer_f)
        self.assertEqual(max(outer_f), 2100)
        self.assertIn(3600, infill_f)
        self.assertEqual(max(infill_f), 3600)
        start = text.split("; EXECUTABLE_BLOCK_START", 1)[1].split("M106 S127", 1)[0]
        self.assertNotIn("G90", start)
        self.assertNotIn("M204 S4000", text)
        self.assertEqual(start.count("M83"), 1)
        self.assertIn("G1 E-1.5 F1800", text)

    def test_shallow_notch_is_walked_and_island_hop_stays_straight(self):
        """A 0.12 mm scallop used to pass the 0.15 mm cover as a straight chord."""
        from shapely.geometry import LineString, Polygon
        from shapely.ops import unary_union

        import native_orthotic

        # Mouth is 3 mm wide and 0.12 mm deep. The chord sits 0.07 mm into the void.
        ring = [(0, 0), (40, 0), (40, 20), (22, 20), (22, 19.88), (19, 19.88), (19, 20), (0, 20)]
        foot = Polygon(ring)
        cache = native_orthotic._travel_cache(foot, None)
        start, end = (18.5, 19.95), (22.5, 19.95)
        straight = LineString([start, end]).difference(foot.buffer(0.05))
        straight_mm = 0.0 if straight.is_empty else float(straight.length)
        # The straight mouth is a real leak. A cover of 0.15 mm used to keep it.
        self.assertGreater(straight_mm, 0.5, "notch fixture no longer crosses the outline")
        path, _kind = native_orthotic._connect(start, end, cache, foot)
        leaked = LineString(path).difference(foot.buffer(0.05))
        outside = 0.0 if leaked.is_empty else float(leaked.length)
        self.assertLess(outside, 0.05, f"notch chord left the outline by {outside:.3f} mm")
        leader = Polygon([(50, 5), (70, 5), (70, 15), (50, 15)])
        both = unary_union([foot, leader])
        hop_cache = native_orthotic._travel_cache(both, None)
        hop, kind = native_orthotic._connect((35, 10), (55, 10), hop_cache, foot)
        self.assertEqual(kind, "island")
        self.assertEqual(len(hop), 2)

    def test_mirrored_name_band_travel_stays_inside(self):
        """Right-foot name band. The 126k stand-in does not cut these chords.

        A Y-mirrored foot with three engraved letter frames on one belt band,
        plus a leader that does not touch the sole. No patient geometry. A
        straight chord into a letter counter, and a straight hop that shaves
        a scallop on the way to the leader, both leak. Routed, the only
        outside piece is the gap between two loops, and that gap stays a hop.
        """
        from shapely.geometry import LineString, Polygon
        from shapely.ops import unary_union

        import native_orthotic

        body = Polygon([(0, 0), (100, 0), (100, 40), (0, 40)], [[(30, 10), (70, 10), (70, 30), (30, 30)]])
        counter = Polygon([(42, 16), (58, 16), (58, 24), (42, 24)])
        both = unary_union([body, counter])
        cache = native_orthotic._travel_cache(both, None)
        start, end = (10.0, 20.0), (50.0, 20.0)
        straight = LineString([start, end]).difference(both.buffer(0.05))
        straight_mm = 0.0 if straight.is_empty else float(straight.length)
        self.assertGreater(straight_mm, 1.0, "counter fixture no longer crosses the stroke")
        path, kind = native_orthotic._connect(start, end, cache, both)
        self.assertEqual(kind, "island")
        self.assertGreater(len(path), 2, "counter chord was left straight")
        self.assertEqual(_partial_outside(path, both), 0, "counter travel still clips the stroke")
        leader = Polygon([(100, 30), (130, 30), (130, 42), (100, 42)])
        notched = Polygon(
            [(0, 0), (80, 0), (80, 40), (60, 40), (60, 38.4), (40, 38.4), (40, 40), (0, 40)]
        )
        shaved = unary_union([notched, leader])
        shave_start, shave_end = (15.0, 39.2), (115.0, 39.2)
        shave_straight = LineString([shave_start, shave_end]).difference(shaved.buffer(0.05))
        self.assertGreater(float(shave_straight.length), 30.0, "notch hop fixture no longer clips")
        shave_path, shave_kind = native_orthotic._connect(
            shave_start, shave_end, native_orthotic._travel_cache(shaved, None), notched
        )
        self.assertEqual(shave_kind, "island")
        self.assertEqual(_partial_outside(shave_path, shaved), 0, "leader hop still shaves the notch")
        clean = unary_union([Polygon([(0, 0), (80, 0), (80, 40), (0, 40)]), leader])
        hop, hop_kind = native_orthotic._connect(
            (40.0, 20.0), (115.0, 36.0), native_orthotic._travel_cache(clean, None), clean
        )
        self.assertEqual(hop_kind, "island")
        self.assertEqual(len(hop), 2, "a clean leader hop was rewritten")

        from meshio import read_stl

        from server.chains.apex_core import prepare_belt_stl

        tris = _name_band_tris()
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "band.stl"
            _write_stl(src, tris)
            text, report, elapsed = _slice_prepared(src)
            prepped, _meta = prepare_belt_stl(src)
            sections = native_orthotic.sections_of(read_stl(prepped), 0.0)
            mirrored = Path(td) / "band_right.stl"
            _y_mirror_stl(src, mirrored)
            text_r, report_r, elapsed_r = _slice_prepared(mirrored)
            prepped_r, _meta_r = prepare_belt_stl(mirrored)
            sections_r = native_orthotic.sections_of(read_stl(prepped_r), 0.0)
        notches, millimetres, islands, extrude_leaks = _strict_travel_outside(text, sections)
        notches_r, millimetres_r, islands_r, extrude_leaks_r = _strict_travel_outside(text_r, sections_r)
        clips = _letter_notch_clips(text, sections)
        clips_r = _letter_notch_clips(text_r, sections_r)
        print(
            f"name_band L time={elapsed:.3f}s notches={notches} mm={millimetres:.3f} "
            f"islands={islands} clips={clips} extrude={extrude_leaks} foot={report['foot']} "
            f"R time={elapsed_r:.3f}s notches={notches_r} mm={millimetres_r:.3f} "
            f"islands={islands_r} clips={clips_r} foot={report_r['foot']}",
            flush=True,
        )
        self.assertEqual(report["foot"], "LEFT")
        self.assertEqual(report_r["foot"], "RIGHT")
        self.assertGreater(report["layers_with_holes"], 0)
        self.assertGreater(report_r["layers_with_holes"], 0)
        self.assertEqual(notches, 0, f"left travel left the outline ({millimetres:.2f} mm)")
        self.assertEqual(notches_r, 0, f"right travel left the outline ({millimetres_r:.2f} mm)")
        self.assertEqual(clips, 0, "left travel clipped a letter on the way across")
        self.assertEqual(clips_r, 0, "right travel clipped a letter on the way across")
        self.assertEqual(extrude_leaks, 0)
        self.assertEqual(extrude_leaks_r, 0)
        self.assertGreater(islands, 0, "leader-to-insole hops were removed")
        self.assertGreater(islands_r, 0, "leader-to-insole hops were removed")
        self.assertLess(elapsed, 15.0)
        self.assertLess(elapsed_r, 15.0)

    def test_belt_face_same_island_notch_stays_inside(self):
        """Same-island chords across belt-face letter counters.

        The production right-foot leaks are straight retracted travels whose
        ends sit on one island, so the island walk never runs. The 0.15 mm
        cover treats the thin stroke as inside, and the union walk cannot
        bridge a gap whose ends lie on the sole and the counter. Letters are
        generic frames (ABCDEFG) with counters, on the belt face, no name.
        A Y mirror puts that band at machine X about 110-146. Drawn straight,
        the inner-wall row crosses the strokes. Routed, it stays in the island.
        """
        from shapely.geometry import LineString
        from shapely.ops import unary_union

        from meshio import read_stl

        import native_orthotic

        from server.chains.apex_core import prepare_belt_stl

        tris = _belt_face_letter_tris()
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "belt.stl"
            _write_stl(src, tris)
            text, report, elapsed = _slice_prepared(src)
            prepped, _meta = prepare_belt_stl(src)
            sections = native_orthotic.sections_of(read_stl(prepped), 0.0)
            mirrored = Path(td) / "belt_right.stl"
            _y_mirror_stl(src, mirrored)
            text_r, report_r, elapsed_r = _slice_prepared(mirrored)
            prepped_r, _meta_r = prepare_belt_stl(mirrored)
            sections_r = native_orthotic.sections_of(read_stl(prepped_r), 0.0)
        _notches, _mm, islands, extrude_leaks = _strict_travel_outside(text, sections)
        _notches_r, _mm_r, islands_r, extrude_leaks_r = _strict_travel_outside(text_r, sections_r)
        same, same_mm = _same_island_leaks(text, sections)
        same_r, same_mm_r = _same_island_leaks(text_r, sections_r)
        band = _letter_band_box(sections_r)
        print(
            f"belt_face L time={elapsed:.3f}s same={same} mm={same_mm:.3f} "
            f"islands={islands} extrude={extrude_leaks} foot={report['foot']} "
            f"R time={elapsed_r:.3f}s same={same_r} mm={same_mm_r:.3f} "
            f"islands={islands_r} extrude={extrude_leaks_r} foot={report_r['foot']} "
            f"band_x={band[0]:.1f}-{band[1]:.1f} band_y={band[2]:.2f}-{band[3]:.2f}",
            flush=True,
        )
        self.assertEqual(report["foot"], "LEFT")
        self.assertEqual(report_r["foot"], "RIGHT")
        self.assertGreater(report["layers_with_holes"], 0)
        self.assertGreater(report_r["layers_with_holes"], 0)
        self.assertGreater(band[1] - band[0], 30.0, "letter band is not wide enough")
        self.assertLess(band[0], 115.0)
        self.assertGreater(band[1], 140.0)
        self.assertLess(band[2], 0.5, "letters are not on the belt face")
        self.assertGreater(band[3], 1.27, "letters do not cross the inner-wall row")
        layer = _letter_layer(sections_r)
        material = unary_union(layer["polys"])
        parts = list(material.geoms) if material.geom_type == "MultiPolygon" else [material]
        foot = max(parts, key=lambda poly: poly.area)
        self.assertGreaterEqual(len(parts), 8, "letter counters did not stay separate")
        xs = [coord[0] for ring in foot.interiors for coord in ring.coords]
        start, end = (min(xs) - 6.0, 1.27), (max(xs) + 6.0, 1.27)
        straight = LineString([start, end]).difference(material.buffer(0.05))
        straight_mm = 0.0 if straight.is_empty else float(straight.length)
        self.assertGreater(straight_mm, 0.5, "inner-wall chord no longer crosses the strokes")
        cache = native_orthotic._travel_cache(material, None)
        self.assertIs(native_orthotic._owner(cache, start), native_orthotic._owner(cache, end))
        path, kind = native_orthotic._connect(start, end, cache, foot)
        print(
            f"belt_face chord straight_out={straight_mm:.3f} mm routed_n={len(path)} kind={kind}",
            flush=True,
        )
        self.assertNotEqual(kind, "island", "a same-island chord was hopped")
        self.assertGreater(len(path), 2, "same-island notch chord was left straight")
        leaked = LineString(path).difference(material.buffer(0.05))
        outside = 0.0 if leaked.is_empty else float(leaked.length)
        self.assertLess(outside, 0.05, f"routed chord left the outline by {outside:.3f} mm")
        self.assertEqual(same, 0, f"left same-island travel left the outline ({same_mm:.2f} mm)")
        self.assertEqual(same_r, 0, f"right same-island travel left the outline ({same_mm_r:.2f} mm)")
        self.assertEqual(extrude_leaks, 0)
        self.assertEqual(extrude_leaks_r, 0)
        self.assertGreater(islands, 0, "leader-to-insole hops were removed")
        self.assertGreater(islands_r, 0, "leader-to-insole hops were removed")
        # The 0 mm assertions above are the routing gate. 25 s is the
        # production refusal. 17.5 s is this fixture's own speed budget.
        # Measured on the same host, main slices this foot in 16.3 s and the
        # visibility-graph rebuild took 18.2 s. A return to that cost fails
        # here without waiting for the production timeout.
        self.assertLess(elapsed, 25.0)
        self.assertLess(elapsed_r, 25.0)
        self.assertLess(elapsed, 17.5, "left belt-face fixture")
        self.assertLess(elapsed_r, 17.5, "right belt-face fixture")

    def test_first_belt_step_extrudes_on_the_belt(self):
        """The first printed layer is the first belt step, on the belt face.

        The fixture order's first section is a leader wedge, Y 0-0.92 at
        Z 0.651, about 27 mm². A half-bead inset erases it, so the file
        advances to Z 1.301 before extruding, and every early belt wall sits
        at Y 0.5. The stand-in is that wedge (30 mm across) plus the belt-face
        name band (letters ABCDEFG, counters, no name). The approved start
        extrudes at Z 0.651 with the belt row at Y 0.09 and the first layer
        at F600.
        """
        from shapely.ops import unary_union

        from meshio import read_stl

        import native_orthotic
        from constants import BELT_Y, plane_z

        from server.chains.apex_core import prepare_belt_stl

        with tempfile.TemporaryDirectory() as td:
            wedge_path = Path(td) / "wedge.stl"
            _write_stl(wedge_path, _belt_wedge_tris())
            placed, _meta = prepare_belt_stl(wedge_path)
            wedge_sections = native_orthotic.sections_of(read_stl(placed), 0.0)
            band_path = Path(td) / "band.stl"
            _write_stl(band_path, _belt_face_letter_tris())
            text, report, elapsed = _slice_prepared(band_path)
            band_placed, _meta_b = prepare_belt_stl(band_path)
            sections = native_orthotic.sections_of(read_stl(band_placed), 0.0)
        first = unary_union(wedge_sections[0]["polys"])
        self.assertEqual(wedge_sections[0]["index"], 1)
        self.assertAlmostEqual(wedge_sections[0]["c"], plane_z(1), places=3)
        self.assertLess(first.bounds[1], 0.02)
        self.assertAlmostEqual(first.bounds[3], 0.92, delta=0.02)
        self.assertAlmostEqual(first.area, 27.6, delta=1.0)
        for section in wedge_sections[:4]:
            plan = native_orthotic._plan_layer(section, bottom_shell=True)
            outer_y = [
                point[1]
                for feature, pts, _w, _s in plan["walls"]
                if feature == "outer"
                for point in pts
            ]
            self.assertTrue(outer_y, f"Z {section['c']:.3f} printed nothing")
            self.assertLessEqual(min(outer_y), BELT_Y + 0.02)
        layers = _layer_extrusions(text)
        printed = [(z, moves) for z, moves in layers if moves]
        self.assertTrue(printed, "no extrusion")
        first_z, first_moves = printed[0]
        print(
            f"belt_start Z={first_z:.3f} F={first_moves[0][3]} "
            f"ymin={[round(min(m[1] for m in moves), 3) for _z, moves in printed[:4]]} "
            f"time={elapsed:.3f}s holes={report['layers_with_holes']}",
            flush=True,
        )
        self.assertAlmostEqual(first_z, plane_z(1), places=3)
        self.assertEqual(first_moves[0][3], 600)
        for z, moves in printed[:4]:
            section = next(item for item in sections if abs(item["c"] - z) < 0.01)
            material = unary_union(section["polys"])
            self.assertLess(material.bounds[1], 0.02, f"Z {z:.3f} is not on the belt")
            self.assertLessEqual(min(move[1] for move in moves), 0.12)
        e_sum = sum(move[2] for move in first_moves)
        length = sum(move[4] for move in first_moves)
        e_per_mm = e_sum / length
        print(f"belt_start E/mm={e_per_mm:.4f} path={length:.2f}", flush=True)
        self.assertGreater(length, 1.0)
        self.assertAlmostEqual(e_per_mm, 0.1724, delta=0.005)
        notch_back = False
        for z, moves in printed:
            ys = [move[1] for move in moves]
            if min(ys) <= 0.12 and any(0.95 < y < 1.15 for y in ys):
                notch_back = True
                break
        self.assertTrue(notch_back, "letter notches were pulled down onto the belt")
        self.assertGreater(report["layers_with_holes"], 0)
        self.assertEqual(_infill_in_holes(text, sections), 0)
        self.assertEqual(report["outside_segments"], 0)
        self.assertLess(elapsed, 12.0)

    def test_inner_wall_row_notch_is_not_an_island_hop(self):
        """Production-class chord: both ends on the inner-wall row, across letter notches.

        The ends sit on two letter counters, so the planner marks the chord as
        an island hop and never walks it. The counters are engraved in one
        foot, and the straight segment leaves that foot. Letters are frames,
        not a name. The travel cache is warmed before the connect, the same
        order a later travel on the layer sees. The chord is long enough to
        retract.
        """
        from shapely.geometry import LineString, Point, box
        from shapely.ops import unary_union

        import native_orthotic
        from native_validate import motion_defects

        material = _inner_wall_notch_polygon()
        # Layer 352 and layer 204, belt frame. Both ends are on counters.
        chords = (
            ((114.274, 1.27), (146.003, 1.27)),
            ((119.741, 0.50), (144.916, 1.27)),
        )
        cache = native_orthotic._travel_cache(material, None)
        native_orthotic._notch_zone(cache)
        native_orthotic._notch_zone(cache)
        foot = max(cache["components"], key=lambda poly: poly.area)
        for start, end in chords:
            straight = LineString([start, end])
            raw = straight.difference(material)
            raw_mm = 0.0 if raw.is_empty else float(raw.length)
            self.assertGreater(raw_mm, 0.501, "chord no longer leaves the raw outline")
            self.assertGreater(straight.length, native_orthotic.TRAVEL_LIMIT_MM)
            self.assertLess(float(Point(start).distance(foot)), 0.55)
            self.assertLess(float(Point(end).distance(foot)), 0.55)
            self.assertIsNot(
                native_orthotic._owner(cache, start),
                native_orthotic._owner(cache, end),
                "ends are no longer on two counters",
            )
            path, kind = native_orthotic._connect(start, end, cache, foot)
            leaked = LineString(path).difference(material)
            outside = 0.0 if leaked.is_empty else float(leaked.length)
            print(
                f"inner_wall ({start[0]:.3f},{start[1]:.2f})->({end[0]:.3f},{end[1]:.2f}) "
                f"straight_out={raw_mm:.3f} kind={kind} n={len(path)} out={outside:.3f}",
                flush=True,
            )
            self.assertGreater(len(path), 2, "same-foot notch chord was left as one segment")
            self.assertLessEqual(outside, 0.501, f"walked chord left the outline by {outside:.3f} mm")
            self.assertEqual(motion_defects(_one_move(path), [material], [None], island_hops=True)["outside"], 0)
            straight_motion = motion_defects(_one_move([start, end]), [material], [None], island_hops=True)
            self.assertGreater(straight_motion["outside"], 0)
        hopped = unary_union([material, box(200, 2, 216, 12)])
        hop_cache = native_orthotic._travel_cache(hopped, None)
        native_orthotic._notch_zone(hop_cache)
        hop, hop_kind = native_orthotic._connect((208.0, 7.0), (100.0, 40.0), hop_cache)
        self.assertEqual(hop_kind, "island")
        self.assertEqual(len(hop), 2, "a leader hop was walked")

    def test_order_like_slice_fits_budget_and_notches_stay_inside(self):
        """126k-triangle stand-in for a named order, both feet.

        Quiet 4-vCPU measurement after the section and travel-cache work was
        7.8 s (12.2 s before it). The bound is 12 s, the existing speed
        regression. Launch accepts 17–18 s: the production fallback default
        is 25 s (`VS_APEX_CORE_NATIVE_TIMEOUT_S`), not this assert.

        Travel is checked against the outline grown by 0.05 mm. A segment
        whose ends lie in two disjoint loops is an island hop and is allowed.
        A leak that only touches an endpoint already outside the outline is
        the offset-corner stub the 0.55 mm loop ownership allows; this mesh
        has 30 of those, 3.49 mm, on both the old and new slicer. A chord
        through a notch is not that stub. The shallow-notch test above is
        the one that fails if the 0.15 mm cover comes back.
        """
        from meshio import read_stl

        import native_orthotic

        sample = read_stl(self.SAMPLE)
        tris = _order_like_tris(sample)
        self.assertGreater(len(tris), 120_000)
        self.assertLess(len(tris), 140_000)
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "order.stl"
            _write_stl(src, tris)
            text, report, elapsed = _slice_prepared(src)
            from server.chains.apex_core import prepare_belt_stl

            prepped, _meta = prepare_belt_stl(src)
            sections = native_orthotic.sections_of(read_stl(prepped), 0.0)
            mirrored = Path(td) / "order_right.stl"
            _y_mirror_stl(src, mirrored)
            text_r, report_r, elapsed_r = _slice_prepared(mirrored)
            prepped_r, _meta_r = prepare_belt_stl(mirrored)
            sections_r = native_orthotic.sections_of(read_stl(prepped_r), 0.0)
        notches, millimetres, islands, extrude_leaks = _strict_travel_outside(text, sections)
        notches_r, millimetres_r, islands_r, extrude_leaks_r = _strict_travel_outside(text_r, sections_r)
        print(
            f"order_like tris={len(tris)} L time={elapsed:.3f}s notches={notches} "
            f"mm={millimetres:.3f} islands={islands} extrude={extrude_leaks} "
            f"holes={report['layers_with_holes']} outside={report['outside_segments']} "
            f"R time={elapsed_r:.3f}s notches={notches_r} mm={millimetres_r:.3f} "
            f"islands={islands_r} foot={report_r['foot']}",
            flush=True,
        )
        self.assertLess(elapsed, 12.0, "synthetic order slice missed the 12 s CI target")
        self.assertLess(elapsed_r, 12.0, "mirrored order slice missed the 12 s CI target")
        self.assertEqual(report["foot"], "LEFT")
        self.assertEqual(report_r["foot"], "RIGHT")
        self.assertEqual(report["outside_segments"], 0)
        self.assertEqual(report_r["outside_segments"], 0)
        self.assertGreater(report["layers_with_holes"], 0)
        self.assertGreater(report_r["layers_with_holes"], 0)
        self.assertEqual(notches, 0, f"left travel left the outline ({millimetres:.2f} mm)")
        self.assertEqual(notches_r, 0, f"right travel left the outline ({millimetres_r:.2f} mm)")
        self.assertEqual(extrude_leaks, 0)
        self.assertEqual(extrude_leaks_r, 0)
        self.assertGreater(islands, 0, "leader-to-insole hops were removed")
        self.assertGreater(islands_r, 0, "leader-to-insole hops were removed")
        self.assertIn("G1 E-1.5 F1800", text)
        self.assertIn("G1 E-1.5 F1800", text_r)
        outer_f, infill_f = _feature_feeds(text)
        self.assertIn(2100, outer_f)
        self.assertIn(3600, infill_f)


def _subdivide(tris, levels: int):
    """Midpoint split. Four levels turn the 24-triangle leader into 6,144."""
    tris = [tuple(tuple(float(v) for v in point) for point in tri) for tri in tris]
    for _level in range(levels):
        nxt = []
        for a, b, c in tris:
            ab = tuple((a[i] + b[i]) / 2.0 for i in range(3))
            bc = tuple((b[i] + c[i]) / 2.0 for i in range(3))
            ca = tuple((c[i] + a[i]) / 2.0 for i in range(3))
            nxt.extend(((a, ab, ca), (b, bc, ab), (c, ca, bc), (ab, bc, ca)))
        tris = nxt
    return tris


def _partial_outside(path, poly) -> int:
    """Segments that are partly inside the outline and partly outside it."""
    from shapely.geometry import LineString

    clips = 0
    for start, end in zip(path, path[1:]):
        line = LineString([start, end])
        if line.length < 1e-4:
            continue
        leaked = line.difference(poly.buffer(0.05))
        if leaked.is_empty:
            continue
        length = float(leaked.length)
        if length > 0.2 and length < 0.7 * line.length:
            clips += 1
    return clips


def _stroke_boxes(x0, y0, x1, y1, thick, z0, z1):
    """Four bars of an engraved letter frame. The counter is the sole left inside."""
    return (
        _box_tris(x0, y0, z0, x1, y0 + thick, z1)
        + _box_tris(x0, y1 - thick, z0, x1, y1, z1)
        + _box_tris(x0, y0, z0, x0 + thick, y1, z1)
        + _box_tris(x1 - thick, y0, z0, x1, y1, z1)
    )


def _inner_wall_notch_polygon():
    """Right-foot outline, letters ABCDEFG, notches 2 mm deep on the belt face.

    The production inner-wall chord (114.274, 1.27)->(146.003, 1.27) and the
    diagonal (119.741, 0.50)->(144.916, 1.27) each end on a letter counter,
    0.18 mm from the foot. Middle slits are the other letters. No patient name.
    """
    from shapely.geometry import box
    from shapely.ops import unary_union

    sole = box(90, 0, 190, 80)
    notches = [
        box(114.274 - 0.18, -0.01, 117.2, 2.0),
        box(119.741 - 0.18, -0.01, 122.6, 2.0),
        box(125.2, -0.01, 125.7, 2.0),
        box(129.2, -0.01, 129.7, 2.0),
        box(133.2, -0.01, 133.7, 2.0),
        box(137.2, -0.01, 137.7, 2.0),
        box(144.916 - 0.18, -0.01, 146.003 + 0.18, 2.0),
    ]
    foot = sole.difference(unary_union(notches))
    counters = [
        box(114.274, 1.05, 116.9, 1.55),
        box(119.741, 0.30, 122.3, 0.85),
        box(144.916, 1.05, 146.003, 1.55),
    ]
    return unary_union([foot] + counters)


def _one_move(path) -> str:
    lines = [";LAYER_CHANGE", "G1 Z1.000 F12720"]
    for x, y in path:
        lines.append(f"G1 X{x:.3f} Y{y:.3f} F12720")
    return "\n".join(lines)


def _layer_extrusions(text):
    """Per ;Z block, extruding moves as (x, y, e, f, dist_mm)."""
    import math

    layers = []
    z = None
    moves = []
    px = py = None
    for raw in text.splitlines():
        if raw.startswith(";Z:"):
            if z is not None:
                layers.append((z, moves))
            z = round(float(raw.split(":", 1)[1]), 3)
            moves = []
            continue
        code = raw.split(";", 1)[0].strip()
        if not code.startswith("G0") and not code.startswith("G1"):
            continue
        words = {}
        for word in code.split():
            if word and word[0] in "XYZEF" and len(word) > 1:
                try:
                    words[word[0]] = float(word[1:])
                except ValueError:
                    continue
        if "X" not in words and "Y" not in words:
            continue
        x = words.get("X", px)
        y = words.get("Y", py)
        if x is None or y is None:
            continue
        dist = 0.0 if px is None else math.hypot(x - px, y - py)
        if z is not None and "E" in words and "X" in words and "Y" in words and dist > 1e-6:
            moves.append((x, y, words["E"], words.get("F"), dist))
        px, py = x, y
    if z is not None:
        layers.append((z, moves))
    return layers


def _belt_wedge_tris():
    """30 mm across, on the belt. Plane 1 is Y 0-0.92, about 27 mm².

    Same height as the fixture order's leader wedge. No name, no letter.
    """
    return _box_tris(0.0, 0.0, 0.2, 40.0, 30.0, 8.0)


def _belt_face_letter_tris():
    """Sole, heel, one-sided arch, separate leader, seven letters on the belt face.

    Each letter is a frame (ABCDEFG, not a name). The counter is the sole left
    inside the frame. The side stroke is 0.22 mm, thin enough that a 0.15 mm
    cover hides it, and the frame is tall enough that the stroke loop survives
    the 0.5 mm² section filter. Raw Y is chosen so a Y mirror lands the band
    near machine X 110-146, at machine Y 0.30-2.60. Nothing here is a patient.
    """
    import math

    sole = _subdivide(_box_tris(0.0, 0.0, 0.2, 120.0, 80.0, 6.4), 2)
    heel = _box_tris(2.0, 2.0, 6.6, 24.0, 70.0, 12.0)
    arch = _box_tris(40.0, 0.4, 6.5, 70.0, 12.0, 10.5)
    leader = _box_tris(90.0, 86.0, 0.5, 112.0, 100.0, 5.2)
    letters = []
    raw_y = 20.0
    stroke = 0.22
    thick_z = stroke / math.sqrt(2)
    z_lo = 0.30 / math.sqrt(2) + 0.2
    z_hi = 2.60 / math.sqrt(2) + 0.2
    for _letter in "ABCDEFG":
        raw_y1 = raw_y + 4.2
        letters.extend(_box_tris(26.0, raw_y, z_lo, 40.0, raw_y1, z_lo + thick_z))
        letters.extend(_box_tris(26.0, raw_y, z_hi - thick_z, 40.0, raw_y1, z_hi))
        letters.extend(_box_tris(26.0, raw_y, z_lo, 40.0, raw_y + stroke, z_hi))
        letters.extend(_box_tris(26.0, raw_y1 - stroke, z_lo, 40.0, raw_y1, z_hi))
        raw_y = raw_y1 + 1.15
    return sole + heel + arch + leader + letters


def _letter_layer(sections):
    """A belt layer whose foot polygon has every letter hole and the counters."""
    from shapely.ops import unary_union

    found = None
    for section in sections:
        material = unary_union(section["polys"])
        parts = list(material.geoms) if material.geom_type == "MultiPolygon" else [material]
        if len(parts) < 8:
            continue
        foot = max(parts, key=lambda poly: poly.area)
        if len(foot.interiors) >= 7:
            found = section
    if found is None:
        raise AssertionError("belt-face letters did not section as holes with counters")
    return found


def _letter_band_box(sections):
    """Machine bounds of the letter holes on the foot. (min_x, max_x, min_y, max_y)."""
    from shapely.ops import unary_union

    layer = _letter_layer(sections)
    material = unary_union(layer["polys"])
    parts = list(material.geoms) if material.geom_type == "MultiPolygon" else [material]
    foot = max(parts, key=lambda poly: poly.area)
    xs = [coord[0] for ring in foot.interiors for coord in ring.coords]
    ys = [coord[1] for ring in foot.interiors for coord in ring.coords]
    return min(xs), max(xs), min(ys), max(ys)


def _name_band_tris():
    """Sole, heel, one-sided arch, separate leader, three letter frames on one band.

    The frames share a raw-X span so one belt layer cuts every letter. Nothing
    here is a patient name or a scan.
    """
    sole = _subdivide(_box_tris(0.0, 0.0, 0.2, 120.0, 80.0, 6.4), 2)
    heel = _box_tris(2.0, 2.0, 6.6, 24.0, 70.0, 12.0)
    arch = _box_tris(40.0, 0.4, 6.5, 70.0, 12.0, 10.5)
    leader = _box_tris(90.0, 86.0, 0.5, 112.0, 100.0, 5.2)
    letters = []
    for x0 in (48.0, 66.0, 84.0):
        letters.extend(_stroke_boxes(x0, 28.0, x0 + 12.0, 52.0, 1.8, 0.8, 3.2))
    return sole + heel + arch + leader + letters


def _letter_notch_clips(text: str, sections) -> int:
    """Travels that are mostly inside the outline and still cut a letter hole.

    A hop that is the gap between two loops is almost entirely outside, and is
    not counted. A 25 mm chord with 1 mm of it in a name notch is.
    """
    from collections import defaultdict

    from shapely.geometry import LineString
    from shapely.ops import unary_union

    z = None
    pos = None
    segs = defaultdict(list)
    for raw in text.splitlines():
        if raw.startswith(";Z:"):
            z = round(float(raw.split(":", 1)[1]), 3)
            continue
        code = raw.split(";", 1)[0].strip()
        if not code.startswith("G0") and not code.startswith("G1"):
            continue
        words = {}
        for part in code.split():
            if len(part) > 1 and part[0] in "XYZE":
                try:
                    words[part[0]] = float(part[1:])
                except ValueError:
                    continue
        if "X" not in words and "Y" not in words:
            continue
        if pos is None:
            if "X" in words and "Y" in words:
                pos = (words["X"], words["Y"])
            continue
        nxt = (words.get("X", pos[0]), words.get("Y", pos[1]))
        if z is not None and not ("E" in words and words["E"] > 0):
            segs[z].append((pos, nxt))
        pos = nxt
    by_z = {round(section["c"], 3): unary_union(section["polys"]) for section in sections}
    clips = 0
    for height, poly in by_z.items():
        if poly is None or poly.is_empty:
            continue
        parts = list(poly.geoms) if poly.geom_type == "MultiPolygon" else [poly]
        holes = []
        for part in parts:
            for ring in part.interiors:
                holes.append(LineString(ring.coords).buffer(2.1))
        if not holes:
            continue
        zone = unary_union(holes)
        for start, end in segs.get(height, ()):
            line = LineString([start, end])
            if line.length < 1.0:
                continue
            leaked = line.difference(poly.buffer(0.05))
            if leaked.is_empty:
                continue
            length = float(leaked.length)
            if length <= 0.2 or length >= 0.7 * line.length:
                continue
            if leaked.intersection(zone).is_empty:
                continue
            clips += 1
    return clips


def _order_like_tris(sample_tris):
    """Sample insole, overlapping OrthoCAD leader, engraved E. About 126k triangles."""
    pts = sample_tris.reshape(-1, 3)
    toe = float(pts[:, 0].max())
    cx = float((pts[:, 0].min() + pts[:, 0].max()) / 2.0)
    yc = -11.5
    bridge = [(toe - 3, yc - 7.5), (toe, yc - 7.5), (toe, yc + 7.5), (toe - 3, yc + 7.5)]
    block = [(toe - 1, yc - 10), (toe + 19, yc - 15), (toe + 19, yc + 15), (toe - 1, yc + 10)]
    leader = _subdivide(_prism(bridge, 0.05, 10.0) + _prism(block, 0.05, 10.0), 4)
    x = cx - 20.0
    letter = [
        (x, -6),
        (x + 14, -6),
        (x + 14, -2),
        (x + 4, -2),
        (x + 4, -1),
        (x + 10, -1),
        (x + 10, 3),
        (x + 4, 3),
        (x + 4, 4),
        (x + 14, 4),
        (x + 14, 8),
        (x, 8),
    ]
    engraved = _subdivide(_prism(letter, 1.0, 3.2), 5)
    foot = [tuple(tuple(float(v) for v in point) for point in tri) for tri in sample_tris]
    return foot + leader + engraved


def _strict_travel_outside(text: str, sections):
    """Travel outside the outline by more than 0.05 mm, island hops aside.

    An island hop has its ends in two disjoint loops, each end within 0.55 mm
    of a different component. Those are the leader-to-insole travels. Returns
    (notch_count, millimetres, island_hops, extrude_leaks).
    """
    from collections import defaultdict

    from shapely.geometry import LineString, Point
    from shapely.ops import unary_union

    z = None
    pos = None
    segs = defaultdict(list)
    extrude = defaultdict(list)
    for raw in text.splitlines():
        if raw.startswith(";Z:"):
            z = round(float(raw.split(":", 1)[1]), 3)
            continue
        code = raw.split(";", 1)[0].strip()
        if not code.startswith("G0") and not code.startswith("G1"):
            continue
        words = {}
        for part in code.split():
            if len(part) > 1 and part[0] in "XYZE":
                try:
                    words[part[0]] = float(part[1:])
                except ValueError:
                    continue
        if "X" not in words and "Y" not in words:
            continue
        if pos is None:
            if "X" in words and "Y" in words:
                pos = (words["X"], words["Y"])
            continue
        nxt = (words.get("X", pos[0]), words.get("Y", pos[1]))
        if z is not None:
            if "E" in words and words["E"] > 0:
                extrude[z].append((pos, nxt))
            else:
                segs[z].append((pos, nxt))
        pos = nxt
    by_z = {round(section["c"], 3): unary_union(section["polys"]) for section in sections}
    notches = 0
    millimetres = 0.0
    islands = 0
    extrude_leaks = 0
    for height, poly in by_z.items():
        if poly is None or poly.is_empty:
            continue
        grown = poly.buffer(0.05)
        parts = list(poly.geoms) if poly.geom_type == "MultiPolygon" else [poly]
        covers = [part.buffer(0.55) for part in parts]

        def owner(pt, covers=covers):
            point = Point(pt)
            for index, cover in enumerate(covers):
                if cover.covers(point):
                    return index
            return None

        for start, end in extrude.get(height, ()):
            line = LineString([start, end])
            if line.length < 1e-4 or grown.covers(line):
                continue
            leaked = line.difference(grown)
            if not leaked.is_empty and float(leaked.length) > 0.05:
                extrude_leaks += 1
        for start, end in segs.get(height, ()):
            line = LineString([start, end])
            if line.length < 1e-4 or grown.covers(line):
                continue
            leaked = line.difference(grown)
            if leaked.is_empty or float(leaked.length) <= 0.05:
                continue
            left = owner(start)
            right = owner(end)
            if left is not None and right is not None and left != right:
                islands += 1
                continue
            start_out = float(Point(start).distance(poly)) > 0.02
            end_out = float(Point(end).distance(poly)) > 0.02
            kept = 0.0
            for piece in _line_pieces(leaked):
                if piece.length <= 0.05:
                    continue
                if start_out and float(piece.distance(Point(start))) <= 0.05:
                    continue
                if end_out and float(piece.distance(Point(end))) <= 0.05:
                    continue
                kept += float(piece.length)
            if kept <= 0.05:
                continue
            notches += 1
            millimetres += kept
    return notches, millimetres, islands, extrude_leaks


def _same_island_leaks(text: str, sections):
    """Same-island travels that leave the outline, using the planner's owner.

    A 0.55 mm cover swallows a 0.22 mm letter stroke, so the two ends of a
    hop across that stroke look like one island. The planner's owner does
    not: 0.2 mm cover, else the nearest loop within 0.55 mm. Those hops stay
    straight. This counts only a chord whose ends the planner puts on one loop.
    """
    import native_orthotic
    from collections import defaultdict

    from shapely.geometry import LineString, Point
    from shapely.ops import unary_union

    z = None
    pos = None
    segs = defaultdict(list)
    for raw in text.splitlines():
        if raw.startswith(";Z:"):
            z = round(float(raw.split(":", 1)[1]), 3)
            continue
        code = raw.split(";", 1)[0].strip()
        if not code.startswith("G0") and not code.startswith("G1"):
            continue
        words = {}
        for part in code.split():
            if len(part) > 1 and part[0] in "XYZE":
                try:
                    words[part[0]] = float(part[1:])
                except ValueError:
                    continue
        if "X" not in words and "Y" not in words:
            continue
        if pos is None:
            if "X" in words and "Y" in words:
                pos = (words["X"], words["Y"])
            continue
        nxt = (words.get("X", pos[0]), words.get("Y", pos[1]))
        if z is not None and not ("E" in words and words["E"] > 0):
            segs[z].append((pos, nxt))
        pos = nxt
    by_z = {round(section["c"], 3): unary_union(section["polys"]) for section in sections}
    count = 0
    millimetres = 0.0
    for height, poly in by_z.items():
        if poly is None or poly.is_empty:
            continue
        grown = poly.buffer(0.05)
        cache = native_orthotic._travel_cache(poly, None)
        for start, end in segs.get(height, ()):
            line = LineString([start, end])
            if line.length < 1e-4 or grown.covers(line):
                continue
            if native_orthotic._same_island(cache, start, end) is None:
                continue
            leaked = line.difference(grown)
            if leaked.is_empty:
                continue
            start_out = float(Point(start).distance(poly)) > 0.02
            end_out = float(Point(end).distance(poly)) > 0.02
            kept = 0.0
            for piece in _line_pieces(leaked):
                if piece.length <= 0.05:
                    continue
                if start_out and float(piece.distance(Point(start))) <= 0.05:
                    continue
                if end_out and float(piece.distance(Point(end))) <= 0.05:
                    continue
                kept += float(piece.length)
            if kept <= 0.05:
                continue
            count += 1
            millimetres += kept
    return count, millimetres


def _line_pieces(geom):
    if geom is None or geom.is_empty:
        return []
    if geom.geom_type == "LineString":
        return [geom]
    if geom.geom_type == "MultiLineString":
        return list(geom.geoms)
    if geom.geom_type == "GeometryCollection":
        pieces = []
        for part in geom.geoms:
            pieces.extend(_line_pieces(part))
        return pieces
    return []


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


def _sparse_infill_by_z(gcode: str) -> dict:
    """Sparse-infill centerlines keyed by the layer Z comment."""
    z = None
    feature = ""
    pos = None
    layers = {}
    for raw in gcode.splitlines():
        if raw.startswith(";TYPE:"):
            feature = raw.split(":", 1)[1].strip()
            continue
        if raw.startswith(";Z:"):
            z = round(float(raw.split(":", 1)[1]), 3)
            continue
        code = raw.split(";", 1)[0].strip()
        if not code.startswith("G1"):
            continue
        words = {}
        for part in code.split():
            if len(part) > 1 and part[0] in "XYZE":
                try:
                    words[part[0]] = float(part[1:])
                except ValueError:
                    continue
        if pos is None:
            if "X" in words and "Y" in words:
                pos = (words["X"], words["Y"])
            continue
        nxt = (words.get("X", pos[0]), words.get("Y", pos[1]))
        if feature == "Sparse infill" and words.get("E", 0.0) > 0 and z is not None:
            layers.setdefault(z, []).append((pos, nxt))
        pos = nxt
    return layers


def _fragment_anchor(layers: dict):
    """One gyroid point on a pad layer, just past the pad's placed-Y end.

    The pad used with this anchor occupies placed Y 70–110 and belt planes
    through about 116. The anchor has to share one of those planes or the
    modifier section loop stops before it.
    """
    best = None
    for plane, pairs in layers.items():
        if not 80.0 <= plane <= 114.0:
            continue
        for start, end in pairs:
            span = math.hypot(end[0] - start[0], end[1] - start[1])
            if span < 0.45:
                continue
            mid = ((start[0] + end[0]) / 2.0, (start[1] + end[1]) / 2.0)
            placed_y = plane - mid[1] / math.sqrt(2.0)
            if 69.0 <= placed_y <= 111.0:
                continue
            key = (plane, round(mid[0], 3), round(mid[1], 3))
            if best is None or key < best[0]:
                best = (key, plane, mid, placed_y)
    if best is None:
        raise AssertionError("no gyroid point outside the pad on a shared belt plane")
    return best[1], best[2], best[3]


def _fragment_raw_box(length, shift, plane, mid, placed_y, side):
    """Raw box whose placed section is a ``side`` square on ``mid``.

    This mesh's toe-first placement sends raw X to ``length - placed Y`` and
    raw Y to ``shift - placed X``. The square's area is ``side * side``.
    """
    half = side / 2.0
    dy = side / math.sqrt(2.0)
    y0, y1 = placed_y - dy / 2.0, placed_y + dy / 2.0
    z0, z1 = (plane - y1) - 0.15, (plane - y0) + 0.15
    x0, x1 = mid[0] - half, mid[0] + half
    return (length - y1, shift - x1, z0, length - y0, shift - x0, z1)


def _fragment_polygon(modifier_tris, plane):
    """The modifier component on ``plane`` whose placed Y span is the fragment."""
    import numpy as np

    import native_orthotic

    shells = native_orthotic._shells(np.asarray(modifier_tris, dtype=float))
    for shell in shells:
        points = shell.reshape(-1, 3)
        if float(points[:, 1].max() - points[:, 1].min()) > 20.0:
            continue
        for section in native_orthotic.sections_of(shell, 0.0):
            if abs(section["c"] - plane) > 0.05:
                continue
            if section["polys"]:
                return max(section["polys"], key=lambda poly: poly.area)
    return None


def _sparse_lines_in(gcode: str, poly, plane):
    """Sparse infill of one layer clipped to ``poly``."""
    from shapely.geometry import LineString
    from shapely.ops import unary_union

    pairs = _sparse_infill_by_z(gcode).get(round(plane, 3), [])
    if not pairs:
        return LineString()
    return unary_union([LineString(pair) for pair in pairs]).intersection(poly)


def _extrusion_paths(gcode: str) -> list[str]:
    """Motion and extrusion lines. Comments and blank lines are not the path."""
    kept = []
    for raw in gcode.splitlines():
        line = raw.split(";", 1)[0].strip()
        if not line:
            continue
        head = line.split()[0]
        if head in ("G0", "G1", "G2", "G3", "G90", "G91", "M82", "M83"):
            kept.append(line)
    return kept


def _extruding_lines(gcode: str) -> list[str]:
    """G1 lines that deposit plastic. Travel is not included."""
    return [line for line in _extrusion_paths(gcode) if line.startswith("G1") and " E" in line]


def _path_difference(left: list[str], right: list[str]) -> str | None:
    """First differing line, without difflib. Equal lists return None."""
    if left == right:
        return None
    count = min(len(left), len(right))
    for index in range(count):
        if left[index] != right[index]:
            return (
                f"first difference at line {index + 1}\n"
                f" current: {left[index]}\n"
                f" base:    {right[index]}"
            )
    return f"line count {len(left)} vs {len(right)}"


def _travel_lines(gcode: str) -> list[str]:
    """Non-extruding motion. A softer element must not add any."""
    return [line for line in _extrusion_paths(gcode) if line.startswith("G1") and " E" not in line]


def _centerline_gap(modified: str, base: str) -> float:
    """Sparse centerline length that is more than 0.002 mm off the other file.

    One layer at a time, so the comparison does not build one mesh-wide union.
    A boundary split that stays on the original segment contributes nothing.
    A vertex rounded onto the 0.001 mm grid still lies inside the 0.002 mm band.
    """
    from shapely.geometry import LineString
    from shapely.ops import unary_union

    left = _sparse_infill_by_z(modified)
    right = _sparse_infill_by_z(base)

    def field(pairs):
        geoms = [LineString(pair) for pair in pairs if pair[0] != pair[1]]
        if not geoms:
            return None
        return unary_union(geoms)

    gap = 0.0
    for height in set(left) | set(right):
        a = field(left.get(height, []))
        b = field(right.get(height, []))
        if a is None and b is None:
            continue
        if a is None or b is None:
            gap += 0.0 if a is None else float(a.length)
            gap += 0.0 if b is None else float(b.length)
            continue
        extra = a.difference(b.buffer(0.002))
        missing = b.difference(a.buffer(0.002))
        if not extra.is_empty:
            gap += float(extra.length)
        if not missing.is_empty:
            gap += float(missing.length)
    return gap


def _seam_gap(gcode: str, part_tris, mod_tris) -> dict:
    """Distance from the shared pad cut to each gyroid field.

    ``reach_*`` is the closest a field comes to that cut. ``max_gap_mm`` is
    the largest sum of the two distances along the cut.
    """
    import numpy as np
    import shapely

    from server.region_infill import (
        SPARSE_INSET_MM,
        _bottom_shell_zs,
        _layer_heights,
        _polygonal,
        _segments_on,
        _sparse_interior,
        parse_sparse_segments,
        section_machine_polygon,
    )

    segments = parse_sparse_segments(gcode, 0.0)
    shells = _bottom_shell_zs(gcode)
    reach_in = None
    reach_out = None
    max_gap = 0.0
    samples = 0
    for height in _layer_heights(gcode, segments):
        if height in shells:
            continue
        sparse = _sparse_interior(section_machine_polygon(part_tris, height, 0.0), SPARSE_INSET_MM)
        mod = section_machine_polygon(mod_tris, height, 0.0)
        if sparse.is_empty or mod.is_empty:
            continue
        inside = _polygonal(sparse.intersection(mod))
        outside = _polygonal(sparse.difference(mod))
        if inside.is_empty or outside.is_empty or inside.area < 1.0 or outside.area < 1.0:
            continue
        shared = inside.boundary.intersection(outside.boundary.buffer(0.08))
        if shared.is_empty or shared.length < 1.0:
            continue
        coords = []
        for seg in _segments_on(segments, height):
            coords.append([(float(seg["gx0"]), float(seg["gy0"])), (float(seg["gx1"]), float(seg["gy1"]))])
        if not coords:
            continue
        lines = shapely.linestrings(np.asarray(coords, dtype=np.float64))
        inside_lines = shapely.union_all(shapely.intersection(lines, inside))
        outside_lines = shapely.union_all(shapely.intersection(lines, outside))
        if inside_lines is None or outside_lines is None or inside_lines.is_empty or outside_lines.is_empty:
            continue
        for distance in np.arange(0.0, float(shared.length), 2.0):
            point = shared.interpolate(float(distance))
            near_in = float(shapely.distance(point, inside_lines))
            near_out = float(shapely.distance(point, outside_lines))
            reach_in = near_in if reach_in is None else min(reach_in, near_in)
            reach_out = near_out if reach_out is None else min(reach_out, near_out)
            max_gap = max(max_gap, near_in + near_out)
            samples += 1
    return {
        "max_gap_mm": max_gap,
        "reach_in_mm": 1e9 if reach_in is None else reach_in,
        "reach_out_mm": 1e9 if reach_out is None else reach_out,
        "samples": samples,
    }


def _curved_forefoot_tris(length: float = 239.0, crown: float = 0.25):
    """Public stand-in for a belt insole with a thin, tapering forefoot.

    About 239 mm long. The toe is a few millimetres thick and the crown is
    lower at the edges than on the centre line. A flange on one side makes
    the arch distinct enough for the handedness check. There is no engraved
    name and no leader block.
    """
    nx, ny = 36, 8
    columns = []
    for i in range(nx + 1):
        raw_x = length * i / nx
        placed_y = length - raw_x
        if placed_y < 55:
            base = 22 + 12 * placed_y / 55
        elif placed_y < 140:
            base = 34 + 8 * (placed_y - 55) / 85
        else:
            base = 42 - 8 * (placed_y - 140) / 99
        neg, pos = base * 0.8, base * 1.15
        if placed_y < 40:
            thickness = 2.2 + 1.6 * placed_y / 40
        elif placed_y < 90:
            thickness = 3.8 + 7.0 * (placed_y - 40) / 50
        elif placed_y < 160:
            thickness = 10.8 + 5 * (placed_y - 90) / 70
        else:
            thickness = 15.8 + 3 * (placed_y - 160) / 79
        row = []
        for j in range(ny + 1):
            side = -1 + 2 * j / ny
            y = side * (neg if side < 0 else pos)
            zt = max(1.7, thickness * (1 - crown * side * side))
            if 80 < placed_y < 175 and side > 0.4:
                zt += 14 * ((side - 0.4) / 0.6) * math.sin(math.pi * (placed_y - 80) / 95)
            row.append((raw_x, y, zt))
        columns.append(row)
    tris = []

    def quad(a, b, c, d):
        tris.append((a, b, c))
        tris.append((a, c, d))

    for i in range(nx):
        for j in range(ny):
            b00 = (columns[i][j][0], columns[i][j][1], 0.0)
            b10 = (columns[i + 1][j][0], columns[i + 1][j][1], 0.0)
            b11 = (columns[i + 1][j + 1][0], columns[i + 1][j + 1][1], 0.0)
            b01 = (columns[i][j + 1][0], columns[i][j + 1][1], 0.0)
            quad(b00, b01, b11, b10)
            quad(columns[i][j], columns[i + 1][j], columns[i + 1][j + 1], columns[i][j + 1])
        sole0 = (columns[i][0][0], columns[i][0][1], 0.0)
        sole1 = (columns[i + 1][0][0], columns[i + 1][0][1], 0.0)
        quad(sole0, sole1, columns[i + 1][0], columns[i][0])
        top0 = (columns[i][ny][0], columns[i][ny][1], 0.0)
        top1 = (columns[i + 1][ny][0], columns[i + 1][ny][1], 0.0)
        quad(top0, columns[i][ny], columns[i + 1][ny], top1)
    for j in range(ny):
        heel0 = (columns[nx][j][0], columns[nx][j][1], 0.0)
        heel1 = (columns[nx][j + 1][0], columns[nx][j + 1][1], 0.0)
        quad(heel0, columns[nx][j], columns[nx][j + 1], heel1)
        toe0 = (columns[0][j][0], columns[0][j][1], 0.0)
        toe1 = (columns[0][j + 1][0], columns[0][j + 1][1], 0.0)
        quad(toe0, toe1, columns[0][j + 1], columns[0][j])
    return tris


def _forefoot_pad_box(y0, y1, x0, x1, z0=2.39, z1=6.80, length=239.0):
    """Raw-frame box for a pad whose placed Y is ``y0``–``y1`` and placed X is near ``x0``–``x1``.

    Placement reverses raw X into placed Y and centers raw Y at machine X 140.
    An asymmetric mesh does not land on exactly those X limits.
    """
    return (length - y1, x0 - 140.0, z0, length - y0, x1 - 140.0, z1)


def _mirror_y(tris):
    mirrored = []
    for tri in tris:
        verts = [(float(vert[0]), -float(vert[1]), float(vert[2])) for vert in tri]
        mirrored.append(tuple(reversed(verts)))
    return mirrored


def _write_soft_pad_3mf(path: Path, main_tris, box, density: str = "20%", extra_boxes=()) -> None:
    """OrthoCAD inline pack: shell object 2, modifier object 3, part id 3 at ``density``.

    ``extra_boxes`` are more closed boxes in the same modifier part. A second
    box that does not touch the first is a disconnected fragment.
    """
    import zipfile

    modifier = list(_box_tris(*box))
    for extra in extra_boxes:
        modifier.extend(_box_tris(*extra))
    root = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<model unit="millimeter" xml:lang="en-US" '
        'xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02">\n'
        ' <metadata name="Application">OrthoCAD</metadata>\n'
        " <resources>\n"
        f"{_mesh_xml(2, main_tris)}\n"
        f"{_mesh_xml(3, modifier)}\n"
        '  <object id="1" type="model">\n'
        "   <components>\n"
        '    <component objectid="2" transform="1 0 0 0 1 0 0 0 1 0 0 0"/>\n'
        '    <component objectid="3" transform="1 0 0 0 1 0 0 0 1 0 0 0"/>\n'
        "   </components>\n"
        "  </object>\n"
        " </resources>\n"
        ' <build><item objectid="1" transform="1 0 0 0 1 0 0 0 1 0 0 0" printable="1"/></build>\n'
        "</model>\n"
    )
    settings = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        "<config>\n"
        ' <object id="1">\n'
        '  <part id="2" subtype="normal_part"><metadata key="name" value="shell"/></part>\n'
        '  <part id="3" subtype="modifier_part">\n'
        '   <metadata key="name" value="met_pad"/>\n'
        f'   <metadata key="sparse_infill_density" value="{density}"/>\n'
        '   <metadata key="sparse_infill_pattern" value="gyroid"/>\n'
        "  </part>\n"
        " </object>\n"
        "</config>\n"
    )
    rels = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">\n'
        ' <Relationship Target="/3D/3dmodel.model" Id="rel-model" '
        'Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/>\n'
        "</Relationships>\n"
    )
    types = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">\n'
        ' <Default Extension="model" ContentType="application/vnd.ms-package.3dmanufacturing-3dmodel+xml"/>\n'
        "</Types>\n"
    )
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zout:
        zout.writestr("[Content_Types].xml", types)
        zout.writestr("_rels/.rels", rels)
        zout.writestr("3D/3dmodel.model", root)
        zout.writestr("Metadata/model_settings.config", settings)


def _wall_xy(gcode: str):
    feature = ""
    points = []
    for raw in gcode.splitlines():
        if raw.startswith(";TYPE:"):
            feature = raw.split(":", 1)[1].strip()
            continue
        head = raw.split(";", 1)[0].strip()
        if feature not in ("Outer wall", "Inner wall") or not head.startswith("G1"):
            continue
        words = {}
        for part in head.split()[1:]:
            if len(part) > 1 and part[0] in "XYE":
                try:
                    words[part[0]] = float(part[1:])
                except ValueError:
                    pass
        if words.get("E", 0.0) <= 1e-6 or ("X" not in words and "Y" not in words):
            continue
        points.append((words.get("X"), words.get("Y")))
    return points


def _outside_sparse_diff(modified: str, base: str, box: dict, margin: float = 1.2):
    """Sparse segments whose both ends sit outside the modifier, as rounded XY."""
    import math

    sqrt2 = math.sqrt(2.0)

    def collect(gcode: str):
        feature = ""
        x = y = z = None
        found = []
        for raw in gcode.splitlines():
            if raw.startswith(";TYPE:"):
                feature = raw.split(":", 1)[1].strip()
                continue
            head = raw.split(";", 1)[0].strip()
            if not head.startswith("G0") and not head.startswith("G1"):
                continue
            words = {}
            for part in head.split()[1:]:
                if len(part) > 1 and part[0] in "XYZE":
                    try:
                        words[part[0]] = float(part[1:])
                    except ValueError:
                        pass
            px, py = x, y
            if "X" in words:
                x = words["X"]
            if "Y" in words:
                y = words["Y"]
            if "Z" in words and "X" not in words and "Y" not in words:
                z = words["Z"]
                continue
            if "Z" in words:
                z = words["Z"]
            if feature != "Sparse infill" or words.get("E", 0.0) <= 1e-6 or None in (px, py, x, y, z):
                continue

            def model(mx, my, belt=z):
                mz = my / sqrt2
                return mx, belt - mz, mz

            a = model(px, py)
            b = model(x, y)

            def inside(point):
                return (
                    box["xmin"] - margin <= point[0] <= box["xmax"] + margin
                    and box["ymin"] - margin <= point[1] <= box["ymax"] + margin
                    and box["zmin"] - margin <= point[2] <= box["zmax"] + margin
                )

            if inside(a) or inside(b):
                continue
            found.append((round(px, 3), round(py, 3), round(x, 3), round(y, 3)))
        return found

    mod_set = set(collect(modified))
    base_set = set(collect(base))
    return sorted(mod_set - base_set), sorted(base_set - mod_set)


def _seg_len(seg) -> float:
    import math

    return math.hypot(seg[2] - seg[0], seg[3] - seg[1])


def _sparse_move_records(gcode: str):
    """Sparse extrusions as (start model point, end model point, E, G1 text, feed)."""
    sqrt2 = math.sqrt(2.0)
    feature = ""
    x = y = z = None
    found = []
    for raw in gcode.splitlines():
        if raw.startswith(";TYPE:"):
            feature = raw.split(":", 1)[1].strip()
            continue
        head = raw.split(";", 1)[0].strip()
        if not head.startswith("G0") and not head.startswith("G1"):
            continue
        words = {}
        for part in head.split()[1:]:
            if len(part) > 1 and part[0] in "XYZEF":
                try:
                    words[part[0]] = float(part[1:])
                except ValueError:
                    pass
        px, py = x, y
        if "X" in words:
            x = words["X"]
        if "Y" in words:
            y = words["Y"]
        if "Z" in words and "X" not in words and "Y" not in words:
            z = words["Z"]
            continue
        if "Z" in words:
            z = words["Z"]
        if feature != "Sparse infill" or words.get("E", 0.0) <= 1e-6 or None in (px, py, x, y, z):
            continue

        def model(mx, my, belt=z):
            mz = my / sqrt2
            return mx, belt - mz, mz

        found.append((model(px, py), model(x, y), float(words["E"]), head, words.get("F")))
    return found


def _in_box(point, box, margin: float) -> bool:
    return (
        box["xmin"] - margin <= point[0] <= box["xmax"] + margin
        and box["ymin"] - margin <= point[1] <= box["ymax"] + margin
        and box["zmin"] - margin <= point[2] <= box["zmax"] + margin
    )


def _outside_extrusion_bytes(gcode: str, box: dict, margin: float = 1.2) -> list[str]:
    """Exact sparse G1 text whose both ends sit outside the modifier box."""
    lines = []
    for start, end, _e, head, _feed in _sparse_move_records(gcode):
        if _in_box(start, box, margin) or _in_box(end, box, margin):
            continue
        lines.append(head)
    return sorted(lines)


def _interior_e_ratios(modified: str, base: str, box: dict) -> list[float]:
    """E ratios of sparse segments whose ends sit inside the modifier box.

    The box is the placed AABB, which is larger than one layer's section, so
    some of these segments are outside the section and stay at full extrusion.
    """

    def collect(gcode: str):
        found = {}
        def inside_xy(point, inset: float) -> bool:
            return (
                box["xmin"] + inset <= point[0] <= box["xmax"] - inset
                and box["ymin"] + inset <= point[1] <= box["ymax"] - inset
            )

        for start, end, extruded, _head, _feed in _sparse_move_records(gcode):
            if not inside_xy(start, 2.0) or not inside_xy(end, 2.0):
                continue
            if min(start[2], end[2]) < box["zmin"] + 0.3 or max(start[2], end[2]) > box["zmax"] - 0.3:
                continue
            key = tuple(round(value, 3) for value in (*start[:2], *end[:2]))
            found[key] = extruded
        return found

    soft = collect(modified)
    full = collect(base)
    ratios = [soft[key] / full[key] for key in soft if key in full and full[key] > 0]
    if not ratios:
        raise AssertionError("no interior sparse segment matched the base slice")
    return ratios


def _sparse_feeds(gcode: str) -> list[str]:
    feature = ""
    feeds = []
    for raw in gcode.splitlines():
        if raw.startswith(";TYPE:"):
            feature = raw.split(":", 1)[1].strip()
            continue
        if feature != "Sparse infill":
            continue
        head = raw.split(";", 1)[0].strip()
        if head.startswith("G1") and " F" in head:
            feeds.append(head.split(" F", 1)[1].split()[0])
    return feeds


def _drop_region_sparse(gcode: str, box: dict, *, even_layers: bool = False) -> str:
    """Remove sparse extrusions whose midpoint lies in the placed modifier.

    Native coordinates: gantry Y is model Z times √2. ``even_layers`` drops
    only the even ``;Z:`` layers, so part of the pad is missing.
    """
    import math

    sqrt2 = math.sqrt(2.0)
    kept = []
    feature = ""
    layer = -1
    x = y = z = None
    for raw in gcode.splitlines():
        if raw.startswith(";Z:"):
            layer += 1
        if raw.startswith(";TYPE:"):
            feature = raw.split(":", 1)[1].strip()
            kept.append(raw)
            continue
        head = raw.split(";", 1)[0].strip()
        drop = False
        if feature == "Sparse infill" and head.startswith(("G0", "G1")):
            words = {}
            for part in head.split()[1:]:
                if len(part) > 1 and part[0] in "XYZE":
                    try:
                        words[part[0]] = float(part[1:])
                    except ValueError:
                        pass
            px, py = x, y
            if "X" in words:
                x = words["X"]
            if "Y" in words:
                y = words["Y"]
            if "Z" in words:
                z = words["Z"]
            extruded = words.get("E", 0.0) > 1e-6
            on_layer = (not even_layers) or (layer % 2 == 0)
            if extruded and on_layer and None not in (px, py, x, y, z):
                mx = (px + x) / 2.0
                my_machine = (py + y) / 2.0
                mz = my_machine / sqrt2
                model_y = z - mz
                if (
                    box["xmin"] <= mx <= box["xmax"]
                    and box["ymin"] <= model_y <= box["ymax"]
                    and box["zmin"] <= mz <= box["zmax"]
                ):
                    drop = True
            if drop:
                moved = " ".join(part for part in head.split() if not part.startswith("E"))
                comment = raw.split(";", 1)[1] if ";" in raw else ""
                kept.append(moved if not comment else f"{moved} ;{comment}")
                continue
        else:
            if head.startswith(("G0", "G1")):
                words = {}
                for part in head.split()[1:]:
                    if len(part) > 1 and part[0] in "XYZ":
                        try:
                            words[part[0]] = float(part[1:])
                        except ValueError:
                            pass
                if "X" in words:
                    x = words["X"]
                if "Y" in words:
                    y = words["Y"]
                if "Z" in words:
                    z = words["Z"]
        kept.append(raw)
    return "\n".join(kept) + "\n"


def _reject_gcode(client, src: Path, gcode_text: str) -> int:
    """POST the 3MF with the slicer replaced by ``gcode_text``. Native offset is 0."""
    from unittest.mock import patch

    def fake(dest, profile, work_dir=None, **kwargs):
        work = Path(work_dir)
        work.mkdir(parents=True, exist_ok=True)
        out = work / "slice.gcode"
        out.write_text(gcode_text)
        return out, {
            "native": "1",
            "elapsed_s": 0.01,
            "chain": "apex_core",
            "belt_y_mach_offset_mm": 0,
        }

    with patch("server.app.slice_stl", fake):
        response = client.post(
            "/v1/slice",
            data={"profile_id": "apex-v2-insole-medium", "material": "apex_core"},
            files={"model": ("model.3mf", src.read_bytes(), "model/3mf")},
        )
    if response.status_code != 422:
        print(response.status_code, response.text[:500], flush=True)
    else:
        detail = response.json().get("detail", "")
        if "Refusing to return G-code" not in detail:
            print(detail[:500], flush=True)
            return 200
    return response.status_code


def _header_through_start(gcode: str) -> str:
    import re

    lines = []
    for line in gcode.splitlines():
        if line.startswith("; layer height"):
            line = re.sub(r" regions [0-9%, ]+\.", "", line)
        lines.append(line)
        if line.startswith("G1 X"):
            break
    return "\n".join(lines)


def _first_layer_belt(gcode: str) -> tuple[str, list[str]]:
    """First extruding feed, and the feeds of Y=0.090 extrusions on that layer."""
    in_layer = False
    feed = ""
    belt = []
    for raw in gcode.splitlines():
        if raw.startswith(";Z:"):
            if in_layer:
                break
            in_layer = True
            continue
        if not in_layer:
            continue
        head = raw.split(";", 1)[0].strip()
        if not head.startswith("G1"):
            continue
        words = {}
        for part in head.split()[1:]:
            if len(part) > 1 and part[0] in "XYEF":
                words[part[0]] = part[1:]
        if "E" not in words:
            continue
        if not feed:
            feed = words.get("F", "")
        if "Y" not in words:
            continue
        try:
            y = float(words["Y"])
        except ValueError:
            continue
        if abs(y - 0.090) <= 0.001:
            belt.append(words.get("F", ""))
    return feed, belt


def _toe_first_toolpath(gcode: str) -> tuple[bool, float | None, float | None]:
    """Low-Z end is the thin toe. Height is the max extruding Y on that end."""
    layers: list[tuple[float, list[float]]] = []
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


def _end_block(gcode: str) -> str:
    lines = gcode.splitlines()
    start = max(index for index, line in enumerate(lines) if line == "M106 S0")
    kept = []
    for line in lines[start:]:
        if line.startswith("; filament used"):
            continue
        kept.append(line)
    return "\n".join(kept)


def _first_extrude_feed(gcode: str) -> str:
    for line in gcode.splitlines():
        head = line.split(";", 1)[0].strip()
        if head.startswith("G1") and " E" in head and " F" in head:
            return head.split("F", 1)[1].split()[0]
    return ""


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
