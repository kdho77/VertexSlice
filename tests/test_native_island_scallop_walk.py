"""A counter-to-counter chord across a slanted scallop stays on the outline.

The ends sit on two separate counters, so the travel is an island hop and the
notch walk is the only thing that can replace the chord. The walk follows a
slanted edge. One end of that edge is an intersection, not a stored vertex, and
GEOS reports the whole edge as outside the raw polygon even though every sample
is on the boundary. The rim test used to reject the walk for that artifact and
keep the straight chord.

That chord is one segment. It stays inside the 0.6 mm buffer, so the first
outside-length loop is quiet, and the raw scallop leak is a few millimetres.
The tag is island, so the unrouted count stays 0. Reversing the outline
reverses the edge the predicate mis-reports, so the paired foot already
walked and the failure showed up on one foot only. Letters are frames, not
a name. The sole is synthetic.
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "experiments" / "native_slicer_handoff" / "engine"))


def _one_move(path) -> str:
    lines = [";LAYER_CHANGE", "G1 Z1.000 F12720"]
    for x, y in path:
        lines.append(f"G1 X{x:.3f} Y{y:.3f} F12720")
    return "\n".join(lines)


def _scallop_material():
    """Foot, two counters, and one slanted bite on the belt face.

    The counter-to-foot gap is 0.40 mm, under the 0.501 mm rim, so a real stub
    cannot be what rejects the walk. The bite is a triangle, not a rectangle,
    so the outline walk has to stop mid-edge.
    """
    from shapely.geometry import Polygon, box
    from shapely.ops import unary_union

    sole = box(90, 0, 190, 80)
    notches = (
        box(114.0, -0.01, 117.5, 2.0),
        box(140.0, -0.01, 146.5, 2.0),
    )
    scallop = Polygon([(125.0, 0.0), (132.0, 0.0), (128.5, 1.62)])
    foot = sole.difference(unary_union([*notches, scallop]))
    gap = 0.40
    counters = (
        box(114.0 + gap, gap, 117.5 - gap, 2.0 - gap),
        box(140.0 + gap, gap, 146.5 - gap, 2.0 - gap),
    )
    material = unary_union([foot, *counters]).buffer(0)
    start = (114.0 + gap, 1.20)
    end = (146.5 - gap, 1.20)
    return material, start, end


def _mirror_x(material, start, end, origin=140.0):
    from shapely.affinity import scale

    mirrored = scale(material, xfact=-1.0, origin=(origin, 0.0))
    def flip(point):
        return (origin - (point[0] - origin), point[1])
    return mirrored, flip(start), flip(end)


class IslandScallopWalkTest(unittest.TestCase):
    def test_slanted_edge_artifact_does_not_keep_the_notch_chord(self):
        from shapely.geometry import LineString

        import native_orthotic
        from native_validate import motion_defects

        material, start, end = _scallop_material()
        # difference() leaves the exterior one way around. Mirroring reverses
        # it. Only one winding makes GEOS report the slanted edge as raw
        # outside; the other measures that edge as inside and already walked.
        # A right-foot mesh is that reversed winding of the left, so the
        # failure showed up on one foot.
        cases = (
            ("reported_outside", material, start, end, True),
            ("mirrored", *_mirror_x(material, start, end), False),
        )
        for label, zone, left, right, expect_artifact in cases:
            self.assertTrue(zone.is_valid, label)
            straight = LineString([left, right])
            raw = straight.difference(zone)
            raw_mm = 0.0 if raw.is_empty else float(raw.length)
            buffered = straight.difference(zone.buffer(0.6))
            buf_mm = 0.0 if buffered.is_empty else float(buffered.length)
            # Same class as the measured failures: one segment, a few
            # millimetres of raw leak, and nothing outside the 0.6 mm buffer.
            self.assertGreater(raw_mm, 2.5, label)
            self.assertLess(raw_mm, 3.2, label)
            self.assertEqual(buf_mm, 0.0, label)
            straight_motion = motion_defects(
                _one_move([left, right]), [zone], [None], island_hops=True
            )
            self.assertEqual(straight_motion["outside"], 1, straight_motion["detail"])
            self.assertGreater(straight_motion["outside_mm"], 2.5, label)
            self.assertLess(straight_motion["outside_mm"], 3.2, label)
            self.assertEqual(straight_motion["extruding_lead_ins"], 0, label)
            self.assertEqual(straight_motion["lead_ins_outside"], 0, label)
            self.assertFalse(native_orthotic._lies_on_outline(left, right, zone), label)

            cache = native_orthotic._travel_cache(zone, None)
            native_orthotic._notch_zone(cache)
            foot = native_orthotic._shared_loop(cache, left, right)
            self.assertIsNotNone(foot, label)
            self.assertIsNot(
                native_orthotic._owner(cache, left),
                native_orthotic._owner(cache, right),
                label,
            )
            grown, _ready = native_orthotic._notch_zone(cache)
            routed = native_orthotic._route_segment(left, right, foot, grown)
            self.assertIsNotNone(routed, label)
            artifact = False
            real_stub = 0.0
            for a, b in zip(routed, routed[1:]):
                segment = LineString([a, b])
                leaked = segment.difference(zone)
                outside = 0.0 if leaked.is_empty else float(leaked.length)
                samples = [
                    float(segment.interpolate(frac, normalized=True).distance(zone))
                    for frac in (0.25, 0.5, 0.75)
                ]
                if outside > native_orthotic.RIM_OUTSIDE_MM and max(samples) < 1e-4:
                    artifact = True
                if max(samples) >= 1e-4:
                    real_stub = max(real_stub, outside)
            self.assertEqual(artifact, expect_artifact, label)
            # The real stub is under the rim. The artifact is the reject.
            self.assertLessEqual(real_stub, native_orthotic.RIM_OUTSIDE_MM, label)

            path, kind = native_orthotic._connect(left, right, cache, foot)
            motion = motion_defects(_one_move(path), [zone], [None], island_hops=True)
            self.assertNotEqual(kind, "unrouted", label)
            self.assertGreater(len(path), 2, label)
            self.assertEqual(motion["outside"], 0, f"{label} {motion['detail']}")
            self.assertEqual(motion["extruding_lead_ins"], 0, label)
            self.assertEqual(motion["lead_ins_outside"], 0, label)


if __name__ == "__main__":
    unittest.main()
