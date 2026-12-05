#!/usr/bin/env python3
"""Size-independent solid-section bonding, experimental only.

Does not modify the slicer, efix, the forefoot bond, locked profiles, or graders.
Strategies run on a seam-only copy. They are not applied on top of forefoot_cura_bond.

  python3 experiments/continuous_forefoot_repair/solid_section_poc.py
"""
from __future__ import annotations

import json
import math
import subprocess
import sys
from collections import defaultdict
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "scripts" / "g2b_heelmod"))
sys.path.insert(0, str(REPO / "validation" / "seam_fuse_gates"))

from postprocess_g2b import (  # noqa: E402
    FOREFOOT_FLOW_CAP,
    _ff_e_for_width,
    _ff_feed_for_e,
    _ff_set_word,
    _ff_words,
    _is_g01,
    _parse_moves,
    _restore_modal_feed,
    forefoot_cura_bond,
    seam,
)
import ctc_frozen  # noqa: E402

SQRT2 = math.sqrt(2.0)
TARGET = 0.23  # existing thin-section overlap, stricter than the 0.15 mm floor
MIN_FEED = 600.0  # 10 mm/s
THICK_MAX = 3.0
MIN_BEAD = 0.50
OUT = Path(__file__).resolve().parent / "evidence" / "solid_section"
GCODE = OUT / "gcode"
REF_EFIX = Path("/tmp/native-exp/livebase/after_efix.gcode")
REF_FINAL = Path("/tmp/native-exp/livebase/final.gcode")


def spacing_factor(tx: float, ty: float) -> float:
    """Perpendicular machine separation / virtual offset, for a unit machine tangent."""
    return math.sqrt(2.0 * tx * tx + ty * ty)


def transformed_normal_length(tx: float, ty: float) -> float:
    """Length of the transformed virtual normal. Not the perpendicular gap."""
    den = tx * tx + 0.5 * ty * ty
    return math.sqrt((2.0 * tx * tx + 0.5 * ty * ty) / den)


def _line_dist(px: float, py: float, ax: float, ay: float, bx: float, by: float) -> float:
    dx, dy = bx - ax, by - ay
    span = math.hypot(dx, dy)
    if span < 1e-12:
        return math.hypot(px - ax, py - ay)
    return abs((px - ax) * dy - (py - ay) * dx) / span


def verify_spacing() -> dict:
    """Point-to-line distance after A = diag(1, √2), against S and against |A n|."""
    worst_s = 0.0
    worst_len = 0.0
    rows = []
    for deg in range(0, 180, 5):
        beta = math.radians(deg)
        tangent = (math.cos(beta), math.sin(beta))
        normal = (-math.sin(beta), math.cos(beta))
        virtual = 0.9013
        # Machine images.
        ax, ay = 0.0, 0.0
        bx, by = tangent[0], SQRT2 * tangent[1]
        qx = virtual * normal[0]
        qy = SQRT2 * virtual * normal[1]
        dist = _line_dist(qx, qy, ax, ay, bx, by)
        length = math.hypot(bx, by)
        tx, ty = bx / length, by / length
        factor = spacing_factor(tx, ty)
        normal_len = math.hypot(normal[0], SQRT2 * normal[1])
        err_s = abs(dist - virtual * factor)
        err_len = abs(dist - virtual * normal_len)
        worst_s = max(worst_s, err_s)
        worst_len = max(worst_len, err_len)
        if deg % 15 == 0:
            rows.append({
                "virtual_deg": deg,
                "machine_deg": round(math.degrees(math.atan2(abs(ty), abs(tx))), 2),
                "S": round(factor, 6),
                "transformed_normal": round(normal_len, 6),
                "point_line_over_virtual": round(dist / virtual, 6),
                "S_error_mm": err_s,
                "normal_length_error_mm": err_len,
            })
    if worst_s > 1e-9:
        raise SystemExit(f"spacing factor failed, error {worst_s}")
    return {"max_S_error_mm": worst_s, "max_normal_length_error_mm": round(worst_len, 6), "table": rows}


def _unit(dx: float, dy: float) -> tuple[float, float]:
    span = math.hypot(dx, dy) or 1.0
    return dx / span, dy / span


def _project(px: float, py: float, seg: dict):
    dx, dy = seg["x1"] - seg["x0"], seg["y1"] - seg["y0"]
    span = dx * dx + dy * dy
    if span < 1e-12:
        return None
    t = ((px - seg["x0"]) * dx + (py - seg["y0"]) * dy) / span
    if t < 0.0 or t > 1.0:
        return None
    qx, qy = seg["x0"] + t * dx, seg["y0"] + t * dy
    return math.hypot(px - qx, py - qy), qx, qy


def _angle_bin(dx: float, dy: float) -> str:
    deg = math.degrees(math.atan2(abs(dy), abs(dx)))
    for target in (0, 30, 45, 60, 90):
        if abs(deg - target) <= 7.5 or (target == 0 and deg >= 172.5):
            return str(target)
    return "other"


def audit_pairs(segs: list[dict]) -> dict:
    """Recover the virtual inset with S and with the transformed-normal length."""
    skins = [s for s in segs if s["type"] in ("Outer wall", "Overhang wall") and s["L"] > 0.4]
    by = defaultdict(list)
    for seg in skins:
        by[seg["layer"]].append(seg)
    rows = []
    for group in by.values():
        for seg in group:
            mx = 0.5 * (seg["x0"] + seg["x1"])
            my = 0.5 * (seg["y0"] + seg["y1"])
            tx, ty = _unit(seg["x1"] - seg["x0"], seg["y1"] - seg["y0"])
            best = None
            for other in group:
                if other is seg:
                    continue
                hit = _project(mx, my, other)
                if hit is None:
                    continue
                dist, _, _ = hit
                if dist < 0.35 or dist > 4.0:
                    continue
                ox, oy = _unit(other["x1"] - other["x0"], other["y1"] - other["y0"])
                if abs(tx * ox + ty * oy) < 0.85:
                    continue
                if best is None or dist < best[0]:
                    best = (dist, other["w"])
            if best is None:
                continue
            dist, ow = best
            factor = spacing_factor(tx, ty)
            naive = transformed_normal_length(tx, ty)
            rows.append({
                "bin": _angle_bin(tx, ty),
                "dist": dist,
                "air": dist - 0.5 * (seg["w"] + ow),
                "thick": dist + 0.5 * (seg["w"] + ow),
                "by_S": dist / factor,
                "by_normal_len": dist / naive,
            })

    def pack(values: list[float]) -> dict:
        if not values:
            return {"n": 0}
        values = sorted(values)
        def pct(p):
            return round(values[min(len(values) - 1, int(p * (len(values) - 1)))], 4)
        return {"n": len(values), "p10": pct(0.10), "p50": pct(0.50), "p90": pct(0.90)}

    bins = {}
    for name in ("0", "30", "45", "60", "90"):
        chosen = [row for row in rows if row["bin"] == name]
        bins[name] = {
            "n": len(chosen),
            "center_mm": pack([row["dist"] for row in chosen]),
            "virtual_by_S_mm": pack([row["by_S"] for row in chosen]),
            "virtual_by_normal_length_mm": pack([row["by_normal_len"] for row in chosen]),
            "air_mm": pack([row["air"] for row in chosen]),
        }
    thin = [row for row in rows if row["thick"] < THICK_MAX]
    return {"pairs": len(rows), "by_angle": bins, "thin_pairs": len(thin)}


def _key(layer: int, x: float, y: float) -> tuple:
    return (layer, round(x, 3), round(y, 3))


def protected_points(lines: list[str]) -> set[tuple]:
    """Seam approaches and every travel landing. Those coordinates are not moved."""
    pins = set()
    layer = -1
    x = y = None
    rel = True
    abs_e = 0.0
    for line in lines:
        raw = line.strip()
        if raw.startswith(";LAYER_CHANGE"):
            layer += 1
            continue
        body = raw.split(";", 1)[0].strip()
        if body.startswith("M83"):
            rel = True
            continue
        if body.startswith("M82"):
            rel = False
            continue
        if not body.startswith("G0") and not body.startswith("G1"):
            continue
        words = _ff_words(body)
        if "X" in words:
            x = float(words["X"])
        if "Y" in words:
            y = float(words["Y"])
        de = 0.0
        if "E" in words:
            ev = float(words["E"])
            de = ev if rel else ev - abs_e
            if not rel:
                abs_e = ev
        if x is None or y is None:
            continue
        comment = raw.split(";", 1)[1] if ";" in raw else ""
        landing = de <= 1e-9 and ("X" in words or "Y" in words)
        if landing or "seam travel" in comment or comment.strip() in ("lift", "lower"):
            pins.add(_key(layer, x, y))
    return pins


def _modal_feeds(lines: list[str]) -> dict[int, float]:
    used = {}
    modal = 0.0
    for index, line in enumerate(lines):
        if not _is_g01(line):
            continue
        words = _ff_words(line)
        if "F" in words:
            modal = float(words["F"])
        if "X" in words or "Y" in words or "E" in words:
            used[index] = modal
    return used


def plan(segs: list[dict], pins: set[tuple]) -> dict:
    skins = [s for s in segs if s["kind"] == "skin" and s["L"] > 0.4]
    by = defaultdict(list)
    for seg in skins:
        by[seg["layer"]].append(seg)
    pairs = []
    delta = {seg["i"]: 0.0 for seg in skins}
    inward = {}
    for group in by.values():
        for seg in group:
            mx = 0.5 * (seg["x0"] + seg["x1"])
            my = 0.5 * (seg["y0"] + seg["y1"])
            tx, ty = _unit(seg["x1"] - seg["x0"], seg["y1"] - seg["y0"])
            best = None
            for other in group:
                if other is seg or other["i"] <= seg["i"]:
                    continue
                hit = _project(mx, my, other)
                if hit is None:
                    continue
                dist, qx, qy = hit
                if dist < 0.35 or dist > 4.2:
                    continue
                ox, oy = _unit(other["x1"] - other["x0"], other["y1"] - other["y0"])
                if abs(tx * ox + ty * oy) < 0.85:
                    continue
                thick = dist + 0.5 * (seg["w"] + other["w"])
                if best is None or dist < best["dist"]:
                    best = {
                        "dist": dist, "qx": qx, "qy": qy, "other": other,
                        "thick": thick, "air": dist - 0.5 * (seg["w"] + other["w"]),
                    }
            if best is None or best["thick"] >= THICK_MAX:
                continue
            overlap = -best["air"]
            other = best["other"]
            free_a = _key(seg["layer"], seg["x0"], seg["y0"]) not in pins and _key(seg["layer"], seg["x1"], seg["y1"]) not in pins
            free_b = _key(other["layer"], other["x0"], other["y0"]) not in pins and _key(other["layer"], other["x1"], other["y1"]) not in pins
            # A corner shared with an unwidened wall is pinned later. Record the pair first.
            need = max(0.0, TARGET - overlap)
            pairs.append({
                "a": seg["i"], "b": other["i"], "layer": seg["layer"],
                "dist": best["dist"], "air": best["air"], "thick": best["thick"],
                "overlap": overlap, "need": need,
                "free_a": free_a, "free_b": free_b,
                "ax": mx, "ay": my, "bx": best["qx"], "by": best["qy"],
                "wa": seg["w"], "wb": other["w"], "feed_a": seg["f"], "feed_b": other["f"],
            })
            if need <= 0.0:
                continue
            ux, uy = _unit(best["qx"] - mx, best["qy"] - my)
            inward[seg["i"]] = (ux, uy)
            inward[other["i"]] = (-ux, -uy)
    return {"pairs": pairs, "inward": inward, "delta": delta}


def _printable(width: float, feed: float, length: float, area: float) -> tuple[bool, float, float]:
    extrude = round(_ff_e_for_width(width, length, area), 5)
    capped = _ff_feed_for_e(extrude, length, feed, area)
    return capped + 1e-6 >= MIN_FEED and extrude > 0.0, extrude, capped


def assign_widening(text: str) -> tuple[dict, dict]:
    lines = text.splitlines(keepends=True)
    parsed = _parse_moves(lines, reset_type=False)
    pins = protected_points(lines)
    planned = plan(parsed["segs"], pins)
    segs = {seg["i"]: seg for seg in parsed["segs"]}
    # Incident skin segments at each vertex, so a corner shared with a wall we
    # are not widening stays put and the seam landing stays put.
    incident = defaultdict(set)
    for seg in parsed["segs"]:
        if seg["kind"] != "skin":
            continue
        incident[_key(seg["layer"], seg["x0"], seg["y0"])].add(seg["i"])
        incident[_key(seg["layer"], seg["x1"], seg["y1"])].add(seg["i"])
    delta = planned["delta"]
    failed = []
    widened_pairs = []
    for pair in planned["pairs"]:
        if pair["need"] <= 0.0:
            continue
        a, b = segs[pair["a"]], segs[pair["b"]]
        ends_a = (_key(a["layer"], a["x0"], a["y0"]), _key(a["layer"], a["x1"], a["y1"]))
        ends_b = (_key(b["layer"], b["x0"], b["y0"]), _key(b["layer"], b["x1"], b["y1"]))
        # Free when neither end is a travel/seam landing. Corners are filtered
        # when the shift is applied, so a long wall can still move its interior.
        a_ok = all(end not in pins for end in ends_a)
        b_ok = all(end not in pins for end in ends_b)
        choices = []
        if a_ok and b_ok:
            choices.append((pair["need"] / 2.0, pair["need"] / 2.0))
        if a_ok:
            choices.append((pair["need"], 0.0))
        if b_ok:
            choices.append((0.0, pair["need"]))
        chosen = None
        for da, db in choices:
            ok_a, _, _ = _printable(a["w"] + da, a["f"], a["L"], parsed["area"]) if da else (True, 0.0, a["f"])
            ok_b, _, _ = _printable(b["w"] + db, b["f"], b["L"], parsed["area"]) if db else (True, 0.0, b["f"])
            if ok_a and ok_b and da + db + 1e-6 >= pair["need"]:
                chosen = (da, db)
                break
        if chosen is None:
            failed.append(pair)
            continue
        delta[a["i"]] = max(delta[a["i"]], chosen[0])
        delta[b["i"]] = max(delta[b["i"]], chosen[1])
        widened_pairs.append({**pair, "da": chosen[0], "db": chosen[1]})
    # Drop a shift at a vertex that also belongs to a skin we are not widening,
    # or that is a protected landing. Interior vertices of a widened run remain.
    widened_ids = {index for index, amount in delta.items() if amount > 1e-6}
    vertex_shift = {}
    for index in widened_ids:
        seg = segs[index]
        ux, uy = planned["inward"][index]
        shift = (ux * delta[index] / 2.0, uy * delta[index] / 2.0)
        for end in (_key(seg["layer"], seg["x0"], seg["y0"]), _key(seg["layer"], seg["x1"], seg["y1"])):
            if end in pins:
                continue
            others = incident[end] - {index}
            if any(other not in widened_ids for other in others):
                continue
            vertex_shift.setdefault(end, []).append(shift)
    averaged = {}
    for end, shifts in vertex_shift.items():
        averaged[end] = (
            sum(item[0] for item in shifts) / len(shifts),
            sum(item[1] for item in shifts) / len(shifts),
        )
    return {
        "text": text,
        "parsed": parsed,
        "pins": pins,
        "pairs": planned["pairs"],
        "failed": failed,
        "widened_pairs": widened_pairs,
        "delta": delta,
        "shift": averaged,
        "inward": planned["inward"],
    }, {"area": parsed["area"]}


def apply_widening(state: dict) -> tuple[str, dict]:
    lines = state["text"].splitlines(keepends=True)
    used = _modal_feeds(lines)
    slowed = set()
    area = state["parsed"]["area"]
    moved = 0
    added_e = 0.0
    max_q = 0.0
    for seg in state["parsed"]["segs"]:
        if seg["kind"] != "skin":
            continue
        k0 = _key(seg["layer"], seg["x0"], seg["y0"])
        k1 = _key(seg["layer"], seg["x1"], seg["y1"])
        s0 = state["shift"].get(k0)
        s1 = state["shift"].get(k1)
        if s0 is None and s1 is None:
            continue
        x0 = seg["x0"] + (s0[0] if s0 else 0.0)
        y0 = seg["y0"] + (s0[1] if s0 else 0.0)
        x1 = seg["x1"] + (s1[0] if s1 else 0.0)
        y1 = seg["y1"] + (s1[1] if s1 else 0.0)
        inward = state["inward"].get(seg["i"], (0.0, 0.0))
        along0 = (s0[0] * inward[0] + s0[1] * inward[1]) if s0 else 0.0
        along1 = (s1[0] * inward[0] + s1[1] * inward[1]) if s1 else 0.0
        amount = max(0.0, along0 + along1)
        new_l = math.hypot(x1 - x0, y1 - y0)
        if new_l < 1e-4:
            continue
        width = seg["w"] + amount
        extrude = round(_ff_e_for_width(width, new_l, area), 5)
        feed = _ff_feed_for_e(extrude, new_l, seg["f"], area)
        if feed + 1e-6 < MIN_FEED:
            continue
        line = lines[seg["i"]]
        line = _ff_set_word(line, "X", x1, 3)
        line = _ff_set_word(line, "Y", y1, 3)
        line = _ff_set_word(line, "E", extrude, 5)
        if abs(feed - seg["f"]) >= 1.0:
            line = _ff_set_word(line, "F", feed, 0)
            slowed.add(seg["i"])
        lines[seg["i"]] = line
        moved += 1
        added_e += extrude - seg["e"]
        max_q = max(max_q, (extrude / new_l) * area * (feed / 60.0))
    _restore_modal_feed(lines, used, slowed)
    return "".join(lines), {
        "segments_rewritten": moved,
        "added_e_mm": round(added_e, 3),
        "max_q_mm3_s": round(max_q, 3),
        "widened_pairs": len(state["widened_pairs"]),
        "unwidened_thin_pairs": len(state["failed"]),
    }


def _outer_grids(segs: list[dict]) -> dict[int, ctc_frozen._Grid]:
    edges = defaultdict(list)
    for seg in segs:
        if seg["type"] in ("Outer wall", "Overhang wall") and seg["e"] > 0 and seg["L"] > 1e-6:
            edges[seg["layer"]].append((seg["x0"], seg["y0"], seg["x1"], seg["y1"]))
    return {layer: ctc_frozen._Grid(rows) for layer, rows in edges.items() if rows}


def _crosses(grid, x0, y0, x1, y1) -> bool:
    if grid is None or math.hypot(x1 - x0, y1 - y0) < 1e-6:
        return False
    if not grid.hits(x0, y0, x1, y1):
        return False
    return not (grid.near_endpoint(x0, y0, 0.3) or grid.near_endpoint(x1, y1, 0.3))


def apply_beads(text: str, pairs: list[dict], segs: list[dict], area: float) -> tuple[str, dict]:
    """Insert one interior bead per failed thin pair. Reject a bead whose travel crosses."""
    by_index = {seg["i"]: seg for seg in segs}
    grids = _outer_grids(segs)
    # Closed skin chains in file order, so the insert lands where the nozzle already is.
    chains = []
    current = []
    for seg in segs:
        if seg["kind"] != "skin":
            if current:
                chains.append(current)
                current = []
            continue
        if current and (
            seg["layer"] != current[-1]["layer"]
            or math.hypot(seg["x0"] - current[-1]["x1"], seg["y0"] - current[-1]["y1"]) > 0.05
        ):
            chains.append(current)
            current = []
        current.append(seg)
    if current:
        chains.append(current)
    chain_of = {}
    for chain in chains:
        for seg in chain:
            chain_of[seg["i"]] = chain
    inserts = defaultdict(list)
    accepted = 0
    rejected = 0
    added_e = 0.0
    reasons = defaultdict(int)
    seen = set()
    host_mm = 0.0
    bead_mm = 0.0
    max_inset = 0.0
    for pair in pairs:
        if pair["need"] <= 1e-6:
            continue
        token = (pair["layer"], pair["a"], pair["b"])
        if token in seen:
            continue
        seen.add(token)
        host = by_index.get(pair["a"])
        chain = chain_of.get(pair["a"])
        if host is None or not chain:
            rejected += 1
            reasons["no_chain"] += 1
            continue
        width = pair["air"] + 2.0 * TARGET
        if width < MIN_BEAD:
            # A wider minimum bead is only used when it still ends inside both outer faces.
            if MIN_BEAD <= pair["thick"] - 0.05:
                width = MIN_BEAD
            else:
                rejected += 1
                reasons["below_min_bead"] += 1
                continue
        feed = min(pair["feed_a"], pair["feed_b"], 1560.0)
        length = max(host["L"], 0.2)
        ok, extrude_per, feed = _printable(width, feed, length, area)
        if not ok:
            rejected += 1
            reasons["flow_or_speed"] += 1
            continue
        # Bead through the middle of the air gap, parallel to the host segment.
        # The host segment runs into the end-cap walls, so the full-length offset
        # crosses those caps. Shorten both ends until the bead, its return, and
        # the hop from the chain end stay off every outer wall. Reject the pair
        # when no remaining length does.
        ux, uy = _unit(pair["bx"] - pair["ax"], pair["by"] - pair["ay"])
        gap_center_offset = pair["dist"] / 2.0 + (pair["wb"] - pair["wa"]) / 4.0
        hx, hy = host["x0"], host["y0"]
        kx, ky = host["x1"], host["y1"]
        dx, dy = kx - hx, ky - hy
        host_len = math.hypot(dx, dy) or 1.0
        anchor = (chain[-1]["x1"], chain[-1]["y1"])
        grid = grids.get(pair["layer"])
        placed = None
        inset = 0.0
        while inset < host_len * 0.5 - 0.2:
            sx = hx + dx / host_len * inset
            sy = hy + dy / host_len * inset
            ex = kx - dx / host_len * inset
            ey = ky - dy / host_len * inset
            start = (sx + ux * gap_center_offset, sy + uy * gap_center_offset)
            end = (ex + ux * gap_center_offset, ey + uy * gap_center_offset)
            if math.hypot(end[0] - start[0], end[1] - start[1]) < 0.4:
                break
            if math.hypot(start[0] - anchor[0], start[1] - anchor[1]) > math.hypot(end[0] - anchor[0], end[1] - anchor[1]):
                start, end = end, start
            travels = (anchor, start, end, start, anchor)
            if not any(_crosses(grid, p[0], p[1], q[0], q[1]) for p, q in zip(travels, travels[1:])):
                placed = (start, end, inset)
                break
            inset += 0.2
        if placed is None:
            rejected += 1
            reasons["wall_crossing"] += 1
            continue
        bead_len = math.hypot(end[0] - start[0], end[1] - start[1])
        extrude = round(_ff_e_for_width(width, bead_len, area), 5)
        feed = _ff_feed_for_e(extrude, bead_len, feed, area)
        if feed < MIN_FEED or extrude <= 0:
            rejected += 1
            reasons["flow_or_speed"] += 1
            continue
        nl = "\n"
        block = [
            f";TYPE:Gap infill{nl}",
            f";SOLID_POC bead w={width:.3f}{nl}",
            f"G1 X{start[0]:.3f} Y{start[1]:.3f} F12000{nl}",
            f"G1 X{end[0]:.3f} Y{end[1]:.3f} E{extrude:.5f} F{feed:.0f}{nl}",
            f"G1 X{start[0]:.3f} Y{start[1]:.3f} F12000{nl}",
            f"G1 X{anchor[0]:.3f} Y{anchor[1]:.3f} F12000{nl}",
            f";TYPE:Outer wall{nl}",
        ]
        inserts[chain[-1]["i"]].extend(block)
        accepted += 1
        added_e += extrude
        host_mm += host["L"]
        bead_mm += bead_len
        max_inset = max(max_inset, placed[2])
    lines = text.splitlines(keepends=True)
    for index in sorted(inserts, reverse=True):
        lines[index + 1:index + 1] = inserts[index]
    return "".join(lines), {
        "beads": accepted,
        "rejected": rejected,
        "reject_reasons": dict(reasons),
        "added_e_mm": round(added_e, 3),
        "host_mm": round(host_mm, 1),
        "bead_mm": round(bead_mm, 1),
        "max_end_inset_mm": round(max_inset, 2),
    }


def g5(path: Path) -> dict:
    proc = subprocess.run(
        [sys.executable, str(REPO / "validation" / "seam_fuse_gates" / "g5_crossings.py"), str(path)],
        capture_output=True, text=True,
    )
    report = json.loads(proc.stdout)
    return {"result": report["result"], "counts": report["counts"], "failures": report["failures"], "samples": report["samples"][:6]}


def _seam_commands(text: str) -> list[tuple]:
    x = y = None
    rows = []
    for line in text.splitlines():
        body, _, comment = line.partition(";")
        if body.startswith("G0") or body.startswith("G1"):
            words = _ff_words(body)
            if "X" in words:
                x = float(words["X"])
            if "Y" in words:
                y = float(words["Y"])
        for token in ("seam travel", "lift", "lower"):
            if token in comment and x is not None:
                rows.append((token, round(x, 3), round(y, 3)))
                break
    return rows


def _layer_blob(text: str) -> list[str]:
    return [line for line in text.splitlines() if line.startswith(";LAYER_CHANGE") or line.startswith(";Z:")]


def measure(text: str, before_segs: list[dict] | None = None) -> dict:
    parsed = _parse_moves(text.splitlines(keepends=True), reset_type=False)
    audit = audit_pairs(parsed["segs"])
    thin = []
    skins = [s for s in parsed["segs"] if s["kind"] == "skin" and s["L"] > 0.4]
    by = defaultdict(list)
    for seg in skins:
        by[seg["layer"]].append(seg)
    outside = 0
    for group in by.values():
        for seg in group:
            mx = 0.5 * (seg["x0"] + seg["x1"])
            my = 0.5 * (seg["y0"] + seg["y1"])
            tx, ty = _unit(seg["x1"] - seg["x0"], seg["y1"] - seg["y0"])
            best = None
            for other in group:
                if other is seg:
                    continue
                hit = _project(mx, my, other)
                if hit is None:
                    continue
                dist, _, _ = hit
                if not 0.35 < dist < 4.2:
                    continue
                ox, oy = _unit(other["x1"] - other["x0"], other["y1"] - other["y0"])
                if abs(tx * ox + ty * oy) < 0.85:
                    continue
                thick = dist + 0.5 * (seg["w"] + other["w"])
                air = dist - 0.5 * (seg["w"] + other["w"])
                if best is None or dist < best[0]:
                    best = (dist, thick, air, seg["layer"])
            if best and best[1] < THICK_MAX:
                thin.append(best)
                if best[3] > 165:
                    outside += 1
    overlaps = [-item[2] for item in thin]
    flows = []
    feeds = []
    filament = 0.0
    for seg in parsed["segs"]:
        filament += seg["e"]
        if seg["e"] > 0 and seg["L"] > 0.2 and seg["f"] > 0:
            speed = seg["f"] / 60.0
            feeds.append(speed)
            flows.append((seg["e"] / seg["L"]) * parsed["area"] * speed)
    def pack(values):
        if not values:
            return {"n": 0}
        values = sorted(values)
        def pct(p):
            return round(values[min(len(values) - 1, int(p * (len(values) - 1)))], 4)
        return {"n": len(values), "p10": pct(0.1), "p50": pct(0.5), "p90": pct(0.9)}
    infill_changed = None
    if before_segs is not None:
        before = {(s["i"], round(s["x0"], 3), round(s["y0"], 3), round(s["x1"], 3), round(s["y1"], 3))
                  for s in before_segs if "infill" in s["type"].lower()}
        # Infill identity is checked on the original line text elsewhere.
        infill_changed = len(before)
    return {
        "thin_pairs": len(thin),
        "thin_pairs_after_layer_165": outside,
        "overlap_mm": pack(overlaps),
        "bonded_0.15": sum(1 for value in overlaps if value >= 0.15 - 1e-9),
        "bonded_0.23": sum(1 for value in overlaps if value >= TARGET - 1e-9),
        "filament_mm": round(filament, 2),
        "max_flow_mm3_s": None if not flows else round(max(flows), 3),
        "min_speed_mm_s": None if not feeds else round(min(feeds), 3),
        "below_10mm_s": sum(1 for speed in feeds if speed < 10.0 - 1e-6),
        "over_16.80": sum(1 for flow in flows if flow > FOREFOOT_FLOW_CAP + 0.05),
        "audit_angles": audit["by_angle"],
        "infill_segments_before": infill_changed,
    }


def envelope_growth(before: str, after: str) -> dict:
    """Signed growth of the exterior rim. The outward normal points away from the partner skin."""
    old = _parse_moves(before.splitlines(keepends=True), reset_type=False)["segs"]
    new = _parse_moves(after.splitlines(keepends=True), reset_type=False)["segs"]
    old_edges = defaultdict(list)
    new_edges = defaultdict(list)
    for seg in old:
        if seg["kind"] == "skin":
            old_edges[seg["layer"]].append(seg)
    for seg in new:
        if seg["kind"] == "skin":
            new_edges[seg["layer"]].append(seg)
    growths = []
    unmatched = 0
    for seg in new:
        if seg["kind"] != "skin" or seg["L"] < 0.4:
            continue
        mx = 0.5 * (seg["x0"] + seg["x1"])
        my = 0.5 * (seg["y0"] + seg["y1"])
        tx, ty = _unit(seg["x1"] - seg["x0"], seg["y1"] - seg["y0"])
        partner = None
        for other in new_edges.get(seg["layer"], []):
            if other is seg:
                continue
            hit = _project(mx, my, other)
            if hit is None:
                continue
            dist, qx, qy = hit
            if dist < 0.3 or dist > 4.5:
                continue
            ox, oy = _unit(other["x1"] - other["x0"], other["y1"] - other["y0"])
            if abs(tx * ox + ty * oy) < 0.85:
                continue
            if partner is None or dist < partner[0]:
                partner = (dist, qx, qy)
        if partner is None:
            continue
        ux, uy = _unit(mx - partner[1], my - partner[2])
        rx, ry = mx + ux * seg["w"] * 0.5, my + uy * seg["w"] * 0.5
        best = None
        for other in old_edges.get(seg["layer"], []):
            hit = _project(rx, ry, other)
            if hit is None:
                continue
            dist, qx, qy = hit
            if best is None or dist < best[0]:
                best = (dist, other, qx, qy)
        if best is None or best[0] > 1.0:
            unmatched += 1
            continue
        signed = (rx - best[2]) * ux + (ry - best[3]) * uy
        growths.append(signed - best[1]["w"] * 0.5)
    growths.sort()
    def pct(p):
        if not growths:
            return None
        return round(growths[min(len(growths) - 1, int(p * (len(growths) - 1)))], 4)
    return {
        "samples": len(growths),
        "unmatched": unmatched,
        "p50_mm": pct(0.5),
        "p99_mm": pct(0.99),
        "max_outward_mm": None if not growths else round(growths[-1], 4),
        "beyond_0.05_mm": sum(1 for value in growths if value > 0.05),
    }


def seam_delta(before: str, after: str) -> dict:
    a = _seam_commands(before)
    b = _seam_commands(after)
    n = min(len(a), len(b))
    moved = 0
    worst = 0.0
    for left, right in zip(a[:n], b[:n]):
        if left != right:
            moved += 1
            worst = max(worst, math.hypot(left[1] - right[1], left[2] - right[2]))
    layers = _layer_blob(before) != _layer_blob(after)
    return {
        "seam_commands": len(a),
        "moved": moved,
        "max_mm": round(worst, 4),
        "count_changed": len(a) != len(b),
        "layer_or_z_changed": layers,
    }


def _sparse_same(before: str, after: str) -> bool:
    def rows(text: str):
        out = []
        typ = ""
        for line in text.splitlines():
            if line.startswith(";TYPE:"):
                typ = line[6:].strip()
            elif typ == "Sparse infill" and (line.startswith("G0") or line.startswith("G1")):
                out.append(line)
        return out
    return rows(before) == rows(after)


def infill_delta(before: str, after: str) -> dict:
    def rows(text: str):
        out = []
        typ = ""
        for line in text.splitlines():
            if line.startswith(";TYPE:"):
                typ = line[6:].strip()
            if "infill" in typ.lower() and (line.startswith("G0") or line.startswith("G1")):
                out.append(line)
        return out
    a, b = rows(before), rows(after)
    changed = sum(1 for left, right in zip(a, b) if left != right)
    return {"before": len(a), "after": len(b), "changed_lines": changed + abs(len(a) - len(b))}


def bead_bond(text: str) -> dict:
    """Overlap of each interior bead against its two parallel skins, weaker side first."""
    parsed = _parse_moves(text.splitlines(keepends=True), reset_type=False)
    skins = defaultdict(list)
    beads = []
    for seg in parsed["segs"]:
        if seg["kind"] == "skin":
            skins[seg["layer"]].append(seg)
        if seg["type"] == "Gap infill" and seg["e"] > 0 and seg["L"] > 0.3:
            beads.append(seg)
    weaker = []
    flows = []
    area = math.pi * (0.875 ** 2)
    for bead in beads:
        if bead["f"] > 0 and bead["L"] > 0:
            flows.append((bead["e"] / bead["L"]) * area * bead["f"] / 60.0)
        mx = 0.5 * (bead["x0"] + bead["x1"])
        my = 0.5 * (bead["y0"] + bead["y1"])
        tx, ty = _unit(bead["x1"] - bead["x0"], bead["y1"] - bead["y0"])
        hits = []
        for skin in skins.get(bead["layer"], []):
            hit = _project(mx, my, skin)
            if hit is None or hit[0] > 3.0:
                continue
            ox, oy = _unit(skin["x1"] - skin["x0"], skin["y1"] - skin["y0"])
            if abs(tx * ox + ty * oy) < 0.8:
                continue
            hits.append(0.5 * (bead["w"] + skin["w"]) - hit[0])
        hits.sort(reverse=True)
        if hits:
            weaker.append(min(hits[:2]))
    weaker.sort()
    def pct(p):
        if not weaker:
            return None
        return round(weaker[min(len(weaker) - 1, int(p * (len(weaker) - 1)))], 3)
    return {
        "beads": len(beads),
        "weaker_p10_mm": pct(0.1),
        "weaker_p50_mm": pct(0.5),
        "weaker_min_mm": None if not weaker else round(weaker[0], 3),
        "below_0.15": sum(1 for value in weaker if value < 0.15),
        "below_0.23": sum(1 for value in weaker if value < 0.229),
        "bead_max_flow_mm3_s": None if not flows else round(max(flows), 2),
        "bead_min_speed_mm_s": None if not beads else round(min(bead["f"] for bead in beads) / 60.0, 2),
        "after_layer_165": sum(1 for bead in beads if bead["layer"] > 165),
    }


def run_case(name: str, seamed: str, dest: Path) -> dict:
    state, _ = assign_widening(seamed)
    widened, a_stats = apply_widening(state)
    beaded, b_stats = apply_beads(
        seamed, [p for p in state["pairs"] if p["need"] > 1e-6], state["parsed"]["segs"], state["parsed"]["area"],
    )
    # Beads only where A's emitted geometry is still short of 0.23 mm.
    widened_parsed = _parse_moves(widened.splitlines(keepends=True), reset_type=False)
    remainder = plan(widened_parsed["segs"], protected_points(widened.splitlines(keepends=True)))
    combined_beads, ab_stats = apply_beads(
        widened, [p for p in remainder["pairs"] if p["need"] > 1e-6], widened_parsed["segs"], widened_parsed["area"],
    )
    prod, prod_stats = forefoot_cura_bond(seamed)
    files = {
        "strategy_a": widened,
        "strategy_b": beaded,
        "strategy_a_then_b": combined_beads,
        "production_bond": prod,
    }
    report = {
        "a_plan": a_stats,
        "b_plan": b_stats,
        "ab_plan": ab_stats,
        "production_stats": {k: prod_stats.get(k) for k in ("applied", "last_layer", "widened", "added_e", "reason") if k in prod_stats or True},
        "variants": {},
    }
    base_measure = measure(seamed)
    report["seamed"] = base_measure
    for label, body in files.items():
        path = dest / f"{name}_{label}.gcode"
        path.write_text(body)
        row = {
            "measure": measure(body),
            "bead_bond": bead_bond(body),
            "g5": g5(path),
            "seam_vs_seamed": seam_delta(seamed, body),
            "infill_vs_seamed": infill_delta(seamed, body),
            "sparse_infill_same": _sparse_same(seamed, body),
            "envelope": envelope_growth(seamed, body),
            "bytes": path.stat().st_size,
        }
        report["variants"][label] = row
        print(
            name, label, "G5", row["g5"]["result"], row["g5"]["counts"],
            "bonded", row["measure"]["bonded_0.23"], "/", row["measure"]["thin_pairs"],
            "seam", row["seam_vs_seamed"]["moved"],
            "outward", row["envelope"]["max_outward_mm"],
            flush=True,
        )
    report["production_stats"] = {
        "applied": prod_stats.get("applied"),
        "last_layer": prod_stats.get("last_layer"),
        "widened": prod_stats.get("widened"),
        "added_e": prod_stats.get("added_e"),
        "reason": prod_stats.get("reason"),
    }
    return report


def prepare(path: Path) -> str:
    text = path.read_text(errors="replace")
    seamed, _counts = seam(text, retract_min_mm=2.0, skip_infill_travel=True, g2b_anchor=True)
    return seamed


def main() -> None:
    GCODE.mkdir(parents=True, exist_ok=True)
    report = {"spacing": verify_spacing()}
    print("spacing ok", report["spacing"]["max_normal_length_error_mm"], flush=True)
    if REF_EFIX.is_file():
        ref_segs = _parse_moves(REF_EFIX.read_text(errors="replace").splitlines(keepends=True), reset_type=False)["segs"]
        report["reference_spacing_audit"] = audit_pairs(ref_segs)
        print("audit", {k: v["virtual_by_S_mm"] for k, v in report["reference_spacing_audit"]["by_angle"].items()}, flush=True)
        print("seam+strategies reference", flush=True)
        report["reference"] = run_case("reference", prepare(REF_EFIX), GCODE)
        if REF_FINAL.is_file():
            report["shipped_final_g5"] = g5(REF_FINAL)
    cases = {
        "short_thin_80": Path("/tmp/arch/coupon_short_thin_baseline/after_efix.gcode"),
        "long_thin_240": Path("/tmp/arch/coupon_long_thin_baseline/after_efix.gcode"),
        "wedge": Path("/tmp/arch/coupon_wedge_baseline/after_efix.gcode"),
        "arch": Path("/tmp/arch/coupon_arch_baseline/after_efix.gcode"),
    }
    for angle in (0, 30, 45, 60, 90):
        cases[f"thin_{angle}"] = Path(f"/tmp/machine-frame/thin_{angle}/after_efix.gcode")
        cases[f"thick_{angle}"] = Path(f"/tmp/machine-frame/thick_{angle}/after_efix.gcode")
    report["cases"] = {}
    for name, path in cases.items():
        if not path.is_file():
            report["cases"][name] = {"missing": str(path)}
            continue
        print("case", name, flush=True)
        report["cases"][name] = run_case(name, prepare(path), GCODE)
    dest = OUT / "results.json"
    dest.write_text(json.dumps(report, indent=2))
    print("wrote", dest, flush=True)


if __name__ == "__main__":
    main()
