"""Native toolpath flags. Older opt flags stay out of the report when they are off.

Synthetic geometry only. Engraved marks in the matrix use the letters TEST NAME.
No patient mesh and no physical print.
"""

from __future__ import annotations

import hashlib
import math
import os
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
            length=12.0, kind="interior", retract_mm=1.5, inside=True, travel_limit=2.0
        )
        self.assertFalse(do)
        self.assertEqual(reason, "combing_inside")

    def test_outside_travel_keeps_retract(self):
        do, reason = opt.retract_decision(
            length=8.0, kind="island", retract_mm=1.5, inside=False, travel_limit=2.0
        )
        self.assertTrue(do)
        self.assertEqual(reason, "island_gap")

    def test_short_outside_still_retracts(self):
        do, reason = opt.retract_decision(
            length=1.2, kind="interior", retract_mm=1.5, inside=False, travel_limit=2.0
        )
        self.assertTrue(do)
        self.assertEqual(reason, "short_outside")

    def test_short_and_connected_do_not_retract(self):
        short, short_reason = opt.retract_decision(
            length=1.2, kind="interior", retract_mm=1.5, inside=True, travel_limit=2.0
        )
        connected, connected_reason = opt.retract_decision(
            length=0.0, kind="same", retract_mm=1.5, inside=False, travel_limit=2.0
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


class CombRouteTest(unittest.TestCase):
    def test_notch_chord_stays_inside_the_outer_wall(self):
        from shapely.geometry import LineString, Polygon

        shell = [
            (0.0, 0.0), (12.0, 0.0), (12.0, 4.0), (18.0, 4.0), (18.0, 0.0),
            (30.0, 0.0), (30.0, 20.0), (0.0, 20.0), (0.0, 0.0),
        ]
        poly = Polygon(shell)
        zones = opt.build_comb_zones([poly], 1.0)
        path, kind, inside = opt.confine_travel([(10.0, 0.2), (20.0, 0.2)], "interior", zones)
        self.assertTrue(inside)
        self.assertEqual(kind, "comb")
        self.assertTrue(poly.buffer(0.05).covers(LineString(path)))
        notch = Polygon([(12.05, 0.0), (17.95, 0.0), (17.95, 3.9), (12.05, 3.9)])
        self.assertTrue(notch.intersection(LineString(path)).is_empty)

    def test_short_hop_out_of_the_wall_is_not_inside(self):
        from shapely.geometry import Polygon

        poly = Polygon([(0.0, 0.0), (20.0, 0.0), (20.0, 20.0), (0.0, 20.0)])
        zones = opt.build_comb_zones([poly], 1.0)
        _path, _kind, inside = opt.confine_travel([(2.0, 1.0), (2.0, -0.8)], "interior", zones)
        self.assertFalse(inside)


class MotionQuantTest(unittest.TestCase):
    def test_quantized_duplicate_is_dropped(self):
        kept = opt.drop_quantized_duplicates([(0.0, 0.0), (0.0004, 0.0), (1.0, 0.0)], None)
        self.assertEqual(len(kept), 2)
        self.assertTrue(opt.quant_same_xy(1.0004, 2.0, 1.0002, 2.0004))
        self.assertFalse(opt.quant_same_xy(1.0, 2.0, 1.002, 2.0))


def _extrusion_moves(text: str) -> str:
    """Positive-E G1 lines that also move X or Y. Travels and retracts are omitted."""
    lines = []
    for raw in text.splitlines():
        body = raw.split(";", 1)[0].strip()
        if not body.startswith("G1"):
            continue
        xy = False
        e_word = None
        for word in body.split():
            if word[:1] in "XY":
                xy = True
            elif word[:1] == "E":
                e_word = word
        if not xy or e_word is None:
            continue
        try:
            if float(e_word[1:]) > 0:
                lines.append(body)
        except ValueError:
            continue
    return "\n".join(lines) + "\n"


class EmitRetractTest(unittest.TestCase):
    def test_distance_and_speed_stay_1_5_mm_at_30_mm_s(self):
        import native_orthotic
        from shapely.geometry import Polygon

        out = native_orthotic._Out()
        out.retract_optimize = True
        out.retract_log = []
        square = Polygon([(0.0, 0.0), (30.0, 0.0), (30.0, 30.0), (0.0, 30.0)])
        out.comb_zones = opt.build_comb_zones([square], 1.0)
        out.travel([(-4.0, -4.0), (6.0, -4.0)], "island")
        text = "\n".join(out.lines)
        self.assertIn("G1 E-1.5 F1800", text)
        self.assertIn("G1 E1.50 F1800", text)
        self.assertEqual(out.retract_log[0]["reason"], "island_gap")

        inside = native_orthotic._Out()
        inside.retract_optimize = True
        inside.retract_log = []
        inside.comb_zones = out.comb_zones
        inside.inner_comb_zones = out.comb_zones
        inside.travel([(1.0, 1.0), (20.0, 2.0)], "interior")
        inside_text = "\n".join(inside.lines)
        # A long travel inside the comb still retracts. The old optimizer
        # skipped it, which is the production bypass.
        self.assertIn("G1 E-1.5 F1800", inside_text)
        self.assertIn("G1 X1.000 Y1.000", inside_text)
        self.assertIn("G1 X20.000 Y2.000", inside_text)
        self.assertEqual(inside.retract_log[0]["reason"], "long_interior")


class FlagOffIdentityTest(unittest.TestCase):
    """Older opt flags stay off the report. The dry wipe and the centered seam stay on."""

    def test_sample_keeps_coast_when_older_flags_are_off(self):
        for name in (
            "VERTEXSLICE_WALL_SIMPLIFY",
            "VERTEXSLICE_WALL_SIMPLIFY_MM",
            "VERTEXSLICE_RETRACT_OPTIMIZE",
            "VERTEXSLICE_MOTION_OPTIMIZE",
            "VERTEXSLICE_RETRACT_LOG",
            "VERTEXSLICE_COMB_MAX_FACTOR",
        ):
            os.environ.pop(name, None)
        from server.chains.apex_core import prepare_belt_stl
        import native_orthotic

        placed, _meta = prepare_belt_stl(REPO / "validation" / "test_models" / "orthocad_sample_top_insole.stl")
        current, report = native_orthotic.slice_stl(
            placed,
            density_percent=26,
            wall_simplify_mm=0,
            retract_optimize=False,
            motion_optimize=False,
        )
        # The post-close dry wipe, the centered seam, and gyroid chaining
        # stay on when the older opt flags are off, so extrusion bytes are
        # not the parent engine. Open-air retracts are on by default and
        # are the only switch the report names. Wall simplify,
        # retract-optimize, and motion-optimize stay off.
        # The emitter still writes the dry wipe as E0. The production pass
        # drops that relative zero because it does not move the extruder.
        from gcode_modal_dedup import decode_motions

        verbose, verbose_report = native_orthotic.slice_stl(
            placed,
            density_percent=26,
            wall_simplify_mm=0,
            retract_optimize=False,
            motion_optimize=False,
            dedupe=False,
        )
        self.assertIn("E0.00000", verbose)
        self.assertNotIn("E0.00000", current)
        self.assertEqual(decode_motions(verbose), decode_motions(current))
        self.assertTrue(verbose_report["ok"])
        self.assertIn("Y0.090", current)
        opt = report.get("toolpath_opt") or {}
        self.assertTrue(opt.get("selective_retract"))
        self.assertFalse(opt.get("retract_optimize"))
        self.assertFalse(opt.get("motion_optimize"))
        self.assertEqual(opt.get("wall_simplify_mm"), 0)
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
        self.assertTrue(report["toolpath_opt"]["retract_optimize"])
        self.assertTrue(report["toolpath_opt"]["selective_retract"])
        # Both slices use open-air retracts. Retract-optimize does not add
        # a 1.5 mm pair on a travel that stays inside the part, and it does
        # not drop one that leaves the part.
        self.assertEqual(text.count("\nG1 E-1.5 "), base_text.count("\nG1 E-1.5 "))
        self.assertIn("; print_direction = toe_first", text)
        base_opt = base.get("toolpath_opt") or {}
        self.assertTrue(base_opt.get("selective_retract"))
        self.assertFalse(base_opt.get("retract_optimize"))
        self.assertFalse(base_opt.get("motion_optimize"))
        self.assertEqual(base_opt.get("wall_simplify_mm"), 0)


def _gcode_words(line):
    words = {}
    for word in line.split(";", 1)[0].split():
        if len(word) > 1 and word[0] in "XYZE":
            try:
                words[word[0]] = float(word[1:])
            except ValueError:
                continue
    return words


def outer_wall_crossings(text, tol=0.05):
    """Non-retracted travels that leave the emitted outer-wall loops.

    Layer 1's belt edge (Y 0.090) is not a crossing: a point within 0.05 mm of
    that edge is the open belt boundary. A chord across a notch still counts,
    because the notch has no belt edge in the gap.
    """
    from shapely.geometry import LineString, Polygon
    from shapely.ops import unary_union

    chunks = text.split(";LAYER_CHANGE")
    crossings = 0
    checked = 0
    max_depth = 0.0
    for index, chunk in enumerate(chunks):
        loops, travels = _layer_loops_and_travels(chunk)
        polys = []
        for loop in loops:
            if len(loop) < 4:
                continue
            if math.hypot(loop[0][0] - loop[-1][0], loop[0][1] - loop[-1][1]) > 0.05:
                continue
            geom = Polygon(loop)
            if not geom.is_valid:
                geom = geom.buffer(0)
            # A small separate shell (a short leader tip) is still a wall.
            # Ignoring it made the dry wipe on that shell look like a travel
            # outside the foot. Degenerate slivers stay out.
            if geom.geom_type == "Polygon" and geom.area > 0.05:
                polys.append(geom)
        if not polys:
            continue
        raw = unary_union(polys)
        area = raw.buffer(tol)
        belt = None
        if index == 1:
            edges = []
            for poly in polys:
                coords = list(poly.exterior.coords)
                for left, right in zip(coords, coords[1:]):
                    if abs(left[1] - 0.09) <= 0.02 and abs(right[1] - 0.09) <= 0.02:
                        edges.append(LineString([left, right]))
            if edges:
                belt = unary_union(edges).buffer(0.05)
        for travel in travels:
            checked += 1
            line = LineString(travel)
            if area.covers(line):
                continue
            leaked = line.difference(area)
            if belt is not None and not leaked.is_empty:
                leaked = leaked.difference(belt)
            if leaked.is_empty:
                continue
            crossings += 1
            depth = _outside_depth(leaked, raw)
            if depth > max_depth:
                max_depth = depth
    return {"crossings": crossings, "travels": checked, "max_depth_mm": round(max_depth, 3)}


def _outside_depth(leaked, poly) -> float:
    from shapely.geometry import Point

    geoms = list(leaked.geoms) if hasattr(leaked, "geoms") else [leaked]
    depth = 0.0
    for geom in geoms:
        if geom.is_empty:
            continue
        coords = list(getattr(geom, "coords", []))
        if len(coords) < 2:
            if geom.geom_type == "Point" and not poly.covers(geom):
                depth = max(depth, poly.distance(geom))
            continue
        for left, right in zip(coords, coords[1:]):
            span = math.hypot(right[0] - left[0], right[1] - left[1])
            steps = max(1, int(span / 0.25))
            for step in range(steps + 1):
                blend = step / steps
                point = Point(
                    left[0] + (right[0] - left[0]) * blend,
                    left[1] + (right[1] - left[1]) * blend,
                )
                if poly.covers(point):
                    continue
                depth = max(depth, poly.distance(point))
    return depth


def _layer_loops_and_travels(chunk):
    x = y = None
    feature = None
    wall = []
    loops = []
    travel = []
    travels = []
    retracted = False

    def close_wall():
        nonlocal wall
        if len(wall) >= 4:
            loops.append(wall)
        wall = []

    def close_travel():
        nonlocal travel
        if len(travel) >= 2:
            travels.append(travel)
        travel = []

    for raw in chunk.splitlines():
        if raw.startswith(";TYPE:"):
            close_wall()
            close_travel()
            feature = raw.split(":", 1)[1].strip()
            if feature == "Outer wall" and x is not None:
                wall = [(x, y)]
            continue
        head = raw.split(";", 1)[0].strip()
        if not head.startswith("G0") and not head.startswith("G1"):
            continue
        words = _gcode_words(head)
        if "X" not in words and "Y" not in words:
            if "E" in words:
                close_travel()
                retracted = words["E"] < 0
            continue
        nx = words.get("X", x)
        ny = words.get("Y", y)
        extruding = "E" in words and words["E"] > 0
        if extruding:
            close_travel()
            retracted = False
            if feature == "Outer wall" and nx is not None:
                if not wall and x is not None:
                    wall = [(x, y)]
                wall.append((nx, ny))
            else:
                close_wall()
        else:
            close_wall()
            if not retracted and x is not None and nx is not None:
                if not travel:
                    travel.append((x, y))
                travel.append((nx, ny))
        x, y = nx, ny
    close_wall()
    close_travel()
    return loops, travels


class WallCrossingTest(unittest.TestCase):
    """Flags on: a non-retracted travel may not leave the outer wall."""

    def test_public_sample_has_no_wall_crossings(self):
        import time

        from server.chains.apex_core import prepare_belt_stl
        import native_orthotic

        for name in (
            "VERTEXSLICE_WALL_SIMPLIFY",
            "VERTEXSLICE_WALL_SIMPLIFY_MM",
            "VERTEXSLICE_RETRACT_OPTIMIZE",
            "VERTEXSLICE_MOTION_OPTIMIZE",
            "VERTEXSLICE_RETRACT_LOG",
            "VERTEXSLICE_COMB_MAX_FACTOR",
        ):
            os.environ.pop(name, None)
        from meshio import read_stl

        placed, _meta = prepare_belt_stl(REPO / "validation" / "test_models" / "orthocad_sample_top_insole.stl")
        tris = read_stl(placed)
        cases = {"standard": tris}
        span = tris[:, :, 0]
        center = (float(span.min()) + float(span.max())) / 2.0
        for name, factor in (("narrow", 0.75), ("wide", 1.25)):
            scaled = np.array(tris, dtype=np.float64, copy=True)
            scaled[:, :, 0] = center + (scaled[:, :, 0] - center) * factor
            cases[name] = scaled
        sys.path.insert(0, str(REPO / "tests"))
        import native_toolpath_matrix as matrix

        engraved_path = Path("/tmp/engraved_test_name_cross.stl")
        matrix._engraved_stl(engraved_path)
        engraved, _meta_e = prepare_belt_stl(engraved_path)
        cases["engraved"] = read_stl(engraved)
        filament = {}
        for name, triangles in cases.items():
            for mode, flag in (("off", False), ("on", True)):
                t0 = time.perf_counter()
                text, report = native_orthotic.build_gcode(
                    triangles,
                    density_percent=26,
                    wall_simplify_mm=0,
                    retract_optimize=flag,
                    motion_optimize=False,
                )
                elapsed = time.perf_counter() - t0
                found = outer_wall_crossings(text)
                row = matrix._metrics(text, report)
                filament[(name, mode)] = report["filament_mm"]
                print(
                    f"{name:10} {mode:3} cross={found['crossings']} travels={found['travels']} "
                    f"depth={found['max_depth_mm']} retr={row['retractions']} cmds={row['cmds']} "
                    f"est_min={row['est_min']} filament={report['filament_mm']} "
                    f"sec={elapsed:.1f} ok={report['ok']} toe={row['toe_first']}",
                    flush=True,
                )
                self.assertTrue(report["ok"])
                self.assertTrue(row["toe_first"])
                self.assertIn("; print_direction = toe_first", text)
                if flag:
                    self.assertEqual(found["crossings"], 0)
                    self.assertEqual(report["filament_mm"], filament[(name, "off")])
        light_off, light_off_report = native_orthotic.build_gcode(
            tris, density_percent=26, material="apex_light", wall_simplify_mm=0,
            retract_optimize=False, motion_optimize=False,
        )
        light_on, light_on_report = native_orthotic.build_gcode(
            tris, density_percent=26, material="apex_light", wall_simplify_mm=0,
            retract_optimize=True, motion_optimize=False,
        )
        light_row = matrix._metrics(light_on, light_on_report)
        self.assertEqual(light_row["first_y"], 0.09)
        self.assertEqual(light_row["first_f"], 600)
        self.assertTrue(light_row["toe_first"])
        self.assertTrue(light_on_report["ok"])
        self.assertEqual(light_on_report["filament_mm"], light_off_report["filament_mm"])
        self.assertEqual(outer_wall_crossings(light_on)["crossings"], 0)


if __name__ == "__main__":
    unittest.main()
