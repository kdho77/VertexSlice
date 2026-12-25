"""Regional pads and the travels between islands.

A 20% pad inside a 26% part is not the whole-part 20% period. The pad
period is 3.0, so the linear spacing is 26% * 2.12 / 3.0 = 18.373%. The
OrthoCAD sample measured 18.68% on the left and 18.59% on the right. Those
sit a few tenths above that line because the gyroid is clipped at the pad
boundary. The bead is still the 26% bead. This is not a flow calibration
error, and the period is not retuned to land on 20%.

The verdict window in ``server.region_infill`` is ``max(3.5, 0.15 * requested)``
points, so 3.5 points at a 20% request. Both sample readings are inside it,
and both are far enough from 26% that the check does not call them the
global preset.

One island does not retract in-layer. A hop across open air between two
islands does. Every mesh here is synthetic.
"""
from __future__ import annotations

import os
import sys
import time
import unittest
from pathlib import Path

import numpy as np

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "experiments" / "native_slicer_handoff" / "engine"))

from constants import GYROID_K, SQRT2, plane_z  # noqa: E402
import native_orthotic  # noqa: E402
from server.chains.apex_core import REGIONAL_SOFT_PAD_SCALE, regional_infill_scale  # noqa: E402
from shapely.geometry import Polygon  # noqa: E402

# Soft-pad measurements on the OrthoCAD sample, left then right.
_SAMPLE_LEFT_PCT = 18.68
_SAMPLE_RIGHT_PCT = 18.59
_REQUESTED_PCT = 20.0
_GLOBAL_PCT = 26.0


def _part_point(mx, my, plane):
    return (float(mx), float(plane - my / SQRT2), float(my / SQRT2))


def _loft(rows):
    tris = []
    for (c0, ring0), (c1, ring1) in zip(rows, rows[1:]):
        count = len(ring0)
        for index in range(count):
            a = _part_point(*ring0[index], c0)
            b = _part_point(*ring0[(index + 1) % count], c0)
            c = _part_point(*ring1[(index + 1) % count], c1)
            d = _part_point(*ring1[index], c1)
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


def _profile(index):
    """Toe at low belt Z, heel cup at high Z, arch on +X in the middle."""
    span = (index - 4) / 135.0
    if span < 0.2:
        return 1.4, 0.0
    if span < 0.8:
        height = 1.4 + 8.0 * (span - 0.2) / 0.6
        arch = 8.0 if 0.4 <= span < 0.6 else 0.0
        return height, arch
    return 9.4 + 4.0 * (span - 0.8) / 0.2, 0.0


def _foot_rows():
    rows = []
    pads = []
    for index in range(4, 140):
        height, arch = _profile(index)
        plane = plane_z(index) + 0.2
        rows.append(
            (
                plane,
                [
                    (122.0, 0.0),
                    (174.0, 0.0),
                    (174.0, height),
                    (168.0, height + arch),
                    (122.0, height),
                ],
            )
        )
        pad_top = max(1.2, height - 0.8)
        pads.append((plane, [(126.0, 0.6), (150.0, 0.6), (150.0, pad_top), (126.0, pad_top)]))
    return rows, pads


def _island_rows():
    rows = []
    for index in range(4, 140):
        plane = plane_z(index) + 0.2
        rows.append((plane, [(96.0, 0.0), (110.0, 0.0), (110.0, 2.0), (96.0, 2.0)]))
    return rows


def _chain_length(chains) -> float:
    total = 0.0
    for chain in chains:
        for start, end in zip(chain, chain[1:]):
            total += ((end[0] - start[0]) ** 2 + (end[1] - start[1]) ** 2) ** 0.5
    return total


class RegionalPadCiTest(unittest.TestCase):
    def setUp(self):
        self._saved = {
            key: os.environ.get(key)
            for key in (
                "VERTEXSLICE_FIXED_GYROID",
                "VERTEXSLICE_APEXCORE_FIXED_GYROID",
                "VERTEXSLICE_SELECTIVE_RETRACT",
                "VERTEXSLICE_LAYER_PARALLEL",
            )
        }
        for key in self._saved:
            os.environ.pop(key, None)

    def tearDown(self):
        for key, value in self._saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def test_one_island_pad_keeps_the_locked_period(self):
        self.assertEqual(REGIONAL_SOFT_PAD_SCALE, 3.0)
        self.assertEqual(native_orthotic.GYROID_DENSITY_SCALE, 2.12)
        self.assertEqual(native_orthotic.DENSITY_SCALE[20], 4.0)
        self.assertEqual(regional_infill_scale(26, 20), 3.0)
        self.assertIsNone(regional_infill_scale(26, 26))
        linear = _GLOBAL_PCT * native_orthotic.GYROID_DENSITY_SCALE / REGIONAL_SOFT_PAD_SCALE
        self.assertAlmostEqual(linear, 18.373333333333335, places=9)
        # Sample minus the linear line. Tenths of a point, from clipping the
        # discrete gyroid on the pad boundary.
        self.assertAlmostEqual(_SAMPLE_LEFT_PCT - linear, 0.306666666666665, places=6)
        self.assertAlmostEqual(_SAMPLE_RIGHT_PCT - linear, 0.216666666666665, places=6)
        # Requested 20 is more than a point away. The 3.5-point window still
        # accepts both, and neither reading collapsed onto the 26% field.
        tolerance = max(3.5, 0.15 * _REQUESTED_PCT)
        self.assertEqual(tolerance, 3.5)
        for measured in (_SAMPLE_LEFT_PCT, _SAMPLE_RIGHT_PCT):
            self.assertGreater(abs(measured - _REQUESTED_PCT), 1.0)
            self.assertLess(abs(measured - _REQUESTED_PCT), tolerance)
            self.assertGreater(abs(measured - _GLOBAL_PCT), 0.45 * (_GLOBAL_PCT - _REQUESTED_PCT))

        box = Polygon([(0.0, 0.0), (80.0, 0.0), (80.0, 40.0), (0.0, 40.0)])
        base = _chain_length(native_orthotic._gyroid_in(box, 10.0, native_orthotic.GYROID_DENSITY_SCALE))
        pad = _chain_length(native_orthotic._gyroid_in(box, 10.0, REGIONAL_SOFT_PAD_SCALE))
        whole_part_20 = _chain_length(native_orthotic._gyroid_in(box, 10.0, native_orthotic.DENSITY_SCALE[20]))
        self.assertLess(pad, base)
        self.assertGreater(pad, whole_part_20)
        ratio = pad / base
        # 2.12/3.0 is 0.707. The clipped centerlines come out shorter. They
        # stay well below the 26% field and above the 4.0 whole-part period.
        self.assertLess(ratio, 0.85)
        self.assertGreater(ratio, 0.58)
        self.assertAlmostEqual(GYROID_K / REGIONAL_SOFT_PAD_SCALE, GYROID_K / 3.0)

        rows, pads = _foot_rows()
        started = time.perf_counter()
        text, report = native_orthotic.build_gcode(
            _loft(rows),
            density_percent=26,
            regions=[
                {
                    "percent": 20,
                    "scale": REGIONAL_SOFT_PAD_SCALE,
                    "triangles": _loft(pads),
                    "pattern": "gyroid",
                }
            ],
        )
        elapsed = time.perf_counter() - started
        phases = report["slice_phases"]
        self.assertTrue(all(value > 0.0 for value in phases.values()))
        self.assertLessEqual(sum(phases.values()), elapsed + 0.05)
        self.assertEqual(report["foot"], "LEFT")
        self.assertEqual(text.count("G1 E-1.5 F1800"), 0)
        self.assertIn("G1 E-1 ; Retract 1mm", text)
        self.assertIn("sparse infill 26% gyroid. regions 20%.", text)
        travel = next(item for item in report["checks"] if item["check"] == "travel_inside")
        self.assertTrue(travel["ok"], travel["detail"])
        self.assertEqual(report["outside_segments"], 0)

    def test_cross_gap_between_islands_retracts(self):
        rows, _pads = _foot_rows()
        mesh = np.concatenate([_loft(rows), _loft(_island_rows())])
        text, report = native_orthotic.build_gcode(mesh, density_percent=26)
        self.assertEqual(report["foot"], "LEFT")
        self.assertGreater(report["leaders"], 0)
        # One retract on the hop from the foot to the bar, on each layer
        # that prints both. 135 layers, measured 270.
        self.assertGreaterEqual(text.count("G1 E-1.5 F1800"), 100)
        self.assertIn("G1 E-1 ; Retract 1mm", text)
        travel = next(item for item in report["checks"] if item["check"] == "travel_inside")
        self.assertTrue(travel["ok"], travel["detail"])
        self.assertEqual(report["outside_segments"], 0)
        self.assertIn("segments_outside=0", travel["detail"])
