"""Measurements that the Phase 1 delivery check can reproduce.

Adjacent gyroid overlap uses every other emitted sparse segment against the
next sparse layer, which is the sample set that measures 14406 of 14495 on
the c5c38f86 candidate. A lowered cutoff of 0.993770 is not used.
"""

import math
import re

BASE_POSITIVE = 14406
BASE_SAMPLES = 14495
BASE_FRACTION = BASE_POSITIVE / BASE_SAMPLES  # 0.9938599517074853
MEDIAN_MIN_MM = 0.717238


def seg_dist(a, b, c, d) -> float:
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


def required_positive(n_samples: int) -> int:
    """Smallest positive count that does not accept a fraction below the baseline."""
    if n_samples <= 0:
        return 1
    return math.ceil(n_samples * BASE_POSITIVE / BASE_SAMPLES - 1e-9)


def feature_account(text: str) -> dict:
    """Deposited length, filament, and bead volume by ;TYPE: feature.

    Volume is bead_area(width) * in-plane length. Filament is the positive E
    words on those moves. Travel length is non-extruding XY motion.
    """
    from extrusion import bead_area

    totals = {}
    feature = None
    width = None
    x = y = None
    travel = 0.0
    time_s = 0.0
    for line in text.splitlines():
        if line.startswith(";TYPE:"):
            feature = line.split(":", 1)[1].strip()
            continue
        if line.startswith(";WIDTH:"):
            width = float(line.split(":")[1])
            continue
        cmd = line.split(";")[0].strip()
        if not cmd.startswith("G1"):
            continue
        axes = {
            m.group(1): float(m.group(2))
            for m in re.finditer(r"([XYZEF])(-?(?:\d+\.?\d*|\.\d+))", cmd)
        }
        if x is None:
            x, y = axes.get("X", x), axes.get("Y", y)
            continue
        x1, y1 = axes.get("X", x), axes.get("Y", y)
        length = math.hypot((x1 or x) - x, (y1 or y) - y)
        feed = axes.get("F")
        if feed and length > 0:
            time_s += length / (feed / 60.0)
        extrusion = axes.get("E") or 0.0
        if extrusion > 0.01 and feature and width:
            row = totals.setdefault(feature, {"length_mm": 0.0, "filament_mm": 0.0, "volume_mm3": 0.0, "segments": 0})
            row["length_mm"] += length
            row["filament_mm"] += extrusion
            row["volume_mm3"] += length * bead_area(width)
            row["segments"] += 1
        elif extrusion <= 0.01 and length > 0 and "Z" not in axes:
            travel += length
        x, y = x1, y1
    return {"features": totals, "travel_mm": travel, "move_time_s": time_s}


def emitted_adjacent(text: str) -> dict:
    layers = []
    current = None
    x = y = None
    feature = None
    width = None
    for line in text.splitlines():
        if line.startswith(";LAYER_CHANGE"):
            current = []
            layers.append(current)
            feature = None
            continue
        if line.startswith("; filament end gcode"):
            break
        if line.startswith(";TYPE:"):
            feature = line.split(":", 1)[1].strip()
            continue
        if line.startswith(";WIDTH:"):
            width = float(line.split(":")[1])
            continue
        if current is None:
            continue
        cmd = line.split(";")[0].strip()
        if not cmd.startswith("G1"):
            continue
        axes = {
            m.group(1): float(m.group(2))
            for m in re.finditer(r"([XYZEF])(-?(?:\d+\.?\d*|\.\d+))", cmd)
        }
        if x is None:
            x, y = axes.get("X", x), axes.get("Y", y)
            continue
        x1, y1 = axes.get("X", x), axes.get("Y", y)
        extrusion = axes.get("E") or 0.0
        if extrusion > 0.01 and feature == "Sparse infill" and width:
            current.append(((x, y), (x1, y1), width))
        x, y = x1, y1
    values = []
    for left, right in zip(layers, layers[1:]):
        if not left or not right:
            continue
        for index, (a, b, w_left) in enumerate(left):
            if index % 2:
                continue
            ax0, ax1 = (a[0], b[0]) if a[0] <= b[0] else (b[0], a[0])
            ay0, ay1 = (a[1], b[1]) if a[1] <= b[1] else (b[1], a[1])
            best = None
            w_right = None
            for c, d, w in right:
                if ax1 < min(c[0], d[0]) - 12 or max(c[0], d[0]) < ax0 - 12:
                    continue
                if ay1 < min(c[1], d[1]) - 12 or max(c[1], d[1]) < ay0 - 12:
                    continue
                dist = seg_dist(a, b, c, d)
                if best is None or dist < best:
                    best, w_right = dist, w
            if best is None:
                continue
            values.append((w_left + w_right) / 2.0 - best)
    if not values:
        return {"samples": 0, "positive": 0, "fraction": None, "median_mm": None}
    ordered = sorted(values)
    positive = sum(1 for v in values if v > 0.0)
    return {
        "samples": len(values),
        "positive": positive,
        "fraction": positive / len(values),
        "median_mm": ordered[len(ordered) // 2],
    }


def _axes(cmd: str) -> dict:
    return {
        m.group(1): float(m.group(2))
        for m in re.finditer(r"([XYZEF])(-?(?:\d+\.?\d*|\.\d+))", cmd.split(";")[0])
    }


def motion_totals(text: str) -> dict:
    """Kinematic sum. Feedrate is modal. This is not the V3 footer time.

    Travel distance is the in-plane length of non-extruding moves. Move time
    includes extrusion, travel, bare Z, and filament-only retracts.
    """
    x = y = z = None
    feed = None
    travel = 0.0
    time_s = 0.0
    filament = 0.0
    for line in text.splitlines():
        cmd = line.split(";")[0].strip()
        if not cmd.startswith("G1") and not cmd.startswith("G0"):
            continue
        axes = _axes(cmd)
        if "F" in axes:
            feed = axes["F"]
        if x is None:
            x, y, z = axes.get("X", x), axes.get("Y", y), axes.get("Z", z)
            continue
        x1, y1, z1 = axes.get("X", x), axes.get("Y", y), axes.get("Z", z)
        dxy = math.hypot((x1 or 0) - (x or 0), (y1 or 0) - (y or 0))
        dz = abs((z1 or 0) - (z or 0)) if z is not None and z1 is not None else 0.0
        extrusion = axes.get("E") or 0.0
        if extrusion > 0.01:
            filament += extrusion
        elif dxy > 0:
            travel += dxy
        length = math.hypot(dxy, dz)
        if length < 1e-9 and abs(extrusion) > 0:
            length = abs(extrusion)
        if feed and length > 0:
            time_s += length / (feed / 60.0)
        x, y, z = x1, y1, z1
    return {"travel_mm": travel, "move_time_s": time_s, "filament_mm": filament}


def extrusion_keys(text: str) -> list:
    """Order-independent extrusion identity: undirected segment, width, E, feature."""
    feature = None
    width = None
    x = y = None
    keys = []
    for line in text.splitlines():
        if line.startswith(";TYPE:"):
            feature = line.split(":", 1)[1].strip()
            continue
        if line.startswith(";WIDTH:"):
            width = float(line.split(":")[1])
            continue
        cmd = line.split(";")[0].strip()
        if not cmd.startswith("G1"):
            continue
        axes = _axes(cmd)
        if x is None:
            x, y = axes.get("X", x), axes.get("Y", y)
            continue
        x1, y1 = axes.get("X", x), axes.get("Y", y)
        extrusion = axes.get("E") or 0.0
        if extrusion > 0.01 and feature and width and x is not None:
            a = (round(x, 3), round(y, 3))
            b = (round(x1, 3), round(y1, 3))
            keys.append((tuple(sorted((a, b))), round(width, 5), round(extrusion, 5), feature))
        x, y = x1, y1
    return keys


def sparse_chain_count(text: str) -> int:
    feature = None
    x = y = None
    chains = 0
    in_chain = False
    for line in text.splitlines():
        if line.startswith(";TYPE:"):
            feature = line.split(":", 1)[1].strip()
            continue
        if line.startswith(";LAYER_CHANGE"):
            in_chain = False
            continue
        cmd = line.split(";")[0].strip()
        if not cmd.startswith("G1"):
            continue
        axes = _axes(cmd)
        if x is None:
            x, y = axes.get("X", x), axes.get("Y", y)
            continue
        x1, y1 = axes.get("X", x), axes.get("Y", y)
        extrusion = axes.get("E") or 0.0
        moved = abs((x1 or 0) - (x or 0)) > 1e-6 or abs((y1 or 0) - (y or 0)) > 1e-6
        if extrusion > 0.01 and feature == "Sparse infill" and moved:
            if not in_chain:
                chains += 1
                in_chain = True
        elif moved or (extrusion < -0.01):
            in_chain = False
        x, y = x1, y1
    return chains


def same_layer_interior_contact(text: str) -> dict:
    """Independent interior-travel contact.

    Non-extruding, non-Z moves. 0.15 mm trimmed at each end, sampled every
    0.05 mm. A sample counts when it is within w/2 of an already deposited
    same-layer bead that is not a belt bead. A move counts when that length
    is greater than 0.05 mm. Belt beads are both endpoints within 0.02 mm of
    Y=0.090, |dX| > 0.2, |dY| < 0.05.
    """
    from travel_route import interior_contact_length

    x = y = z = None
    feature = None
    width = None
    beads = []
    count = 0
    longest = 0.0
    for line in text.splitlines():
        if line.startswith(";LAYER_CHANGE"):
            beads = []
            feature = None
            continue
        if line.startswith(";TYPE:"):
            feature = line.split(":", 1)[1].strip()
            continue
        if line.startswith(";WIDTH:"):
            width = float(line.split(":")[1])
            continue
        cmd = line.split(";")[0].strip()
        if not cmd.startswith("G1") and not cmd.startswith("G0"):
            continue
        axes = _axes(cmd)
        if x is None:
            x = axes.get("X", x)
            y = axes.get("Y", y)
            z = axes.get("Z", z)
            continue
        x1, y1, z1 = axes.get("X", x), axes.get("Y", y), axes.get("Z", z)
        extrusion = axes.get("E") or 0.0
        z_change = z is not None and z1 is not None and abs(z1 - z) > 1e-6 and "Z" in axes
        moved = abs(x1 - x) > 1e-6 or abs(y1 - y) > 1e-6
        # A positive E with a known position is a bead even when XY does not
        # move. The unretract at the seam is that case, and the independent
        # count includes the departure from it.
        if extrusion > 0.01 and width and feature != "Custom":
            belt = (
                abs(y - 0.090) <= 0.020
                and abs(y1 - 0.090) <= 0.020
                and abs(x1 - x) > 0.2
                and abs(y1 - y) < 0.05
            )
            if not belt:
                beads.append((x, y, x1, y1, width))
        elif extrusion <= 0.01 and moved and not z_change:
            hit = interior_contact_length(x, y, x1, y1, beads)
            if hit > 0.050:
                count += 1
                longest = max(longest, hit)
        x, y, z = x1, y1, z1
    return {"count": count, "longest_mm": longest}
