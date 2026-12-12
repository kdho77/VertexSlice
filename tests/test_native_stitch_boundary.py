"""Stitch-grid boundary and dust-chain recovery on the production path.

A closed contour can place two endpoints within the stitch tolerance and on
opposite sides of a 1e-5 mm cell. The section is one loop plus a dust chain.
A real opening, millimetres across, is still refused. Synthetic mesh only.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

import numpy as np

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "validation"))
sys.path.insert(0, str(REPO / "experiments" / "native_slicer_handoff" / "engine"))
sys.path.insert(0, str(REPO / "scripts" / "g2b_heelmod"))

from constants import plane_z  # noqa: E402
import native_orthotic  # noqa: E402
from native_orthotic import NativeValidationError  # noqa: E402
from check_travel_wall_crossings import apply_production_flags  # noqa: E402

# Between the cracked stations at Y 80 and Y 120, so this plane cuts the split edge.
DUST_INDEX = 150
STITCH_TOL = 1e-5


def _flange(x0, x1, z_left, z_right, frac=0.62):
    knee = x0 + (x1 - x0) * frac
    shelf = min(x1 - 1.0, knee + 10.0)
    return [
        (float(x0), 0.0),
        (float(x1), 0.0),
        (float(x1), float(z_right)),
        (float(shelf), float(z_right)),
        (float(knee), float(z_left)),
        (float(x0), float(z_left)),
    ]


def _boundary_pair(x_anchor=100.0):
    """Two X values within the stitch tolerance on opposite sides of a cell wall."""
    cell = int(round(x_anchor / STITCH_TOL))
    x_lo = (cell + 0.5) * STITCH_TOL - 1.0e-7
    x_hi = (cell + 0.5) * STITCH_TOL + 1.0e-7
    return x_lo, x_hi


def _insole(split_mm: float, *, dust: bool):
    """Toe-first foot. One plantar edge is two copies ``split_mm`` apart in X.

    The copies run from Y 80 to Y 120 at constant X, so every belt plane in
    that span cuts them at those X values. ``dust`` adds a 0.002 mm chord on
    the interior plane, off the wall.
    """
    specs = (
        (0, 110, 165, 2.2, 7.5),
        (40, 105, 170, 2.6, 8.5),
        (80, 100, 175, 3.0, 10.5),
        (120, 108, 168, 5.5, 12.0),
        (170, 118, 158, 8.0, 14.5),
    )
    rings = []
    for y, x0, x1, z_left, z_right in specs:
        rings.append([(point[0], float(y), point[1]) for point in _flange(x0, x1, z_left, z_right)])
    x_lo, x_hi = _boundary_pair()
    x_far = x_lo + split_mm

    def _move(ring, x_value):
        ring[0] = (x_value, ring[0][1], ring[0][2])

    _move(rings[2], x_lo)
    _move(rings[3], x_lo)
    hi_near = (x_far, rings[2][0][1], rings[2][0][2])
    hi_far = (x_far, rings[3][0][1], rings[3][0][2])
    tris = []
    for station, (left, right) in enumerate(zip(rings, rings[1:])):
        count = len(left)
        for index in range(count):
            start, nxt = left[index], left[(index + 1) % count]
            far_same, far_next = right[index], right[(index + 1) % count]
            # The quad on the other side of vertex 0 owns the plantar edge.
            if station == 2 and index == count - 1:
                tris.append((start, hi_near, hi_far))
                tris.append((start, hi_far, far_same))
            else:
                tris.append((start, nxt, far_next))
                tris.append((start, far_next, far_same))

    def _center(ring):
        return (
            sum(point[0] for point in ring) / len(ring),
            ring[0][1],
            sum(point[2] for point in ring) / len(ring),
        )

    def _fan(ring, reverse):
        tip = _center(ring)
        for index in range(len(ring)):
            start = ring[index]
            end = ring[(index + 1) % len(ring)]
            tris.append((tip, end, start) if reverse else (tip, start, end))

    _fan(rings[0], True)
    _fan(rings[-1], False)
    mesh = np.asarray(tris, dtype=np.float64)
    if not dust:
        return mesh
    c = plane_z(DUST_INDEX)
    # Interior chord, 0.002 mm, not on the wall. Only this plane cuts it.
    speck = np.array(
        [[[150.0, c - 1.5, 1.5], [150.002, c - 1.5, 1.5], [150.001, c - 1.5, 1.502]]],
        dtype=np.float64,
    )
    return np.concatenate([mesh, speck])


def _key(point):
    return tuple(int(round(float(value) / STITCH_TOL)) for value in point)


def _straddling_endpoints(triangles, plane):
    """Endpoint pairs within the stitch tolerance that do not share a cell."""
    yz = triangles[:, :, 1] + triangles[:, :, 2]
    yz_min = yz.min(axis=1)
    yz_max = yz.max(axis=1)
    mask = (yz_min <= plane + 1e-6) & (yz_max >= plane - 1e-6)
    segments = native_orthotic._segments(triangles[mask], plane)
    ends = []
    for start, end in segments:
        ends.append(np.asarray(start, dtype=float))
        ends.append(np.asarray(end, dtype=float))
    pairs = []
    for index, left in enumerate(ends):
        for right in ends[index + 1 :]:
            gap = float(np.linalg.norm(left - right))
            if gap <= STITCH_TOL and _key(left) != _key(right):
                pairs.append(gap)
    return pairs, segments


def _first_extrusion(gcode: str) -> str:
    for line in gcode.splitlines():
        head = line.split(";", 1)[0].strip()
        if not head.startswith("G1"):
            continue
        words = head.split()
        if any(word.startswith("E") and not word.startswith("E-") and word != "E0" for word in words):
            return head
    raise AssertionError("no extrusion")


class StitchGridBoundaryTest(unittest.TestCase):
    def test_boundary_gap_and_dust_slice_on_the_production_path(self):
        apply_production_flags()
        plane = plane_z(DUST_INDEX)
        self.assertGreater(plane, 80.0)
        self.assertLess(plane, 120.0)
        mesh = _insole(2.0e-7, dust=True)
        gaps, segments = _straddling_endpoints(mesh, plane)
        self.assertTrue(gaps, "plane did not cut a cross-cell pair inside stitch tolerance")
        self.assertLess(min(gaps), STITCH_TOL)
        dust = [
            native_orthotic._chain_len((start, end))
            for start, end in segments
            if native_orthotic._chain_len((start, end)) < 0.01
        ]
        self.assertTrue(any(0.001 < length < 0.003 for length in dust), dust)

        sections = native_orthotic.sections_of(mesh, 0.0)
        indexes = [section["index"] for section in sections]
        self.assertEqual(indexes, list(range(indexes[0], indexes[0] + len(indexes))))
        self.assertIn(DUST_INDEX, indexes)
        dusty = next(section for section in sections if section["index"] == DUST_INDEX)
        area = sum(float(poly.area) for poly in dusty["polys"])
        self.assertGreater(area, 100.0)
        self.assertGreater(dusty["open_mm"], 0.0)
        self.assertLess(dusty["open_mm"], native_orthotic.DUST_CHAIN_MAX_MM)
        self.assertEqual(dusty["c"], plane)

        text, report = native_orthotic.build_gcode(mesh, density_percent=26, material="apex_light")
        self.assertTrue(report["ok"])
        self.assertEqual(report["foot"], "LEFT")
        self.assertEqual(report["material"], "apex_light")
        self.assertGreater(report["layers"], 200)
        checks = {item["check"]: item for item in report["checks"]}
        self.assertTrue(checks["travel_inside"]["ok"], checks["travel_inside"])
        self.assertTrue(checks["e_sanity"]["ok"], checks["e_sanity"])
        self.assertIn("bad_extrusions=0", checks["e_sanity"]["detail"])
        self.assertTrue(checks["handedness"]["ok"], checks["handedness"])
        self.assertIn("foot=LEFT", checks["handedness"]["detail"])
        self.assertTrue(checks["print_direction"]["ok"], checks["print_direction"])
        self.assertIn(f";Z:{plane:.3f}", text)
        first = _first_extrusion(text)
        self.assertIn("Y0.090", first)
        self.assertIn("F600", first)
        self.assertNotIn("\nM562", "\n" + text)
        self.assertNotIn("\nM567", "\n" + text)

    def test_genuine_opening_is_still_refused(self):
        apply_production_flags()
        plane = plane_z(DUST_INDEX)
        mesh = _insole(2.0, dust=False)
        gaps, _segments = _straddling_endpoints(mesh, plane)
        # 2 mm is outside the stitch tolerance and outside the 1e-3 recovery cut.
        self.assertFalse(gaps)
        yz = mesh[:, :, 1] + mesh[:, :, 2]
        yz_min = yz.min(axis=1)
        yz_max = yz.max(axis=1)
        mask = (yz_min <= plane + 1e-6) & (yz_max >= plane - 1e-6)
        segments = native_orthotic._segments(mesh[mask], plane)
        ends = [np.asarray(point, dtype=float) for segment in segments for point in segment]
        nearest = min(
            float(np.linalg.norm(left - right))
            for index, left in enumerate(ends)
            for right in ends[index + 1 :]
            if float(np.linalg.norm(left - right)) > 1e-6
        )
        self.assertGreater(nearest, 1.0)

        with self.assertRaises(NativeValidationError) as caught:
            native_orthotic.build_gcode(mesh, density_percent=26, material="apex_light")
        self.assertIn("slice_interior_layer_gap", str(caught.exception))
        failed = [item for item in caught.exception.report["checks"] if not item["ok"]]
        self.assertEqual([item["check"] for item in failed], ["slice_interior_layer_gap"])
        self.assertIn("missing interior", failed[0]["detail"])
        self.assertFalse(caught.exception.report["ok"])

    def test_recovery_keeps_dust_and_refuses_a_real_opening(self):
        from shapely.geometry import box

        section = [box(0, 0, 30, 8)]
        dust = [np.array([[0.0, 0.0, 0.0], [0.002, 0.0, 0.0]])]
        crack = [np.array([[0.0, 0.0, 0.0], [2.0, 0.0, 0.0]])]
        self.assertIsNotNone(
            native_orthotic._recovery_material((section, dust, 1, [0.0, 8.0], [0.0]))
        )
        self.assertIsNone(
            native_orthotic._recovery_material((section, crack, 1, [0.0, 8.0], [0.0]))
        )
        self.assertIsNone(
            native_orthotic._recovery_material(([], dust, 0, [], [0.0]))
        )


if __name__ == "__main__":
    unittest.main()
