"""Belt-line entry whose start sits just past the new 0.6 mm rim.

The chord is on Y 0.090. Its start is about 0.7 mm outside the new outline,
so the 0.6 mm buffer does not contain it, and the chord rides the previous
belt bead. The outline split and the Y >= 0 jog of the whole chord both
decline. The handoff steps inward, off the bead, to a point both rims
contain. Every vertex stays at Y >= 0. Synthetic geometry only.
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "validation"))
sys.path.insert(0, str(REPO / "experiments" / "native_slicer_handoff" / "engine"))

BELT_Y = 0.09


def _plan(poly):
    return {
        "material": poly,
        "outers": [],
        "inners": [],
        "walls": [],
        "infill": [],
        "sparse": False,
    }


def _geometry():
    """Previous tongue on the belt, a gap the chord crosses, and a new slant.

    The start is on the previous belt edge. The new outline's slant leaves
    that point about 0.67 mm outside. An inner bead blocks a +Y jog of the
    whole chord. Y 0 is outside the previous rim through the gap.
    """
    from shapely.geometry import Polygon
    from shapely.ops import unary_union

    tongue = Polygon([(147.5, BELT_Y), (151.0, BELT_Y), (151.0, 1.35), (147.5, 1.35)])
    body = Polygon([(126.0, 1.35), (156.0, 1.35), (156.0, 24.0), (126.0, 24.0)])
    dip = Polygon([(142.6, 0.40), (144.3, 0.40), (144.3, 1.35), (142.6, 1.35)])
    prev = unary_union([tongue, body, dip])
    new = Polygon(
        [
            (120.0, BELT_Y),
            (143.381, BELT_Y),
            (144.2, 0.85),
            (156.0, 0.85),
            (156.0, 24.0),
            (120.0, 24.0),
        ]
    )
    return prev, new


def _moves():
    """Belt bead, the inner bead above it, and the new layer's belt bead."""
    return [
        ("outer", [(151.0, BELT_Y), (147.5, BELT_Y)], 1.0, 20.0, "extrude"),
        ("inner", [(151.0, 0.86), (147.5, 0.86)], 1.0, 20.0, "extrude"),
        ("outer", [(147.5, 1.35), (151.0, 1.35)], 1.0, 20.0, "extrude"),
    ]


def _next_moves():
    return [
        ("outer", [(120.0, BELT_Y), (143.381, BELT_Y)], 1.0, 20.0, "extrude"),
    ]


class BeltOutsideEntryTest(unittest.TestCase):
    def test_start_past_the_new_rim_steps_inward(self):
        from shapely.geometry import LineString, Point

        import native_orthotic
        from server.printers import apply_y_travel_floor

        prev, new = _geometry()
        start = (149.178, BELT_Y)
        end = (143.381, BELT_Y)
        outside = float(Point(start).distance(new))
        self.assertGreater(outside, 0.6)
        self.assertLess(outside, 0.8)
        self.assertTrue(native_orthotic._point_near_zone(end, prev))
        self.assertFalse(native_orthotic._point_near_zone(start, new))
        chord = LineString([start, end])
        leaked = float(chord.difference(new.buffer(0.6)).length)
        self.assertGreater(leaked, 1.0)

        prev_moves = _moves()
        next_moves = _next_moves()
        zone, prep = native_orthotic._layer_zone_prep(_plan(prev))
        grid = native_orthotic._previous_wall_grid(prev_moves)
        self.assertIsNone(
            native_orthotic._route_nonnegative_belt_detour(start, end, zone, prep, grid)
        )
        self.assertIsNone(
            native_orthotic._split_layer_entry_handoff(
                start, end, prev_moves, _plan(prev), _plan(new), next_moves
            )
        )

        parked = native_orthotic._park_offbelt_entry(
            start, end, prev_moves, _plan(prev), next_plan=_plan(new), next_moves=next_moves
        )
        self.assertIsInstance(parked, tuple)
        prefix, suffix = parked
        self.assertGreaterEqual(min(point[1] for point in prefix + suffix), 0.0)
        self.assertEqual(prefix[0], start)
        self.assertEqual(suffix[-1], end)
        self.assertEqual(prefix[-1], suffix[0])
        prev_zone, prev_prep = native_orthotic._layer_zone_prep(_plan(prev))
        next_zone, next_prep = native_orthotic._layer_zone_prep(_plan(new))
        self.assertTrue(native_orthotic._path_strictly_in_rim(prefix, prev_zone, prev_prep))
        self.assertTrue(native_orthotic._path_strictly_in_rim(suffix, next_zone, next_prep))
        self.assertFalse(native_orthotic._path_hits_grid(prefix, grid))
        self.assertFalse(
            native_orthotic._path_hits_grid(suffix, native_orthotic._previous_wall_grid(next_moves))
        )
        lines = [f"G1 X{point[0]:.3f} Y{point[1]:.3f} F12720" for point in prefix + suffix[1:]]
        text = "\n".join(lines) + "\n"
        self.assertEqual(apply_y_travel_floor(text), text)


if __name__ == "__main__":
    unittest.main()
