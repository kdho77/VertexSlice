"""General interior routing runs only after the production travel fails.

The retract pair stays when that chord still passes the export checks.
``_route_general_interior`` still runs when the chord is a counted crossing,
a hole entry, or an unroutable belt move. No design is special-cased.
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "experiments" / "native_slicer_handoff" / "engine"))

from shapely.geometry import box
from shapely.prepared import prep


def _travel_xy(lines):
    points = []
    for line in lines:
        if not line.startswith("G1 X"):
            continue
        x = y = None
        for word in line.split():
            if word.startswith("X"):
                x = float(word[1:])
            elif word.startswith("Y"):
                y = float(word[1:])
        if x is not None and y is not None:
            points.append((x, y))
    return points


def _segment_clearance(path, walls) -> float:
    import native_orthotic

    best = float("inf")
    for left, right in zip(path, path[1:]):
        for ex0, ey0, ex1, ey1 in walls:
            if native_orthotic._PrintedEdgeGrid([(ex0, ey0, ex1, ey1)]).hits(left[0], left[1], right[0], right[1]):
                return 0.0
            best = min(
                best,
                native_orthotic._point_seg_dist(left[0], left[1], ex0, ey0, ex1, ey1),
                native_orthotic._point_seg_dist(right[0], right[1], ex0, ey0, ex1, ey1),
                native_orthotic._point_seg_dist(ex0, ey0, left[0], left[1], right[0], right[1]),
                native_orthotic._point_seg_dist(ex1, ey1, left[0], left[1], right[0], right[1]),
            )
    return best


class _Calls:
    def __init__(self, real):
        self.real = real
        self.n = 0

    def __call__(self, *args, **kwargs):
        self.n += 1
        return self.real(*args, **kwargs)


class PlannerGateTests(unittest.TestCase):
    def test_strict_meter_sliver_inside_the_rim_is_kept(self):
        """Failing the 0.05 mm meter is not enough to call the general router."""
        import native_orthotic
        from shapely.geometry import LineString

        zone = box(0, 0, 40, 20)
        zone_prep = prep(zone.buffer(0.6))
        path = [(1.0, -0.2), (4.0, -0.2)]
        self.assertFalse(native_orthotic._outline_prepared(zone).covers(LineString(path)))
        self.assertFalse(native_orthotic._emitted_travel_outside(path, zone, zone_prep))
        self.assertEqual(
            native_orthotic._correct_strict_segments(path, zone, zone_prep, None, None),
            path,
        )
        self.assertFalse(
            native_orthotic._kept_chord_needs_recovery(path, zone, zone_prep, None, None)
        )

    def test_same_island_nick_is_walked_and_a_gap_is_not(self):
        """A nick stays under 70% of the chord. A gap is the rest of it."""
        import native_orthotic
        from shapely.geometry import Polygon

        nicked = Polygon(
            [(0, 0), (40, 0), (40, 20), (22, 20), (22, 19.4), (21, 19.4), (21, 20), (0, 20)]
        )
        nick = [(16.0, 19.85), (26.0, 19.85)]
        self.assertTrue(native_orthotic._outline_nick(*nick, nicked))
        opened = Polygon(
            [(0, 0), (40, 0), (40, 20), (32, 20), (32, 10), (10, 10), (10, 20), (0, 20)]
        )
        gap = [(10.0, 19.9), (32.0, 19.9)]
        self.assertFalse(native_orthotic._outline_nick(*gap, opened))
        zone_prep = prep(nicked.buffer(0.6))
        routed = native_orthotic._correct_strict_segments(nick, nicked, zone_prep, None, None)
        self.assertGreater(len(routed), 2)
        self.assertFalse(native_orthotic._path_has_outline_nick(routed, nicked))


class RetractGateTests(unittest.TestCase):
    def _zone(self, geom):
        return geom, prep(geom.buffer(0.6))

    def test_seam_approach_keeps_the_retract_pair(self):
        """A chord that only meets a wall at a seam approach is already safe.

        Older routers declining must not replace that 1.5 mm pair.
        """
        import native_orthotic

        zone, zone_prep = self._zone(box(0, 0, 40, 20))
        wall = (5.0, 0.0, 5.0, 20.0)
        grid = native_orthotic._PrintedEdgeGrid([wall])
        path = [(4.8, 10.0), (8.0, 10.0)]
        self.assertTrue(native_orthotic._path_hits_grid(path, grid))
        self.assertFalse(
            native_orthotic._emitted_retract_needs_recovery(path, zone, zone_prep, grid, None)
        )
        out = native_orthotic._Out()
        out.repair_travel = True
        out.travel_grid = grid
        out.travel_outer_grid = grid
        out.travel_zone = zone
        out.travel_zone_prep = zone_prep
        spy = _Calls(native_orthotic._route_general_interior)
        with (
            patch.object(native_orthotic, "_route_zero_cross", return_value=None),
            patch.object(native_orthotic, "_route_notch_channel", return_value=None),
            patch.object(native_orthotic, "_route_general_interior", spy),
        ):
            out.travel(path, "interior")
        self.assertEqual(spy.n, 0)
        self.assertIn("G1 E-1.5 F1800", out.lines)
        self.assertIn("G1 E1.50 F1800", out.lines)
        self.assertEqual(_travel_xy(out.lines), [(4.8, 10.0), (8.0, 10.0)])

    def test_counted_crossing_reaches_general_and_clears_the_baffle(self):
        """Ends far from the bead are a counted crossing. The replacement keeps 0.500 mm."""
        import native_orthotic

        zone, zone_prep = self._zone(box(0, 0, 40, 20))
        baffle = (20.0, 1.0, 20.0, 15.0)
        grid = native_orthotic._PrintedEdgeGrid([baffle])
        path = [(5.0, 10.0), (35.0, 10.0)]
        self.assertTrue(
            native_orthotic._emitted_retract_needs_recovery(path, zone, zone_prep, grid, None)
        )
        out = native_orthotic._Out()
        out.repair_travel = True
        out.travel_grid = grid
        out.travel_outer_grid = grid
        out.travel_zone = zone
        out.travel_zone_prep = zone_prep
        spy = _Calls(native_orthotic._route_general_interior)
        with (
            patch.object(native_orthotic, "_route_zero_cross", return_value=None),
            patch.object(native_orthotic, "_route_notch_channel", return_value=None),
            patch.object(native_orthotic, "_route_general_interior", spy),
        ):
            out.travel(path, "interior")
        self.assertGreaterEqual(spy.n, 1)
        points = _travel_xy(out.lines)
        self.assertGreater(len(points), 2)
        self.assertGreaterEqual(_segment_clearance(points, [baffle]), 0.5 - 1e-6)
        self.assertFalse(native_orthotic._path_hits_grid(points, grid))

    def test_hole_between_islands_is_not_a_safe_retract(self):
        """The x=16 and x=20 gaps enter a hole. That retract is not a hop."""
        import native_orthotic
        from native_validate import _island_hop
        from shapely.geometry import LineString

        for origin in (16, 20):
            material = box(0, 0, 10, 10).difference(box(2, 2, 8, 8)).union(box(origin, 0, origin + 10, 10))
            path = [(1.0, 5.0), (origin + 1.0, 5.0)]
            self.assertFalse(_island_hop(LineString(path), material), origin)
            zone_prep = prep(material.buffer(0.6))
            self.assertTrue(
                native_orthotic._emitted_retract_needs_recovery(path, material, zone_prep, None, None),
                origin,
            )
            wall = (5.0, 0.0, 5.0, 10.0)
            grid = native_orthotic._PrintedEdgeGrid([wall])
            out = native_orthotic._Out()
            out.repair_travel = True
            out.travel_grid = grid
            out.travel_outer_grid = grid
            out.travel_zone = material
            out.travel_zone_prep = zone_prep
            spy = _Calls(native_orthotic._route_general_interior)
            with (
                patch.object(native_orthotic, "_route_zero_cross", return_value=None),
                patch.object(native_orthotic, "_route_notch_channel", return_value=None),
                patch.object(native_orthotic, "_route_general_interior", spy),
            ):
                out.travel(path, "interior")
            self.assertGreaterEqual(spy.n, 1, origin)

    def test_belt_gap_reaches_general_when_earlier_routers_decline(self):
        import native_orthotic

        zone = box(0, 0, 40, 12)
        baffle = [(20.0, 0.0), (20.0, 8.0)]
        moves = [("outer", baffle, 0.42, 10.0, None)]
        plan = {
            "material": zone,
            "outers": [zone],
            "inners": [],
            "walls": [("outer", baffle, 0.42, 10.0)],
        }
        start = (5.0, native_orthotic.BELT_Y)
        end = (35.0, native_orthotic.BELT_Y)
        spy = _Calls(native_orthotic._route_general_interior)
        with (
            patch.object(native_orthotic, "_route_belt_lift", return_value=None),
            patch.object(native_orthotic, "_route_zero_cross", return_value=None),
            patch.object(native_orthotic, "_route_general_interior", spy),
        ):
            routed = native_orthotic._route_belt_gap_before_advance(start, end, moves, plan)
        self.assertGreaterEqual(spy.n, 1)
        self.assertIsNotNone(routed)
        self.assertGreater(len(routed), 2)
        grid = native_orthotic._PrintedEdgeGrid([(20.0, 0.0, 20.0, 8.0)])
        self.assertFalse(native_orthotic._path_hits_grid(routed, grid))


if __name__ == "__main__":
    unittest.main()
