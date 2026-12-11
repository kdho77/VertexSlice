"""Forefoot hollow-band helper, and the materials that no longer call it.

``apply_forefoot_hollow_band`` is still ApexCore #46's thick bead plus band
infill. ApexForge and ApexBounce do not reach it: slice_stl returns from the
native ApexCore chain first. The helper tests below do not need orca-slicer.
"""
from __future__ import annotations

import math
import os
import re
import sys
import unittest
from collections import Counter, defaultdict
from decimal import Decimal
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from server.forefoot_hollow_band import (  # noqa: E402
    _confine_added_sparse,
    _deposited_mm_scan,
    _with_filament,
    added_sparse_outside_hollow,
    apply_forefoot_hollow_band,
    gram_footers,
    hollow_column_count,
    scaled_forefoot_window,
    sparse_travel_violations,
)
from server.profile_registry import applied_infill_density, get_profile  # noqa: E402
from server.slice_engine import slice_stl  # noqa: E402
from server.slice_overrides import parse_slice_overrides  # noqa: E402

PROFILE = "apex-v2-insole-95a"
SKIN = {"Outer wall", "Overhang wall"}
Ere = re.compile(r"([XYZEF])([+-]?(?:\d+\.?\d*|\.\d+))")
FILAMENT_MM = re.compile(r"; filament used \[mm\] = ([0-9.]+)")
FILAMENT_G = re.compile(r"; filament used \[g\] = ([0-9.]+)")
TEMP = re.compile(r"^(M104|M109|M140|M190)\b.*$")
LAYER_H = re.compile(r"^;\s*layer_height\s*=\s*([0-9.]+)\s*$", re.M)


def _overrides() -> dict:
    overrides = parse_slice_overrides("1", "26", "toe_first")
    overrides["print_direction"] = "toe_first"
    overrides["sparse_infill_density"] = applied_infill_density(PROFILE, "26")
    return overrides


def _layer_height(text: str) -> float:
    match = LAYER_H.search(text)
    if match is None:
        raise AssertionError("layer_height missing")
    return float(match.group(1))


def _z_lines(text: str) -> list[str]:
    found: list[str] = []
    pending = False
    for line in text.splitlines():
        if line.startswith(";LAYER_CHANGE"):
            pending = True
        elif pending and line.startswith(";Z:"):
            found.append(line)
            pending = False
    return found


def _temps(text: str) -> list[str]:
    return [line.strip() for line in text.splitlines() if TEMP.match(line.strip())]


def _filament(text: str) -> tuple[float, float]:
    mm = FILAMENT_MM.search(text)
    grams = FILAMENT_G.search(text)
    if mm is None or grams is None:
        raise AssertionError("filament header missing")
    return float(mm.group(1)), float(grams.group(1))


def _extrusions(text: str, height: float) -> list[tuple]:
    area = math.pi * (0.875 ** 2)
    corner = height * (1.0 - math.pi / 4.0)
    x = y = e = 0.0
    relative = False
    layer = -1
    kind = ""
    out = []
    for line in text.splitlines():
        raw = line.strip()
        if raw.startswith(";LAYER_CHANGE"):
            layer += 1
            continue
        if raw.startswith(";TYPE:"):
            kind = raw[6:].strip()
            continue
        body = raw.split(";", 1)[0].strip()
        if body.startswith("M82"):
            relative = False
            continue
        if body.startswith("M83"):
            relative = True
            continue
        if body.startswith("G92"):
            words = dict(Ere.findall(body))
            if "E" in words:
                e = float(words["E"])
            if "X" in words:
                x = float(words["X"])
            if "Y" in words:
                y = float(words["Y"])
            continue
        if not (body.startswith("G0") or body.startswith("G1")):
            continue
        words = dict(Ere.findall(body))
        ox, oy = x, y
        if "X" in words:
            x = float(words["X"])
        if "Y" in words:
            y = float(words["Y"])
        de = 0.0
        if "E" in words:
            value = float(words["E"])
            de = value if relative else value - e
            if not relative:
                e = value
        if (abs(x - ox) > 1e-9 or abs(y - oy) > 1e-9) and de > 1e-9:
            length = math.hypot(x - ox, y - oy) or 1e-9
            width = (de / length) * area / height + corner
            out.append((layer, kind, ox, oy, x, y, de, width))
    return out


def _skin_key(seg: tuple) -> tuple:
    return (
        seg[0],
        seg[1],
        round(seg[2], 3),
        round(seg[3], 3),
        round(seg[4], 3),
        round(seg[5], 3),
        round(seg[6], 5),
    )


def _seams(segs: list[tuple]) -> dict[int, tuple[float, float]]:
    found: dict[int, tuple[float, float]] = {}
    for seg in segs:
        if seg[1] in SKIN and seg[0] not in found:
            found[seg[0]] = (round(seg[2], 3), round(seg[3], 3))
    return found


def _off_bottom(segs: list[tuple], seams: dict[int, tuple[float, float]]) -> int:
    """Seam points more than 0.25 mm above that layer's lowest skin."""
    lows: dict[int, float] = {}
    for seg in segs:
        if seg[1] not in SKIN:
            continue
        y = min(seg[3], seg[5])
        lows[seg[0]] = y if seg[0] not in lows else min(lows[seg[0]], y)
    return sum(1 for layer, (_x, y) in seams.items() if y - lows.get(layer, y) > 0.25)


def _hollow(text: str, _height: float, last: int) -> tuple[int, float]:
    """0.25 mm columns and the 0.46 mm envelope. ``_height`` is the sliced layer height."""
    return hollow_column_count(text, last)


def _bond_columns(text: str, height: float, last: int) -> dict[str, int]:
    """In-repo 0.5 mm column rule. ``_thick_bonded`` is the frozen-gate overlap."""
    g2b_dir = REPO / "scripts" / "g2b_heelmod"
    if str(g2b_dir) not in sys.path:
        sys.path.insert(0, str(g2b_dir))
    import postprocess_g2b as g2b

    saved = g2b.FOREFOOT_LAYER_H
    try:
        g2b.FOREFOOT_LAYER_H = height
        parsed = g2b._parse_moves(text.splitlines(keepends=True), reset_type=False)
        segs = [seg for seg in parsed["segs"] if 1 <= seg["layer"] <= last]
        cols = g2b._columns(segs)
    finally:
        g2b.FOREFOOT_LAYER_H = saved
    kinds = [seg["kind"] for seg in segs]
    total = unbonded = 0
    for key, beads in cols.items():
        if not (1 <= key[0] <= last):
            continue
        pair = g2b._pair_of(beads, kinds)
        if pair is None:
            continue
        plow, phigh, dlow, dhigh, _thick, _gap = pair
        total += 1
        if not g2b._thick_bonded(beads, plow, phigh, dlow, dhigh):
            unbonded += 1
    return {"columns": total, "unbonded": unbonded}


def _outline_beyond_mm(live: list[tuple], cand: list[tuple]) -> float:
    """How far a new bead sticks past the live outer-wall outline plus 0.02 mm."""
    from shapely.geometry import LineString, MultiPolygon, Polygon
    from shapely.ops import unary_union

    live_keys = {_skin_key(seg) for seg in live}
    skins: dict[int, list[tuple]] = defaultdict(list)
    for seg in live:
        if seg[1] in SKIN:
            skins[seg[0]].append(seg)
    new = [seg for seg in cand if _skin_key(seg) not in live_keys]
    worst = 0.0
    for layer in sorted({seg[0] for seg in new}):
        caps = []
        for seg in skins.get(layer, ()):
            if math.hypot(seg[4] - seg[2], seg[5] - seg[3]) < 1e-4:
                continue
            caps.append(
                LineString([(seg[2], seg[3]), (seg[4], seg[5])]).buffer(
                    max(seg[7] * 0.5, 0.05), cap_style=1, join_style=1
                )
            )
        if not caps:
            continue
        band = unary_union(caps)
        geoms = list(band.geoms) if isinstance(band, MultiPolygon) else [band]
        parts = []
        for geom in geoms:
            parts.append(geom)
            for ring in geom.interiors:
                parts.append(Polygon(ring))
        allowed = unary_union(parts).buffer(0.02)
        for seg in new:
            if seg[0] != layer or math.hypot(seg[4] - seg[2], seg[5] - seg[3]) < 1e-4:
                continue
            bead = LineString([(seg[2], seg[3]), (seg[4], seg[5])]).buffer(
                max(seg[7] * 0.5, 0.01), cap_style=1
            )
            if allowed.covers(bead):
                continue
            lo, hi = 0.0, 5.0
            for _ in range(14):
                mid = (lo + hi) / 2.0
                if allowed.buffer(mid).covers(bead):
                    hi = mid
                else:
                    lo = mid
            worst = max(worst, hi)
    return worst


class SparseFillStaysInHollowSections(unittest.TestCase):
    """Added sparse infill has to land in a previously hollow >=3 mm column.

    The column is the 0.25 mm tool: two outer skins at least 3 mm apart and
    more than 1 mm of air. A bead in some other 3–6 mm section is not kept.
    """

    def test_a_bead_outside_a_hollow_section_is_removed(self) -> None:
        skins = "\n".join(
            [
                "; layer_height = 0.42",
                "; filament_diameter: 1.75",
                "; filament_density: 1.2",
                "; filament used [mm] = 10.00",
                "; filament used [cm3] = 1.00",
                "; filament used [g] = 1.00",
                "M82",
                ";LAYER_CHANGE",
                ";LAYER_CHANGE",
                ";TYPE:Outer wall",
                "G1 X100 Y0 F1000",
                "G1 X110 Y0 E0.40000",
                "G1 X100 Y4 F30000",
                "G1 X110 Y4 E0.80000",
            ]
        ) + "\n"
        added = skins + "\n".join(
            [
                ";TYPE:Sparse infill",
                "G1 X104 Y2 F30000",
                "G1 X106 Y2 E0.90000",
                "G1 X49 Y2 F30000",
                "G1 X51 Y2 E1.00000",
                "G1 X104 Y10 F30000",
                "G1 X106 Y10 E1.10000",
            ]
        ) + "\n"
        confined = _confine_added_sparse(skins, added)
        self.assertEqual(added_sparse_outside_hollow(skins, confined), 0, confined)
        self.assertIn("G1 X106 Y2 E0.90000", confined)
        self.assertNotIn("E1.00000", confined)
        self.assertNotIn("E1.10000", confined)
        self.assertNotIn("X51", confined)
        self.assertNotIn("X106 Y10", confined)
        self.assertEqual(sparse_travel_violations(skins, confined), {"open_air": 0, "wall_rides": 0}, confined)

    def test_wall_ride_and_open_air_travels_stay_off_the_outer_wall(self) -> None:
        skins = "\n".join(
            [
                "; layer_height = 0.42",
                "; filament_diameter: 1.75",
                "; filament_density: 1.2",
                "; filament used [mm] = 10.00",
                "; filament used [cm3] = 1.00",
                "; filament used [g] = 1.00",
                "; total filament used [g] = 1.00",
                "M82",
                ";LAYER_CHANGE",
                ";LAYER_CHANGE",
                ";TYPE:Outer wall",
                "G1 X100 Y0 F1000",
                "G1 X110 Y0 E0.40000",
                "G1 X100 Y4 F30000",
                "G1 X110 Y4 E0.80000",
                ";LAYER_CHANGE",
                ";TYPE:Outer wall",
                "G1 X112 Y4 E0.90000",
            ]
        ) + "\n"
        # The continuation's absolute E already includes the kept bead (0.05).
        # The wall-ride and the open-air chord are the travels that must not survive.
        added = "\n".join(
            [
                "; layer_height = 0.42",
                "; filament_diameter: 1.75",
                "; filament_density: 1.2",
                "; filament used [mm] = 10.00",
                "; filament used [cm3] = 1.00",
                "; filament used [g] = 1.00",
                "; total filament used [g] = 1.00",
                "M82",
                ";LAYER_CHANGE",
                ";LAYER_CHANGE",
                ";TYPE:Outer wall",
                "G1 X100 Y0 F1000",
                "G1 X110 Y0 E0.40000",
                "G1 X100 Y4 F30000",
                "G1 X110 Y4 E0.80000",
                ";TYPE:Sparse infill",
                "G1 X104 Y2 F30000",
                "G1 X106 Y2 E0.85000",
                "G1 X100 Y0 F30000",
                "G1 X110 Y0 F30000",
                "G1 X50 Y20 F30000",
                "G1 X110 Y4 F30000",
                ";TYPE:Outer wall",
                ";LAYER_CHANGE",
                ";TYPE:Outer wall",
                "G1 X112 Y4 E0.95000",
            ]
        ) + "\n"
        confined = _confine_added_sparse(skins, added)
        self.assertIn("G1 X112 Y4 E0.95000", confined)
        self.assertIn("G1 X110 Y0 E0.40000", confined)
        self.assertNotIn("G1 X110 Y0 F30000", confined)
        self.assertNotIn("X50 Y20", confined)
        self.assertEqual(added_sparse_outside_hollow(skins, confined), 0, confined)
        self.assertEqual(sparse_travel_violations(skins, confined), {"open_air": 0, "wall_rides": 0}, confined)
        self.assertIn(";LAYER_CHANGE", confined)

    def test_a_far_return_follows_a_live_travel(self) -> None:
        skins = "\n".join(
            [
                "; layer_height = 0.42",
                "; filament_diameter: 1.75",
                "; filament_density: 1.2",
                "M82",
                ";LAYER_CHANGE",
                ";LAYER_CHANGE",
                ";TYPE:Outer wall",
                "G1 X100 Y0 F1000",
                "G1 X110 Y0 E0.40000",
                "G1 X100 Y4 F30000",
                "G1 X110 Y4 E0.80000",
                "G1 X105 Y2 F15000",
                "G1 X20 Y20 F15000",
                ";LAYER_CHANGE",
                ";TYPE:Outer wall",
                "G1 X22 Y20 E0.90000",
            ]
        ) + "\n"
        added = "\n".join(
            [
                "; layer_height = 0.42",
                "; filament_diameter: 1.75",
                "; filament_density: 1.2",
                "M82",
                ";LAYER_CHANGE",
                ";LAYER_CHANGE",
                ";TYPE:Outer wall",
                "G1 X100 Y0 F1000",
                "G1 X110 Y0 E0.40000",
                "G1 X100 Y4 F30000",
                "G1 X110 Y4 E0.80000",
                ";TYPE:Sparse infill",
                "G1 X104 Y2 F30000",
                "G1 X106 Y2 E0.85000",
                "G1 X20 Y20 F30000",
                ";TYPE:Outer wall",
                ";LAYER_CHANGE",
                ";TYPE:Outer wall",
                "G1 X22 Y20 E0.95000",
            ]
        ) + "\n"
        confined = _confine_added_sparse(skins, added)
        self.assertIn("G1 X22 Y20 E0.95000", confined)
        self.assertIn("G1 X110 Y0 E0.40000", confined)
        self.assertNotIn("G1 X20 Y20 F30000", confined)
        self.assertEqual(sparse_travel_violations(skins, confined), {"open_air": 0, "wall_rides": 0}, confined)

    def test_a_dropped_bead_does_not_pull_the_nozzle_off_the_live_point(self) -> None:
        skins = "\n".join(
            [
                "; layer_height = 0.42",
                "; filament_diameter: 1.75",
                "; filament_density: 1.2",
                "M82",
                ";LAYER_CHANGE",
                ";LAYER_CHANGE",
                ";TYPE:Outer wall",
                "G1 X100 Y0 F1000",
                "G1 X110 Y0 E0.40000",
                "G1 X100 Y4 F30000",
                "G1 X110 Y4 E0.80000",
                ";LAYER_CHANGE",
                ";TYPE:Outer wall",
                "G1 X112 Y4 E0.90000",
            ]
        ) + "\n"
        added = "\n".join(
            [
                "; layer_height = 0.42",
                "; filament_diameter: 1.75",
                "; filament_density: 1.2",
                "M82",
                ";LAYER_CHANGE",
                ";LAYER_CHANGE",
                ";TYPE:Outer wall",
                "G1 X100 Y0 F1000",
                "G1 X110 Y0 E0.40000",
                "G1 X100 Y4 F30000",
                "G1 X110 Y4 E0.80000",
                ";TYPE:Sparse infill",
                "G1 X104 Y2 F30000",
                "G1 X106 Y2 E0.85000",
                "G1 X51 Y2 F30000",
                ";TYPE:Outer wall",
                ";LAYER_CHANGE",
                ";TYPE:Outer wall",
                "G1 X112 Y4 E0.95000",
            ]
        ) + "\n"
        confined = _confine_added_sparse(skins, added)
        self.assertIn("G1 X106 Y2 E0.85000", confined)
        self.assertNotIn("X51", confined)
        self.assertIn("G1 X112 Y4 E0.95000", confined)
        self.assertEqual(sparse_travel_violations(skins, confined), {"open_air": 0, "wall_rides": 0}, confined)

    def test_gram_footers_match_the_kept_plastic(self) -> None:
        skins = "\n".join(
            [
                "; layer_height = 0.42",
                "; filament_diameter: 1.75",
                "; filament_density: 1.2",
                "; filament used [mm] = 10.00",
                "; filament used [cm3] = 1.00",
                "; filament used [g] = 1.00",
                "; total filament used [g] = 1.01",
                "M82",
                ";LAYER_CHANGE",
                ";LAYER_CHANGE",
                ";TYPE:Outer wall",
                "G1 X100 Y0 F1000",
                "G1 X110 Y0 E0.40000",
                "G1 X100 Y4 F30000",
                "G1 X110 Y4 E0.80000",
            ]
        ) + "\n"
        added = skins + "\n".join(
            [
                ";TYPE:Sparse infill",
                "G1 X104 Y2 F30000",
                "G1 X106 Y2 E10.80000",
                "G1 X49 Y2 F30000",
                "G1 X51 Y2 E20.80000",
            ]
        ) + "\n"
        confined = _confine_added_sparse(skins, added)
        updated = _with_filament(skins, confined)
        used, total = gram_footers(updated)
        self.assertIsNotNone(used)
        self.assertEqual(used, total)
        kept_mm = _deposited_mm_scan(confined) - _deposited_mm_scan(skins)
        self.assertEqual(kept_mm, Decimal("10"))
        added_g = kept_mm * Decimal(str(math.pi)) * (Decimal("1.75") / 2) ** 2 / Decimal(1000) * Decimal("1.2")
        expected = (Decimal("1.00") + added_g).quantize(Decimal("0.01"))
        # Live `; total filament used [g]` was 1.01, one hundredth above the
        # per-filament line. Both footers are rewritten to the same value.
        self.assertEqual(used, float(expected))
        rendered = format(expected, "f")
        self.assertIn(f"; filament used [g] = {rendered}", updated)
        self.assertIn(f"; total filament used [g] = {rendered}", updated)
        self.assertIn("; filament used [mm] = 20.00", updated)
        self.assertNotIn("E20.80000", updated)


class ForefootWindow(unittest.TestCase):
    def test_orthocad_042_matches_the_046_band(self) -> None:
        window = scaled_forefoot_window(0.42, 481)
        self.assertEqual(window["last_layer"], 181)
        self.assertEqual(window["band_first"], 171)
        self.assertEqual(window["band_last"], 181)

    def test_core_height_is_the_unscaled_window(self) -> None:
        window = scaled_forefoot_window(0.46, 439)
        self.assertEqual(window["last_layer"], 165)
        self.assertEqual(window["band_first"], 156)
        self.assertEqual(window["band_last"], 165)

    def test_short_part_is_left_untouched(self) -> None:
        self.assertIsNone(scaled_forefoot_window(0.42, 30))


class GenericForefootHollowBand(unittest.TestCase):
    """Forge and Bounce return from the native chain before the Orca fill."""

    def test_forge_and_bounce_do_not_call_the_orca_fill(self) -> None:
        import importlib.util
        import tempfile

        spec = importlib.util.spec_from_file_location(
            "native_core_variants",
            REPO / "tests" / "test_native_core_variants.py",
        )
        mod = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        spec.loader.exec_module(mod)

        import server.forefoot_hollow_band as band

        calls: list[str] = []
        real = band.apply_forefoot_hollow_band

        def spy(text: str) -> str:
            calls.append("apply_forefoot_hollow_band")
            return real(text)

        band.apply_forefoot_hollow_band = spy
        os.environ.pop("VS_APEX_CORE_NATIVE", None)
        try:
            work = Path(tempfile.mkdtemp())
            left, _right = mod._pair(work)
            for material, nozzle in (("apex_forge", "245"), ("apex_bounce", "220")):
                profile = get_profile(PROFILE, material=material)
                self.assertIsNotNone(profile, material)
                gcode, stats = slice_stl(
                    left,
                    profile,
                    belt_insole_place=True,
                    print_direction="toe_first",
                    process_overrides=_overrides(),
                    material=material,
                    timeout_s=60,
                )
                produced = gcode.read_text(encoding="utf-8", errors="replace")
                self.assertEqual(stats.get("native"), "1", material)
                self.assertEqual(stats.get("native_leaders"), 0, material)
                self.assertIn(f"M109 S{nozzle}", produced)
                self.assertIn("native ApexCore", produced)
                if material == "apex_bounce":
                    self.assertIn("M140 S70", produced)
                    self.assertIn("M190 S70", produced)
                    self.assertNotIn("M190 S60", produced)
                else:
                    start = produced.split("M83 ;relative extrusion mode", 1)[0]
                    self.assertNotIn("M140", start)
        finally:
            band.apply_forefoot_hollow_band = real
        self.assertEqual(calls, [])


if __name__ == "__main__":
    unittest.main()
