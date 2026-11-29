"""Rewrite non-extruding travels so the whole segment does not cross a wall.

Extrusion lines, the belt-advance retract pair, bare Z, and the underside
seam move between Z and unretract are copied unchanged. No travel retract and
no Z hop is inserted. max_travel_detour_distance stays 0.
"""

import re

from avoid_walls import (
    _nearest_on_ring,
    _point_in_ring,
    chain_wall_rings,
    path_crossing_count,
    route_inside,
    wall_hits,
)

_AXIS = re.compile(r"([XYZEF])(-?(?:\d+\.?\d*|\.\d+))")


def _axes(cmd):
    return {m.group(1): float(m.group(2)) for m in _AXIS.finditer(cmd)}


def _fmt_travel(x, y, feed, comment):
    text = f"G1 X{x:.3f} Y{y:.3f} F{int(feed)}"
    if comment:
        text += f" ;{comment}"
    return text


def parse_layers(text):
    """Return layers of moves and the lines before the first layer."""
    lines = text.splitlines()
    layers = []
    current = None
    x = y = None
    feature = None
    for lineno, raw in enumerate(lines, 1):
        if raw.startswith(";LAYER_CHANGE"):
            current = {"lines": [], "start": lineno}
            layers.append(current)
            feature = None
            continue
        if current is None:
            continue
        if raw.startswith(";TYPE:"):
            feature = raw.split(":", 1)[1].strip()
        cmd = raw.split(";", 1)[0].strip()
        axes = _axes(cmd) if cmd.startswith("G0") or cmd.startswith("G1") else {}
        rec = {
            "lineno": lineno,
            "raw": raw,
            "cmd": cmd,
            "axes": axes,
            "feature": feature,
            "x0": x,
            "y0": y,
        }
        if axes:
            x1 = axes.get("X", x)
            y1 = axes.get("Y", y)
            rec["x1"] = x1
            rec["y1"] = y1
            x, y = x1, y1
        current["lines"].append(rec)
    return layers


def _is_extrusion(rec):
    e = rec["axes"].get("E")
    # Short beads (E under 0.01) are still wall centerline. Dropping them
    # splits one loop into fragments and the boundary walk leaves the part.
    return e is not None and e > 1e-6 and rec.get("x0") is not None and ("X" in rec["axes"] or "Y" in rec["axes"])


def _is_xy_travel(rec):
    if not rec["cmd"].startswith("G0") and not rec["cmd"].startswith("G1"):
        return False
    if rec.get("x0") is None:
        return False
    e = rec["axes"].get("E")
    if e is not None and e > 0.01:
        return False
    if "Z" in rec["axes"]:
        return False
    x1 = rec.get("x1", rec["x0"])
    y1 = rec.get("y1", rec["y0"])
    return abs(x1 - rec["x0"]) > 1e-6 or abs(y1 - rec["y0"]) > 1e-6


def _protected(rec, previous_was_bare_z, before_unretract):
    """Belt advance, bare Z, and the seam move while still retracted."""
    cmd = rec["cmd"]
    if cmd in ("G1 E-0.5 F1800", "G1 E-0.500 F1800", "G1 E0.50 F1800", "G1 E0.500 F1800"):
        return True
    if cmd.startswith("G1 Z") and "X" not in rec["axes"] and "Y" not in rec["axes"]:
        return True
    if "underside seam adjustment" in rec["raw"]:
        return True
    if previous_was_bare_z and before_unretract and _is_xy_travel(rec):
        return True
    return False


def layer_rings(layer):
    outer = []
    inner = []
    for rec in layer["lines"]:
        if not _is_extrusion(rec):
            continue
        seg = (rec["x0"], rec["y0"], rec["x1"], rec["y1"])
        if rec["feature"] == "Outer wall":
            outer.append(seg)
        elif rec["feature"] == "Inner wall":
            inner.append(seg)
    return chain_wall_rings(outer), chain_wall_rings(inner)


def count_layer(layer):
    outer_rings, inner_rings = layer_rings(layer)
    rings = outer_rings + inner_rings
    outer_n = inner_n = any_n = 0
    long_outer = 0
    for rec in layer["lines"]:
        if not _is_xy_travel(rec):
            continue
        a = (rec["x0"], rec["y0"])
        b = (rec["x1"], rec["y1"])
        oh = wall_hits(a, b, outer_rings)
        ih = wall_hits(a, b, inner_rings)
        if oh:
            outer_n += 1
            if math_len(a, b) >= 10.0:
                long_outer += 1
        if ih:
            inner_n += 1
        if oh or ih:
            any_n += 1
    return {
        "outer": outer_n,
        "inner": inner_n,
        "any": any_n,
        "long_outer": long_outer,
        "outer_rings": len(outer_rings),
        "inner_rings": len(inner_rings),
    }


def math_len(a, b):
    return ((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2) ** 0.5


def rewrite_text(text, replace_all=False):
    """Return new G-code text and a crossing report of the input and output."""
    lines = text.splitlines(keepends=False)
    # Preserve the exact newline style of the source by rewriting whole lines.
    layers = parse_layers(text)
    # Map lineno -> replacement lines (list) or None to keep.
    replace = {}
    before = {"outer": 0, "inner": 0, "any": 0, "long_outer": 0}
    after = {"outer": 0, "inner": 0, "any": 0, "long_outer": 0}
    rewritten = 0
    for layer in layers:
        outer_rings, inner_rings = layer_rings(layer)
        rings = outer_rings + inner_rings
        bare_z = False
        unretracted = True
        pending = []
        outline = max(outer_rings, key=len) if outer_rings else None

        def _outside(a, b):
            if outline is None or math_len(a, b) < 0.8:
                return False
            mid = ((a[0] + b[0]) / 2.0, (a[1] + b[1]) / 2.0)
            if _point_in_ring(mid[0], mid[1], outline):
                return False
            return _nearest_on_ring(mid, outline)[2] > 0.25

        def _count_before(rec):
            a = (rec["x0"], rec["y0"])
            b = (rec["x1"], rec["y1"])
            oh = wall_hits(a, b, outer_rings)
            ih = wall_hits(a, b, inner_rings)
            if oh:
                before["outer"] += 1
                if math_len(a, b) >= 10.0:
                    before["long_outer"] += 1
            if ih:
                before["inner"] += 1
            if oh or ih:
                before["any"] += 1
            return oh, ih

        def _flush():
            nonlocal rewritten, bare_z
            if not pending:
                return
            run = pending[:]
            pending.clear()
            start = (run[0]["x0"], run[0]["y0"])
            end = (run[-1]["x1"], run[-1]["y1"])
            feed = run[0]["axes"].get("F", 12000)
            path = None
            for offset in (0.05, 0.02, 0.01, 0.15):
                trial = route_inside(start, end, outer_rings, rings, offset=offset)
                snapped = [(round(p[0], 3), round(p[1], 3)) for p in trial]
                compact = [snapped[0]]
                for point in snapped[1:]:
                    if abs(point[0] - compact[-1][0]) > 1e-6 or abs(point[1] - compact[-1][1]) > 1e-6:
                        compact.append(point)
                compact[0] = (round(start[0], 3), round(start[1], 3))
                compact[-1] = (round(end[0], 3), round(end[1], 3))
                if path_crossing_count(compact, rings) == 0:
                    path = compact
                    break
            if path is None:
                for rec in run:
                    a = (rec["x0"], rec["y0"])
                    b = (rec["x1"], rec["y1"])
                    oh = wall_hits(a, b, outer_rings)
                    ih = wall_hits(a, b, inner_rings)
                    if oh:
                        after["outer"] += 1
                    if ih:
                        after["inner"] += 1
                    if oh or ih:
                        after["any"] += 1
                return
            # The first line carries the whole replacement. Later lines of the
            # run are deleted so the extrusion that follows still starts at `end`.
            replace[run[0]["lineno"]] = [
                _fmt_travel(point[0], point[1], feed, "avoid crossing walls") for point in path[1:]
            ]
            for rec in run[1:]:
                replace[rec["lineno"]] = []
            rewritten += len(run)
            bare_z = False

        for rec in layer["lines"]:
            cmd = rec["cmd"]
            if cmd.startswith("G1 E-") or cmd.startswith("G1 E-0"):
                if rec["axes"].get("E", 0) < -0.01:
                    unretracted = False
            if cmd.startswith("G1 Z") and "X" not in rec["axes"] and "Y" not in rec["axes"]:
                bare_z = True
            if rec["axes"].get("E", 0) > 0.01 and "X" not in rec["axes"] and "Y" not in rec["axes"]:
                unretracted = True
                bare_z = False
            positive_e = rec["axes"].get("E", 0) > 1e-6
            protected = _protected(rec, bare_z, not unretracted)
            is_travel = _is_xy_travel(rec) and not positive_e and not protected
            if is_travel:
                a = (rec["x0"], rec["y0"])
                b = (rec["x1"], rec["y1"])
                oh, ih = _count_before(rec)
                if replace_all or oh or ih or _outside(a, b):
                    pending.append(rec)
                    bare_z = False
                    continue
            _flush()
            if not protected:
                bare_z = False
        _flush()
    out = []
    for lineno, raw in enumerate(lines, 1):
        if lineno in replace:
            out.extend(replace[lineno])
        else:
            out.append(raw)
    return "\n".join(out) + ("\n" if text.endswith("\n") else ""), before, after, rewritten
