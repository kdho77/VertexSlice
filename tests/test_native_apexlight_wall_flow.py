"""ApexLight wall flow follows hardness. Other materials and sparse infill do not.

Extra Soft and Soft keep the historical 0.12410 E/mm bead. Medium is halfway
to the Cura ApexLight wall. Hard and Extra Hard are that Cura amount.
"""
from __future__ import annotations

import math
import os
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "validation"))
sys.path.insert(0, str(REPO / "experiments" / "native_slicer_handoff" / "engine"))
sys.path.insert(0, str(REPO / "scripts" / "g2b_heelmod"))
sys.path.insert(0, str(REPO / "tests"))

# Stated bead. Outer and inner both use the 1.00 mm wall at filament flow 0.72.
BASE_E_PER_MM = 0.12410
PRESETS = (14, 20, 26, 32, 38)


def _clear_env() -> None:
    for name in list(os.environ):
        if name.startswith("VERTEXSLICE_"):
            os.environ.pop(name)


def _feature_lines(text: str, feature: str) -> list[str]:
    lines = []
    current = None
    for raw in text.splitlines():
        if raw.startswith(";TYPE:"):
            current = raw.split(":", 1)[1].strip()
            continue
        if current == feature and raw.startswith("G1 "):
            lines.append(raw.split(";", 1)[0].strip())
    return lines


def _e_per_mm(lines: list[str], *, min_dist: float = 1.0) -> float:
    ratios = []
    x = y = None
    for line in lines:
        words = {}
        for part in line.split():
            if part[:1] in "XYE":
                try:
                    words[part[:1]] = float(part[1:])
                except ValueError:
                    pass
        nx = words.get("X", x)
        ny = words.get("Y", y)
        if x is not None and nx is not None and ny is not None:
            dist = math.hypot(nx - x, ny - y)
            extrude = words.get("E")
            if extrude is not None and extrude > 0 and dist >= min_dist:
                ratios.append(extrude / dist)
        if nx is not None:
            x = nx
        if ny is not None:
            y = ny
    if not ratios:
        raise AssertionError("no extrusion")
    ratios.sort()
    return ratios[len(ratios) // 2]


def _xyf(line: str) -> str:
    return " ".join(part for part in line.split() if not part.startswith("E"))


class WallFlowTable(unittest.TestCase):
    def test_knots_and_linear_spans(self):
        import native_orthotic

        flow = native_orthotic.apexlight_wall_flow
        for percent in (0, 14, 16, 20):
            self.assertEqual(flow(percent, inner=False), 1.0)
            self.assertEqual(flow(percent, inner=True), 1.0)
        self.assertEqual(flow(26, inner=False), 1.2732)
        self.assertEqual(flow(26, inner=True), 1.2200)
        for percent in (32, 38, 50):
            self.assertEqual(flow(percent, inner=False), 1.5463)
            self.assertEqual(flow(percent, inner=True), 1.4400)
        # 22 is one third of the way from Soft to Medium. 23 is halfway.
        # 29 is halfway from Medium to Hard.
        self.assertAlmostEqual(flow(22, inner=False), 1.0 + (1.2732 - 1.0) / 3.0, places=6)
        self.assertAlmostEqual(flow(22, inner=True), 1.0 + (1.2200 - 1.0) / 3.0, places=6)
        self.assertAlmostEqual(flow(23, inner=False), 1.0 + 0.5 * (1.2732 - 1.0), places=6)
        self.assertAlmostEqual(flow(23, inner=True), 1.1100, places=6)
        self.assertAlmostEqual(flow(29, inner=False), 1.2732 + 0.5 * (1.5463 - 1.2732), places=6)
        self.assertAlmostEqual(flow(29, inner=True), 1.3300, places=6)
        # 16 and 22 are on the wall line, and they are not slice presets.
        for percent in (16, 22):
            with self.assertRaises(native_orthotic.NativeUnsupported):
                native_orthotic.apexlight_hardness_multiplier(percent)

    def test_stated_e_per_mm(self):
        import native_orthotic

        flow = native_orthotic.apexlight_wall_flow
        pairs = (
            (14, 0.12410, 0.12410),
            (20, 0.12410, 0.12410),
            (26, 0.15800, 0.15140),
            (32, 0.19190, 0.17870),
            (38, 0.19190, 0.17870),
        )
        for percent, outer, inner in pairs:
            self.assertAlmostEqual(BASE_E_PER_MM * flow(percent, inner=False), outer, places=5)
            self.assertAlmostEqual(BASE_E_PER_MM * flow(percent, inner=True), inner, places=5)


class SlicedWallFlow(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _clear_env()
        # The hardness table is the unsimplified bead. ApexLight's default
        # 0.025 mm wall simplify is measured in test_apexlight_wall_simplify.py.
        # This rollback is what restores that bead.
        os.environ["VERTEXSLICE_WALL_SIMPLIFY"] = "0"
        import native_orthotic

        cls.engine = native_orthotic
        cls.light = {}
        from test_native_dorsal_coast_seam import _arch_mesh

        with tempfile.TemporaryDirectory() as tmp:
            mesh = Path(tmp) / "arch.stl"
            _arch_mesh(mesh)
            for percent in PRESETS:
                text, report = native_orthotic.slice_stl(
                    mesh, x_offset=0.0, material="apex_light", density_percent=percent
                )
                cls.light[percent] = (text, report)
            cls.core_text, cls.core_report = native_orthotic.slice_stl(
                mesh, x_offset=0.0, material="apex_core", density_percent=26
            )

    @classmethod
    def tearDownClass(cls):
        os.environ.pop("VERTEXSLICE_WALL_SIMPLIFY", None)

    def test_five_presets_hit_the_wall_table_and_leave_sparse(self):
        from constants import FILAMENT_AREA

        soft_outer = _feature_lines(self.light[20][0], "Outer wall")
        soft_inner = _feature_lines(self.light[20][0], "Inner wall")
        self.assertGreater(len(soft_outer), 4)
        self.assertGreater(len(soft_inner), 4)
        for percent in PRESETS:
            text, report = self.light[percent]
            self.assertTrue(report["ok"], percent)
            outer = _e_per_mm(_feature_lines(text, "Outer wall"))
            inner = _e_per_mm(_feature_lines(text, "Inner wall"))
            sparse = _e_per_mm(_feature_lines(text, "Sparse infill"))
            expect_outer = BASE_E_PER_MM * self.engine.apexlight_wall_flow(percent, inner=False)
            expect_inner = BASE_E_PER_MM * self.engine.apexlight_wall_flow(percent, inner=True)
            expect_sparse = (
                self.engine.apexlight_sparse_mm3_per_mm(percent) / FILAMENT_AREA
            )
            self.assertAlmostEqual(outer, expect_outer, delta=0.00008, msg=f"outer {percent}")
            self.assertAlmostEqual(inner, expect_inner, delta=0.00008, msg=f"inner {percent}")
            self.assertAlmostEqual(sparse, expect_sparse, delta=0.00008, msg=f"sparse {percent}")
            # Soft and Extra Soft keep the same wall lines, including E.
            if percent in (14, 20):
                self.assertEqual(_feature_lines(text, "Outer wall"), soft_outer)
                self.assertEqual(_feature_lines(text, "Inner wall"), soft_inner)
            else:
                got_outer = _feature_lines(text, "Outer wall")
                got_inner = _feature_lines(text, "Inner wall")
                self.assertEqual([_xyf(line) for line in got_outer], [_xyf(line) for line in soft_outer])
                self.assertEqual([_xyf(line) for line in got_inner], [_xyf(line) for line in soft_inner])
                scale_outer = self.engine.apexlight_wall_flow(percent, inner=False)
                scale_inner = self.engine.apexlight_wall_flow(percent, inner=True)
                self._assert_e_ratio(soft_outer, got_outer, scale_outer)
                self._assert_e_ratio(soft_inner, got_inner, scale_inner)
            sparse_xyf = [_xyf(line) for line in _feature_lines(text, "Sparse infill")]
            soft_sparse_xyf = [_xyf(line) for line in _feature_lines(self.light[20][0], "Sparse infill")]
            self.assertEqual(sparse_xyf, soft_sparse_xyf)
        print(
            "wall E/mm "
            + " ".join(
                f"{percent}:o={_e_per_mm(_feature_lines(self.light[percent][0], 'Outer wall')):.5f}"
                f"/i={_e_per_mm(_feature_lines(self.light[percent][0], 'Inner wall')):.5f}"
                f"/s={_e_per_mm(_feature_lines(self.light[percent][0], 'Sparse infill')):.5f}"
                for percent in PRESETS
            ),
            flush=True,
        )

    def _assert_e_ratio(self, before: list[str], after: list[str], scale: float):
        self.assertEqual(len(before), len(after))
        checked = 0
        for old, new in zip(before, after):
            old_e = next((float(part[1:]) for part in old.split() if part.startswith("E")), None)
            new_e = next((float(part[1:]) for part in new.split() if part.startswith("E")), None)
            if old_e is None or old_e <= 0:
                self.assertEqual(old_e, new_e)
                continue
            self.assertAlmostEqual(new_e, round(old_e * scale + 1e-12, 5), delta=0.00002)
            checked += 1
        self.assertGreater(checked, 4)

    def test_apex_core_wall_e_is_not_scaled(self):
        self.assertTrue(self.core_report["ok"])
        from constants import FILAMENT_AREA
        from extrusion import bead_area

        # ApexCore filament flow is 1, so the bead is not the 0.72 ApexLight wall.
        core_outer = _e_per_mm(_feature_lines(self.core_text, "Outer wall"))
        core_inner = _e_per_mm(_feature_lines(self.core_text, "Inner wall"))
        bead = bead_area(1.0) / FILAMENT_AREA
        self.assertAlmostEqual(core_outer, bead, delta=0.00008)
        self.assertAlmostEqual(core_inner, bead, delta=0.00008)
        light_medium = _e_per_mm(_feature_lines(self.light[26][0], "Outer wall"))
        self.assertGreater(abs(core_outer - light_medium), 0.01)
        self.assertNotIn("native ApexLight", self.core_text)
