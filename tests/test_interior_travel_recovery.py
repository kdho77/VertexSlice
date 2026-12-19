"""Cap-free interior travel recovery.

Recovery runs only after the production travel is unrouted or counted outside.
A deep concavity is walked by outline and nozzle clearance. A blocked corridor
stays failed. Safe travels are not rewritten. Diagnostics stay on the slice
report.
"""
from __future__ import annotations

import hashlib
import os
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np
from shapely.geometry import LineString, Polygon, box
from shapely.prepared import prep

REPO = Path(__file__).resolve().parents[1]
ENGINE = REPO / "experiments" / "native_slicer_handoff" / "engine"
sys.path.insert(0, str(ENGINE))
sys.path.insert(0, str(REPO))

os.environ.setdefault("OMP_NUM_THREADS", "1")

from meshio import write_binary_stl  # noqa: E402
from server.final_gcode import validate_final_gcode  # noqa: E402

# Representative sharp-medial seed from the 192-mesh audit. MASTER 20261218,
# family sharp_arch_step, index 35.
SHARP_STEP_SEED = 20296113
MASTER = 20261218


def _family_spec(seed: int) -> dict:
    index = (seed - MASTER) // 997
    family_i, variant = divmod(index, 8)
    rng = np.random.default_rng(MASTER + index * 997)
    spec = {
        "kind": "height",
        "length": float(rng.uniform(96, 128)),
        "heel_w": float(rng.uniform(52, 68)),
        "waist_w": float(rng.uniform(38, 52)),
        "fore_w": float(rng.uniform(62, 82)),
        "toe_h": float(rng.uniform(3.2, 5.5)),
        "heel_h": float(rng.uniform(12.0, 18.0)),
        "arch_h": float(rng.uniform(7.0, 12.0)),
        "arch_sharp": 0.0,
        "cup": float(rng.uniform(1.5, 3.5)),
        "min_h": 2.2,
        "step": 2.4,
        "skew": 0.0,
        "relief": 0.0,
        "groove": 0.0,
        "cliff": 0.0,
        "holes": [],
        "voids": [],
        "leader": False,
        "pads": [],
        "medial_sign": 1.0 if (variant % 2 == 0) else -1.0,
        "density": (26, 20, 32, 14, 38, 26, 20, 32)[variant % 8],
        "family_i": family_i,
        "variant": variant,
    }
    if family_i == 4:
        spec["arch_h"] = float(rng.uniform(8.0, 14.0))
        spec["arch_sharp"] = 1.0
    return spec


def _width_at(t, heel, waist, fore):
    if t <= 0.0 or t >= 1.0:
        return 0.0
    if t < 0.08:
        return heel * (0.72 + 0.28 * (t / 0.08))
    if t < 0.40:
        u = (t - 0.08) / 0.32
        return heel + (waist - heel) * u
    if t < 0.72:
        u = (t - 0.40) / 0.32
        return waist + (fore - waist) * u
    u = (t - 0.72) / 0.28
    return fore * (1.0 - 0.62 * u)


def _inside_foot(x, y, spec) -> bool:
    length = spec["length"]
    if y < 0.0 or y > length:
        return False
    t = y / length
    width = _width_at(t, spec["heel_w"], spec["waist_w"], spec["fore_w"])
    if width < spec.get("min_h", 2.0):
        width = max(width, 4.0)
    center = spec.get("skew", 0.0) * (t - 0.5) * spec["heel_w"]
    return abs(x - center) <= width * 0.5


def _height_at(x, y, spec) -> float:
    length = spec["length"]
    t = 0.0 if length <= 0 else min(1.0, max(0.0, y / length))
    base = spec["toe_h"] + (spec["heel_h"] - spec["toe_h"]) * (t ** 1.15)
    center = spec.get("skew", 0.0) * (t - 0.5) * spec["heel_w"]
    side = spec["medial_sign"] * (x - center)
    arch = 0.0
    if spec["arch_h"] > 0.0 and 0.32 <= t <= 0.68 and side > 0.0:
        span = max(spec["waist_w"], 8.0) * 0.5
        gain = min(1.0, side / span)
        if spec["arch_sharp"] >= 1.0:
            along = 1.0 if 0.40 <= t <= 0.60 else 0.0
        else:
            along = float(np.exp(-((t - 0.50) / 0.12) ** 2))
        arch = spec["arch_h"] * gain * along
    cup = 0.0
    if spec["cup"] > 0.0:
        cup = spec["cup"] * float(np.exp(-((t - 0.86) / 0.07) ** 2)) * float(
            np.exp(-((x - center) / (spec["heel_w"] * 0.22)) ** 2)
        )
    cliff = 0.0
    y0 = length * 0.78
    y1 = y0 + max(6.0, 0.06 * length)
    if spec.get("cliff", 0.0) > 0.0 and y0 <= y <= y1:
        frac = (y - y0) / (y1 - y0)
        cliff = spec["cliff"] * (base + arch) * frac * 0.55
    relief = 0.0
    if spec.get("relief", 0.0) > 0.0:
        relief = spec["relief"] * float(np.sin(x * 0.85) * np.sin(y * 0.55))
    return max(spec["min_h"], base + arch - cup - cliff + relief)


def _bottom_at(x, y, spec) -> float:
    if spec.get("groove", 0.0) <= 0.0:
        return 0.0
    wave = float(np.sin(x * 1.3) * np.sin(y * 0.9))
    if wave > 0.45:
        return min(spec["groove"], 1.1) * (wave - 0.45) / 0.55
    return 0.0


def _height_mesh(spec) -> np.ndarray:
    step = float(spec["step"])
    length = float(spec["length"])
    half = max(spec["heel_w"], spec["waist_w"], spec["fore_w"]) * 0.55 + abs(spec.get("skew", 0.0)) * spec["heel_w"] + 2.0
    nx = max(8, int(round((2 * half) / step)) + 1)
    ny = max(12, int(round(length / step)) + 1)
    xs = np.linspace(-half, half, nx)
    ys = np.linspace(0.0, length, ny)
    zt = np.zeros((ny, nx))
    zb = np.zeros((ny, nx))
    for j in range(ny):
        for i in range(nx):
            zt[j, i] = _height_at(float(xs[i]), float(ys[j]), spec)
            zb[j, i] = min(_bottom_at(float(xs[i]), float(ys[j]), spec), zt[j, i] - 0.8)
    solid = np.zeros((ny - 1, nx - 1), dtype=bool)
    for j in range(ny - 1):
        for i in range(nx - 1):
            cx = 0.25 * (xs[i] + xs[i + 1] + xs[i] + xs[i + 1])
            cy = 0.25 * (ys[j] + ys[j] + ys[j + 1] + ys[j + 1])
            solid[j, i] = _inside_foot(float(cx), float(cy), spec)

    def point(i, j, top):
        z = zt[j, i] if top else zb[j, i]
        return (float(xs[i]), float(ys[j]), float(z))

    tris = []
    for j in range(ny - 1):
        for i in range(nx - 1):
            if not solid[j, i]:
                continue
            a, b, c, d = point(i, j, True), point(i + 1, j, True), point(i + 1, j + 1, True), point(i, j + 1, True)
            tris.extend(((a, b, c), (a, c, d)))
            a, b, c, d = point(i, j, False), point(i + 1, j, False), point(i + 1, j + 1, False), point(i, j + 1, False)
            tris.extend(((a, c, b), (a, d, c)))

    def cell(i, j):
        if i < 0 or j < 0 or i >= nx - 1 or j >= ny - 1:
            return False
        return bool(solid[j, i])

    for j in range(ny):
        for i in range(nx - 1):
            below, above = cell(i, j - 1), cell(i, j)
            if below == above:
                continue
            a, b, c, d = point(i, j, False), point(i + 1, j, False), point(i + 1, j, True), point(i, j, True)
            if above and not below:
                tris.extend(((a, b, c), (a, c, d)))
            else:
                tris.extend(((a, c, b), (a, d, c)))
    for j in range(ny - 1):
        for i in range(nx):
            left, right = cell(i - 1, j), cell(i, j)
            if left == right:
                continue
            a, b, c, d = point(i, j, False), point(i, j + 1, False), point(i, j + 1, True), point(i, j, True)
            if right and not left:
                tris.extend(((a, d, c), (a, c, b)))
            else:
                tris.extend(((a, c, d), (a, b, c)))
    mesh = np.asarray(tris, dtype=np.float64)
    mesh[:, :, 0] += 140.0
    return mesh


def _deep_u():
    """Mouth chord crosses a 96 mm² bite. The production letter-bay cap ignores it."""
    return Polygon([(0, 0), (40, 0), (40, 20), (24, 20), (24, 8), (16, 8), (16, 20), (0, 20)])


def _wall_moves(edges):
    moves = []
    for pts in edges:
        moves.append(("outer", pts, 0.42, 10.0, None))
    return moves


class CapFreeRecoveryUnitTests(unittest.TestCase):
    def test_deep_concavity_over_forty_square_mm_is_walked(self):
        import native_orthotic

        zone = _deep_u()
        bay = zone.convex_hull.difference(zone)
        self.assertGreater(bay.area, 40.0)
        cache = native_orthotic._travel_cache(zone)
        chord = [(16.0, 19.2), (24.0, 19.2)]
        self.assertFalse(native_orthotic._cuts_bay(LineString(chord), zone, cache))
        self.assertTrue(native_orthotic._chord_cuts_concavity(chord, zone))
        zone_prep = prep(zone.buffer(0.6))
        self.assertTrue(native_orthotic._emitted_travel_outside(chord, zone, zone_prep))
        walls = [
            [(0.4, 0.4), (39.6, 0.4), (39.6, 19.6), (24.4, 19.6), (24.4, 8.4), (15.6, 8.4), (15.6, 19.6), (0.4, 19.6), (0.4, 0.4)]
        ]
        moves = _wall_moves(walls)
        grid = native_orthotic._previous_wall_grid(moves)
        routed = native_orthotic._recover_capfree_travel(chord, zone, zone_prep, grid, moves)
        self.assertIsNotNone(routed)
        self.assertGreater(len(routed), 2)
        self.assertTrue(native_orthotic._path_stays_in_zone(routed, zone, zone_prep))
        self.assertFalse(native_orthotic._path_hits_grid(routed, grid))
        self.assertFalse(native_orthotic._emitted_travel_outside(routed, zone, zone_prep))
        self.assertGreater(native_orthotic._path_min_clearance(routed, grid, zone), 0.0)

    def test_full_span_wall_fails_closed(self):
        import native_orthotic

        zone = box(0, 0, 40, 20)
        zone_prep = prep(zone.buffer(0.6))
        wall = [(20.0, 0.0), (20.0, 20.0)]
        moves = _wall_moves([wall])
        grid = native_orthotic._previous_wall_grid(moves)
        chord = [(5.0, 10.0), (35.0, 10.0)]
        self.assertTrue(native_orthotic._path_hits_grid(chord, grid))
        recovered = native_orthotic._recover_capfree_travel(chord, zone, zone_prep, grid, moves)
        self.assertIsNone(recovered)

    def test_safe_chord_does_not_need_recovery(self):
        import native_orthotic

        zone = box(0, 0, 40, 20)
        plan = {"material": zone}
        chord = [(4.0, 10.0), (12.0, 10.0)]
        self.assertFalse(native_orthotic._travel_needs_capfree_recovery(chord, "interior", plan))
        self.assertFalse(native_orthotic._entry_counted_outside(chord, plan))


class NativeRecoverySliceTests(unittest.TestCase):
    def test_sharp_medial_step_routes_inside_and_records_telemetry(self):
        import native_orthotic

        spec = _family_spec(SHARP_STEP_SEED)
        self.assertEqual(spec["family_i"], 4)
        tris = _height_mesh(spec)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sharp_step.stl"
            write_binary_stl(path, tris, "sharp medial arch step")
            text, report = native_orthotic.slice_stl(
                path,
                x_offset=0.0,
                density_percent=int(spec["density"]),
                material="apex_core",
                printer="apex_v2",
            )
        failed = [item["check"] for item in report.get("checks") or [] if not item.get("ok")]
        self.assertEqual(failed, [])
        travel = next(item for item in report["checks"] if item["check"] == "travel_inside")
        self.assertTrue(travel["ok"], travel)
        validate_final_gcode(text, "apex_v2")
        notes = report.get("interior_travel_recovery") or []
        self.assertTrue(notes, report.keys())
        note = notes[0]
        for key in ("layer", "reason", "detour_mm", "min_clearance_mm", "elapsed_ms"):
            self.assertIn(key, note)
        self.assertGreater(note["detour_mm"], 0.0)
        self.assertGreaterEqual(note["min_clearance_mm"], 0.0)
        self.assertGreaterEqual(note["elapsed_ms"], 0.0)
        self.assertNotIn("interior_travel_recovery", text)
        self.assertNotIn("detour_mm", text)
        self.assertNotIn("min_clearance_mm", text)
        self.assertNotIn("unrouted_chord", text)

    def test_already_safe_control_does_not_invoke_recovery(self):
        import native_orthotic

        spec = {
            "length": 110.0,
            "heel_w": 58.0,
            "waist_w": 44.0,
            "fore_w": 70.0,
            "toe_h": 4.0,
            "heel_h": 14.0,
            "arch_h": 8.0,
            "arch_sharp": 0.0,
            "cup": 2.0,
            "min_h": 2.2,
            "step": 2.4,
            "skew": 0.0,
            "relief": 0.0,
            "groove": 0.0,
            "cliff": 0.0,
            "medial_sign": 1.0,
        }
        tris = _height_mesh(spec)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "control.stl"
            write_binary_stl(path, tris, "safe control insole")
            text, report = native_orthotic.slice_stl(
                path,
                x_offset=0.0,
                density_percent=26,
                material="apex_core",
                printer="apex_v2",
            )
            text_again, report_again = native_orthotic.slice_stl(
                path,
                x_offset=0.0,
                density_percent=26,
                material="apex_core",
                printer="apex_v2",
            )
        failed = [item["check"] for item in report.get("checks") or [] if not item.get("ok")]
        self.assertEqual(failed, [])
        self.assertFalse(report.get("interior_travel_recovery"))
        self.assertFalse(report_again.get("interior_travel_recovery"))
        self.assertEqual(hashlib.sha256(text.encode()).hexdigest(), hashlib.sha256(text_again.encode()).hexdigest())
        self.assertNotIn("interior_travel_recovery", text)
        validate_final_gcode(text, "apex_v2")


if __name__ == "__main__":
    unittest.main()
