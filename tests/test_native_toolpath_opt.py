"""Native toolpath flags. Off must match the production engine byte for byte.

Synthetic geometry only. Engraved marks in the matrix use the letters TEST NAME.
No patient mesh and no physical print.
"""

from __future__ import annotations

import hashlib
import importlib.util
import math
import os
import subprocess
import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
ENGINE = REPO / "experiments" / "native_slicer_handoff" / "engine"
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "validation"))
sys.path.insert(0, str(ENGINE))

import numpy as np  # noqa: E402

import toolpath_opt as opt  # noqa: E402
from extrusion import extrusion_length  # noqa: E402


def _square(n=40):
    """Closed square with extra collinear vertices on each side."""
    pts = []
    for i in range(n):
        pts.append((i / n * 10.0, 0.0))
    for i in range(n):
        pts.append((10.0, i / n * 10.0))
    for i in range(n):
        pts.append((10.0 - i / n * 10.0, 10.0))
    for i in range(n):
        pts.append((0.0, 10.0 - i / n * 10.0))
    pts.append(pts[0])
    return pts


def _wavy(n=400, amp=0.2):
    pts = []
    for i in range(n):
        x = i * 0.05
        y = amp * math.sin(x / 3.0)
        pts.append((x, y))
    return pts


class SimplifyTest(unittest.TestCase):
    def test_collinear_square_keeps_corners_and_seam(self):
        raw = _square()
        simplified, scale, deviation = opt.simplify_wall_path(raw, 0.05, width=1.0)
        self.assertLessEqual(deviation, 0.05 + 1e-9)
        self.assertEqual(simplified[0], (0.0, 0.0))
        # First segment is the seam edge and is not collapsed.
        self.assertAlmostEqual(simplified[1][1], 0.0, places=6)
        self.assertGreater(simplified[1][0], 0.0)
        self.assertLess(len(simplified), len(raw) / 5)
        # Four corners survive: the path still reaches x=10 and y=10.
        xs = [p[0] for p in simplified]
        ys = [p[1] for p in simplified]
        self.assertAlmostEqual(max(xs), 10.0, places=6)
        self.assertAlmostEqual(max(ys), 10.0, places=6)
        self.assertAlmostEqual(scale * opt.path_length(simplified), opt.path_length(raw), places=6)

    def test_tolerances_bound_a_curve(self):
        raw = _wavy()
        for tol in (0.01, 0.025, 0.05):
            simplified, scale, deviation = opt.simplify_wall_path(raw, tol, width=1.0)
            self.assertLessEqual(deviation, tol + 1e-6, tol)
            self.assertGreater(len(raw), len(simplified))
            volume = scale * opt.path_length(simplified)
            self.assertAlmostEqual(volume, opt.path_length(raw), places=6)

    def test_sharp_corner_is_not_cut(self):
        raw = [(0.0, 0.0), (5.0, 0.0), (5.0, 0.02), (5.0, 5.0)]
        # The 90 degree corner at (5, 0) is only 0.02 off the next sample, but the turn is sharp.
        corner = [(0.0, 0.0)]
        for i in range(1, 30):
            corner.append((i * 0.05, 0.0))
        corner.append((1.5, 0.0))
        corner.append((1.5, 1.5))
        for i in range(1, 30):
            corner.append((1.5, 1.5 + i * 0.05))
        simplified, _scale, deviation = opt.simplify_wall_path(corner, 0.05, width=1.0)
        self.assertLessEqual(deviation, 0.05 + 1e-9)
        self.assertTrue(any(abs(p[0] - 1.5) < 1e-6 and abs(p[1] - 0.0) < 1e-6 for p in simplified))

    def test_long_chord_stays_under_the_e_cap(self):
        raw = [(i * 0.05, 0.0) for i in range(4001)]
        simplified, scale, _dev = opt.simplify_wall_path(raw, 0.05, width=1.0)
        self.assertGreater(opt.path_length(raw), 150.0)
        for a, b in zip(simplified, simplified[1:]):
            e = extrusion_length(1.0, opt._hypot(a, b)) * scale
            self.assertLessEqual(e, 18.0 + 1e-6)
        self.assertAlmostEqual(scale * opt.path_length(simplified), opt.path_length(raw), places=4)


class RetractDecisionTest(unittest.TestCase):
    def test_inside_travel_does_not_retract(self):
        do, reason = opt.retract_decision(
            length=12.0, kind="interior", retract_mm=1.5, exposed_mm=0.0, travel_limit=2.0
        )
        self.assertFalse(do)
        self.assertEqual(reason, "combing_inside")

    def test_outside_travel_keeps_retract(self):
        do, reason = opt.retract_decision(
            length=8.0, kind="island", retract_mm=1.5, exposed_mm=6.0, travel_limit=2.0
        )
        self.assertTrue(do)
        self.assertEqual(reason, "island_gap")

    def test_short_and_connected_do_not_retract(self):
        short, short_reason = opt.retract_decision(
            length=1.2, kind="interior", retract_mm=1.5, exposed_mm=0.0, travel_limit=2.0
        )
        connected, connected_reason = opt.retract_decision(
            length=0.0, kind="same", retract_mm=1.5, exposed_mm=0.0, travel_limit=2.0
        )
        self.assertFalse(short)
        self.assertEqual(short_reason, "short_inside")
        self.assertFalse(connected)
        self.assertEqual(connected_reason, "connected")

    def test_baseline_reason_names_the_long_interior(self):
        do, reason = opt.baseline_retract_reason(
            length=4.0, kind="interior", retract_mm=1.5, travel_limit=2.0
        )
        self.assertTrue(do)
        self.assertEqual(reason, "long_interior")


class OrderTest(unittest.TestCase):
    def test_first_wall_stays_and_open_chain_flips(self):
        walls = [("outer", [(0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 0.0)], 1.0, 35.0)]
        far = ("gyroid", [(20.0, 0.0), (22.0, 0.0)], 1.0, 60.0)
        near = ("gyroid", [(5.0, 0.0), (1.2, 0.1)], 1.0, 60.0)
        ordered = opt.order_disconnected(walls + [far, near], inside_fn=lambda a, b: True)
        self.assertEqual(ordered[0][0], "outer")
        self.assertEqual(ordered[0][1][0], (0.0, 0.0))
        # The nearer open chain is visited next, flipped so its close end leads.
        self.assertAlmostEqual(ordered[1][1][0][0], 1.2, places=6)


class MotionQuantTest(unittest.TestCase):
    def test_quantized_duplicate_is_dropped(self):
        kept = opt.drop_quantized_duplicates([(0.0, 0.0), (0.0004, 0.0), (1.0, 0.0)], None)
        self.assertEqual(len(kept), 2)
        self.assertTrue(opt.quant_same_xy(1.0004, 2.0, 1.0002, 2.0004))
        self.assertFalse(opt.quant_same_xy(1.0, 2.0, 1.002, 2.0))


def _load_base_engine():
    source = subprocess.check_output(
        ["git", "show", "7f1e79d3a577464351515a475af539a646358b24:experiments/native_slicer_handoff/engine/native_orthotic.py"],
        cwd=REPO,
    ).decode()
    # The parent file derives the repo from __file__. Loaded from /tmp that walk fails.
    source = source.replace(
        "ENGINE = Path(__file__).resolve().parent\nREPO = ENGINE.parents[2]",
        f"ENGINE = Path({str(ENGINE)!r})\nREPO = Path({str(REPO)!r})",
        1,
    )
    path = Path("/tmp/native_orthotic_7f1e79d3.py")
    path.write_text(source)
    spec = importlib.util.spec_from_file_location("native_orthotic_7f1e79d3", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class EmitRetractTest(unittest.TestCase):
    def test_distance_and_speed_stay_1_5_mm_at_30_mm_s(self):
        import native_orthotic
        from shapely.geometry import Polygon

        out = native_orthotic._Out()
        out.retract_optimize = True
        out.retract_log = []
        out.zone = Polygon([(0.0, 0.0), (30.0, 0.0), (30.0, 30.0), (0.0, 30.0)])
        out.travel([(-4.0, -4.0), (6.0, -4.0)], "island")
        text = "\n".join(out.lines)
        self.assertIn("G1 E-1.5 F1800", text)
        self.assertIn("G1 E1.50 F1800", text)
        self.assertEqual(out.retract_log[0]["reason"], "island_gap")

        inside = native_orthotic._Out()
        inside.retract_optimize = True
        inside.retract_log = []
        inside.zone = out.zone
        inside.travel([(1.0, 1.0), (20.0, 2.0)], "interior")
        self.assertFalse(any(line.startswith("G1 E") for line in inside.lines))
        self.assertEqual(inside.retract_log[0]["reason"], "combing_inside")


class FlagOffIdentityTest(unittest.TestCase):
    """A placed public sample, flags forced off, matches the parent engine."""

    def test_sample_matches_parent_commit(self):
        for name in (
            "VERTEXSLICE_WALL_SIMPLIFY",
            "VERTEXSLICE_WALL_SIMPLIFY_MM",
            "VERTEXSLICE_RETRACT_OPTIMIZE",
            "VERTEXSLICE_MOTION_OPTIMIZE",
            "VERTEXSLICE_RETRACT_LOG",
        ):
            os.environ.pop(name, None)
        from server.chains.apex_core import prepare_belt_stl
        import native_orthotic

        placed, _meta = prepare_belt_stl(REPO / "validation" / "test_models" / "orthocad_sample_top_insole.stl")
        base = _load_base_engine()
        current, report = native_orthotic.slice_stl(
            placed,
            density_percent=26,
            wall_simplify_mm=0,
            retract_optimize=False,
            motion_optimize=False,
        )
        previous, _old = base.slice_stl(placed, density_percent=26)
        self.assertEqual(current, previous)
        self.assertNotIn("toolpath_opt", report)
        self.assertTrue(report["ok"])
        print("flags-off sha256", hashlib.sha256(current.encode()).hexdigest(), flush=True)

    def test_all_flags_keep_validation_volume_and_deviation(self):
        for name in (
            "VERTEXSLICE_WALL_SIMPLIFY",
            "VERTEXSLICE_WALL_SIMPLIFY_MM",
            "VERTEXSLICE_RETRACT_OPTIMIZE",
            "VERTEXSLICE_MOTION_OPTIMIZE",
            "VERTEXSLICE_RETRACT_LOG",
        ):
            os.environ.pop(name, None)
        from server.chains.apex_core import prepare_belt_stl
        import native_orthotic

        placed, _meta = prepare_belt_stl(REPO / "validation" / "test_models" / "orthocad_sample_top_insole.stl")
        base_text, base = native_orthotic.slice_stl(
            placed, density_percent=26, wall_simplify_mm=0, retract_optimize=False, motion_optimize=False
        )
        text, report = native_orthotic.slice_stl(
            placed, density_percent=26, wall_simplify_mm=0.025, retract_optimize=True, motion_optimize=True
        )
        self.assertTrue(report["ok"])
        self.assertLessEqual(report["toolpath_opt"]["wall"]["max_deviation_mm"], 0.025 + 1e-6)
        self.assertLess(report["toolpath_opt"]["wall"]["max_volume_deviation_pct"], 0.5)
        self.assertLess(text.count("\nG1 E-1.5 "), base_text.count("\nG1 E-1.5 "))
        self.assertIn("; print_direction = toe_first", text)
        self.assertNotIn("toolpath_opt", base)


if __name__ == "__main__":
    unittest.main()
