"""ApexLight wall simplify at 0.025 mm, and the rollback to the unsimplified wall.

The foot is synthetic: a pointed toe, an arch flange, a heel cup, a neck, and
a leader block, plus one hardness pad. No patient mesh, name, or identifier.

``MAIN_OFF_SHA`` is the G-code of this mesh on main, where wall simplify was
off unless ``VERTEXSLICE_WALL_SIMPLIFY=1``. ``VERTEXSLICE_WALL_SIMPLIFY=0``
must still produce those bytes.
"""
from __future__ import annotations

import hashlib
import math
import os
import sys
import unittest
from pathlib import Path

import numpy as np

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "experiments" / "native_slicer_handoff" / "engine"))

from constants import FILAMENT_AREA, SQRT2  # noqa: E402

# Machine-Z bands on the synthetic foot. Toe is low Z, heel is high Z.
TOE_Z = (2.0, 18.0)
ARCH_Z = (36.0, 68.0)
HEEL_Z = (78.0, 100.0)
# Neck joins the toe to the leader block. Both are machine-frame boxes.
NECK_BOX = (156.0, 168.0, 0.0, 3.2)  # x0, x1, y0, y1
LEADER_BOX = (168.0, 181.0, 0.2, 7.6)
LEADER_Z = (5.0, 14.0)
# Arch hardness pad, inside the foot, softer or harder than the base.
PAD_BOX = (138.0, 162.0, 2.0, 8.0)
PAD_Z = (40.0, 58.0)


def _part(mx, my, plane):
    return (float(mx), float(plane - my / SQRT2), float(my / SQRT2))


def _loft(stations):
    tris = []
    for (c0, ring0), (c1, ring1) in zip(stations, stations[1:]):
        count = len(ring0)
        for index in range(count):
            a = _part(*ring0[index], c0)
            b = _part(*ring0[(index + 1) % count], c0)
            c = _part(*ring1[(index + 1) % count], c1)
            d = _part(*ring1[index], c1)
            tris.append((a, b, c))
            tris.append((a, c, d))
    for plane, ring, flip in (
        (stations[0][0], stations[0][1], True),
        (stations[-1][0], stations[-1][1], False),
    ):
        cx = sum(point[0] for point in ring) / len(ring)
        cy = sum(point[1] for point in ring) / len(ring)
        center = _part(cx, cy, plane)
        for index in range(len(ring)):
            a = _part(*ring[index], plane)
            b = _part(*ring[(index + 1) % len(ring)], plane)
            tris.append((center, b, a) if flip else (center, a, b))
    return tris


def _rect(x0, x1, y0, y1):
    return [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]


def _box_loft(x0, x1, y0, y1, z0, z1):
    ring = _rect(x0, x1, y0, y1)
    return _loft([(z0, ring), (z1, ring)])


def _shape(t):
    """t=0 is the toe, t=1 is the heel. Returns half-width and the two shoulder heights.

    The toe stays short for a fifth of the length, the heel cup is much taller,
    and the arch flange is on +X. Those three gaps are what the handedness
    classifier needs before it will name a foot.
    """
    if t < 0.42:
        u = t / 0.42
        # Narrow pointed toe. Stays short so the heel fifth is the tall end.
        half = 7.0 + 2.0 * u
        y_left = 2.8 + 0.6 * u
        y_right = 3.2 + 0.8 * u
        kind = "toe"
    elif t < 0.78:
        u = (t - 0.42) / 0.36
        half = 14.0 + 10.0 * math.sin(math.pi * u)
        y_left = 5.0 + 1.0 * math.sin(math.pi * u)
        y_right = 16.0 + 8.0 * math.sin(math.pi * u)
        kind = "arch"
    else:
        u = (t - 0.78) / 0.22
        half = 16.0
        y_left = 14.0 + 2.0 * u
        y_right = 24.0 + 4.0 * u
        kind = "heel"
    return half, y_left, y_right, kind


def _bulge(plane):
    """1 on the leader block, 0 once the neck has closed back into the toe."""
    if plane <= 3.0 or plane >= 16.0:
        return 0.0
    if 6.0 <= plane <= 12.0:
        return 1.0
    if plane < 6.0:
        return (plane - 3.0) / 3.0
    return (16.0 - plane) / 4.0


def _section(plane):
    t = (plane - 2.0) / (100.0 - 2.0)
    half, y_left, y_right, kind = _shape(t)
    x0 = 150.0 - half
    x1 = 150.0 + half
    bulge = _bulge(plane)
    # One outline, so the neck and the leader are the same shell as the foot.
    # With the bulge off, these vertices sit on the +X edge instead of a spike.
    detour = []
    for x_out, y_out, y_edge in (
        (168.0, 0.0, 0.15),
        (180.0, 0.0, 0.30),
        (180.0, 7.2, 0.45),
        (166.0, 7.2, 0.60),
        (166.0, 2.4, 0.75),
        (x1, 2.4, 0.90),
    ):
        detour.append((x1 + (x_out - x1) * bulge, y_edge + (y_out - y_edge) * bulge))
    steps = 24
    dorsal = []
    for index in range(steps + 1):
        s = index / steps
        x = x1 + (x0 - x1) * s
        shoulder = y_right * (1.0 - s) + y_left * s
        if kind == "toe":
            # Sharp apex. The 0.15 mm bow is above the 0.025 mm tolerance, so
            # the samples are not one straight chord, and the tip still turns
            # hard enough to stay an anchor.
            tent = 1.0 - abs(2.0 * s - 1.0)
            y = shoulder * (0.30 + 0.70 * tent) + 0.15 * math.sin(math.pi * s)
        elif kind == "heel":
            y = max(1.6, shoulder * math.sin(math.pi * s))
        else:
            hump = math.sin(math.pi * s)
            bias = math.exp(-((s - 0.16) ** 2) / 0.018)
            y = shoulder * (0.42 + 0.28 * hump) + (y_right - y_left) * 0.45 * bias
        dorsal.append((x, max(0.4, y)))
    ring = [(x0, 0.0), (x1, 0.0)]
    ring.extend(detour)
    ring.append((x1, max(y_right * 0.45, 2.6 if bulge > 0.5 else 0.0)))
    ring.extend(dorsal)
    ring.append((x0, max(y_left * 0.45, 0.4)))
    return ring


def manufacturing_mesh():
    """Synthetic toe-first foot: pointed toe, arch, heel cup, neck, and leader."""
    z0, z1 = 2.0, 100.0
    stations = []
    plane = z0
    while plane <= z1 + 1e-9:
        stations.append((plane, _section(plane)))
        plane += 4.0
    return np.asarray(_loft(stations), dtype=np.float64)


def pad_mesh():
    x0, x1, y0, y1 = PAD_BOX
    return np.asarray(_box_loft(x0, x1, y0, y1, PAD_Z[0], PAD_Z[1]), dtype=np.float64)


def _words(line):
    out = {}
    for part in line.split(";", 1)[0].split():
        if len(part) > 1 and part[0] in "XYZEF":
            try:
                out[part[0]] = float(part[1:])
            except ValueError:
                continue
    return out


def _layers(text):
    layers = []
    cur = None
    x = y = None
    feature = None
    for raw in text.splitlines():
        if raw.startswith(";LAYER_CHANGE"):
            cur = {"z": None, "segs": []}
            layers.append(cur)
            feature = None
            continue
        if cur is None:
            continue
        if raw.startswith(";Z:"):
            cur["z"] = float(raw.split(":", 1)[1])
            continue
        if raw.startswith(";TYPE:"):
            feature = raw.split(":", 1)[1].strip()
            continue
        if not raw.startswith("G1"):
            continue
        words = _words(raw)
        if "X" not in words and "Y" not in words:
            continue
        nx = words.get("X", x)
        ny = words.get("Y", y)
        if x is not None and "E" in words and words["E"] > 0 and feature:
            dist = math.hypot(nx - x, ny - y)
            cur["segs"].append((feature, x, y, nx, ny, words["E"], dist))
        x, y = nx, ny
    return layers


def _percentile(values, p):
    if not values:
        return None
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, int(round((len(ordered) - 1) * p))))
    return ordered[index]


def _dist_point_seg(px, py, ax, ay, bx, by):
    dx, dy = bx - ax, by - ay
    span = dx * dx + dy * dy
    if span < 1e-18:
        return math.hypot(px - ax, py - ay)
    t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / span))
    return math.hypot(px - (ax + t * dx), py - (ay + t * dy))


def _in_band(z, band):
    return z is not None and band[0] <= z <= band[1]


def _in_box(x, y, box):
    return box[0] <= x <= box[1] and box[2] <= y <= box[3]


def _wall_polylines(layer, feature):
    lines = []
    for kind, x0, y0, x1, y1, _e, dist in layer["segs"]:
        if kind == feature and dist > 1e-6:
            lines.append((x0, y0, x1, y1))
    return lines


def _max_dev(before_layer, after_layer, feature):
    after = _wall_polylines(after_layer, feature)
    if not after:
        return 0.0
    worst = 0.0
    for kind, x0, y0, x1, y1, _e, dist in before_layer["segs"]:
        if kind != feature or dist <= 1e-6:
            continue
        for px, py in ((x0, y0), (x1, y1)):
            nearest = min(_dist_point_seg(px, py, *seg) for seg in after)
            if nearest > worst:
                worst = nearest
    return worst


def _ratios(layer, feature, min_dist=0.2):
    return [
        e / dist
        for kind, _x0, _y0, _x1, _y1, e, dist in layer["segs"]
        if kind == feature and dist >= min_dist and e > 0
    ]


def _match_delta(before, after, feature):
    worst = 0.0
    worst_up = 0.0
    worst_down = 0.0
    checked = 0
    for layer_b, layer_a in zip(before, after):
        pool = [
            (0.5 * (x0 + x1), 0.5 * (y0 + y1), e / dist)
            for kind, x0, y0, x1, y1, e, dist in layer_b["segs"]
            if kind == feature and dist >= 0.2 and e > 0
        ]
        if not pool:
            continue
        for kind, x0, y0, x1, y1, e, dist in layer_a["segs"]:
            if kind != feature or dist < 0.2 or e <= 0:
                continue
            mx, my = 0.5 * (x0 + x1), 0.5 * (y0 + y1)
            _bx, _by, base = min(pool, key=lambda item: (item[0] - mx) ** 2 + (item[1] - my) ** 2)
            delta = e / dist - base
            checked += 1
            if abs(delta) > abs(worst):
                worst = delta
            worst_up = max(worst_up, delta)
            worst_down = min(worst_down, delta)
    return {"n": checked, "max_abs": abs(worst), "max_up": worst_up, "max_down": worst_down}


def _gap_shift(before, after):
    """How far infill moved relative to the emitted wall. Infill itself is not rewritten."""
    increases = []
    for layer_b, layer_a in zip(before, after):
        walls_b = [seg for seg in _wall_polylines(layer_b, "Inner wall")] or _wall_polylines(layer_b, "Outer wall")
        walls_a = [seg for seg in _wall_polylines(layer_a, "Inner wall")] or _wall_polylines(layer_a, "Outer wall")
        if not walls_b or not walls_a:
            continue
        for kind, x0, y0, x1, y1, _e, dist in layer_b["segs"]:
            if kind != "Sparse infill" or dist < 0.2:
                continue
            for px, py in ((x0, y0), (x1, y1)):
                before_gap = min(_dist_point_seg(px, py, *seg) for seg in walls_b)
                after_gap = min(_dist_point_seg(px, py, *seg) for seg in walls_a)
                increases.append(after_gap - before_gap)
    if not increases:
        return None
    return {
        "n": len(increases),
        "max_increase_mm": max(increases),
        "max_decrease_mm": -min(increases),
        "p95_abs_mm": _percentile([abs(item) for item in increases], 0.95),
    }


def _turn_per_mm(layer, feature):
    pts = []
    for kind, x0, y0, x1, y1, _e, dist in layer["segs"]:
        if kind != feature or dist <= 1e-6:
            continue
        if not pts:
            pts.append((x0, y0))
        pts.append((x1, y1))
    if len(pts) < 3:
        return 0.0, 0.0
    turn = 0.0
    length = 0.0
    for a, b, c in zip(pts, pts[1:], pts[2:]):
        ax, ay = b[0] - a[0], b[1] - a[1]
        bx, by = c[0] - b[0], c[1] - b[1]
        la = math.hypot(ax, ay)
        lb = math.hypot(bx, by)
        length += la
        if la < 1e-9 or lb < 1e-9:
            continue
        cross = ax * by - ay * bx
        dot = ax * bx + ay * by
        turn += abs(math.degrees(math.atan2(cross, dot)))
    length += math.hypot(pts[-1][0] - pts[-2][0], pts[-1][1] - pts[-2][1])
    return turn, length


def _band_curvature(before, after, band):
    dev = 0.0
    turn_b = length_b = turn_a = length_a = 0.0
    for layer_b, layer_a in zip(before, after):
        if not _in_band(layer_b["z"], band):
            continue
        dev = max(dev, _max_dev(layer_b, layer_a, "Outer wall"))
        tb, lb = _turn_per_mm(layer_b, "Outer wall")
        ta, la = _turn_per_mm(layer_a, "Outer wall")
        turn_b += tb
        length_b += lb
        turn_a += ta
        length_a += la
    return {
        "max_deviation_mm": dev,
        "turn_per_mm_before": turn_b / length_b if length_b else None,
        "turn_per_mm_after": turn_a / length_a if length_a else None,
    }


def _feature_count(layers, feature):
    points = 0
    segments = 0
    for layer in layers:
        for kind, _x0, _y0, _x1, _y1, e, dist in layer["segs"]:
            if kind == feature and e > 0 and dist > 1e-6:
                segments += 1
                points += 1
    return points, segments


def _sparse_identity(before_text, after_text):
    """Extruding gyroid lines, separate from travels that still carry the previous TYPE."""

    def grab(text):
        extrude = []
        travel = []
        feature = None
        for raw in text.splitlines():
            if raw.startswith(";TYPE:"):
                feature = raw.split(":", 1)[1].strip()
                continue
            if feature != "Sparse infill" or not raw.startswith("G1"):
                continue
            body = raw.split(";", 1)[0].strip()
            words = _words(body)
            line = " ".join(part for part in body.split() if not part.startswith("F"))
            if words.get("E", 0.0) > 0:
                extrude.append(line)
            else:
                travel.append(line)
        return extrude, travel

    ex_b, tr_b = grab(before_text)
    ex_a, tr_a = grab(after_text)
    return {
        "extrude_before": len(ex_b),
        "extrude_after": len(ex_a),
        "extrude_identical": ex_b == ex_a,
        "travel_before": len(tr_b),
        "travel_after": len(tr_a),
        "travel_identical": tr_b == tr_a,
    }


def _region_rates(layers, box, band):
    inside = []
    outside = []
    for layer in layers:
        if not _in_band(layer["z"], band):
            continue
        for kind, x0, y0, x1, y1, e, dist in layer["segs"]:
            if kind != "Sparse infill" or dist < 0.5 or e <= 0:
                continue
            bucket = inside if _in_box(0.5 * (x0 + x1), 0.5 * (y0 + y1), box) else outside
            bucket.append(e / dist)
    return {
        "inside_n": len(inside),
        "inside_p50": _percentile(inside, 0.5),
        "outside_n": len(outside),
        "outside_p50": _percentile(outside, 0.5),
    }


def _neck_connected(layers):
    """One outer chain on a leader layer reaches both the foot and the block."""
    connected = 0
    for layer in layers:
        if not _in_band(layer["z"], LEADER_Z):
            continue
        xs = [
            x
            for kind, x0, _y0, x1, _y1, e, dist in layer["segs"]
            if kind == "Outer wall" and e > 0 and dist > 1e-6
            for x in (x0, x1)
        ]
        if xs and min(xs) < 150.0 and max(xs) > 175.0:
            connected += 1
    return connected


def _visit(layers, box, band, feature="Outer wall"):
    length = 0.0
    for layer in layers:
        if not _in_band(layer["z"], band):
            continue
        for kind, x0, y0, x1, y1, e, dist in layer["segs"]:
            if kind != feature or e <= 0:
                continue
            if _in_box(0.5 * (x0 + x1), 0.5 * (y0 + y1), box):
                length += dist
    return length


def _tip(layers):
    """Dorsal apex on the narrow toe, and the across-belt width of that loop."""
    apex = None
    width = None
    z_at = None
    for layer in layers:
        if layer["z"] is None or not (16.0 <= layer["z"] <= 28.0):
            continue
        pts = []
        for kind, x0, y0, x1, y1, e, dist in layer["segs"]:
            if kind != "Outer wall" or e <= 0 or dist <= 1e-6:
                continue
            if not pts:
                pts.append((x0, y0))
            pts.append((x1, y1))
        if len(pts) < 4:
            continue
        xs = [point[0] for point in pts]
        span = max(xs) - min(xs)
        if width is None or span < width:
            width = span
            z_at = layer["z"]
        top = max(pts, key=lambda point: point[1])
        if apex is None or top[1] > apex[1]:
            apex = (top[0], top[1], layer["z"])
    return {
        "apex_x": None if apex is None else apex[0],
        "apex_y": None if apex is None else apex[1],
        "apex_z": None if apex is None else apex[2],
        "narrow_width_mm": width,
        "narrow_z": z_at,
    }


def _dist_summary(values):
    if not values:
        return None
    return {
        "n": len(values),
        "min": min(values),
        "p05": _percentile(values, 0.05),
        "p50": _percentile(values, 0.50),
        "p95": _percentile(values, 0.95),
        "max": max(values),
    }


def measure(before_text, before_report, after_text, after_report):
    before = _layers(before_text)
    after = _layers(after_text)
    wall = (after_report.get("toolpath_opt") or {}).get("wall") or {}
    ratios_b = []
    ratios_a = []
    for layer in before:
        ratios_b.extend(_ratios(layer, "Outer wall"))
        ratios_b.extend(_ratios(layer, "Inner wall"))
    for layer in after:
        ratios_a.extend(_ratios(layer, "Outer wall"))
        ratios_a.extend(_ratios(layer, "Inner wall"))
    pts_b = segs_b = pts_a = segs_a = 0
    for feature in ("Outer wall", "Inner wall"):
        pb, sb = _feature_count(before, feature)
        pa, sa = _feature_count(after, feature)
        pts_b += pb
        segs_b += sb
        pts_a += pa
        segs_a += sa
    dev = 0.0
    for layer_b, layer_a in zip(before, after):
        dev = max(dev, _max_dev(layer_b, layer_a, "Outer wall"), _max_dev(layer_b, layer_a, "Inner wall"))
    tip_b = _tip(before)
    tip_a = _tip(after)
    tip_shift = None
    if tip_b["apex_x"] is not None and tip_a["apex_x"] is not None:
        tip_shift = math.hypot(tip_a["apex_x"] - tip_b["apex_x"], tip_a["apex_y"] - tip_b["apex_y"])
    width_delta = None
    if tip_b["narrow_width_mm"] is not None and tip_a["narrow_width_mm"] is not None:
        width_delta = tip_a["narrow_width_mm"] - tip_b["narrow_width_mm"]
    return {
        "sha_before": hashlib.sha256(before_text.encode()).hexdigest(),
        "sha_after": hashlib.sha256(after_text.encode()).hexdigest(),
        "bytes_before": len(before_text.encode()),
        "bytes_after": len(after_text.encode()),
        "ok_before": before_report.get("ok"),
        "ok_after": after_report.get("ok"),
        "foot": after_report.get("foot"),
        "layers": after_report.get("layers"),
        "wall_report": wall,
        "wall_simplify_mm": (after_report.get("toolpath_opt") or {}).get("wall_simplify_mm"),
        "gcode_points_before": pts_b,
        "gcode_points_after": pts_a,
        "gcode_segments_before": segs_b,
        "gcode_segments_after": segs_a,
        "point_reduction_pct": (pts_b - pts_a) / pts_b * 100.0 if pts_b else None,
        "segment_reduction_pct": (segs_b - segs_a) / segs_b * 100.0 if segs_b else None,
        "max_deviation_mm": dev,
        "thickness_before": _dist_summary(ratios_b),
        "thickness_after": _dist_summary(ratios_a),
        "local_delta_outer": _match_delta(before, after, "Outer wall"),
        "local_delta_inner": _match_delta(before, after, "Inner wall"),
        "bond": _gap_shift(before, after),
        "skin_bond_before": _check(before_report, "skin_bond"),
        "skin_bond_after": _check(after_report, "skin_bond"),
        "curvature": {
            "forefoot": _band_curvature(before, after, TOE_Z),
            "arch": _band_curvature(before, after, ARCH_Z),
            "heel": _band_curvature(before, after, HEEL_Z),
        },
        "tip_before": tip_b,
        "tip_after": tip_a,
        "tip_shift_mm": tip_shift,
        "toe_width_delta_mm": width_delta,
        "leader_mm_before": _visit(before, LEADER_BOX, LEADER_Z),
        "leader_mm_after": _visit(after, LEADER_BOX, LEADER_Z),
        "neck_mm_before": _visit(before, NECK_BOX, LEADER_Z),
        "neck_mm_after": _visit(after, NECK_BOX, LEADER_Z),
        "neck_connected_before": _neck_connected(before),
        "neck_connected_after": _neck_connected(after),
        "sparse": _sparse_identity(before_text, after_text),
        "region_before": _region_rates(before, PAD_BOX, PAD_Z),
        "region_after": _region_rates(after, PAD_BOX, PAD_Z),
        "filament_before": before_report.get("filament_mm"),
        "filament_after": after_report.get("filament_mm"),
    }


def _check(report, name):
    for item in report.get("checks") or []:
        if item.get("check") == name:
            return {"ok": item.get("ok"), "detail": item.get("detail")}
    return None


# G-code sha256 with wall simplify off, recorded on main before this default.
# The pad percent is the regional hardness paired with that base preset.
MAIN_OFF_SHA = {
    14: "02e5f092ec2533de190f5b7fa3f77fa3e4134cada75f7d0afeba7215d2ada531",
    20: "26c8a22776bee5cf898a16671383e5a749e40bc56ecb470ca8366eac5e2ccbb3",
    26: "e55c6ca9365430b9b73a319059655c621bb455b8b94e2cc56786918b093ddf63",
    32: "2a956853692560650b46c417707821be7073030dd522f4ab9daa514ae3c7f1b0",
    38: "10c83a86de7b62817a2d65acd9afe8581232e3a26789fc400aa809611a32fd57",
}
# ApexCore, same mesh, 26% with a 20% pad. Simplify stays off.
CORE_OFF_SHA = "e0ac49afb498e1a2a83995df2b0a8d9f634bd6f536db55377849d5f3bf07b74a"
PAIRS = ((14, 38), (20, 14), (26, 14), (32, 14), (38, 20))


def _snapshot_env():
    return {key: os.environ[key] for key in os.environ if key.startswith("VERTEXSLICE_")}


def _apply_env(saved):
    for name in list(os.environ):
        if name.startswith("VERTEXSLICE_"):
            os.environ.pop(name, None)
    os.environ.update(saved)


class ResolveWallSimplifyTest(unittest.TestCase):
    def setUp(self):
        self._saved = _snapshot_env()
        _apply_env({})

    def tearDown(self):
        _apply_env(self._saved)

    def test_unset_uses_the_callers_default(self):
        from toolpath_opt import WALL_SIMPLIFY_DEFAULT_MM, resolve_wall_simplify_mm

        self.assertEqual(WALL_SIMPLIFY_DEFAULT_MM, 0.025)
        self.assertEqual(resolve_wall_simplify_mm(None), 0.0)
        self.assertEqual(resolve_wall_simplify_mm(None, default_mm=0.0), 0.0)
        self.assertEqual(resolve_wall_simplify_mm(None, default_mm=0.025), 0.025)

    def test_zero_disables_and_one_enables(self):
        from toolpath_opt import resolve_wall_simplify_mm

        os.environ["VERTEXSLICE_WALL_SIMPLIFY"] = "0"
        os.environ["VERTEXSLICE_WALL_SIMPLIFY_MM"] = "0.05"
        self.assertEqual(resolve_wall_simplify_mm(None, default_mm=0.025), 0.0)
        os.environ["VERTEXSLICE_WALL_SIMPLIFY"] = "1"
        self.assertEqual(resolve_wall_simplify_mm(None, default_mm=0.0), 0.05)
        os.environ.pop("VERTEXSLICE_WALL_SIMPLIFY_MM")
        self.assertEqual(resolve_wall_simplify_mm(None, default_mm=0.0), 0.025)

    def test_other_tokens_stay_off_and_an_explicit_value_wins(self):
        from toolpath_opt import resolve_wall_simplify_mm

        os.environ["VERTEXSLICE_WALL_SIMPLIFY"] = "off"
        self.assertEqual(resolve_wall_simplify_mm(None, default_mm=0.025), 0.0)
        os.environ["VERTEXSLICE_WALL_SIMPLIFY"] = ""
        self.assertEqual(resolve_wall_simplify_mm(None, default_mm=0.025), 0.0)
        os.environ["VERTEXSLICE_WALL_SIMPLIFY"] = "0"
        self.assertEqual(resolve_wall_simplify_mm(0.025, default_mm=0.025), 0.025)
        self.assertEqual(resolve_wall_simplify_mm(0, default_mm=0.025), 0.0)
        self.assertEqual(resolve_wall_simplify_mm(-1), 0.0)

    def test_millimetre_override_applies_when_apexlight_default_is_on(self):
        from toolpath_opt import resolve_wall_simplify_mm

        os.environ["VERTEXSLICE_WALL_SIMPLIFY_MM"] = "0.01"
        self.assertEqual(resolve_wall_simplify_mm(None, default_mm=0.025), 0.01)
        self.assertEqual(resolve_wall_simplify_mm(None, default_mm=0.0), 0.0)


class ApexLightWallSimplifyTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import native_orthotic
        from constants import FILAMENT_AREA

        cls._saved = _snapshot_env()
        _apply_env({})
        try:
            cls._slice_all(native_orthotic, FILAMENT_AREA)
        finally:
            _apply_env(cls._saved)

    @classmethod
    def _slice_all(cls, native_orthotic, filament_area):
        cls.engine = native_orthotic
        cls.area = filament_area
        mesh = manufacturing_mesh()
        pad = pad_mesh()
        cls.rows = {}
        cls.on_text = {}
        for percent, pad_percent in PAIRS:
            region = [{"triangles": pad, "percent": pad_percent, "pattern": "gyroid"}]
            on_text, on_report = native_orthotic.build_gcode(
                mesh, density_percent=percent, regions=region, material="apex_light"
            )
            os.environ["VERTEXSLICE_WALL_SIMPLIFY"] = "0"
            off_text, off_report = native_orthotic.build_gcode(
                mesh, density_percent=percent, regions=region, material="apex_light"
            )
            os.environ.pop("VERTEXSLICE_WALL_SIMPLIFY", None)
            cls.rows[percent] = measure(off_text, off_report, on_text, on_report)
            cls.rows[percent]["pad"] = pad_percent
            cls.rows[percent]["off_text"] = off_text
            cls.on_text[percent] = on_text
        explicit, _explicit_report = native_orthotic.build_gcode(
            mesh,
            density_percent=26,
            regions=[{"triangles": pad, "percent": 14, "pattern": "gyroid"}],
            material="apex_light",
            wall_simplify_mm=0.025,
        )
        cls.explicit_26 = explicit
        core_region = [{"triangles": pad, "percent": 20, "pattern": "gyroid"}]
        cls.core_text, cls.core_report = native_orthotic.build_gcode(
            mesh, density_percent=26, regions=core_region, material="apex_core"
        )

    @classmethod
    def tearDownClass(cls):
        _apply_env(cls._saved)

    def test_rollback_is_byte_identical_to_main(self):
        for percent, row in self.rows.items():
            self.assertEqual(row["sha_before"], MAIN_OFF_SHA[percent], percent)
            self.assertTrue(row["ok_before"], percent)
        self.assertEqual(hashlib.sha256(self.core_text.encode()).hexdigest(), CORE_OFF_SHA)
        opt = self.core_report.get("toolpath_opt") or {}
        self.assertEqual(opt.get("wall_simplify_mm"), 0.0)
        self.assertEqual((opt.get("wall") or {}).get("points_before"), 0)
        self.assertTrue(self.core_report["ok"])

    def test_default_is_0_025_for_apexlight_only(self):
        for percent, row in self.rows.items():
            self.assertEqual(row["wall_simplify_mm"], 0.025, percent)
            self.assertTrue(row["ok_after"], percent)
            self.assertEqual(row["foot"], "LEFT", percent)
        self.assertEqual(self.on_text[26], self.explicit_26)
        self.assertNotEqual(self.rows[26]["sha_before"], self.rows[26]["sha_after"])

    def test_wall_count_deviation_and_local_thickness(self):
        row = self.rows[26]
        wall = row["wall_report"]
        self.assertEqual(wall["walls"], 324)
        self.assertEqual(wall["points_before"], 22208)
        self.assertEqual(wall["points_after"], 5825)
        self.assertAlmostEqual(row["point_reduction_pct"], 74.57205963556046, places=6)
        self.assertAlmostEqual(row["segment_reduction_pct"], row["point_reduction_pct"], places=9)
        self.assertEqual(row["gcode_points_before"], 21732)
        self.assertEqual(row["gcode_points_after"], 5526)
        self.assertAlmostEqual(wall["max_deviation_mm"], 0.024960524981142197, places=9)
        self.assertLess(wall["max_volume_deviation_pct"], 1e-9)
        self.assertAlmostEqual(row["max_deviation_mm"], 0.02562224965443923, places=9)
        before = row["thickness_before"]
        after = row["thickness_after"]
        self.assertAlmostEqual(before["p50"], 0.15787463214312503, places=9)
        self.assertAlmostEqual(after["p50"], 0.1579389448209344, places=9)
        self.assertAlmostEqual(before["min"], 0.1507657077207276, places=9)
        self.assertAlmostEqual(after["max"], 0.15868557631117566, places=9)
        self.assertAlmostEqual(row["local_delta_outer"]["max_abs"], 0.0010526336285338056, places=9)
        self.assertAlmostEqual(row["local_delta_outer"]["max_up"], 0.0010526336285338056, places=9)
        self.assertAlmostEqual(row["local_delta_outer"]["max_down"], -0.0006191910574852855, places=9)
        self.assertAlmostEqual(row["local_delta_inner"]["max_abs"], 0.0007380637484174224, places=9)
        self.assertEqual(row["filament_before"], row["filament_after"])
        self.assertEqual(row["filament_before"], 4003.88)
        print(
            "wall points {0} -> {1} ({2:.3f}%) engine_dev={3:.6f} mm "
            "emitted_dev={4:.6f} mm outer_dE/mm={5:.6f} inner_dE/mm={6:.6f} "
            "filament={7}".format(
                wall["points_before"],
                wall["points_after"],
                (wall["points_before"] - wall["points_after"]) / wall["points_before"] * 100.0,
                wall["max_deviation_mm"],
                row["max_deviation_mm"],
                row["local_delta_outer"]["max_abs"],
                row["local_delta_inner"]["max_abs"],
                row["filament_before"],
            ),
            flush=True,
        )

    def test_bond_curvature_forefoot_leader_and_infill(self):
        row = self.rows[26]
        bond = row["bond"]
        self.assertEqual(bond["n"], 19634)
        self.assertAlmostEqual(bond["max_increase_mm"], 0.024834403316325693, places=9)
        self.assertAlmostEqual(bond["max_decrease_mm"], 0.02367063599922703, places=9)
        self.assertAlmostEqual(bond["p95_abs_mm"], 0.011448462589132902, places=9)
        self.assertEqual(row["skin_bond_before"], row["skin_bond_after"])
        self.assertTrue(row["skin_bond_after"]["ok"])
        self.assertIn("min_overlap_mm=0.230", row["skin_bond_after"]["detail"])
        curve = row["curvature"]
        self.assertAlmostEqual(curve["forefoot"]["max_deviation_mm"], 0.02504930384325974, places=9)
        self.assertAlmostEqual(curve["arch"]["max_deviation_mm"], 0.025205561228377176, places=9)
        self.assertAlmostEqual(curve["heel"]["max_deviation_mm"], 0.025508710131790492, places=9)
        for name in ("forefoot", "arch", "heel"):
            before = curve[name]["turn_per_mm_before"]
            after = curve[name]["turn_per_mm_after"]
            self.assertGreater(after, 0.4 * before, name)
            self.assertLessEqual(curve[name]["max_deviation_mm"], 0.026, name)
        self.assertEqual(row["tip_shift_mm"], 0.0)
        self.assertEqual(row["toe_width_delta_mm"], 0.0)
        self.assertEqual(row["tip_before"]["apex_x"], 150.014)
        self.assertEqual(row["tip_before"]["apex_y"], 3.071)
        self.assertAlmostEqual(row["tip_before"]["narrow_width_mm"], 14.576, places=3)
        self.assertEqual(row["neck_connected_before"], 9)
        self.assertEqual(row["neck_connected_after"], 9)
        self.assertAlmostEqual(row["leader_mm_before"], 261.3927929850413, places=6)
        self.assertAlmostEqual(row["leader_mm_after"], 256.1771440147074, places=6)
        self.assertAlmostEqual(row["neck_mm_before"], 292.6771816515015, places=6)
        self.assertAlmostEqual(row["neck_mm_after"], 282.5821156348891, places=6)
        self.assertGreater(row["leader_mm_after"], 0.95 * row["leader_mm_before"])
        self.assertGreater(row["neck_mm_after"], 0.95 * row["neck_mm_before"])
        sparse = row["sparse"]
        self.assertTrue(sparse["extrude_identical"])
        self.assertEqual(sparse["extrude_before"], 10846)
        self.assertEqual(sparse["extrude_after"], 10846)
        self.assertFalse(sparse["travel_identical"])
        print(
            "bond max_increase={0:.6f} mm arch_dev={1:.6f} heel_dev={2:.6f} "
            "forefoot_dev={3:.6f} tip_shift={4} width_delta={5} "
            "leader {6:.2f}->{7:.2f} neck {8:.2f}->{9:.2f}".format(
                bond["max_increase_mm"],
                curve["arch"]["max_deviation_mm"],
                curve["heel"]["max_deviation_mm"],
                curve["forefoot"]["max_deviation_mm"],
                row["tip_shift_mm"],
                row["toe_width_delta_mm"],
                row["leader_mm_before"],
                row["leader_mm_after"],
                row["neck_mm_before"],
                row["neck_mm_after"],
            ),
            flush=True,
        )

    def test_all_five_hardness_settings_and_the_region_pad(self):
        for percent, row in self.rows.items():
            pad = row["pad"]
            expect_out = self.engine.apexlight_sparse_mm3_per_mm(percent) / self.area
            expect_in = self.engine.apexlight_sparse_mm3_per_mm(pad) / self.area
            self.assertTrue(row["ok_before"] and row["ok_after"], percent)
            self.assertAlmostEqual(row["point_reduction_pct"], 74.57205963556046, places=6, msg=str(percent))
            self.assertAlmostEqual(row["wall_report"]["max_deviation_mm"], 0.024960524981142197, places=9)
            self.assertLess(row["wall_report"]["max_volume_deviation_pct"], 1e-9)
            self.assertLess(row["local_delta_outer"]["max_abs"], 0.0015, percent)
            self.assertLess(row["local_delta_inner"]["max_abs"], 0.0015, percent)
            self.assertAlmostEqual(row["bond"]["max_increase_mm"], 0.024834403316325693, places=9)
            self.assertEqual(row["filament_before"], row["filament_after"], percent)
            self.assertTrue(row["sparse"]["extrude_identical"], percent)
            self.assertEqual(row["tip_shift_mm"], 0.0, percent)
            self.assertEqual(row["toe_width_delta_mm"], 0.0, percent)
            self.assertEqual(row["neck_connected_before"], row["neck_connected_after"], percent)
            self.assertGreater(row["neck_connected_after"], 0, percent)
            self.assertEqual(row["region_before"], row["region_after"], percent)
            self.assertEqual(row["region_before"]["inside_n"], 422, percent)
            self.assertEqual(row["region_before"]["outside_n"], 429, percent)
            self.assertAlmostEqual(row["region_before"]["outside_p50"], expect_out, places=5, msg=str(percent))
            self.assertAlmostEqual(row["region_before"]["inside_p50"], expect_in, places=5, msg=str(percent))
            print(
                f"hardness {percent}% pad {pad}% "
                f"outer_dE/mm={row['local_delta_outer']['max_abs']:.6f} "
                f"inner_dE/mm={row['local_delta_inner']['max_abs']:.6f} "
                f"region_in={row['region_before']['inside_p50']:.5f} "
                f"region_out={row['region_before']['outside_p50']:.5f} "
                f"filament={row['filament_before']}",
                flush=True,
            )
