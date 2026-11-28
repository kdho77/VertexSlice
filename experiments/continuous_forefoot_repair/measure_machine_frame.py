#!/usr/bin/env python3
"""Isolated proof that machine-frame wall spacing is a stretched virtual inset.

Does not modify the slicer, efix, committed profiles, or exterior toolpaths.
Repositioning is applied only in memory to inner-wall vertices. G-code is not
written into the repository.
"""
from __future__ import annotations

import json
import math
import sys
from collections import defaultdict
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "scripts" / "g2b_heelmod"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from postprocess_g2b import _parse_moves  # noqa: E402
from measure_feasibility import BIN_MM, THICK_MM, classify_columns  # noqa: E402
from measure_architecture import loft, slice_one, write_stl  # noqa: E402

SQRT2 = math.sqrt(2.0)
OVERLAP = 0.15
MOVE_CAP = 0.60
LAYER_H = 0.46
CORNER = LAYER_H * (1.0 - math.pi / 4.0)
FLOW_CAP = 16.80
MIN_SPEED = 10.0  # mm/s, locked slow_down_min_speed
GAP_SPEED = 26.0  # mm/s, locked gap_infill_speed
MIN_BEAD = 0.50
NOMINAL_W = 1.00
ANGLES = (0, 30, 45, 60, 90)
BASE_EFIX = Path("/tmp/native-exp/livebase/after_efix.gcode")
OUT = Path("/tmp/machine-frame")


def stretch_from_machine_tangent(tx: float, ty: float) -> float:
    """Machine spacing / virtual spacing for a wall traveling along (tx, ty).

    A virtual offset d along the unit normal becomes d * stretch on the machine.
    Travel along machine X (walls separated in Y) stretches by √2. Travel along
    machine Y (walls separated in X) is unstretched.
    """
    norm = math.hypot(tx, ty)
    if norm < 1e-12:
        return 1.0
    tx, ty = tx / norm, ty / norm
    return math.sqrt((2.0 * tx * tx + 0.5 * ty * ty) / (tx * tx + 0.5 * ty * ty))


def synthetic_identity() -> dict:
    """Virtual inset, then the belt map, must equal d * stretch at every angle."""
    rows = []
    worst = 0.0
    for deg in range(0, 360, 5):
        beta = math.radians(deg)
        normal = (-math.sin(beta), math.cos(beta))
        d = 0.901283
        # Machine image of the virtual normal displacement.
        mx, my = d * normal[0], d * SQRT2 * normal[1]
        measured = math.hypot(mx, my)
        # Machine tangent is the image of the virtual tangent (cos β, sin β).
        tmx, tmy = math.cos(beta), SQRT2 * math.sin(beta)
        predicted = d * stretch_from_machine_tangent(tmx, tmy)
        err = abs(measured - predicted)
        worst = max(worst, err)
        if deg % 15 == 0:
            phi = math.degrees(math.atan2(tmy, tmx)) % 180
            rows.append({
                "virtual_travel_deg": deg % 180,
                "machine_travel_deg": round(phi, 2),
                "stretch": round(predicted / d, 6),
                "error_mm": err,
            })
    return {"samples_every_5_deg": 72, "max_abs_error_mm": worst, "table": rows}


def flow_mm3_s(width: float, speed_mm_s: float) -> float:
    return max(0.0, (width - CORNER) * LAYER_H * speed_mm_s)


def width_at_flow_cap(speed_mm_s: float) -> float:
    return FLOW_CAP / speed_mm_s / LAYER_H + CORNER


def pct(values: list[float], p: float):
    if not values:
        return None
    values = sorted(values)
    return round(values[min(len(values) - 1, int(p * (len(values) - 1)))], 4)


def pack(values: list[float]) -> dict:
    return {"n": len(values), "p10": pct(values, 0.10), "p50": pct(values, 0.50), "p90": pct(values, 0.90)}


def angle_bin(deg: float) -> str | None:
    deg = deg % 180
    for target in ANGLES:
        delta = min(abs(deg - target), abs(deg - (target + 180)), abs(deg - (target - 180)))
        if target == 0:
            delta = min(deg, 180 - deg)
        if delta <= 7.5:
            return str(target)
    return None


def load(path: Path) -> list[dict]:
    text = path.read_text(errors="replace")
    return _parse_moves(text.splitlines(keepends=True), reset_type=False)["segs"]


def nearest_outer(px: float, py: float, outers: list[dict], limit: float):
    best = None
    for seg in outers:
        dx, dy = seg["x1"] - seg["x0"], seg["y1"] - seg["y0"]
        length2 = dx * dx + dy * dy
        if length2 < 1e-12:
            continue
        t = ((px - seg["x0"]) * dx + (py - seg["y0"]) * dy) / length2
        if t < 0.0 or t > 1.0:
            continue
        qx, qy = seg["x0"] + t * dx, seg["y0"] + t * dy
        dist = math.hypot(px - qx, py - qy)
        if dist > limit:
            continue
        if best is None or dist < best[0]:
            best = (dist, qx, qy, seg)
    return best


def pair_records(segs: list[dict], limit: float = 3.0) -> list[dict]:
    by = defaultdict(lambda: {"outer": [], "inner": []})
    for seg in segs:
        if seg["L"] < 0.4:
            continue
        if seg["type"] == "Outer wall":
            by[seg["layer"]]["outer"].append(seg)
        elif seg["type"] == "Inner wall":
            by[seg["layer"]]["inner"].append(seg)
    rows = []
    for layer, group in by.items():
        if not group["outer"] or not group["inner"]:
            continue
        for seg in group["inner"]:
            mx = 0.5 * (seg["x0"] + seg["x1"])
            my = 0.5 * (seg["y0"] + seg["y1"])
            hit = nearest_outer(mx, my, group["outer"], limit)
            if hit is None:
                continue
            dist, _, _, outer = hit
            tx, ty = outer["x1"] - outer["x0"], outer["y1"] - outer["y0"]
            # Keep the pair only when the walls are roughly parallel.
            ix, iy = seg["x1"] - seg["x0"], seg["y1"] - seg["y0"]
            dot = abs(tx * ix + ty * iy) / (math.hypot(tx, ty) * math.hypot(ix, iy))
            if dot < 0.85:
                continue
            half = 0.5 * (seg["w"] + outer["w"])
            gap = dist - half  # positive = air, negative = overlap
            stretch = stretch_from_machine_tangent(tx, ty)
            phi = math.degrees(math.atan2(abs(ty), abs(tx)))
            rows.append({
                "layer": layer,
                "dist": dist,
                "gap": gap,
                "overlap": -gap,
                "stretch": stretch,
                "virtual": dist / stretch,
                "phi": phi,
                "wo": outer["w"],
                "wi": seg["w"],
            })
    return rows


def summarize_pairs(rows: list[dict]) -> dict:
    bins = {}
    for target in ANGLES:
        chosen = [row for row in rows if angle_bin(row["phi"]) == str(target)]
        bins[str(target)] = {
            "n": len(chosen),
            "center_mm": pack([row["dist"] for row in chosen]),
            "edge_gap_mm": pack([row["gap"] for row in chosen]),
            "overlap_mm": pack([row["overlap"] for row in chosen]),
            "virtual_spacing_mm": pack([row["virtual"] for row in chosen]),
            "stretch": pack([row["stretch"] for row in chosen]),
            "bonded_0.15": sum(1 for row in chosen if row["overlap"] >= OVERLAP - 1e-9),
            "any_overlap": sum(1 for row in chosen if row["overlap"] > 0),
        }
    return {
        "pairs": len(rows),
        "overlap_mm": pack([row["overlap"] for row in rows]),
        "virtual_spacing_mm": pack([row["virtual"] for row in rows]),
        "bonded_0.15": sum(1 for row in rows if row["overlap"] >= OVERLAP - 1e-9),
        "by_machine_angle_deg": bins,
    }


def hollow_of(segs: list[dict]) -> dict:
    grouped = defaultdict(list)
    for seg in segs:
        grouped[seg["layer"]].append(seg)
    early = late = covered = 0.0
    for layer, group in grouped.items():
        hollow, filled = classify_columns(group)
        amount = len(hollow) * BIN_MM
        if layer <= 165:
            early += amount
        else:
            late += amount
        covered += len(filled) * BIN_MM
    return {
        "hollow_to_165_mm": round(early, 2),
        "hollow_after_165_mm": round(late, 2),
        "covered_thick_mm": round(covered, 2),
        "predicate": f"thickness>={THICK_MM} air>1.0 column {BIN_MM}",
    }


def reposition_inner(segs: list[dict]) -> tuple[list[dict], dict]:
    """Shift each inner segment along its normal. Outer XY is not written.

    The shift is the same for both endpoints, so a straight run stays straight.
    A vertex shared by two segments keeps the average of those shifts.
    """
    by = defaultdict(lambda: {"outer": [], "inner_idx": []})
    for index, seg in enumerate(segs):
        if seg["type"] == "Outer wall":
            by[seg["layer"]]["outer"].append(seg)
        elif seg["type"] == "Inner wall":
            by[seg["layer"]]["inner_idx"].append(index)

    accum = defaultdict(lambda: [0.0, 0.0, 0])
    considered = moved = capped = already = 0
    moves = []
    for layer, group in by.items():
        if not group["outer"] or not group["inner_idx"]:
            continue
        for index in group["inner_idx"]:
            seg = segs[index]
            mx = 0.5 * (seg["x0"] + seg["x1"])
            my = 0.5 * (seg["y0"] + seg["y1"])
            hit = nearest_outer(mx, my, group["outer"], 6.0)
            if hit is None:
                continue
            dist, qx, qy, outer = hit
            ix, iy = seg["x1"] - seg["x0"], seg["y1"] - seg["y0"]
            ox, oy = outer["x1"] - outer["x0"], outer["y1"] - outer["y0"]
            denom = math.hypot(ix, iy) * math.hypot(ox, oy)
            if denom < 1e-9 or abs(ix * ox + iy * oy) / denom < 0.85:
                continue
            considered += 1
            target = 0.5 * (seg["w"] + outer["w"]) - OVERLAP
            need = dist - target
            if need <= 0.02:
                already += 1
                continue
            if need > MOVE_CAP:
                capped += 1
                continue
            moved += 1
            moves.append(need)
            sx, sy = (qx - mx) / dist * need, (qy - my) / dist * need
            for px, py in ((seg["x0"], seg["y0"]), (seg["x1"], seg["y1"])):
                slot = accum[(layer, round(px, 4), round(py, 4))]
                slot[0] += sx
                slot[1] += sy
                slot[2] += 1

    shift = {}
    for key, (sx, sy, count) in accum.items():
        layer, rx, ry = key
        shift[(layer, (rx, ry))] = (rx + sx / count, ry + sy / count, math.hypot(sx, sy) / count)

    out = []
    filament_before = filament_after = 0.0
    outer_changed = 0
    for seg in segs:
        filament_before += seg["e"]
        copy = dict(seg)
        if seg["type"] == "Inner wall":
            k0 = (seg["layer"], (round(seg["x0"], 4), round(seg["y0"], 4)))
            k1 = (seg["layer"], (round(seg["x1"], 4), round(seg["y1"], 4)))
            if k0 in shift:
                copy["x0"], copy["y0"] = shift[k0][0], shift[k0][1]
            if k1 in shift:
                copy["x1"], copy["y1"] = shift[k1][0], shift[k1][1]
            new_l = math.hypot(copy["x1"] - copy["x0"], copy["y1"] - copy["y0"])
            if seg["L"] > 1e-9 and new_l > 1e-9:
                copy["e"] = seg["e"] * new_l / seg["L"]
                copy["L"] = new_l
                copy["w"] = seg["w"]
        elif seg["type"] in ("Outer wall", "Overhang wall"):
            if (copy["x0"], copy["y0"], copy["x1"], copy["y1"]) != (seg["x0"], seg["y0"], seg["x1"], seg["y1"]):
                outer_changed += 1
        filament_after += copy["e"]
        out.append(copy)
    return out, {
        "segments_considered": considered,
        "segments_already_within_0.02": already,
        "segments_moved": moved,
        "segments_capped_gap_over_0.60": capped,
        "move_mm": pack(moves),
        "filament_before_mm": round(filament_before, 2),
        "filament_after_mm": round(filament_after, 2),
        "filament_delta_mm": round(filament_after - filament_before, 2),
        "outer_or_overhang_coordinates_changed": outer_changed,
        "move_cap_mm": MOVE_CAP,
        "target_overlap_mm": OVERLAP,
    }


def thin_section(segs: list[dict]) -> dict:
    grouped = defaultdict(list)
    for seg in segs:
        grouped[seg["layer"]].append(seg)
    required = []
    outer_only = 0
    printable_at_26 = too_wide = already = no_measure = 0
    for group in grouped.values():
        types = {seg["type"] for seg in group}
        if "Inner wall" in types or "Gap infill" in types:
            continue
        skins = [seg for seg in group if seg["type"] == "Outer wall"]
        if len(skins) < 2:
            continue
        outer_only += 1
        xs = [value for seg in skins for value in (seg["x0"], seg["x1"])]
        x = 0.5 * (min(xs) + max(xs))
        hits = []
        for seg in skins:
            span = seg["x1"] - seg["x0"]
            if abs(span) < 1e-6 or (seg["x0"] - x) * (seg["x1"] - x) > 0:
                continue
            t = (x - seg["x0"]) / span
            hits.append((seg["y0"] + t * (seg["y1"] - seg["y0"]), seg["w"]))
        if len(hits) < 2:
            no_measure += 1
            continue
        hits.sort()
        air = (hits[-1][0] - hits[0][0]) - 0.5 * (hits[-1][1] + hits[0][1])
        if air <= -OVERLAP:
            already += 1
            continue
        need = air + 2 * OVERLAP
        required.append(need)
        if MIN_BEAD <= need <= width_at_flow_cap(GAP_SPEED):
            printable_at_26 += 1
        elif need > width_at_flow_cap(GAP_SPEED):
            too_wide += 1
    # Closing the air by moving both skins equally would move each exterior inward.
    exterior_move = [max(0.0, (need) / 2.0) for need in required]
    return {
        "outer_only_layers": outer_only,
        "already_bonded": already,
        "unmeasured": no_measure,
        "required_interior_bead_mm": pack(required),
        "each_skin_would_have_to_move_inward_mm": pack(exterior_move),
        "count_printable_at_26mm_s": printable_at_26,
        "count_wider_than_26mm_s_cap": too_wide,
        "max_width_at_26mm_s": round(width_at_flow_cap(GAP_SPEED), 3),
        "max_width_at_10mm_s": round(width_at_flow_cap(MIN_SPEED), 3),
        "min_bead_mm": MIN_BEAD,
        "note": "No inner vertex exists to move. An interior bead would be a new path. Moving the skins moves the exterior.",
    }


def neighbor_gap(segs: list[dict], source: str, target_pred) -> dict:
    """Edge gap from source centerlines to the nearest parallel target. Positive is air."""
    by = defaultdict(lambda: {"src": [], "dst": []})
    for seg in segs:
        if seg["L"] < 0.4:
            continue
        if seg["type"] == source:
            by[seg["layer"]]["src"].append(seg)
        if target_pred(seg):
            by[seg["layer"]]["dst"].append(seg)
    gaps = []
    for group in by.values():
        if not group["src"] or not group["dst"]:
            continue
        for seg in group["src"]:
            mx, my = 0.5 * (seg["x0"] + seg["x1"]), 0.5 * (seg["y0"] + seg["y1"])
            hit = None
            for other in group["dst"]:
                if other is seg:
                    continue
                dx, dy = other["x1"] - other["x0"], other["y1"] - other["y0"]
                length2 = dx * dx + dy * dy
                if length2 < 1e-12:
                    continue
                t = ((mx - other["x0"]) * dx + (my - other["y0"]) * dy) / length2
                if t < 0.0 or t > 1.0:
                    continue
                dist = math.hypot(mx - (other["x0"] + t * dx), my - (other["y0"] + t * dy))
                if dist < 0.35 or dist > 4.0:
                    continue
                if hit is None or dist < hit[0]:
                    hit = (dist, 0.0, 0.0, other)
            if hit is None:
                continue
            dist, _, _, other = hit
            tx, ty = seg["x1"] - seg["x0"], seg["y1"] - seg["y0"]
            ox, oy = other["x1"] - other["x0"], other["y1"] - other["y0"]
            denom = math.hypot(tx, ty) * math.hypot(ox, oy)
            if denom < 1e-9 or abs(tx * ox + ty * oy) / denom < 0.85:
                continue
            gaps.append(dist - 0.5 * (seg["w"] + other["w"]))
    return {
        "pairs": len(gaps),
        "edge_gap_mm": pack(gaps),
        "overlap_ge_0.15": sum(1 for gap in gaps if -gap >= OVERLAP - 1e-9),
    }


def rates(segs: list[dict]) -> dict:
    flows = []
    feeds = []
    for seg in segs:
        if seg["e"] <= 0 or seg["L"] < 0.2 or seg["f"] <= 0:
            continue
        speed = seg["f"] / 60.0
        feeds.append(speed)
        flows.append(flow_mm3_s(seg["w"], speed))
    return {
        "max_flow_mm3_s": None if not flows else round(max(flows), 3),
        "min_speed_mm_s": None if not feeds else round(min(feeds), 3),
    }


def seam_anchor(segs: list[dict]) -> dict:
    """Belt-edge (minimum Y) point of the outer wall, and the inner point at that X."""
    by = defaultdict(lambda: {"outer": [], "inner": []})
    for seg in segs:
        if seg["type"] == "Outer wall":
            by[seg["layer"]]["outer"].append(seg)
        elif seg["type"] == "Inner wall":
            by[seg["layer"]]["inner"].append(seg)
    outer_x = []
    inner_y = []
    for group in by.values():
        points = [(seg["x0"], seg["y0"]) for seg in group["outer"]] + [(seg["x1"], seg["y1"]) for seg in group["outer"]]
        if not points:
            continue
        anchor = min(points, key=lambda p: (p[1], p[0]))
        outer_x.append(anchor[0])
        best = None
        for seg in group["inner"]:
            for px, py in ((seg["x0"], seg["y0"]), (seg["x1"], seg["y1"])):
                err = abs(px - anchor[0])
                if best is None or err < best[0]:
                    best = (err, py)
        if best and best[0] < 0.5:
            inner_y.append(best[1])
    return {"outer_min_y_x_mm": pack(outer_x), "inner_y_at_outer_seam_x_mm": pack(inner_y)}


def analyze_file(path: Path, *, hollow: bool) -> dict:
    segs = load(path)
    rows = pair_records(segs)
    out = {
        "pairs": summarize_pairs(rows),
        "thin": thin_section(segs),
        "rates": rates(segs),
        "seam": seam_anchor(segs),
        "extruded_mm": round(sum(seg["e"] for seg in segs), 2),
        "inner_segments": sum(1 for seg in segs if seg["type"] == "Inner wall"),
        "outer_segments": sum(1 for seg in segs if seg["type"] == "Outer wall"),
    }
    if hollow:
        out["hollow"] = hollow_of(segs)
    moved, info = reposition_inner(segs)
    out["reposition"] = info
    out["reposition"]["pairs_after"] = summarize_pairs(pair_records(moved))
    out["reposition"]["rates_after"] = rates(moved)
    out["reposition"]["seam_after"] = seam_anchor(moved)
    out["reposition"]["thin_after"] = {
        "outer_only_layers": thin_section(moved)["outer_only_layers"],
        "required_interior_bead_mm": thin_section(moved)["required_interior_bead_mm"],
    }
    if hollow:
        out["reposition"]["hollow_after"] = hollow_of(moved)
    infill = lambda seg: "infill" in seg["type"].lower()
    out["infill_gap"] = neighbor_gap(segs, "Inner wall", infill)
    out["infill_gap_after"] = neighbor_gap(moved, "Inner wall", infill)
    out["skin_air"] = neighbor_gap(segs, "Outer wall", lambda seg: seg["type"] == "Outer wall")
    return out


def alpha_for_machine_phi(phi_deg: float) -> float:
    phi = math.radians(phi_deg)
    return math.degrees(math.atan2(math.sin(phi) / SQRT2, math.cos(phi)))


def prism(corners: list[tuple[float, float]], y0: float, y1: float) -> list[tuple]:
    tris = []

    def add(a, b, c):
        tris.append((a, b, c))

    n = len(corners)
    for i in range(n):
        x0, z0 = corners[i]
        x1, z1 = corners[(i + 1) % n]
        add((x0, y0, z0), (x1, y0, z1), (x1, y1, z1))
        add((x0, y0, z0), (x1, y1, z1), (x0, y1, z0))
    # caps
    c0 = corners[0]
    for i in range(1, n - 1):
        add((c0[0], y0, c0[1]), (corners[i + 1][0], y0, corners[i + 1][1]), (corners[i][0], y0, corners[i][1]))
        add((c0[0], y1, c0[1]), (corners[i][0], y1, corners[i][1]), (corners[i + 1][0], y1, corners[i + 1][1]))
    return tris


def rotated_rect(length: float, thickness: float, phi_deg: float) -> list[tuple]:
    alpha = math.radians(alpha_for_machine_phi(phi_deg))
    ux, uz = math.cos(alpha), math.sin(alpha)
    nx, nz = -math.sin(alpha), math.cos(alpha)
    cx, cz = 140.0, 12.0
    hl, ht = length / 2.0, thickness / 2.0
    corners = []
    for s in (-1.0, 1.0):
        for t in (-1.0, 1.0):
            corners.append((cx + s * hl * ux + t * ht * nx, cz + s * hl * uz + t * ht * nz))
    # order around the boundary
    corners.sort(key=lambda p: math.atan2(p[1] - cz, p[0] - cx))
    return prism(corners, 10.0, 28.0)


def main() -> None:
    report = {
        "identity": synthetic_identity(),
        "nominal_spacing_mm": round(NOMINAL_W - LAYER_H * (1.0 - math.pi / 4.0), 4),
        "sources": {
            "inset": "PerimeterGenerator::process_arachne uses ext_perimeter_flow.scaled_spacing and perimeter_flow.scaled_spacing",
            "bead_locations": "DistributedBeadingStrategy::compute places toolpaths at width/2 increments",
            "spacing_formula": "Flow::rounded_rectangle_extrusion_spacing = width - height * (1 - pi/4)",
            "infill_overlap": "PerimeterGenerator::add_infill_contour_for_arachne offsets by infill_wall_overlap in the same plane",
            "machine_y": "BeltTransform BELT_I_YY writes Y_mach = sqrt(2) * Y_virt",
            "extrusion_length": "GCode.cpp uses sqrt(dx^2 + 4 dy^2); efix divides that back to the gantry length",
        },
    }
    print("reference", flush=True)
    report["reference_after_efix"] = analyze_file(BASE_EFIX, hollow=True)

    existing = {
        "short_thin_80": Path("/tmp/arch/coupon_short_thin_baseline/after_efix.gcode"),
        "long_thin_240": Path("/tmp/arch/coupon_long_thin_baseline/after_efix.gcode"),
        "wedge": Path("/tmp/arch/coupon_wedge_baseline/after_efix.gcode"),
        "arch": Path("/tmp/arch/coupon_arch_baseline/after_efix.gcode"),
    }
    report["existing_coupons"] = {}
    for name, path in existing.items():
        print("coupon", name, flush=True)
        report["existing_coupons"][name] = analyze_file(path, hollow=name in ("wedge", "arch"))

    report["orientation"] = {}
    for phi in ANGLES:
        for kind, thickness in (("thick", 8.0), ("thin", 2.2)):
            name = f"{kind}_{phi}"
            print("slice", name, flush=True)
            stl = OUT / "stl" / f"{name}.stl"
            write_stl(stl, rotated_rect(36.0, thickness, phi))
            gcode = slice_one(OUT / name, stl, {})
            text_path = gcode
            # efix in memory via postprocess
            from postprocess_g2b import efix
            fixed = OUT / name / "after_efix.gcode"
            body, count = efix(gcode.read_text(errors="replace"))
            fixed.write_text(body)
            row = analyze_file(fixed, hollow=(kind == "thick"))
            row["efix_segments"] = count
            row["virtual_angle_deg"] = round(alpha_for_machine_phi(phi), 3)
            row["requested_machine_angle_deg"] = phi
            row["source_gcode"] = str(text_path)
            report["orientation"][name] = row

    dest = Path(__file__).resolve().parent / "evidence" / "machine_frame" / "results.json"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps(report, indent=2))
    print("wrote", dest, flush=True)


if __name__ == "__main__":
    main()
