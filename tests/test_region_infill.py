"""Analyzer checks on synthetic G-code. No slicer binary."""
from __future__ import annotations

import math
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "validation"))

from server.region_infill import (  # noqa: E402
    CORE_Y_MACH_OFFSET_MM,
    SPARSE_INSET_MM,
    analyze_regions,
    load_stl_triangles,
    verify_sliced_regions,
)
from server.threemf_modifiers import prepare_belt_3mf  # noqa: E402
from tests.test_threemf_modifiers import write_inline_orthocad_3mf, write_modifier_3mf  # noqa: E402

_SQRT2 = math.sqrt(2.0)


def parallel_gcode(*, y_off: float, xs: list[float], mz0: float, mz1: float, model_y: float, layers: int = 4) -> str:
    """Constant-Z extrusions. Gantry Y sweeps thickness; model Y of the midpoint is ``model_y``."""
    lines = ["M83", ";TYPE:Sparse infill"]
    mid = (mz0 + mz1) / 2
    gy0 = mz0 * _SQRT2 + y_off
    gy1 = mz1 * _SQRT2 + y_off
    for i in range(layers):
        gz = (model_y + i * 2) + mid
        for x in xs:
            lines.append(f"G0 X{x:.3f} Y{gy0:.3f} Z{gz:.3f}")
            lines.append(f"G1 X{x:.3f} Y{gy1:.3f} Z{gz:.3f} E0.50")
    return "\n".join(lines) + "\n"


def _xs(box: dict, step: float, margin: float) -> list[float]:
    """Lines inset from a box. Kept for the 3MF HTTP check that imports this name."""
    x = box["xmin"] + margin
    out = []
    while x <= box["xmax"] - margin:
        out.append(round(x, 3))
        x += step
    return out


def _closed_box(x0, y0, z0, x1, y1, z1):
    corners = [
        (x0, y0, z0), (x1, y0, z0), (x1, y1, z0), (x0, y1, z0),
        (x0, y0, z1), (x1, y0, z1), (x1, y1, z1), (x0, y1, z1),
    ]
    faces = [(0, 1, 2), (0, 2, 3), (4, 6, 5), (4, 7, 6), (0, 4, 5), (0, 5, 1),
             (3, 2, 6), (3, 6, 7), (0, 3, 7), (0, 7, 4), (1, 5, 6), (1, 6, 2)]
    return [tuple(corners[i] for i in face) for face in faces]


def _span_gcode(*, gz: float, xs: list[float], y0: float, y1: float) -> str:
    lines = ["M83", ";TYPE:Sparse infill"]
    for x in xs:
        lines.append(f"G0 X{x:.3f} Y{y0:.3f} Z{gz:.3f}")
        lines.append(f"G1 X{x:.3f} Y{y1:.3f} Z{gz:.3f} E0.40")
    return "\n".join(lines) + "\n"


def _fill_xs(xmin: float, xmax: float, step: float) -> list[float]:
    """Lines across a band, one per ``step``, centered so each sits inside it."""
    width = xmax - xmin
    count = max(1, int(round(width / step)))
    spacing = width / count
    return [round(xmin + (i + 0.5) * spacing, 3) for i in range(count)]


# Part width 96.08 mm leaves a 92 mm sparse interior after the 2.04 mm wall
# band. The modifier is 52 mm wide and 20 mm clear of each wall, so parallel
# lines at 5.2 mm and 4.0 mm recover 26 * 4/5.2 = 20 exactly.
_PART = (0, 0, 0, 36, 96.08, 16)
_MODIFIER = (0, 22.04, -1, 36, 74.04, 18)


class AnalyzerTest(unittest.TestCase):
    def test_spacing_recovers_requested_preset(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "model.3mf"
            write_modifier_3mf(src, main=_PART, modifier=_MODIFIER, density="20%")
            _dest, meta = prepare_belt_3mf(src, dest_dir=Path(tmp) / "out")
            part = meta["placed_main_bounds"]
            region = meta["placed_modifiers"][0]
            xs = (
                _fill_xs(part["xmin"] + SPARSE_INSET_MM, region["xmin"], 4.0)
                + _fill_xs(region["xmax"], part["xmax"] - SPARSE_INSET_MM, 4.0)
                + _fill_xs(region["xmin"], region["xmax"], 5.2)
            )
            gcode = parallel_gcode(y_off=CORE_Y_MACH_OFFSET_MM, xs=xs, mz0=4, mz1=12, model_y=12)
            report = analyze_regions(
                gcode,
                regions=[region],
                part_bounds=part,
                global_density_pct=26,
                y_off=CORE_Y_MACH_OFFSET_MM,
                part_tris=load_stl_triangles(meta["placed_main_stl"]),
            )
            self.assertEqual(report["prepared"], 1)
            got = report["regions"][0]
            self.assertTrue(got["verified"], got)
            self.assertAlmostEqual(got["measured_pct"], 20.0, delta=1.0)
            self.assertGreater(got["overlap_fraction"], 0.5)
            self.assertGreaterEqual(got["layers"], 4)
            self.assertLess(got["z_min_mm"], got["z_max_mm"])
            self.assertEqual(got["method"], "deposit")

    def test_unchanged_spacing_is_not_verified(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "model.3mf"
            write_modifier_3mf(src, main=_PART, modifier=_MODIFIER, density="20%")
            _dest, meta = prepare_belt_3mf(src, dest_dir=Path(tmp) / "b")
            part = meta["placed_main_bounds"]
            region = meta["placed_modifiers"][0]
            xs = (
                _fill_xs(part["xmin"] + SPARSE_INSET_MM, region["xmin"], 4.0)
                + _fill_xs(region["xmax"], part["xmax"] - SPARSE_INSET_MM, 4.0)
                + _fill_xs(region["xmin"], region["xmax"], 4.0)
            )
            report = verify_sliced_regions(
                src,
                parallel_gcode(y_off=CORE_Y_MACH_OFFSET_MM, xs=xs, mz0=4, mz1=12, model_y=12),
                material="apex_core",
                global_density_pct=26,
            )
            self.assertEqual(report["verified"], 0, report)
            self.assertAlmostEqual(report["regions"][0]["measured_pct"], 26.0, delta=1.0)
            self.assertGreater(report["regions"][0]["overlap_fraction"], 0.5)

    def test_missing_pad_infill_counts_as_zero(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "model.3mf"
            write_modifier_3mf(src, main=_PART, modifier=_MODIFIER, density="20%")
            _dest, meta = prepare_belt_3mf(src, dest_dir=Path(tmp) / "b")
            part = meta["placed_main_bounds"]
            region = meta["placed_modifiers"][0]
            xs = _fill_xs(part["xmin"] + SPARSE_INSET_MM, region["xmin"], 4.0) + _fill_xs(
                region["xmax"], part["xmax"] - SPARSE_INSET_MM, 4.0
            )
            report = verify_sliced_regions(
                src,
                parallel_gcode(y_off=CORE_Y_MACH_OFFSET_MM, xs=xs, mz0=4, mz1=12, model_y=12),
                material="apex_core",
                global_density_pct=26,
            )
            got = report["regions"][0]
            self.assertEqual(report["verified"], 0, got)
            self.assertGreaterEqual(got["layers"], 4)
            self.assertAlmostEqual(got["measured_pct"], 0.0, delta=0.05)
            self.assertGreater(got["area_in_mm2"], 1.0)

    def test_wall_only_modifier_cannot_pass(self):
        """A skin thinner than the wall band has no sparse interior."""
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "model.3mf"
            write_modifier_3mf(src, main=_PART, modifier=(0, 0, -1, 36, 1.0, 18), density="20%")
            _dest, meta = prepare_belt_3mf(src, dest_dir=Path(tmp) / "b")
            part = meta["placed_main_bounds"]
            region = meta["placed_modifiers"][0]
            xs = _fill_xs(region["xmin"], region["xmax"], 0.4) + _fill_xs(
                part["xmin"] + SPARSE_INSET_MM, part["xmax"] - SPARSE_INSET_MM, 4.0
            )
            report = verify_sliced_regions(
                src,
                parallel_gcode(y_off=CORE_Y_MACH_OFFSET_MM, xs=xs, mz0=4, mz1=12, model_y=12),
                material="apex_core",
                global_density_pct=26,
            )
            got = report["regions"][0]
            self.assertEqual(report["verified"], 0, got)
            self.assertLess(got["area_in_mm2"], 1.0)
            self.assertIn("no sparse interior", got["reason"])

    def test_air_only_modifier_cannot_pass(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "model.3mf"
            write_modifier_3mf(src, main=_PART, modifier=(0, 200, 0, 36, 220, 10), density="20%")
            report = verify_sliced_regions(
                src,
                parallel_gcode(y_off=CORE_Y_MACH_OFFSET_MM, xs=[140.0], mz0=4, mz1=12, model_y=12),
                material="apex_core",
                global_density_pct=26,
            )
            self.assertEqual(report["prepared"], 1, report)
            got = report["regions"][0]
            self.assertEqual(report["verified"], 0, got)
            self.assertLess(got["overlap_fraction"], 0.01)
            self.assertFalse(got["verified"])

    def test_full_cover_layer_is_not_scored_against_another_layer(self):
        """A pad that fills one section is not compared with a different section."""
        part = _closed_box(0, 0, 0, 80, 16, 10) + _closed_box(0, 0, 40, 80, 16, 50)
        pad = _closed_box(0, 0, 0, 80, 16, 10)
        low = _span_gcode(gz=6.0, xs=[20.0, 40.0, 60.0], y0=1.0, y1=8.0)
        high = _span_gcode(gz=46.0, xs=[10.0, 30.0, 50.0, 70.0], y0=56.0, y1=64.0)
        report = analyze_regions(
            low + high,
            regions=[{"id": "3", "density": "20%", "triangles": pad, "xmin": 0, "xmax": 80, "ymin": 0, "ymax": 16, "zmin": 0, "zmax": 10}],
            part_bounds={"xmin": 0, "xmax": 80, "ymin": 0, "ymax": 16, "zmin": 0, "zmax": 50},
            global_density_pct=26,
            y_off=0.0,
            part_tris=part,
        )
        got = report["regions"][0]
        self.assertEqual(report["verified"], 0, got)
        self.assertIn("same-layer", got["reason"])
        self.assertIsNone(got["measured_pct"])

    def test_inline_orthocad_pack_places_the_modifier(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "model.3mf"
            write_inline_orthocad_3mf(src, density="20%")
            _dest, meta = prepare_belt_3mf(src, dest_dir=Path(tmp) / "out")
            self.assertEqual(meta["regions_applied"], 1)
            self.assertEqual(meta["modifiers"][0]["sparse_infill_density"], "20%")
            mod = meta["placed_modifiers"][0]
            part = meta["placed_main_bounds"]
            self.assertLess(mod["xmax"], part["xmax"] - 10)
            self.assertLess(mod["xmin"], (part["xmin"] + part["xmax"]) / 2.0)


if __name__ == "__main__":
    unittest.main()
