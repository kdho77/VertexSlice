"""Layer-entry travels that step outside the previous outline.

The next seam can sit more than 0.6 mm outside the previous section. The
whole chord then fails on both layers: on the new one the nozzle starts
outside the rim, and on the previous one the seam itself is past the rim.
Widening the 0.6 mm pad does not fix that. The handoff is split on the two
outlines.

Every fixture here is synthetic. No patient geometry.
"""
from __future__ import annotations

import math
import os
import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "validation"))
sys.path.insert(0, str(REPO / "experiments" / "native_slicer_handoff" / "engine"))
sys.path.insert(0, str(REPO / "scripts" / "g2b_heelmod"))


def _plan(poly):
    return {
        "material": poly,
        "outers": [],
        "inners": [],
        "walls": [],
        "infill": [],
        "sparse": False,
    }


def _segments_outside(zone, paths):
    """``motion_defects`` for one layer of travels. Same ``segments_outside`` token."""
    from native_validate import motion_defects

    lines = [";LAYER_CHANGE", ";Z:1.000"]
    for path in paths:
        for x, y in path:
            lines.append(f"G1 X{x:.3f} Y{y:.3f} F12720")
    text = "\n".join(lines) + "\n"
    return motion_defects(text, [zone], [None], island_hops=True)


def _split_entry(start, end, prev_poly, new_poly):
    import native_orthotic

    split = native_orthotic._park_offbelt_entry(
        start, end, [], _plan(prev_poly), next_plan=_plan(new_poly)
    )
    return split


def _assert_both_inside(test, prev_poly, new_poly, prefix, suffix):
    import native_orthotic

    prev_zone, prev_prep = native_orthotic._layer_zone_prep(_plan(prev_poly))
    new_zone, new_prep = native_orthotic._layer_zone_prep(_plan(new_poly))
    test.assertTrue(native_orthotic._path_stays_in_zone(prefix, prev_zone, prev_prep))
    test.assertTrue(native_orthotic._path_stays_in_zone(suffix, new_zone, new_prep))
    prev_report = _segments_outside(prev_poly, [prefix])
    new_report = _segments_outside(new_poly, [suffix])
    test.assertEqual(prev_report["outside"], 0, prev_report["detail"])
    test.assertEqual(new_report["outside"], 0, new_report["detail"])
    test.assertIn("segments_outside=0", prev_report["detail"])
    test.assertIn("segments_outside=0", new_report["detail"])
    test.assertEqual(prefix[-1], suffix[0])


class LayerEntrySplitTest(unittest.TestCase):
    def test_straight_edge_step_out_stays_inside_both_layers(self):
        """seg_len=2.49 with 1.99 mm of the chord outside the new raw polygon.

        Parking that whole chord on the previous layer still leaves 0.50 mm
        outside the 0.6 mm rim. The split has to put each piece on its own layer.
        """
        from shapely.geometry import LineString, Polygon

        import native_orthotic

        prev = Polygon([(-20.0, 0.0), (1.39, 0.0), (1.39, 20.0), (-20.0, 20.0)])
        new = Polygon([(1.99, 0.0), (30.0, 0.0), (30.0, 20.0), (1.99, 20.0)])
        start = (0.0, 10.0)
        end = (2.49, 10.0)
        chord = LineString([start, end])
        raw = chord.difference(new)
        prev_buf = chord.difference(prev.buffer(0.6))
        self.assertAlmostEqual(chord.length, 2.49, delta=0.005)
        self.assertAlmostEqual(raw.length, 1.99, delta=0.02)
        self.assertAlmostEqual(prev_buf.length, 0.50, delta=0.02)
        self.assertGreater(end[0] - 1.39, 0.6)
        self.assertFalse(native_orthotic._point_near_zone(end, prev))
        before = _segments_outside(new, [[start, end]])
        self.assertGreater(before["outside"], 0, before["detail"])
        self.assertIn("seg_len=2.49", before["detail"])
        self.assertIn("raw_mm=1.99", before["detail"])

        split = _split_entry(start, end, prev, new)
        self.assertIsInstance(split, tuple)
        prefix, suffix = split
        _assert_both_inside(self, prev, new, prefix, suffix)

    def test_angled_and_long_step_outs_stay_inside_both_layers(self):
        from shapely.geometry import LineString, Polygon

        import native_orthotic

        # 3.97 mm chord, not perpendicular to the shared edge.
        prev = Polygon([(0.0, 0.0), (30.0, 0.0), (30.0, 40.0), (0.0, 40.0)])
        new = Polygon([(30.45, 0.0), (70.0, 0.0), (70.0, 40.0), (30.45, 40.0)])
        angle = math.radians(32.0)
        start = (27.40, 10.0)
        end = (start[0] + 3.97 * math.cos(angle), start[1] + 3.97 * math.sin(angle))
        chord = LineString([start, end])
        self.assertAlmostEqual(chord.length, 3.97, delta=0.01)
        self.assertGreater(float(chord.difference(new).length), 0.6)
        self.assertFalse(native_orthotic._point_near_zone(end, prev))
        self.assertGreater(_segments_outside(new, [[start, end]])["outside"], 0)
        split = _split_entry(start, end, prev, new)
        self.assertIsInstance(split, tuple)
        _assert_both_inside(self, prev, new, split[0], split[1])

        # Longer than 4.5 mm, against a slanted edge.
        prev = Polygon([(0.0, 0.0), (20.0, 0.0), (23.0, 20.0), (0.0, 20.0)])
        new = Polygon([(20.7, 0.0), (23.7, 20.0), (50.0, 20.0), (50.0, 0.0)])
        start = (18.5, 8.0)
        end = (24.5, 12.0)
        chord = LineString([start, end])
        self.assertGreater(chord.length, 4.5)
        self.assertFalse(native_orthotic._point_near_zone(end, prev))
        self.assertFalse(prev.intersects(new))
        self.assertGreater(_segments_outside(new, [[start, end]])["outside"], 0)
        split = _split_entry(start, end, prev, new)
        self.assertIsInstance(split, tuple)
        _assert_both_inside(self, prev, new, split[0], split[1])

    def test_out_of_zone_unrouted_is_not_retagged_fallback(self):
        """``_enforce_apexlight_zero_cross`` must not hide an outside chord.

        The travel starts 3 mm past the outline and crosses the only wall.
        No in-zone route exists. The kept tag stays ``unrouted``, so a later
        count cannot report unrouted=0.
        """
        from shapely.geometry import Point, Polygon

        import native_orthotic

        wall = [(0.0, 0.0), (20.0, 0.0), (20.0, 12.0), (0.0, 12.0), (0.0, 0.0)]
        zone = Polygon([(-0.5, -0.5), (20.5, -0.5), (20.5, 12.5), (-0.5, 12.5)])
        start = (-4.0, 6.0)
        end = (10.0, 6.0)
        self.assertGreater(float(Point(start).distance(zone)), 3.0)
        moves = [
            ("outer", wall, 1.0, 35.0, "extrude"),
            ("travel", [start, end], None, 212.0, "unrouted"),
        ]
        updated = native_orthotic._enforce_apexlight_zero_cross(moves, zone=zone)
        travels = [item for item in updated if item[0] == "travel"]
        self.assertEqual(len(travels), 1)
        _kind, pts, _w, _s, tag = travels[0]
        self.assertEqual(tag, "unrouted")
        self.assertEqual(pts[0], start)
        self.assertEqual(pts[-1], end)
        unrouted = sum(1 for item in updated if item[0] == "travel" and item[4] == "unrouted")
        self.assertGreater(unrouted, 0)
        self.assertNotEqual(tag, "fallback")


def _part_point(mx, my, plane):
    from constants import SQRT2

    return (float(mx), float(plane - my / SQRT2), float(my / SQRT2))


def _foot(y0, y1, arch, shift):
    ring = [
        (122.0, y0),
        (174.0, y0),
        (174.0, y1),
        (170.0, y1 + arch),
        (122.0, y1),
    ]
    return [(x + shift, y) for x, y in ring]


def _steep_loft_tris():
    """Foot sole, then a run of sections translated past each other.

    Consecutive steep sections do not overlap. Their 0.6 mm rims still meet,
    which is the handoff the entry split has to use. Synthetic only.
    """
    import numpy as np
    from constants import plane_z

    rows = []
    shift = 0.0
    for index in range(4, 162):
        if index < 36:
            y1 = 3.2
        elif index < 140:
            y1 = 3.2 + 8.0 * (index - 36) / 104.0
        else:
            y1 = 11.2 + 6.0 * min(index - 140, 12) / 12.0
        y0 = 0.0
        arch = 14.0 if 70 <= index <= 105 else 0.0
        if index >= 152:
            y0 = 4.0
            y1 = 16.0
            arch = 0.0
            shift += 52.8
        rows.append((plane_z(index) + 0.20, _foot(y0, y1, arch, shift)))
    tris = []
    for (c0, p0), (c1, p1) in zip(rows, rows[1:]):
        count = len(p0)
        for index in range(count):
            a = _part_point(*p0[index], c0)
            b = _part_point(*p0[(index + 1) % count], c0)
            c = _part_point(*p1[(index + 1) % count], c1)
            d = _part_point(*p1[index], c1)
            tris.append((a, b, c))
            tris.append((a, c, d))
    for plane, ring, flip in ((rows[0][0], rows[0][1], True), (rows[-1][0], rows[-1][1], False)):
        cx = sum(point[0] for point in ring) / len(ring)
        cy = sum(point[1] for point in ring) / len(ring)
        center = _part_point(cx, cy, plane)
        for index in range(len(ring)):
            a = _part_point(*ring[index], plane)
            b = _part_point(*ring[(index + 1) % len(ring)], plane)
            tris.append((center, b, a) if flip else (center, a, b))
    return np.asarray(tris, dtype=np.float64)


class SteepLoftEntryTest(unittest.TestCase):
    def test_nonoverlapping_loft_travel_inside_passes(self):
        from shapely.ops import unary_union

        from check_travel_wall_crossings import PRODUCTION_FLAGS, apply_production_flags
        import native_orthotic

        saved = {key: os.environ.get(key) for key in PRODUCTION_FLAGS}
        apply_production_flags()
        try:
            tris = _steep_loft_tris()
            sections = native_orthotic.sections_of(tris, 0.0)
            separated = 0
            farthest = 0.0
            for left, right in zip(sections, sections[1:]):
                gap = float(unary_union(left["polys"]).distance(unary_union(right["polys"])))
                farthest = max(farthest, gap)
                if gap > 0.05:
                    separated += 1
                    self.assertLess(gap, 1.2, "rims must still meet so a handoff exists")
            self.assertGreater(separated, 0)
            self.assertGreater(farthest, 0.2)

            text, report = native_orthotic.build_gcode(tris, density_percent=20, material="apex_core")
            travel = next(item for item in report["checks"] if item["check"] == "travel_inside")
            self.assertTrue(travel["ok"], travel["detail"])
            self.assertIn("segments_outside=0", travel["detail"])
            self.assertIn("unrouted=0", travel["detail"])
            self.assertEqual(report["outside_segments"], 0)
            self.assertIn(";LAYER_CHANGE", text)
        finally:
            for key, old in saved.items():
                if old is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = old


if __name__ == "__main__":
    unittest.main()
