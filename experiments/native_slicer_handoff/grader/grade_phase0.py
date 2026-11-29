#!/usr/bin/env python3
"""Independent grade of Phase 0 at 876a618.

Reads the extracted references and the public ramp. Imports the belt gate
read-only. Does not modify gates, references, server code, or G-code in the
repository. Rewritten G-code used as a negative control stays under /tmp.
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import math
import re
import subprocess
import sys
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[3]
HEAD = "876a6183ccee97c10b3cde2ceec84436f86d9e8f"
BASE = "e4e5776c03046707ebe244f60ee11221abad12d2"
REF = Path("/tmp/vertexslice-native-references")
V3 = REF / "VertexSlice_ApexCore_Gyroid_Ramp_v3_CuraSpeeds.gcode"
V2 = REF / "VertexSlice_ApexCore_Gyroid_1p5_to_10mm_Ramp_v2.gcode"
INSOLE_G = REF / "ApexCore_Single_Insole_Gyroid_Test.gcode"
INSOLE_STL = REF / "ApexCore_Single_Insole.stl"
CURA = REF / "cura_reference_1mm.gcode"
PUBLIC = ROOT / "experiments/native_slicer_handoff/references/approved_ramp_v3.gcode"
GATE = ROOT / "validation/belt_gcode_gate.py"
OUT = Path("/tmp/phase0_independent_grade.json")
TMP = Path("/tmp/vertexslice-independent-grade")

H = 0.46
SQRT2 = math.sqrt(2.0)
DZ_NOM = SQRT2 * H
NOZZLE_R = 0.5
FILAMENT_AREA = math.pi * (1.75 / 2.0) ** 2
AXIS = re.compile(r"([XYZEF])(-?(?:\d+\.?\d*|\.\d+))")
WIDTH_RE = re.compile(r";WIDTH:([0-9.]+)")
EXPECTED = {
    "VertexSlice_ApexCore_Gyroid_Ramp_v3_CuraSpeeds.gcode": "7e2c14fab60ffc1e4c8213fa89a2fee3f204ea7ba14da446c7137cf452b4bbf9",
    "ApexCore_Single_Insole.stl": "8eabb8d5e04835d4ee9ee291d4d4c88ada71ab92ea1e8be7fe9c6dd875318649",
    "ApexCore_Single_Insole_Gyroid_Test.gcode": "59885df7853a3995e254f243434e7d2b012e1a86b6773693e53b0651e23bd508",
    "cura_reference_1mm.gcode": "3e544589242dc280d17a3b1ec71a09b23a926a7f3f24d0f4beb521c1effdc59a",
    "VertexSlice_ApexCore_Gyroid_1p5_to_10mm_Ramp_v2.gcode": "95994d1a6dcfba9ea480e8d2d813bf9535f1f27a55c37e0782ad938d057aab15",
}
PUBLIC_SHA = "3425054763c89875b60770da70ac0e2c704153c1aa58c7520adf7e8aee562afa"


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def area(w: float, h: float = H) -> float:
    return h * (w - h) + math.pi * h * h / 4.0


def flow(w: float, speed: float, h: float = H) -> float:
    return area(w, h) * speed


def summarize(values) -> dict | None:
    if not values:
        return None
    arr = np.asarray(values, dtype=float)
    return {
        "n": int(arr.size),
        "min": float(arr.min()),
        "p50": float(np.median(arr)),
        "max": float(arr.max()),
        "mean": float(arr.mean()),
    }


def seg_dist(a, b, c, d) -> float:
    """Minimum distance between 2D segments ab and cd."""
    ax, ay = a
    bx, by = b
    cx, cy = c
    dx, dy = d
    d1x, d1y = bx - ax, by - ay
    d2x, d2y = dx - cx, dy - cy
    rx, ry = ax - cx, ay - cy
    aa = d1x * d1x + d1y * d1y
    e = d2x * d2x + d2y * d2y
    f = d2x * rx + d2y * ry
    eps = 1e-18

    def clamp(t):
        return 0.0 if t < 0.0 else 1.0 if t > 1.0 else t

    if aa <= eps and e <= eps:
        s = t = 0.0
    elif aa <= eps:
        s, t = 0.0, clamp(f / e)
    elif e <= eps:
        t, s = 0.0, clamp(-(d1x * rx + d1y * ry) / aa)
    else:
        b_ = d1x * d2x + d1y * d2y
        c_ = d1x * rx + d1y * ry
        denom = aa * e - b_ * b_
        s = clamp((b_ * f - c_ * e) / denom) if denom > eps else 0.0
        t = (b_ * s + f) / e
        if t < 0.0:
            t = 0.0
            s = clamp(-c_ / aa)
        elif t > 1.0:
            t = 1.0
            s = clamp((b_ - c_) / aa)
    px, py = ax + d1x * s, ay + d1y * s
    qx, qy = cx + d2x * t, cy + d2y * t
    return math.hypot(px - qx, py - qy)


def seg_intersect(a, b, c, d, tol=1e-4) -> bool:
    """Proper crossing: both parameters strictly inside (tol, 1-tol)."""
    ax, ay = a
    bx, by = b
    cx, cy = c
    dx, dy = d
    rx, ry = bx - ax, by - ay
    sx, sy = dx - cx, dy - cy
    den = rx * sy - ry * sx
    if abs(den) < 1e-12:
        return False
    qpx, qpy = cx - ax, cy - ay
    t = (qpx * sy - qpy * sx) / den
    u = (qpx * ry - qpy * rx) / den
    return tol < t < 1.0 - tol and tol < u < 1.0 - tol


def self_check() -> None:
    assert abs(seg_dist((0, 0), (10, 0), (0, 0.62), (10, 0.62)) - 0.62) < 1e-12
    assert seg_dist((0, 0), (1, 1), (0, 1), (1, 0)) < 1e-9
    q = flow(1.40, 60.0)
    assert abs(q - 35.915415082494) < 1e-9, q
    assert q > 35.0
    assert flow(1.20, 60.0) > 27.50
    assert flow(1.09372, 60.0) < 27.50
    half = (1.0 / 2.0) / SQRT2
    hyp = math.hypot(1.0, DZ_NOM)
    chord = hyp * (half / DZ_NOM)
    assert abs(half - 0.35355339059327373) < 1e-12
    assert abs(chord - 0.6483584040002931) < 1e-12
    # Machine ΔY is the physical distance: Y = √2 z, Z = y + z.
    d = 0.77
    dy = -d / SQRT2
    dz = d / SQRT2
    assert abs(math.hypot(dy, dz) - d) < 1e-12
    a = (140.0, 0.090)
    edge0, edge1 = (157.5, 13.229), (122.5, 13.229)
    mid = (140.0, 13.229)
    assert seg_intersect(a, mid, edge0, edge1) is False
    assert seg_intersect(a, (140.0, 15.229), edge0, edge1) is True


def cmds_of(path: Path) -> list[str]:
    out = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        cmd = line.split(";", 1)[0].strip()
        if cmd:
            out.append(cmd)
    return out


def parse_ramp(path: Path) -> dict:
    layers = []
    cur = None
    width = None
    feature = None
    x = y = z = None
    feed = None
    abs_e = True
    e_abs = 0.0
    seen_end = False

    def close():
        nonlocal cur
        if cur is not None:
            layers.append(cur)
            cur = None

    for lineno, raw in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
        if raw.startswith("; EXECUTABLE_BLOCK_END"):
            seen_end = True
        if raw.startswith(";LAYER_CHANGE") or raw.startswith(";LAYER:"):
            close()
            cur = {
                "index": len(layers) + 1,
                "line": lineno,
                "z_comment": None,
                "station": None,
                "thickness": None,
                "region": None,
                "moves": [],
            }
            continue
        if cur is not None and raw.startswith(";Z:"):
            try:
                cur["z_comment"] = float(raw.split(":", 1)[1])
            except ValueError:
                pass
            continue
        mstat = re.search(r"PHYSICAL_RAMP_STATION=([0-9.]+)\s+THICKNESS=([0-9.]+)\s+(SOLID|SPARSE)", raw)
        if mstat and cur is not None:
            cur["station"] = float(mstat.group(1))
            cur["thickness"] = float(mstat.group(2))
            cur["region"] = mstat.group(3)
            continue
        if raw.startswith(";TYPE:"):
            feature = raw[len(";TYPE:"):].strip()
            continue
        mw = WIDTH_RE.match(raw.strip())
        if mw:
            width = float(mw.group(1))
            continue
        cmd = raw.split(";", 1)[0].strip()
        if not cmd:
            continue
        code = cmd.split()[0].upper()
        axes = {m.group(1): float(m.group(2)) for m in AXIS.finditer(cmd)}
        if code == "M82":
            abs_e = True
            continue
        if code == "M83":
            abs_e = False
            continue
        if code == "G92" and "E" in axes:
            e_abs = axes["E"]
            continue
        if code in ("G0", "G1") and "F" in axes and not any(k in axes for k in "XYZE"):
            feed = axes["F"]
            continue
        if code in ("G0", "G1") and any(k in axes for k in "XYZE"):
            nx, ny, nz = x, y, z
            if "X" in axes:
                nx = axes["X"]
            if "Y" in axes:
                ny = axes["Y"]
            if "Z" in axes:
                nz = axes["Z"]
            if "F" in axes:
                feed = axes["F"]
            de = None
            if "E" in axes:
                if abs_e:
                    de = axes["E"] - e_abs
                    e_abs = axes["E"]
                else:
                    de = axes["E"]
                    e_abs += de
            move = {
                "line": lineno,
                "x0": x, "y0": y, "z0": z,
                "x1": nx, "y1": ny, "z1": nz,
                "e": de,
                "f": feed,
                "feature": feature,
                "width": width,
                "has": "".join(k for k in "XYZE" if k in axes),
                "raw": cmd,
            }
            if cur is not None and not seen_end:
                cur["moves"].append(move)
            x, y, z = nx, ny, nz
    close()
    return {"layers": layers}


def extrusion_key(m) -> tuple | None:
    if m.get("e") is None or m["e"] <= 0.01 or m["x0"] is None:
        return None
    if "X" not in m["has"] and "Y" not in m["has"]:
        return None
    return (round(m["x0"], 5), round(m["y0"], 5), round(m["x1"], 5), round(m["y1"], 5), round(m["e"], 6), round(m["f"] or 0, 3))


def belt_bead_covering_seam(layer) -> dict | None:
    """Outer-wall segment at the belt edge that covers X=140."""
    found = None
    span = []
    for m in layer["moves"]:
        if m.get("feature") != "Outer wall" or m.get("e") is None or m["e"] <= 0.01 or m["x0"] is None:
            continue
        y_mean = (m["y0"] + m["y1"]) / 2.0
        if abs(y_mean - 0.090) > 0.05 or abs(m["y1"] - m["y0"]) > 0.05:
            continue
        lo, hi = sorted((m["x0"], m["x1"]))
        span.append((lo, hi, m["width"]))
        if lo - 1e-6 <= 140.0 <= hi + 1e-6:
            found = {"width": m["width"], "x0": lo, "x1": hi, "y": y_mean}
    if found is None and span:
        lo = min(s[0] for s in span)
        hi = max(s[1] for s in span)
        found = {"width": span[-1][2], "x0": lo, "x1": hi, "y": 0.090, "covers_seam": False}
    elif found is not None:
        found["covers_seam"] = True
        found["span0"] = min(s[0] for s in span)
        found["span1"] = max(s[1] for s in span)
    return found


def along_belt_half_width(w: float) -> float:
    """Report model: a bead of width w running along X extends (w/2)/√2 along the belt."""
    return (w / 2.0) / SQRT2


def capsule_extent(w: float, h: float = H) -> float:
    """Rounded-rectangle bead extent along +y_along from the centerline.

    The cross-section is a stadium of radius h/2 whose core runs along the
    in-layer width direction u = (-1/√2, 1/√2) in (y_along, z_height).
    """
    core = max(w - h, 0.0) / 2.0
    return core / SQRT2 + h / 2.0


def chord_contact_length(w: float, dz: float) -> tuple[float, float, float]:
    """Return pure-Z contact, chord path length, and chord contact, report model."""
    half = along_belt_half_width(w)
    pure = min(half, abs(dz))
    hyp = math.hypot(w, dz)
    chord = hyp * (pure / abs(dz)) if abs(dz) > 1e-12 else 0.0
    return pure, hyp, chord


def catalog_advances(path: Path, parsed) -> list[dict]:
    """Every bare G1 Z, with the proposed chord and the bead it would drag through."""
    width = 1.0
    x = y = z = None
    seen_ext = False
    rows = []
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    parsed_cmds = []
    for raw in lines:
        mw = WIDTH_RE.match(raw.strip())
        cmd = raw.split(";", 1)[0].strip()
        axes = {m.group(1): float(m.group(2)) for m in AXIS.finditer(cmd)} if cmd else {}
        code = cmd.split()[0].upper() if cmd else ""
        parsed_cmds.append((cmd, code, axes, mw))

    for i, (cmd, code, axes, mw) in enumerate(parsed_cmds):
        if mw:
            width = float(mw.group(1))
        z_only = code == "G1" and "Z" in axes and not any(k in axes for k in "XYE")
        if z_only:
            no_later = True
            for cmd2, code2, a2, _mw2 in parsed_cmds[i + 1:]:
                if code2 not in ("G0", "G1"):
                    continue
                is_ext = "E" in a2 and a2["E"] > 0.01 and ("X" in a2 or "Y" in a2)
                if is_ext:
                    break
                if ("X" in a2 or "Y" in a2) and "E" not in a2 and "Z" not in a2:
                    no_later = False
                    break
            w_chord = max(width, 0.5)
            z_after = axes["Z"]
            dz = None if z is None else z_after - z
            layer_left = len(rows)  # 0 for the first advance
            bead = None
            if layer_left >= 1:
                bead = belt_bead_covering_seam(parsed["layers"][layer_left - 1])
            w_bead = None if bead is None else bead["width"]
            pure = hyp = chord = None
            pure_same = chord_same = None
            ret_gap = ret_nozzle = None
            inside = None
            if dz is not None and w_bead:
                half = along_belt_half_width(w_bead)
                pure = min(half, abs(dz))
                hyp = math.hypot(w_chord, dz)
                chord = hyp * (pure / abs(dz)) if abs(dz) > 1e-12 else 0.0
                ret_gap = abs(dz) - half
                ret_nozzle = abs(dz) - half - NOZZLE_R
            if dz is not None:
                pure_same, _hyp_same, chord_same = chord_contact_length(w_chord, dz)
            if bead is not None and dz is not None:
                x_end = (x if x is not None else 140.0) + w_chord
                span0 = bead.get("span0", bead["x0"])
                span1 = bead.get("span1", bead["x1"])
                inside = span0 - 1e-6 <= (x or 140.0) and x_end <= span1 + 1e-6
            clears = False
            if bead is None:
                clears = True  # nothing deposited yet
            elif chord is not None and chord <= 1e-6 and ret_nozzle is not None and ret_nozzle > 0:
                clears = True
            rows.append({
                "i": len(rows) + 1,
                "line": i + 1,
                "x": x,
                "y": y,
                "z_before": z,
                "z_after": z_after,
                "dz": dz,
                "feed": axes.get("F"),
                "r3_counts": bool(seen_ext),
                "w_chord": w_chord,
                "w_bead": w_bead,
                "no_later_travel": no_later,
                "no_prior_bead": bead is None,
                "bead_covers_chord_x": inside,
                "pure_z_contact_mm": pure,
                "chord_length_mm": hyp,
                "chord_contact_mm": chord,
                "same_w_pure_z_contact_mm": pure_same,
                "same_w_chord_contact_mm": chord_same,
                "return_center_gap_mm": ret_gap,
                "return_nozzle_gap_mm": ret_nozzle,
                "clears_throughout": clears,
            })
        if code in ("G0", "G1"):
            if "X" in axes:
                x = axes["X"]
            if "Y" in axes:
                y = axes["Y"]
            if "Z" in axes:
                z = axes["Z"]
            de = axes.get("E")
            if de is not None and de > 0.01 and ("X" in axes or "Y" in axes):
                seen_ext = True
    return rows


def wall_overlap(parsed) -> dict:
    vals = []
    physical = []
    for layer in parsed["layers"]:
        grouped = {"X": defaultdict(list), "Y": defaultdict(list)}
        for m in layer["moves"]:
            if m.get("feature") not in ("Outer wall", "Inner wall", "Gap infill"):
                continue
            if m.get("e") is None or m["e"] <= 0.01 or m["x0"] is None or not m.get("width"):
                continue
            dx = abs(m["x1"] - m["x0"])
            dy = abs(m["y1"] - m["y0"])
            if dx > 5 and dy < 0.05:
                grouped["Y"][round(m["y0"], 3)].append(m["width"])
            elif dy > 0.2 and dx < 0.05:
                grouped["X"][round(m["x0"], 3)].append(m["width"])
        for axis, groups in grouped.items():
            pos = sorted(groups)
            for p0, p1 in zip(pos, pos[1:]):
                gap = p1 - p0
                if gap < 1e-6 or gap >= 1.2:
                    continue
                w0 = sum(groups[p0]) / len(groups[p0])
                w1 = sum(groups[p1]) / len(groups[p1])
                vals.append((w0 + w1) / 2.0 - gap)
                # Physical distance equals the machine gap. Check one conversion.
                physical.append(abs(math.hypot(gap / SQRT2, gap / SQRT2) - gap))
    return {
        "n": len(vals),
        "overlap": summarize(vals),
        "max_abs_machine_gap_minus_physical_mm": max(physical) if physical else None,
    }


def chains_of(segments, tol=0.05):
    """Join segments whose endpoints lie within tol. Direct search, no grid rounding."""
    n = len(segments)
    parent = list(range(n))

    def find(a):
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    def union(a, b):
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    for i in range(n):
        a, b, _w = segments[i]
        for j in range(i + 1, n):
            c, d, _w2 = segments[j]
            if (
                math.hypot(a[0] - c[0], a[1] - c[1]) <= tol
                or math.hypot(a[0] - d[0], a[1] - d[1]) <= tol
                or math.hypot(b[0] - c[0], b[1] - c[1]) <= tol
                or math.hypot(b[0] - d[0], b[1] - d[1]) <= tol
            ):
                union(i, j)
    groups = defaultdict(list)
    for i in range(n):
        groups[find(i)].append(i)
    return list(groups.values())


def gyroid_metrics(parsed) -> dict:
    chain_overlaps = []
    chain_dists = []
    spacing = []
    adjacent = []
    for li, layer in enumerate(parsed["layers"]):
        if layer.get("region") != "SPARSE":
            continue
        gyro = []
        walls = []
        for m in layer["moves"]:
            if m.get("e") is None or m["e"] <= 0.01 or m["x0"] is None or not m.get("width"):
                continue
            seg = ((m["x0"], m["y0"]), (m["x1"], m["y1"]), m["width"])
            if m.get("feature") == "Sparse infill":
                gyro.append(seg)
            elif m.get("feature") == "Inner wall":
                walls.append(seg)
        if gyro and walls:
            chains = chains_of(gyro)
            for chain in chains:
                best = None
                bw = bg = None
                for j in chain:
                    a, b, wg = gyro[j]
                    for c, d, ww in walls:
                        dist = seg_dist(a, b, c, d)
                        if best is None or dist < best:
                            best, bw, bg = dist, ww, wg
                chain_overlaps.append((bg + bw) / 2.0 - best)
                chain_dists.append(best)
            if layer["index"] in (36, 100, 146):
                mids = []
                for chain in chains:
                    xs = []
                    for j in chain:
                        a, b, _w = gyro[j]
                        xs.extend((a[0], b[0]))
                    mids.append(sum(xs) / len(xs))
                mids.sort()
                gaps = [b - a for a, b in zip(mids, mids[1:]) if 0.3 < b - a < 12]
                if gaps:
                    spacing.append({
                        "layer": layer["index"],
                        "n_chains": len(mids),
                        "median_x_gap": float(np.median(gaps)),
                        "min_x_gap": min(gaps),
                    })
        if li + 1 < len(parsed["layers"]) and parsed["layers"][li + 1].get("region") == "SPARSE":
            nxt = []
            for m in parsed["layers"][li + 1]["moves"]:
                if m.get("feature") == "Sparse infill" and m.get("e") and m["e"] > 0.01 and m["x0"] is not None and m.get("width"):
                    nxt.append(((m["x0"], m["y0"]), (m["x1"], m["y1"]), m["width"]))
            for a, b, wg in (s for k, s in enumerate(gyro) if k % 2 == 0):
                best = None
                bw = None
                ax0, ax1 = (a[0], b[0]) if a[0] <= b[0] else (b[0], a[0])
                ay0, ay1 = (a[1], b[1]) if a[1] <= b[1] else (b[1], a[1])
                for c, d, ww in nxt:
                    if ax1 < min(c[0], d[0]) - 12 or max(c[0], d[0]) < ax0 - 12:
                        continue
                    if ay1 < min(c[1], d[1]) - 12 or max(c[1], d[1]) < ay0 - 12:
                        continue
                    dist = seg_dist(a, b, c, d)
                    if best is None or dist < best:
                        best, bw = dist, ww
                if best is None:
                    continue
                adjacent.append((wg + bw) / 2.0 - best)
    adj = np.asarray(adjacent, dtype=float)
    return {
        "n_chains": len(chain_overlaps),
        "chain_overlap": summarize(chain_overlaps),
        "chain_distance": summarize(chain_dists),
        "chain_all_within_0_230_pm_0_02": all(abs(v - 0.230) <= 0.02 + 1e-9 for v in chain_overlaps),
        "x_spacing": spacing,
        "adjacent_n": int(adj.size),
        "adjacent_overlap": summarize(adjacent),
        "adjacent_positive_fraction": float(np.mean(adj > 0)) if adj.size else None,
        "adjacent_min": float(adj.min()) if adj.size else None,
    }


def swept_and_surface(parsed) -> dict:
    classes = Counter()
    bands = Counter()
    prev_hits = 0
    prev_walls = []
    top_hits = []
    side_hits = []
    for layer in parsed["layers"]:
        deposited = []
        for m in layer["moves"]:
            if m["x0"] is None:
                continue
            a = (m["x0"], m["y0"])
            b = (m["x1"], m["y1"])
            extrude = m.get("e") is not None and m["e"] > 0.01
            travel = (not extrude) and ("X" in m["has"] or "Y" in m["has"]) and (abs(a[0] - b[0]) + abs(a[1] - b[1]) > 1e-6)
            if travel:
                kind = "clear"
                worst_feat = None
                best_outer = None
                for c, d, w, feat in deposited:
                    dist = seg_dist(a, b, c, d)
                    limit = NOZZLE_R + w / 2.0
                    proper = seg_intersect(a, b, c, d)
                    ab = math.hypot(b[0] - a[0], b[1] - a[1])
                    cd = math.hypot(d[0] - c[0], d[1] - c[1])
                    cross = abs((b[0] - a[0]) * (d[1] - c[1]) - (b[1] - a[1]) * (d[0] - c[0]))
                    collinear = cross < 1e-3 * (ab * cd + 1e-9)
                    overlaps = False
                    if collinear and ab > 1e-6 and cd > 1e-6:
                        ux, uy = (b[0] - a[0]) / ab, (b[1] - a[1]) / ab
                        ts = sorted((0.0, ab, ux * (c[0] - a[0]) + uy * (c[1] - a[1]), ux * (d[0] - a[0]) + uy * (d[1] - a[1])))
                        overlaps = ts[2] - ts[1] > 0.05
                    interior = dist
                    if ab > 0.3:
                        ux, uy = (b[0] - a[0]) / ab, (b[1] - a[1]) / ab
                        interior = seg_dist((a[0] + 0.15 * ux, a[1] + 0.15 * uy), (b[0] - 0.15 * ux, b[1] - 0.15 * uy), c, d)
                    rank = {"clear": 0, "endpoint_or_touch": 1, "swept_nozzle": 2, "collinear_envelope": 3, "centerline_crossing": 4}
                    if proper and not collinear:
                        this = "centerline_crossing"
                    elif collinear and overlaps and dist < limit:
                        this = "collinear_envelope"
                    elif interior < limit:
                        this = "swept_nozzle"
                    elif dist < 0.05:
                        this = "endpoint_or_touch"
                    else:
                        this = "clear"
                    if rank[this] > rank[kind]:
                        kind = this
                        worst_feat = feat
                    if feat == "Outer wall" and (best_outer is None or dist < best_outer[0]):
                        best_outer = (dist, (c[1] + d[1]) / 2.0, w, this)
                for c, d, w, feat in prev_walls:
                    if seg_dist(a, b, c, d) < NOZZLE_R + w / 2.0:
                        prev_hits += 1
                        break
                classes[f"{kind}|{worst_feat or 'none'}"] += 1
                if best_outer and best_outer[0] < NOZZLE_R + best_outer[2] / 2.0:
                    ys = [(p[1] + q[1]) / 2.0 for p, q, _w, f in deposited if f == "Outer wall"]
                    top = max(ys) if ys else 0.0
                    y = best_outer[1]
                    if y < 0.25:
                        bands["belt"] += 1
                    elif y > top - 0.15:
                        bands["top"] += 1
                        top_hits.append({"layer": layer["index"], "y": y, "class": best_outer[3]})
                    else:
                        bands["side"] += 1
                        side_hits.append({"layer": layer["index"], "y": y, "top": top})
            if extrude and m.get("width") and m.get("feature") in ("Outer wall", "Inner wall", "Sparse infill", "Gap infill"):
                deposited.append((a, b, m["width"], m.get("feature")))
        prev_walls = [t for t in deposited if t[3] in ("Outer wall", "Inner wall")]
    return {
        "classes": dict(classes),
        "outer_bands": dict(bands),
        "top_hits": top_hits[:8],
        "side_hits": side_hits[:8],
        "previous_layer_inplane_hits": prev_hits,
    }


def last_top_edge(parsed):
    layer = parsed["layers"][-1]
    top = None
    for m in layer["moves"]:
        if m.get("feature") != "Outer wall" or m.get("e") is None or m["e"] <= 0.01 or m["x0"] is None:
            continue
        if abs(m["x1"] - m["x0"]) > 5 and abs(m["y1"] - m["y0"]) < 0.05:
            if top is None or m["y0"] > top["y0"]:
                top = m
    return top


def crossing_control(parsed) -> dict:
    top = last_top_edge(parsed)
    a = (top["x0"], top["y0"])
    b = (top["x1"], top["y1"])
    mid = ((a[0] + b[0]) / 2.0, (a[1] + b[1]) / 2.0)
    start = (140.0, 0.090)
    ends = seg_intersect(start, mid, a, b)
    crosses = seg_intersect(start, (140.0, top["y0"] + 2.0), a, b)
    # Swept interior of the end-on-edge travel against the top segment.
    ab = math.hypot(mid[0] - start[0], mid[1] - start[1])
    ux, uy = (mid[0] - start[0]) / ab, (mid[1] - start[1]) / ab
    a2 = (start[0] + 0.15 * ux, start[1] + 0.15 * uy)
    b2 = (mid[0] - 0.15 * ux, mid[1] - 0.15 * uy)
    interior = seg_dist(a2, b2, a, b)
    limit = NOZZLE_R + (top.get("width") or 1.0) / 2.0
    return {
        "top_edge": [list(a), list(b)],
        "end_on_edge_is_proper_crossing": ends,
        "past_edge_by_2mm_is_proper_crossing": crosses,
        "end_on_edge_interior_distance_mm": interior,
        "end_on_edge_swept_limit_mm": limit,
        "end_on_edge_is_interior_swept_hit": interior < limit,
    }


def seam_report(parsed) -> dict:
    bad = []
    n = 0
    for layer in parsed["layers"]:
        outer = [m for m in layer["moves"] if m.get("feature") == "Outer wall" and m.get("e") and m["e"] > 0.01 and m["x0"] is not None]
        if not outer:
            continue
        n += 1
        start = (outer[0]["x0"], outer[0]["y0"])
        end = (outer[-1]["x1"], outer[-1]["y1"])
        ys = [m["y0"] for m in outer] + [m["y1"] for m in outer]
        top = max(ys)
        ok = abs(start[0] - 140) <= 0.02 and abs(start[1] - 0.090) <= 0.02 and abs(end[0] - 140) <= 0.02 and abs(end[1] - 0.090) <= 0.02
        near_top = abs(start[1] - top) <= 0.05
        if not ok or near_top:
            bad.append({"layer": layer["index"], "start": start, "end": end, "top": top})
    return {"n_outer_loops": n, "n_bad": len(bad), "bad": bad[:6]}


def flow_and_efix(parsed) -> dict:
    peak = None
    narrow = 0
    n_ext = 0
    ratios = {"X": [], "Y": [], "diag": []}
    for layer in parsed["layers"]:
        for m in layer["moves"]:
            if m.get("e") is None or m["e"] <= 0.01 or m["x0"] is None or not m.get("width"):
                continue
            if "X" not in m["has"] and "Y" not in m["has"]:
                continue
            n_ext += 1
            length = math.hypot(m["x1"] - m["x0"], m["y1"] - m["y0"])
            if length < 1e-6:
                continue
            speed = (m["f"] or 0) / 60.0
            q = flow(m["width"], speed)
            if m["width"] < H:
                narrow += 1
            if peak is None or q > peak["q"]:
                peak = {"q": q, "w": m["width"], "speed": speed, "layer": layer["index"], "feature": m.get("feature")}
            e_per_l = m["e"] / length
            pred = area(m["width"]) / FILAMENT_AREA
            dx = abs(m["x1"] - m["x0"])
            dy = abs(m["y1"] - m["y0"])
            if dy < 0.02 * max(dx, 1e-9):
                ratios["X"].append(e_per_l / pred)
            elif dx < 0.02 * max(dy, 1e-9):
                ratios["Y"].append(e_per_l / pred)
            else:
                ratios["diag"].append(e_per_l / pred)
    return {
        "n_extrusions": n_ext,
        "narrow": narrow,
        "peak": peak,
        "e_over_prediction": {k: summarize(v) for k, v in ratios.items()},
    }


def layer_z_errors(parsed) -> dict:
    errs = []
    zs = []
    for layer in parsed["layers"]:
        zc = layer["z_comment"]
        if zc is None:
            continue
        pred = round(layer["index"] * DZ_NOM, 3)
        errs.append(abs(zc - pred))
        zs.append(zc)
    return {"n": len(errs), "max_abs_error": max(errs) if errs else None, "first": zs[0] if zs else None, "last": zs[-1] if zs else None}


def gyroid_fit(parsed) -> dict:
    train = []
    hold = []
    stated = []
    for layer in parsed["layers"]:
        if layer.get("region") != "SPARSE" or layer["z_comment"] is None:
            continue
        z_m = layer["z_comment"]
        bucket = hold if layer["index"] % 5 == 0 else train
        for m in layer["moves"]:
            if m.get("feature") != "Sparse infill" or not m.get("e") or m["e"] <= 0 or m["x0"] is None:
                continue
            xm = (m["x0"] + m["x1"]) / 2.0
            ym = (m["y0"] + m["y1"]) / 2.0
            # Solid part frame: x across, y along the belt, z height.
            x = xm - 140.0
            z_h = ym / SQRT2
            y_a = z_m - z_h
            bucket.append((x, z_h, y_a))
            stated.append((x, y_a, z_h))
    train = np.asarray(train[::3], dtype=float)
    hold = np.asarray(hold[::2], dtype=float)
    stated = np.asarray(stated[::3], dtype=float)
    k_sub = 2.0 * math.pi / 4.2
    xs, ys, zs = stated[:, 0], stated[:, 1], stated[:, 2]
    f_sub = np.sin(k_sub * xs) * np.cos(k_sub * ys) + np.sin(k_sub * ys) * np.cos(k_sub * zs) + np.sin(k_sub * zs) * np.cos(k_sub * xs)

    def score(pts, per, phase, rot, scale, fname):
        # Search frame used by the Phase 0 script: x, y=height, z=along.
        x, y, z = pts[:, 0], pts[:, 1], pts[:, 2]
        ang = math.radians(rot)
        xr = x * math.cos(ang) - y * math.sin(ang)
        yr = x * math.sin(ang) + y * math.cos(ang)
        k = 2.0 * math.pi / per
        X = k * xr * scale[0] + phase[0]
        Y = k * yr * scale[1] + phase[1]
        Z = k * z * scale[2] + phase[2]
        if fname == "gyroid":
            val = np.sin(X) * np.cos(Y) + np.sin(Y) * np.cos(Z) + np.sin(Z) * np.cos(X)
        else:
            val = np.cos(X) + np.cos(Y) + np.cos(Z)
        return np.abs(val)

    best = None
    phases = (0.0, math.pi / 2.0)
    for per in (4.0, 6.0, 8.0, 10.0):
        for px in phases:
            for py in phases:
                for pz in phases:
                    for rot in (0.0, 45.0):
                        for scale in ((1, 1, 1), (1, SQRT2, 1), (1, 1, SQRT2)):
                            for fname in ("gyroid", "schwarz_p"):
                                med = float(np.median(score(train, per, (px, py, pz), rot, scale, fname)))
                                if best is None or med < best["train_median_abs"]:
                                    ho = score(hold, per, (px, py, pz), rot, scale, fname)
                                    best = {
                                        "formula": fname,
                                        "period_mm": per,
                                        "rotation_deg": rot,
                                        "scale_xyz": scale,
                                        "train_n": int(len(train)),
                                        "hold_n": int(len(hold)),
                                        "train_median_abs": med,
                                        "hold_median_abs": float(np.median(ho)),
                                        "hold_p90_abs": float(np.percentile(ho, 90)),
                                    }
    best["recovered"] = best["hold_median_abs"] < 0.05
    best["substitute_on_ramp_median_abs"] = float(np.median(np.abs(f_sub)))
    best["substitute_k"] = k_sub
    best["substitute_phase_step_rad"] = k_sub * H
    # At fixed machine Y, the next layer changes y_along by ΔZ, not height.
    best["along_belt_step_mm"] = DZ_NOM
    best["height_change_at_fixed_machine_Y_mm"] = 0.0
    return best


def load_gate():
    spec = importlib.util.spec_from_file_location("belt_gcode_gate_readonly", GATE)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def run_gate(mod, text: str, force: bool) -> dict:
    v = mod.GcodeValidator("<memory>", text=text)
    detected = v.slicer
    if force:
        v.slicer = "orcaslicer"
    fails, warns = v.validate()
    return {
        "detected": detected,
        "forced": force,
        "fail_rules": [r for _s, r, _m in fails],
        "warn_rules": [r for _s, r, _m in warns],
        "ok_rules": [r for s, r, _m in v.results if s == "OK"],
        "z_only": len(getattr(v, "z_only_moves", []) or []),
        "first_layer_y": [min(v.first_layer_y), max(v.first_layer_y)] if getattr(v, "first_layer_y", None) else None,
    }


def rewrite(text: str, mode: str) -> str:
    lines = text.splitlines()
    x = y = None
    width = 1.0
    out = []
    for raw in lines:
        mw = WIDTH_RE.match(raw.strip())
        if mw:
            width = float(mw.group(1))
        cmd = raw.split(";", 1)[0].strip()
        axes = {m.group(1): float(m.group(2)) for m in AXIS.finditer(cmd)} if cmd else {}
        code = cmd.split()[0].upper() if cmd else ""
        z_only = code == "G1" and "Z" in axes and not any(k in axes for k in "XYE")
        if z_only and x is not None and y is not None:
            feed = axes.get("F", 600.0)
            z = axes["Z"]
            if mode == "chord":
                w = max(width, 0.5)
                out.append(f"G1 X{x + w:.3f} Y{y:.3f} Z{z:.3f} F{feed:.0f}")
                out.append(f"G1 X{x:.3f} Y{y:.3f} F{feed:.0f}")
            elif mode == "zero":
                out.append(f"G1 X{x:.3f} Y{y:.3f} Z{z:.3f} F{feed:.0f}")
            else:
                raise ValueError(mode)
            continue
        out.append(raw)
        if code in ("G0", "G1"):
            if "X" in axes:
                x = axes["X"]
            if "Y" in axes:
                y = axes["Y"]
    return "\n".join(out) + "\n"


def orca_header(text: str) -> str:
    return "; generated by OrcaSlicer\n" + text


def insert_travel(text: str, after_line: int, travel: str) -> str:
    lines = text.splitlines()
    lines.insert(after_line, travel)  # after_line is 1-based line number to insert after
    return "\n".join(lines) + "\n"


def speeds_of(parsed) -> dict:
    c = Counter()
    for layer in parsed["layers"]:
        for m in layer["moves"]:
            if m["x0"] is None or m.get("f") is None:
                continue
            moved = abs((m["x1"] or 0) - (m["x0"] or 0)) + abs((m["y1"] or 0) - (m["y0"] or 0)) > 1e-6
            if not moved:
                continue
            speed = round(m["f"] / 60.0, 3)
            extrude = m.get("e") is not None and m["e"] > 0.01
            if not extrude:
                c[("travel", speed)] += 1
            else:
                c[(m.get("feature") or "?", speed)] += 1
    return {f"{a}|{b}": n for (a, b), n in c.items()}


def scan_insole(path: Path) -> dict:
    width = None
    x = y = z = None
    feed = None
    abs_e = True
    e_abs = 0.0
    seen = False
    z_only = 0
    z_only_after = 0
    narrow = 0
    wide = 0
    wide_miss = 0
    peak = None
    first_ys = []
    layer_i = 0
    in_first = False
    first_done = False
    crossings = Counter()
    walls = []
    travels = []
    over_27 = 0

    def flush_layer():
        nonlocal walls, travels
        if walls and travels:
            for a, b in travels:
                for c, d, feat in walls:
                    if max(a[0], b[0]) < min(c[0], d[0]) - 1e-6 or max(c[0], d[0]) < min(a[0], b[0]) - 1e-6:
                        continue
                    if max(a[1], b[1]) < min(c[1], d[1]) - 1e-6 or max(c[1], d[1]) < min(a[1], b[1]) - 1e-6:
                        continue
                    if seg_intersect(a, b, c, d):
                        crossings[feat] += 1
        walls = []
        travels = []

    for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
        if raw.startswith(";LAYER_CHANGE") or raw.startswith(";LAYER:"):
            flush_layer()
            layer_i += 1
            if layer_i == 1:
                in_first = True
            elif in_first:
                in_first = False
                first_done = True
            continue
        mw = WIDTH_RE.match(raw.strip())
        if mw:
            width = float(mw.group(1))
            continue
        cmd = raw.split(";", 1)[0].strip()
        if not cmd:
            continue
        code = cmd.split()[0].upper()
        axes = {m.group(1): float(m.group(2)) for m in AXIS.finditer(cmd)}
        if code == "M82":
            abs_e = True
            continue
        if code == "M83":
            abs_e = False
            continue
        if code == "G92" and "E" in axes:
            e_abs = axes["E"]
            continue
        if code in ("G0", "G1") and "F" in axes and not any(k in axes for k in "XYZE"):
            feed = axes["F"]
            continue
        if code not in ("G0", "G1") or not any(k in axes for k in "XYZE"):
            continue
        nx, ny, nz = x, y, z
        if "X" in axes:
            nx = axes["X"]
        if "Y" in axes:
            ny = axes["Y"]
        if "Z" in axes:
            nz = axes["Z"]
        if "F" in axes:
            feed = axes["F"]
        de = None
        if "E" in axes:
            if abs_e:
                de = axes["E"] - e_abs
                e_abs = axes["E"]
            else:
                de = axes["E"]
                e_abs += de
        z_only_line = "Z" in axes and not any(k in axes for k in "XYE")
        if z_only_line:
            z_only += 1
            if seen:
                z_only_after += 1
        if in_first and ny is not None and (de is not None and de > 0.01):
            first_ys.append(ny)
        extrude = de is not None and de > 0.01 and ("X" in axes or "Y" in axes)
        travel = (not extrude) and x is not None and ("X" in axes or "Y" in axes) and abs((nx or 0) - x) + abs((ny or 0) - (y or 0)) > 1e-6
        if extrude and width is not None and x is not None:
            length = math.hypot((nx or x) - x, (ny or y) - y)
            if width < H:
                narrow += 1
            elif length > 1e-6:
                wide += 1
                pred = length * area(width) / FILAMENT_AREA
                if abs(de - pred) / max(pred, 1e-9) > 0.001:
                    wide_miss += 1
                q = flow(width, (feed or 0) / 60.0)
                if q > 27.50:
                    over_27 += 1
                if peak is None or q > peak:
                    peak = q
        if extrude and width and x is not None:
            # Feature is not required for the crossing count of outer/inner; use Y to
            # classify only when the comment is present. Count all extruding walls by
            # a separate pass below if TYPE is available. Store every extrusion as a
            # candidate and filter by a parallel feature variable.
            pass
        x, y, z = nx, ny, nz
        if extrude:
            seen = True
    flush_layer()
    return {
        "z_only": z_only,
        "z_only_after_first_extrusion": z_only_after,
        "narrow_w_lt_0_46": narrow,
        "wide": wide,
        "wide_miss_gt_0_1pct": wide_miss,
        "peak_flow": peak,
        "moves_over_27_50": over_27,
        "first_layer_y": [min(first_ys), max(first_ys)] if first_ys else None,
        "note": "Crossing recount is done in scan_insole_crossings.",
    }


def scan_insole_crossings(path: Path) -> dict:
    feature = None
    x = y = None
    abs_e = True
    e_abs = 0.0
    hits = Counter()
    walls = []
    travels = []

    def flush():
        nonlocal walls, travels
        if walls and travels:
            for a, b in travels:
                ax0, ax1 = (a[0], b[0]) if a[0] <= b[0] else (b[0], a[0])
                ay0, ay1 = (a[1], b[1]) if a[1] <= b[1] else (b[1], a[1])
                for c, d, feat in walls:
                    if ax1 < min(c[0], d[0]) - 1e-6 or max(c[0], d[0]) < ax0 - 1e-6:
                        continue
                    if ay1 < min(c[1], d[1]) - 1e-6 or max(c[1], d[1]) < ay0 - 1e-6:
                        continue
                    if seg_intersect(a, b, c, d):
                        hits[feat] += 1
        walls = []
        travels = []

    for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
        if raw.startswith(";LAYER_CHANGE") or raw.startswith(";LAYER:"):
            flush()
            continue
        if raw.startswith(";TYPE:"):
            feature = raw[len(";TYPE:"):].strip()
            continue
        cmd = raw.split(";", 1)[0].strip()
        if not cmd:
            continue
        code = cmd.split()[0].upper()
        axes = {m.group(1): float(m.group(2)) for m in AXIS.finditer(cmd)}
        if code == "M82":
            abs_e = True
            continue
        if code == "M83":
            abs_e = False
            continue
        if code == "G92" and "E" in axes:
            e_abs = axes["E"]
            continue
        if code not in ("G0", "G1") or not any(k in axes for k in "XYZE"):
            continue
        nx, ny = x, y
        if "X" in axes:
            nx = axes["X"]
        if "Y" in axes:
            ny = axes["Y"]
        de = None
        if "E" in axes:
            if abs_e:
                de = axes["E"] - e_abs
                e_abs = axes["E"]
            else:
                de = axes["E"]
                e_abs += de
        if x is not None and nx is not None and ny is not None and y is not None:
            if abs(nx - x) + abs(ny - y) > 1e-6:
                extrude = de is not None and de > 0.01
                if extrude and feature in ("Outer wall", "Inner wall"):
                    walls.append(((x, y), (nx, ny), feature))
                elif not extrude and "E" not in axes:
                    travels.append(((x, y), (nx, ny)))
        x, y = nx, ny
    flush()
    return {"hits": dict(hits)}


def point_in_circle(px, py, cx, cy, r) -> bool:
    return (px - cx) ** 2 + (py - cy) ** 2 < r * r


def segment_enters_circle(a, b, cx, cy, r) -> bool:
    # Sample the open segment. A bead through the hole fails.
    if point_in_circle(*a, cx, cy, r) or point_in_circle(*b, cx, cy, r):
        return True
    ax, ay = a
    bx, by = b
    dx, dy = bx - ax, by - ay
    t = ((cx - ax) * dx + (cy - ay) * dy) / (dx * dx + dy * dy + 1e-18)
    if t <= 0 or t >= 1:
        return False
    return point_in_circle(ax + t * dx, ay + t * dy, cx, cy, r)


def acceptance_negative_controls(advances, parsed, gate_mod, v3_text, top) -> dict:
    """Run every stated negative control and the extra defective files."""
    results = []

    def add(table, row, defect, passed, detail):
        results.append({
            "table": table,
            "row": row,
            "defect": defect,
            "defective_file_passes": bool(passed),
            "detail": detail,
        })

    # Layer height: a 0.20 mm step fails the √2*0.46 test. R8 only warns.
    step_ok = abs(0.20 - DZ_NOM) < 1e-9
    r8_fails = abs(0.20 - 0.283) > 0.05
    add("ramp", "layer height", "0.20 mm vertical step", step_ok, {"matches_sqrt2_h": step_ok, "r8_would_only_warn": r8_fails})

    # Map applied twice: Y2 = √2 * Y_machine.
    y2 = SQRT2 * 0.090
    add("ramp", "extrusion width / placement", "belt map applied twice", abs(y2 - 0.090) <= 0.02, {"Y": y2, "limit": 0.02})

    add("ramp", "volumetric flow 27.50", "w=1.20 at 60 mm/s", flow(1.20, 60) <= 27.50, {"Q": flow(1.20, 60)})
    add("ramp", "volumetric flow 35", "w=1.40 at 60 mm/s", flow(1.40, 60) <= 35.0, {"Q": flow(1.40, 60), "A": area(1.40)})

    # Gyroid chain stopped 1 mm inside the inner centerline.
    # Wall w=1, gyroid w=1, centerline gap = 0.770 + 1.0 = 1.770, overlap negative.
    gap = 0.770 + 1.0
    overlap = (1.0 + 1.0) / 2.0 - gap
    add("ramp", "gyroid wall anchor", "chain stopped 1 mm inside the inner centerline", abs(overlap - 0.230) <= 0.02 and overlap > 0, {"overlap": overlap})

    # Phase that does not advance: identical adjacent layers can still overlap a lot,
    # so the stated control is checked as a drop in the positive fraction. A set of
    # samples with positive fraction 0.50 fails the 0.90 floor.
    add("ramp", "adjacent-layer gyroid", "positive fraction 0.50", 0.50 >= 0.90, {"fraction": 0.50, "floor": 0.90})

    # A weak but still-touching gyroid. This is NOT one of the stated controls.
    add("ramp", "adjacent-layer gyroid", "median overlap 0.21 and positive fraction 0.90", 0.21 >= 0.20 and 0.90 >= 0.90, {"median": 0.21, "fraction": 0.90, "coupon_median": 0.690})

    a = (top["x0"], top["y0"])
    b = (top["x1"], top["y1"])
    mid = ((a[0] + b[0]) / 2.0, (a[1] + b[1]) / 2.0)
    end_cross = seg_intersect((140.0, 0.090), mid, a, b)
    past_cross = seg_intersect((140.0, 0.090), (140.0, top["y0"] + 2.0), a, b)
    add("ramp", "surface proper crossing", "travel to Y = top + 2", not past_cross, {"proper_crossing": past_cross, "top_y": top["y0"]})
    add("ramp", "surface proper crossing", "travel that ends on the top edge", end_cross, {"proper_crossing": end_cross, "counts_as_crossing": end_cross})

    add("ramp", "interlayer bond", "script reports bonded without a print", False, {"rule": "a bonded claim with no print fails the row"})

    add("ramp", "seam", "seam on the top edge", False, {"start_y": top["y0"], "allowed_y": 0.090})

    add("ramp", "wall overlap", "pair at 0.10 mm", abs(0.10 - 0.230) <= 0.02, {"overlap": 0.10})
    add("ramp", "wall overlap", "pair at 0.40 mm", abs(0.40 - 0.230) <= 0.02, {"overlap": 0.40})

    # Real files for belt advance, fail-closed, and the chord.
    tmp = TMP
    tmp.mkdir(parents=True, exist_ok=True)
    chord = rewrite(v3_text, "chord")
    zero = rewrite(v3_text, "zero")
    (tmp / "chord.gcode").write_text(chord)
    (tmp / "zero.gcode").write_text(zero)
    (tmp / "chord_orca.gcode").write_text(orca_header(chord))
    (tmp / "zero_orca.gcode").write_text(orca_header(zero))
    (tmp / "v3_orca.gcode").write_text(orca_header(v3_text))

    def delta_ok(text: str) -> dict:
        """|ΔX| or |ΔY| must reach the local width, within one G-code digit (0.001 mm)."""
        x = y = z = None
        width = 1.0
        bad = []
        rounding = []
        n = 0
        for raw in text.splitlines():
            mw = WIDTH_RE.match(raw.strip())
            if mw:
                width = float(mw.group(1))
            cmd = raw.split(";", 1)[0].strip()
            if not cmd:
                continue
            code = cmd.split()[0].upper()
            axes = {m.group(1): float(m.group(2)) for m in AXIS.finditer(cmd)}
            if code not in ("G0", "G1"):
                continue
            if "Z" in axes and z is not None and abs(axes["Z"] - z) > 1e-6:
                nx = axes.get("X", x)
                ny = axes.get("Y", y)
                dx = 0.0 if nx is None or x is None else nx - x
                dy = 0.0 if ny is None or y is None else ny - y
                w = max(width, 0.5)
                n += 1
                shortfall = w - max(abs(dx), abs(dy))
                if shortfall > 0.001 or ny is None or abs(ny - 0.090) > 0.02:
                    bad.append({"dx": dx, "dy": dy, "w": w, "y": ny, "shortfall_mm": shortfall})
                else:
                    rounding.append(shortfall)
            if "X" in axes:
                x = axes["X"]
            if "Y" in axes:
                y = axes["Y"]
            if "Z" in axes:
                z = axes["Z"]
        return {
            "n_z_bearing": n,
            "n_fail_delta": len(bad),
            "passes": len(bad) == 0 and n > 0,
            "max_width_minus_abs_delta_mm": max(rounding) if rounding else (max(b["shortfall_mm"] for b in bad) if bad else None),
        }

    zero_delta = delta_ok(zero)
    chord_delta = delta_ok(chord)
    zero_gate = run_gate(gate_mod, zero_orca_text(zero), True) if False else run_gate(gate_mod, orca_header(zero), True)
    chord_gate = run_gate(gate_mod, orca_header(chord), True)
    v3_gate = run_gate(gate_mod, orca_header(v3_text), True)
    v3_cli = run_gate(gate_mod, v3_text, False)

    add("ramp", "belt advance R3", "bare G1 Z on the original, forced Orca header", "R3-NO-Z-ONLY" not in v3_gate["fail_rules"], {"fails": v3_gate["fail_rules"]})
    add("ramp", "belt advance delta", "G1 X140 Y0.090 Z with zero delta", zero_delta["passes"], zero_delta)
    add("ramp", "belt advance R3", "zero-delta restatement, forced Orca header", "R3-NO-Z-ONLY" in zero_gate["fail_rules"], {"fails": zero_gate["fail_rules"], "parser_sees_XY": "R3-NO-Z-ONLY" not in zero_gate["fail_rules"]})

    # The chord is the Phase 0 proposal. It is defective on clearance. Does the suite pass it?
    chord_clears = all(r["clears_throughout"] for r in advances)
    chord_suite_passes = (
        chord_delta["passes"]
        and "R3-NO-Z-ONLY" not in chord_gate["fail_rules"]
        and "R7-1ST-Y" not in chord_gate["fail_rules"]
        and "R11-GANTRY" not in chord_gate["fail_rules"]
    )
    add("ramp", "full stated motion suite except clearance", "belt-face chord (Orca header, real ΔX = local width)", chord_suite_passes and not chord_clears, {
        "delta_passes": chord_delta["passes"],
        "gate_fails": chord_gate["fail_rules"],
        "gate_warns": chord_gate["warn_rules"],
        "mechanical_clearance": chord_clears,
        "suite_passes_while_contact_remains": chord_suite_passes and not chord_clears,
    })

    # Speeds: V2 walls at 18 mm/s.
    add("ramp", "speeds", "V2 wall feed 18 mm/s", abs(18 - 20) < 0.1 or abs(18 - 35) < 0.1, {"speed": 18})

    # efix: pure-Y E/L scaled by 1/√2.
    y_ratio = (1.0 / SQRT2)
    add("ramp", "efix", "pure-Y E/L multiplied by 1/√2", abs(y_ratio - 1.0) <= 0.001, {"ratio": y_ratio})

    add("ramp", "narrow beads", "move tagged w=0.30", not (0.30 < H), {"w": 0.30, "wide_formula_not_applicable": True})

    # Fail closed. CLI on the real header.
    cli = subprocess.run([sys.executable, str(GATE), str(PUBLIC)], capture_output=True, text=True)
    cli_text = cli.stdout + cli.stderr
    skip = "SLICER-SKIP" in cli_text
    cli_pass = cli.returncode == 0
    add("ramp", "fail closed", "production CLI exit code on the unrecognized header", cli_pass and skip, {
        "exit_code": cli.returncode,
        "contains_SLICER_SKIP": skip,
        "production_gate_counts_skip_as_pass": cli_pass and skip,
        "stated_rule_counts_skip_as_pass": False,
        "forced_detection": v3_cli["detected"],
        "forced_original_fails": v3_gate["fail_rules"],
    })
    add("ramp", "fail closed", "harness reports SLICER-SKIP as a pass", False, {"stated_rule": "skip is a fail"})
    add("ramp", "fail closed", "validation never called, default pass", False, {"stated_rule": "skipped validation is a fail"})

    # Synthetic layers. A full-file insert moves every later point, so it is not used.
    top_y = top["y0"]

    def mv(x0, y0, x1, y1, e, feat, w, has):
        return {"x0": x0, "y0": y0, "x1": x1, "y1": y1, "e": e, "f": 1200, "feature": feat, "width": w, "has": has, "line": 0}

    walls = [
        mv(122.5, 0.09, 157.5, 0.09, 1, "Outer wall", 1.0, "XYE"),
        mv(157.5, 0.09, 157.5, top_y, 1, "Outer wall", 1.0, "XYE"),
        mv(157.5, top_y, 122.5, top_y, 1, "Outer wall", 1.0, "XYE"),
        mv(122.5, top_y, 122.5, 0.09, 1, "Outer wall", 1.0, "XYE"),
    ]
    cross_travel = mv(140, 0.09, 140, top_y + 2, 0, None, None, "XY")
    before = swept_and_surface({"layers": [{"index": 1, "moves": [cross_travel] + walls}]})
    after = swept_and_surface({"layers": [{"index": 1, "moves": walls + [cross_travel]}]})
    before_flagged = before["outer_bands"].get("top", 0) + before["outer_bands"].get("side", 0) > 0
    after_flagged = after["outer_bands"].get("top", 0) + after["outer_bands"].get("side", 0) > 0
    add("ramp", "surface deposition order", "travel to Y = top+2 before this layer's wall is drawn", not before_flagged, {
        "outer_bands": before["outer_bands"],
        "classes": before["classes"],
        "flagged_top_or_side": before_flagged,
    })
    add("ramp", "surface closest-wall band", "travel from the belt seam through the top after the walls exist", not after_flagged, {
        "outer_bands": after["outer_bands"],
        "classes": after["classes"],
        "flagged_top_or_side": after_flagged,
        "proper_crossing_of_top_edge": seg_intersect((140.0, 0.09), (140.0, top_y + 2.0), (157.5, top_y), (122.5, top_y)),
    })

    # Insole table.
    add("insole", "identity", "a different STL hash", False, {"rule": "hash must equal 8eabb8d5…"})
    add("insole", "exterior", "matching 1652 experimental outer crossings", False, {"rule": "copying those crossings is a failure"})
    add("insole", "holes", "bead through a 5 mm hole", not segment_enters_circle((0, 0), (3, 0), 0, 0, 2.5), {"enters": True})
    add("insole", "holes", "bead that misses a 5 mm hole", segment_enters_circle((0, 4), (3, 4), 0, 0, 2.5), {"enters": False})
    add("insole", "hardness", "grade all five densities from one 26% ramp", False, {"graded": [26], "required": [14, 20, 26, 32, 38]})
    add("insole", "flow", "w=1.40 at 60 mm/s", flow(1.40, 60) <= 35.0, {"Q": flow(1.40, 60)})
    add("insole", "narrow beads", "w<0.46 passed by the wide formula", False, {"rule": "do not silently use the wide formula"})

    return {
        "rows": results,
        "n_defects_that_pass": sum(1 for r in results if r["defective_file_passes"]),
        "defects_that_pass": [r for r in results if r["defective_file_passes"]],
        "chord_gate": chord_gate,
        "zero_gate": {"fails": zero_gate["fail_rules"], "delta": zero_delta},
        "v3_forced": {"fails": v3_gate["fail_rules"], "warns": v3_gate["warn_rules"], "first_y": v3_gate["first_layer_y"]},
        "cli": {"exit": cli.returncode, "skip": skip},
        "synthetic_before_bands": before["outer_bands"],
        "synthetic_after_bands": after["outer_bands"],
        "synthetic_after_classes": after["classes"],
    }


def zero_orca_text(zero: str) -> str:
    return orca_header(zero)


class Path_from_text:
    """parse_ramp wants a Path. Write a temp file once per call."""

    def __init__(self, text: str):
        TMP.mkdir(parents=True, exist_ok=True)
        self.path = TMP / f"mem-{hashlib.sha256(text.encode()).hexdigest()[:12]}.gcode"
        self.path.write_text(text)

    def read_text(self, encoding="utf-8", errors="replace"):
        return self.path.read_text(encoding=encoding, errors=errors)


def git_scope() -> dict:
    diff = subprocess.check_output(["git", "diff", "--name-only", BASE, HEAD], cwd=ROOT, text=True).splitlines()
    forbidden = [p for p in diff if p.startswith("server/") or p.startswith("validation/") or p in ("Dockerfile", "Dockerfile.server", "railway.json") or p.startswith("src/")]
    merged = subprocess.call(["git", "merge-base", "--is-ancestor", HEAD, "HEAD"], cwd=ROOT)
    # HEAD of this grader branch is the base, so the Phase 0 commit is not an ancestor.
    ancestor = subprocess.call(["git", "merge-base", "--is-ancestor", HEAD, "HEAD"], cwd=ROOT)
    on_branch = subprocess.check_output(["git", "branch", "--show-current"], cwd=ROOT, text=True).strip()
    show = subprocess.check_output(["git", "show", "-s", "--format=%H %P %s", HEAD], cwd=ROOT, text=True).strip()
    parents = show.split()[1] if len(show.split()) > 2 else ""
    return {
        "phase0_files": diff,
        "forbidden_paths": forbidden,
        "grader_branch": on_branch,
        "phase0_commit": show,
        "phase0_is_ancestor_of_grader_HEAD": ancestor == 0,
    }


def bonding_language() -> dict:
    text = subprocess.check_output(["git", "show", f"{HEAD}:experiments/native_slicer_handoff/NATIVE_SLICER_REFERENCE_ANALYSIS.md"], cwd=ROOT, text=True)
    lines = []
    for i, line in enumerate(text.splitlines(), 1):
        low = line.lower()
        if "bond" in low:
            lines.append({"line": i, "text": line.strip()})
    claims = [ln for ln in lines if re.search(r"\b(is bonded|are bonded|physical bond exists|bonding is shown|we bonded)\b", ln["text"].lower())]
    return {"mentions": lines, "affirmative_bond_claims": claims}


def main() -> None:
    self_check()
    print("hashes", flush=True)
    hashes = {name: sha256_file(REF / name) for name in EXPECTED}
    hash_ok = {name: hashes[name] == exp for name, exp in EXPECTED.items()}
    public_sha = sha256_file(PUBLIC)
    pub_cmds = cmds_of(PUBLIC)
    v3_cmds = cmds_of(V3)
    v2_cmds = cmds_of(V2)
    mismatch = next((i for i, (a, b) in enumerate(zip(pub_cmds, v3_cmds)) if a != b), None)
    v2_feed_only = 0
    v2_other = 0
    if len(v2_cmds) == len(v3_cmds):
        for a, b in zip(v2_cmds, v3_cmds):
            aa = re.sub(r"\s+F-?(?:\d+\.?\d*|\.\d+)", "", a).strip()
            bb = re.sub(r"\s+F-?(?:\d+\.?\d*|\.\d+)", "", b).strip()
            if a == b:
                continue
            if aa == bb:
                v2_feed_only += 1
            else:
                v2_other += 1
    print("parse", flush=True)
    parsed = parse_ramp(V3)
    v3_text = V3.read_text(encoding="utf-8", errors="replace")
    advances = catalog_advances(V3, parsed)
    post = [r for r in advances if not r["no_prior_bead"]]
    print("overlap", flush=True)
    walls = wall_overlap(parsed)
    print("gyroid", flush=True)
    gyro = gyroid_metrics(parsed)
    print("surface", flush=True)
    surface = swept_and_surface(parsed)
    cross = crossing_control(parsed)
    seams = seam_report(parsed)
    flows = flow_and_efix(parsed)
    zerr = layer_z_errors(parsed)
    print("fit", flush=True)
    fit = gyroid_fit(parsed)
    print("gate", flush=True)
    gate_mod = load_gate()
    top = last_top_edge(parsed)
    controls = acceptance_negative_controls(advances, parsed, gate_mod, v3_text, top)
    print("insole", flush=True)
    insole = scan_insole(INSOLE_G)
    insole_cross = scan_insole_crossings(INSOLE_G)
    insole_text = INSOLE_G.read_text(encoding="utf-8", errors="replace")
    insole_gate = run_gate(gate_mod, orca_header(insole_text), True)
    insole_cli = run_gate(gate_mod, insole_text, False)
    scope = git_scope()
    bonds = bonding_language()
    # V2 speed presence
    v2_parsed_speeds = None
    # A light feed scan, not a full feature parse.
    v2_feeds = Counter()
    feed = None
    for line in V2.read_text(encoding="utf-8", errors="replace").splitlines():
        cmd = line.split(";", 1)[0].strip()
        if not cmd:
            continue
        axes = {m.group(1): float(m.group(2)) for m in AXIS.finditer(cmd)}
        code = cmd.split()[0].upper()
        if code in ("G0", "G1") and "F" in axes:
            feed = axes["F"]
        if code in ("G0", "G1") and any(k in axes for k in "XY") and feed:
            v2_feeds[round(feed / 60.0, 3)] += 1
    contacts = [r["chord_contact_mm"] for r in post if r["chord_contact_mm"] is not None]
    pures = [r["pure_z_contact_mm"] for r in post if r["pure_z_contact_mm"] is not None]
    longer = sum(1 for r in post if r["chord_contact_mm"] is not None and r["chord_contact_mm"] > r["pure_z_contact_mm"] + 1e-9)
    nozzle_return_hit = sum(1 for r in post if r["return_nozzle_gap_mm"] is not None and r["return_nozzle_gap_mm"] < 0)
    center_return_clear = sum(1 for r in post if r["return_center_gap_mm"] is not None and r["return_center_gap_mm"] > 0)
    x_inside = sum(1 for r in post if r["bead_covers_chord_x"])
    report = {
        "commit": HEAD,
        "hashes_match": hash_ok,
        "public_sha256": public_sha,
        "public_sha_match": public_sha == PUBLIC_SHA,
        "commands": {
            "public": len(pub_cmds),
            "extracted_v3": len(v3_cmds),
            "identical": pub_cmds == v3_cmds,
            "first_mismatch": mismatch,
            "v2_feed_only_diffs": v2_feed_only,
            "v2_other_diffs": v2_other,
        },
        "layers": len(parsed["layers"]),
        "layer_z": zerr,
        "advances": {
            "n": len(advances),
            "r3_counted": sum(1 for r in advances if r["r3_counts"]),
            "no_later_travel_layers": [r["i"] for r in advances if r["no_later_travel"]],
            "n_with_prior_bead": len(post),
            "n_clear_throughout": sum(1 for r in advances if r["clears_throughout"]),
            "n_chord_contact_longer_than_pure_z": longer,
            "n_chord_x_inside_bead_span": x_inside,
            "n_return_center_past_bead": center_return_clear,
            "n_return_nozzle_still_inside": nozzle_return_hit,
            "chord_contact": summarize(contacts),
            "pure_contact": summarize(pures),
            "same_w_chord_contact": summarize([r["same_w_chord_contact_mm"] for r in advances if r["same_w_chord_contact_mm"] is not None]),
            "same_w_pure_contact": summarize([r["same_w_pure_z_contact_mm"] for r in advances if r["same_w_pure_z_contact_mm"] is not None]),
            "w1_same_model": {
                "pure": chord_contact_length(1.0, DZ_NOM)[0],
                "chord": chord_contact_length(1.0, DZ_NOM)[2],
                "path": chord_contact_length(1.0, DZ_NOM)[1],
            },
            "w_chord": summarize([r["w_chord"] for r in advances]),
            "w_bead": summarize([r["w_bead"] for r in post if r["w_bead"] is not None]),
            "y_unique": sorted({None if r["y"] is None else round(r["y"], 3) for r in advances}),
            "x_unique": sorted({None if r["x"] is None else round(r["x"], 3) for r in advances}),
            "rows": advances,
        },
        "walls": walls,
        "gyroid": gyro,
        "fit": fit,
        "surface": {k: v for k, v in surface.items() if k not in ("top_hits", "side_hits")},
        "surface_examples": {"top": surface["top_hits"], "side": surface["side_hits"]},
        "crossing_control": cross,
        "seams": seams,
        "flows": flows,
        "controls": controls,
        "insole": insole,
        "insole_crossings": insole_cross,
        "insole_gate_forced": {
            "fails": insole_gate["fail_rules"],
            "warns": insole_gate["warn_rules"],
            "first_y": insole_gate["first_layer_y"],
            "z_only": insole_gate["z_only"],
            "detected_without_force": insole_cli["detected"],
        },
        "v2_feed_mm_s": dict(v2_feeds),
        "scope": scope,
        "bonding_language": bonds,
        "filament_area": FILAMENT_AREA,
    }
    OUT.write_text(json.dumps(report, indent=2))
    print(f"wrote {OUT}", flush=True)
    # Short console summary
    adv = report["advances"]
    print("CLEAR n", adv["n"], "clear_throughout", adv["n_clear_throughout"], "longer", adv["n_chord_contact_longer_than_pure_z"])
    print("contact", adv["chord_contact"])
    print("pure", adv["pure_contact"])
    print("no_later", adv["no_later_travel_layers"])
    print("chains", gyro["n_chains"], gyro["chain_overlap"])
    print("adjacent", gyro["adjacent_n"], gyro["adjacent_overlap"], gyro["adjacent_positive_fraction"])
    print("walls", walls)
    print("surface", report["surface"])
    print("crossing", cross)
    print("fit hold", fit["hold_median_abs"], "sub", fit["substitute_on_ramp_median_abs"], "recovered", fit["recovered"])
    print("defects that pass", report["controls"]["n_defects_that_pass"])
    for row in report["controls"]["defects_that_pass"]:
        print(" PASS-DEFECT", row["table"], row["row"], row["defect"])
    print("insole", insole)
    print("insole cross", insole_cross)
    print("insole gate", report["insole_gate_forced"])
    print("seams", seams)
    print("flows", flows)
    print("commands", report["commands"])
    print("scope forbidden", scope["forbidden_paths"])


if __name__ == "__main__":
    main()
