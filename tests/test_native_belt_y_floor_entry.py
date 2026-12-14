"""Belt-line entry that rides a printed bead stays at Y >= 0.

The straight chord is inside the previous 0.6 mm rim and outside the next
one. It is also colinear with the outer wall, and the corner bead blocks a
+Y diagonal. A dip below Y 0 would miss the bead, then the export floor
would rewrite that vertex to Y 0.090 and put the nozzle back on the bead.
The jog stops at Y 0. Synthetic geometry only. No patient mesh.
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


def _moves():
    """Belt bead, the corner beside the start, and the inner bead above it.

    A +Y jog from the start has to cross that corner. The inner bead blocks
    a taller lift. The open side is below the belt, down to Y 0.
    """
    return [
        (
            "outer",
            [(131.737, BELT_Y), (101.644, BELT_Y)],
            1.0,
            20.0,
            "extrude",
        ),
        (
            "outer",
            [(131.70, 3.0), (131.70, BELT_Y)],
            1.0,
            20.0,
            "extrude",
        ),
        (
            "inner",
            [(130.826, 0.86), (102.567, 0.86)],
            1.0,
            20.0,
            "extrude",
        ),
    ]


class BeltYFloorEntryTest(unittest.TestCase):
    def test_bead_ride_dips_to_y0_not_below(self):
        from shapely.geometry import Polygon

        import native_orthotic
        from server.printers import apply_y_travel_floor

        # The chord sits on the bottom edge. Y 0 is 0.09 mm outside, inside
        # the 0.6 mm rim. The next outline has stepped back, so the chord leaks.
        prev = Polygon([(100.0, BELT_Y), (140.0, BELT_Y), (140.0, 30.0), (100.0, 30.0)])
        new = Polygon([(100.0, BELT_Y), (129.5, BELT_Y), (129.5, 30.0), (100.0, 30.0)])
        start = (131.737, BELT_Y)
        end = (129.243, BELT_Y)
        moves = _moves()
        zone, prep = native_orthotic._layer_zone_prep(_plan(prev))
        grid = native_orthotic._previous_wall_grid(moves)
        routed = native_orthotic._route_nonnegative_belt_detour(
            start, end, zone, prep, grid
        )
        self.assertIsNotNone(routed)
        self.assertGreaterEqual(min(point[1] for point in routed), 0.0)
        self.assertLess(min(point[1] for point in routed), BELT_Y)
        self.assertTrue(all(point[1] <= BELT_Y + 1e-9 for point in routed))
        self.assertEqual(routed[0], start)
        self.assertEqual(routed[-1], end)
        self.assertTrue(native_orthotic._whole_chord_park_ok(routed, zone, prep, grid))
        # The floor must not move this path. A vertex below 0 would become
        # Y 0.090, which is the failing chord.
        lines = [
            f"G1 X{point[0]:.3f} Y{point[1]:.3f} F12720" for point in routed
        ]
        text = "\n".join(lines) + "\n"
        self.assertEqual(apply_y_travel_floor(text), text)

        parked = native_orthotic._park_offbelt_entry(
            start, end, moves, _plan(prev), next_plan=_plan(new), next_moves=[]
        )
        self.assertIsInstance(parked, list)
        self.assertGreaterEqual(min(point[1] for point in parked), 0.0)

    def test_notch_past_the_rim_is_not_stolen(self):
        """A belt chord that leaves the previous rim stays with the handoff.

        The right-foot notch is this shape: the middle of the chord is more
        than 0.6 mm outside the previous outline. A Y 0 dip does not bring
        it back. The entry split still owns that chord.
        """
        from shapely.geometry import Polygon

        import native_orthotic

        # Two islands. The chord crosses the open gap between them.
        prev = Polygon(
            [(143.0, BELT_Y), (144.2, BELT_Y), (144.2, 8.0), (143.0, 8.0)]
        ).union(
            Polygon([(147.2, BELT_Y), (148.5, BELT_Y), (148.5, 8.0), (147.2, 8.0)])
        )
        start = (147.902, BELT_Y)
        end = (143.385, BELT_Y)
        moves = [
            ("outer", [(149.0, BELT_Y), (143.0, BELT_Y)], 1.0, 20.0, "extrude"),
        ]
        routed = native_orthotic._route_nonnegative_belt_detour(
            start,
            end,
            prev,
            native_orthotic._layer_zone_prep(_plan(prev))[1],
            native_orthotic._previous_wall_grid(moves),
        )
        self.assertIsNone(routed)


if __name__ == "__main__":
    unittest.main()
