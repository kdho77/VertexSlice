#!/usr/bin/env python3
"""Read-only measurements of the public V3 ramp G-code.

Does not modify the reference, the gates, or any production file.
Writes ramp_v3_measurements.json next to this script.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np

REPO = Path(__file__).resolve().parents[2]
GCODE = Path(__file__).resolve().parent / "references" / "approved_ramp_v3.gcode"
OUT = Path(__file__).resolve().parent / "ramp_v3_measurements.json"
STL = REPO / "validation" / "test_models" / "orthocad_sample_top_insole.stl"
EXPECTED_SHA = "3425054763c89875b60770da70ac0e2c704153c1aa58c7520adf7e8aee562afa"

H = 0.46
SQRT2 = math.sqrt(2)
LAYER_DZ = SQRT2 * H  # 0.650538238668583
FILAMENT_D = 1.75
FA = math.pi * (FILAMENT_D / 2.0) ** 2
NOZZLE = 1.0
X_CENTER = 140.0

AXIS = re.compile(r"([XYZEF])(-?(?:\d+\.?\d*|\.\d+))")
WIDTH_RE = re.compile(r";WIDTH:([0-9.]+)")
STATION_RE = re.compile(
    r"PHYSICAL_RAMP_STATION=([0-9.]+)\s+THICKNESS=([0-9.]+)\s+(SOLID|SPARSE)"
)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def bead_area(w: float, h: float = H) -> float | None:
    if w + 1e-9 < h:
        return None
    return h * (w - h) + math.pi * h * h / 4.0


def seg_intersect(a, b, c, d, tol=1e-6):
    """Proper intersection of open segments ab and cd, or None.

    Endpoints within `tol` of the other segment are not counted.
    """
    ax, ay = a
    bx, by = b
    cx, cy = c
    dx, dy = d
    rx, ry = bx - ax, by - ay
    sx, sy = dx - cx, dy - cy
    den = rx * sy - ry * sx
    qpx, qpy = cx - ax, cy - ay
    if abs(den) < 1e-12:
        return None
    t = (qpx * sy - qpy * sx) / den
    u = (qpx * ry - qpy * rx) / den
    if tol < t < 1 - tol and tol < u < 1 - tol:
        return (ax + t * rx, ay + t * ry, t, u)
    return None


def percentile(values, p):
    if not values:
        return None
    arr = np.sort(np.asarray(values, dtype=float))
    idx = (len(arr) - 1) * p / 100.0
    lo = int(math.floor(idx))
    hi = int(math.ceil(idx))
    if lo == hi:
        return float(arr[lo])
    return float(arr[lo] * (hi - idx) + arr[hi] * (idx - lo))


def summarize(values):
    if not values:
        return None
    arr = np.asarray(values, dtype=float)
    return {
        "n": int(arr.size),
        "min": float(arr.min()),
        "p50": percentile(values, 50),
        "p95": percentile(values, 95),
        "max": float(arr.max()),
        "mean": float(arr.mean()),
    }


def parse(lines: list[str]):
    layers = []
    cur = None
    width = None
    feature = None
    x = y = z = None
    f = None
    abs_xyz = True
    abs_e = True
    e_abs = 0.0
    seen_executable_end = False
    header_lines = []
    footer_lines = []
    in_header = True
    commands_before_motion = []

    def close_layer():
        nonlocal cur
        if cur is not None:
            layers.append(cur)
            cur = None

    for lineno, line in enumerate(lines, 1):
        raw = line.rstrip("\n")
        if in_header and not raw.startswith("; EXECUTABLE_BLOCK_START"):
            header_lines.append(raw)
        if raw.startswith("; EXECUTABLE_BLOCK_START"):
            in_header = False
        if raw.startswith("; EXECUTABLE_BLOCK_END"):
            seen_executable_end = True
        if seen_executable_end:
            footer_lines.append(raw)

        mstat = STATION_RE.search(raw)
        if mstat and cur is not None:
            cur["station"] = float(mstat.group(1))
            cur["thickness_ann"] = float(mstat.group(2))
            cur["region_ann"] = mstat.group(3)

        if raw.startswith(";TYPE:"):
            feature = raw.split(";", 1)[1].strip()
            if feature.startswith("TYPE:"):
                feature = feature[5:].strip()
            # line is ";TYPE:Outer wall"
            feature = raw[len(";TYPE:") :].strip()
            if cur is not None:
                cur["types"].add(feature)
            continue

        mw = WIDTH_RE.match(raw.strip())
        if mw:
            width = float(mw.group(1))
            continue

        if raw.startswith(";LAYER_CHANGE"):
            close_layer()
            cur = {
                "index": len(layers) + 1,
                "line": lineno,
                "z_comment": None,
                "height_comments": [],
                "station": None,
                "thickness_ann": None,
                "region_ann": None,
                "types": set(),
                "seam_comment": False,
                "moves": [],
            }
            continue
        if cur is not None and raw.startswith(";Z:"):
            try:
                cur["z_comment"] = float(raw.split(":", 1)[1])
            except ValueError:
                pass
            continue
        if cur is not None and raw.startswith(";HEIGHT:"):
            try:
                cur["height_comments"].append(float(raw.split(":", 1)[1]))
            except ValueError:
                pass
            continue
        if "C_SEAM_CENTERED_BELT_ADVANCE" in raw and cur is not None:
            cur["seam_comment"] = True
            continue

        cmd = raw.split(";", 1)[0].strip()
        comment = raw.split(";", 1)[1].strip() if ";" in raw else ""
        if not cmd:
            continue
        words = cmd.split()
        code = words[0].upper()
        axes = {m.group(1): float(m.group(2)) for m in AXIS.finditer(cmd)}

        if code == "G90":
            abs_xyz = True
            continue
        if code == "G91":
            abs_xyz = False
            continue
        if code == "M82":
            abs_e = True
            if cur is None:
                commands_before_motion.append((lineno, raw.strip()))
            continue
        if code == "M83":
            abs_e = False
            if cur is None:
                commands_before_motion.append((lineno, raw.strip()))
            continue
        if code == "G92":
            if "X" in axes:
                x = axes["X"]
            if "Y" in axes:
                y = axes["Y"]
            if "Z" in axes:
                z = axes["Z"]
            if "E" in axes:
                e_abs = axes["E"]
            continue
        if code not in ("G0", "G1"):
            if cur is None:
                commands_before_motion.append((lineno, raw.strip()))
            continue

        has = {k: k in axes for k in "XYZEF"}
        if not any(has[k] for k in "XYZEF"):
            continue

        def apply_linear(cur_v, key):
            if key not in axes:
                return cur_v
            val = axes[key]
            if abs_xyz:
                return val
            return None if cur_v is None else cur_v + val

        nx = apply_linear(x, "X")
        ny = apply_linear(y, "Y")
        nz = apply_linear(z, "Z")
        if "F" in axes:
            f = axes["F"]
        delta_e = None
        if has["E"]:
            if abs_e:
                delta_e = axes["E"] - e_abs
                e_abs = axes["E"]
            else:
                delta_e = axes["E"]
                e_abs += delta_e

        move = {
            "line": lineno,
            "x0": x,
            "y0": y,
            "z0": z,
            "x1": nx,
            "y1": ny,
            "z1": nz,
            "e": delta_e,
            "f": f,
            "width": width,
            "feature": feature,
            "comment": comment,
            "has_xy": has["X"] or has["Y"],
            "has_z": has["Z"],
            "has_e": has["E"],
        }
        if cur is not None:
            cur["moves"].append(move)
        x, y, z = nx, ny, nz

    close_layer()
    return {
        "layers": layers,
        "header": header_lines,
        "footer": footer_lines,
        "preamble": commands_before_motion,
    }


def move_length_xy(m):
    if m["x0"] is None or m["y0"] is None or m["x1"] is None or m["y1"] is None:
        return None
    return math.hypot(m["x1"] - m["x0"], m["y1"] - m["y0"])


def classify_move(m):
    e = m["e"]
    L = move_length_xy(m)
    dz = None
    if m["z0"] is not None and m["z1"] is not None:
        dz = m["z1"] - m["z0"]
    extrude = e is not None and e > 0.01 and L is not None and L > 1e-6
    retract = e is not None and e < -0.01 and (L is None or L < 1e-6) and not m["has_z"]
    unretract = e is not None and e > 0.01 and (L is None or L < 1e-6) and not m["has_z"]
    z_only = m["has_z"] and not m["has_xy"] and (e is None or abs(e) < 1e-9)
    travel = (not extrude) and (not retract) and (not unretract) and (not z_only) and L is not None and L > 1e-6
    return extrude, retract, unretract, z_only, travel, L, dz


def outer_rect(layer):
    """Axis-aligned outer-wall centerline box and per-edge widths."""
    segs = []
    for m in layer["moves"]:
        extrude, *_rest, L, _dz = classify_move(m)
        if not extrude or m["feature"] != "Outer wall":
            continue
        segs.append(m)
    if not segs:
        return None
    xs, ys = [], []
    for m in segs:
        xs += [m["x0"], m["x1"]]
        ys += [m["y0"], m["y1"]]
    return {
        "n": len(segs),
        "xmin": min(xs),
        "xmax": max(xs),
        "ymin": min(ys),
        "ymax": max(ys),
        "segs": segs,
    }


def edge_width(segs, which, ymin, ymax, xmin, xmax):
    picked = []
    for m in segs:
        dx = abs(m["x1"] - m["x0"])
        dy = abs(m["y1"] - m["y0"])
        my = (m["y0"] + m["y1"]) / 2
        mx = (m["x0"] + m["x1"]) / 2
        horiz = dx >= dy
        if which == "bottom" and horiz and abs(my - ymin) < 0.05:
            picked.append(m["width"])
        elif which == "top" and horiz and abs(my - ymax) < 0.05:
            picked.append(m["width"])
        elif which == "left" and (not horiz) and abs(mx - xmin) < 0.05:
            picked.append(m["width"])
        elif which == "right" and (not horiz) and abs(mx - xmax) < 0.05:
            picked.append(m["width"])
    if not picked:
        return None
    return float(np.mean(picked))


def analyze(parsed):
    layers = parsed["layers"]
    ratio_rows = []
    narrow = []
    flows = []
    by_feature_f = defaultdict(list)
    by_role_f = defaultdict(list)
    e_sum = 0.0
    e_positive = 0.0
    time_s = 0.0
    z_only = []
    travels = []
    retracts = []
    seam_points = []
    top_cross = []
    peri_cross = []
    cross_kind = Counter()
    belt_travels = []
    outside_travels = []
    gyroid_segments = []
    x_faces = []
    y_bottoms = []
    formula_abs = []
    formula_rel = []
    dir_el = {"X": [], "Y": [], "diag": []}
    width_by_feature = defaultdict(list)
    layer_rows = []

    for layer in layers:
        rect = outer_rect(layer)
        ymin = ymax = xmin = xmax = None
        w_edge = {}
        if rect:
            xmin, xmax = rect["xmin"], rect["xmax"]
            ymin, ymax = rect["ymin"], rect["ymax"]
            for edge in ("bottom", "top", "left", "right"):
                w_edge[edge] = edge_width(rect["segs"], edge, ymin, ymax, xmin, xmax)
            y_bottoms.append(ymin)
            if w_edge["left"] and w_edge["right"] and w_edge["bottom"] and w_edge["top"]:
                x_lo = xmin - w_edge["left"] / 2
                x_hi = xmax + w_edge["right"] / 2
                y_lo = ymin - w_edge["bottom"] / 2
                y_hi = ymax + w_edge["top"] / 2
            else:
                # fall back to mean outer width
                ws = [m["width"] for m in rect["segs"] if m["width"]]
                wmean = float(np.mean(ws)) if ws else 1.0
                x_lo = xmin - wmean / 2
                x_hi = xmax + wmean / 2
                y_lo = ymin - wmean / 2
                y_hi = ymax + wmean / 2
            x_faces.append((x_lo, x_hi, x_hi - x_lo, (x_lo + x_hi) / 2))
        else:
            x_lo = x_hi = y_lo = y_hi = None

        wall_segs = []
        top_segs = []
        first_extrude = None
        last_extrude = None
        first_outer = None
        last_outer = None
        layer_e = 0.0
        layer_gyroid_e = 0.0
        layer_gap_e = 0.0
        layer_wall_e = 0.0
        features_present = set()

        for m in layer["moves"]:
            extrude, retract, unretract, zonly, travel, L, dz = classify_move(m)
            f = m["f"] or 0.0
            # time at commanded feed, ignoring acceleration
            path = 0.0
            if L:
                path = L
            if dz:
                path = math.hypot(path, dz) if path else abs(dz)
            if e_only := (retract or unretract):
                path = abs(m["e"] or 0.0)  # mm of filament; time uses F as mm/min of E
            if f > 0 and path > 0:
                time_s += path / f * 60.0
            if m["e"]:
                e_sum += m["e"]
                if m["e"] > 0 and extrude:
                    e_positive += m["e"]
                    layer_e += m["e"]

            if zonly:
                z_only.append(
                    {
                        "line": m["line"],
                        "layer": layer["index"],
                        "z0": m["z0"],
                        "z1": m["z1"],
                        "y": m["y1"],
                        "x": m["x1"],
                        "f": m["f"],
                        "raw_f": m["f"],
                    }
                )
            if retract or unretract:
                retracts.append(
                    {
                        "line": m["line"],
                        "layer": layer["index"],
                        "e": m["e"],
                        "f": m["f"],
                        "kind": "retract" if retract else "unretract",
                    }
                )

            if extrude:
                features_present.add(m["feature"])
                if first_extrude is None:
                    first_extrude = m
                last_extrude = m
                if m["feature"] == "Outer wall":
                    if first_outer is None:
                        first_outer = m
                    last_outer = m
                w = m["width"]
                if w is not None:
                    width_by_feature[m["feature"]].append(w)
                role = "other"
                if m["feature"] == "Outer wall" and ymin is not None:
                    my = (m["y0"] + m["y1"]) / 2
                    dx = abs(m["x1"] - m["x0"])
                    dy = abs(m["y1"] - m["y0"])
                    if dy <= dx and abs(my - ymin) < 0.05:
                        role = "belt_facing_outer"
                    elif dy <= dx and abs(my - ymax) < 0.05:
                        role = "top_outer"
                    else:
                        role = "side_outer"
                elif m["feature"] == "Inner wall":
                    role = "inner"
                elif m["feature"] == "Sparse infill":
                    role = "gyroid"
                elif m["feature"] == "Gap infill":
                    role = "gap"
                by_role_f[role].append(f / 60.0)
                by_feature_f[m["feature"]].append(f / 60.0)

                if L and L > 0 and m["e"]:
                    el = m["e"] / L
                    dx = abs(m["x1"] - m["x0"])
                    dy = abs(m["y1"] - m["y0"])
                    if dx > 20 * dy:
                        dir_el["X"].append(el)
                    elif dy > 20 * dx:
                        dir_el["Y"].append(el)
                    else:
                        dir_el["diag"].append(el)
                    A_cmd = el * FA
                    v = f / 60.0
                    q = A_cmd * v
                    flows.append(
                        {
                            "line": m["line"],
                            "layer": layer["index"],
                            "feature": m["feature"],
                            "role": role,
                            "w": w,
                            "L": L,
                            "e": m["e"],
                            "v_mm_s": v,
                            "q": q,
                            "comment": m["comment"],
                        }
                    )
                    if w is None:
                        pass
                    elif w + 1e-9 < H:
                        narrow.append(
                            {
                                "line": m["line"],
                                "layer": layer["index"],
                                "feature": m["feature"],
                                "w": w,
                                "el": el,
                                "q": q,
                            }
                        )
                    else:
                        A = bead_area(w)
                        pred = L * A / FA
                        rel = (m["e"] - pred) / pred
                        formula_abs.append(m["e"] - pred)
                        formula_rel.append(rel)
                        ratio_rows.append(rel)
                    if m["feature"] == "Sparse infill":
                        layer_gyroid_e += m["e"]
                        gyroid_segments.append(m)
                    elif m["feature"] == "Gap infill":
                        layer_gap_e += m["e"]
                    elif m["feature"] in ("Outer wall", "Inner wall"):
                        layer_wall_e += m["e"]

                if m["feature"] in ("Outer wall", "Inner wall"):
                    wall_segs.append(m)
                    if (
                        m["feature"] == "Outer wall"
                        and ymax is not None
                        and abs((m["y0"] + m["y1"]) / 2 - ymax) < 0.05
                        and abs(m["y1"] - m["y0"]) <= abs(m["x1"] - m["x0"])
                    ):
                        top_segs.append(m)

            if travel and L and L > 0:
                rec = {
                    "line": m["line"],
                    "layer": layer["index"],
                    "x0": m["x0"],
                    "y0": m["y0"],
                    "x1": m["x1"],
                    "y1": m["y1"],
                    "f": f,
                    "feature": m["feature"],
                    "comment": m["comment"],
                    "L": L,
                }
                travels.append(rec)
                y_hi_t = max(m["y0"], m["y1"])
                y_lo_t = min(m["y0"], m["y1"])
                if ymin is not None and y_hi_t <= ymin + 0.02:
                    belt_travels.append(rec)
                if y_lo is not None and (
                    min(m["x0"], m["x1"]) < x_lo - 0.02
                    or max(m["x0"], m["x1"]) > x_hi + 0.02
                    or y_lo_t < y_lo - 0.02
                    or y_hi_t > y_hi + 0.02
                ):
                    outside_travels.append(rec)
                for wall in top_segs:
                    hit = seg_intersect(
                        (m["x0"], m["y0"]),
                        (m["x1"], m["y1"]),
                        (wall["x0"], wall["y0"]),
                        (wall["x1"], wall["y1"]),
                    )
                    if hit:
                        top_cross.append({**rec, "at": [hit[0], hit[1]], "wall_line": wall["line"]})
                        break
                else:
                    # also test walls collected so far AND later walls: done in second pass below
                    pass

        # second pass travels vs all walls of this layer (order-independent)
        layer_travels = [t for t in travels if t["layer"] == layer["index"]]
        for t in layer_travels:
            for wall in wall_segs:
                hit = seg_intersect(
                    (t["x0"], t["y0"]),
                    (t["x1"], t["y1"]),
                    (wall["x0"], wall["y0"]),
                    (wall["x1"], wall["y1"]),
                )
                if hit:
                    peri_cross.append(
                        {
                            "line": t["line"],
                            "layer": layer["index"],
                            "feature": t["feature"],
                            "comment": t["comment"],
                            "wall_feature": wall["feature"],
                            "wall_line": wall["line"],
                            "at": [hit[0], hit[1]],
                        }
                    )
                    cross_kind[(wall["feature"], t["comment"] or "")] += 1
            if ymax is not None:
                # collinear run along the top edge
                if (
                    abs(t["y0"] - ymax) < 0.03
                    and abs(t["y1"] - ymax) < 0.03
                    and abs(t["x1"] - t["x0"]) > 0.2
                ):
                    top_cross.append({**t, "at": "collinear_top", "wall_line": None})

        if first_extrude is not None:
            seam_points.append(
                {
                    "layer": layer["index"],
                    "seam_comment": layer["seam_comment"],
                    "start": [first_extrude["x0"], first_extrude["y0"]],
                    "end": [last_extrude["x1"], last_extrude["y1"]] if last_extrude else None,
                    "start_line": first_extrude["line"],
                    "start_feature": first_extrude["feature"],
                }
            )

        z_vals = []
        for m in layer["moves"]:
            if m["has_z"] and m["z1"] is not None:
                z_vals.append(m["z1"])
        # modal Z is the Z after the layer's belt advance, seen on moves
        z_modal = None
        for m in layer["moves"]:
            if m["z1"] is not None:
                z_modal = m["z1"]
                break

        area = None
        if None not in (x_lo, x_hi, y_lo, y_hi):
            area = max(0.0, (x_hi - x_lo) * (y_hi - y_lo))
        vol = area * H if area is not None else None
        dep = layer_e * FA
        row = {
            "layer": layer["index"],
            "line": layer["line"],
            "z_comment": layer["z_comment"],
            "z_modal": z_modal,
            "height_comments": layer["height_comments"],
            "station": layer["station"],
            "thickness_ann": layer["thickness_ann"],
            "region_ann": layer["region_ann"],
            "types": sorted(layer["types"]),
            "seam_comment": layer["seam_comment"],
            "outer_center_xmin": xmin,
            "outer_center_xmax": xmax,
            "outer_center_ymin": ymin,
            "outer_center_ymax": ymax,
            "edge_w": w_edge,
            "x_face_lo": x_lo,
            "x_face_hi": x_hi,
            "y_face_lo": y_lo,
            "y_face_hi": y_hi,
            "x_span": None if x_lo is None else x_hi - x_lo,
            "y_center_span": None if ymin is None else ymax - ymin,
            "section_area_mm2": area,
            "deposited_mm3": dep,
            "density_if_solid_rect": None if not vol else dep / vol,
            "gyroid_mm3": layer_gyroid_e * FA,
            "gap_mm3": layer_gap_e * FA,
            "wall_mm3": layer_wall_e * FA,
            "n_outer": rect["n"] if rect else 0,
            "z_words": z_vals,
            "outer_start": None
            if first_outer is None
            else [first_outer["x0"], first_outer["y0"]],
            "outer_end": None if last_outer is None else [last_outer["x1"], last_outer["y1"]],
        }
        # physical interpretations of the outer centerline box
        if ymin is not None and z_modal is not None:
            z_bot = ymin / SQRT2
            z_top = ymax / SQRT2
            row["z_from_Y_bot"] = z_bot
            row["z_from_Y_top"] = z_top
            row["y_from_Z_minus_z_top"] = z_modal - z_top
            row["ann_minus_station_plus"] = (
                None
                if layer["station"] is None or layer["thickness_ann"] is None
                else layer["station"] + layer["thickness_ann"]
            )
        layer_rows.append(row)

    # gyroid fit
    gyroid_fit = fit_gyroid(gyroid_segments, layer_rows)

    # flow peak
    flows_sorted = sorted(flows, key=lambda r: r["q"], reverse=True)
    peak = flows_sorted[:8]

    # seam deviation from X=140 and from that layer's bottom Y
    seam_dx = []
    seam_on_bottom = 0
    seam_not_bottom = []
    by_layer = {r["layer"]: r for r in layer_rows}
    for s in seam_points:
        if s["start"][0] is not None:
            seam_dx.append(s["start"][0] - X_CENTER)
        rec = by_layer[s["layer"]]
        yb = rec["outer_center_ymin"]
        if yb is not None and s["start"][1] is not None and abs(s["start"][1] - yb) < 0.02:
            if s["end"] and abs(s["end"][0] - X_CENTER) < 0.05 and abs(s["end"][1] - yb) < 0.02:
                seam_on_bottom += 1
            else:
                seam_not_bottom.append(s)
        else:
            seam_not_bottom.append(s)

    # slope fit of annotation
    slope_rows = [
        r
        for r in layer_rows
        if r["station"] is not None and r["thickness_ann"] is not None and r["station"] > 0.2
    ]
    if slope_rows:
        ss = np.array([r["station"] for r in slope_rows])
        tt = np.array([r["thickness_ann"] for r in slope_rows])
        # t = a + b s
        b, a = np.polyfit(ss, tt, 1)
        resid = tt - (a + b * ss)
        slope_fit = {
            "n": len(slope_rows),
            "intercept": float(a),
            "slope_mm_per_mm": float(b),
            "resid_max_abs": float(np.max(np.abs(resid))),
            "model": "thickness = 1.5 + 0.1*station",
            "model_max_abs": float(np.max(np.abs(tt - (1.5 + 0.1 * ss)))),
        }
    else:
        slope_fit = None

    # Z steps from comments
    zc = [r["z_comment"] for r in layer_rows if r["z_comment"] is not None]
    z_steps = [zc[i] - zc[i - 1] for i in range(1, len(zc))]

    # transition: first sparse by annotation and by toolpath types
    first_sparse_ann = next((r for r in layer_rows if r["region_ann"] == "SPARSE"), None)
    last_solid_ann = None
    if first_sparse_ann:
        prev = [r for r in layer_rows if r["layer"] < first_sparse_ann["layer"]]
        last_solid_ann = prev[-1] if prev else None
    first_inner = next((r for r in layer_rows if "Inner wall" in r["types"]), None)
    first_gy = next((r for r in layer_rows if "Sparse infill" in r["types"]), None)

    # interior gap at transition: outer center Y span minus the two horizontal half-widths
    def interior_gap(r):
        if r["outer_center_ymin"] is None or not r["edge_w"]:
            return None
        wb = r["edge_w"].get("bottom")
        wt = r["edge_w"].get("top")
        if wb is None or wt is None:
            return None
        return (r["outer_center_ymax"] - r["outer_center_ymin"]) - wb / 2 - wt / 2

    # wall-to-wall overlap on sparse layers: outer vs inner centerline spacing
    overlaps = wall_overlaps(layers)

    # gyroid anchoring: endpoint distance to inner wall
    anchor = gyroid_anchor(layers)

    # speeds
    def speed_hist(groups):
        out = {}
        for k, vals in groups.items():
            c = Counter(round(v, 3) for v in vals)
            out[k] = {
                "n": len(vals),
                "unique_mm_s": sorted(c.items(), key=lambda kv: -kv[1])[:6],
            }
        return out

    x_spans = [r["x_span"] for r in layer_rows if r["x_span"] is not None]
    x_centers = [(a + b) / 2 for a, b, span, c in x_faces]

    result = {
        "n_layers": len(layer_rows),
        "regions": dict(Counter(r["region_ann"] for r in layer_rows)),
        "z_comment_first": zc[0] if zc else None,
        "z_comment_last": zc[-1] if zc else None,
        "z_step": summarize(z_steps),
        "z_step_vs_sqrt2_h": {
            "target": LAYER_DZ,
            "max_abs_err": float(max(abs(s - LAYER_DZ) for s in z_steps)) if z_steps else None,
            "rounded_to_0.001": True,
        },
        "station_first": layer_rows[0]["station"],
        "station_last": layer_rows[-1]["station"],
        "thickness_first": layer_rows[0]["thickness_ann"],
        "thickness_last": layer_rows[-1]["thickness_ann"],
        "slope_fit": slope_fit,
        "x_span": summarize(x_spans),
        "x_center": summarize(x_centers),
        "y_bottom_center": summarize(y_bottoms),
        "unique_y_bottom_rounded_3": sorted(set(round(v, 3) for v in y_bottoms)),
        "formula_rel": summarize([abs(v) for v in formula_rel]),
        "formula_rel_signed_max": float(max(formula_rel, key=abs)) if formula_rel else None,
        "formula_n": len(formula_rel),
        "narrow_n": len(narrow),
        "narrow_examples": narrow[:8],
        "dir_el": {k: summarize(v) for k, v in dir_el.items()},
        "e_positive_mm": e_positive,
        "e_net_mm": e_sum,
        "volume_cm3": e_positive * FA / 1000.0,
        "mass_g_at_1p2": e_positive * FA / 1000.0 * 1.2,
        "time_s_commanded_no_accel": time_s,
        "peak_flow": peak,
        "peak_q": peak[0]["q"] if peak else None,
        "n_z_only": len(z_only),
        "z_only_f": sorted(set(m["f"] for m in z_only)),
        "z_only_all_standalone_pattern": all(
            m["x"] is not None and abs((m["z1"] or 0) - (m["z0"] or 0)) > 0 for m in z_only
        ),
        "z_only_first_last": [z_only[0], z_only[-1]] if z_only else [],
        "n_travels": len(travels),
        "travel_speed_unique": sorted(set(round(t["f"] / 60.0, 3) for t in travels)),
        "n_belt_edge_travels": len(belt_travels),
        "n_outside_face_travels": len(outside_travels),
        "outside_examples": outside_travels[:8],
        "n_top_crossings": len(top_cross),
        "top_cross_examples": top_cross[:8],
        "n_perimeter_crossings": len(peri_cross),
        "perimeter_cross_by_wall_and_comment": {
            f"{wall} | {comment}": n for (wall, comment), n in sorted(cross_kind.items())
        },
        "peri_cross_examples": peri_cross[:8],
        "n_retractions": sum(1 for r in retracts if r["kind"] == "retract"),
        "retract_e": sorted(set(round(r["e"], 4) for r in retracts if r["kind"] == "retract")),
        "retract_f": sorted(set(r["f"] for r in retracts if r["kind"] == "retract")),
        "unretract_e": sorted(set(round(r["e"], 4) for r in retracts if r["kind"] == "unretract")),
        "seam_start_dx": summarize(seam_dx),
        "seam_closed_on_bottom_center": seam_on_bottom,
        "seam_exceptions": [
            {
                "layer": s["layer"],
                "start": s["start"],
                "end": s["end"],
                "feature": s["start_feature"],
                "comment": s["seam_comment"],
            }
            for s in seam_not_bottom[:12]
        ],
        "n_seam_exceptions": len(seam_not_bottom),
        "outer_seam_rows": [
            {
                "layer": r["layer"],
                "outer_start": r["outer_start"],
                "outer_end": r["outer_end"],
            }
            for r in layer_rows
            if r["outer_start"] is not None
        ],
        "speeds_by_feature": speed_hist(by_feature_f),
        "speeds_by_role": speed_hist(by_role_f),
        "width_by_feature": {k: summarize(v) for k, v in width_by_feature.items()},
        "first_sparse_ann": _brief(first_sparse_ann),
        "last_solid_ann": _brief(last_solid_ann),
        "first_inner": _brief(first_inner),
        "first_gyroid": _brief(first_gy),
        "interior_clear_last_solid": interior_gap(last_solid_ann) if last_solid_ann else None,
        "interior_clear_first_sparse": interior_gap(first_sparse_ann) if first_sparse_ann else None,
        "y_center_span_last_solid": None
        if not last_solid_ann
        else last_solid_ann["y_center_span"],
        "y_center_span_first_sparse": None
        if not first_sparse_ann
        else first_sparse_ann["y_center_span"],
        "y_face_span_last_solid": None
        if not last_solid_ann or last_solid_ann["y_face_lo"] is None
        else last_solid_ann["y_face_hi"] - last_solid_ann["y_face_lo"],
        "y_face_span_first_sparse": None
        if not first_sparse_ann or first_sparse_ann["y_face_lo"] is None
        else first_sparse_ann["y_face_hi"] - first_sparse_ann["y_face_lo"],
        "overlaps": overlaps,
        "gyroid_anchor": anchor,
        "gyroid_fit": gyroid_fit,
        "n_gyroid_segments": len(gyroid_segments),
        "layer_table_ends": {
            "first3": [_brief(r) for r in layer_rows[:3]],
            "around_transition": [
                _brief(r)
                for r in layer_rows
                if first_sparse_ann and abs(r["layer"] - first_sparse_ann["layer"]) <= 1
            ],
            "last2": [_brief(r) for r in layer_rows[-2:]],
        },
        "preamble": parsed["preamble"],
        "footer_filament_time": [
            ln
            for ln in parsed["footer"]
            if "filament used" in ln or "estimated printing time" in ln or "max_z_height" in ln
        ],
        "min_width": float(min(w for ws in width_by_feature.values() for w in ws)),
        "max_width": float(max(w for ws in width_by_feature.values() for w in ws)),
        "q_over_35": [r for r in flows if r["q"] > 35.0][:5],
        "n_q_over_35": sum(1 for r in flows if r["q"] > 35.0),
        "n_q_over_27_46": sum(1 for r in flows if r["q"] > 27.46),
    }
    # keep a compact per-layer series for the report's slope check
    result["series"] = [
        {
            "layer": r["layer"],
            "z": r["z_comment"],
            "station": r["station"],
            "t": r["thickness_ann"],
            "region": r["region_ann"],
            "ymin": r["outer_center_ymin"],
            "ymax": r["outer_center_ymax"],
            "xmin": r["outer_center_xmin"],
            "xmax": r["outer_center_xmax"],
            "x_span": r["x_span"],
            "y_span": r["y_center_span"],
            "y_face": None
            if r["y_face_lo"] is None
            else round(r["y_face_hi"] - r["y_face_lo"], 4),
            "wb": None if not r["edge_w"] else r["edge_w"].get("bottom"),
            "wt": None if not r["edge_w"] else r["edge_w"].get("top"),
            "types": r["types"],
        }
        for r in layer_rows
    ]
    return result


def _brief(r):
    if r is None:
        return None
    return {
        "layer": r["layer"],
        "z": r.get("z_comment"),
        "station": r.get("station"),
        "thickness_ann": r.get("thickness_ann"),
        "region": r.get("region_ann"),
        "types": r.get("types"),
        "ymin": r.get("outer_center_ymin"),
        "ymax": r.get("outer_center_ymax"),
        "y_center_span": r.get("y_center_span"),
        "y_face_lo": r.get("y_face_lo"),
        "y_face_hi": r.get("y_face_hi"),
        "x_span": r.get("x_span"),
        "edge_w": r.get("edge_w"),
        "z_from_Y_top": r.get("z_from_Y_top"),
        "y_from_Z_minus_z_top": r.get("y_from_Z_minus_z_top"),
        "ann_sum": r.get("ann_minus_station_plus"),
    }


def wall_overlaps(layers):
    """Parallel outer/inner centerline spacing on the four sides."""
    gaps = []
    for layer in layers:
        groups = {"Outer wall": [], "Inner wall": []}
        for m in layer["moves"]:
            extrude, *_r, L, _dz = classify_move(m)
            if extrude and m["feature"] in groups:
                groups[m["feature"]].append(m)
        if not groups["Inner wall"] or not groups["Outer wall"]:
            continue

        def sides(segs):
            out = {"bottom": [], "top": [], "left": [], "right": []}
            ys = [c for m in segs for c in (m["y0"], m["y1"])]
            xs = [c for m in segs for c in (m["x0"], m["x1"])]
            ymin, ymax, xmin, xmax = min(ys), max(ys), min(xs), max(xs)
            for m in segs:
                dx = abs(m["x1"] - m["x0"])
                dy = abs(m["y1"] - m["y0"])
                my = (m["y0"] + m["y1"]) / 2
                mx = (m["x0"] + m["x1"]) / 2
                if dx >= dy and abs(my - ymin) < 0.08:
                    out["bottom"].append(m)
                elif dx >= dy and abs(my - ymax) < 0.08:
                    out["top"].append(m)
                elif dy > dx and abs(mx - xmin) < 0.08:
                    out["left"].append(m)
                elif dy > dx and abs(mx - xmax) < 0.08:
                    out["right"].append(m)
            return out

        o = sides(groups["Outer wall"])
        i = sides(groups["Inner wall"])
        for side in ("bottom", "top", "left", "right"):
            if not o[side] or not i[side]:
                continue
            if side in ("bottom", "top"):
                yo = float(np.mean([(m["y0"] + m["y1"]) / 2 for m in o[side]]))
                yi = float(np.mean([(m["y0"] + m["y1"]) / 2 for m in i[side]]))
                dist = abs(yo - yi)
            else:
                xo = float(np.mean([(m["x0"] + m["x1"]) / 2 for m in o[side]]))
                xi = float(np.mean([(m["x0"] + m["x1"]) / 2 for m in i[side]]))
                dist = abs(xo - xi)
            wo = float(np.mean([m["width"] for m in o[side]]))
            wi = float(np.mean([m["width"] for m in i[side]]))
            overlap = (wo + wi) / 2 - dist
            gaps.append(
                {
                    "layer": layer["index"],
                    "side": side,
                    "dist": dist,
                    "w_outer": wo,
                    "w_inner": wi,
                    "overlap": overlap,
                }
            )
    by_side = defaultdict(list)
    for g in gaps:
        by_side[g["side"]].append(g["overlap"])
    return {
        "n_pairs": len(gaps),
        "by_side": {k: summarize(v) for k, v in by_side.items()},
        "all": summarize([g["overlap"] for g in gaps]),
        "min_example": min(gaps, key=lambda g: g["overlap"]) if gaps else None,
        "max_example": max(gaps, key=lambda g: g["overlap"]) if gaps else None,
    }


def gyroid_anchor(layers, tol=0.20):
    """Fraction of gyroid extrusion endpoints within tol mm of an inner-wall segment."""
    total = 0
    near = 0
    min_d = []
    for layer in layers:
        walls = []
        gy = []
        for m in layer["moves"]:
            extrude, *_r, L, _dz = classify_move(m)
            if not extrude:
                continue
            if m["feature"] == "Inner wall":
                walls.append(m)
            elif m["feature"] == "Sparse infill":
                gy.append(m)
        if not gy:
            continue
        for m in gy:
            for pt in ((m["x0"], m["y0"]), (m["x1"], m["y1"])):
                total += 1
                d = _min_dist_to_segs(pt, walls)
                if d is None:
                    continue
                min_d.append(d)
                if d <= tol:
                    near += 1
    return {
        "endpoints": total,
        "within_0.20_mm_of_inner": near,
        "fraction": None if not total else near / total,
        "dist": summarize(min_d),
    }


def _min_dist_to_segs(pt, segs):
    if not segs:
        return None
    px, py = pt
    best = 1e9
    for m in segs:
        ax, ay, bx, by = m["x0"], m["y0"], m["x1"], m["y1"]
        vx, vy = bx - ax, by - ay
        l2 = vx * vx + vy * vy
        if l2 < 1e-12:
            d = math.hypot(px - ax, py - ay)
        else:
            t = max(0.0, min(1.0, ((px - ax) * vx + (py - ay) * vy) / l2))
            d = math.hypot(px - (ax + t * vx), py - (ay + t * vy))
        if d < best:
            best = d
    return best


def fit_gyroid(segments, layer_rows):
    if not segments:
        return {"status": "no sparse infill segments"}
    # sample midpoints
    pts = []
    lengths = []
    for m in segments:
        L = move_length_xy(m)
        if not L:
            continue
        lengths.append(L)
        z_m = m["z1"]
        if z_m is None:
            continue
        xm = (m["x0"] + m["x1"]) / 2
        ym = (m["y0"] + m["y1"]) / 2
        # physical frame implied by X=x, Y=sqrt(2)*z, Z=y+z
        z_phys = ym / SQRT2
        y_phys = z_m - z_phys
        x_phys = xm - X_CENTER
        pts.append((x_phys, y_phys, z_phys, xm, ym, z_m, m["line"]))
    if len(pts) < 20:
        return {"status": "too few points", "n": len(pts)}
    arr = np.asarray(pts, dtype=float)
    # subsample for the search
    step = max(1, len(arr) // 4000)
    s = arr[::step]

    def gyroid(x, y, z):
        return (
            np.sin(x) * np.cos(y) + np.sin(y) * np.cos(z) + np.sin(z) * np.cos(x)
        )

    periods = np.linspace(2.0, 16.0, 57)
    phases = np.linspace(0.0, 2 * np.pi, 16, endpoint=False)
    frames = {
        "physical_xyz": (s[:, 0], s[:, 1], s[:, 2]),
        "machine_XYz": (s[:, 3] - X_CENTER, s[:, 4], s[:, 5]),
        "physical_x_only_phase_on_z": (s[:, 0], s[:, 2], s[:, 2]),
    }
    best = None
    for name, (xs, ys, zs) in frames.items():
        for period in periods:
            k = 2 * math.pi / period
            for phase in phases:
                f = gyroid(k * xs, k * ys, k * zs + phase)
                med = float(np.median(np.abs(f)))
                # random-field scale of |f| is about 0.5-0.8; surface should be ~0
                rec = {"frame": name, "period_mm": float(period), "phase": float(phase), "median_abs": med}
                if best is None or med < best["median_abs"]:
                    best = rec
    # also a 2D gyroid in the layer plane: sin(kx)cos(kY)+sin(kY)cos(kz)+sin(kz)cos(kx)
    # with z = layer height index, Y machine, x physical. Already covered by machine frame.
    # Report segment length and a coarse X-spacing on the thickest layer.
    thick = max(layer_rows, key=lambda r: r["y_center_span"] or 0)
    # polyline lengths: consecutive gyroid extrusions
    poly_lens = []
    run = 0
    prev_line = None
    for m in segments:
        if prev_line is not None and m["line"] == prev_line + 2:
            # WIDTH comment sits between moves, so line gap is 2 when continuous? not reliable
            pass
        prev_line = m["line"]
        run += 1
    # A polyline breaks when the next gyroid extrusion is not the next motion
    # line (a WIDTH comment sits between continuous moves, so a gap of 2 is
    # still one polyline; a travel inserts a larger gap).
    counts = []
    cur_n = 0
    last = None
    for m in segments:
        if last is not None and m["line"] - last <= 3:
            cur_n += 1
        else:
            if cur_n:
                counts.append(cur_n)
            cur_n = 1
        last = m["line"]
    if cur_n:
        counts.append(cur_n)

    return {
        "n_segments": len(segments),
        "n_midpoints_fit": int(s.shape[0]),
        "segment_length_mm": summarize(lengths),
        "vertices_per_polyline": summarize(counts),
        "best_zero_isosurface": best,
        "interpretation": (
            "median |f| near 0 would support the candidate isosurface; "
            "values near the random-field median (about 0.4 to 0.7) do not"
        ),
        "thickest_layer": thick["layer"],
        "n_polylines": len(counts),
    }


def run_gates(text: str):
    sys.path.insert(0, str(REPO))
    sys.path.insert(0, str(REPO / "scripts" / "g2b_heelmod"))
    from validation.belt_gcode_gate import GcodeValidator
    import check_gcode

    v = GcodeValidator(str(GCODE), text=text)
    fails, warns = v.validate()
    cli = {
        "slicer_detected": v.slicer,
        "results": [{"status": s, "rule": r, "message": m} for s, r, m in v.results],
        "exit_meaning": "PASS" if not fails and not warns else ("FAIL" if fails else "WARN"),
    }
    # Force the rule functions even when detect_slicer skips them.
    forced = GcodeValidator(str(GCODE), text=text)
    forced.slicer = "orcaslicer"
    ff, fw = forced.validate()
    forced_report = {
        "note": "slicer forced to orcaslicer so the R rules actually run; the CLI does not do this",
        "z_only_counted_by_R3": len(forced.z_only_moves),
        "z_only_first": forced.z_only_moves[:2],
        "z_only_last": forced.z_only_moves[-1] if forced.z_only_moves else None,
        "first_layer_y_min": min(forced.first_layer_y) if forced.first_layer_y else None,
        "first_layer_y_max": max(forced.first_layer_y) if forced.first_layer_y else None,
        "gantry_violations": len(forced.gantry_violations),
        "unknown_pos_model_moves": forced.unknown_pos_model_moves,
        "model_layers": forced.model_layer_count,
        "results": [{"status": s, "rule": r, "message": m} for s, r, m in forced.results],
    }
    check = {"status": "PASS", "message": ""}
    try:
        check_gcode.check(text, None)
        check["message"] = "check_gcode ok (CONFIG toe_first and slow_down_layer_time)"
    except SystemExit as exc:
        check["status"] = "FAIL"
        check["message"] = str(exc)
    return {"cli_as_shipped": cli, "rules_forced": forced_report, "check_gcode": check}


def runtime_probe():
    """One-layer cost anchors. Not a full slice."""
    out = {}
    # numpy gyroid grid the size of one thick insole section
    t0 = time.perf_counter()
    xs = np.linspace(-40, 40, 320)
    ys = np.linspace(0, 20, 80)
    X, Y = np.meshgrid(xs, ys, indexing="xy")
    k = 2 * math.pi / 6.0
    for _ in range(450):
        f = np.sin(k * X) * np.cos(k * Y) + np.sin(k * Y) * np.cos(0.3) + np.sin(0.3) * np.cos(k * X)
        mask = np.abs(f) < 0.05
    out["numpy_gyroid_450_layers_s"] = time.perf_counter() - t0
    out["numpy_grid"] = [int(xs.size), int(ys.size)]

    import shapely
    from shapely.geometry import Polygon, LineString

    # rectangle similar to a ramp section, offset inward twice
    rect = Polygon([(0, 0), (36, 0), (36, 12), (0, 12)])
    t0 = time.perf_counter()
    for _ in range(450):
        inner = rect.buffer(-0.5, join_style=2)
        inner2 = inner.buffer(-0.5, join_style=2)
        _ = inner2.area
    out["shapely_rect_offset_450_s"] = time.perf_counter() - t0

    # a wiggly insole-like ring, ~400 vertices
    theta = np.linspace(0, 2 * np.pi, 400, endpoint=False)
    rad = 40 + 8 * np.sin(3 * theta)
    ring = Polygon(np.c_[140 + rad * np.cos(theta), 30 + 0.35 * rad * np.sin(theta)])
    t0 = time.perf_counter()
    for _ in range(50):
        a = ring.buffer(-0.5)
        b = a.buffer(-0.5)
        _ = b.area
    dt = time.perf_counter() - t0
    out["shapely_400vert_offset_50_s"] = dt
    out["shapely_400vert_per_layer_ms"] = dt / 50 * 1000
    out["shapely_version"] = shapely.__version__
    # naive python segment loop
    nseg = 8000
    rng = np.random.default_rng(0)
    segs = rng.random((nseg, 4))
    t0 = time.perf_counter()
    acc = 0.0
    for i in range(nseg):
        acc += math.hypot(segs[i, 2] - segs[i, 0], segs[i, 3] - segs[i, 1])
    out["python_loop_8000_segments_s"] = time.perf_counter() - t0
    out["loop_checksum"] = acc
    return out


def stl_info():
    import struct

    data = STL.read_bytes()
    n = struct.unpack_from("<I", data, 80)[0]
    rec = np.dtype([("n", "<f4", 3), ("v", "<f4", (3, 3)), ("attr", "<u2")])
    arr = np.frombuffer(data, dtype=rec, count=n, offset=84)
    v = arr["v"].reshape(-1, 3)
    mn = v.min(0)
    mx = v.max(0)
    return {
        "path": str(STL.relative_to(REPO)),
        "sha256": sha256_file(STL),
        "triangles": int(n),
        "bounds_min_mm": [float(x) for x in mn],
        "bounds_max_mm": [float(x) for x in mx],
        "span_mm": [float(x) for x in (mx - mn)],
        "note": "Public repo fixture. Not the private ApexCore_Single_Insole.stl. Not belt-placed.",
    }


def corrections(measured):
    """Definitions that the first pass stated too loosely.

    Perimeter seam is the outer-wall loop, not the layer's first extrusion.
    A top-surface crossing is an intersection with the outer top edge on a
    layer that actually has a top edge distinct from the belt edge.
    """
    series = measured["series"]
    # envelope identity: face span / sqrt(2) == annotated thickness
    seam_miss = []
    seam_rows = measured.get("outer_seam_rows") or []
    for r in seam_rows:
        sx, sy = r["outer_start"]
        ex, ey = r["outer_end"]
        if abs(sx - X_CENTER) > 0.02 or abs(sy - 0.09) > 0.02 or abs(ex - X_CENTER) > 0.02 or abs(ey - 0.09) > 0.02:
            seam_miss.append(r["layer"])
    env_err = []
    y_lo = []
    for r in series:
        if r["y_face"] is None or r["t"] is None:
            continue
        env_err.append(r["y_face"] / SQRT2 - r["t"])
        if r["wb"] is not None and r["ymin"] is not None:
            y_lo.append(r["ymin"] - r["wb"] / 2)
    z_err = []
    for i, r in enumerate(series, start=1):
        if r["z"] is None:
            continue
        z_err.append(r["z"] - round(i * LAYER_DZ, 3))
    # classes from types
    classes = Counter()
    for r in series:
        types = set(r["types"])
        if types <= {"Outer wall"} and r["y_span"] is not None and r["y_span"] < 0.05:
            classes["single_toe_bead"] += 1
        elif types <= {"Outer wall"}:
            classes["single_outer_loop"] += 1
        elif "Gap infill" in types and "Inner wall" not in types:
            classes["solid_gap_plus_outer"] += 1
        elif "Sparse infill" in types and "Inner wall" in types:
            classes["gyroid_two_walls"] += 1
        else:
            classes["other"] += 1
    return {
        "outer_face_span_over_sqrt2_minus_annotated_thickness": summarize(env_err),
        "nominal_bottom_face_Y": summarize(y_lo),
        "z_comment_minus_round_i_times_sqrt2_h": summarize(z_err),
            "layer_classes": dict(classes),
        "outer_seam_layers": len(seam_rows),
        "outer_seam_misses_x140_y0_090": seam_miss,
        "travel_recount_note": (
            "perimeter_cross_by_wall_and_comment is the proper-intersection count. "
            "It contains only Inner wall gyroid approach and return. "
            "n_top_crossings counts the layer-1 belt-line retrace, which is collinear "
            "with the only bead on that layer and is not a top-surface crossing."
        ),
    }


def main():
    digest = sha256_file(GCODE)
    text = GCODE.read_text(encoding="utf-8", errors="replace")
    lines = text.splitlines()
    parsed = parse(lines)
    measured = analyze(parsed)
    measured["corrections"] = corrections(measured)
    gates = run_gates(text)
    probe = runtime_probe()
    stl = stl_info()
    # config conflicts of interest: a few keys, extracted simply
    config = {}
    on = False
    for ln in lines:
        if ln.startswith("; CONFIG_BLOCK_START"):
            on = True
            continue
        if ln.startswith("; CONFIG_BLOCK_END"):
            break
        if on and ln.startswith("; ") and " = " in ln:
            k, val = ln[2:].split(" = ", 1)
            if k in {
                "nozzle_diameter",
                "layer_height",
                "initial_layer_print_height",
                "outer_wall_speed",
                "inner_wall_speed",
                "sparse_infill_speed",
                "gap_infill_speed",
                "travel_speed",
                "initial_layer_speed",
                "default_acceleration",
                "outer_wall_acceleration",
                "travel_acceleration",
                "retraction_length",
                "filament_retraction_length",
                "enable_pressure_advance",
                "pressure_advance",
                "filament_flow_ratio",
                "outer_wall_flow_ratio",
                "inner_wall_flow_ratio",
                "sparse_infill_flow_ratio",
                "gap_fill_flow_ratio",
                "first_layer_flow_ratio",
                "sparse_infill_density",
                "sparse_infill_pattern",
                "wall_loops",
                "wall_generator",
                "nozzle_temperature",
                "filament_max_volumetric_speed",
                "max_layer_height",
                "print_direction",
                "slow_down_layer_time",
                "use_relative_e_distances",
                "infill_wall_overlap",
                "outer_wall_line_width",
                "line_width",
                "belt_angle",
                "printer_structure",
            }:
                config[k] = val
    doc = {
        "source": str(GCODE.relative_to(REPO)),
        "sha256": digest,
        "sha256_expected": EXPECTED_SHA,
        "sha256_match": digest == EXPECTED_SHA,
        "n_lines": len(lines),
        "stl_fixture": stl,
        "config_keys_sampled": config,
        "measurements": measured,
        "gates": gates,
        "runtime_probe": probe,
        "private_inputs_absent": [
            "VertexSlice_ApexCore_Gyroid_Ramp_v3_CuraSpeeds.gcode",
            "ApexCore_Single_Insole.stl",
            "ApexCore_Single_Insole_Gyroid_Test.gcode",
            "cura_reference_1mm.gcode",
            "VertexSlice_ApexCore_Gyroid_1p5_to_10mm_Ramp_v2.gcode",
        ],
    }
    OUT.write_text(json.dumps(doc, indent=2), encoding="utf-8")
    print(json.dumps({
        "sha_match": doc["sha256_match"],
        "layers": measured["n_layers"],
        "regions": measured["regions"],
        "peak_q": measured["peak_q"],
        "formula_rel": measured["formula_rel"],
        "narrow": measured["narrow_n"],
        "z_only": measured["n_z_only"],
        "top_cross": measured["n_top_crossings"],
        "peri_cross": measured["n_perimeter_crossings"],
        "outside": measured["n_outside_face_travels"],
        "seam_exceptions": measured["n_seam_exceptions"],
        "gyroid_best": measured["gyroid_fit"].get("best_zero_isosurface"),
        "anchor": measured["gyroid_anchor"],
        "overlaps": measured["overlaps"]["by_side"],
        "x_span": measured["x_span"],
        "slope": measured["slope_fit"],
        "cli": gates["cli_as_shipped"]["exit_meaning"],
        "cli_slicer": gates["cli_as_shipped"]["slicer_detected"],
        "forced": [(r["status"], r["rule"]) for r in gates["rules_forced"]["results"]],
        "check": gates["check_gcode"],
        "z_step": measured["z_step"],
        "transition": {
            "last_solid": measured["last_solid_ann"],
            "first_sparse": measured["first_sparse_ann"],
            "gap_solid": measured["interior_clear_last_solid"],
            "gap_sparse": measured["interior_clear_first_sparse"],
        },
        "speeds_role": measured["speeds_by_role"],
        "dir_el": measured["dir_el"],
        "time_min": measured["time_s_commanded_no_accel"] / 60,
        "filament_mm": measured["e_positive_mm"],
        "runtime": probe,
        "y_bottom": measured["unique_y_bottom_rounded_3"],
        "seam_dx": measured["seam_start_dx"],
    }, indent=2))


if __name__ == "__main__":
    main()
