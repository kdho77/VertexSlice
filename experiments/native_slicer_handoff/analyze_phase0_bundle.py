#!/usr/bin/env python3
"""Phase 0 measurements of the five extracted reference artifacts.

Read-only. Extracted files stay in the directory passed with --refs
(default /tmp/vertexslice-native-references). Rewritten G-code used to
test a coordinated belt advance is written only under --tmpdir.

Does not modify gates, production code, or the references.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import math
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np

REPO = Path(__file__).resolve().parents[2]
PUBLIC_RAMP = REPO / "experiments/native_slicer_handoff/references/approved_ramp_v3.gcode"
GATE_PATH = REPO / "validation/belt_gcode_gate.py"

H = 0.46
SQRT2 = math.sqrt(2.0)
LAYER_DZ = SQRT2 * H
FA = math.pi * (1.75 / 2.0) ** 2
OVERLAP = 0.230
Y_BELT = 0.090
X_LO = 122.0
X_HI = 158.0
AXIS = re.compile(r"([XYZEF])(-?(?:\d+\.?\d*|\.\d+))")
WIDTH_RE = re.compile(r";WIDTH:([0-9.]+)")

EXPECTED = {
    "VertexSlice_ApexCore_Gyroid_Ramp_v3_CuraSpeeds.gcode":
        "7e2c14fab60ffc1e4c8213fa89a2fee3f204ea7ba14da446c7137cf452b4bbf9",
    "ApexCore_Single_Insole.stl":
        "8eabb8d5e04835d4ee9ee291d4d4c88ada71ab92ea1e8be7fe9c6dd875318649",
    "ApexCore_Single_Insole_Gyroid_Test.gcode":
        "59885df7853a3995e254f243434e7d2b012e1a86b6773693e53b0651e23bd508",
    "cura_reference_1mm.gcode":
        "3e544589242dc280d17a3b1ec71a09b23a926a7f3f24d0f4beb521c1effdc59a",
    "VertexSlice_ApexCore_Gyroid_1p5_to_10mm_Ramp_v2.gcode":
        "95994d1a6dcfba9ea480e8d2d813bf9535f1f27a55c37e0782ad938d057aab15",
}
PUBLIC_SHA = "3425054763c89875b60770da70ac0e2c704153c1aa58c7520adf7e8aee562afa"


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


def cmds_of(path: Path) -> list[str]:
    out = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        cmd = line.split(";", 1)[0].strip()
        if cmd:
            out.append(cmd)
    return out


def strip_feed(cmd: str) -> str:
    return re.sub(r"\s+F-?(?:\d+\.?\d*|\.\d+)", "", cmd).strip()


def summarize(values) -> dict | None:
    if not values:
        return None
    arr = np.asarray(values, dtype=float)
    return {
        "n": int(arr.size),
        "min": float(arr.min()),
        "p50": float(np.median(arr)),
        "p95": float(np.percentile(arr, 95)),
        "max": float(arr.max()),
        "mean": float(arr.mean()),
    }


def seg_intersect(a, b, c, d, tol=1e-4):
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
    return tol < t < 1 - tol and tol < u < 1 - tol


def parse_gcode(path: Path):
    """Modal parse. Returns layers of move dicts plus preamble/end command lists."""
    layers = []
    cur = None
    width = None
    feature = None
    x = y = z = None
    f = None
    abs_e = True
    e_abs = 0.0
    preamble = []
    end_cmds = []
    seen_end = False
    header = []
    in_header = True

    def close():
        nonlocal cur
        if cur is not None:
            layers.append(cur)
            cur = None

    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    for lineno, raw in enumerate(lines, 1):
        if in_header:
            header.append(raw)
            if raw.startswith("; EXECUTABLE_BLOCK_START") or raw.startswith("PRINT_START") or raw.startswith("M104"):
                in_header = False
        if raw.startswith("; EXECUTABLE_BLOCK_END"):
            seen_end = True
        if raw.startswith(";LAYER_CHANGE") or raw.startswith(";LAYER:"):
            close()
            zc = None
            cur = {
                "index": len(layers) + 1,
                "line": lineno,
                "z_comment": None,
                "station": None,
                "thickness": None,
                "region": None,
                "moves": [],
                "types": set(),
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
            if cur is not None:
                cur["types"].add(feature)
            continue
        mw = WIDTH_RE.match(raw.strip())
        if mw:
            width = float(mw.group(1))
            continue
        cmd = raw.split(";", 1)[0].strip()
        comment = raw.split(";", 1)[1].strip() if ";" in raw else ""
        if not cmd:
            continue
        words = cmd.split()
        code = words[0].upper()
        axes = {m.group(1): float(m.group(2)) for m in AXIS.finditer(cmd)}
        if code == "M82":
            abs_e = True
        elif code == "M83":
            abs_e = False
        elif code == "G92" and "E" in axes:
            e_abs = axes["E"]
        if code in ("G0", "G1") and "F" in axes and not any(k in axes for k in "XYZE"):
            f = axes["F"]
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
                f = axes["F"]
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
                "code": code,
                "x0": x, "y0": y, "z0": z,
                "x1": nx, "y1": ny, "z1": nz,
                "e": de,
                "f": f,
                "feature": feature,
                "width": width,
                "comment": comment,
                "has": "".join(k for k in "XYZE" if k in axes),
                "raw": cmd,
            }
            if cur is None:
                if not seen_end:
                    preamble.append(move)
                else:
                    end_cmds.append(cmd)
            else:
                if seen_end:
                    end_cmds.append(cmd)
                else:
                    cur["moves"].append(move)
            x, y, z = nx, ny, nz
        else:
            bucket = end_cmds if seen_end else None
            if cur is None and not seen_end:
                preamble.append({"raw": cmd, "line": lineno, "feature": feature})
            elif bucket is not None:
                bucket.append(cmd)
    close()
    return {"header": header[:40], "layers": layers, "preamble_n": len(preamble), "end": end_cmds}


def extrusion_tuples(parsed):
    out = []
    for layer in parsed["layers"]:
        for m in layer["moves"]:
            if m.get("e") is not None and m["e"] > 0.01 and m["x0"] is not None:
                dx = (m["x1"] or 0) - m["x0"]
                dy = (m["y1"] or 0) - (m["y0"] or 0)
                if abs(dx) + abs(dy) < 1e-9:
                    continue
                out.append((
                    round(m["x0"], 3), round(m["y0"], 3),
                    round(m["x1"], 3), round(m["y1"], 3),
                    round(m["e"], 5), None if m["f"] is None else round(m["f"], 3),
                    m["width"],
                ))
    return out


def flow_stats(parsed, h=H):
    """Per extruding XY move: E/L, formula error when w known, volumetric flow."""
    rows = []
    by_feat_f = Counter()
    narrow = []
    for layer in parsed["layers"]:
        for m in layer["moves"]:
            if m.get("e") is None or m["e"] <= 0.01 or m["x0"] is None or m["y0"] is None:
                continue
            dx = m["x1"] - m["x0"]
            dy = m["y1"] - m["y0"]
            length = math.hypot(dx, dy)
            if length < 1e-9:
                continue
            rate = m["e"] / length
            speed = (m["f"] or 0) / 60.0
            q = rate * FA * speed
            w = m["width"]
            rel = None
            if w is not None:
                area = bead_area(w, h)
                if area is None:
                    narrow.append({"layer": layer["index"], "w": w, "q": q, "f": speed, "feature": m["feature"]})
                else:
                    pred = length * area / FA
                    rel = (m["e"] - pred) / pred
            rows.append({
                "layer": layer["index"],
                "feature": m["feature"] or "",
                "w": w,
                "rate": rate,
                "speed": speed,
                "q": q,
                "rel": rel,
                "length": length,
                "axis": "X" if abs(dy) < 1e-6 else ("Y" if abs(dx) < 1e-6 else "D"),
            })
            by_feat_f[(m["feature"] or "?", round(speed, 3))] += 1
    rels = [r["rel"] for r in rows if r["rel"] is not None]
    qs = [r["q"] for r in rows]
    peak = max(rows, key=lambda r: r["q"]) if rows else None
    return {
        "extrusions": len(rows),
        "formula_rel": summarize(rels),
        "formula_max_abs": None if not rels else float(np.max(np.abs(rels))),
        "flow": summarize(qs),
        "peak": None if peak is None else {k: peak[k] for k in ("layer", "feature", "w", "speed", "q")},
        "over_27_50": sum(1 for q in qs if q > 27.50),
        "over_35": sum(1 for q in qs if q > 35.0),
        "narrow_n": len(narrow),
        "narrow_width": summarize([n["w"] for n in narrow]),
        "narrow_examples": narrow[:8],
        "feeds": [
            {"feature": k[0], "mm_s": k[1], "n": v}
            for k, v in sorted(by_feat_f.items(), key=lambda kv: (-kv[1], kv[0][0] or ""))
        ],
    }


def z_only_moves(parsed):
    """Z-only G1 lines that occur after the first extruding move, matching the gate's in-model test."""
    seen = False
    found = []
    x = y = None
    # include preamble positioning
    for layer in parsed["layers"]:
        for m in layer["moves"]:
            if m.get("x1") is not None:
                x, y = m["x1"], m["y1"]
            extrude = m.get("e") is not None and m["e"] > 0.01 and ("X" in m["has"] or "Y" in m["has"])
            z_only = m["has"] == "Z" or (set(m["has"]) <= set("ZF") and "Z" in m["has"] and "X" not in m["has"] and "Y" not in m["has"] and "E" not in m["has"])
            # has field is only XYZE
            z_only = m["has"] == "Z"
            if seen and z_only:
                found.append({"line": m["line"], "z": m["z1"], "x": x, "y": y, "raw": m["raw"], "layer": layer["index"]})
            if extrude:
                seen = True
    return found


def load_gate():
    spec = importlib.util.spec_from_file_location("belt_gcode_gate_phase0", GATE_PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def run_gate(mod, text: str, force: bool):
    v = mod.GcodeValidator("<memory>", text=text)
    if force:
        v.slicer = "orcaslicer"
    fails, warns = v.validate()
    return {
        "slicer": v.slicer if not force else "orcaslicer(forced)",
        "detected": mod.detect_slicer(text.splitlines()),
        "fails": [{"rule": r, "msg": m} for _, r, m in fails],
        "warns": [{"rule": r, "msg": m} for _, r, m in warns],
        "oks": [{"rule": r, "msg": m} for status, r, m in v.results if status == "OK"],
        "z_only": len(getattr(v, "z_only_moves", []) or []),
    }


def rewrite_coordinated(text: str) -> dict:
    """Earlier fold of a bare belt advance into one XYZ line.

    Kept so the measurement can be repeated. It is not the accepted advance.
    When the next motion is already an extrusion, this restates the current
    XY with a zero delta. That restatement does not move the nozzle and is
    rejected. The accepted analysis is the bead-width chord in
    analyze_phase0_corrections.py, which keeps Y on the belt face and
    requires a real X displacement.
    """
    lines = text.splitlines()
    # modal position from the start of the file
    x = y = None
    abs_e = True
    e_abs = 0.0
    seen_model = False
    # precompute which line indexes are Z-only model advances and their fold target
    parsed_lines = []
    for i, raw in enumerate(lines):
        cmd = raw.split(";", 1)[0].strip()
        axes = {m.group(1): float(m.group(2)) for m in AXIS.finditer(cmd)} if cmd else {}
        code = cmd.split()[0].upper() if cmd else ""
        parsed_lines.append((cmd, code, axes))

    # walk to know position at each line and whether model extrusion has started
    pos = []
    cx = cy = None
    seen = False
    for cmd, code, axes in parsed_lines:
        if code == "M82":
            abs_e = True
        elif code == "M83":
            abs_e = False
        de = None
        if code in ("G0", "G1"):
            if "E" in axes:
                if abs_e:
                    de = axes["E"] - e_abs
                    e_abs = axes["E"]
                else:
                    de = axes["E"]
                    e_abs += de
            extrude = de is not None and de > 0.01 and ("X" in axes or "Y" in axes)
            z_only = code == "G1" and "Z" in axes and "X" not in axes and "Y" not in axes and "E" not in axes
            pos.append({"x": cx, "y": cy, "seen": seen, "z_only": z_only and seen, "extrude": extrude, "z": axes.get("Z")})
            if "X" in axes:
                cx = axes["X"]
            if "Y" in axes:
                cy = axes["Y"]
            if extrude:
                seen = True
        else:
            pos.append({"x": cx, "y": cy, "seen": seen, "z_only": False, "extrude": False, "z": None})

    drop = set()
    replace = {}
    n_fold = 0
    n_restate = 0
    n_before_model = 0
    fold_xy_delta = []
    for i, (cmd, code, axes) in enumerate(parsed_lines):
        z_only_any = code == "G1" and "Z" in axes and "X" not in axes and "Y" not in axes and "E" not in axes
        if not z_only_any:
            continue
        if not pos[i]["seen"]:
            n_before_model += 1
        # look ahead for the next XY motion before an extrusion
        target = None
        for j in range(i + 1, len(parsed_lines)):
            c2, code2, a2 = parsed_lines[j]
            if not c2 or code2 not in ("G0", "G1"):
                continue
            de = a2.get("E")
            # relative file: positive E with XY is extrusion. Absolute would be handled
            # by the caller only for the ramp, which is relative after M83.
            is_ext = "E" in a2 and a2["E"] > 0.01 and ("X" in a2 or "Y" in a2)
            if is_ext:
                break
            if ("X" in a2 or "Y" in a2) and "E" not in a2 and "Z" not in a2:
                target = j
                break
        z = axes["Z"]
        feed = axes.get("F", 600)
        if target is not None:
            a2 = parsed_lines[target][2]
            tx = a2.get("X", pos[i]["x"])
            ty = a2.get("Y", pos[i]["y"])
            replace[i] = f"G1 X{tx:.3f} Y{ty:.3f} Z{z:.3f} F{feed:.0f}"
            drop.add(target)
            n_fold += 1
            if pos[i]["x"] is not None:
                fold_xy_delta.append(math.hypot(tx - pos[i]["x"], ty - pos[i]["y"]))
        else:
            if pos[i]["x"] is None or pos[i]["y"] is None:
                raise SystemExit(f"Z-only at line {i+1} with unknown XY")
            replace[i] = f"G1 X{pos[i]['x']:.3f} Y{pos[i]['y']:.3f} Z{z:.3f} F{feed:.0f}"
            n_restate += 1
            fold_xy_delta.append(0.0)

    out = []
    for i, raw in enumerate(lines):
        if i in drop:
            continue
        if i in replace:
            comment = raw.split(";", 1)[1] if ";" in raw else ""
            suffix = f" ;{comment}" if comment else ""
            out.append(replace[i] + suffix)
        else:
            out.append(raw)
    return {
        "text": "\n".join(out) + "\n",
        "z_only_rewritten": n_fold + n_restate,
        "folded_into_later_xy": n_fold,
        "restated_current_xy": n_restate,
        "z_only_before_first_extrusion": n_before_model,
        "advance_xy_length": summarize(fold_xy_delta),
        "lines_in": len(lines),
        "lines_out": len(out),
    }


def outer_loops(layer):
    """Contiguous outer-wall extrusion polylines."""
    loops = []
    cur = []
    for m in layer["moves"]:
        if m.get("feature") == "Outer wall" and m.get("e") is not None and m["e"] > 0.01 and m["x0"] is not None:
            if cur and (abs(cur[-1]["x1"] - m["x0"]) > 0.02 or abs(cur[-1]["y1"] - m["y0"]) > 0.02):
                loops.append(cur)
                cur = []
            cur.append(m)
        elif cur:
            loops.append(cur)
            cur = []
    if cur:
        loops.append(cur)
    return loops


def reconstruct_ramp(parsed):
    """Predict each layer's outer rectangle from the measured solid rules and compare."""
    errors = []
    plans = []
    z_err = []
    for i, layer in enumerate(parsed["layers"], 1):
        z_exp = round(i * LAYER_DZ, 3)
        z_got = layer["z_comment"]
        if z_got is not None:
            z_err.append(abs(z_got - z_exp))
        T = layer["thickness"]
        if T is None:
            plans.append({"layer": i, "skipped": True})
            continue
        S = T * SQRT2
        # Bead count is chosen so every bead has the same width and 0.230 mm
        # overlap, width stays inside [0.70, 1.30] while the section is solid,
        # and a 1.00 mm double wall replaces the stack once the envelope
        # reaches 3.02 mm. The toe (envelope under 1.5 mm and still a single
        # bead whose width IS the envelope) is the n=1 case.
        region = layer["region"]
        # Smallest bead count whose shared width stays inside the cap.
        # The toe is one bead. A closed loop is 2. Each added gap rectangle
        # contributes two horizontal beads, so later solid counts are 4 and 6.
        # The plain loop may be 1.30 mm wide. Once a gap bead exists the cap is 1.10 mm.
        # Sparse layers are two 1.00 mm walls, not another solid stack.
        if region == "SPARSE":
            n_rule, cap = 2, None
        elif S <= 1.05:
            n_rule, cap = 1, None
        else:
            n_rule = None
            for n_try, cap_try in ((2, 1.30), (4, 1.10), (6, 1.10)):
                if (S + (n_try - 1) * OVERLAP) / n_try <= cap_try + 1e-4:
                    n_rule = n_try
                    break
            if n_rule is None:
                n_rule = 6
        loops = outer_loops(layer)
        actual_w = []
        actual_pts = []
        for loop in loops:
            for m in loop:
                if m["width"] is not None:
                    actual_w.append(m["width"])
                actual_pts.append((m["x0"], m["y0"]))
                actual_pts.append((m["x1"], m["y1"]))
        if not actual_pts:
            plans.append({"layer": i, "T": T, "no_outer": True, "region": region})
            continue
        xs = [p[0] for p in actual_pts]
        ys = [p[1] for p in actual_pts]
        # horizontal beads (long in X) give the Y centerlines
        y_lines = []
        x_lines = []
        horiz_w = []
        for loop in loops:
            for m in loop:
                dx = abs(m["x1"] - m["x0"])
                dy = abs(m["y1"] - m["y0"])
                if dx > 5 and dy < 0.02:
                    y_lines.append(round((m["y0"] + m["y1"]) / 2, 3))
                    if m["width"]:
                        horiz_w.append(m["width"])
                if dy > 0.2 and dx < 0.02:
                    x_lines.append(round((m["x0"] + m["x1"]) / 2, 3))
        y_unique = sorted(set(y_lines))
        x_unique = sorted(set(x_lines))
        w_med = float(np.median(horiz_w or actual_w)) if (horiz_w or actual_w) else None
        # prediction
        if region == "SPARSE":
            w_pred = 1.0
            n_pred = 2
            y_bot = Y_BELT
            y_top = Y_BELT - w_pred / 2 + S - w_pred / 2
        else:
            n_pred = n_rule
            w_pred = S if n_pred == 1 else (S + (n_pred - 1) * OVERLAP) / n_pred
            y_bot = Y_BELT
            y_top = Y_BELT if n_pred == 1 else Y_BELT + (n_pred - 1) * (w_pred - OVERLAP)
        x_left = X_LO + w_pred / 2
        x_right = X_HI - w_pred / 2
        pred_err = {
            "layer": i,
            "T": T,
            "region": region,
            "S": S,
            "n_pred": n_pred,
            "w_pred": w_pred,
            "w_actual": w_med,
            "w_err": None if w_med is None else abs(w_med - w_pred),
            "y_bot_actual": min(ys),
            "y_bot_err": abs(min(ys) - y_bot),
            "y_top_actual": max(ys),
            "y_top_err": abs(max(ys) - y_top) if n_pred != 1 else abs(max(ys) - y_bot),
            "x_min_actual": min(xs),
            "x_max_actual": max(xs),
            "x_left_err": abs(min(xs) - (x_left if n_pred != 1 else X_LO + w_pred / 2)),
            "x_right_err": abs(max(xs) - (x_right if n_pred != 1 else X_HI - w_pred / 2)),
            "y_lines": len(y_unique),
            "x_lines": len(x_unique),
        }
        # toe line spans X between the end insets, Y constant
        if n_pred == 1:
            pred_err["x_left_err"] = abs(min(xs) - (X_LO + w_pred / 2))
            pred_err["x_right_err"] = abs(max(xs) - (X_HI - w_pred / 2))
            pred_err["y_top_err"] = abs(max(ys) - Y_BELT)
        errors.append(pred_err)
        plans.append(pred_err)
    def mx(key):
        vals = [e[key] for e in errors if e.get(key) is not None]
        return None if not vals else {"max": max(vals), "n": len(vals)}
    return {
        "layers": len(parsed["layers"]),
        "z_comment_max_abs_err": None if not z_err else max(z_err),
        "width_err": mx("w_err"),
        "y_bot_err": mx("y_bot_err"),
        "y_top_err": mx("y_top_err"),
        "x_left_err": mx("x_left_err"),
        "x_right_err": mx("x_right_err"),
        "worst": sorted(errors, key=lambda e: -(e["w_err"] or 0))[:6],
        "switch": [
            {"layer": e["layer"], "T": e["T"], "region": e["region"], "n_pred": e["n_pred"], "w_pred": round(e["w_pred"], 5), "w_actual": e["w_actual"]}
            for e in errors if e["layer"] in (1, 2, 5, 6, 21, 22, 27, 28, 36, 146) or (e["region"] == "SOLID" and e["layer"] > 20)
        ],
    }


def crossings(parsed, wall_features, max_layers=None):
    """Proper intersections of travels with wall extrusions, per layer."""
    hits = Counter()
    checked = 0
    for layer in parsed["layers"][: max_layers or len(parsed["layers"])]:
        walls = []
        travels = []
        for m in layer["moves"]:
            if m["x0"] is None or m["y0"] is None:
                continue
            a = (m["x0"], m["y0"])
            b = (m["x1"], m["y1"])
            if abs(a[0] - b[0]) + abs(a[1] - b[1]) < 1e-9:
                continue
            extrude = m.get("e") is not None and m["e"] > 0.01
            if extrude and m.get("feature") in wall_features:
                walls.append((a, b, m["feature"], m.get("y0"), m.get("y1")))
            elif not extrude and "X" in m["has"] or (not extrude and "Y" in m["has"]):
                if "X" in m["has"] or "Y" in m["has"]:
                    travels.append((a, b, m.get("comment") or ""))
        if not walls or not travels:
            continue
        checked += 1
        for a, b, comment in travels:
            for c, d, feat, y0, y1 in walls:
                if max(a[0], b[0]) < min(c[0], d[0]) - 1e-6 or max(c[0], d[0]) < min(a[0], b[0]) - 1e-6:
                    continue
                if max(a[1], b[1]) < min(c[1], d[1]) - 1e-6 or max(c[1], d[1]) < min(a[1], b[1]) - 1e-6:
                    continue
                if seg_intersect(a, b, c, d):
                    hits[feat] += 1
    return {"layers_with_both": checked, "hits": dict(hits)}


def seam_report(parsed):
    rows = []
    for layer in parsed["layers"]:
        loops = outer_loops(layer)
        if not loops:
            rows.append({"layer": layer["index"], "loops": 0})
            continue
        # the closing outer loop is the last one that returns to its start
        ys = []
        xs = []
        for loop in loops:
            for m in loop:
                xs.extend((m["x0"], m["x1"]))
                ys.extend((m["y0"], m["y1"]))
        start = (loops[0][0]["x0"], loops[0][0]["y0"])
        end = (loops[-1][-1]["x1"], loops[-1][-1]["y1"])
        rows.append({
            "layer": layer["index"],
            "loops": len(loops),
            "start": [round(start[0], 3), round(start[1], 3)],
            "end": [round(end[0], 3), round(end[1], 3)],
            "x_mid": round((min(xs) + max(xs)) / 2, 3),
            "y_min": round(min(ys), 3),
            "y_max": round(max(ys), 3),
            "on_belt": abs(start[1] - min(ys)) < 0.02 and abs(end[1] - min(ys)) < 0.02,
            "x_centered": abs(start[0] - (min(xs) + max(xs)) / 2) < 0.05 and abs(end[0] - (min(xs) + max(xs)) / 2) < 0.05,
            "closed": abs(start[0] - end[0]) < 0.02 and abs(start[1] - end[1]) < 0.02,
        })
    on_belt = sum(1 for r in rows if r.get("on_belt"))
    centered = sum(1 for r in rows if r.get("x_centered"))
    closed = sum(1 for r in rows if r.get("closed"))
    off = [r for r in rows if r.get("loops") and not (r.get("on_belt") and r.get("x_centered"))]
    return {
        "layers": len(rows),
        "with_outer": sum(1 for r in rows if r.get("loops")),
        "on_belt_min_y": on_belt,
        "x_centered": centered,
        "closed": closed,
        "exceptions": off[:12],
        "exception_n": len(off),
        "first": rows[0] if rows else None,
        "last": rows[-1] if rows else None,
    }


def y_bounds(parsed):
    ys = []
    first = []
    for li, layer in enumerate(parsed["layers"]):
        for m in layer["moves"]:
            if m.get("y1") is None:
                continue
            ys.append(m["y1"])
            if li == 0:
                first.append(m["y1"])
    return {
        "all": summarize(ys),
        "first_layer": summarize(first),
        "below_belt_plane": sum(1 for y in ys if y < -0.05),
        "first_above_2": sum(1 for y in first if y > 2.0),
    }


def compare_v2_v3(v2_cmds, v3_cmds):
    n = max(len(v2_cmds), len(v3_cmds))
    both = min(len(v2_cmds), len(v3_cmds))
    identical = sum(1 for a, b in zip(v2_cmds, v3_cmds) if a == b)
    feed_only = 0
    other = 0
    feed_pairs = Counter()
    other_examples = []
    for a, b in zip(v2_cmds, v3_cmds):
        if a == b:
            continue
        if strip_feed(a) == strip_feed(b):
            feed_only += 1
            fa = re.search(r"F(-?(?:\d+\.?\d*|\.\d+))", a)
            fb = re.search(r"F(-?(?:\d+\.?\d*|\.\d+))", b)
            if fa and fb:
                feed_pairs[(float(fa.group(1)), float(fb.group(1)))] += 1
        else:
            other += 1
            if len(other_examples) < 8:
                other_examples.append({"v2": a[:160], "v3": b[:160]})
    return {
        "v2_cmds": len(v2_cmds),
        "v3_cmds": len(v3_cmds),
        "identical_cmds": identical,
        "feed_only_changes": feed_only,
        "other_changes": other,
        "length_delta": len(v3_cmds) - len(v2_cmds),
        "feed_pairs_mm_per_min": [
            {"v2_F": a, "v3_F": b, "v2_mm_s": a / 60.0, "v3_mm_s": b / 60.0, "n": n}
            for (a, b), n in feed_pairs.most_common()
        ],
        "other_examples": other_examples,
    }


def coast_minutes(parsed):
    seconds = 0.0
    for layer in parsed["layers"]:
        for m in layer["moves"]:
            if m["x0"] is None or m["f"] is None or m["f"] <= 0:
                continue
            dist = math.hypot((m["x1"] or 0) - (m["x0"] or 0), (m["y1"] or 0) - (m["y0"] or 0))
            if m["z0"] is not None and m["z1"] is not None:
                dist = math.hypot(dist, m["z1"] - m["z0"])
            if dist <= 0 and m.get("e"):
                continue
            if dist > 0:
                seconds += dist / (m["f"] / 60.0)
    return seconds / 60.0


def point_tri_dist(p, tris):
    """Minimum distance from point p (3,) to triangles (N,3,3)."""
    a = tris[:, 0, :]
    b = tris[:, 1, :]
    c = tris[:, 2, :]
    ab = b - a
    ac = c - a
    ap = p - a
    d1 = np.einsum("ij,ij->i", ab, ap)
    d2 = np.einsum("ij,ij->i", ac, ap)
    bp = p - b
    d3 = np.einsum("ij,ij->i", ab, bp)
    d4 = np.einsum("ij,ij->i", ac, bp)
    cp = p - c
    d5 = np.einsum("ij,ij->i", ab, cp)
    d6 = np.einsum("ij,ij->i", ac, cp)
    # closest point via region tests, vectorized by masking
    n = len(tris)
    closest = np.empty((n, 3), dtype=np.float64)
    # default: vertices, overwritten
    closest[:] = a
    # region 1: vertex A
    mask = (d1 <= 0) & (d2 <= 0)
    closest[mask] = a[mask]
    # region 2: vertex B
    mask = (d3 >= 0) & (d4 <= d3)
    closest[mask] = b[mask]
    # region 3: edge AB
    vc = d1 * d4 - d3 * d2
    mask = (vc <= 0) & (d1 >= 0) & (d3 <= 0)
    denom = d1[mask] - d3[mask]
    v = np.divide(d1[mask], denom, out=np.zeros_like(denom), where=np.abs(denom) > 1e-20)
    closest[mask] = a[mask] + (ab[mask].T * v).T
    # region 4: vertex C
    mask = (d6 >= 0) & (d5 <= d6)
    closest[mask] = c[mask]
    # region 5: edge AC
    vb = d5 * d2 - d1 * d6
    mask = (vb <= 0) & (d2 >= 0) & (d6 <= 0)
    denom = d2[mask] - d6[mask]
    w = np.divide(d2[mask], denom, out=np.zeros_like(denom), where=np.abs(denom) > 1e-20)
    closest[mask] = a[mask] + (ac[mask].T * w).T
    # region 6: edge BC
    va = d3 * d6 - d5 * d4
    mask = (va <= 0) & ((d4 - d3) >= 0) & ((d5 - d6) >= 0)
    denom = (d4 - d3 + d5 - d6)[mask]
    w = np.divide((d4 - d3)[mask], denom, out=np.zeros_like(denom), where=np.abs(denom) > 1e-20)
    closest[mask] = b[mask] + ((c[mask] - b[mask]).T * w).T
    # region 0: face
    mask = (va > 0) & (vb > 0) & (vc > 0)
    denom = (va + vb + vc)[mask]
    v = np.divide(vb[mask], denom, out=np.zeros_like(denom), where=np.abs(denom) > 1e-20)
    w = np.divide(vc[mask], denom, out=np.zeros_like(denom), where=np.abs(denom) > 1e-20)
    closest[mask] = a[mask] + (ab[mask].T * v).T + (ac[mask].T * w).T
    delta = closest - p
    return float(np.sqrt(np.einsum("ij,ij->i", delta, delta).min()))


def load_stl(path: Path):
    data = path.read_bytes()
    n = int.from_bytes(data[80:84], "little")
    rec = np.dtype([
        ("n", "<f4", (3,)),
        ("v", "<f4", (3, 3)),
        ("attr", "<u2"),
    ])
    tris = np.frombuffer(data, dtype=rec, count=n, offset=84)
    verts = np.asarray(tris["v"], dtype=np.float64)
    return verts


def stl_compare(stl_path: Path, parsed, samples=400):
    """Compare outer centerlines to the mesh.

    The fit that puts the path on the mesh is the belt map with the long
    axis reversed and the width centered at machine X=140:
        mesh_x = 242.59 - (Z - Y/sqrt(2))
        mesh_y = X - 140
        mesh_z = Y/sqrt(2)
    A left-right mirror of mesh_y is worse and is not used. One outer
    midpoint per layer is scored. This is a probe, not a Hausdorff proof.
    """
    tris = load_stl(stl_path)
    bounds_min = tris.reshape(-1, 3).min(axis=0)
    bounds_max = tris.reshape(-1, 3).max(axis=0)
    xs, y_along, heights = [], [], []
    probes = []
    for layer in parsed["layers"]:
        z_mach = layer.get("z_comment")
        segs = [
            m for m in layer["moves"]
            if m.get("feature") == "Outer wall" and m.get("e") and m["e"] > 0.01
            and m.get("x0") is not None and m.get("width")
        ]
        if z_mach is None or not segs:
            continue
        for m in segs:
            for X, Y in ((m["x0"], m["y0"]), (m["x1"], m["y1"])):
                xs.append(X)
                heights.append(Y / SQRT2)
                y_along.append(z_mach - Y / SQRT2)
        m = segs[len(segs) // 2]
        X = (m["x0"] + m["x1"]) / 2
        Y = (m["y0"] + m["y1"]) / 2
        probes.append((242.59 - (z_mach - Y / SQRT2), X - 140.0, Y / SQRT2, m["width"]))
    xs = np.asarray(xs)
    mesh_y_lo, mesh_y_hi = float(bounds_min[1]), float(bounds_max[1])
    # Width inset: machine X versus mesh Y shifted by +140.
    inset_lo = float(xs.min() - (mesh_y_lo + 140.0))
    inset_hi = float((mesh_y_hi + 140.0) - xs.max())
    cents = tris.mean(axis=1)
    cell = 8.0
    keys = np.floor(cents / cell).astype(np.int32)
    buckets = defaultdict(list)
    for i, k in enumerate(map(tuple, keys.tolist())):
        buckets[k].append(i)
    for k in list(buckets):
        buckets[k] = np.asarray(buckets[k], dtype=np.int32)

    def dist_of(p):
        key = tuple(np.floor(np.asarray(p) / cell).astype(int))
        best = 1e9
        for rad in range(0, 2):
            acc = []
            for dx in range(-rad, rad + 1):
                for dy in range(-rad, rad + 1):
                    for dz in range(-rad, rad + 1):
                        if rad and max(abs(dx), abs(dy), abs(dz)) != rad:
                            continue
                        hit = buckets.get((key[0] + dx, key[1] + dy, key[2] + dz))
                        if hit is not None:
                            acc.append(hit)
            if acc:
                best = min(best, point_tri_dist(np.asarray(p, dtype=float), tris[np.concatenate(acc)]))
            if best < 1.2:
                break
        return best

    dists, resids = [], []
    for mx, my, mz, w in probes:
        d = dist_of((mx, my, mz))
        dists.append(d)
        resids.append(d - w / 2)
    return {
        "triangles": int(len(tris)),
        "mesh_min": [round(float(v), 3) for v in bounds_min],
        "mesh_max": [round(float(v), 3) for v in bounds_max],
        "mesh_size": [round(float(v), 3) for v in (bounds_max - bounds_min)],
        "outer_machine_x_span": round(float(xs.max() - xs.min()), 3),
        "outer_height_span": round(float(max(heights) - min(heights)), 3),
        "outer_along_span": round(float(max(y_along) - min(y_along)), 3),
        "width_inset_each_side_mm": {"low_x": round(inset_lo, 3), "high_x": round(inset_hi, 3)},
        "centerline_to_mesh": summarize(dists),
        "centerline_distance_minus_half_width": summarize(resids),
        "samples": len(probes),
        "map": "mesh_x=242.59-(Z-Y/sqrt(2)), mesh_y=X-140, mesh_z=Y/sqrt(2)",
    }


def gyroid_fit(parsed, layers_from=120):
    """Test the textbook gyroid on thick-layer midpoints. Returns the best residual, not a claim of fit."""
    mids = []
    for layer in parsed["layers"]:
        if layer["index"] < layers_from or layer["region"] != "SPARSE":
            continue
        z_m = layer["z_comment"]
        if z_m is None:
            continue
        for m in layer["moves"]:
            if m.get("feature") != "Sparse infill" or m.get("e") is None or m["e"] <= 0:
                continue
            if m["x0"] is None:
                continue
            xm = (m["x0"] + m["x1"]) / 2
            ym = (m["y0"] + m["y1"]) / 2
            # model-ish: x across, height, station
            mids.append((xm - 140.0, ym / SQRT2, z_m - ym / SQRT2))
    if len(mids) < 50:
        return {"n": len(mids)}
    pts = np.asarray(mids[:8000], dtype=float)
    best = None
    formulas = {
        "sin_cos": lambda X, Y, Z: np.sin(X) * np.cos(Y) + np.sin(Y) * np.cos(Z) + np.sin(Z) * np.cos(X),
        "sin_sin": lambda X, Y, Z: np.sin(X) * np.sin(Y) + np.sin(Y) * np.sin(Z) + np.sin(Z) * np.sin(X),
    }
    for period in (4.0, 5.0, 6.0, 8.0, 10.0):
        k = 2 * math.pi / period
        for phase in (0.0, 0.5, 1.0, 1.5):
            for name, fn in formulas.items():
                acc = []
                for perm in ((0, 1, 2), (0, 2, 1), (1, 0, 2)):
                    X = k * pts[:, perm[0]] + phase
                    Y = k * pts[:, perm[1]]
                    Z = k * pts[:, perm[2]]
                    val = np.abs(fn(X, Y, Z))
                    acc.append(float(np.median(val)))
                med = min(acc)
                if best is None or med < best["median_abs"]:
                    best = {"formula": name, "period_mm": period, "phase": phase, "median_abs": med, "n": int(len(pts))}
    return best


def feature_counts(parsed):
    c = Counter()
    for layer in parsed["layers"]:
        for m in layer["moves"]:
            if m.get("e") is not None and m["e"] > 0.01:
                c[m.get("feature") or "?"] += 1
    return dict(c)


def header_commands(path: Path, n=25):
    out = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        cmd = line.split(";", 1)[0].strip()
        if cmd:
            out.append(cmd)
        if len(out) >= n:
            break
    return out


def end_commands(path: Path, n=20):
    cmds = cmds_of(path)
    return cmds[-n:]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--refs", type=Path, default=Path("/tmp/vertexslice-native-references"))
    ap.add_argument("--tmpdir", type=Path, default=Path("/tmp/vertexslice-phase0-rewrite"))
    ap.add_argument("--out", type=Path, default=Path("/tmp/vertexslice-phase0-summary.json"))
    args = ap.parse_args()
    args.tmpdir.mkdir(parents=True, exist_ok=True)

    report = {"hashes": {}}
    for name, expect in EXPECTED.items():
        digest = sha256_file(args.refs / name)
        report["hashes"][name] = {"sha256": digest, "matches_REFERENCES": digest == expect}
    report["hashes"]["approved_ramp_v3.gcode"] = {
        "sha256": sha256_file(PUBLIC_RAMP),
        "matches_public_manifest": sha256_file(PUBLIC_RAMP) == PUBLIC_SHA,
    }

    v3_path = args.refs / "VertexSlice_ApexCore_Gyroid_Ramp_v3_CuraSpeeds.gcode"
    v2_path = args.refs / "VertexSlice_ApexCore_Gyroid_1p5_to_10mm_Ramp_v2.gcode"
    cura_path = args.refs / "cura_reference_1mm.gcode"
    insole_g = args.refs / "ApexCore_Single_Insole_Gyroid_Test.gcode"
    stl_path = args.refs / "ApexCore_Single_Insole.stl"

    v3_cmds = cmds_of(v3_path)
    pub_cmds = cmds_of(PUBLIC_RAMP)
    report["public_vs_extracted_v3_commands"] = {
        "public_n": len(pub_cmds),
        "extracted_n": len(v3_cmds),
        "identical": pub_cmds == v3_cmds,
    }
    # comment-line delta, counts only
    pub_lines = PUBLIC_RAMP.read_text(encoding="utf-8", errors="replace").splitlines()
    v3_lines = v3_path.read_text(encoding="utf-8", errors="replace").splitlines()
    report["public_vs_extracted_v3_full_lines"] = {
        "public_lines": len(pub_lines),
        "extracted_lines": len(v3_lines),
        "identical_full_text": pub_lines == v3_lines,
        "lines_differing": sum(1 for a, b in zip(pub_lines, v3_lines) if a != b) + abs(len(pub_lines) - len(v3_lines)),
    }

    print("parsing v3", file=sys.stderr)
    v3 = parse_gcode(v3_path)
    print("parsing v2", file=sys.stderr)
    v2 = parse_gcode(v2_path)
    print("v2/v3 diff", file=sys.stderr)
    report["v2_vs_v3"] = compare_v2_v3(cmds_of(v2_path), v3_cmds)
    report["v2_vs_v3"]["coast_min_v2"] = coast_minutes(v2)
    report["v2_vs_v3"]["coast_min_v3"] = coast_minutes(v3)
    report["v3_reconstruction"] = reconstruct_ramp(v3)
    report["v3_flow"] = flow_stats(v3)
    report["v3_features"] = feature_counts(v3)
    report["v3_y"] = y_bounds(v3)
    report["v3_seams"] = {
        "on_belt": report_seam_count(v3),
    }
    report["v3_gyroid_fit"] = gyroid_fit(v3)

    print("coordinated rewrite", file=sys.stderr)
    original_text = v3_path.read_text(encoding="utf-8", errors="replace")
    rewritten = rewrite_coordinated(original_text)
    rewrite_path = args.tmpdir / "ramp_v3_coordinated.gcode"
    rewrite_path.write_text(rewritten["text"], encoding="utf-8")
    ext_before = extrusion_tuples(v3)
    ext_after = extrusion_tuples(parse_gcode(rewrite_path))
    rewritten["extrusion_tuples_identical"] = ext_before == ext_after
    rewritten["extrusion_tuple_count"] = len(ext_before)
    if ext_before != ext_after:
        rewritten["first_extrusion_mismatch_index"] = next(
            (i for i, (a, b) in enumerate(zip(ext_before, ext_after)) if a != b),
            None,
        )
    # drop the large text from the summary
    rewritten_meta = {k: v for k, v in rewritten.items() if k != "text"}
    mod = load_gate()
    print("gates", file=sys.stderr)
    report["gates"] = {
        "v3_cli_detection": mod.detect_slicer(original_text.splitlines()),
        "v3_forced_before": run_gate(mod, original_text, True),
        "v3_forced_after": run_gate(mod, rewritten["text"], True),
        "rewrite": rewritten_meta,
        "rewrite_path": str(rewrite_path),
    }

    print("parsing cura", file=sys.stderr)
    cura = parse_gcode(cura_path)
    cura_flow = flow_stats(cura, h=0.6)
    # also test h=0.46 formula blindly
    cura_flow_046 = flow_stats(cura, h=0.46)
    report["cura"] = {
        "layers": len(cura["layers"]),
        "header_cmds": header_commands(cura_path, 20),
        "end_cmds": end_commands(cura_path, 18),
        "features": feature_counts(cura),
        "flow_assuming_h_0_6": {k: cura_flow[k] for k in ("extrusions", "formula_rel", "formula_max_abs", "flow", "peak", "over_35", "narrow_n", "feeds")},
        "flow_assuming_h_0_46_max_abs": cura_flow_046["formula_max_abs"],
        "y": y_bounds(cura),
        "z_comments_or_first_last": {
            "first_z": next((m["z1"] for m in cura["layers"][0]["moves"] if m.get("z1") is not None), None) if cura["layers"] else None,
            "last_z": next((m["z1"] for layer in reversed(cura["layers"]) for m in reversed(layer["moves"]) if m.get("z1") is not None), None),
        },
        "has_pressure_advance": "SET_PRESSURE_ADVANCE" in cura_path.read_text(encoding="utf-8", errors="replace")[:5000] or "M900" in original_text,
    }
    # pressure advance scan without loading twice more than needed
    cura_head = "\n".join(cura_path.read_text(encoding="utf-8", errors="replace").splitlines()[:40])
    report["cura"]["head_has_PA"] = "PRESSURE" in cura_head.upper() or "M900" in cura_head or "M572" in cura_head
    report["cura"]["M82_present"] = any(c.startswith("M82") for c in header_commands(cura_path, 40))
    report["cura"]["M83_present"] = any(c.startswith("M83") for c in cmds_of(cura_path)[:50])

    print("parsing insole gcode", file=sys.stderr)
    ins = parse_gcode(insole_g)
    print("insole stats", file=sys.stderr)
    ins_flow = flow_stats(ins)
    report["insole"] = {
        "layers": len(ins["layers"]),
        "features": feature_counts(ins),
        "flow": {k: ins_flow[k] for k in ("extrusions", "formula_rel", "formula_max_abs", "flow", "peak", "over_27_50", "over_35", "narrow_n", "narrow_width", "narrow_examples", "feeds")},
        "y": y_bounds(ins),
        "seams": seam_report(ins),
        "z_only_after_first_extrusion": len(z_only_moves(ins)),
        "z_first": ins["layers"][0]["z_comment"] if ins["layers"] else None,
        "z_last": ins["layers"][-1]["z_comment"] if ins["layers"] else None,
        "header_cmds": header_commands(insole_g, 18),
        "end_cmds": end_commands(insole_g, 16),
    }
    # layer step
    zs = [layer["z_comment"] for layer in ins["layers"] if layer["z_comment"] is not None]
    if len(zs) > 2:
        steps = [b - a for a, b in zip(zs, zs[1:])]
        report["insole"]["z_step"] = summarize(steps)
        report["insole"]["z_step_vs_0_650538_max_abs"] = max(abs(s - LAYER_DZ) for s in steps)
    print("insole crossings", file=sys.stderr)
    report["insole"]["crossings"] = crossings(ins, {"Outer wall", "Inner wall"})
    print("stl", file=sys.stderr)
    report["insole"]["mesh"] = stl_compare(stl_path, ins, samples=120)

    # insole coordinated rewrite gate, analysis copy only
    print("insole rewrite gate", file=sys.stderr)
    ins_text = insole_g.read_text(encoding="utf-8", errors="replace")
    ins_rw = rewrite_coordinated(ins_text)
    ins_path = args.tmpdir / "insole_coordinated.gcode"
    ins_path.write_text(ins_rw["text"], encoding="utf-8")
    ext_i0 = extrusion_tuples(ins)
    ext_i1 = extrusion_tuples(parse_gcode(ins_path))
    report["insole"]["coordinated"] = {
        "folded_into_later_xy": ins_rw["folded_into_later_xy"],
        "restated_current_xy": ins_rw["restated_current_xy"],
        "advance_xy_length": ins_rw["advance_xy_length"],
        "extrusion_tuples_identical": ext_i0 == ext_i1,
        "forced_before_fails": [f["rule"] for f in run_gate(mod, ins_text, True)["fails"]],
        "forced_after": run_gate(mod, ins_rw["text"], True),
        "path": str(ins_path),
    }
    # don't keep the huge ok lists
    after = report["insole"]["coordinated"]["forced_after"]
    report["insole"]["coordinated"]["forced_after"] = {
        "fails": after["fails"],
        "warns": after["warns"],
        "ok_rules": [o["rule"] for o in after["oks"]],
    }

    args.out.write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
    print(args.out)


def report_seam_count(parsed):
    seams = seam_report(parsed)
    return {k: seams[k] for k in ("layers", "with_outer", "on_belt_min_y", "x_centered", "closed", "exception_n")}


if __name__ == "__main__":
    main()
