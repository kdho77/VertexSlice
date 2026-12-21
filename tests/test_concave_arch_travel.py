"""Internal travel across a concave arch must not cross a wall.

The straight chord is the production rejection
``perimeter X104.766 Y20.547 -> X108.932 Y18.181``: one end sits in the
arch cavity, and the chord cuts the outer perimeter and an inner wall.
The section is synthetic. No patient mesh.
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
        self.assertNotEqual(travel[1], [ARCH_START, ARCH_END])
        self.assertNotEqual(travel[4], "fallback")

        after = _grade(walls, travel[1])
        self.assertEqual(after["perimeter_crossings"], 0)
        self.assertEqual(after["inner_crossings"], 0)
        self.assertEqual(after["examples"], [])


if __name__ == "__main__":
    unittest.main()
