"""Legal-region travel: holes, channels, the belt floor, and island-hop audit."""
from __future__ import annotations

import sys
import time
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "experiments" / "native_slicer_handoff" / "engine"))

from shapely.geometry import LineString, Point, Polygon, box
from shapely.ops import unary_union

from interior_travel import route_legal_interior


class _Walls:
    """Vertical or horizontal bars. A proper crossing is blocked; an endpoint touch is not."""

    def __init__(self, edges):
        self.edges = edges

    def hits(self, x0, y0, x1, y1) -> bool:
        for ex0, ey0, ex1, ey1 in self.edges:
            if _proper_cross(x0, y0, x1, y1, ex0, ey0, ex1, ey1):
                return True
        return False


def _orient(ax, ay, bx, by, cx, cy) -> float:
    return (bx - ax) * (cy - ay) - (by - ay) * (cx - ax)


def _proper_cross(ax, ay, bx, by, cx, cy, dx, dy) -> bool:
    o1 = _orient(ax, ay, bx, by, cx, cy)
    o2 = _orient(ax, ay, bx, by, dx, dy)
    o3 = _orient(cx, cy, dx, dy, ax, ay)
    o4 = _orient(cx, cy, dx, dy, bx, by)
    eps = 1e-8
    if abs(o1) <= eps or abs(o2) <= eps or abs(o3) <= eps or abs(o4) <= eps:
        return False
    return o1 * o2 < 0.0 and o3 * o4 < 0.0


def _box(x0, y0, x1, y1) -> Polygon:
    return Polygon([(x0, y0), (x1, y0), (x1, y1), (x0, y1)])


def _segment_wall_distance(ax, ay, bx, by, walls) -> float:
    best = float("inf")
    abx, aby = bx - ax, by - ay
    for ex0, ey0, ex1, ey1 in walls:
        # Same predicate the router uses: a proper crossing is distance 0.
        o1 = (bx - ax) * (ey0 - ay) - (by - ay) * (ex0 - ax)
        o2 = (bx - ax) * (ey1 - ay) - (by - ay) * (ex1 - ax)
        o3 = (ex1 - ex0) * (ay - ey0) - (ey1 - ey0) * (ax - ex0)
        o4 = (ex1 - ex0) * (by - ey0) - (ey1 - ey0) * (bx - ex0)
        eps = 1e-9
        if abs(o1) > eps and abs(o2) > eps and abs(o3) > eps and abs(o4) > eps and o1 * o2 < 0.0 and o3 * o4 < 0.0:
            return 0.0
        for px, py in ((ax, ay), (bx, by)):
            dx, dy = ex1 - ex0, ey1 - ey0
            len2 = dx * dx + dy * dy
            if len2 <= 1e-18:
                best = min(best, ((px - ex0) ** 2 + (py - ey0) ** 2) ** 0.5)
                continue
            scale = max(0.0, min(1.0, ((px - ex0) * dx + (py - ey0) * dy) / len2))
            best = min(best, ((px - (ex0 + scale * dx)) ** 2 + (py - (ey0 + scale * dy)) ** 2) ** 0.5)
        for px, py in ((ex0, ey0), (ex1, ey1)):
            len2 = abx * abx + aby * aby
            if len2 <= 1e-18:
                best = min(best, ((px - ax) ** 2 + (py - ay) ** 2) ** 0.5)
                continue
            scale = max(0.0, min(1.0, ((px - ax) * abx + (py - ay) * aby) / len2))
            best = min(best, ((px - (ax + scale * abx)) ** 2 + (py - (ay + scale * aby)) ** 2) ** 0.5)
    return best


def _assert_wall_free(test, path, zone, grid):
    test.assertGreaterEqual(len(path), 2)
    line = LineString(path)
    test.assertLess(line.difference(zone).length, 1e-6)
    test.assertGreaterEqual(min(point[1] for point in path), -1e-9)
    for left, right in zip(path, path[1:]):
        test.assertFalse(grid.hits(left[0], left[1], right[0], right[1]))


class LegalInteriorTests(unittest.TestCase):
    def test_straight_chord_stays_direct(self):
        zone = _box(0, 0, 30, 12)
        result = route_legal_interior((2, 4), (24, 6), zone)
        self.assertEqual(result.status, "direct")
        self.assertEqual(result.path, [(2.0, 4.0), (24.0, 6.0)])

    def test_direct_does_not_need_a_search_budget(self):
        zone = _box(0, 0, 30, 12)
        result = route_legal_interior((2, 4), (24, 6), zone, max_nodes=0)
        self.assertEqual(result.status, "direct")
        self.assertIsNotNone(result.path)

    def test_hole_is_walked_not_crossed(self):
        hole = _box(15, 10, 25, 20)
        zone = _box(0, 0, 40, 30).difference(hole)
        result = route_legal_interior((5, 15), (35, 15), zone)
        self.assertEqual(result.status, "routed")
        path = LineString(result.path)
        self.assertTrue(path.intersection(hole.buffer(-0.05)).is_empty)
        self.assertTrue(zone.buffer(0.08).covers(path))
        self.assertGreater(path.length, 30.0)

    def test_narrow_channel_is_used(self):
        zone = unary_union([
            _box(0, 0, 10, 10),
            _box(10, 4.4, 20, 5.6),
            _box(20, 0, 30, 10),
        ])
        result = route_legal_interior((2, 2), (28, 8), zone)
        self.assertIn(result.status, ("routed", "direct"))
        channel = _box(10, 4.4, 20, 5.6)
        self.assertGreater(LineString(result.path).intersection(channel.buffer(-0.02)).length, 5.0)
        self.assertTrue(zone.buffer(0.08).covers(LineString(result.path)))

    def test_sub_rim_notch_is_walked(self):
        """A short chord under the 0.501 mm rim is still routed.

        Both ends sit in the outline. The straight chord leaves it by less
        than the rim and still sits inside the 0.6 mm buffer, so a stub edge
        is shorter than the walk. The search has to return the walk.
        """
        notch = Polygon([(19.6, 20), (20.4, 20), (20, 19.55)])
        zone = _box(0, 0, 40, 20).difference(notch)
        start, end = (19.3, 19.8), (20.7, 19.8)
        line = LineString([start, end])
        self.assertTrue(zone.covers(Point(start)))
        self.assertTrue(zone.covers(Point(end)))
        self.assertFalse(zone.buffer(0.05).covers(line))
        self.assertLess(float(line.difference(zone).length), 0.501)
        result = route_legal_interior(start, end, zone)
        self.assertEqual(result.status, "routed")
        self.assertTrue(zone.buffer(0.05).covers(LineString(result.path)))

    def test_notch_is_not_cut(self):
        bite = Polygon([(16, 20), (24, 20), (20, 12)])
        zone = _box(0, 0, 40, 20).difference(bite)
        result = route_legal_interior((5, 18), (35, 18), zone)
        self.assertEqual(result.status, "routed")
        self.assertTrue(LineString(result.path).intersection(bite.buffer(-0.05)).is_empty)
        self.assertTrue(zone.buffer(0.08).covers(LineString(result.path)))

    def test_deposited_wall_is_an_obstacle(self):
        zone = _box(0, 0, 40, 20)
        grid = _Walls([(20, 0, 20, 16)])
        result = route_legal_interior((5, 10), (35, 10), zone, grid)
        self.assertEqual(result.status, "routed")
        for left, right in zip(result.path, result.path[1:]):
            self.assertFalse(grid.hits(left[0], left[1], right[0], right[1]))
        self.assertTrue(any(point[1] > 16.0 for point in result.path))

    def test_disconnected_islands_are_not_bridged(self):
        zone = unary_union([_box(0, 0, 12, 12), _box(30, 0, 42, 12)])
        result = route_legal_interior((2, 6), (36, 6), zone)
        self.assertEqual(result.status, "disconnected")
        self.assertIsNone(result.path)

    def test_belt_floor_removes_the_only_bridge(self):
        bridge = _box(4, -6, 16, 0)
        zone = unary_union([_box(0, 0, 4, 12), bridge, _box(16, 0, 20, 12)])
        result = route_legal_interior((2, 6), (18, 6), zone)
        self.assertEqual(result.status, "disconnected")
        self.assertIsNone(result.path)

    def test_endpoint_below_the_floor_is_not_clamped(self):
        zone = _box(0, 0, 20, 10)
        result = route_legal_interior((4, -1.5), (12, 4), zone)
        self.assertEqual(result.status, "disconnected")
        self.assertIsNone(result.path)

    def test_exhausted_budget_is_a_search_failure(self):
        hole = _box(15, 10, 25, 20)
        zone = _box(0, 0, 40, 30).difference(hole)
        result = route_legal_interior((5, 15), (35, 15), zone, max_nodes=0)
        self.assertEqual(result.status, "search_failed")
        self.assertIsNone(result.path)
        islands = unary_union([_box(0, 0, 8, 8), _box(20, 0, 28, 8)])
        blocked = route_legal_interior((2, 4), (24, 4), islands, max_nodes=0)
        self.assertEqual(blocked.status, "disconnected")

    def test_repeat_is_the_same_path(self):
        hole = _box(15, 10, 25, 20)
        zone = _box(0, 0, 40, 30).difference(hole)
        cache = {}
        first = route_legal_interior((5, 15), (35, 15), zone, cache=cache)
        second = route_legal_interior((5, 15), (35, 15), zone, cache=cache)
        self.assertEqual(first.path, second.path)
        self.assertEqual(first.status, second.status)

    def test_search_stays_bounded(self):
        hole = _box(15, 10, 25, 20)
        zone = _box(0, 0, 40, 30).difference(hole)
        cache = {}
        started = time.perf_counter()
        for _ in range(25):
            route_legal_interior((5, 15), (35, 15), zone, cache=cache)
        elapsed = time.perf_counter() - started
        self.assertLess(elapsed, 2.0)


class DepositedObstacleTests(unittest.TestCase):
    """Wall segments inside one polygon. A miss here is not a disconnected island."""

    def test_baffle_inside_a_walled_box_is_routed(self):
        zone = box(0, 0, 40, 20)
        walls = [
            (20, 1, 20, 15),
            (1, 1, 39, 1),
            (1, 19, 39, 19),
            (1, 1, 1, 19),
            (39, 1, 39, 19),
        ]
        grid = _Walls(walls)
        result = route_legal_interior((5, 10), (35, 10), zone, grid)
        # Known valid route with at least 2 mm clearance.
        valid_path = [(5, 10), (18, 17), (22, 17), (35, 10)]
        self.assertGreaterEqual(min(_segment_wall_distance(*left, *right, walls) for left, right in zip(valid_path, valid_path[1:])), 2.0 - 1e-6)
        _assert_wall_free(self, valid_path, zone, grid)
        self.assertEqual(result.status, "routed")
        _assert_wall_free(self, result.path, zone, grid)

    def test_multiple_obstacles_are_threaded(self):
        zone = box(0, 0, 50, 20)
        walls = [
            (12, 1, 12, 14),
            (26, 6, 26, 19),
            (38, 1, 38, 14),
            (1, 1, 49, 1),
            (1, 19, 49, 19),
            (1, 1, 1, 19),
            (49, 1, 49, 19),
        ]
        grid = _Walls(walls)
        result = route_legal_interior((6, 10), (44, 10), zone, grid)
        self.assertEqual(result.status, "routed")
        _assert_wall_free(self, result.path, zone, grid)
        self.assertGreater(max(point[1] for point in result.path), 14.0)
        self.assertLess(min(point[1] for point in result.path), 6.0)

    def test_staggered_walls_follow_the_s_curve(self):
        zone = box(0, 0, 50, 20)
        walls = [
            (12, 0, 12, 15),
            (25, 5, 25, 20),
            (38, 0, 38, 15),
            (1, 1, 49, 1),
            (1, 19, 49, 19),
            (1, 1, 1, 19),
            (49, 1, 49, 19),
        ]
        grid = _Walls(walls)
        result = route_legal_interior((5, 10), (45, 10), zone, grid)
        self.assertEqual(result.status, "routed")
        _assert_wall_free(self, result.path, zone, grid)
        high = [point for point in result.path if 10.0 <= point[0] <= 16.0]
        low = [point for point in result.path if 22.0 <= point[0] <= 28.0]
        self.assertTrue(high and max(point[1] for point in high) > 15.0)
        self.assertTrue(low and min(point[1] for point in low) < 5.0)

    def test_corridor_tighter_than_nozzle_clearance_is_used(self):
        """A door narrower than the nozzle radius is still a legal corridor.

        Clearance prefers a path off the bead. It must not report the ends
        as walled off when a polyline can pass the door without crossing a
        centerline.
        """
        zone = box(0, 0, 40, 20)
        walls = [
            (20, 0, 20, 9.85),
            (20, 10.15, 20, 20),
        ]
        grid = _Walls(walls)
        result = route_legal_interior((5, 16), (35, 16), zone, grid)
        self.assertEqual(result.status, "routed")
        _assert_wall_free(self, result.path, zone, grid)
        door = LineString(result.path).intersection(_box(19.0, 9.85, 21.0, 10.15))
        self.assertGreater(door.length, 0.2)

    def test_narrow_corridor_is_used(self):
        zone = box(0, 0, 40, 20)
        # A 2 mm door. Every other vertical line is a wall down to the boundary.
        walls = [
            (20, 0, 20, 9),
            (20, 11, 20, 20),
        ]
        grid = _Walls(walls)
        # The straight chord sits on the upper wall. The 2 mm door is the corridor.
        result = route_legal_interior((5, 16), (35, 16), zone, grid)
        self.assertEqual(result.status, "routed")
        _assert_wall_free(self, result.path, zone, grid)
        door = LineString(result.path).intersection(_box(19.0, 9.0, 21.0, 11.0))
        self.assertGreater(door.length, 1.0)

    def test_enclosed_perimeter_is_not_crossed(self):
        zone = box(0, 0, 40, 20)
        walls = [
            (14, 6, 26, 6),
            (26, 6, 26, 14),
            (26, 14, 14, 14),
            (14, 14, 14, 6),
        ]
        grid = _Walls(walls)
        blocked = route_legal_interior((5, 10), (20, 10), zone, grid)
        self.assertEqual(blocked.status, "disconnected")
        self.assertIsNone(blocked.path)
        around = route_legal_interior((5, 10), (35, 10), zone, grid)
        self.assertEqual(around.status, "routed")
        _assert_wall_free(self, around.path, zone, grid)
        self.assertTrue(LineString(around.path).intersection(_box(14.2, 6.2, 25.8, 13.8)).is_empty)


class IslandHopAuditTests(unittest.TestCase):
    def test_open_gap_is_a_hop_and_a_hole_crossing_is_not(self):
        from native_validate import _island_hop, motion_defects

        foot = _box(0, 0, 30, 20)
        leader = _box(40, 0, 52, 12)
        material = unary_union([foot, leader])
        gap = LineString([(30, 10), (40, 6)])
        self.assertTrue(_island_hop(gap, material))
        exempt = motion_defects(
            "\n".join(
                [
                    ";LAYER_CHANGE",
                    "G1 Z1.000 F12720",
                    "G1 X30.000 Y10.000 F12720",
                    "G1 X40.000 Y6.000 F12720",
                ]
            ),
            [material],
            [None],
            island_hops=True,
        )
        self.assertEqual(exempt["outside"], 0)

        punched = unary_union([
            _box(0, 0, 40, 30).difference(_box(15, 10, 25, 20)),
            _box(50, 0, 62, 12),
        ])
        through = LineString([(8, 15), (55, 6)])
        self.assertFalse(_island_hop(through, punched))
        leaked = motion_defects(
            "\n".join(
                [
                    ";LAYER_CHANGE",
                    "G1 Z1.000 F12720",
                    "G1 X8.000 Y15.000 F12720",
                    "G1 X55.000 Y6.000 F12720",
                ]
            ),
            [punched],
            [None],
            island_hops=True,
        )
        self.assertGreater(leaked["outside"], 0)


if __name__ == "__main__":
    unittest.main()
