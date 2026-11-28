#!/usr/bin/env python3
"""Geometric feasibility of an additive bead in the two side tunnels.

Reads the emitted ApexCore G-code. Does not slice, and does not write G-code.
The pre-efix numbers are the belt E correction inverted in memory. They are
not a saved slicer stage.
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "scripts" / "g2b_heelmod"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from postprocess_g2b import (  # noqa: E402
    FOREFOOT_LAYER_H,
    _BAND_LAST,
    _ff_e_for_width,
    _ff_flow,
    _ff_width,
    _parse_moves,
)
from measure_feasibility import BIN_MM, classify_columns, strip_band_insertions  # noqa: E402
from measure_channel_cause import group, hollow_components, point_seg, undo_efix  # noqa: E402

OVERLAP_MM = 0.15  # locked infill_wall_overlap, 15% of the 1.00 mm line
NOZZLE_MM = 1.00
MIN_BEAD_MM = 0.50  # locked min_bead_width, 50% of the nozzle
FLOW_CAP = 16.80  # existing forefoot bead cap, under the 17.1 frozen gate
GAP_FEED = 1560.0  # locked gap_infill_speed 26 mm/s
TRAVEL_FEED = 12720.0
CENTER_X = 140.0


def apply_efix(segs, area):
    """The production belt correction: E *= hypot(dx,dy) / sqrt(dx^2+2 dy^2)."""
    out = []
    for seg in segs:
        dx = seg["x1"] - seg["x0"]
        dy = seg["y1"] - seg["y0"]
        hyp = math.hypot(dx, dy)
        den = math.sqrt(dx * dx + 2.0 * dy * dy)
        copy = dict(seg)
        if hyp > 1e-9 and den > 0:
            copy["e"] = seg["e"] * hyp / den
            copy["w"] = _ff_width(copy["e"], seg["L"], area)
        out.append(copy)
    return out


def ymid(col: dict) -> float:
    return 0.5 * (col["phigh"] + col["dlow"])


def exterior_limit(col: dict) -> float:
    y = ymid(col)
    return 2.0 * min(y - col["plow"], col["dhigh"] - y)


def closest(segs, x: float, y: float, type_name: str):
    best = None
    for seg in segs:
        if seg["type"] != type_name:
            continue
        dx = seg["x1"] - seg["x0"]
        dy = seg["y1"] - seg["y0"]
        length2 = dx * dx + dy * dy
        if length2 < 1e-12:
            qx, qy = seg["x0"], seg["y0"]
        else:
            t = ((x - seg["x0"]) * dx + (y - seg["y0"]) * dy) / length2
            t = min(1.0, max(0.0, t))
            qx = seg["x0"] + t * dx
            qy = seg["y0"] + t * dy
        dist = math.hypot(x - qx, y - qy)
        if best is None or dist < best[0]:
            best = (dist, qx, qy, seg)
    return best


def feed_for(width: float) -> tuple[float, float]:
    """Feed that stays at the gap speed unless that would pass the flow cap."""
    flow = _ff_flow(width, GAP_FEED)
    if flow <= FLOW_CAP:
        return GAP_FEED, flow
    corner = FOREFOOT_LAYER_H * (1.0 - math.pi / 4.0)
    span = (width - corner) * FOREFOOT_LAYER_H
    feed = FLOW_CAP / span * 60.0 if span > 1e-9 else GAP_FEED
    return feed, _ff_flow(width, feed)


def analyze_run(cols: list[dict], segs: list[dict], area: float) -> dict:
    cols = sorted(cols, key=lambda col: col["x"])
    points = [(col["x"], ymid(col)) for col in cols]
    inboard = 1.0 if points[len(points) // 2][0] < CENTER_X else -1.0
    x_in, y_in = points[-1] if inboard > 0 else points[0]
    x_out, y_out = points[0] if inboard > 0 else points[-1]
    inner = closest(segs, x_in, y_in, "Inner wall")
    outer = closest(segs, x_out, y_out, "Outer wall")

    def extension(hit, x: float, y: float) -> float:
        if hit is None:
            return None
        dist, _qx, _qy, seg = hit
        edge = dist - 0.5 * seg["w"]
        return max(0.0, edge + OVERLAP_MM)

    extend_in = extension(inner, x_in, y_in)
    extend_out = extension(outer, x_out, y_out)
    # Direction change along the sampled medial axis, degrees.
    turns = []
    prev = None
    for a, b in zip(points, points[1:]):
        vx, vy = b[0] - a[0], b[1] - a[1]
        norm = math.hypot(vx, vy)
        if norm < 1e-9 or prev is None:
            prev = (vx, vy) if norm >= 1e-9 else prev
            continue
        dot = prev[0] * vx + prev[1] * vy
        denom = math.hypot(*prev) * norm
        if denom > 0:
            turns.append(math.degrees(math.acos(min(1.0, max(-1.0, dot / denom)))))
        prev = (vx, vy)
    # One width for the whole run: the largest perpendicular width that stays
    # inside the exterior on every sample. A steeper step covers more Y, so
    # the exterior limit shrinks by cos(theta).
    limits = []
    bond_needs = []
    for index, col in enumerate(cols):
        if index == 0:
            theta = 0.0
        else:
            vx = points[index][0] - points[index - 1][0]
            vy = points[index][1] - points[index - 1][1]
            theta = math.atan2(abs(vy), abs(vx))
        cosine = max(0.05, math.cos(theta))
        limits.append(exterior_limit(col) * cosine)
        bond_needs.append((col["air"] + 2.0 * OVERLAP_MM) * cosine)
    width = min(limits) if limits else 0.0
    y_bonded = 0
    locally = 0
    nominal = 0
    for need, limit, col in zip(bond_needs, limits, cols):
        if need <= limit + 1e-6 and limit + 1e-9 >= MIN_BEAD_MM:
            locally += 1
        # A locked 1.00 mm bead overlaps both skins only when the air is under
        # 0.70 mm. The hollow test already requires air over 1 mm, so this is
        # expected to be zero. It is the fit-versus-bond distinction.
        if NOZZLE_MM + 1e-9 >= col["air"] + 2.0 * OVERLAP_MM and NOZZLE_MM <= exterior_limit(col) + 1e-6:
            nominal += 1
    if width + 1e-9 >= MIN_BEAD_MM:
        y_bonded = sum(1 for need in bond_needs if need <= width + 1e-6)
    length = 0.0
    for a, b in zip(points, points[1:]):
        length += math.hypot(b[0] - a[0], b[1] - a[1])
    if extend_in is not None:
        length += extend_in
    if extend_out is not None:
        length += extend_out
    x_bonded = (
        inner is not None
        and outer is not None
        and extend_in is not None
        and extend_out is not None
        and width + 1e-9 >= MIN_BEAD_MM
    )
    feed, flow = feed_for(width) if width >= MIN_BEAD_MM else (0.0, 0.0)
    filament = _ff_e_for_width(width, length, area) if width >= MIN_BEAD_MM and length > 0 else 0.0
    variable_filament = 0.0
    variable_extrude_s = 0.0
    variable_min_feed = GAP_FEED
    below_min_speed = 0
    for index in range(len(points) - 1):
        step = math.hypot(points[index + 1][0] - points[index][0], points[index + 1][1] - points[index][1])
        needed = max(bond_needs[index], bond_needs[index + 1], MIN_BEAD_MM)
        if needed > min(limits[index], limits[index + 1]) + 1e-6:
            continue
        step_feed, _step_flow = feed_for(needed)
        if step_feed < 600.0:
            below_min_speed += 1
        variable_min_feed = min(variable_min_feed, step_feed)
        variable_filament += _ff_e_for_width(needed, step, area)
        variable_extrude_s += step / (step_feed / 60.0) if step_feed > 0 else 0.0
    for extra, end_need in ((extend_out, bond_needs[0]), (extend_in, bond_needs[-1])):
        if extra is None or extra <= 0:
            continue
        needed = max(end_need, MIN_BEAD_MM)
        step_feed, _step_flow = feed_for(needed)
        if step_feed < 600.0:
            below_min_speed += 1
        variable_min_feed = min(variable_min_feed, step_feed)
        variable_filament += _ff_e_for_width(needed, extra, area)
        variable_extrude_s += extra / (step_feed / 60.0) if step_feed > 0 else 0.0
    extrude_s = length / (feed / 60.0) if feed > 0 and length > 0 else 0.0
    # The nozzle leaves along the bead it just laid. That return is inside the
    # tunnel, so it does not cross the outer wall.
    travel_s = length / (TRAVEL_FEED / 60.0) if length > 0 else 0.0
    return {
        "columns": len(cols),
        "y_bonded_columns": y_bonded if x_bonded else 0,
        "locally_bondable_columns": locally if x_bonded else 0,
        "nominal_1mm_bonded_columns": nominal if x_bonded else 0,
        "y_bonded_if_walls_ignored": y_bonded,
        "x_walls_reached": bool(x_bonded),
        "width_mm": width,
        "length_mm": length,
        "extend_inner_mm": extend_in,
        "extend_outer_mm": extend_out,
        "max_turn_deg": max(turns) if turns else 0.0,
        "feed": feed,
        "flow": flow,
        "filament_mm": filament,
        "variable_filament_mm": variable_filament,
        "variable_extrude_s": variable_extrude_s,
        "variable_min_feed": variable_min_feed,
        "steps_below_10mm_s": below_min_speed,
        "extrude_s": extrude_s,
        "travel_s": travel_s,
        "min_air_mm": min(col["air"] for col in cols),
        "max_air_mm": max(col["air"] for col in cols),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--gcode", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    lines = args.gcode.read_text(errors="replace").splitlines()
    stripped, _band = strip_band_insertions(lines)
    parsed = _parse_moves(stripped, reset_type=False)
    segs = parsed["segs"]
    area = parsed["area"]
    grouped = group(segs)
    past = sorted(layer for layer in grouped if layer > _BAND_LAST)
    hollow = {}
    for layer in past:
        found, _covered = classify_columns(grouped[layer])
        if found:
            hollow[layer] = found
    # Round-trip the E correction. This checks the algebra, not a slicer file.
    restored = undo_efix(segs, area)
    roundtrip = 0
    compared = 0
    for original, back in zip(segs, apply_efix(restored, area)):
        if original["layer"] <= _BAND_LAST:
            continue
        compared += 1
        if abs(original["e"] - back["e"]) <= 1e-4 * max(1.0, original["e"]):
            roundtrip += 1
    components = hollow_components(hollow)
    big = [item for item in components if item["width_mm"] >= 20.0]
    small = [item for item in components if item["width_mm"] < 20.0]
    accounted = sum(item["columns"] for item in components)
    total = sum(len(cols) for cols in hollow.values())
    runs = []
    for component in big:
        bins = {}
        for row in component["per_layer"]:
            bins[row["layer"]] = (row["x_mm"][0], row["x_mm"][1])
        for layer, cols in hollow.items():
            span = bins.get(layer)
            if span is None:
                continue
            chosen = [col for col in cols if span[0] - 1e-6 <= col["x"] <= span[1] + 1e-6]
            if not chosen:
                continue
            row = analyze_run(chosen, grouped[layer], area)
            row["layer"] = layer
            row["x_mm"] = list(span)
            runs.append(row)
    bonded = sum(row["y_bonded_columns"] for row in runs)
    local = sum(row["locally_bondable_columns"] for row in runs)
    nominal = sum(row["nominal_1mm_bonded_columns"] for row in runs)
    feeds = [row["feed"] for row in runs if row["feed"] > 0]
    considered = sum(row["columns"] for row in runs)
    filament = sum(row["filament_mm"] for row in runs)
    variable_filament = sum(row["variable_filament_mm"] for row in runs)
    variable_extrude_s = sum(row["variable_extrude_s"] for row in runs)
    variable_feeds = [row["variable_min_feed"] for row in runs if row["variable_min_feed"] > 0]
    extrude_s = sum(row["extrude_s"] for row in runs)
    travel_s = sum(row["travel_s"] for row in runs)
    flows = [row["flow"] for row in runs if row["flow"] > 0]
    widths = [row["width_mm"] for row in runs]
    turns = [row["max_turn_deg"] for row in runs]
    unreachable = sum(1 for row in runs if not row["x_walls_reached"])
    residual = considered - bonded
    payload = {
        "evidence": "emitted G-code measured directly; pre-efix E is reconstructed",
        "efix_roundtrip_segments": {"matched": roundtrip, "compared": compared},
        "hollow_columns_after_165": total,
        "component_columns": accounted,
        "unaccounted_columns": total - accounted,
        "large_tunnel_columns": sum(item["columns"] for item in big),
        "excluded_small_components": [
            {
                "layers": item["layers"],
                "columns": item["columns"],
                "width_mm": item["width_mm"],
                "x_mm": item["x_mm"],
                "max_layer_width_mm": item["max_layer_width_mm"],
            }
            for item in small
        ],
        "overlap_mm": OVERLAP_MM,
        "min_bead_mm": MIN_BEAD_MM,
        "flow_cap": FLOW_CAP,
        "bonded_columns": bonded,
        "locally_bondable_columns": local,
        "nominal_1mm_bonded_columns": nominal,
        "min_feed": min(feeds) if feeds else 0.0,
        "tunnel_columns_evaluated": considered,
        "bonded_fraction": (bonded / considered) if considered else 0.0,
        "residual_columns": residual,
        "runs_that_do_not_reach_both_walls": unreachable,
        "filament_mm": filament,
        "variable_filament_mm": variable_filament,
        "variable_extrude_minutes": variable_extrude_s / 60.0,
        "variable_min_feed": min(variable_feeds) if variable_feeds else 0.0,
        "steps_below_10mm_s": sum(row["steps_below_10mm_s"] for row in runs),
        "extrude_minutes": extrude_s / 60.0,
        "return_travel_minutes": travel_s / 60.0,
        "max_flow": max(flows) if flows else 0.0,
        "width_mm_min_median_max": (
            [min(widths), sorted(widths)[len(widths) // 2], max(widths)] if widths else None
        ),
        "max_turn_deg": max(turns) if turns else 0.0,
        "runs": len(runs),
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(payload, indent=2) + "\n")
    print(json.dumps({key: value for key, value in payload.items() if key != "excluded_small_components"}, indent=2))
    print("small", payload["excluded_small_components"])


if __name__ == "__main__":
    main()
