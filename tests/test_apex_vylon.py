"""ApexVylon solid-first toolpath. Other materials are not on this path.

The polygon cases are the belt-plane section, so they cover an insole shell
and an AFO shell the same way. The loft slice is the production validator.
"""
from __future__ import annotations

import hashlib
import math
import os
import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "experiments" / "native_slicer_handoff" / "engine"))
sys.path.insert(0, str(REPO / "validation"))
sys.path.insert(0, str(REPO / "scripts" / "g2b_heelmod"))
sys.path.insert(0, str(REPO / "tests"))

os.environ.setdefault("VERTEXSLICE_SLICE_WORKERS", "1")
os.environ.setdefault("VERTEXSLICE_SLICE_EXECUTOR", "thread")

from shapely.geometry import LineString, Point, Polygon
from shapely.ops import unary_union

from constants import FILAMENT_AREA, H
from vylon import ApexVylonConfig, plan_vylon_layer, vylon_start_lines

# Full-file SHA-256 of the OrthoCAD sample top, sliced on the native engine
# before ApexVylon existed. Captured from /tmp at implementation time and
# rechecked after the planner landed.
FORGE_SHA256 = "e7fb7fbcb3013ac8283b6e4bff9145cefde4c9f46cea9267ac1a4d3af13c7c49"
CORE_SHA256 = "89851d7888064574949a37c4d819cfb507918d0da3144ea4b300e47fc5249f58"
ORTHOCAD = REPO / "validation" / "test_models" / "orthocad_sample_top_insole.stl"


def _section(poly):
    return {"polys": [poly], "c": 1.0, "index": 1}


def _arc(inner_r, thick, a0, a1, n=48, y0=8.0):
    outer = []
    inner = []
    for i in range(n + 1):
        angle = a0 + (a1 - a0) * i / n
        outer.append((math.cos(angle) * (inner_r + thick), y0 + math.sin(angle) * (inner_r + thick)))
        inner.append((math.cos(angle) * inner_r, y0 + math.sin(angle) * inner_r))
    return Polygon(outer + inner[::-1])


def _plastic_mm3(plan) -> float:
    paths = [pts for _role, pts, _width, _speed in plan["walls"]]
    paths.extend(plan["infill"])
    total = 0.0
    for pts in paths:
        owned = pts.owned_widths
        for index in range(len(pts) - 1):
            span = math.hypot(pts[index + 1][0] - pts[index][0], pts[index + 1][1] - pts[index][1])
            total += owned[index] * H * span
    return total


def _coverage(plan, poly):
    beads = []
    paths = [pts for _role, pts, _width, _speed in plan["walls"]]
    paths.extend(plan["infill"])
    for pts in paths:
        owned = pts.owned_widths
        for index in range(len(pts) - 1):
            beads.append(
                LineString([pts[index], pts[index + 1]]).buffer(max(owned[index], 0.05) / 2.0, cap_style=1)
            )
    if not beads:
        return 0.0, 0.0
    bead = unary_union(beads)
    return bead.intersection(poly).area / poly.area, bead.difference(poly).area / poly.area


def _flow_mm3_s(plan) -> float:
    worst = 0.0
    paths = [(pts, speed) for _role, pts, _width, speed in plan["walls"]]
    paths.extend((pts, pts.extrude_speed) for pts in plan["infill"])
    for pts, speed in paths:
        worst = max(worst, max(pts.owned_widths) * H * float(speed))
    return worst


class ApexVylonPlanner(unittest.TestCase):
    cfg = ApexVylonConfig()

    def _plan(self, poly, cfg=None):
        return plan_vylon_layer(_section(poly), cfg or self.cfg)

    def _assert_solid(self, poly, *, min_coverage=0.92):
        plan = self._plan(poly)
        target = poly.area * H
        ratio = _plastic_mm3(plan) / target
        covered, spill = _coverage(plan, poly)
        self.assertFalse(plan["sparse"])
        self.assertIsNone(plan["gyroid_w"])
        self.assertEqual(plan["density_percent"], 100)
        self.assertTrue(plan["vylon_solid"])
        self.assertGreaterEqual(ratio, 0.97, f"volume ratio {ratio:.4f}")
        self.assertLessEqual(ratio, 1.03, f"volume ratio {ratio:.4f}")
        self.assertGreaterEqual(covered, min_coverage, f"coverage {covered:.4f}")
        self.assertLessEqual(spill, 0.06, f"spill {spill:.4f}")
        self.assertLessEqual(_flow_mm3_s(plan), self.cfg.max_volumetric_mm3_s + 1e-6)
        return plan, ratio, covered, spill

    def test_thin_shell_is_one_bead(self):
        # 2.0 mm and 2.5 mm cannot hold two 1.20 mm walls. One bead, no gyroid.
        for thickness in (2.0, 2.5, 3.5):
            poly = Polygon([(0, 5), (80, 5), (80, 5 + thickness), (0, 5 + thickness)])
            plan, ratio, covered, _spill = self._assert_solid(poly, min_coverage=0.94)
            self.assertLessEqual(len(plan["walls"]), 1, thickness)
            self.assertGreaterEqual(len(plan["infill"]), 1, thickness)
            self.assertAlmostEqual(ratio, 1.0, delta=0.01)

    def test_taper_does_not_add_a_wall_in_the_tip(self):
        tip = Polygon([(70, 5), (90, 5), (90, 5.7), (70, 6.4)])
        plan = self._plan(tip)
        self.assertEqual(plan["walls"], [])
        self.assertEqual(len(plan["infill"]), 1)
        # The tip narrows through 1.20 mm. One bead follows that thickness.
        self.assertLess(min(plan["infill"][0].owned_widths), 1.20)
        self.assertGreater(max(plan["infill"][0].owned_widths), min(plan["infill"][0].owned_widths))
        full = Polygon([(0, 5), (90, 5), (90, 5.7), (0, 11)])
        self._assert_solid(full, min_coverage=0.90)

    def test_variable_thickness_is_solid_without_gyroid(self):
        # 2.5 mm stepping up to 6.0 mm. Both regions are solid.
        poly = Polygon([(0, 5), (100, 5), (100, 11), (40, 11), (40, 7.5), (0, 7.5)])
        plan, _ratio, _covered, _spill = self._assert_solid(poly, min_coverage=0.94)
        self.assertGreaterEqual(len(plan["walls"]), 1)
        self.assertGreaterEqual(len(plan["infill"]), 1)

    def test_curved_shell_section(self):
        # Belt-plane section of a curved shell: an arc 4.5 mm and 6.0 mm thick.
        for poly in (_arc(40, 4.5, 0.3, 1.3), _arc(30, 6.0, 0.2, 1.4)):
            self._assert_solid(poly, min_coverage=0.94)
        thin = _arc(40, 2.2, 0.3, 1.2)
        plan, _ratio, _covered, _spill = self._assert_solid(thin, min_coverage=0.97)
        self.assertEqual(plan["walls"], [])

    def test_reinforced_boss_is_solid(self):
        base = Polygon([(0, 5), (80, 5), (80, 8), (0, 8)])
        boss = Polygon([(30, 5), (48, 5), (48, 13), (30, 13)])
        poly = unary_union([base, boss])
        plan, _ratio, _covered, _spill = self._assert_solid(poly, min_coverage=0.93)
        self.assertGreaterEqual(len(plan["walls"]), 1)
        self.assertIsNone(plan["gyroid_w"])

    def test_outer_centerline_is_half_a_bead_inside(self):
        poly = Polygon([(0, 5), (90, 5), (90, 11), (0, 11)])
        plan, ratio, covered, _spill = self._assert_solid(poly, min_coverage=0.95)
        outer = plan["walls"][0][1]
        boundary = poly.boundary
        # Straight run, away from the corners.
        samples = [point for point in outer if 20 < point[0] < 70 and point[1] < 6]
        self.assertGreaterEqual(len(samples), 1)
        for point in samples:
            self.assertAlmostEqual(boundary.distance(Point(point)), 0.60, delta=0.02)
        self.assertEqual(plan["walls"][0][0], "outer")
        self.assertAlmostEqual(plan["walls"][0][3], 29.0, places=5)
        self.assertAlmostEqual(ratio, 1.0, delta=0.005)
        self.assertGreater(covered, 0.95)

    def test_speeds_and_volumetric_cap(self):
        poly = Polygon([(0, 5), (90, 5), (90, 13), (0, 13)])
        plan = self._plan(poly)
        wall_speeds = {round(speed, 2) for _role, _pts, _width, speed in plan["walls"]}
        fill_speeds = {round(pts.extrude_speed, 2) for pts in plan["infill"]}
        self.assertIn(29.0, wall_speeds)
        self.assertIn(35.0, fill_speeds)
        self.assertLessEqual(_flow_mm3_s(plan), 25.0 + 1e-6)
        # A wide bead cannot keep 35 mm/s under the 25 mm^3/s cap.
        wide = self._plan(Polygon([(0, 5), (40, 5), (40, 12), (0, 12)]))
        for pts in wide["infill"]:
            if max(pts.owned_widths) > 2.0:
                self.assertLess(pts.extrude_speed, 35.0)

    def test_config_fields_are_independent(self):
        overridden = ApexVylonConfig.from_emit(
            {
                "temp_c": 250,
                "bed_c": 0,
                "feed_scale": 0.5,
                "wall_speed": 22,
                "fill_speed": 31,
                "overlap": 0.30,
                "max_volumetric_flow": 8,
                "perimeter_width": 1.20,
            }
        )
        self.assertEqual(overridden.nozzle_c, 250)
        self.assertEqual(overridden.bed_c, 0)
        self.assertAlmostEqual(overridden.wall_mm_s, 22.0)
        self.assertAlmostEqual(overridden.fill_mm_s, 31.0)
        self.assertAlmostEqual(overridden.overlap_mm, 0.30)
        self.assertAlmostEqual(overridden.max_volumetric_mm3_s, 8.0)
        # feed_scale is the Bounce knob. Vylon does not read it.
        self.assertAlmostEqual(overridden.first_layer_mm_s, 10.0)
        poly = Polygon([(0, 5), (90, 5), (90, 11), (0, 11)])
        plan = self._plan(poly, overridden)
        self.assertTrue(all(abs(speed - 22.0) < 1e-6 or speed < 22.0 for _r, _p, _w, speed in plan["walls"]))
        self.assertLessEqual(_flow_mm3_s(plan), 8.0 + 1e-6)
        lines = vylon_start_lines(overridden)
        self.assertIn("M109 S250", lines)
        self.assertNotIn("M140 S0", lines)
        self.assertTrue(any(line.startswith("M109 S250") for line in lines))

    def test_not_a_one_wall_material(self):
        from validation.apex_insole_densities import ONE_WALL_MATERIALS, shell_wall_loops

        self.assertNotIn("apex_vylon", ONE_WALL_MATERIALS)
        self.assertEqual(shell_wall_loops("apex_vylon", 14), 2)
        self.assertEqual(shell_wall_loops("apex_vylon", 38), 2)


class ApexVylonSlice(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from server.chains.apex_core import _core_emit, prepare_belt_stl
        from native_orthotic import slice_stl
        from test_native_core_variants import _pair

        work = Path("/tmp/vylon_test_loft")
        work.mkdir(exist_ok=True)
        left, _right = _pair(work)
        prepped, _meta = prepare_belt_stl(left)
        cls.text, cls.report = slice_stl(
            prepped,
            material="apex_vylon",
            density_percent=26,
            printer="apex_v2",
            emit=_core_emit("apex_vylon"),
        )

    def test_validators_and_no_gyroid(self):
        failed = [item["check"] for item in self.report["checks"] if not item["ok"]]
        self.assertEqual(failed, [])
        self.assertNotIn("gyroid", self.text.lower())
        self.assertIn("solid 100% concentric", self.text)
        self.assertIn("perimeter 1.20 mm", self.text)

    def test_v2_header(self):
        start = self.text.split(";LAYER_CHANGE", 1)[0]
        self.assertIn("M109 S255", start)
        self.assertIn("SET_PRESSURE_ADVANCE ADVANCE=0.05", start)
        self.assertNotIn("M140 S", start)
        self.assertNotIn("M190 S", start)

    def test_v1_header(self):
        from server.printers import export_gcode

        v1 = export_gcode(self.text, "apex_v1", nozzle_c=255, material_bed_c=0)
        self.assertIn("M109 S255", v1)
        self.assertIn("M140 S60", v1)
        self.assertIn("M190 S60", v1)
        self.assertIn("machine_x_translation_mm = -5.000", v1)
        self.assertIn("G1 Z780 F600", v1)
        self.assertNotIn("SET_PRESSURE_ADVANCE", v1)
        self.assertNotIn("PRINT_START", v1)

    def test_feedrates_and_flow(self):
        feeds = set()
        first_feed = None
        layer = -1
        for line in self.text.splitlines():
            if line.startswith(";LAYER_CHANGE"):
                layer += 1
            if not line.startswith("G1") or " E" not in line:
                continue
            feed = None
            for word in line.split():
                if word.startswith("F"):
                    feed = float(word[1:])
            if feed is None:
                continue
            if first_feed is None:
                first_feed = feed
            if layer > 4:
                feeds.add(int(round(feed)))
        self.assertIsNotNone(first_feed)
        self.assertLessEqual(first_feed, 600.0)
        self.assertIn(1740, feeds)
        self.assertIn(2100, feeds)
        # Q = E * filament_area * feed / span. Travel is not extrusion.
        worst = 0.0
        x = y = None
        for raw in self.text.splitlines():
            line = raw.split(";", 1)[0].strip()
            if not line.startswith("G1") and not line.startswith("G0"):
                continue
            words = {}
            for word in line.split()[1:]:
                if word[:1] in "XYEF":
                    try:
                        words[word[0]] = float(word[1:])
                    except ValueError:
                        continue
            nx = words.get("X", x)
            ny = words.get("Y", y)
            if x is not None and "E" in words and "F" in words and nx is not None and ny is not None:
                span = math.hypot(nx - x, ny - y)
                if span > 1e-6 and words["E"] > 0:
                    worst = max(worst, words["E"] * FILAMENT_AREA * (words["F"] / 60.0) / span)
            x, y = nx, ny
        # F is rounded to an integer mm/min, so the emitted flow can sit a
        # fraction above the 25 mm^3/s cap.
        self.assertLessEqual(worst, 25.2)
        self.assertGreater(worst, 1.0)

    def test_no_wall_crossings(self):
        from check_travel_wall_crossings import analyze

        report = analyze(self.text)
        self.assertEqual(report["totals"]["perimeter_crossings"], 0)


class ApexVylonByteIdentity(unittest.TestCase):
    def test_core_and_forge_gcode_is_unchanged(self):
        from server.chains.apex_core import _core_emit, prepare_belt_stl
        from native_orthotic import slice_stl

        self.assertTrue(ORTHOCAD.is_file(), ORTHOCAD)
        prepped, _meta = prepare_belt_stl(ORTHOCAD)
        expected = {"apex_core": CORE_SHA256, "apex_forge": FORGE_SHA256}
        for material, digest in expected.items():
            text, report = slice_stl(prepped, x_offset=0.0, material=material, emit=_core_emit(material))
            failed = [item["check"] for item in report["checks"] if not item["ok"]]
            self.assertEqual(failed, [], material)
            self.assertEqual(hashlib.sha256(text.encode()).hexdigest(), digest, material)


if __name__ == "__main__":
    unittest.main()
