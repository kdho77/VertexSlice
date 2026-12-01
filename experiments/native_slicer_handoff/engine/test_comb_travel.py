"""Avoid-crossing boundary walk and the thin-section heel inset."""

import unittest

from shapely.geometry import LineString, Point, Polygon

from comb_travel import _clean, measure_path, route_in_polygon, route_travel


def _u():
    return Polygon([(0, 0), (30, 0), (30, 20), (20, 20), (20, 8), (10, 8), (10, 20), (0, 20)])


class CombTravelTest(unittest.TestCase):
    def test_bottom_travel_leaves_the_bead(self):
        outer = Polygon([(0, 0), (40, 0), (40, 20), (0, 20)])
        path, kind = route_travel((2, 0.2), (38, 0.2), outer)
        self.assertEqual(kind, "orca")
        self.assertEqual(path[0], (2.0, 0.2))
        self.assertEqual(path[-1], (38.0, 0.2))
        middle = [point for point in path if 10.0 < point[0] < 30.0]
        self.assertTrue(middle)
        self.assertGreater(min(point[1] for point in middle), 0.5)
        self.assertTrue(_clean(measure_path(path, outer)))

    def test_u_walks_around_the_notch(self):
        shape = _u()
        path = route_in_polygon((4, 16), (26, 16), shape)
        self.assertIsNotNone(path)
        self.assertTrue(any(point[1] < 8.05 for point in path))
        for point in path[1:-1]:
            self.assertFalse(10.05 < point[0] < 19.95 and point[1] > 8.05)

    def test_thin_strip_stays_inside(self):
        # 2 mm tall: the 0.85 mm ring still exists. The path must not cross
        # out or ride the bead the way the straight line along y=0.2 does.
        outer = Polygon([(0, 0), (30, 0), (30, 2.0), (0, 2.0)])
        path, kind = route_travel((2, 0.2), (28, 0.2), outer)
        self.assertIsNotNone(path)
        self.assertIn(kind, ("orca", "heel"))
        self.assertTrue(_clean(measure_path(path, outer)))

    def test_clean_travel_is_not_rewritten(self):
        outer = Polygon([(0, 0), (40, 0), (40, 20), (0, 20)])
        path, kind = route_travel((10, 10), (30, 10), outer)
        self.assertEqual(kind, "clean")
        self.assertEqual(path, [(10.0, 10.0), (30.0, 10.0)])

    def test_notch_chord_stays_inside(self):
        shape = _u()
        path, kind = route_travel((4, 16), (26, 16), shape)
        self.assertIsNotNone(path)
        self.assertIn(kind, ("orca", "heel"))
        self.assertTrue(_clean(measure_path(path, shape)))
        self.assertTrue(any(point[1] < 9.0 for point in path))
        self.assertGreater(shape.buffer(0.15).intersection(LineString(path)).length, LineString(path).length - 0.2)
        for point in path:
            self.assertLess(Point(point).distance(shape), 0.15)

    def test_point_outside_the_outer_wall_has_no_inside_path(self):
        outer = Polygon([(0, 0), (40, 0), (40, 20), (0, 20)])
        path, kind = route_travel((10, 10), (10, -2), outer)
        self.assertIsNone(path)
        self.assertIn("outer wall", kind)


if __name__ == "__main__":
    unittest.main()
