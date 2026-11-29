#!/usr/bin/env python3
"""Fail-closed Phase 1 grader.

Independent of any slicer. Geometry comes from the approved ramp, the belt
map (X = x, Y = √2·z, Z = y + z), and the production gate's rule functions
imported read-only. This file does not modify the gate and does not import
experiments/native_slicer_handoff/engine.

A missing file, an exception, an unrecognized header, a SLICER-SKIP, or a
run that never calls the R rules is a FAIL. An R3 pass is not clearance.
"""

from __future__ import annotations

import importlib.util
import json
import math
import subprocess
import sys
import traceback
from dataclasses import dataclass, asdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
PHASE0 = HERE / "grade_phase0.py"
GATE = REPO / "validation" / "belt_gcode_gate.py"
ENGINE = HERE.parent / "engine"

# Manufacturing floors. Justification is in PHASE1_INDEPENDENT_GRADER.md.
# They sit next to the coupon (median 0.690 mm, positive fraction 0.967),
# not next to the old 0.21 mm / 0.90 floors.
ADJACENT_MEDIAN_MIN_MM = 0.650
ADJACENT_FRACTION_MIN = 0.940
WALL_OVERLAP_MM = 0.230
WALL_OVERLAP_TOL_MM = 0.020
ANCHOR_MM = 0.230
ANCHOR_TOL_MM = 0.020
# Center-inside path longer than this is contact, not a rounding gap.
# Smallest pure-Z drag on the coupon is 0.276 mm. G-code quantum is 0.001 mm.
CONTACT_MAX_MM = 0.050
# V3's measured maximum continuous unsupported run is 0 mm.
# 0.050 mm is the same endpoint gap the measurement treats as "connected".
UNSUPPORTED_MAX_MM = 0.050
RAMP_FLOW_MAX = 27.50
ABS_FLOW_MAX = 35.0
BELT_Y = 0.090
BELT_Y_TOL = 0.020
SEAM_X = 140.0
GATE_SHA256 = "a7e0a5e9c3763b14ec26ff5da4289f313dd7654f8f835763586f44379e1bc995"
INSOLE_STL_SHA256 = "8eabb8d5e04835d4ee9ee291d4d4c88ada71ab92ea1e8be7fe9c6dd875318649"


def _load(name: str, path: Path):
    if "engine" in path.parts:
        raise RuntimeError("refusing to import the slicer engine")
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


G = _load("grade_phase0_independent", PHASE0)


@dataclass
class Check:
    name: str
    status: str
    measured: str
    threshold: str

    def as_dict(self) -> dict:
        return asdict(self)


def fail(name: str, measured: str, threshold: str) -> Check:
    return Check(name, "FAIL", measured, threshold)


def ok(name: str, measured: str, threshold: str) -> Check:
    return Check(name, "PASS", measured, threshold)


def overall(checks: list[Check]) -> str:
    return "FAIL" if any(c.status != "PASS" for c in checks) else "PASS"


def _refuse_engine(path: Path) -> None:
    parts = Path(path).resolve().parts
    if "engine" in parts and "native_slicer_handoff" in parts:
        raise RuntimeError("refusing to read the slicer engine")


def self_check() -> None:
    """Lock the published w=1.00 comparison and the new floors."""
    pure, _hyp, chord = G.chord_contact_length(1.0, G.DZ_NOM)
    assert abs(pure - 0.35355339059327373) < 1e-12
    assert abs(chord - 0.6483584040002931) < 1e-12
    assert chord > pure > CONTACT_MAX_MM
    q = G.flow(1.40, 60.0)
    assert abs(q - 35.915415082494) < 1e-9 and q > ABS_FLOW_MAX
    assert G.flow(1.20, 60.0) > RAMP_FLOW_MAX
    med = grade_adjacent(0.6896354782166619, 0.967409948542024, -3.7676295997067655)
    assert all(c.status == "PASS" for c in med)
    weak = grade_adjacent(0.21, 0.90, -3.77)
    assert [c.status for c in weak] == ["FAIL", "FAIL", "PASS"]
    edge0, edge1 = (157.5, 13.229), (122.5, 13.229)
    assert G.seg_intersect((140.0, 0.090), (140.0, 13.229), edge0, edge1) is False
    assert G.seg_intersect((140.0, 0.090), (140.0, 15.229), edge0, edge1) is True
    assert grade_unsupported_length(0.0)[0].status == "PASS"
    assert grade_unsupported_length(10.0)[0].status == "FAIL"
    bead = {"x0": 140.0, "x1": 141.0, "y": 0.090, "z": 0.651, "w": 1.0}
    center = _analytical_belt_contact(140.0, 0.090, 0.651, 141.0, 0.090, 1.301, bead, 0.0)
    pure = _analytical_belt_contact(140.0, 0.090, 0.651, 140.0, 0.090, 1.301, bead, 0.0)
    nozzle = _analytical_belt_contact(141.0, 0.090, 1.301, 140.0, 0.090, 1.301, bead, G.NOZZLE_R)
    back = _analytical_belt_contact(141.0, 0.090, 1.301, 140.0, 0.090, 1.301, bead, 0.0)
    assert center > 0.64 and pure > 0.35 and pure < center
    assert nozzle > 0.9 and back == 0.0


def _sha256(path: Path) -> str:
    import hashlib
    h = hashlib.sha256()
    h.update(path.read_bytes())
    return h.hexdigest()


def gate_bytes_unchanged() -> Check:
    digest = _sha256(GATE)
    if digest != GATE_SHA256:
        return fail("GATE-BYTES", digest, f"unchanged sha256 {GATE_SHA256}")
    return ok("GATE-BYTES", digest, f"sha256 {GATE_SHA256}")


# --- connectivity, walls, flow, seam ---------------------------------------

def grade_adjacent(median_mm: float, positive_fraction: float, minimum_mm: float | None = None) -> list[Check]:
    """Adjacent-layer envelope overlap. Not a physical bond.

    The minimum is reported and is not a floor. The coupon reaches about
    −3.77 mm in the interior; requiring a non-negative minimum would fail it.
    """
    checks = []
    if median_mm + 1e-12 >= ADJACENT_MEDIAN_MIN_MM:
        checks.append(ok(
            "GYROID-ADJACENT-MEDIAN",
            f"{median_mm:.6f} mm",
            f">= {ADJACENT_MEDIAN_MIN_MM:.3f} mm (coupon median 0.690 mm)",
        ))
    else:
        checks.append(fail(
            "GYROID-ADJACENT-MEDIAN",
            f"{median_mm:.6f} mm",
            f">= {ADJACENT_MEDIAN_MIN_MM:.3f} mm (coupon median 0.690 mm)",
        ))
    if positive_fraction + 1e-12 >= ADJACENT_FRACTION_MIN:
        checks.append(ok(
            "GYROID-ADJACENT-FRACTION",
            f"{positive_fraction:.6f}",
            f">= {ADJACENT_FRACTION_MIN:.3f} (coupon 0.967)",
        ))
    else:
        checks.append(fail(
            "GYROID-ADJACENT-FRACTION",
            f"{positive_fraction:.6f}",
            f">= {ADJACENT_FRACTION_MIN:.3f} (coupon 0.967)",
        ))
    if minimum_mm is not None:
        checks.append(ok(
            "GYROID-ADJACENT-MINIMUM-REPORTED",
            f"{minimum_mm:.6f} mm (not a floor)",
            "reported only; coupon interior minimum is about -3.77 mm",
        ))
    return checks


def grade_span(name: str, summary: dict | None, target: float, tol: float, empty: str) -> Check:
    """Pass only when every sample is inside target ± tol. Min and max decide that."""
    threshold = f"every value within {target:.3f} ± {tol:.3f} mm"
    if not summary or not summary.get("n"):
        return fail(name, empty, threshold)
    lo, hi = summary["min"], summary["max"]
    measured = f"n={summary['n']} min {lo:.5f} max {hi:.5f} mm"
    if abs(lo - target) > tol + 1e-9 or abs(hi - target) > tol + 1e-9:
        return fail(name, measured, threshold)
    return ok(name, measured, threshold)


def grade_flow(peak_mm3_s: float, where: str) -> list[Check]:
    checks = []
    ramp_ok = peak_mm3_s <= RAMP_FLOW_MAX + 1e-9
    abs_ok = peak_mm3_s <= ABS_FLOW_MAX + 1e-9
    measured = f"{peak_mm3_s:.6f} mm3/s at {where}"
    checks.append(
        ok("FLOW-RAMP", measured, f"<= {RAMP_FLOW_MAX:.2f} mm3/s")
        if ramp_ok else fail("FLOW-RAMP", measured, f"<= {RAMP_FLOW_MAX:.2f} mm3/s")
    )
    checks.append(
        ok("FLOW-ABS", measured, f"<= {ABS_FLOW_MAX:.2f} mm3/s")
        if abs_ok else fail("FLOW-ABS", measured, f"<= {ABS_FLOW_MAX:.2f} mm3/s")
    )
    return checks


def grade_unsupported_length(length_mm: float) -> list[Check]:
    measured = f"{length_mm:.4f} mm"
    threshold = f"<= {UNSUPPORTED_MAX_MM:.3f} mm (V3 benchmark 0.000 mm)"
    check = ok("UNSUPPORTED-RUN", measured, threshold) if length_mm <= UNSUPPORTED_MAX_MM + 1e-9 else fail(
        "UNSUPPORTED-RUN", measured, threshold
    )
    return [check]


def grade_width(min_width: float | None) -> Check:
    if min_width is None:
        return fail("BEAD-WIDTH", "no extrusions", "wide-bead rows require width >= 0.46 mm")
    if min_width + 1e-12 < G.H:
        return fail("BEAD-WIDTH", f"minimum {min_width:.5f} mm", ">= 0.46 mm for the wide formula")
    return ok("BEAD-WIDTH", f"minimum {min_width:.5f} mm", ">= 0.46 mm for the wide formula")


def grade_layer_z(z_values: list[float]) -> Check:
    bad = []
    for i, z in enumerate(z_values, start=1):
        expect = round(i * G.SQRT2 * G.H, 3)
        if abs(z - expect) > 0.001:
            bad.append((i, z, expect))
    if bad:
        i, z, expect = bad[0]
        return fail("LAYER-Z", f"layer {i} Z={z:.3f} mm ({len(bad)} bad)", f"Z = round(i·√2·0.46, 3); expected {expect:.3f}")
    return ok("LAYER-Z", f"{len(z_values)} layers", "Z = round(i·√2·0.46, 3)")


def grade_belt_y(y_mm: float) -> Check:
    if abs(y_mm - BELT_Y) > BELT_Y_TOL:
        return fail("BELT-Y", f"{y_mm:.5f} mm", f"{BELT_Y:.3f} ± {BELT_Y_TOL:.3f} mm")
    return ok("BELT-Y", f"{y_mm:.5f} mm", f"{BELT_Y:.3f} ± {BELT_Y_TOL:.3f} mm")


def grade_wall_speed(speed_mm_s: float) -> Check:
    allowed = (20.0, 35.0)
    if any(abs(speed_mm_s - a) < 0.05 for a in allowed):
        return ok("WALL-SPEED", f"{speed_mm_s:.3f} mm/s", "20 or 35 mm/s")
    return fail("WALL-SPEED", f"{speed_mm_s:.3f} mm/s", "20 or 35 mm/s")


def grade_efix_ratio(ratio: float) -> Check:
    if abs(ratio - 1.0) <= 0.001:
        return ok("EFIX-RATIO", f"{ratio:.6f}", "1 ± 0.001 (0.1%)")
    return fail("EFIX-RATIO", f"{ratio:.6f}", "1 ± 0.001 (0.1%)")


def grade_bond_claim(claims_physical_bond: bool) -> Check:
    if claims_physical_bond:
        return fail("BOND-CLAIM", "claimed a physical bond without a print", "envelope overlap is not a physical bond")
    return ok("BOND-CLAIM", "no physical-bond claim", "envelope overlap is not a physical bond")


# --- clearance --------------------------------------------------------------

def _extrudes(m) -> bool:
    return m.get("e") is not None and m["e"] > 0.01 and m.get("x0") is not None and m.get("width")


def _is_belt_bead(m) -> bool:
    if not _extrudes(m):
        return False
    if abs(m["y0"] - BELT_Y) > BELT_Y_TOL or abs(m["y1"] - BELT_Y) > BELT_Y_TOL:
        return False
    return abs(m["x1"] - m["x0"]) > 0.2 and abs(m["y1"] - m["y0"]) < 0.05


def _analytical_belt_contact(x0, y0, z0, x1, y1, z1, bead, extra: float) -> float:
    """Path length inside a belt-edge ribbon.

    The ribbon runs along X at the bead's Y and Z. Its half-width along the
    belt is (w/2)/√2, the same model that produces 0.648 mm versus 0.354 mm
    at w = 1.00. `extra` is additional reach (the 0.5 mm nozzle radius).
    Constant-Y moves use the closed form. Any other move is sampled.
    """
    if y0 is None or z0 is None:
        return 0.0
    half = (bead["w"] / 2.0) / G.SQRT2 + extra
    xlo = bead["x0"] - extra
    xhi = bead["x1"] + extra
    # A sample can land in the ribbon only if the move's own X and Y ranges
    # reach it. This drops no contact the sampler would have counted.
    if max(x0, x1) < xlo or min(x0, x1) > xhi:
        return 0.0
    y_reach = (extra * G.SQRT2 + 1e-4) if extra > 0 else 1e-4
    if max(y0, y1) < bead["y"] - y_reach or min(y0, y1) > bead["y"] + y_reach:
        return 0.0
    if abs(y0 - bead["y"]) > BELT_Y_TOL or abs(y1 - bead["y"]) > BELT_Y_TOL or abs(y1 - y0) > 1e-6:
        return _sample_belt_contact(x0, y0, z0, x1, y1, z1, bead, extra)
    dz = z1 - z0
    dx = x1 - x0
    bz = bead["z"]
    z_lo, z_hi = bz - half, bz + half
    if abs(dz) < 1e-12:
        if not (z_lo <= z0 <= z_hi):
            return 0.0
        return _x_overlap_length(x0, x1, xlo, xhi)
    t0 = (z_lo - z0) / dz
    t1 = (z_hi - z0) / dz
    ta, tb = (t0, t1) if t0 <= t1 else (t1, t0)
    xa, xb = _t_interval_for_x(x0, dx, xlo, xhi)
    lo = max(0.0, ta, xa)
    hi = min(1.0, tb, xb)
    if hi <= lo:
        return 0.0
    return (hi - lo) * math.hypot(dx, dz)


def _t_interval_for_x(x0: float, dx: float, xlo: float, xhi: float) -> tuple[float, float]:
    if abs(dx) < 1e-12:
        return (0.0, 1.0) if xlo - 1e-9 <= x0 <= xhi + 1e-9 else (1.0, 0.0)
    t0 = (xlo - x0) / dx
    t1 = (xhi - x0) / dx
    return (t0, t1) if t0 <= t1 else (t1, t0)


def _x_overlap_length(x0: float, x1: float, xlo: float, xhi: float) -> float:
    lo, hi = (x0, x1) if x0 <= x1 else (x1, x0)
    a, b = max(lo, xlo), min(hi, xhi)
    return max(0.0, b - a)


def _sample_belt_contact(x0, y0, z0, x1, y1, z1, bead, extra: float) -> float:
    dx, dy, dz = x1 - x0, y1 - y0, z1 - z0
    d_along = dz - dy / G.SQRT2
    d_height = dy / G.SQRT2
    length = math.hypot(dx, d_along, d_height)
    if length < 1e-9:
        return 0.0
    n = max(2, int(math.ceil(length / 0.01)))
    half = (bead["w"] / 2.0) / G.SQRT2 + extra
    hit = 0
    for i in range(n):
        t = (i + 0.5) / n
        x = x0 + t * dx
        y = y0 + t * dy
        z = z0 + t * dz
        along = (z - bead["z"]) - (y - bead["y"]) / G.SQRT2
        height = (y - bead["y"]) / G.SQRT2
        if bead["x0"] - extra <= x <= bead["x1"] + extra and abs(along) <= half and abs(height) <= max(extra, 1e-6):
            hit += 1
    return hit * (length / n)


def _moved(m) -> bool:
    if m.get("x0") is None:
        return False
    return (
        abs(m["x1"] - m["x0"]) > 1e-6
        or abs(m["y1"] - m["y0"]) > 1e-6
        or (m["z0"] is not None and abs(m["z1"] - m["z0"]) > 1e-6)
    )


def _interior_contact(m, beads, trim: float = 0.15, step: float = 0.05) -> float:
    """Length of a same-layer travel whose center is inside a bead envelope.

    0.15 mm is trimmed from each end so leaving the bead just extruded, or
    arriving at the next one, is not scored as a crossing.
    """
    a = (m["x0"], m["y0"])
    b = (m["x1"], m["y1"])
    length = math.hypot(b[0] - a[0], b[1] - a[1])
    if length < 0.2 or not beads:
        return 0.0
    n = max(1, int(math.ceil(length / step)))
    hit_len = 0.0
    dt = length / n
    for i in range(n):
        dist_along = (i + 0.5) * dt
        if dist_along < trim or length - dist_along < trim:
            continue
        t = (i + 0.5) / n
        px = a[0] + t * (b[0] - a[0])
        py = a[1] + t * (b[1] - a[1])
        for c, d, w in beads:
            if max(px, c[0], d[0]) - min(px, c[0], d[0]) > (w / 2) + abs(d[0] - c[0]) + 1:
                continue
            if G.seg_dist((px, py), (px, py), c, d) <= w / 2.0 + 1e-9:
                hit_len += dt
                break
    return hit_len


def clearance_report(parsed) -> dict:
    """Swept clearance of every non-extruding move.

    Fails when the nozzle center stays inside a previously deposited belt-edge
    bead for more than 0.05 mm, when the 0.5 mm nozzle disk does so during a
    layer change or its return to the seam, or when a same-layer travel's
    center stays inside a bead it has already deposited. R3 is not consulted.
    """
    belt = []
    advances = []
    returns = []
    same_fail = []
    max_center = 0.0
    max_nozzle = 0.0
    max_same = 0.0
    longest_same = None
    belt_retrace_n = 0
    belt_retrace_max = 0.0
    belt_retrace_line = None
    pending_return = False
    width = 1.0
    delta_bad = []
    for layer in parsed["layers"]:
        same = []
        for m in layer["moves"]:
            if m.get("width"):
                width = m["width"]
            extrude = _extrudes(m)
            z_change = (
                not extrude
                and m.get("x0") is not None
                and m.get("z0") is not None
                and abs(m["z1"] - m["z0"]) > 1e-6
            )
            travelish = (not extrude) and _moved(m)
            if travelish:
                center = 0.0
                nozzle = 0.0
                use_nozzle = z_change or pending_return
                for bead in belt:
                    center = max(center, _analytical_belt_contact(
                        m["x0"], m["y0"], m["z0"], m["x1"], m["y1"], m["z1"], bead, 0.0
                    ))
                    if use_nozzle:
                        nozzle = max(nozzle, _analytical_belt_contact(
                            m["x0"], m["y0"], m["z0"], m["x1"], m["y1"], m["z1"], bead, G.NOZZLE_R
                        ))
                same_len = 0.0 if z_change else _interior_contact(m, same)
                max_center = max(max_center, center)
                max_nozzle = max(max_nozzle, nozzle)
                if same_len > max_same:
                    max_same = same_len
                    longest_same = {"line": m["line"], "inside_mm": same_len, "layer": layer["index"], "feature_nearby": None}
                if not z_change and center > CONTACT_MAX_MM:
                    belt_retrace_n += 1
                    if center > belt_retrace_max:
                        belt_retrace_max = center
                        belt_retrace_line = m["line"]
                if z_change:
                    dx = m["x1"] - m["x0"]
                    dy = m["y1"] - m["y0"]
                    short = width - max(abs(dx), abs(dy))
                    if short > 0.001:
                        delta_bad.append({"line": m["line"], "shortfall_mm": short, "dx": dx, "dy": dy, "w": width})
                    advances.append({
                        "line": m["line"],
                        "center_mm": center,
                        "nozzle_mm": nozzle,
                        "return_center_mm": 0.0,
                        "return_nozzle_mm": 0.0,
                        "dx": dx,
                        "dy": dy,
                        "dz": m["z1"] - m["z0"],
                        "y0": m["y0"],
                        "y1": m["y1"],
                        "has_x": "X" in m["has"],
                        "n_belt_beads": len(belt),
                    })
                    pending_return = True
                else:
                    if pending_return:
                        returns.append({"line": m["line"], "center_mm": center, "nozzle_mm": nozzle})
                        if advances:
                            advances[-1]["return_center_mm"] = max(advances[-1]["return_center_mm"], center)
                            advances[-1]["return_nozzle_mm"] = max(advances[-1]["return_nozzle_mm"], nozzle)
                    if same_len > CONTACT_MAX_MM:
                        same_fail.append({"line": m["line"], "inside_mm": same_len, "layer": layer["index"]})
            if extrude:
                pending_return = False
                if _is_belt_bead(m):
                    belt.append({
                        "x0": min(m["x0"], m["x1"]),
                        "x1": max(m["x0"], m["x1"]),
                        "y": m["y0"],
                        "z": m["z0"] if m["z0"] is not None else m["z1"],
                        "w": m["width"],
                    })
                elif m.get("feature") != "Custom":
                    same.append(((m["x0"], m["y0"]), (m["x1"], m["y1"]), m["width"]))
            elif z_change:
                pending_return = True
        # a layer that ends still "pending" does not carry into the next layer's first extrusion
    centers = [a["center_mm"] for a in advances if a["center_mm"] > 1e-6]
    nozzles = [a["nozzle_mm"] for a in advances if a["nozzle_mm"] > 1e-6]
    center_fail = [a for a in advances if a["center_mm"] > CONTACT_MAX_MM]
    nozzle_fail = [a for a in advances if a["nozzle_mm"] > CONTACT_MAX_MM]
    beaded = [a for a in advances if a["n_belt_beads"] > 0]
    beaded_clear = [
        a for a in beaded
        if a["center_mm"] <= CONTACT_MAX_MM
        and a["nozzle_mm"] <= CONTACT_MAX_MM
        and a["return_center_mm"] <= CONTACT_MAX_MM
        and a["return_nozzle_mm"] <= CONTACT_MAX_MM
    ]
    status = "FAIL" if center_fail or nozzle_fail or same_fail or delta_bad or belt_retrace_n else "PASS"
    return {
        "status": status,
        "threshold_mm": CONTACT_MAX_MM,
        "n_advances": len(advances),
        "n_center_fail": len(center_fail),
        "n_nozzle_fail": len(nozzle_fail),
        "n_beaded": len(beaded),
        "n_beaded_clear": len(beaded_clear),
        "n_with_x": sum(1 for a in advances if a["has_x"]),
        "beaded_return_nozzle_max_mm": max((a["return_nozzle_mm"] for a in beaded), default=0.0),
        "beaded_return_nozzle_min_mm": min((a["return_nozzle_mm"] for a in beaded), default=0.0),
        "beaded_nozzle_max_mm": max((a["nozzle_mm"] for a in beaded), default=0.0),
        "beaded_center_max_mm": max((a["center_mm"] for a in beaded), default=0.0),
        "n_same_layer_fail": len(same_fail),
        "n_delta_fail": len(delta_bad),
        "n_return_nozzle_fail": sum(1 for r in returns if r["nozzle_mm"] > CONTACT_MAX_MM),
        "return_nozzle_max_mm": max((r["nozzle_mm"] for r in returns), default=0.0),
        "return_center_max_mm": max((r["center_mm"] for r in returns), default=0.0),
        "returns_head": returns[:3],
        "center_min_mm": min(centers) if centers else 0.0,
        "center_max_mm": max(centers) if centers else 0.0,
        "nozzle_max_mm": max(nozzles) if nozzles else 0.0,
        "same_layer_max_mm": max_same,
        "same_layer_longest": longest_same,
        "belt_retrace_n": belt_retrace_n,
        "belt_retrace_max_mm": belt_retrace_max,
        "belt_retrace_line": belt_retrace_line,
        "max_center_mm": max_center,
        "advances": advances,
        "advances_head": advances[:3],
        "same_layer_head": same_fail[:3],
        "delta_head": delta_bad[:3],
        "r3_not_used": True,
    }


def grade_clearance(parsed, report: dict | None = None) -> list[Check]:
    report = clearance_report(parsed) if report is None else report
    checks = []
    center = report["center_max_mm"]
    measured = (
        f"center {report['center_min_mm']:.4f}–{report['center_max_mm']:.4f} mm "
        f"on {report['n_center_fail']}/{report['n_advances']} advances; "
        f"nozzle-disk max {report['nozzle_max_mm']:.4f} mm "
        f"({report['n_nozzle_fail']} advances); "
        f"same-layer interior max {report['same_layer_max_mm']:.4f} mm "
        f"({report['n_same_layer_fail']} travels); "
        f"belt retrace max {report['belt_retrace_max_mm']:.4f} mm "
        f"({report['belt_retrace_n']} travels)"
    )
    threshold = (
        f"center-inside and nozzle-disk path <= {CONTACT_MAX_MM:.3f} mm; "
        "R3 pass is not a clearance pass"
    )
    swept_bad = bool(
        report["n_center_fail"] or report["n_nozzle_fail"] or report["n_same_layer_fail"] or report["belt_retrace_n"]
    )
    checks.append(fail("CLEARANCE-SWEPT", measured, threshold) if report["status"] == "FAIL" and swept_bad else ok(
        "CLEARANCE-SWEPT", measured, threshold
    ))
    # A file can fail the swept test and still need the delta row visible.
    if report["n_delta_fail"]:
        worst = max(report["delta_head"], key=lambda d: d["shortfall_mm"])
        checks.append(fail(
            "CLEARANCE-DELTA",
            f"{report['n_delta_fail']} Z moves short of the local width; worst shortfall {worst['shortfall_mm']:.4f} mm",
            "a Z move must change X or Y by the local width, within 0.001 mm",
        ))
    elif report["n_advances"]:
        checks.append(ok(
            "CLEARANCE-DELTA",
            f"{report['n_advances']} Z moves reach the local width",
            "a Z move must change X or Y by the local width, within 0.001 mm",
        ))
    else:
        checks.append(fail("CLEARANCE-DELTA", "no Z advance to measure", "a Z move must be a real clearing motion"))
    # If swept failed only because of delta, status already handled. If center
    # passed and delta failed, CLEARANCE-SWEPT above may have said PASS while
    # delta says FAIL. That is the zero-delta case when there is no bead yet.
    if report["status"] == "FAIL" and checks[0].status == "PASS":
        checks[0] = fail("CLEARANCE-SWEPT", measured, threshold)
    return checks


# --- surface ----------------------------------------------------------------

def _outer_walls(layer) -> list[dict]:
    walls = []
    for m in layer["moves"]:
        if m.get("feature") == "Outer wall" and _extrudes(m):
            walls.append(m)
    return walls


def _band(y: float, top_y: float) -> str:
    if y < 0.25:
        return "belt"
    if top_y > 0.25 and y >= top_y - 0.15:
        return "top"
    return "side"


def _travel_hits(m, walls) -> list[str]:
    if not walls or m.get("x0") is None:
        return []
    a = (m["x0"], m["y0"])
    b = (m["x1"], m["y1"])
    if abs(a[0] - b[0]) + abs(a[1] - b[1]) < 1e-6:
        return []
    top_y = max(max(w["y0"], w["y1"]) for w in walls)
    length = math.hypot(b[0] - a[0], b[1] - a[1])
    hits = []
    if length > 0.3:
        ux, uy = (b[0] - a[0]) / length, (b[1] - a[1]) / length
        a_trim = (a[0] + 0.15 * ux, a[1] + 0.15 * uy)
        b_trim = (b[0] - 0.15 * ux, b[1] - 0.15 * uy)
    else:
        a_trim, b_trim = a, b
    for w in walls:
        c, d = (w["x0"], w["y0"]), (w["x1"], w["y1"])
        proper = G.seg_intersect(a, b, c, d)
        limit = G.NOZZLE_R + (w.get("width") or 1.0) / 2.0
        swept = G.seg_dist(a_trim, b_trim, c, d) < limit
        if proper or swept:
            y = (c[1] + d[1]) / 2.0
            hits.append(_band(y, top_y))
    return hits


def _closest_band(m, walls) -> str | None:
    if not walls or m.get("x0") is None:
        return None
    a = (m["x0"], m["y0"])
    b = (m["x1"], m["y1"])
    top_y = max(max(w["y0"], w["y1"]) for w in walls)
    best = None
    for w in walls:
        c, d = (w["x0"], w["y0"]), (w["x1"], w["y1"])
        dist = G.seg_dist(a, b, c, d)
        if best is None or dist < best[0]:
            best = (dist, _band((c[1] + d[1]) / 2.0, top_y))
    if best is None:
        return None
    limit = G.NOZZLE_R + 0.5
    return best[1] if best[0] < limit else None


def surface_report(parsed) -> dict:
    """Every intersection with the intended outline, ignoring draw order."""
    bad = []
    closest_would_miss = []
    order_would_miss = []
    bands = {"belt": 0, "top": 0, "side": 0}
    for layer in parsed["layers"]:
        walls = _outer_walls(layer)
        deposited = []
        for m in layer["moves"]:
            extrude = _extrudes(m)
            travel = (not extrude) and m.get("x0") is not None and (
                "X" in m["has"] or "Y" in m["has"]
            ) and abs(m["x1"] - m["x0"]) + abs(m["y1"] - m["y0"]) > 1e-6
            if travel:
                hits = _travel_hits(m, walls)
                for band in hits:
                    bands[band] = bands.get(band, 0) + 1
                if "top" in hits or "side" in hits:
                    bad.append({
                        "layer": layer["index"],
                        "line": m["line"],
                        "hits": sorted(set(hits)),
                        "closest_only": _closest_band(m, walls),
                    })
                    if _closest_band(m, walls) == "belt":
                        closest_would_miss.append(m["line"])
                # Deposition order: walls not yet drawn are invisible.
                order_hits = _travel_hits(m, [w for w in deposited if w.get("feature") == "Outer wall"])
                if ("top" in hits or "side" in hits) and "top" not in order_hits and "side" not in order_hits:
                    order_would_miss.append(m["line"])
            if extrude:
                deposited.append(m)
    return {
        "bands": bands,
        "n_bad": len(bad),
        "bad": bad,
        "bad_head": bad[:6],
        "n_closest_band_would_call_belt": len(closest_would_miss),
        "n_deposition_order_would_clear": len(order_would_miss),
        "closest_band_would_call_belt": closest_would_miss[:6],
        "deposition_order_would_clear": order_would_miss[:6],
    }


def grade_surface(parsed) -> list[Check]:
    report = surface_report(parsed)
    top = report["bands"].get("top", 0)
    side = report["bands"].get("side", 0)
    measured = (
        f"top hits {top}, side hits {side}, belt hits {report['bands'].get('belt', 0)}; "
        f"closest-band would hide {report['n_closest_band_would_call_belt']}; "
        f"draw-order would hide {report['n_deposition_order_would_clear']}"
    )
    threshold = "top hits = 0 and side hits = 0, using the intended outline and every intersection"
    check = ok("SURFACE-TOP-SIDE", measured, threshold) if top == 0 and side == 0 else fail(
        "SURFACE-TOP-SIDE", measured, threshold
    )
    return [check]


def grade_seam(parsed) -> list[Check]:
    bad = []
    n = 0
    for layer in parsed["layers"]:
        outer = [m for m in layer["moves"] if m.get("feature") == "Outer wall" and _extrudes(m)]
        if not outer:
            continue
        n += 1
        start = (outer[0]["x0"], outer[0]["y0"])
        end = (outer[-1]["x1"], outer[-1]["y1"])
        top = max([m["y0"] for m in outer] + [m["y1"] for m in outer])
        on_belt = (
            abs(start[0] - SEAM_X) <= 0.02 and abs(start[1] - BELT_Y) <= 0.02
            and abs(end[0] - SEAM_X) <= 0.02 and abs(end[1] - BELT_Y) <= 0.02
        )
        # Layer 1 is a single belt-edge bead. Its top and its belt edge are the same line.
        belt_only_layer = top < 0.25
        on_top = (not belt_only_layer) and abs(start[1] - top) <= 0.05
        if on_top or not (on_belt or belt_only_layer):
            bad.append({"layer": layer["index"], "start": start, "top": top})
    measured = f"{n} outer loops, {len(bad)} off the belt seam"
    threshold = "seam on the belt face (140, 0.090); not on a distinct top or side"
    return [fail("SEAM", measured, threshold) if bad else ok("SEAM", measured, threshold)]


# --- unsupported extrusion --------------------------------------------------

def unsupported_report(parsed) -> dict:
    """Maximum continuous unsupported extrusion on one file.

    A segment rests on earlier material when its bead envelope overlaps a bead
    deposited before this continuous extrusion, or when the envelope reaches
    the belt plane (min Y − width/2 <= 0.02 mm). Segments of the current
    extrusion do not count as support for each other: they are the run.
    A run is consecutive extrusions joined within 0.05 mm with no travel
    between them. The length is the sum of those segment lengths.

    This is envelope overlap. It is not a physical bond.
    """
    cell = 2.0

    def put(grid, seg):
        a, b, w = seg
        x0, x1 = sorted((a[0], b[0]))
        y0, y1 = sorted((a[1], b[1]))
        for ix in range(int((x0 - 1.2) // cell), int((x1 + 1.2) // cell) + 1):
            for iy in range(int((y0 - 1.2) // cell), int((y1 + 1.2) // cell) + 1):
                grid[(ix, iy)].append(seg)

    def best_overlap(grid, a, b, w):
        if min(a[1], b[1]) - w / 2.0 <= 0.02:
            return 1e9
        x0, x1 = sorted((a[0], b[0]))
        y0, y1 = sorted((a[1], b[1]))
        rad = w / 2.0 + 1.2
        seen = set()
        best = -1e9
        found = False
        for ix in range(int((x0 - rad) // cell), int((x1 + rad) // cell) + 1):
            for iy in range(int((y0 - rad) // cell), int((y1 + rad) // cell) + 1):
                for seg in grid.get((ix, iy), ()):
                    ident = id(seg)
                    if ident in seen:
                        continue
                    seen.add(ident)
                    c, d, wc = seg
                    if max(a[0], b[0]) < min(c[0], d[0]) - (w + wc) / 2.0:
                        continue
                    if max(c[0], d[0]) < min(a[0], b[0]) - (w + wc) / 2.0:
                        continue
                    if max(a[1], b[1]) < min(c[1], d[1]) - (w + wc) / 2.0:
                        continue
                    if max(c[1], d[1]) < min(a[1], b[1]) - (w + wc) / 2.0:
                        continue
                    ov = (w + wc) / 2.0 - G.seg_dist(a, b, c, d)
                    found = True
                    if ov > best:
                        best = ov
        return best if found else -1e9

    from collections import defaultdict
    prev = defaultdict(list)
    max_run = 0.0
    max_meta = None
    min_ov = 1e9
    min_meta = None
    n = 0
    run = 0.0
    run_n = 0
    run_start = None
    for layer in parsed["layers"]:
        same = defaultdict(list)
        path = []
        last = None
        for m in layer["moves"]:
            extrude = _extrudes(m) and abs(m["x1"] - m["x0"]) + abs(m["y1"] - m["y0"]) > 1e-6
            moved = m.get("x0") is not None and abs(m["x1"] - m["x0"]) + abs(m["y1"] - m["y0"]) > 1e-6
            if not extrude and moved:
                if run > max_run:
                    max_run = run
                    max_meta = {"length_mm": run, "segments": run_n, "start": run_start}
                run = 0.0
                run_n = 0
                run_start = None
                for seg in path:
                    put(same, seg)
                path = []
                last = None
                continue
            if not extrude:
                continue
            a = (m["x0"], m["y0"])
            b = (m["x1"], m["y1"])
            w = m["width"]
            length = math.hypot(b[0] - a[0], b[1] - a[1])
            connected = last is not None and min(
                math.hypot(last[0] - a[0], last[1] - a[1]),
                math.hypot(last[0] - b[0], last[1] - b[1]),
            ) <= 0.05
            if run > 0 and not connected:
                if run > max_run:
                    max_run = run
                    max_meta = {"length_mm": run, "segments": run_n, "start": run_start}
                run = 0.0
                run_n = 0
                run_start = None
            ov = max(best_overlap(prev, a, b, w), best_overlap(same, a, b, w))
            n += 1
            if ov < min_ov:
                min_ov = ov
                min_meta = {"line": m["line"], "layer": layer["index"], "feature": m.get("feature"), "overlap_mm": ov}
            if ov > 0.0:
                if run > max_run:
                    max_run = run
                    max_meta = {"length_mm": run, "segments": run_n, "start": run_start}
                run = 0.0
                run_n = 0
                run_start = None
            else:
                if run == 0.0:
                    run_start = {"line": m["line"], "layer": layer["index"], "feature": m.get("feature")}
                run += length
                run_n += 1
            path.append((a, b, w))
            last = b
        if run > max_run:
            max_run = run
            max_meta = {"length_mm": run, "segments": run_n, "start": run_start}
        run = 0.0
        for seg in path:
            put(prev, seg)
        for bucket in same.values():
            for seg in bucket:
                put(prev, seg)
    return {
        "max_run_mm": max_run,
        "max_run": max_meta,
        "min_support_overlap_mm": None if min_ov > 1e8 else min_ov,
        "min_support": min_meta,
        "n_extrusions": n,
    }


# --- fail-closed gate interpretation ----------------------------------------

def interpret_gate_output(exit_code: int, output: str) -> Check:
    """The production CLI's exit code is not the grader's result.

    Exit 0 together with SLICER-SKIP is a FAIL. A report that never names an
    R rule is a FAIL. An exception text is a FAIL.
    """
    text = output or ""
    skipped = "SLICER-SKIP" in text
    rules_called = any(token in text for token in ("R1-", "R3-", "R7-", "R11-", "[R1", "[R3", "[R7"))
    measured = f"exit {exit_code}; SLICER-SKIP={skipped}; rules_called={rules_called}"
    threshold = "R rules must have been called; SLICER-SKIP is a fail even when exit code is 0"
    if skipped or not rules_called:
        return fail("CLI-RULES", measured, threshold)
    if exit_code != 0:
        return fail("CLI-RULES", measured, threshold)
    return ok("CLI-RULES", measured, threshold)


def grade_reported_pass(text: str) -> Check:
    """A harness that prints PASS does not pass if it skipped the rules."""
    return interpret_gate_output(0, text)


def run_production_cli(gcode: Path) -> dict:
    """Run the production gate the way a user would. Never pass --upload."""
    _refuse_engine(gcode)
    proc = subprocess.run(
        [sys.executable, str(GATE), str(gcode)],
        cwd=str(REPO),
        capture_output=True,
        text=True,
        timeout=120,
    )
    output = (proc.stdout or "") + (proc.stderr or "")
    return {"exit_code": proc.returncode, "output": output, "check": interpret_gate_output(proc.returncode, output)}


def load_gate_readonly():
    return _load("belt_gcode_gate_readonly", GATE)


def forced_rule_report(text: str) -> dict:
    """Call the gate's rule functions. Skip is recorded, not treated as a pass."""
    gate = load_gate_readonly()
    detected = gate.GcodeValidator("<memory>", text=text)
    detected_name = detected.slicer
    if detected_name != "orcaslicer":
        skipped = fail(
            "SLICER-HEADER",
            f"detected {detected_name}",
            "header must be a recognized Orca/OrcaBelt file; unknown is a fail",
        )
    else:
        skipped = ok("SLICER-HEADER", f"detected {detected_name}", "recognized Orca/OrcaBelt header")
    forced = gate.GcodeValidator("<memory>", text=text)
    forced.slicer = "orcaslicer"
    fails, warns = forced.validate()
    return {
        "header": skipped,
        "fail_rules": [r for _s, r, _m in fails],
        "warn_rules": [r for _s, r, _m in warns],
        "rules_called": True,
    }


# --- insole, separate from the ramp ----------------------------------------

def grade_insole(gcode: Path | None = None, stl: Path | None = None) -> list[Check]:
    """Full-insole table. A ramp result is not an insole result.

    Without both inputs this fails closed. The remaining insole rows are not
    implemented in this pass, so a call that has inputs still does not pass.
    """
    if gcode is None or stl is None:
        return [fail(
            "INSOLE-INPUTS",
            "gcode or stl missing",
            "both inputs required; a ramp pass does not pass an insole",
        )]
    _refuse_engine(gcode)
    _refuse_engine(stl)
    if not Path(gcode).is_file() or not Path(stl).is_file():
        return [fail("INSOLE-INPUTS", "file missing", "both inputs must exist; missing is a fail")]
    digest = _sha256(Path(stl))
    ident = ok("INSOLE-STL", digest, INSOLE_STL_SHA256) if digest == INSOLE_STL_SHA256 else fail(
        "INSOLE-STL", digest, INSOLE_STL_SHA256
    )
    rest = fail(
        "INSOLE-ROWS",
        "not implemented this pass",
        "unimplemented insole rows fail closed; they are not a pass",
    )
    return [ident, rest]


# --- file entry -------------------------------------------------------------

def grade_ramp_path(path: Path, *, compute_unsupported: bool = False) -> dict:
    """Grade one ramp G-code file. Exceptions and missing files are FAILs."""
    try:
        _refuse_engine(path)
        if not Path(path).is_file():
            return {"overall": "FAIL", "checks": [fail("FILE-MISSING", str(path), "file must exist")]}
        text = Path(path).read_text(encoding="utf-8", errors="replace")
        parsed = G.parse_ramp(Path(path))
        rules = forced_rule_report(text)
        checks: list[Check] = [rules["header"]]
        clear = clearance_report(parsed)
        checks.extend(grade_clearance(parsed, clear))
        checks.extend(grade_surface(parsed))
        checks.extend(grade_seam(parsed))
        walls = G.wall_overlap(parsed)
        checks.append(grade_span("WALL-OVERLAP", walls.get("overlap"), WALL_OVERLAP_MM, WALL_OVERLAP_TOL_MM, "no wall pairs"))
        gyro = G.gyroid_metrics(parsed)
        checks.append(grade_span("GYROID-ANCHOR", gyro.get("chain_overlap"), ANCHOR_MM, ANCHOR_TOL_MM, "no gyroid chains"))
        if gyro.get("adjacent_n"):
            checks.extend(grade_adjacent(
                gyro["adjacent_overlap"]["p50"],
                gyro["adjacent_positive_fraction"],
                gyro.get("adjacent_min"),
            ))
        else:
            checks.append(fail("GYROID-ADJACENT-MEDIAN", "no adjacent samples", f">= {ADJACENT_MEDIAN_MIN_MM:.3f} mm"))
            checks.append(fail("GYROID-ADJACENT-FRACTION", "no adjacent samples", f">= {ADJACENT_FRACTION_MIN:.3f}"))
        flows = G.flow_and_efix(parsed)
        if flows.get("peak"):
            peak = flows["peak"]
            where = f"layer {peak.get('layer')} {peak.get('feature')}"
            checks.extend(grade_flow(peak["q"], where))
        else:
            checks.extend(grade_flow(float("inf"), "no extrusion"))
        widths = _widths(parsed)
        if widths:
            checks.append(grade_width(min(widths)))
        if compute_unsupported:
            uns = unsupported_report(parsed)
            checks.extend(grade_unsupported_length(uns["max_run_mm"]))
            unsupported = uns
        else:
            unsupported = None
        return {
            "overall": overall(checks),
            "checks": checks,
            "rules": {"fail": rules["fail_rules"], "warn": rules["warn_rules"]},
            "clearance": clear,
            "surface": surface_report(parsed),
            "unsupported": unsupported,
            "gyroid": {
                "n_chains": gyro.get("n_chains"),
                "adjacent_n": gyro.get("adjacent_n"),
                "adjacent_median": (gyro.get("adjacent_overlap") or {}).get("p50"),
                "adjacent_fraction": gyro.get("adjacent_positive_fraction"),
                "adjacent_min": gyro.get("adjacent_min"),
            },
        }
    except Exception as exc:
        return {
            "overall": "FAIL",
            "checks": [fail("EXCEPTION", f"{type(exc).__name__}: {exc}", "exceptions are failures")],
            "trace": traceback.format_exc(limit=4),
        }


def _has_values(summary) -> bool:
    return isinstance(summary, dict) and bool(summary.get("values"))


def _overlap_values(parsed) -> list[float]:
    """wall_overlap stores a summary. Recompute the pair list if needed."""
    vals = []
    from collections import defaultdict
    for layer in parsed["layers"]:
        grouped = {"X": defaultdict(list), "Y": defaultdict(list)}
        for m in layer["moves"]:
            if m.get("feature") not in ("Outer wall", "Inner wall", "Gap infill"):
                continue
            if not _extrudes(m):
                continue
            dx = abs(m["x1"] - m["x0"])
            dy = abs(m["y1"] - m["y0"])
            if dx > 5 and dy < 0.05:
                grouped["Y"][round(m["y0"], 3)].append(m["width"])
            elif dy > 0.2 and dx < 0.05:
                grouped["X"][round(m["x0"], 3)].append(m["width"])
        for groups in grouped.values():
            pos = sorted(groups)
            for p0, p1 in zip(pos, pos[1:]):
                gap = p1 - p0
                if gap < 1e-6 or gap >= 1.2:
                    continue
                w0 = sum(groups[p0]) / len(groups[p0])
                w1 = sum(groups[p1]) / len(groups[p1])
                vals.append((w0 + w1) / 2.0 - gap)
    return vals


def _widths(parsed) -> list[float]:
    out = []
    for layer in parsed["layers"]:
        for m in layer["moves"]:
            if _extrudes(m):
                out.append(m["width"])
    return out


def summarize(result: dict) -> list[dict]:
    return [c.as_dict() if isinstance(c, Check) else c for c in result.get("checks", [])]


def dumps_checks(checks: list[Check]) -> str:
    lines = []
    for c in checks:
        lines.append(f"{c.status:4}  {c.name:32}  {c.measured}  |  {c.threshold}")
    return "\n".join(lines)


if __name__ == "__main__":
    self_check()
    print("self_check ok")
    print(dumps_checks([gate_bytes_unchanged()]))
