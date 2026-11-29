#!/usr/bin/env python3
"""Corrections required by the Phase 0 review.

Read-only. Writes a summary JSON under /tmp. Does not modify gates,
references, or production code.

The belt advance written here is analysis-only G-code under /tmp. Every
Z-bearing move has a real X displacement of one local bead width along the
belt-facing centerline. Restating the same XY with a zero delta is not used.
"""
from __future__ import annotations

import importlib.util
import json
import math
import re
from collections import Counter
from pathlib import Path

import numpy as np

REPO = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location(
    "phase0_bundle",
    Path(__file__).resolve().parent / "analyze_phase0_bundle.py",
)
bundle = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(bundle)

H = bundle.H
SQRT2 = bundle.SQRT2
FA = bundle.FA
AXIS = bundle.AXIS
NOZZLE_R = 0.5
PUBLIC = REPO / "experiments/native_slicer_handoff/references/approved_ramp_v3.gcode"
V3 = Path("/tmp/vertexslice-native-references/VertexSlice_ApexCore_Gyroid_Ramp_v3_CuraSpeeds.gcode")
OUT = Path("/tmp/vertexslice-phase0-corrections.json")
COMMITTED = Path(__file__).resolve().parent / "phase0_correction_measurements.json"
REWRITE = Path("/tmp/vertexslice-phase0-rewrite/ramp_v3_belt_chord.gcode")


def area(w: float, h: float = H) -> float:
    return h * (w - h) + math.pi * h * h / 4.0


def flow(w: float, speed: float, h: float = H) -> float:
    return area(w, h) * speed


def seg_dist(a, b, c, d) -> float:
    """Minimum distance between segments ab and cd.

    Real-time collision detection (Ericson): parameters are clamped, and a
    clamp on one segment recomputes the other. Crossing segments return 0.
    """
    ax, ay = a
    bx, by = b
    cx, cy = c
    dx, dy = d
    d1x, d1y = bx - ax, by - ay
    d2x, d2y = dx - cx, dy - cy
    rx, ry = ax - cx, ay - cy
    a_ = d1x * d1x + d1y * d1y
    e = d2x * d2x + d2y * d2y
    f = d2x * rx + d2y * ry
    eps = 1e-18

    def clamp(t):
        return 0.0 if t < 0.0 else 1.0 if t > 1.0 else t

    if a_ <= eps and e <= eps:
        s, t = 0.0, 0.0
    elif a_ <= eps:
        s = 0.0
        t = clamp(f / e)
    elif e <= eps:
        t = 0.0
        s = clamp(-(d1x * rx + d1y * ry) / a_)
    else:
        b_ = d1x * d2x + d1y * d2y
        c_ = d1x * rx + d1y * ry
        denom = a_ * e - b_ * b_
        s = clamp((b_ * f - c_ * e) / denom) if denom > eps else 0.0
        t = (b_ * s + f) / e
        if t < 0.0:
            t = 0.0
            s = clamp(-c_ / a_)
        elif t > 1.0:
            t = 1.0
            s = clamp((b_ - c_) / a_)
    px, py = ax + d1x * s, ay + d1y * s
    qx, qy = cx + d2x * t, cy + d2y * t
    return math.hypot(px - qx, py - qy)


def _check_seg_dist() -> None:
    assert seg_dist((0, 0), (10, 0), (0, 0.62), (10, 0.62)) == 0.62
    assert seg_dist((0, 0), (1, 1), (0, 1), (1, 0)) < 1e-9
    assert abs(seg_dist((0, 0), (1, 0), (2, 1), (3, 1)) - math.hypot(1, 1)) < 1e-9


def catalog_z(path: Path) -> list[dict]:
    x = y = z = None
    seen = False
    rows = []
    for lineno, raw in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
        cmd = raw.split(";", 1)[0].strip()
        if not cmd:
            continue
        code = cmd.split()[0].upper()
        axes = {m.group(1): float(m.group(2)) for m in AXIS.finditer(cmd)}
        if code not in ("G0", "G1"):
            continue
        de = axes.get("E")
        extrude = de is not None and de > 0.01 and ("X" in axes or "Y" in axes)
        z_only = "Z" in axes and "X" not in axes and "Y" not in axes and "E" not in axes
        if z_only:
            rows.append({
                "line": lineno,
                "x_before": x,
                "y_before": y,
                "z_before": z,
                "z_after": axes["Z"],
                "feed": axes.get("F", None),
                "dx": 0.0,
                "dy": 0.0,
                "dz": None if z is None else axes["Z"] - z,
                "r3_counts": bool(seen),
                "r3_reason": "Z word and no X, Y, or E word" if seen else "before first extrusion, R3 does not count it",
                "raw": cmd,
            })
        if "X" in axes:
            x = axes["X"]
        if "Y" in axes:
            y = axes["Y"]
        if "Z" in axes:
            z = axes["Z"]
        if extrude:
            seen = True
    return rows


def length_from_moves(parsed) -> dict:
    """Width, station, and slope from executed outer-wall moves, in both frames.

    Machine X span of the outer faces is the across-belt width.
    Machine Z is y_along + z_height, not a length.
    Part-frame thickness is the outer-face Y span divided by √2.
    Part-frame station is Z − thickness, which is the identity the file's
    own layer comments use (station + thickness = Z).
    """
    rows = []
    for layer in parsed["layers"]:
        z = layer["z_comment"]
        if z is None:
            continue
        horiz = []
        verts = []
        for m in layer["moves"]:
            if m.get("feature") != "Outer wall" or not m.get("e") or m["e"] <= 0.01 or m["x0"] is None or not m.get("width"):
                continue
            dx = abs(m["x1"] - m["x0"])
            dy = abs(m["y1"] - m["y0"])
            if dx > 5 and dy < 0.05:
                horiz.append(m)
            if dy > 0.2 and dx < 0.05:
                verts.append(m)
        if not horiz:
            continue
        bot = min(horiz, key=lambda m: m["y0"])
        top = max(horiz, key=lambda m: m["y0"])
        y_bot_c = bot["y0"]
        y_top_c = top["y0"]
        w_bot = bot["width"]
        w_top = top["width"]
        y_bot_face = y_bot_c - w_bot / 2.0
        y_top_face = y_top_c + w_top / 2.0
        thickness = (y_top_face - y_bot_face) / SQRT2
        station = z - thickness
        if verts:
            left = min(verts, key=lambda m: m["x0"])
            right = max(verts, key=lambda m: m["x0"])
            x_face_lo = left["x0"] - left["width"] / 2.0
            x_face_hi = right["x0"] + right["width"] / 2.0
        else:
            x_face_lo = min(m["x0"] for m in horiz) - w_bot / 2.0
            x_face_hi = max(m["x1"] for m in horiz) + w_bot / 2.0
        rows.append({
            "layer": layer["index"],
            "Z": z,
            "comment_station": layer.get("station"),
            "comment_thickness": layer.get("thickness"),
            "thickness": thickness,
            "station": station,
            "x_face_lo": x_face_lo,
            "x_face_hi": x_face_hi,
            "y_bot_c": y_bot_c,
            "y_top_c": y_top_c,
            "y_bot_face": y_bot_face,
            "y_top_face": y_top_face,
            "y_along_belt_center": z - y_bot_c / SQRT2,
            "z_height_belt_center": y_bot_c / SQRT2,
            "y_along_top_face": z - y_top_face / SQRT2,
            "z_height_top_face": y_top_face / SQRT2,
        })
    slope_rows = [r for r in rows if r["station"] > 0.2]
    st = np.array([r["station"] for r in slope_rows])
    th = np.array([r["thickness"] for r in slope_rows])
    design = 1.5 + 0.1 * st
    coef = np.polyfit(st, th, 1)
    comment_t = [abs(r["thickness"] - r["comment_thickness"]) for r in rows if r["comment_thickness"] is not None]
    comment_s = [abs(r["station"] - r["comment_station"]) for r in rows if r["comment_station"] is not None]
    stations = [1, 2, 3, 28, 146]
    picked = []
    for r in rows:
        if r["layer"] in stations:
            picked.append({k: (round(v, 4) if isinstance(v, float) else v) for k, v in r.items()})
    return {
        "layers": len(rows),
        "machine_X_face_span_mm": max(r["x_face_hi"] for r in rows) - min(r["x_face_lo"] for r in rows),
        "machine_X_face_min": min(r["x_face_lo"] for r in rows),
        "machine_X_face_max": max(r["x_face_hi"] for r in rows),
        "machine_X_face_span_max_abs_deviation_from_36": max(abs((r["x_face_hi"] - r["x_face_lo"]) - 36.0) for r in rows),
        "machine_Z_first": rows[0]["Z"],
        "machine_Z_last": rows[-1]["Z"],
        "machine_Z_span": rows[-1]["Z"] - rows[0]["Z"],
        "belt_edge_y_along_first": rows[0]["y_along_belt_center"],
        "belt_edge_y_along_last": rows[-1]["y_along_belt_center"],
        "belt_edge_height_mm": rows[0]["z_height_belt_center"],
        "part_station_first": rows[0]["station"],
        "part_station_last": rows[-1]["station"],
        "part_thickness_first": rows[0]["thickness"],
        "part_thickness_last": rows[-1]["thickness"],
        "fitted_slope_mm_per_mm": float(coef[0]),
        "fitted_intercept_mm": float(coef[1]),
        "max_abs_error_vs_1_5_plus_0_1_station": float(np.max(np.abs(th - design))),
        "slope_mm_thickness_per_10_mm_travel": float(coef[0] * 10),
        "spec_slope_length_mm": (10.0 - 1.5) / 0.1,
        "max_abs_thickness_vs_comment": max(comment_t) if comment_t else None,
        "max_abs_station_vs_comment": max(comment_s) if comment_s else None,
        "samples": picked,
        "note": "36 mm is the machine-X face width. 85 mm is (10-1.5)/0.1, the part-frame slope. Machine Z at the thick end is station + thickness, about 95 mm, because Z = y + z.",
    }


def rewrite_belt_chord(text: str) -> dict:
    """Replace each bare Z advance with a real move along the belt face.

    The nozzle travels one local bead width in +X at constant Y while Z
    advances, then returns to the same X at the new Z. Y is the belt-facing
    centerline. Extrusion lines are not edited. A zero-delta XY restatement
    is not emitted.
    """
    lines = text.splitlines()
    x = y = None
    width = 1.0
    out = []
    chords = []
    for raw in lines:
        mw = bundle.WIDTH_RE.match(raw.strip())
        if mw:
            width = float(mw.group(1))
            out.append(raw)
            continue
        cmd = raw.split(";", 1)[0].strip()
        axes = {m.group(1): float(m.group(2)) for m in AXIS.finditer(cmd)} if cmd else {}
        code = cmd.split()[0].upper() if cmd else ""
        z_only = code == "G1" and "Z" in axes and "X" not in axes and "Y" not in axes and "E" not in axes
        if z_only:
            if x is None or y is None:
                raise SystemExit("Z advance before any XY position")
            w = max(width, 0.5)
            feed = axes.get("F", 600.0)
            x2 = x + w
            out.append(f"G1 X{x2:.3f} Y{y:.3f} Z{axes['Z']:.3f} F{feed:.0f}")
            out.append(f"G1 X{x:.3f} Y{y:.3f} F{feed:.0f}")
            chords.append({
                "from_x": x,
                "to_x": x2,
                "y": y,
                "z": axes["Z"],
                "dx": w,
                "dy": 0.0,
                "feed": feed,
                "on_belt_face": abs(y - 0.090) < 0.002,
            })
            # position returns to x, y; Z updates
            continue
        out.append(raw)
        if code in ("G0", "G1"):
            if "X" in axes:
                x = axes["X"]
            if "Y" in axes:
                y = axes["Y"]
    return {
        "text": "\n".join(out) + "\n",
        "n": len(chords),
        "dx": bundle.summarize([c["dx"] for c in chords]),
        "all_on_belt_face_y_0_090": all(c["on_belt_face"] for c in chords),
        "y_values": sorted({round(c["y"], 3) for c in chords}),
        "min_dx": min(c["dx"] for c in chords),
    }


def wall_overlap(parsed) -> dict:
    """Overlap of adjacent parallel beads. Opposite faces of a thick section are not a pair."""
    from collections import defaultdict

    vals = []
    for layer in parsed["layers"]:
        grouped = {"X": defaultdict(list), "Y": defaultdict(list)}
        for m in layer["moves"]:
            if m.get("feature") not in ("Outer wall", "Inner wall", "Gap infill"):
                continue
            if not m.get("e") or m["e"] <= 0.01 or m["x0"] is None or not m.get("width"):
                continue
            dx = abs(m["x1"] - m["x0"])
            dy = abs(m["y1"] - m["y0"])
            if dx > 5 and dy < 0.05:
                grouped["Y"][round(m["y0"], 3)].append(m["width"])
            elif dy > 0.2 and dx < 0.05:
                grouped["X"][round(m["x0"], 3)].append(m["width"])
        for axis in ("X", "Y"):
            pos = sorted(grouped[axis])
            for p0, p1 in zip(pos, pos[1:]):
                gap = p1 - p0
                if gap < 1e-6 or gap >= 1.2:
                    continue
                w0 = sum(grouped[axis][p0]) / len(grouped[axis][p0])
                w1 = sum(grouped[axis][p1]) / len(grouped[axis][p1])
                vals.append((w0 + w1) / 2.0 - gap)
    return {
        "n_adjacent_pairs": len(vals),
        "overlap_mm": bundle.summarize(vals),
        "definition": "overlap = (w_a+w_b)/2 - centerline spacing, adjacent parallel beads only (spacing under 1.2 mm)",
    }


def chains_of(segments, tol=0.05):
    unused = set(range(len(segments)))
    chains = []
    while unused:
        i = unused.pop()
        chain = [i]
        grew = True
        while grew:
            grew = False
            ends = []
            for j in chain:
                a, b = segments[j][0], segments[j][1]
                ends.append(a)
                ends.append(b)
            for j in list(unused):
                a, b = segments[j][0], segments[j][1]
                if any(math.hypot(p[0] - q[0], p[1] - q[1]) <= tol for p in (a, b) for q in ends):
                    unused.remove(j)
                    chain.append(j)
                    grew = True
                    break
        chains.append(chain)
    return chains


def gyroid_anchor(parsed) -> dict:
    same = []
    adjacent = []
    for i, layer in enumerate(parsed["layers"]):
        if layer.get("region") != "SPARSE":
            continue
        gyro = []
        walls = []
        for m in layer["moves"]:
            if not m.get("e") or m["e"] <= 0.01 or m["x0"] is None or not m.get("width"):
                continue
            seg = ((m["x0"], m["y0"]), (m["x1"], m["y1"]), m["width"], m.get("feature"))
            if m.get("feature") == "Sparse infill":
                gyro.append(seg)
            elif m.get("feature") == "Inner wall":
                walls.append(seg)
        for a, b, wg, _ in gyro:
            best = None
            bw = None
            for c, d, ww, _ in walls:
                dist = seg_dist(a, b, c, d)
                if best is None or dist < best:
                    best = dist
                    bw = ww
            if best is None:
                continue
            overlap = (wg + bw) / 2 - best
            same.append(overlap)
        if i + 1 < len(parsed["layers"]) and parsed["layers"][i + 1].get("region") == "SPARSE":
            nxt = []
            for m in parsed["layers"][i + 1]["moves"]:
                if m.get("feature") == "Sparse infill" and m.get("e") and m["e"] > 0.01 and m["x0"] is not None and m.get("width"):
                    nxt.append(((m["x0"], m["y0"]), (m["x1"], m["y1"]), m["width"]))
            # sample every gyroid segment against the next layer, bbox-pruned
            for a, b, wg, _ in gyro[::2]:
                best = None
                bw = None
                mid = ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
                for c, d, ww in nxt:
                    if abs((c[0] + d[0]) / 2 - mid[0]) > 3 and abs((c[1] + d[1]) / 2 - mid[1]) > 3:
                        continue
                    dist = seg_dist(a, b, c, d)
                    if best is None or dist < best:
                        best = dist
                        bw = ww
                if best is None:
                    continue
                adjacent.append((wg + bw) / 2 - best)
    same_a = np.asarray(same, dtype=float)
    adj_a = np.asarray(adjacent, dtype=float)
    return {
        "same_layer_inner_wall_envelope_overlap_mm": bundle.summarize(same),
        "same_layer_positive_overlap_fraction": float(np.mean(same_a > 0)) if len(same_a) else None,
        "same_layer_overlap_ge_0_05_fraction": float(np.mean(same_a >= 0.05)) if len(same_a) else None,
        "adjacent_layer_gyroid_envelope_overlap_mm": bundle.summarize(adjacent),
        "adjacent_positive_overlap_fraction": float(np.mean(adj_a > 0)) if len(adj_a) else None,
        "definition": "overlap = (w_a+w_b)/2 - centerline distance. Positive means the bead envelopes intersect. Same-layer uses the inner wall. Adjacent-layer uses the next sparse layer's gyroid, in machine XY.",
    }


def chain_anchor(parsed) -> dict:
    """Closest approach of each gyroid chain to the inner wall, using both widths."""
    overlaps = []
    dists = []
    widths = []
    spacings = []
    for layer in parsed["layers"]:
        if layer.get("region") != "SPARSE":
            continue
        gyro = []
        walls = []
        for m in layer["moves"]:
            if not m.get("e") or m["e"] <= 0.01 or m["x0"] is None or not m.get("width"):
                continue
            seg = ((m["x0"], m["y0"]), (m["x1"], m["y1"]), m["width"])
            if m.get("feature") == "Sparse infill":
                gyro.append(seg)
            elif m.get("feature") == "Inner wall":
                walls.append(seg)
        if not gyro or not walls:
            continue
        for chain in chains_of(gyro):
            best = None
            bw = bg = None
            for j in chain:
                a, b, wg = gyro[j]
                for c, d, ww in walls:
                    dist = seg_dist(a, b, c, d)
                    if best is None or dist < best:
                        best = dist
                        bw = ww
                        bg = wg
            overlaps.append((bg + bw) / 2.0 - best)
            dists.append(best)
            widths.append((bg, bw))
        if layer["index"] in (36, 100, 146):
            mids = []
            for chain in chains_of(gyro):
                xs = []
                for j in chain:
                    a, b, _w = gyro[j]
                    xs.extend((a[0], b[0]))
                mids.append(sum(xs) / len(xs))
            mids.sort()
            gaps = [b - a for a, b in zip(mids, mids[1:]) if b - a > 0.3]
            if gaps:
                spacings.append({"layer": layer["index"], "n_chains": len(mids), "median_x_gap": float(np.median(gaps)), "min_x_gap": min(gaps)})
    return {
        "n_chains": len(overlaps),
        "closest_centerline_mm": bundle.summarize(dists),
        "envelope_overlap_mm": bundle.summarize(overlaps),
        "positive_overlap_fraction": float(np.mean(np.asarray(overlaps) > 0)),
        "overlap_ge_0_05_fraction": float(np.mean(np.asarray(overlaps) >= 0.05)),
        "closest": {
            "distance": min(dists),
            "overlap": max(overlaps),
            "widths": widths[int(np.argmax(overlaps))],
        },
        "x_spacing_samples": spacings,
    }


def crossing_control(parsed) -> dict:
    """Show that ending on the top edge is not a crossing, and passing through it is."""
    layer = parsed["layers"][-1]
    top = None
    for m in layer["moves"]:
        if m.get("feature") != "Outer wall" or not m.get("e") or m["e"] <= 0.01 or m["x0"] is None:
            continue
        if abs(m["x1"] - m["x0"]) > 5 and abs(m["y1"] - m["y0"]) < 0.05:
            if top is None or m["y0"] > top["y0"]:
                top = m
    a = (top["x0"], top["y0"])
    b = (top["x1"], top["y1"])
    mid = ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
    ends_on = ((140.0, 0.090), mid)
    crosses = ((140.0, 0.090), (140.0, top["y0"] + 2.0))
    return {
        "top_edge": [a, b],
        "travel_that_ends_on_the_edge_is_a_proper_crossing": bundle.seg_intersect(ends_on[0], ends_on[1], a, b),
        "travel_that_continues_2mm_past_the_edge_is_a_proper_crossing": bundle.seg_intersect(crosses[0], crosses[1], a, b),
    }


def chord_contact(dx_values) -> dict:
    """Path length inside the previous belt-edge bead, pure Z versus the chord.

    The bead is a line along X. Its half-extent along the belt (part-frame y)
    is (w/2)/√2, because a machine-Y offset of w/2 is that far along the belt
    at constant machine Z. A pure +Z move travels ΔZ in that same direction.
    The chord adds a real +X of one bead width, so the in-bead path is the
    hypotenuse and is longer, not shorter.
    """
    dz = SQRT2 * H
    rows = []
    for w in (min(dx_values), 1.0, max(dx_values)):
        half = (w / 2.0) / SQRT2
        pure = min(half, dz)
        hyp = math.hypot(w, dz)
        chord = hyp * (pure / dz)
        rows.append({
            "bead_width": w,
            "along_belt_half_width": half,
            "dz": dz,
            "pure_z_contact_mm": pure,
            "chord_length_mm": hyp,
            "chord_contact_mm": chord,
            "return_is_past_the_previous_bead": dz > half,
        })
    return {"rows": rows}


def gyroid_fit(parsed) -> dict:
    train = []
    hold = []
    for layer in parsed["layers"]:
        if layer.get("region") != "SPARSE" or layer["z_comment"] is None:
            continue
        z = layer["z_comment"]
        bucket = hold if layer["index"] % 5 == 0 else train
        for m in layer["moves"]:
            if m.get("feature") != "Sparse infill" or not m.get("e") or m["e"] <= 0 or m["x0"] is None:
                continue
            xm = (m["x0"] + m["x1"]) / 2
            ym = (m["y0"] + m["y1"]) / 2
            bucket.append((xm - 140.0, ym / SQRT2, z - ym / SQRT2, ym, z, layer["index"]))
    train = np.asarray(train[::3], dtype=float)
    hold = np.asarray(hold[::2], dtype=float)

    def frame(pts, name):
        if name == "part":
            return pts[:, 0], pts[:, 1], pts[:, 2]
        return pts[:, 0], pts[:, 3], pts[:, 4]

    def score(pts, fn, per, phase, rot, scale):
        x, y, z = frame(pts, "part")
        ang = math.radians(rot)
        xr = x * math.cos(ang) - y * math.sin(ang)
        yr = x * math.sin(ang) + y * math.cos(ang)
        k = 2 * math.pi / per
        X = k * xr * scale[0] + phase[0]
        Y = k * yr * scale[1] + phase[1]
        Z = k * z * scale[2] + phase[2]
        return np.abs(fn(X, Y, Z))

    formulas = {
        "gyroid": lambda X, Y, Z: np.sin(X) * np.cos(Y) + np.sin(Y) * np.cos(Z) + np.sin(Z) * np.cos(X),
        "schwarz_p": lambda X, Y, Z: np.cos(X) + np.cos(Y) + np.cos(Z),
    }
    best = None
    phases = (0.0, math.pi / 2)
    for per in (4.0, 6.0, 8.0, 10.0):
        for px in phases:
            for py in phases:
                for pz in phases:
                    for rot in (0.0, 45.0):
                        for scale in ((1, 1, 1), (1, SQRT2, 1), (1, 1, SQRT2)):
                            for fname, fn in formulas.items():
                                tr = score(train, fn, per, (px, py, pz), rot, scale)
                                med = float(np.median(tr))
                                if best is None or med < best["train_median_abs"]:
                                    ho = score(hold, fn, per, (px, py, pz), rot, scale)
                                    best = {
                                        "formula": fname,
                                        "period_mm": per,
                                        "phase_xyz": [px, py, pz],
                                        "rotation_deg": rot,
                                        "scale_xyz": scale,
                                        "frame": "part x=X-140, y=Y/sqrt(2), z=Z-Y/sqrt(2)",
                                        "train_n": int(len(train)),
                                        "hold_n": int(len(hold)),
                                        "train_median_abs": med,
                                        "hold_median_abs": float(np.median(ho)),
                                        "hold_p90_abs": float(np.percentile(ho, 90)),
                                    }
    best["recovered"] = best["hold_median_abs"] < 0.05
    best["time_box"] = "periods 4/6/8/10 mm, independent phases {0, pi/2}, rotations {0, 45} deg, scales including the belt sqrt(2), gyroid and Schwarz P, held-out layers with index multiple of 5"
    return best


def swept(parsed) -> dict:
    """Travels versus beads already deposited on this layer, then the previous layer."""
    classes = Counter()
    prev_hits = 0
    prev_checked = 0
    examples = []
    prev_walls = []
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
                worst = None
                worst_feat = None
                for c, d, w, feat in deposited:
                    dist = seg_dist(a, b, c, d)
                    limit = NOZZLE_R + w / 2
                    proper = bundle.seg_intersect(a, b, c, d)
                    ab = math.hypot(b[0] - a[0], b[1] - a[1])
                    cd = math.hypot(d[0] - c[0], d[1] - c[1])
                    cross = abs((b[0] - a[0]) * (d[1] - c[1]) - (b[1] - a[1]) * (d[0] - c[0]))
                    collinear = cross < 1e-3 * (ab * cd + 1e-9)
                    # Overlap of the projections, not merely a shared endpoint.
                    overlaps = False
                    if collinear and ab > 1e-6 and cd > 1e-6:
                        ux, uy = (b[0] - a[0]) / ab, (b[1] - a[1]) / ab
                        ts = sorted((0.0, ab, ux * (c[0] - a[0]) + uy * (c[1] - a[1]), ux * (d[0] - a[0]) + uy * (d[1] - a[1])))
                        overlaps = ts[2] - ts[1] > 0.05
                    rank = {"clear": 0, "endpoint_or_touch": 1, "swept_nozzle": 2, "collinear_envelope": 3, "centerline_crossing": 4}
                    # Interior of the travel, so a shared endpoint is not a sweep.
                    interior = dist
                    if ab > 0.3:
                        ux, uy = (b[0] - a[0]) / ab, (b[1] - a[1]) / ab
                        a2 = (a[0] + 0.15 * ux, a[1] + 0.15 * uy)
                        b2 = (b[0] - 0.15 * ux, b[1] - 0.15 * uy)
                        interior = seg_dist(a2, b2, c, d)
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
                    if worst is None or dist < worst:
                        worst = dist
                # previous layer footprint
                for c, d, w, feat in prev_walls:
                    dist = seg_dist(a, b, c, d)
                    prev_checked += 1
                    if dist < NOZZLE_R + w / 2:
                        prev_hits += 1
                        break
                classes[f"{kind}|{worst_feat or 'none'}"] += 1
                if kind != "clear" and len(examples) < 6:
                    examples.append({"layer": layer["index"], "class": kind, "dist": worst, "comment": (m.get("comment") or "")[:60]})
            if extrude and m.get("width") and m.get("feature") in ("Outer wall", "Inner wall", "Sparse infill", "Gap infill"):
                deposited.append((a, b, m["width"], m.get("feature")))
        prev_walls = [t for t in deposited if t[3] in ("Outer wall", "Inner wall")]
    return {
        "same_layer_travel_classes": dict(classes),
        "previous_layer_swept_hits": prev_hits,
        "previous_layer_travels_checked": prev_checked,
        "examples": examples,
        "nozzle_radius_mm": NOZZLE_R,
        "outer_wall_contact_band": outer_contact_band(parsed),
        "rule": "A travel is a swept hit when its interior, with 0.15 mm trimmed off each end, comes within 0.5 + bead_width/2 of an already deposited centerline. Endpoint contact and collinear overlap are separate. Previous-layer hits are in-plane only.",
    }


def outer_contact_band(parsed) -> dict:
    """Where travels meet an already deposited outer wall: belt face, side, or top."""
    bands = Counter()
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
                best = None
                for c, d, w, feat in deposited:
                    if feat != "Outer wall":
                        continue
                    dist = seg_dist(a, b, c, d)
                    if best is None or dist < best[0]:
                        best = (dist, (c[1] + d[1]) / 2.0, w)
                if best and best[0] < NOZZLE_R + best[2] / 2.0:
                    ys = [(p[1] + q[1]) / 2.0 for p, q, _w, f in deposited if f == "Outer wall"]
                    top = max(ys) if ys else 0.0
                    y = best[1]
                    if y < 0.25:
                        bands["belt"] += 1
                    elif y > top - 0.15:
                        bands["top"] += 1
                    else:
                        bands["side"] += 1
            if extrude and m.get("width") and m.get("feature") == "Outer wall":
                deposited.append((a, b, m["width"], "Outer wall"))
    return dict(bands)


def main():
    _check_seg_dist()
    v3_text = V3.read_text(encoding="utf-8", errors="replace")
    pub_cmds = bundle.cmds_of(PUBLIC)
    v3_cmds = bundle.cmds_of(V3)
    report = {
        "hashes": {
            "public_ramp": bundle.sha256_file(PUBLIC),
            "extracted_v3": bundle.sha256_file(V3),
            "original_pre_redaction_not_in_repo": "5ded7340959c5307434880d9d504e5c1b1413803c53ecba9779e502d3777c3ab",
        },
        "command_equivalence": {
            "public_n": len(pub_cmds),
            "extracted_n": len(v3_cmds),
            "identical": pub_cmds == v3_cmds,
            "first_mismatch": next((i for i, (a, b) in enumerate(zip(pub_cmds, v3_cmds)) if a != b), None),
        },
    }
    parsed = bundle.parse_gcode(V3)
    report["length"] = length_from_moves(parsed)
    zrows = catalog_z(V3)
    report["z_advances"] = {
        "n": len(zrows),
        "r3_counted": sum(1 for r in zrows if r["r3_counts"]),
        "all_dy_zero": all(r["dy"] == 0 for r in zrows),
        "all_dx_zero": all(r["dx"] == 0 for r in zrows),
        "y_before": bundle.summarize([r["y_before"] for r in zrows if r["y_before"] is not None]),
        "x_before_unique": sorted({round(r["x_before"], 3) for r in zrows if r["x_before"] is not None}),
        "feed_unique": sorted({r["feed"] for r in zrows}),
        "dz": bundle.summarize([r["dz"] for r in zrows if r["dz"] is not None]),
        "moves": [
            {
                "line": r["line"],
                "x": r["x_before"],
                "y": r["y_before"],
                "z_before": r["z_before"],
                "z_after": r["z_after"],
                "feed": r["feed"],
                "r3_counts": r["r3_counts"],
                "r3_measures": r["r3_reason"],
            }
            for r in zrows
        ],
    }
    rewritten = rewrite_belt_chord(v3_text)
    REWRITE.parent.mkdir(parents=True, exist_ok=True)
    REWRITE.write_text(rewritten["text"], encoding="utf-8")
    ext0 = bundle.extrusion_tuples(parsed)
    ext1 = bundle.extrusion_tuples(bundle.parse_gcode(REWRITE))
    gate = bundle.load_gate()
    before = bundle.run_gate(gate, v3_text, True)
    after = bundle.run_gate(gate, rewritten["text"], True)
    report["chord"] = {
        "n": rewritten["n"],
        "dx": rewritten["dx"],
        "min_dx": rewritten["min_dx"],
        "all_on_belt_face": rewritten["all_on_belt_face_y_0_090"],
        "y_values": rewritten["y_values"],
        "extrusion_identical": ext0 == ext1,
        "extrusion_n": len(ext0),
        "before_fails": [f["rule"] for f in before["fails"]],
        "after_fails": [f["rule"] for f in after["fails"]],
        "after_warns": [w["rule"] for w in after["warns"]],
        "after_ok": [o["rule"] for o in after["oks"]],
        "path": str(REWRITE),
        "contact": chord_contact([c for c in [rewritten["min_dx"], 1.0, rewritten["dx"]["max"]]]),
    }
    print("anchor", flush=True)
    report["anchor"] = gyroid_anchor(parsed)
    print("chains", flush=True)
    report["chain_anchor"] = chain_anchor(parsed)
    report["wall_overlap"] = wall_overlap(parsed)
    report["crossing_control"] = crossing_control(parsed)
    print("fit", flush=True)
    report["gyroid_fit"] = gyroid_fit(parsed)
    print("swept", flush=True)
    report["swept"] = swept(parsed)
    flows = []
    for w, speed in ((0.92, 10), (1.0, 20), (1.0, 35), (1.0, 60), (1.09372, 60), (1.20, 60), (1.3668, 60), (1.40, 60), (2.0, 60)):
        flows.append({"w": w, "speed": speed, "A": area(w), "Q": flow(w, speed)})
    report["flows"] = flows
    OUT.write_text(json.dumps(report, indent=2), encoding="utf-8")
    # Committed summary keeps the 146 belt advances and the scalar results.
    # It does not contain insole toolpaths.
    committed = {k: v for k, v in report.items() if k != "swept"}
    committed["swept_classes"] = report["swept"]["same_layer_travel_classes"]
    committed["swept_rule"] = report["swept"]["rule"]
    committed["previous_layer_swept_hits"] = report["swept"]["previous_layer_swept_hits"]
    committed["outer_wall_contact_band"] = report["swept"]["outer_wall_contact_band"]
    COMMITTED.write_text(json.dumps(committed, indent=2), encoding="utf-8")
    print(OUT)


if __name__ == "__main__":
    main()
