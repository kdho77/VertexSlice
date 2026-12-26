"""Opt-in hybrid Hard / Extra Hard gyroid. Production defaults stay untouched.

Extra Soft (14%), Soft (20%), and Medium (26%) G-code must stay byte-for-byte
identical when VERTEXSLICE_GYROID_MODE=hybrid. Hard and Extra Hard hybrid
pitch, bead width, and E follow the authorized starting points.
"""

from __future__ import annotations

import hashlib
import os
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "validation"))
sys.path.insert(0, str(REPO / "experiments" / "native_slicer_handoff" / "engine"))

SAMPLE = REPO / "validation" / "test_models" / "orthocad_sample_top_insole.stl"
IDENTICAL_PERCENTS = (14, 20, 26)
PRODUCTION_FLAGS = {
    "VERTEXSLICE_APEXCORE_FIXED_GYROID": "1",
    "VERTEXSLICE_FIXED_GYROID": "1",
}
_MODE_KEYS = (
    "VERTEXSLICE_GYROID_MODE",
    "VERTEXSLICE_APEXCORE_FIXED_GYROID",
    "VERTEXSLICE_FIXED_GYROID",
)


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class _EnvGuard:
    def __init__(self):
        self._saved = {key: os.environ.get(key) for key in _MODE_KEYS}

    def restore(self):
        for key, value in self._saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def production_fixed(self):
        os.environ.pop("VERTEXSLICE_GYROID_MODE", None)
        os.environ.update(PRODUCTION_FLAGS)

    def hybrid(self):
        os.environ.update(PRODUCTION_FLAGS)
        os.environ["VERTEXSLICE_GYROID_MODE"] = "hybrid"

    def spacing(self):
        os.environ.pop("VERTEXSLICE_GYROID_MODE", None)
        os.environ.pop("VERTEXSLICE_APEXCORE_FIXED_GYROID", None)
        os.environ.pop("VERTEXSLICE_FIXED_GYROID", None)


class HybridGyroidUnitTest(unittest.TestCase):
    def setUp(self):
        self.env = _EnvGuard()

    def tearDown(self):
        self.env.restore()

    def test_unset_mode_keeps_production_fixed_switch(self):
        import native_orthotic

        self.env.production_fixed()
        self.assertEqual(native_orthotic.gyroid_mode(), "fixed")
        self.assertTrue(native_orthotic.fixed_gyroid_enabled())
        self.assertIsNone(native_orthotic.hybrid_gyroid_spec(32))
        self.assertAlmostEqual(native_orthotic.gyroid_pitch_mm(32), 4.2 * 2.12, places=6)
        self.assertEqual(native_orthotic.sparse_bead_width_mm(32), 1.00)
        self.assertAlmostEqual(native_orthotic.flow_multiplier(32), 32 / 26, places=6)

        self.env.spacing()
        self.assertEqual(native_orthotic.gyroid_mode(), "spacing")
        self.assertFalse(native_orthotic.fixed_gyroid_enabled())
        self.assertIsNone(native_orthotic.flow_multiplier(32))
        self.assertAlmostEqual(
            native_orthotic.gyroid_pitch_mm(32),
            4.2 * native_orthotic.DENSITY_SCALE[32],
            places=6,
        )

    def test_hybrid_hard_and_extra_hard_pitch_bead_and_e(self):
        import native_orthotic
        from constants import FILAMENT_AREA, H
        from extrusion import bead_area

        self.env.hybrid()
        self.assertEqual(native_orthotic.gyroid_mode(), "hybrid")
        self.assertTrue(native_orthotic.fixed_gyroid_enabled())

        hard = native_orthotic.hybrid_gyroid_spec(32)
        extra = native_orthotic.hybrid_gyroid_spec(38)
        self.assertIsNotNone(hard)
        self.assertIsNotNone(extra)
        self.assertEqual(hard["pitch_mm"], 8.00)
        self.assertEqual(hard["bead_mm"], 1.10)
        self.assertEqual(extra["pitch_mm"], 7.20)
        self.assertEqual(extra["bead_mm"], 1.16)
        self.assertAlmostEqual(hard["scale"], 8.00 / 4.2, places=9)
        self.assertAlmostEqual(extra["scale"], 7.20 / 4.2, places=9)
        self.assertAlmostEqual(hard["bead_area_mm2"], bead_area(1.10, H), places=9)
        self.assertAlmostEqual(extra["bead_area_mm2"], bead_area(1.16, H), places=9)
        self.assertAlmostEqual(hard["open_cell_gap_mm"], 8.00 - 1.10, places=9)
        self.assertAlmostEqual(extra["open_cell_gap_mm"], 7.20 - 1.16, places=9)

        for percent in IDENTICAL_PERCENTS:
            self.assertIsNone(native_orthotic.hybrid_gyroid_spec(percent))
            self.assertAlmostEqual(native_orthotic.gyroid_pitch_mm(percent), 4.2 * 2.12, places=6)
            self.assertEqual(native_orthotic.sparse_bead_width_mm(percent), 1.00)
            self.assertAlmostEqual(
                native_orthotic.flow_multiplier(percent),
                percent / 26.0,
                places=6,
            )

        self.assertAlmostEqual(
            native_orthotic.flow_multiplier(32),
            bead_area(1.10) / bead_area(1.00),
            places=9,
        )
        self.assertAlmostEqual(
            native_orthotic.flow_multiplier(38),
            bead_area(1.16) / bead_area(1.00),
            places=9,
        )
        hard_e = bead_area(1.10) / FILAMENT_AREA
        extra_e = bead_area(1.16) / FILAMENT_AREA
        self.assertAlmostEqual(hard_e, bead_area(1.10, 0.46) / FILAMENT_AREA, places=12)
        self.assertAlmostEqual(extra_e, bead_area(1.16, 0.46) / FILAMENT_AREA, places=12)
        # Hybrid hardness is the bead, not the production 32/26 or 38/26 scale.
        self.assertNotAlmostEqual(hard_e, (bead_area(1.00) / FILAMENT_AREA) * (32 / 26), places=4)
        self.assertNotAlmostEqual(extra_e, (bead_area(1.00) / FILAMENT_AREA) * (38 / 26), places=4)

    def test_hybrid_plan_uses_named_bead_on_hard_only(self):
        from shapely.geometry import Polygon

        import native_orthotic

        section = {"c": 12.0, "polys": [Polygon([(110, 5), (190, 5), (190, 45), (110, 45)])]}
        self.env.production_fixed()
        fixed_hard = native_orthotic._plan_layer(section, bottom_shell=False, density_percent=32)
        fixed_medium = native_orthotic._plan_layer(section, bottom_shell=False, density_percent=26)
        self.assertEqual(fixed_hard["gyroid_w"], 1.00)
        self.assertEqual(fixed_medium["gyroid_w"], 1.00)

        self.env.hybrid()
        hybrid_hard = native_orthotic._plan_layer(section, bottom_shell=False, density_percent=32)
        hybrid_extra = native_orthotic._plan_layer(section, bottom_shell=False, density_percent=38)
        hybrid_medium = native_orthotic._plan_layer(section, bottom_shell=False, density_percent=26)
        self.assertEqual(hybrid_hard["gyroid_w"], 1.10)
        self.assertEqual(hybrid_extra["gyroid_w"], 1.16)
        self.assertEqual(hybrid_medium["gyroid_w"], 1.00)
        self.assertEqual(hybrid_medium["infill"], fixed_medium["infill"])
        self.assertNotEqual(hybrid_hard["infill"], fixed_hard["infill"])


class HybridGyroidIdentityTest(unittest.TestCase):
    """Public OrthoCAD sample. Extra Soft, Soft, and Medium stay byte-identical."""

    placed = None

    @classmethod
    def setUpClass(cls):
        from server.chains.apex_core import prepare_belt_stl

        cls._tmpdir = tempfile.TemporaryDirectory()
        placed, _meta = prepare_belt_stl(SAMPLE)
        dest = Path(cls._tmpdir.name) / "placed.stl"
        dest.write_bytes(Path(placed).read_bytes())
        cls.placed = dest

    @classmethod
    def tearDownClass(cls):
        cls._tmpdir.cleanup()

    def setUp(self):
        self.env = _EnvGuard()

    def tearDown(self):
        self.env.restore()

    def _slice(self, percent: int) -> str:
        import native_orthotic

        text, report = native_orthotic.slice_stl(self.placed, density_percent=percent)
        self.assertTrue(report["ok"], report)
        return text

    def test_extra_soft_soft_medium_byte_identical_with_hybrid(self):
        hashes = {}
        for percent in IDENTICAL_PERCENTS:
            self.env.production_fixed()
            fixed = self._slice(percent)
            self.env.hybrid()
            hybrid = self._slice(percent)
            self.assertEqual(
                hybrid,
                fixed,
                f"{percent}% G-code changed under hybrid "
                f"(fixed {_sha256(fixed)}, hybrid {_sha256(hybrid)})",
            )
            hashes[percent] = _sha256(fixed)
            print(f"IDENTICAL {percent}% sha256={hashes[percent]} bytes={len(fixed)}", flush=True)
        self.assertEqual(len(hashes), 3)

    def test_hybrid_hard_gcode_uses_hybrid_bead_e(self):
        import native_orthotic
        from constants import FILAMENT_AREA
        from extrusion import bead_area

        self.env.hybrid()
        text = self._slice(32)
        expected = bead_area(1.10) / FILAMENT_AREA
        measured = _median_sparse_e_per_mm(text)
        self.assertAlmostEqual(measured, expected, places=3)
        production = (bead_area(1.00) / FILAMENT_AREA) * (32 / 26.0)
        self.assertGreater(abs(measured - production), 0.005)
        self.assertEqual(native_orthotic.sparse_bead_width_mm(32), 1.10)

        extra = self._slice(38)
        expected_extra = bead_area(1.16) / FILAMENT_AREA
        measured_extra = _median_sparse_e_per_mm(extra)
        self.assertAlmostEqual(measured_extra, expected_extra, places=3)

    def test_hybrid_hard_and_extra_hard_keep_start_y_f600_and_zero_wall_crossings(self):
        from server.final_gcode import inspect_final_gcode

        for percent in (32, 38):
            self.env.production_fixed()
            fixed = self._slice(percent)
            self.env.hybrid()
            import native_orthotic

            hybrid, report = native_orthotic.slice_stl(self.placed, density_percent=percent)
            self.assertTrue(report["ok"], report)
            self.assertEqual(report.get("outside_segments", 0), 0, report)
            fixed_start = _print_start_invariants(fixed)
            hybrid_start = _print_start_invariants(hybrid)
            self.assertEqual(
                hybrid_start,
                fixed_start,
                f"{percent}% hybrid start block changed vs production fixed: "
                f"{hybrid_start} != {fixed_start}",
            )
            self.assertEqual(hybrid_start["first_move_feed"], 600.0, hybrid_start)
            self.assertEqual(hybrid_start["belt_start_y"], 0.090, hybrid_start)
            self.assertTrue(hybrid_start["print_start"], hybrid_start)
            inspection = inspect_final_gcode(hybrid, "apex_v2")
            self.assertEqual(
                inspection["perimeter_crossings"],
                0,
                f"{percent}% hybrid perimeter crossings: {inspection}",
            )
            self.assertEqual(
                inspection["inner_crossings"],
                0,
                f"{percent}% hybrid inner/wall crossings: {inspection}",
            )
            self.assertTrue(inspection["ok"], inspection)
            print(
                f"START {percent}% first_move={hybrid_start['first_move']} "
                f"F{hybrid_start['first_move_feed']:.0f} "
                f"belt_start_y={hybrid_start['belt_start_y']:.3f} "
                f"perimeter_crossings={inspection['perimeter_crossings']} "
                f"inner_crossings={inspection['inner_crossings']}",
                flush=True,
            )


def _gcode_words(raw: str) -> dict:
    words = {}
    for part in raw.split(";", 1)[0].split()[1:]:
        if part[:1] in "XYZEF":
            try:
                words[part[:1]] = float(part[1:])
            except ValueError:
                pass
    return words


def _print_start_invariants(text: str) -> dict:
    """First extrusion feed and the belt-row start Y used by production ApexCore."""
    first_move = None
    first_feed = None
    belt_start_y = None
    for raw in text.splitlines():
        if not raw.startswith("G1 "):
            continue
        words = _gcode_words(raw)
        extrude = words.get("E")
        if first_move is None and extrude is not None and extrude > 0:
            first_move = raw
            first_feed = words.get("F")
        if belt_start_y is None and "Y" in words and abs(words["Y"] - 0.090) < 1e-9:
            belt_start_y = words["Y"]
        if first_move is not None and belt_start_y is not None:
            break
    if first_move is None or first_feed is None:
        raise AssertionError("no first extrusion with a feed")
    if belt_start_y is None:
        raise AssertionError("belt start Y 0.090 is missing")
    return {
        "print_start": "PRINT_START" in text,
        "first_move": first_move,
        "first_move_feed": first_feed,
        "belt_start_y": belt_start_y,
    }


def _median_sparse_e_per_mm(text: str) -> float:
    ratios = []
    current = None
    x = y = None
    for raw in text.splitlines():
        if raw.startswith(";TYPE:"):
            current = raw.split(":", 1)[1].strip()
            continue
        if not raw.startswith("G1 "):
            continue
        words = {}
        for part in raw.split(";", 1)[0].split():
            if part[:1] in "XYE":
                try:
                    words[part[:1]] = float(part[1:])
                except ValueError:
                    pass
        nx = words.get("X", x)
        ny = words.get("Y", y)
        if x is not None and nx is not None and ny is not None and current == "Sparse infill":
            dist = ((nx - x) ** 2 + (ny - y) ** 2) ** 0.5
            extrude = words.get("E")
            if extrude is not None and extrude > 0 and dist >= 1.0:
                ratios.append(extrude / dist)
        if nx is not None:
            x = nx
        if ny is not None:
            y = ny
    ratios.sort()
    if not ratios:
        raise AssertionError("no Sparse infill extrusion")
    return ratios[len(ratios) // 2]


if __name__ == "__main__":
    unittest.main()
