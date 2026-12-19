"""One outer wall for Extra Soft and Soft on the ApexCore family.

ApexCore, ApexComfort, ApexForge, and ApexBounce at 14% and 20% print a
single outer wall. Sparse infill is clipped onto the old inner-wall
centerline, 0.770 mm inside the outer centerline, so the bead overlap stays
0.230 mm. Medium and harder stay two walls. ApexLight stays two walls at
every hardness. The mesh is synthetic. No patient scan.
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
sys.path.insert(0, str(REPO / "validation"))
sys.path.insert(0, str(REPO / "experiments" / "native_slicer_handoff" / "engine"))
sys.path.insert(0, str(REPO / "scripts" / "g2b_heelmod"))
sys.path.insert(0, str(REPO / "tests"))

from apex_insole_densities import (  # noqa: E402
    KENDON_INFILL_DENSITY_PRESETS,
    shell_wall_loops,
)

CORE_FAMILY = ("apex_core", "apex_comfort", "apex_forge", "apex_bounce")
SOFT_PRESETS = (
    KENDON_INFILL_DENSITY_PRESETS["Extra Soft"],
    KENDON_INFILL_DENSITY_PRESETS["Soft"],
)
HARD_PRESETS = (
    KENDON_INFILL_DENSITY_PRESETS["Medium"],
    KENDON_INFILL_DENSITY_PRESETS["Hard"],
    KENDON_INFILL_DENSITY_PRESETS["Extra Hard"],
)
_PRODUCTION = {
    "VERTEXSLICE_APEXCORE_FIXED_GYROID": "1",
    "VERTEXSLICE_FIXED_GYROID": "1",
    "VERTEXSLICE_WALL_SIMPLIFY": "1",
    "VERTEXSLICE_RETRACT_OPTIMIZE": "1",
    "VERTEXSLICE_MOTION_OPTIMIZE": "1",
}


def _features(plan) -> dict[str, int]:
    counts: dict[str, int] = {}
    for feature, _pts, _width, _speed in plan["walls"]:
        counts[feature] = counts.get(feature, 0) + 1
    return counts


def _edge_gaps(plan) -> list[float]:
    """Distance from a long outer-wall edge midpoint to the infill clip."""
    from shapely.geometry import Point

    region = plan["bond_region"]
    gaps = []
    for feature, pts, _width, _speed in plan["walls"]:
        if feature != "outer":
            continue
        for start, end in zip(pts, pts[1:]):
            if math.hypot(end[0] - start[0], end[1] - start[1]) < 8.0:
                continue
            mid = ((start[0] + end[0]) / 2.0, (start[1] + end[1]) / 2.0)
            gaps.append(float(Point(mid).distance(region)))
    return gaps


def _overlap(plan) -> float:
    import native_orthotic

    gap = native_orthotic._bond_gap(plan)
    return (plan["wall_w"] + plan["gyroid_w"]) / 2.0 - gap


class ShellWallRuleTest(unittest.TestCase):
    def test_only_extra_soft_and_soft_on_the_four_materials(self):
        for material in CORE_FAMILY:
            for name, percent in KENDON_INFILL_DENSITY_PRESETS.items():
                with self.subTest(material=material, hardness=name):
                    expect = 1 if percent <= 20 else 2
                    self.assertEqual(shell_wall_loops(material, percent), expect)
                    self.assertEqual(shell_wall_loops(material.upper(), percent), expect)
                    self.assertEqual(shell_wall_loops(f"  {material}  ", percent), expect)
        # 16 is not a native preset. It is at or below Soft, so the rule
        # includes it. 22 sits above Soft and stays two walls.
        self.assertEqual(shell_wall_loops("apex_core", 16), 1)
        self.assertEqual(shell_wall_loops("apex_core", 22), 2)
        for percent in (14, 16, 20, 22, 26, 32, 38):
            self.assertEqual(shell_wall_loops("apex_light", percent), 2)
            self.assertEqual(shell_wall_loops("apex_vylon", percent), 4)
            self.assertEqual(shell_wall_loops(None, percent), 2)
            self.assertEqual(shell_wall_loops("", percent), 2)


class OneWallClipTest(unittest.TestCase):
    def setUp(self):
        self._saved = {key: os.environ.get(key) for key in _PRODUCTION}
        os.environ.update(_PRODUCTION)
        from shapely.geometry import Polygon

        self.shell = Polygon([(110, 5), (190, 5), (190, 45), (110, 45)])
        self.section = {"c": 12.0, "polys": [self.shell]}

    def tearDown(self):
        for key, value in self._saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def test_clip_sits_on_the_old_inner_centerline(self):
        import native_orthotic
        from shapely.geometry import LineString

        plan = native_orthotic._plan_layer(
            self.section, bottom_shell=False, density_percent=14, wall_loops=1
        )
        self.assertEqual(_features(plan), {"outer": 1})
        gaps = _edge_gaps(plan)
        self.assertGreaterEqual(len(gaps), 4)
        for gap in gaps:
            self.assertAlmostEqual(gap, 0.770, places=3)
        self.assertAlmostEqual(_overlap(plan), 0.230, places=3)
        # The band between the two-wall clip and this clip used to be the
        # inner wall. It is infill now.
        inner_inset = 0.5 + (1.0 - 0.230)
        two_wall = self.shell.buffer(-(inner_inset + 0.770))
        band = plan["bond_region"].difference(two_wall.buffer(0.02))
        length = 0.0
        for chain in plan["infill"]:
            length += LineString(chain).intersection(band).length
        self.assertGreater(band.area, 100.0)
        self.assertGreater(length, 20.0)
        # A direct call that does not ask for one wall stays on two walls,
        # including at Extra Soft. build_gcode is what passes wall_loops.
        historical = native_orthotic._plan_layer(
            self.section, bottom_shell=False, density_percent=14
        )
        self.assertEqual(_features(historical).get("inner"), 1)

    def test_soft_shell_pad_and_base_both_bond_to_the_outer_wall(self):
        import native_orthotic
        from shapely.geometry import LineString, box

        pad = box(100, 0, 150, 50)
        plan = native_orthotic._plan_layer(
            self.section,
            bottom_shell=False,
            density_percent=20,
            wall_loops=1,
            modifiers=[(pad, 32, None)],
        )
        self.assertEqual(_features(plan).get("inner", 0), 0)
        self.assertAlmostEqual(_overlap(plan), 0.230, places=3)
        bond = native_orthotic._bond_ring(plan["bond_region"])
        pad_len = 0.0
        base_len = 0.0
        for chain in plan["infill"]:
            line = LineString(chain)
            pad_len += line.intersection(bond.intersection(pad)).length
            base_len += line.intersection(bond.difference(pad)).length
        self.assertGreater(pad_len, 1.0)
        self.assertGreater(base_len, 1.0)

    def test_harder_shell_with_a_soft_pad_keeps_two_walls(self):
        import native_orthotic
        from shapely.geometry import box

        pad = box(100, 0, 150, 50)
        for percent in HARD_PRESETS:
            plain = native_orthotic._plan_layer(
                self.section, bottom_shell=False, density_percent=percent, wall_loops=2
            )
            regional = native_orthotic._plan_layer(
                self.section,
                bottom_shell=False,
                density_percent=percent,
                modifiers=[(pad, 14, None)],
            )
            self.assertGreaterEqual(_features(plain).get("inner", 0), 1)
            self.assertEqual(
                [(feature, list(pts)) for feature, pts, _w, _s in plain["walls"]],
                [(feature, list(pts)) for feature, pts, _w, _s in regional["walls"]],
            )
            self.assertTrue(plain["bond_region"].equals(regional["bond_region"]))

    def test_a_cavity_is_one_outer_perimeter(self):
        import native_orthotic
        from shapely.geometry import Polygon

        shell = Polygon(
            [(110, 5), (190, 5), (190, 45), (110, 45)],
            [[(140, 20), (160, 20), (160, 30), (140, 30)]],
        )
        plan = native_orthotic._plan_layer(
            {"c": 12.0, "polys": [shell]},
            bottom_shell=False,
            density_percent=14,
            wall_loops=1,
        )
        self.assertEqual(_features(plan).get("inner", 0), 0)
        holes = [
            pts for _feature, pts, _w, _s in plan["walls"] if isinstance(pts, native_orthotic._HoleRing)
        ]
        self.assertEqual(len(holes), 1)
        two = native_orthotic._plan_layer(
            {"c": 12.0, "polys": [shell]},
            bottom_shell=False,
            density_percent=26,
        )
        self.assertGreaterEqual(_features(two).get("inner", 0), 1)


def _outer_layers(text: str) -> tuple[int, int, int]:
    """Layers that contain an outer-wall extrusion, and inner-wall type lines."""
    feature = ""
    zone = None
    seen = []
    outer = set()
    inner = 0
    for line in text.splitlines():
        if line.startswith(";Z:"):
            zone = line.split(":", 1)[1]
            seen.append(zone)
        elif line.startswith(";TYPE:"):
            feature = line.split(":", 1)[1].strip()
            if feature == "Inner wall":
                inner += 1
        elif (
            feature == "Outer wall"
            and zone is not None
            and line.startswith("G1 ")
            and " E" in line
            and "X" in line
        ):
            outer.add(zone)
    return len(seen), sum(1 for zone in seen if zone in outer), inner


def _zhops(text: str) -> int:
    return sum(
        1
        for line in text.splitlines()
        if line.startswith("G1 ") and " Z" in line and (" X" in line or " Y" in line)
    )


class OneWallSliceTest(unittest.TestCase):
    """Synthetic arch. Production flags. No patient geometry."""

    @classmethod
    def setUpClass(cls):
        cls._saved = {key: os.environ.get(key) for key in _PRODUCTION}
        os.environ.update(_PRODUCTION)
        from test_native_dorsal_coast_seam import _arch_mesh

        cls._dir = tempfile.TemporaryDirectory()
        cls.mesh = Path(cls._dir.name) / "arch.stl"
        _arch_mesh(cls.mesh)

    @classmethod
    def tearDownClass(cls):
        cls._dir.cleanup()
        for key, value in cls._saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def _slice(self, material: str, percent: int):
        import native_orthotic

        emit = None
        if material != "apex_light":
            from server.chains.apex_core import _core_emit

            emit = _core_emit(material)
        return native_orthotic.slice_stl(
            self.mesh, material=material, density_percent=percent, emit=emit
        )

    def test_soft_shells_are_one_wall_and_clear_the_gates(self):
        from check_travel_wall_crossings import analyze

        for material in CORE_FAMILY:
            for percent in SOFT_PRESETS:
                with self.subTest(material=material, percent=percent):
                    text, report = self._slice(material, percent)
                    self.assertTrue(report["ok"], report)
                    self.assertEqual(report["wall_loops"], 1)
                    self.assertEqual(report["outside_segments"], 0)
                    self.assertEqual(report["leaders"], 0)
                    layers, with_outer, inner = _outer_layers(text)
                    self.assertGreater(layers, 10)
                    self.assertEqual(with_outer, layers)
                    self.assertEqual(inner, 0)
                    self.assertNotIn(";TYPE:Inner wall", text)
                    checks = {item["check"]: item for item in report["checks"]}
                    self.assertTrue(checks["skin_bond"]["ok"], checks["skin_bond"])
                    overlap = float(checks["skin_bond"]["detail"].split("min_overlap_mm=")[1].split()[0])
                    self.assertGreaterEqual(overlap, 0.230)
                    self.assertTrue(checks["travel_inside"]["ok"], checks["travel_inside"])
                    self.assertIn("segments_outside=0", checks["travel_inside"]["detail"])
                    self.assertIn("unrouted=0", checks["travel_inside"]["detail"])
                    self.assertEqual(checks["e_sanity"]["detail"], "bad_extrusions=0")
                    totals = analyze(text)["totals"]
                    self.assertEqual(totals["perimeter_crossings"], 0)
                    self.assertEqual(totals["seam_approaches"], 0)
                    self.assertEqual(totals["inner_crossings"], 0)
                    self.assertEqual(_zhops(text), 0)
                    self.assertIn("E0.00000", text)
                    self.assertIn("M73 P0", text)
                    self.assertIn("M73 P100 R0", text)
                    # Bounce scales the F1200 cap by 0.8. The other three
                    # materials keep the unscaled butt-joint ends.
                    if material == "apex_bounce":
                        self.assertIn("F960", text)
                    else:
                        self.assertIn("F1200", text)

    def test_light_and_harder_core_stay_two_walls(self):
        cases = [("apex_light", percent) for percent in (14, 20, 26, 32, 38)]
        cases += [("apex_core", percent) for percent in HARD_PRESETS]
        for material, percent in cases:
            with self.subTest(material=material, percent=percent):
                text, report = self._slice(material, percent)
                self.assertTrue(report["ok"])
                self.assertEqual(report["wall_loops"], 2)
                _layers, _outer, inner = _outer_layers(text)
                self.assertGreater(inner, 0)
                self.assertIn(";TYPE:Inner wall", text)


class RegionInsetTest(unittest.TestCase):
    def test_soft_shell_inset_is_the_old_inner_centerline(self):
        from server.region_infill import SPARSE_INSET_MM, _one_wall_inset_mm, sparse_inset_mm

        one = _one_wall_inset_mm("apex_core", 14)
        self.assertAlmostEqual(one, 1.27, places=3)
        self.assertAlmostEqual(one, sparse_inset_mm(1), places=6)
        self.assertAlmostEqual(_one_wall_inset_mm("apex_forge", 20), one, places=6)
        self.assertIsNone(_one_wall_inset_mm("apex_core", 26))
        self.assertIsNone(_one_wall_inset_mm("apex_core", 32))
        self.assertIsNone(_one_wall_inset_mm("apex_core", 38))
        self.assertIsNone(_one_wall_inset_mm("apex_light", 14))
        self.assertIsNone(_one_wall_inset_mm("apex_light", 20))
        self.assertAlmostEqual(SPARSE_INSET_MM, 2.04, places=3)
        self.assertAlmostEqual(SPARSE_INSET_MM, sparse_inset_mm(2), places=6)


class OneWallMoatTest(unittest.TestCase):
    """A coarse Soft field on a thin toe still has to reach the outer wall.

    Fixed gyroid is off, which is the spacing path. The 20% period can sit
    inside the clip on the taper. The clip is then traced so the overlap
    stays at least 0.230 mm and the old inner-wall band is not an empty ring.
    """

    def test_curved_toe_soft_shell_bonds_to_the_outer_wall(self):
        from check_travel_wall_crossings import analyze
        from server.chains.apex_core import _slice_native
        from server.threemf_modifiers import prepare_belt_3mf
        from test_apexcore_native import _curved_forefoot_tris, _forefoot_pad_box, _mirror_y
        from test_region_verify_speed import _write_regions

        saved = {
            key: os.environ.get(key)
            for key in ("VERTEXSLICE_APEXCORE_FIXED_GYROID", "VERTEXSLICE_FIXED_GYROID")
        }
        os.environ.pop("VERTEXSLICE_APEXCORE_FIXED_GYROID", None)
        os.environ.pop("VERTEXSLICE_FIXED_GYROID", None)
        try:
            mesh = _mirror_y(_curved_forefoot_tris())
            pad = _forefoot_pad_box(70.0, 150.0, 100.0, 180.0)
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                src = root / "model.3mf"
                _write_regions(src, mesh, [(pad, "20%", "pad")])
                prepped, meta = prepare_belt_3mf(
                    src, dest_dir=root / "prep", x_center_mm=140, print_direction="toe_first"
                )
                text, report = _slice_native(
                    prepped, meta, {"sparse_infill_density": "20%"}, "apex_core"
                )
        finally:
            for key, value in saved.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value
        self.assertTrue(report["ok"], report)
        self.assertEqual(report["wall_loops"], 1)
        checks = {item["check"]: item for item in report["checks"]}
        overlap = float(checks["skin_bond"]["detail"].split("min_overlap_mm=")[1].split()[0])
        self.assertGreaterEqual(overlap, 0.230)
        self.assertEqual(_outer_layers(text)[2], 0)
        self.assertNotIn(";TYPE:Inner wall", text)
        self.assertTrue(checks["travel_inside"]["ok"], checks["travel_inside"])
        self.assertEqual(checks["e_sanity"]["detail"], "bad_extrusions=0")
        totals = analyze(text)["totals"]
        self.assertEqual(totals["perimeter_crossings"], 0)
        self.assertEqual(totals["seam_approaches"], 0)
        self.assertEqual(totals["inner_crossings"], 0)
        self.assertEqual(_zhops(text), 0)
