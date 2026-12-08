"""Substitute gyroid. This is not the original coupon equation.

f = sin(kx) cos(ky) + sin(ky) cos(kz) + sin(kz) cos(kx),
k = (2π/4.2) / PERIOD_SCALE. PERIOD_SCALE is 1 for the travel-only geometry.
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
    """Zero-contour segments inside the grid. `values` has shape (ny, nx).

    Same crossings as the cell loop: an exact zero is treated as -1e-12 inside
    that cell only, edges are visited bottom, right, top, left, and a four-edge
    cell is paired by the sign of the corner average. Cells are emitted in
    row-major order.
    """
    v00 = np.where(values[:-1, :-1] == 0.0, -1e-12, values[:-1, :-1])
    v10 = np.where(values[:-1, 1:] == 0.0, -1e-12, values[:-1, 1:])
    v11 = np.where(values[1:, 1:] == 0.0, -1e-12, values[1:, 1:])
    v01 = np.where(values[1:, :-1] == 0.0, -1e-12, values[1:, :-1])
    edge_b = (v00 * v10) < 0.0
    edge_r = (v10 * v11) < 0.0
    edge_t = (v11 * v01) < 0.0
    edge_l = (v01 * v00) < 0.0

    def _t(vp, vq):
        denom = vq - vp
        out = np.full(vp.shape, 0.5)
        ok = np.abs(denom) >= 1e-15
        np.divide(-vp, denom, out=out, where=ok)
        np.clip(out, 0.0, 1.0, out=out)
        return out

    x0 = xs[:-1]
    x1 = xs[1:]
    y0 = ys[:-1]
    y1 = ys[1:]
    tb = _t(v00, v10)
    tr = _t(v10, v11)
    tt = _t(v11, v01)
    tl = _t(v01, v00)
    pb_x = x0[None, :] + tb * (x1 - x0)[None, :]
    pb_y = np.broadcast_to(y0[:, None], tb.shape)
    pr_x = np.broadcast_to(x1[None, :], tr.shape)
    pr_y = y0[:, None] + tr * (y1 - y0)[:, None]
    pt_x = x1[None, :] + tt * (x0 - x1)[None, :]
    pt_y = np.broadcast_to(y1[:, None], tt.shape)
    pl_x = np.broadcast_to(x0[None, :], tl.shape)
    pl_y = y1[:, None] + tl * (y0 - y1)[:, None]
    count = edge_b.astype(np.int8) + edge_r.astype(np.int8) + edge_t.astype(np.int8) + edge_l.astype(np.int8)
    # Bit order is the edge order above: bottom, right, top, left.
    code = (
        edge_b.astype(np.uint8)
        + (edge_r.astype(np.uint8) << 1)
        + (edge_t.astype(np.uint8) << 2)
        + (edge_l.astype(np.uint8) << 3)
    )
    center = (v00 + v10 + v11 + v01) / 4.0
    positive = (count == 4) & (center > 0.0)
    negative = (count == 4) & (center <= 0.0)

    def _pairs(mask, x0, y0, x1, y1, seq):
        jj, ii = np.nonzero(mask)
        if len(jj) == 0:
            return np.empty((0, 7), dtype=np.float64)
        return np.column_stack(
            (
                jj.astype(np.float64),
                ii.astype(np.float64),
                np.full(len(jj), float(seq), dtype=np.float64),
                np.asarray(x0, dtype=np.float64)[jj, ii],
                np.asarray(y0, dtype=np.float64)[jj, ii],
                np.asarray(x1, dtype=np.float64)[jj, ii],
                np.asarray(y1, dtype=np.float64)[jj, ii],
            )
        )

    blocks = (
        _pairs(code == 3, pb_x, pb_y, pr_x, pr_y, 0),  # bottom-right
        _pairs(code == 5, pb_x, pb_y, pt_x, pt_y, 0),  # bottom-top
        _pairs(code == 9, pb_x, pb_y, pl_x, pl_y, 0),  # bottom-left
        _pairs(code == 6, pr_x, pr_y, pt_x, pt_y, 0),  # right-top
        _pairs(code == 10, pr_x, pr_y, pl_x, pl_y, 0),  # right-left
        _pairs(code == 12, pt_x, pt_y, pl_x, pl_y, 0),  # top-left
        _pairs(positive, pb_x, pb_y, pr_x, pr_y, 0),
        _pairs(positive, pt_x, pt_y, pl_x, pl_y, 1),
        _pairs(negative, pr_x, pr_y, pt_x, pt_y, 0),
        _pairs(negative, pl_x, pl_y, pb_x, pb_y, 1),
    )
    packed = np.concatenate([block for block in blocks if len(block)], axis=0) if any(len(block) for block in blocks) else np.empty((0, 7))
    if len(packed) == 0:
        return []
    # Same cell order as nonzero() on the row-major grid, and the same
    # segment order inside a four-edge cell.
    packed = packed[np.lexsort((packed[:, 2], packed[:, 1], packed[:, 0]))]
    return [
        ((float(row[3]), float(row[4])), (float(row[5]), float(row[6])))
        for row in packed
    ]


def _chain(segments, tol=1e-4):
    count = len(segments)
    if count == 0:
        return []

    def key(p):
        return (round(p[0] / tol), round(p[1] / tol))

    key_a = [None] * count
    key_b = [None] * count
    ends = {}
    for index, (start, end) in enumerate(segments):
        ka = key(start)
        kb = key(end)
        key_a[index] = ka
        key_b[index] = kb
        ends.setdefault(ka, []).append(index)
        ends.setdefault(kb, []).append(index)
    unused = [True] * count
    chains = []
    cursor = 0
    while cursor < count:
        while cursor < count and not unused[cursor]:
            cursor += 1
        if cursor >= count:
            break
        # Lowest unused index, the same segment min(unused) selected.
        start_index = cursor
        unused[start_index] = False
        forward = [segments[start_index][1]]
        backward = [segments[start_index][0]]
        for store, cur in ((forward, key_b[start_index]), (backward, key_a[start_index])):
            guard = 0
            while guard < count + 2:
                guard += 1
                nxt = None
                for cand in ends.get(cur, ()):
                    if unused[cand]:
                        nxt = cand
                        break
                if nxt is None:
                    break
                unused[nxt] = False
                if key_a[nxt] == cur:
                    store.append(segments[nxt][1])
                    cur = key_b[nxt]
                else:
                    store.append(segments[nxt][0])
                    cur = key_a[nxt]
        pts = list(reversed(backward)) + forward
        cleaned = [pts[0]]
        for point in pts[1:]:
            if abs(point[0] - cleaned[-1][0]) > tol or abs(point[1] - cleaned[-1][1]) > tol:
                cleaned.append(point)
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
    count = len(points)
    keep = bytearray(count)
    keep[0] = 1
    keep[count - 1] = 1

    def rec(start, end):
        ax, ay = points[start]
        bx, by = points[end]
        best = 0.0
        best_i = None
        for index in range(start + 1, end):
            px, py = points[index]
            dx, dy = bx - ax, by - ay
            length = math.hypot(dx, dy)
            if length < 1e-12:
                dist = math.hypot(px - ax, py - ay)
            else:
                dist = abs(dy * px - dx * py + bx * ay - by * ax) / length
            if dist > best:
                best = dist
                best_i = index
        if best_i is not None and best > eps:
            keep[best_i] = 1
            rec(start, best_i)
            rec(best_i, end)

    rec(0, count - 1)
    return [points[index] for index in range(count) if keep[index]]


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
# PERIOD_SCALE 1 keeps the travel-only geometry (the c5c38f86 extrusions).
# A density build sets PERIOD_SCALE for that process only, against V3 volume.
# LEVEL shifts the isosurface off zero. The 99.385995% lock is not a density floor.
PERIOD_SCALE = 1.0
LEVEL = 0.0


def gyroid_chains(rect, machine_z, step=0.25, k=None, level=None, *, anchor_rectangle=True):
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
        anchored = _anchor(chain, rect) if anchor_rectangle else chain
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
