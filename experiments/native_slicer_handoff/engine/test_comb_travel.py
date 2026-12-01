"""Comb boundary walk. Not the full Phase 1 suite."""

import unittest

from shapely.geometry import Polygon

from comb_travel import _comb, _segment_problem, route_in_polygon, route_travel


def _u():
    return Polygon([(0, 0), (30, 0), (30, 20), (20, 20), (20, 8), (10, 8), (10, 20), (0, 20)])


class CombTravelTest(unittest.TestCase):
    def test_bottom_travel_moves_to_the_inset_ring(self):
        outer = Polygon([(0, 0), (40, 0), (40, 20), (0, 20)])
        safe = outer.buffer(-1.5)
        islands = _comb(outer)
        path, reason = route_travel((2, 0.2), (38, 0.2), outer, safe, islands)
        self.assertEqual(reason, "")
        self.assertIsNotNone(path)
        self.assertEqual(path[0], (2.0, 0.2))
        self.assertEqual(path[-1], (38.0, 0.2))
        middle = [point for point in path if 10.0 < point[0] < 30.0]
        self.assertTrue(middle)
        self.assertGreater(min(point[1] for point in middle), 1.5)
        for left, right in zip(path, path[1:]):
            self.assertEqual(_segment_problem(left, right, outer, safe), "")

    def test_u_walks_around_the_notch(self):
        shape = _u()
        path = route_in_polygon((4, 16), (26, 16), shape)
        self.assertIsNotNone(path)
        self.assertTrue(any(point[1] < 8.05 for point in path))
        for point in path[1:-1]:
            self.assertFalse(10.05 < point[0] < 19.95 and point[1] > 8.05)

    def test_thin_strip_has_no_inset(self):
        outer = Polygon([(0, 0), (30, 0), (30, 2.0), (0, 2.0)])
        self.assertEqual(_comb(outer), [])
        safe = outer.buffer(-1.5)
        path, reason = route_travel((2, 0.2), (28, 0.2), outer, safe, [])
        self.assertIsNone(path)
        self.assertEqual(reason, "no_comb_inset")


if __name__ == "__main__":
    unittest.main()
