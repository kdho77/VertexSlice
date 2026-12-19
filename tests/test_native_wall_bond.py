"""Generalized wall-to-infill bond recovery.

A sparse layer whose infill stops short of the inner perimeter is repaired
only when the measured overlap is below 0.15 mm. The clip ring is the bead
the planner already intended, at the locked 0.230 mm overlap. Walls and the
prescribed gyroid flow stay. The note is diagnostics, not a G-code comment.

The mesh is the synthetic arch. No patient scan.
"""
from __future__ import annotations

import math
import os
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "experiments" / "native_slicer_handoff" / "engine"))
sys.path.insert(0, str(REPO / "tests"))

_FLAGS = (
    "VERTEXSLICE_APEXCORE_FIXED_GYROID",
    "VERTEXSLICE_FIXED_GYROID",
    "VERTEXSLICE_WALL_SIMPLIFY",
    "VERTEXSLICE_RETRACT_OPTIMIZE",
    "VERTEXSLICE_MOTION_OPTIMIZE",
)


def _saved_env():
    return {key: os.environ.get(key) for key in _FLAGS}


def _restore_env(saved):
    for key, value in saved.items():
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = value


def _quiet_flags():
    for key in _FLAGS:
        os.environ.pop(key, None)
    os.environ["VERTEXSLICE_WALL_SIMPLIFY"] = "0"
    os.environ["VERTEXSLICE_RETRACT_OPTIMIZE"] = "0"
    os.environ["VERTEXSLICE_MOTION_OPTIMIZE"] = "0"


def _center_chain(region, flow):
    import native_orthotic as native

    center = region.centroid
    side = 0.5
    x, y = float(center.x), float(center.y)
    points = [
        (x - side, y - side),
        (x + side, y - side),
        (x + side, y + side),
        (x - side, y + side),
        (x - side, y - side),
    ]
    if flow is None:
        return points
    return native._FlowChain(points, [float(flow)] * (len(points) - 1))


def _wall_xy(walls):
    return [(feature, [(round(x, 5), round(y, 5)) for x, y in pts]) for feature, pts, _w, _s in walls]


def _outer_xy(text: str) -> list[tuple[float, float]]:
    """Outer-wall extrusion coordinates, in order. Travels and wipes are not included."""
    points = []
    outer = False
    for raw in text.splitlines():
        if raw.startswith(";TYPE:"):
            outer = raw == ";TYPE:Outer wall"
            continue
        if not outer or not raw.startswith("G1 "):
            continue
        body = raw.split(";")[0]
        if "E" not in body:
            continue
        words = {}
        for token in body.split():
            if len(token) >= 2 and token[0] in "XYE":
                words[token[0]] = token[1:]
        e_val = float(words["E"]) if "E" in words else 0.0
        if e_val <= 1e-9 or "X" not in words or "Y" not in words:
            continue
        points.append((float(words["X"]), float(words["Y"])))
    return points


def _sparse_e_per_mm(text: str) -> tuple[list[float], list[float]]:
    """E per millimetre on sparse moves. Short moves are the hardness chain."""
    short, long = [], []
    sparse = False
    x = y = None
    for raw in text.splitlines():
        if raw.startswith(";TYPE:"):
            sparse = raw == ";TYPE:Sparse infill"
            x = y = None
            continue
        if not sparse or not raw.startswith("G1 "):
            continue
        body = raw.split(";")[0]
        words = {}
        for token in body.split():
            if len(token) >= 2 and token[0] in "XYE":
                words[token[0]] = float(token[1:])
        if "X" not in words or "Y" not in words:
            continue
        if x is None:
            x, y = words["X"], words["Y"]
            continue
        dist = math.hypot(words["X"] - x, words["Y"] - y)
        e_val = words.get("E", 0.0)
        if dist > 0.2 and e_val > 0:
            rate = e_val / dist
            if 0.95 <= dist <= 1.05:
                short.append(rate)
            elif dist >= 2.0:
                long.append(rate)
        x, y = words["X"], words["Y"]
    return short, long


class WallBondRecoveryTest(unittest.TestCase):
    def setUp(self):
        self._saved = _saved_env()
        _quiet_flags()

    def tearDown(self):
        _restore_env(self._saved)

    def _circle(self, center, radius, z, loops, percent=32):
        import native_orthotic as native
        from shapely.geometry import Point

        section = {"c": z, "polys": [Point(center).buffer(radius, resolution=48)]}
        return native._plan_layer(
            section, bottom_shell=False, density_percent=percent, wall_loops=loops
        )

    def test_short_layers_recover_for_one_two_and_three_walls(self):
        import native_orthotic as native

        cases = (
            (1, (0.35, 1.1), 6.0, 0.9),
            (2, (0.35, 1.1), 6.0, 1.0),
            (3, (1.0, 2.0), 6.0, 1.2),
        )
        mult = native.hardness_multiplier(32)
        for loops, center, radius, z in cases:
            with self.subTest(walls=loops):
                plan = self._circle(center, radius, z, loops)
                self.assertGreaterEqual(native._closed_wall_count(plan["walls"]), loops)
                chain = _center_chain(plan["bond_region"], mult)
                walls_before = _wall_xy(plan["walls"])
                material = plan["material"]
                plan["infill"] = [chain]
                plan.pop("bond_recovery", None)
                before = native._bond_overlap_mm(plan)
                self.assertIsNotNone(before)
                self.assertLess(before, native.BOND_MIN_MM)
                records = native._apply_bond_recovery([plan])
                self.assertEqual(len(records), 1, records)
                record = records[0]
                self.assertEqual(record["layer_index"], 0)
                self.assertGreaterEqual(record["wall_count"], loops)
                self.assertLess(record["pre_overlap_mm"], 0.15)
                self.assertGreaterEqual(record["post_overlap_mm"], 0.15)
                self.assertGreaterEqual(record["elapsed_ms"], 0.0)
                self.assertGreaterEqual(native._bond_overlap_mm(plan), native.BOND_MIN_MM)
                self.assertIs(plan["infill"][0], chain)
                self.assertEqual(list(chain.flow), [mult] * 4)
                self.assertIsNone(getattr(plan["infill"][-1], "flow", None))
                self.assertEqual(_wall_xy(plan["walls"]), walls_before)
                self.assertTrue(plan["material"].equals(material))
                self.assertEqual(plan["density_percent"], 32)

    def test_natural_two_and_three_wall_moats_recover(self):
        import native_orthotic as native

        cases = (
            (2, (0.35, 1.1), 6.0, 1.0),
            (3, (1.0, 2.0), 6.0, 1.2),
        )
        for loops, center, radius, z in cases:
            with self.subTest(walls=loops):
                plan = self._circle(center, radius, z, loops)
                before_chains = list(plan["infill"])
                walls_before = _wall_xy(plan["walls"])
                overlap = native._bond_overlap_mm(plan)
                self.assertLess(overlap, 0.15, overlap)
                records = native._apply_bond_recovery([plan])
                self.assertEqual(len(records), 1)
                self.assertEqual(records[0]["wall_count"], loops)
                self.assertLess(records[0]["pre_overlap_mm"], 0.15)
                self.assertGreaterEqual(records[0]["post_overlap_mm"], 0.15)
                self.assertGreaterEqual(native._bond_overlap_mm(plan), 0.15)
                self.assertEqual(plan["infill"][: len(before_chains)], before_chains)
                self.assertGreater(len(plan["infill"]), len(before_chains))
                self.assertEqual(_wall_xy(plan["walls"]), walls_before)

    def test_passing_layer_is_not_rewritten(self):
        import native_orthotic as native
        from shapely.geometry import Polygon

        os.environ["VERTEXSLICE_APEXCORE_FIXED_GYROID"] = "1"
        section = {"c": 4.0, "polys": [Polygon([(0, 0.09), (80, 0.09), (80, 40), (0, 40)])]}
        for loops in (1, 2, 3):
            with self.subTest(walls=loops):
                plan = native._plan_layer(
                    section, bottom_shell=False, density_percent=26, wall_loops=loops
                )
                overlap = native._bond_overlap_mm(plan)
                self.assertGreaterEqual(overlap, 0.15)
                infill = plan["infill"]
                walls = _wall_xy(plan["walls"])
                records = native._apply_bond_recovery([plan])
                self.assertEqual(records, [])
                self.assertIs(plan["infill"], infill)
                self.assertEqual(_wall_xy(plan["walls"]), walls)
                self.assertNotIn("bond_recovery", plan)

    def test_emitted_bond_bead_stays_full_and_the_preset_flow_stays(self):
        import native_orthotic as native

        plan = self._circle((0.35, 1.1), 6.0, 1.0, 2)
        mult = native.hardness_multiplier(32)
        plan["infill"] = [_center_chain(plan["bond_region"], mult)]
        plan.pop("bond_recovery", None)
        native._recover_sparse_wall_bond(plan, 0)
        out = native._Out()
        out.cap_sparse = True
        for pts in plan["infill"]:
            out.extrude(pts, plan["gyroid_w"], 60.0, "Sparse infill")
        text = "\n".join(out.lines) + "\n"
        self.assertNotIn("bond_recovery", text)
        self.assertNotIn("pre_overlap", text)
        short, long = _sparse_e_per_mm(text)
        self.assertTrue(short)
        self.assertTrue(long)
        ratio = (sum(short) / len(short)) / (sum(long) / len(long))
        self.assertAlmostEqual(ratio, mult, places=3)
        self.assertEqual(native.BOND_MIN_MM, 0.15)


class NativeWallBondSliceTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._saved = _saved_env()
        _quiet_flags()
        from test_native_dorsal_coast_seam import _arch_mesh

        cls._dir = tempfile.TemporaryDirectory()
        cls.mesh = Path(cls._dir.name) / "arch.stl"
        _arch_mesh(cls.mesh)

    @classmethod
    def tearDownClass(cls):
        cls._dir.cleanup()
        _restore_env(cls._saved)

    def setUp(self):
        _quiet_flags()

    def _stub_gyroid(self):
        import native_orthotic as native

        real = native._gyroid_in

        def stub(region, *args, **kwargs):
            if region is None or region.is_empty or float(region.area) < 1.0:
                return []
            return [_center_chain(region, None)]

        native._gyroid_in = stub
        return real

    def test_failing_slices_recover_without_touching_gcode_comments(self):
        import native_orthotic as native
        from server.final_gcode import validate_final_gcode

        real = self._stub_gyroid()
        try:
            for loops in (1, 2, 3):
                with self.subTest(walls=loops):
                    text, report = native.slice_stl(
                        self.mesh,
                        material="apex_core",
                        density_percent=32,
                        shell_loops=loops,
                    )
                    checks = {item["check"]: item for item in report["checks"]}
                    self.assertTrue(report["ok"], report)
                    self.assertTrue(checks["skin_bond"]["ok"], checks["skin_bond"])
                    overlap = float(checks["skin_bond"]["detail"].split("min_overlap_mm=")[1].split()[0])
                    self.assertGreaterEqual(overlap, 0.15)
                    records = report.get("bond_recovery") or []
                    self.assertTrue(records)
                    self.assertTrue(all(row["wall_count"] == loops for row in records), records[:3])
                    self.assertTrue(all(row["pre_overlap_mm"] < 0.15 for row in records))
                    self.assertTrue(all(row["post_overlap_mm"] >= 0.15 for row in records))
                    self.assertTrue(all(row["elapsed_ms"] >= 0.0 for row in records))
                    self.assertTrue(all(isinstance(row["layer_index"], int) for row in records))
                    self.assertNotIn("bond_recovery", text)
                    self.assertNotIn("pre_overlap", text)
                    self.assertNotIn("elapsed_ms", text)
                    final = validate_final_gcode(text, "apex_v2")
                    self.assertTrue(final["ok"], final)
                    if loops == 1:
                        self.assertNotIn(";TYPE:Inner wall", text)
                    else:
                        self.assertIn(";TYPE:Inner wall", text)
                    self.assertIn(";TYPE:Outer wall", text)
                    self.assertEqual(report["density_percent"], 32)
        finally:
            import native_orthotic as native

            native._gyroid_in = real

    def test_passing_slice_skips_recovery_and_stays_byte_identical(self):
        import native_orthotic as native
        from server.final_gcode import validate_final_gcode

        os.environ["VERTEXSLICE_APEXCORE_FIXED_GYROID"] = "1"
        os.environ["VERTEXSLICE_FIXED_GYROID"] = "1"
        first, first_report = native.slice_stl(self.mesh, material="apex_core", density_percent=26)
        second, second_report = native.slice_stl(self.mesh, material="apex_core", density_percent=26)
        self.assertNotIn("bond_recovery", first_report)
        self.assertNotIn("bond_recovery", second_report)
        self.assertEqual(first, second)
        self.assertNotIn("bond_recovery", first)
        self.assertNotIn("pre_overlap", first)
        checks = {item["check"]: item for item in first_report["checks"]}
        overlap = float(checks["skin_bond"]["detail"].split("min_overlap_mm=")[1].split()[0])
        self.assertGreaterEqual(overlap, 0.15)
        self.assertTrue(validate_final_gcode(first, "apex_v2")["ok"])

        # The recovered shell prints the same outer perimeter as the slice
        # that never needed a repair. Infill is the only added bead.
        real = self._stub_gyroid()
        try:
            os.environ.pop("VERTEXSLICE_APEXCORE_FIXED_GYROID", None)
            os.environ.pop("VERTEXSLICE_FIXED_GYROID", None)
            repaired, repaired_report = native.slice_stl(
                self.mesh, material="apex_core", density_percent=32, shell_loops=2
            )
        finally:
            import native_orthotic as native

            native._gyroid_in = real
        self.assertTrue(repaired_report.get("bond_recovery"))
        self.assertEqual(_outer_xy(first), _outer_xy(repaired))
        self.assertTrue(validate_final_gcode(repaired, "apex_v2")["ok"])

    def test_prescribed_hardness_survives_a_recovered_slice(self):
        import native_orthotic as native
        from server.final_gcode import validate_final_gcode

        os.environ["VERTEXSLICE_APEXCORE_FIXED_GYROID"] = "1"
        os.environ["VERTEXSLICE_FIXED_GYROID"] = "1"
        real = self._stub_gyroid()
        try:
            text, report = native.slice_stl(
                self.mesh, material="apex_core", density_percent=32, shell_loops=2
            )
        finally:
            import native_orthotic as native

            native._gyroid_in = real
        self.assertTrue(report["ok"], report)
        self.assertTrue(report.get("bond_recovery"))
        short, long = _sparse_e_per_mm(text)
        self.assertTrue(short, "hardness chain did not survive")
        self.assertTrue(long, "bond bead was not emitted")
        # A ~1 mm bond chord can sit in the short bucket. The hardness chain
        # is the high rate; the clip bead is the reference rate.
        bond = sum(long) / len(long)
        self.assertAlmostEqual(max(short) / bond, native.hardness_multiplier(32), delta=0.002)
        self.assertLess(min(long), max(short))
        self.assertTrue(validate_final_gcode(text, "apex_v2")["ok"])
        self.assertNotIn("pre_overlap", text)


if __name__ == "__main__":
    unittest.main()
