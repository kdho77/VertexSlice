"""Substitute gyroid. This is not the original coupon equation.

f = sin(kx) cos(ky) + sin(ky) cos(kz) + sin(kz) cos(kx),
k = (2π/4.2) / PERIOD_SCALE. PERIOD_SCALE is 1.05, so the repeat is 4.41 mm.
Evaluated at part coordinates (x, y_along, z_height). The phase is the
point's own height. It is not a layer index applied at a fixed height.
"""

import math

import numpy as np

from constants import GYROID_K, X_OFFSET, q3
from slice import part_point


def field(machine_x, machine_y, machine_z, k=GYROID_K):
    x, y, z = part_point(machine_x, machine_y, machine_z)
    return (
        math.sin(k * x) * math.cos(k * y)
        + math.sin(k * y) * math.cos(k * z)
        + math.sin(k * z) * math.cos(k * x)
    )


def _linspace_closed(a, b, step):
    if b < a:
        a, b = b, a
    n = max(1, int(math.ceil((b - a) / step)))
    return np.linspace(a, b, n + 1)


def _interp(p, q, vp, vq):
    denom = vq - vp
    t = 0.5 if abs(denom) < 1e-15 else float(np.clip(-vp / denom, 0.0, 1.0))
    return (p[0] + t * (q[0] - p[0]), p[1] + t * (q[1] - p[1]))


def marching_squares(xs, ys, values):
    """Zero-contour segments inside the grid. `values` has shape (ny, nx)."""
    segs = []
    ny, nx = values.shape
    for j in range(ny - 1):
        for i in range(nx - 1):
            corners = (
                (xs[i], ys[j], values[j, i]),
                (xs[i + 1], ys[j], values[j, i + 1]),
                (xs[i + 1], ys[j + 1], values[j + 1, i + 1]),
                (xs[i], ys[j + 1], values[j + 1, i]),
            )
            crosses = []
            for a, b in ((0, 1), (1, 2), (2, 3), (3, 0)):
                va, vb = corners[a][2], corners[b][2]
                if va == 0.0:
                    va = -1e-12
                if vb == 0.0:
                    vb = -1e-12
                if va * vb < 0.0:
                    crosses.append(_interp(corners[a], corners[b], va, vb))
            if len(crosses) == 2:
                segs.append((crosses[0], crosses[1]))
            elif len(crosses) == 4:
                center = sum(c[2] for c in corners) / 4.0
                if center > 0.0:
                    segs.append((crosses[0], crosses[1]))
                    segs.append((crosses[2], crosses[3]))
                else:
                    segs.append((crosses[1], crosses[2]))
                    segs.append((crosses[3], crosses[0]))
    return segs


def _chain(segments, tol=1e-4):
    def key(p):
        return (round(p[0] / tol), round(p[1] / tol))

    unused = set(range(len(segments)))
    ends = {}
    for i, (a, b) in enumerate(segments):
        ends.setdefault(key(a), []).append(i)
        ends.setdefault(key(b), []).append(i)

    def other(i, k):
        a, b = segments[i]
        if key(a) == k:
            return b, key(b)
        return a, key(a)

    chains = []
    while unused:
        i0 = min(unused)
        a, b = segments[i0]
        unused.remove(i0)
        forward = [b]
        backward = [a]
        # walk both directions
        for store, start in ((forward, key(b)), (backward, key(a))):
            cur = start
            guard = 0
            while guard < len(segments) + 2:
                guard += 1
                cands = [i for i in ends.get(cur, []) if i in unused]
                if not cands:
                    break
                nxt = cands[0]
                unused.remove(nxt)
                p, nxt_key = other(nxt, cur)
                store.append(p)
                cur = nxt_key
        pts = list(reversed(backward)) + forward
        # drop consecutive duplicates
        cleaned = [pts[0]]
        for p in pts[1:]:
            if abs(p[0] - cleaned[-1][0]) > tol or abs(p[1] - cleaned[-1][1]) > tol:
                cleaned.append(p)
        if len(cleaned) >= 2:
            chains.append(cleaned)
    return chains


def _dist_to_boundary(x, y, rect):
    xmin, ymin, xmax, ymax = rect
    return min(x - xmin, xmax - x, y - ymin, ymax - y)


def _nearest_boundary(x, y, rect):
    xmin, ymin, xmax, ymax = rect
    options = (
        (xmin, y, x - xmin),
        (xmax, y, xmax - x),
        (x, ymin, y - ymin),
        (x, ymax, ymax - y),
    )
    bx, by, _ = min(options, key=lambda item: item[2])
    return (q3(bx), q3(by))


def _decimate(points, eps):
    if len(points) <= 3:
        return points
    def rec(a, b):
        ax, ay = points[a]
        bx, by = points[b]
        best = 0.0
        best_i = None
        for i in range(a + 1, b):
            px, py = points[i]
            # distance from point to the chord
            dx, dy = bx - ax, by - ay
            length = math.hypot(dx, dy)
            if length < 1e-12:
                dist = math.hypot(px - ax, py - ay)
            else:
                dist = abs(dy * px - dx * py + bx * ay - by * ax) / length
            if dist > best:
                best = dist
                best_i = i
        if best_i is not None and best > eps:
            return rec(a, best_i) + rec(best_i, b)[1:]
        return [points[a], points[b]]
    return rec(0, len(points) - 1)


def _anchor(chain, rect):
    """Make the chain's closest point lie on the anchor rectangle."""
    dists = [_dist_to_boundary(x, y, rect) for x, y in chain]
    nearest = min(range(len(dists)), key=lambda i: dists[i])
    if dists[nearest] <= 1e-3:
        return chain
    bx, by = _nearest_boundary(*chain[nearest], rect)
    # Spur out and back so a closed loop stays a single chain and ends anchored.
    return chain[: nearest + 1] + [(bx, by)] + chain[nearest:]


def clip_rect(inner, gap):
    xmin, ymin, xmax, ymax = inner
    return (xmin + gap, ymin + gap, xmax - gap, ymax - gap)


# Density knobs. The substitute period is not the original gyroid.
# PERIOD_SCALE > 1 lengthens the repeat. LEVEL shifts the isosurface off zero.
# 1.05 is the largest 0.01 step that still clears the adjacent median floor
# (0.717238 mm) and the exact positive-sample floor. 1.06 misses that floor
# by one sample. Longer repeats move volume further toward V3 and miss the median.
PERIOD_SCALE = 1.05
LEVEL = 0.0


def gyroid_chains(rect, machine_z, step=0.25, k=None, level=None):
    """Polylines of the substitute gyroid inside `rect` (xmin, ymin, xmax, ymax).

    Each returned chain touches the rectangle boundary, which is the anchor
    curve one bead-overlap inside the inner wall.
    """
    if k is None:
        k = GYROID_K / PERIOD_SCALE
    if level is None:
        level = LEVEL
    xmin, ymin, xmax, ymax = rect
    if xmax - xmin < 0.2 or ymax - ymin < 0.05:
        return []
    xs = _linspace_closed(xmin, xmax, step)
    ys = _linspace_closed(ymin, ymax, step)
    # Evaluate on the grid. Y and Z are machine coordinates of this layer.
    xg = xs[None, :]
    yg = ys[:, None]
    x = xg - X_OFFSET
    z = yg / math.sqrt(2.0)
    y = machine_z - z
    values = (
        np.sin(k * x) * np.cos(k * y)
        + np.sin(k * y) * np.cos(k * z)
        + np.sin(k * z) * np.cos(k * x)
        - level
    )
    segments = marching_squares(xs, ys, values)
    chains = []
    for chain in _chain(segments):
        anchored = _anchor(chain, rect)
        decimated = _decimate(anchored, 0.03)
        rounded = [(q3(px), q3(py)) for px, py in decimated]
        cleaned = [rounded[0]]
        for p in rounded[1:]:
            if p != cleaned[-1]:
                cleaned.append(p)
        if len(cleaned) >= 2:
            chains.append(cleaned)
    chains.sort(key=lambda c: (min(p[0] for p in c), min(p[1] for p in c), c[0][0], c[0][1]))
    return chains
