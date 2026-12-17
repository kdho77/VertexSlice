"""Belt-notch layer entry whose leak is under the travel threshold.

Design 83ed86a4, left foot, layers 202 and 203. The nozzle finishes the
previous belt seam at (135.52592, 0.09) and the next outer wall starts at
(134.4168, 0.09). The chord crosses a vertical notch face. 0.009 mm sticks
past the 0.6 mm rim, which ``motion_defects`` ignores, so segments_outside
stays 0. The start itself is 0.609 mm outside the new outline, so no route
on that layer can cover it and the tag stays unrouted. The previous outline
still holds both ends. The belt-gap lift changes wall side and is rejected.
The off-belt park on the previous layer is the route that clears unrouted.
"""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "experiments" / "native_slicer_handoff" / "engine"))

FIXTURE = REPO / "tests" / "data" / "belt_notch_unrouted_202_203.json"
PREV_NOZZLE = (135.52592, 0.09)


def _ring(raw):
    ext = raw["ext"]
    return ext[:-1] if ext[0] == ext[-1] else ext


def _plan(poly, index):
    import native_orthotic

    section = {
        "index": index,
        "c": 130.0,
        "polys": [poly],
        "thickness": 8,
        "open_chains": 0,
        "open_mm": 0,
        "loops": 1,
    }
    return native_orthotic._plan_layer(
        section, bottom_shell=False, density_percent=26, wall_loops=2
    )


def _wall_moves(plan):
    return [(feature, pts, width, speed, "extrude") for feature, pts, width, speed in plan["walls"]]


class UnroutedBeltNotchTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from shapely.geometry import Polygon

        data = json.loads(FIXTURE.read_text())
        cls.prev_poly = Polygon(_ring(data["202"])).buffer(0)
        cls.new_poly = Polygon(_ring(data["203"])).buffer(0)
        cls.prev_plan = _plan(cls.prev_poly, 202)
        cls.new_plan = _plan(cls.new_poly, 203)
        cls.prev_moves = _wall_moves(cls.prev_plan)
        cls.new_moves = _wall_moves(cls.new_plan)

    def test_sub_buffer_notch_is_parked_before_the_advance(self):
        from shapely.geometry import LineString, Point

        import native_orthotic

        entry = native_orthotic._layer_entry(PREV_NOZZLE, self.new_moves, self.new_plan)
        self.assertIsNotNone(entry)
        self.assertEqual(entry[4], "unrouted")
        self.assertEqual(len(entry[1]), 2)
        start, end = entry[1]
        self.assertAlmostEqual(start[0], 135.52592, places=4)
        self.assertAlmostEqual(start[1], 0.09, places=4)
        self.assertAlmostEqual(end[1], 0.09, places=4)
        chord = LineString([(float(start[0]), float(start[1])), (float(end[0]), float(end[1]))])
        leak = float(chord.difference(self.new_poly.buffer(0.6)).length)
        start_dist = float(Point(start).distance(self.new_poly))
        self.assertAlmostEqual(leak, 0.00911, delta=0.001)
        self.assertAlmostEqual(start_dist, 0.609, delta=0.002)
        self.assertGreater(start_dist, 0.6)
        self.assertFalse(native_orthotic._entry_counted_outside(entry[1], self.new_plan))
        self.assertFalse(native_orthotic._point_near_zone(start, self.new_plan["material"]))
        self.assertTrue(self.prev_poly.buffer(0.6).covers(chord))

        from native_validate import motion_defects

        straight = "\n".join(
            [
                ";LAYER_CHANGE",
                ";Z:132.059",
                f"G1 X{start[0]:.5f} Y{start[1]:.5f} F12720",
                f"G1 X{end[0]:.5f} Y{end[1]:.5f} F12720",
            ]
        )
        report = motion_defects(straight + "\n", [self.new_poly], [None], island_hops=True)
        self.assertEqual(report["outside"], 0, report["detail"])

        candidate = native_orthotic._route_belt_gap_before_advance(
            start, end, self.prev_moves, self.prev_plan
        )
        prev_zone, prev_prep = native_orthotic._layer_zone_prep(self.prev_plan)
        prev_grid = native_orthotic._previous_wall_grid(self.prev_moves)
        self.assertIsNotNone(candidate)
        self.assertFalse(
            native_orthotic._whole_chord_park_ok(candidate, prev_zone, prev_prep, prev_grid)
        )
        self.assertTrue(native_orthotic._changes_wall_side(candidate, prev_grid))

        before = len(self.prev_moves)
        settled = native_orthotic._settle_layer_entry(
            entry, self.new_plan, self.prev_moves, self.prev_plan, self.new_moves
        )
        self.assertIsNone(settled)
        self.assertEqual(len(self.prev_moves), before + 1)
        kind, path, _width, _speed, tag = self.prev_moves[-1]
        self.assertEqual(kind, "travel")
        self.assertEqual(tag, "interior")
        self.assertEqual(path[0], (float(start[0]), float(start[1])))
        self.assertEqual(path[-1], (float(end[0]), float(end[1])))
        self.assertLess(max(point[1] for point in path), 1.2)
        self.assertGreaterEqual(min(point[1] for point in path), 0.0)
        self.assertTrue(native_orthotic._whole_chord_park_ok(path, prev_zone, prev_prep, prev_grid))
        self.assertNotEqual(path, candidate)
        parked_lines = [";LAYER_CHANGE", ";Z:131.409"]
        for x, y in path:
            parked_lines.append(f"G1 X{x:.5f} Y{y:.5f} F12720")
        parked_report = motion_defects(
            "\n".join(parked_lines) + "\n", [self.prev_poly], [None], island_hops=True
        )
        self.assertEqual(parked_report["outside"], 0, parked_report["detail"])
        unrouted = [
            item
            for item in self.prev_moves
            if item[0] == "travel" and item[4] == "unrouted"
        ]
        self.assertEqual(unrouted, [])
