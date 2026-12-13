"""A dorsal scallop the inset cannot route used to stay a straight chord.

The outer wall bridges a bite shallower than half a bead. The travel sits
on the dorsal side of that wall, so it misses every bead and the 2.5 mm
corridor has no replacement. The graze keep then emitted the chord. It is
one segment, inside the 0.6 mm buffer, with no lead-in and not tagged
unrouted.

Measured on this fixture before the outline walk, with the production
flags set:

  width 1.39 mm, depth 0.40 mm -> segments_outside=1 mm=1.39
  width 3.08 mm, depth 0.45 mm -> segments_outside=1 mm=3.08
  extruding_lead_ins=0 lead_ins_outside=0

The polygon is synthetic. No scan and no name.
"""
from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "experiments" / "native_slicer_handoff" / "engine"))


_PRODUCTION_FLAGS = (
    "VS_APEX_CORE_NATIVE",
    "VERTEXSLICE_APEXLIGHT_NATIVE",
    "VERTEXSLICE_APEXCORE_FIXED_GYROID",
    "VERTEXSLICE_WALL_SIMPLIFY",
    "VERTEXSLICE_RETRACT_OPTIMIZE",
    "VERTEXSLICE_MOTION_OPTIMIZE",
    "VERTEXSLICE_APEXLIGHT_ZERO_CROSS",
    "VERTEXSLICE_APEXLIGHT_SELECTIVE_RETRACT",
)


def _production_flags() -> None:
    for key in _PRODUCTION_FLAGS:
        os.environ[key] = "1"


def _scallop(width: float, depth: float):
    from shapely.geometry import Polygon

    mouth = 30.0
    x0, x1 = 40.0, 40.0 + width
    return Polygon(
        [
            (10.0, 0.0),
            (110.0, 0.0),
            (110.0, mouth),
            (x1, mouth),
            (x1, mouth - depth),
            (x0, mouth - depth),
            (x0, mouth),
            (10.0, mouth),
        ]
    )


def _walls(geom):
    outer = geom.buffer(-0.5)
    if outer.geom_type != "Polygon":
        outer = max(outer.geoms, key=lambda item: item.area)
    inner = outer.buffer(-0.8)
    if inner.is_empty:
        inner = outer.buffer(-0.3)
    if inner.geom_type != "Polygon":
        inner = max(inner.geoms, key=lambda item: item.area)
    return outer, inner


def _gcode(path) -> str:
    lines = [";LAYER_CHANGE", "G1 Z10.000"]
    lines.append("G1 X%.3f Y%.3f F12720" % path[0])
    for x, y in path[1:]:
        lines.append("G1 X%.3f Y%.3f F12720" % (x, y))
    return "\n".join(lines)


class DorsalScallopGrazeTest(unittest.TestCase):
    def setUp(self):
        self._saved_flags = {key: os.environ.get(key) for key in _PRODUCTION_FLAGS}
        _production_flags()

    def tearDown(self):
        for key, value in self._saved_flags.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def _route(self, width, depth):
        import native_orthotic

        geom = _scallop(width, depth)
        outer, inner = _walls(geom)
        start, end = (20.0, 29.75), (90.0, 29.75)
        moves = [
            ("outer", list(outer.exterior.coords), 1.0, 26.0, "extrude"),
            ("inner", list(inner.exterior.coords), 1.0, 42.0, "extrude"),
            ("travel", [start, end], None, 212.0, "interior"),
        ]
        routed = native_orthotic._enforce_apexlight_zero_cross(
            moves, {"index": 40, "c": 20.0}, geom
        )
        travel = next(item for item in routed if item[0] == "travel")
        edges = []
        for kind in ("outer", "inner"):
            kind_edges, _vertices = native_orthotic._printed_wall_edges(moves, kind)
            edges.extend(kind_edges)
        grid = native_orthotic._PrintedEdgeGrid(edges)
        return geom, travel, grid

    def test_shallow_scallops_stay_inside(self):
        import native_orthotic
        from native_validate import motion_defects

        # The straight chord is the pre-fix failure. The routed path is the fix.
        cases = ((1.39, 0.40, 1.39), (3.08, 0.45, 3.08))
        for width, depth, leaked in cases:
            geom, travel, grid = self._route(width, depth)
            straight = motion_defects(
                _gcode([(20.0, 29.75), (90.0, 29.75)]), [geom], [None], island_hops=True
            )
            self.assertEqual(straight["outside"], 1, straight["detail"])
            self.assertAlmostEqual(straight["outside_mm"], leaked, places=2)
            self.assertEqual(straight["extruding_lead_ins"], 0)
            self.assertEqual(straight["lead_ins_outside"], 0)
            self.assertIn(f"mm={leaked:.2f}", straight["detail"])
            self.assertIn("check=raw", straight["detail"])
            self.assertIn("kind=travel", straight["detail"])
            self.assertIn("buf_mm=0.00", straight["detail"])
            self.assertIn(f"raw_mm={leaked:.2f}", straight["detail"])
            self.assertIn("seg_len=", straight["detail"])
            self.assertIn("segments_outside=1", straight["detail"])
            self.assertIn("extruding_lead_ins=0", straight["detail"])
            self.assertIn("lead_ins_outside=0", straight["detail"])
            self.assertIn("layer=0", straight["detail"])

            motion = motion_defects(_gcode(travel[1]), [geom], [None], island_hops=True)
            self.assertEqual(motion["outside"], 0, f"w={width} {motion['detail']}")
            self.assertEqual(motion["extruding_lead_ins"], 0)
            self.assertEqual(motion["lead_ins_outside"], 0)
            self.assertNotIn("check=", motion["detail"])
            self.assertGreater(len(travel[1]), 2, width)
            self.assertEqual(travel[1][0], (20.0, 29.75))
            self.assertEqual(travel[1][-1], (90.0, 29.75))
            self.assertNotEqual(travel[4], "unrouted", width)
            self.assertFalse(native_orthotic._path_hits_grid(travel[1], grid), width)

    def test_clean_detail_keeps_the_historical_tokens(self):
        from shapely.geometry import box
        from native_validate import motion_defects

        zone = box(0, 0, 40, 20)
        text = _gcode([(5.0, 5.0), (15.0, 5.0)])
        motion = motion_defects(text, [zone], [None], island_hops=True)
        self.assertEqual(
            motion["detail"],
            "segments_outside=0 mm=0.00 extruding_lead_ins=0 lead_ins_outside=0",
        )

    def test_buffer_leak_names_the_worst_segment(self):
        from shapely.geometry import box
        from native_validate import motion_defects

        zone = box(0, 0, 10, 10)
        # Entirely outside the 0.6 mm buffer. One segment, no lead-in.
        text = _gcode([(20.0, 20.0), (23.08, 20.0)])
        motion = motion_defects(text, [zone], [None], island_hops=True)
        self.assertEqual(motion["outside"], 1, motion["detail"])
        self.assertIn("segments_outside=1", motion["detail"])
        self.assertIn("extruding_lead_ins=0", motion["detail"])
        self.assertIn("lead_ins_outside=0", motion["detail"])
        self.assertIn("layer=0", motion["detail"])
        self.assertIn("check=buf", motion["detail"])
        self.assertIn("kind=travel", motion["detail"])
        self.assertIn("seg_len=3.08", motion["detail"])
        self.assertIn("buf_mm=3.08", motion["detail"])
        self.assertIn("raw_mm=3.08", motion["detail"])


if __name__ == "__main__":
    unittest.main()
