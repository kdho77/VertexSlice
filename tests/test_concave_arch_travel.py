"""Internal travel across a concave arch must not cross a wall.

The straight chord is the production rejection
``perimeter X104.766 Y20.547 -> X108.932 Y18.181``: one end sits in the
arch cavity, and the chord cuts the outer perimeter and an inner wall.

The low-Y chord is the later rejection
``perimeter X165.576 Y8.052 -> X157.540 Y5.670``. The arch there is thinner
than the 0.28 mm erosion, so that piece no longer holds the nozzle, and the
0.40 mm door step does not fit the exit. The section is synthetic. No
patient mesh.
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "experiments" / "native_slicer_handoff" / "engine"))

ARCH_START = (104.766, 20.547)
ARCH_END = (108.932, 18.181)
LOW_Y_START = (165.576, 8.052)
LOW_Y_END = (157.540, 5.670)


def _low_y_shell():
    """Wide foot plus a belt-edge arch about 4 mm thick around the chord.

    The spine stops short of the far endpoint so that end sits just outside
    the arch, as a cavity exit does. The straight chord still crosses the
    outer wall and an inner wall. The section is synthetic.
    """
    from shapely.geometry import LineString, box
    from shapely.ops import unary_union

    # 55% of the way from the inside start toward the outside end. The end
    # stays within the cavity-exit margin and outside the shell.
    tip = (
        LOW_Y_START[0] + 0.55 * (LOW_Y_END[0] - LOW_Y_START[0]),
        LOW_Y_START[1] + 0.55 * (LOW_Y_END[1] - LOW_Y_START[1]),
    )
    spine = LineString([(150.0, 18.0), (160.0, 12.0), LOW_Y_START, tip])
    arch = spine.buffer(2.05, cap_style=1, join_style=1)
    shell = unary_union([box(140.0, 14.0, 190.0, 42.0), arch]).buffer(0)
    return shell


def _arch_shell():
    from shapely.geometry import Polygon, box

    cavity = Polygon(
        [
            (102.0, 10.0),
            (114.0, 10.0),
            (112.2, 18.6),
            (108.5, 21.6),
            (104.4, 18.4),
            (102.0, 10.0),
        ]
    )
    shell = box(96.0, 10.0, 120.0, 30.0).difference(cavity).buffer(0)
    return shell


def _offset_wall(poly, dist):
    inset = poly.buffer(-dist, join_style=2, mitre_limit=2.0)
    if not inset.is_valid:
        inset = inset.buffer(0)
    if inset.geom_type == "MultiPolygon":
        inset = max(inset.geoms, key=lambda part: part.area)
    return inset


def _ring(poly):
    return [(float(x), float(y)) for x, y in poly.exterior.coords]


def _wall_moves(shell):
    walls = (
        ("outer", _offset_wall(shell, 0.45)),
        ("inner", _offset_wall(shell, 1.15)),
        ("inner", _offset_wall(shell, 1.85)),
    )
    return [(kind, _ring(poly), 1.0, 10.0, None) for kind, poly in walls]


def _grade(moves, travel):
    """Closed wall loops, then one travel. The nozzle starts on each loop."""
    from server.final_gcode import inspect_final_gcode

    lines = ["M83", "G90", ";LAYER_CHANGE", ";Z:10.000"]
    for kind, pts, _width, _speed, _tag in moves:
        if kind == "travel" or not pts:
            continue
        lines.append(";TYPE:%s" % ("Outer wall" if kind == "outer" else "Inner wall"))
        lines.append("G92 X%.3f Y%.3f" % (pts[0][0], pts[0][1]))
        for x, y in pts[1:]:
            lines.append("G1 X%.3f Y%.3f E0.01000 F1000" % (x, y))
    lines.append("G92 X%.3f Y%.3f" % (travel[0][0], travel[0][1]))
    lines.append(";TYPE:Travel")
    for x, y in travel[1:]:
        lines.append("G1 X%.3f Y%.3f F12000" % (x, y))
    lines.append(";TYPE:Sparse infill")
    lines.append("G1 X%.3f Y%.3f E0.02000 F1000" % (travel[-1][0], travel[-1][1] + 0.4))
    return inspect_final_gcode("\n".join(lines) + "\n", "apex_v2")


class ConcaveArchTravel(unittest.TestCase):
    """The cavity chord is a counted crossing. The eroded walk is not."""

    def test_arch_chord_stays_off_the_perimeter_and_the_inner_wall(self):
        import native_orthotic

        shell = _arch_shell()
        walls = _wall_moves(shell)
        moves = walls + [("travel", [ARCH_START, ARCH_END], 0.0, 0.0, "unrouted")]
        straight = _grade(walls, [ARCH_START, ARCH_END])
        self.assertGreaterEqual(straight["perimeter_crossings"], 1)
        self.assertGreaterEqual(straight["inner_crossings"], 1)
        self.assertIn(
            "perimeter X104.766 Y20.547 -> X108.932 Y18.181",
            straight["examples"],
        )

        routed = native_orthotic._enforce_apexlight_zero_cross(moves, {"index": 1}, shell)
        walls_after = [item for item in routed if item[0] != "travel"]
        self.assertEqual(walls_after, walls)
        travel = next(item for item in routed if item[0] == "travel")
        self.assertEqual(travel[1][0], ARCH_START)
        self.assertEqual(travel[1][-1], ARCH_END)
        self.assertGreater(len(travel[1]), 2)
        self.assertNotEqual(travel[4], "fallback")
        self.assertNotEqual(travel[4], "unrouted")

        after = _grade(walls, travel[1])
        self.assertEqual(after["perimeter_crossings"], 0)
        self.assertEqual(after["inner_crossings"], 0)
        self.assertEqual(after["examples"], [])

    def test_low_y_narrow_arch_does_not_keep_the_straight_chord(self):
        import native_orthotic

        shell = _low_y_shell()
        walls = _wall_moves(shell)
        straight = _grade(walls, [LOW_Y_START, LOW_Y_END])
        self.assertGreaterEqual(straight["perimeter_crossings"], 1)
        self.assertGreaterEqual(straight["inner_crossings"], 1)
        self.assertIn(
            "perimeter X165.576 Y8.052 -> X157.540 Y5.670",
            straight["examples"],
        )

        moves = walls + [("travel", [LOW_Y_START, LOW_Y_END], 0.0, 0.0, "unrouted")]
        routed = native_orthotic._enforce_apexlight_zero_cross(moves, {"index": 1}, shell)
        walls_after = [item for item in routed if item[0] != "travel"]
        self.assertEqual(walls_after, walls)
        travel = next(item for item in routed if item[0] == "travel")
        self.assertEqual(travel[1][0], LOW_Y_START)
        self.assertEqual(travel[1][-1], LOW_Y_END)
        self.assertGreater(len(travel[1]), 2)
        self.assertNotEqual(travel[4], "fallback")
        self.assertNotEqual(travel[4], "unrouted")
        # The rejected production move is one raw segment. Keeping it is the bug.
        self.assertNotEqual(travel[1], [LOW_Y_START, LOW_Y_END])

        after = _grade(walls, travel[1])
        self.assertEqual(after["perimeter_crossings"], 0)
        self.assertEqual(after["inner_crossings"], 0)
        self.assertEqual(after["examples"], [])


if __name__ == "__main__":
    unittest.main()
