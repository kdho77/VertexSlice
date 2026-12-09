"""The native belt scan runs to the end of the part.

A fixed ``range(1, 500)`` stopped at layer 499 and still returned G-code, which
cut the heel cup off a long insole. These meshes are synthetic. No patient file.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

import numpy as np

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "validation"))
sys.path.insert(0, str(REPO / "experiments" / "native_slicer_handoff" / "engine"))

from constants import LAYER_STEP, plane_z  # noqa: E402
import native_orthotic  # noqa: E402
from native_orthotic import NativeValidationError  # noqa: E402


def _prism(x_near, x_far, y0, y1, z0, z1) -> np.ndarray:
    """Closed tapered box. ``x_near`` is the cross-belt span at ``y0``."""
    verts = [
        (x_near[0], y0, z0),
        (x_near[1], y0, z0),
        (x_far[1], y1, z0),
        (x_far[0], y1, z0),
        (x_near[0], y0, z1),
        (x_near[1], y0, z1),
        (x_far[1], y1, z1),
        (x_far[0], y1, z1),
    ]
    faces = (
        (0, 2, 1),
        (0, 3, 2),
        (4, 5, 6),
        (4, 6, 7),
        (0, 1, 5),
        (0, 5, 4),
        (2, 3, 7),
        (2, 7, 6),
        (1, 2, 6),
        (1, 6, 5),
        (0, 4, 7),
        (0, 7, 3),
    )
    tris = [[verts[i], verts[j], verts[k]] for i, j, k in faces]
    return np.asarray(tris, dtype=np.float64)


def _x_width(section) -> float:
    xs = []
    for poly in section["polys"]:
        minx, _miny, maxx, _maxy = poly.bounds
        xs.extend((minx, maxx))
    return float(max(xs) - min(xs))


class NativeSectionCapTest(unittest.TestCase):
    def test_long_insole_slices_past_499_to_its_end(self):
        # Belt extent past plane 499 (Z 324.619). Heel (high Y) is the narrow end.
        length = 360.0
        tris = _prism((90.0, 190.0), (142.0, 158.0), 0.0, length, 0.0, 6.0)
        zmax = float((tris[:, :, 1] + tris[:, :, 2]).max())
        self.assertGreater(zmax, plane_z(500))

        sections = native_orthotic.sections_of(tris, 0.0)

        self.assertGreater(len(sections), 499)
        self.assertGreater(sections[-1]["index"], 499)
        self.assertLessEqual(sections[-1]["c"], zmax + 1e-4)
        self.assertGreaterEqual(sections[-1]["c"], zmax - LAYER_STEP - 0.001)
        self.assertLess(_x_width(sections[-1]), 30.0)
        self.assertGreater(_x_width(sections[0]), 80.0)
        self.assertLess(_x_width(sections[-1]), _x_width(sections[0]))
        indexes = [section["index"] for section in sections]
        self.assertEqual(indexes, list(range(indexes[0], indexes[0] + len(indexes))))
        # The next plane is past the part, so the scan stopped on the mesh end.
        self.assertGreater(plane_z(sections[-1]["index"] + 1), zmax + 1e-4)

    def test_stretched_stock_insole_reaches_past_499(self):
        """The orthocad sample, lengthened on the belt to 350 mm, is not cut at layer 499.

        The last plane can be a tip cap below the minimum section area. The
        scan still has to clear the end of the part, and the heel has to narrow.
        """
        from meshio import read_stl
        from server.chains.apex_core import prepare_belt_stl

        sample = REPO / "validation" / "test_models" / "orthocad_sample_top_insole.stl"
        placed, _meta = prepare_belt_stl(sample)
        tris = np.array(read_stl(placed), dtype=np.float64, copy=True)
        height = tris[:, :, 2]
        belt = tris[:, :, 1] + height
        belt_min = float(belt.min())
        belt_max = float(belt.max())
        target = 350.0
        factor = (target - belt_min) / (belt_max - belt_min)
        tris[:, :, 1] = belt_min + (belt - belt_min) * factor - height
        zmax = float((tris[:, :, 1] + tris[:, :, 2]).max())
        self.assertGreater(zmax, 340.0)

        sections = native_orthotic.sections_of(tris, 0.0)

        self.assertGreater(sections[-1]["index"], 499)
        self.assertGreater(len(sections), 499)
        self.assertGreater(plane_z(sections[-1]["index"] + 2), zmax)
        widths = [_x_width(section) for section in sections[-10:]]
        self.assertGreater(widths[0], 40.0)
        self.assertLess(widths[-1], 20.0)
        self.assertGreater(widths[0], widths[-1])

    def test_gap_before_the_end_refuses_instead_of_truncating(self):
        # Two solids with a belt gap. The old scan stopped at the gap and
        # returned the first solid. That G-code must not be emitted.
        toe = _prism((90.0, 190.0), (90.0, 190.0), 0.0, 30.0, 0.0, 6.0)
        heel = _prism((120.0, 160.0), (130.0, 150.0), 80.0, 110.0, 0.0, 6.0)
        tris = np.concatenate([toe, heel], axis=0)
        zmax = float((tris[:, :, 1] + tris[:, :, 2]).max())
        self.assertGreater(zmax, 100.0)

        with self.assertRaises(NativeValidationError) as caught:
            native_orthotic.build_gcode(tris, density_percent=26)
        message = str(caught.exception)
        self.assertIn("slice_reaches_end", message)
        self.assertIn("not fully sliced", message)
        self.assertIn("below part end", message)
        self.assertTrue(message.startswith("native ApexCore validation failed:"))

    def test_second_perimeter_follows_section_thickness(self):
        """A thin band has no second perimeter. A thick one keeps the 0.77 mm inset."""
        import math

        from shapely.geometry import LineString

        light = native_orthotic._LightProfile()

        def plan(height, profile, ceiling):
            tris = _prism((100.0, 160.0), (100.0, 160.0), 0.0, 40.0, 0.0, height)
            sections = native_orthotic.sections_of(tris, 0.0)
            section = sections[len(sections) // 2]
            return native_orthotic._plan_layer(
                section,
                bottom_shell=False,
                material_profile=profile,
                forefoot_single_wall=ceiling,
            )

        def height_for(thickness):
            return thickness / math.sqrt(2.0)

        def inners(layer):
            return [pts for feature, pts, _w, _s in layer["walls"] if feature == "inner"]

        thin = plan(height_for(3.2), light, False)
        mid = plan(height_for(5.5), light, False)
        mid_core = plan(height_for(5.5), None, True)
        thick = plan(height_for(9.0), None, True)
        self.assertEqual(inners(thin), [])
        self.assertTrue(any(feature == "outer" for feature, *_rest in thin["walls"]))
        self.assertGreater(len(inners(mid)), 0)
        self.assertEqual(inners(mid_core), [])
        self.assertGreater(len(inners(thick)), 0)
        outer = next(pts for feature, pts, _w, _s in thick["walls"] if feature == "outer")
        gap = LineString(inners(thick)[0]).distance(LineString(outer))
        self.assertAlmostEqual(gap, 0.77, delta=0.02)

    def test_short_prism_still_stops_on_the_mesh_end(self):
        tris = _prism((100.0, 160.0), (110.0, 150.0), 0.0, 40.0, 0.0, 4.0)
        zmax = float((tris[:, :, 1] + tris[:, :, 2]).max())
        self.assertLess(zmax, plane_z(499))
        sections = native_orthotic.sections_of(tris, 0.0)
        self.assertGreater(len(sections), 0)
        self.assertLess(len(sections), 499)
        self.assertGreaterEqual(sections[-1]["c"], zmax - LAYER_STEP - 0.001)
        self.assertGreater(plane_z(sections[-1]["index"] + 1), zmax + 1e-4)


if __name__ == "__main__":
    unittest.main()
