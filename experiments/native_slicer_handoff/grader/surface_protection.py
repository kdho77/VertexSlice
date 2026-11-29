#!/usr/bin/env python3
"""Independent STL-trajectory surface-protection validator.

Geometry comes from the insole STL and from the G-code under test.
This module does not import the slicer engine, does not route travel,
and does not modify the production gate.

Belt frame, measured on ApexCore_Single_Insole.stl against the
physically failed print's outer walls (see SURFACE_PROTECTION_VALIDATOR.md):

    stl_y = machine_X - 140
    stl_z = machine_Y / sqrt(2)
    K     = (max(stl_x - stl_z) - 0.55) - (machine_Z - 0.651)
    plane stl_x - stl_z = K

Outer-wall centerlines sit about half a 0.99 mm bead inside that
cross-section on every layer. The permitted region is an inward offset
of 1.5 measured wall-widths where the section is thick enough, and a
boundary band remains forbidden where it is not.
"""

from __future__ import annotations

import hashlib
import math
import re
from collections import defaultdict
from pathlib import Path

import numpy as np

SQRT2 = math.sqrt(2.0)
Z0_MM = 0.651
ORIGIN_DELTA_MM = 0.55
MACHINE_X_OF_STL_Y0 = 140.0
SEAM_X = 140.0
SEAM_Y = 0.090
SEAM_Y_TOL = 0.030
SEAM_HOP_MAX_MM = 2.0
ACCESS_CAP_MM = 2.0
ACCESS_INWARD_MM = 0.20
CONTACT_MM = 0.02
OFFSET_FACTOR = 1.5
THIN_FLOOR_MM = 0.25
FRAME_MEDIAN_MAX_MM = 0.75
FRAME_WITHIN_MM = 1.00
FRAME_WITHIN_FRAC = 0.95
NEAR_BANDS_MM = (0.05, 0.25, 0.50, 1.00)
CHAIN_TOL_MM = 1e-4
CLEARANCE_GRID_MM = 0.50

_AXIS = re.compile(r"([XYZEF])(-?\d+\.?\d*)")
_WIDTH = re.compile(r";WIDTH:(-?\d+\.?\d*)")


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _cross(u, v) -> float:
    return float(u[0] * v[1] - u[1] * v[0])


def _merge_intervals(spans: list[tuple[float, float]], eps: float = 1e-9) -> list[tuple[float, float]]:
    if not spans:
        return []
    spans = sorted((max(0.0, a), min(1.0, b)) for a, b in spans if b - a > eps)
    if not spans:
        return []
    out = [list(spans[0])]
    for a, b in spans[1:]:
        if a <= out[-1][1] + eps:
            out[-1][1] = max(out[-1][1], b)
        else:
            out.append([a, b])
    return [(a, b) for a, b in out if b - a > eps]


def _interval_measure(spans: list[tuple[float, float]]) -> float:
    return float(sum(b - a for a, b in spans))


def _linear_in_range(c0: float, c1: float, lo: float, hi: float) -> list[tuple[float, float]]:
    """t in [0, 1] with lo <= c0 + t*c1 <= hi."""
    if abs(c1) < 1e-15:
        return [(0.0, 1.0)] if lo - 1e-12 <= c0 <= hi + 1e-12 else []
    t0 = (lo - c0) / c1
    t1 = (hi - c0) / c1
    a, b = (t0, t1) if t0 <= t1 else (t1, t0)
    a = max(0.0, a)
    b = min(1.0, b)
    return [(a, b)] if b - a > 1e-15 else []


def _abs_le(c0: float, c1: float, limit: float) -> list[tuple[float, float]]:
    return _linear_in_range(c0, c1, -limit, limit)


def _quadratic_le(aa: float, bb: float, cc: float) -> list[tuple[float, float]]:
    """t in [0, 1] with aa*t^2 + bb*t + cc <= 0. aa >= 0."""
    if aa < 1e-18:
        if abs(bb) < 1e-18:
            return [(0.0, 1.0)] if cc <= 1e-12 else []
        # bb*t + cc <= 0
        root = -cc / bb
        if bb > 0:
            return [(0.0, min(1.0, root))] if root > 0 else []
        return [(max(0.0, root), 1.0)] if root < 1 else []
    disc = bb * bb - 4.0 * aa * cc
    if disc < 0:
        return []
    root = math.sqrt(disc)
    t_lo = (-bb - root) / (2.0 * aa)
    t_hi = (-bb + root) / (2.0 * aa)
    a = max(0.0, t_lo)
    b = min(1.0, t_hi)
    return [(a, b)] if b - a > 1e-15 else []


def _intersect(a: list[tuple[float, float]], b: list[tuple[float, float]]) -> list[tuple[float, float]]:
    out = []
    for a0, a1 in a:
        for b0, b1 in b:
            lo, hi = max(a0, b0), min(a1, b1)
            if hi - lo > 1e-15:
                out.append((lo, hi))
    return out


def _dist_point_seg(p, c, d) -> float:
    e = d - c
    ee = float(np.dot(e, e))
    if ee < 1e-18:
        return float(np.linalg.norm(p - c))
    u = float(np.clip(np.dot(p - c, e) / ee, 0.0, 1.0))
    return float(np.linalg.norm(p - (c + u * e)))


def _near_edge_intervals(a, b, c, d, radius: float) -> list[tuple[float, float]]:
    """Parameter intervals of AB whose distance to segment CD is <= radius."""
    v = b - a
    e = d - c
    vv = float(np.dot(v, v))
    ee = float(np.dot(e, e))
    if vv < 1e-18:
        return [(0.0, 1.0)] if _dist_point_seg(a, c, d) <= radius + 1e-9 else []
    spans: list[tuple[float, float]] = []
    if ee >= 1e-18:
        u0 = float(np.dot(a - c, e) / ee)
        u1 = float(np.dot(v, e) / ee)
        elen = math.sqrt(ee)
        c0 = _cross(a - c, e)
        c1 = _cross(v, e)
        interior = _intersect(_linear_in_range(u0, u1, 0.0, 1.0), _abs_le(c0, c1, radius * elen))
        spans.extend(interior)
        # Voronoi caps of the two endpoints.
        for point, side in ((c, "start"), (d, "end")):
            w = a - point
            # |w + t v|^2 <= r^2
            quad = _quadratic_le(vv, 2.0 * float(np.dot(w, v)), float(np.dot(w, w)) - radius * radius)
            if side == "start":
                region = _linear_in_range(u0, u1, -1e9, 0.0)
            else:
                region = _linear_in_range(u0, u1, 1.0, 1e9)
            spans.extend(_intersect(quad, region))
    else:
        w = a - c
        spans.extend(_quadratic_le(vv, 2.0 * float(np.dot(w, v)), float(np.dot(w, w)) - radius * radius))
    return _merge_intervals(spans)


class Mesh:
    def __init__(self, triangles: np.ndarray):
        self.triangles = triangles
        xz = triangles[:, :, 0] - triangles[:, :, 2]
        self.xmz_max = float(xz.max())
        self.xmz_min = float(xz.min())

    @classmethod
    def load(cls, path: Path) -> "Mesh":
        data = Path(path).read_bytes()
        count = int.from_bytes(data[80:84], "little")
        dtype = np.dtype([("n", "<f4", 3), ("v", "<f4", (3, 3)), ("a", "<u2")])
        triangles = np.frombuffer(data[84:84 + 50 * count], dtype=dtype)["v"].astype(np.float64)
        return cls(triangles)

    def plane_k(self, machine_z: float) -> float:
        return (self.xmz_max - ORIGIN_DELTA_MM) - (machine_z - Z0_MM)

    def _segments(self, values_a: np.ndarray, values_b: np.ndarray, level: float, axes: tuple[int, int]):
        denom = values_a - values_b
        t = np.divide(values_a - level, denom, out=np.zeros_like(values_a), where=np.abs(denom) > 1e-12)
        ok = ((values_a - level) * (values_b - level) < 0.0) & (t >= 0.0) & (t <= 1.0)
        hits: dict[int, list] = defaultdict(list)
        ii, ee = np.where(ok)
        if len(ii) == 0:
            return None, None
        tt = t[ok]
        for ti, ei, tv in zip(ii, ee, tt):
            point = self.triangles[ti, ei] * (1.0 - tv) + np.roll(self.triangles[ti], -1, axis=0)[ei] * tv
            hits[int(ti)].append(point)
        starts = []
        ends = []
        for points in hits.values():
            if len(points) >= 2:
                starts.append((points[0][axes[0]], points[0][axes[1]]))
                ends.append((points[1][axes[0]], points[1][axes[1]]))
        if not starts:
            return None, None
        return np.asarray(starts, dtype=np.float64), np.asarray(ends, dtype=np.float64)

    def slice_belt(self, machine_z: float):
        level = self.plane_k(machine_z)
        xz_a = self.triangles[:, :, 0] - self.triangles[:, :, 2]
        xz_b = np.roll(self.triangles, -1, axis=1)[:, :, 0] - np.roll(self.triangles, -1, axis=1)[:, :, 2]
        return self._segments(xz_a, xz_b, level, (1, 2))

    def slice_horizontal(self, stl_z: float):
        return self._segments(self.triangles[:, :, 2], np.roll(self.triangles, -1, axis=1)[:, :, 2], stl_z, (0, 1))

    def slice_belt_k(self, level: float):
        xz_a = self.triangles[:, :, 0] - self.triangles[:, :, 2]
        xz_b = np.roll(self.triangles, -1, axis=1)[:, :, 0] - np.roll(self.triangles, -1, axis=1)[:, :, 2]
        return self._segments(xz_a, xz_b, level, (1, 2))


def chain_loops(starts: np.ndarray, ends: np.ndarray, tol: float = CHAIN_TOL_MM) -> list[np.ndarray]:
    """Closed loops from a degree-2 slice graph. Coordinates stay in millimetres."""
    if starts is None or len(starts) == 0:
        return []

    def key(point):
        return (int(round(point[0] / tol)), int(round(point[1] / tol)))

    xy: dict[tuple[int, int], np.ndarray] = {}
    adj: dict[tuple[int, int], list[tuple[int, int]]] = defaultdict(list)
    for a, b in zip(starts, ends):
        ka, kb = key(a), key(b)
        if ka == kb:
            continue
        xy.setdefault(ka, np.asarray(a, dtype=np.float64))
        xy.setdefault(kb, np.asarray(b, dtype=np.float64))
        adj[ka].append(kb)
        adj[kb].append(ka)
    used: set[tuple[tuple[int, int], tuple[int, int]]] = set()
    loops = []
    for start in list(adj):
        for nxt in adj[start]:
            directed = (start, nxt)
            if directed in used:
                continue
            loop_keys = [start]
            prev, cur = start, nxt
            used.add(directed)
            used.add((nxt, start))
            guard = 0
            while cur != start and guard <= len(adj) + 2:
                loop_keys.append(cur)
                nbrs = [n for n in adj[cur] if n != prev]
                if not nbrs:
                    break
                nxt2 = nbrs[0]
                used.add((cur, nxt2))
                used.add((nxt2, cur))
                prev, cur = cur, nxt2
                guard += 1
            if cur == start and len(loop_keys) >= 3:
                loops.append(np.vstack([xy[k] for k in loop_keys]))
    return loops


def polygon_area(loop: np.ndarray) -> float:
    x, y = loop[:, 0], loop[:, 1]
    return 0.5 * float(np.sum(x * np.roll(y, -1) - np.roll(x, -1) * y))


def orient_ccw(loop: np.ndarray) -> np.ndarray:
    if polygon_area(loop) < 0:
        return loop[::-1].copy()
    return loop


class Section:
    """One STL cross-section as closed loops, plus the travel rules on it."""

    def __init__(self, loops: list[np.ndarray]):
        kept = []
        for loop in loops:
            if len(loop) < 3:
                continue
            if abs(polygon_area(loop)) < 0.05:
                continue
            kept.append(orient_ccw(loop))
        self.loops = kept
        if kept:
            self.edge_a = np.vstack([loop for loop in kept])
            self.edge_b = np.vstack([np.roll(loop, -1, axis=0) for loop in kept])
        else:
            self.edge_a = np.zeros((0, 2))
            self.edge_b = np.zeros((0, 2))
        self.max_clearance = 0.0
        self.required = THIN_FLOOR_MM
        self._grid_ready = False
        self._index = {}
        self._cell = 2.0
        if len(self.edge_a):
            for index, (p, q) in enumerate(zip(self.edge_a, self.edge_b)):
                lo = np.minimum(p, q)
                hi = np.maximum(p, q)
                ix0, iy0 = int(np.floor(lo[0] / self._cell)), int(np.floor(lo[1] / self._cell))
                ix1, iy1 = int(np.floor(hi[0] / self._cell)), int(np.floor(hi[1] / self._cell))
                for ix in range(ix0, ix1 + 1):
                    for iy in range(iy0, iy1 + 1):
                        self._index.setdefault((ix, iy), []).append(index)

    def edges_near(self, a: np.ndarray, b: np.ndarray, pad: float):
        if self.empty:
            return self.edge_a, self.edge_b
        lo = np.minimum(a, b) - pad
        hi = np.maximum(a, b) + pad
        ix0, iy0 = int(np.floor(lo[0] / self._cell)), int(np.floor(lo[1] / self._cell))
        ix1, iy1 = int(np.floor(hi[0] / self._cell)), int(np.floor(hi[1] / self._cell))
        ids = []
        for ix in range(ix0, ix1 + 1):
            for iy in range(iy0, iy1 + 1):
                ids.extend(self._index.get((ix, iy), ()))
        if not ids:
            return self.edge_a[:0], self.edge_b[:0]
        ids = np.unique(np.asarray(ids, dtype=np.int32))
        return self.edge_a[ids], self.edge_b[ids]

    @property
    def empty(self) -> bool:
        return len(self.loops) == 0

    def ensure_clearance(self, offset: float) -> float:
        if self._grid_ready:
            return self.max_clearance
        self._grid_ready = True
        if self.empty:
            return 0.0
        mins = self.edge_a.min(axis=0)
        maxs = self.edge_a.max(axis=0)
        xs = np.arange(mins[0], maxs[0] + CLEARANCE_GRID_MM, CLEARANCE_GRID_MM)
        ys = np.arange(mins[1], maxs[1] + CLEARANCE_GRID_MM, CLEARANCE_GRID_MM)
        if len(xs) == 0 or len(ys) == 0:
            return 0.0
        gx, gy = np.meshgrid(xs, ys)
        pts = np.column_stack([gx.ravel(), gy.ravel()])
        inside = self.inside_many(pts)
        if not np.any(inside):
            self.max_clearance = 0.0
        else:
            dist = self.distance_many(pts[inside])
            self.max_clearance = float(dist.max()) if len(dist) else 0.0
        self.required = _required(self.max_clearance, offset)
        return self.max_clearance

    def inside_many(self, pts: np.ndarray) -> np.ndarray:
        if self.empty or len(pts) == 0:
            return np.zeros(len(pts), dtype=bool)
        x = pts[:, 0][:, None]
        y = pts[:, 1][:, None]
        y0 = self.edge_a[:, 1][None, :]
        y1 = self.edge_b[:, 1][None, :]
        x0 = self.edge_a[:, 0][None, :]
        x1 = self.edge_b[:, 0][None, :]
        straddles = (y0 > y) != (y1 > y)
        # Avoid division by zero on horizontal edges; they do not straddle.
        dy = y1 - y0
        with np.errstate(divide="ignore", invalid="ignore"):
            xhit = (y - y0) / dy * (x1 - x0) + x0
        xhit = np.where(np.abs(dy) > 1e-15, xhit, x0)
        hits = straddles & (xhit > x)
        return (hits.sum(axis=1) % 2) == 1

    def distance_many(self, pts: np.ndarray) -> np.ndarray:
        if self.empty or len(pts) == 0:
            return np.full(len(pts), 1e6)
        best = np.full(len(pts), 1e9)
        ab = self.edge_b - self.edge_a
        lab2 = np.einsum("ij,ij->i", ab, ab) + 1e-18
        step = 64
        for j0 in range(0, len(pts), step):
            chunk = pts[j0:j0 + step]
            rel = chunk[:, None, :] - self.edge_a[None, :, :]
            t = np.clip(np.einsum("ijk,jk->ij", rel, ab) / lab2, 0.0, 1.0)
            proj = self.edge_a[None, :, :] + ab[None, :, :] * t[:, :, None]
            dist = np.sqrt(np.einsum("ijk,ijk->ij", proj - chunk[:, None, :], proj - chunk[:, None, :]))
            best[j0:j0 + step] = dist.min(axis=1)
        return best

    def distance_one(self, point: np.ndarray) -> float:
        return float(self.distance_many(point.reshape(1, 2))[0])

    def inside_one(self, point: np.ndarray) -> bool:
        return bool(self.inside_many(point.reshape(1, 2))[0])

    def signed_clearance(self, point: np.ndarray) -> float:
        dist = self.distance_one(point)
        if dist <= CONTACT_MM:
            return 0.0
        return dist if self.inside_one(point) else -dist


def _required(max_clearance: float, offset: float) -> float:
    if max_clearance >= offset:
        return offset
    return min(offset, max(THIN_FLOOR_MM, max_clearance - THIN_FLOOR_MM))


def _vector_spans(a: np.ndarray, b: np.ndarray, edge_a: np.ndarray, edge_b: np.ndarray, radius: float) -> list[tuple[float, float]]:
    """Parameter spans of AB within `radius` of any edge. Vectorized over edges."""
    if len(edge_a) == 0:
        return []
    v = b - a
    vv = float(np.dot(v, v))
    if vv < 1e-18:
        return [(0.0, 1.0)] if _dist_point_seg(a, edge_a[0], edge_b[0]) <= radius else []
    e = edge_b - edge_a
    ee = np.einsum("ij,ij->i", e, e)
    good = ee > 1e-18
    ac = a[None, :] - edge_a
    u0 = np.divide(np.einsum("ij,ij->i", ac, e), ee, out=np.zeros(len(e)), where=good)
    u1 = np.divide(e @ v, ee, out=np.zeros(len(e)), where=good)
    c0 = ac[:, 0] * e[:, 1] - ac[:, 1] * e[:, 0]
    c1 = v[0] * e[:, 1] - v[1] * e[:, 0]
    limit = radius * np.sqrt(np.maximum(ee, 0.0))

    def band(c_0, c_1, lo, hi):
        small = np.abs(c_1) < 1e-15
        inside = (c_0 >= lo - 1e-9) & (c_0 <= hi + 1e-9)
        inv = np.divide(1.0, c_1, out=np.ones(len(c_1)), where=~small)
        ta = (lo - c_0) * inv
        tb = (hi - c_0) * inv
        t_lo = np.where(small, np.where(inside, 0.0, 1.0), np.minimum(ta, tb))
        t_hi = np.where(small, np.where(inside, 1.0, 0.0), np.maximum(ta, tb))
        return t_lo, t_hi

    pieces_lo = []
    pieces_hi = []
    u_lo, u_hi = band(u0, u1, 0.0, 1.0)
    d_lo, d_hi = band(c0, c1, -limit, limit)
    i_lo = np.maximum(u_lo, d_lo)
    i_hi = np.minimum(u_hi, d_hi)
    i_lo = np.where(good, i_lo, 1.0)
    i_hi = np.where(good, i_hi, 0.0)
    pieces_lo.append(i_lo)
    pieces_hi.append(i_hi)
    for point, side_lo, side_hi in ((edge_a, -1e12, 0.0), (edge_b, 1.0, 1e12)):
        w = a[None, :] - point
        bb = 2.0 * (w @ v)
        cc = np.einsum("ij,ij->i", w, w) - radius * radius
        disc = bb * bb - 4.0 * vv * cc
        valid = disc >= 0.0
        root = np.sqrt(np.maximum(disc, 0.0))
        q_lo = (-bb - root) / (2.0 * vv)
        q_hi = (-bb + root) / (2.0 * vv)
        s_lo, s_hi = band(u0, u1, side_lo, side_hi)
        c_lo = np.maximum(q_lo, s_lo)
        c_hi = np.minimum(q_hi, s_hi)
        c_lo = np.where(valid, c_lo, 1.0)
        c_hi = np.where(valid, c_hi, 0.0)
        pieces_lo.append(c_lo)
        pieces_hi.append(c_hi)
    t0 = np.clip(np.concatenate(pieces_lo), 0.0, 1.0)
    t1 = np.clip(np.concatenate(pieces_hi), 0.0, 1.0)
    keep = t1 - t0 > 1e-9
    if not np.any(keep):
        return []
    return _merge_intervals(list(zip(t0[keep].tolist(), t1[keep].tolist())))


def _overlap_cross_outside(a, b, section: Section, edge_a=None, edge_b=None):
    """Collinear overlap, proper crossings, and outside spans. Vectorized."""
    v = b - a
    vv = float(np.dot(v, v))
    if edge_a is None:
        edge_a, edge_b = section.edge_a, section.edge_b
    if vv < 1e-18 or len(edge_a) == 0:
        return [], 0, []
    e = edge_b - edge_a
    ee = np.einsum("ij,ij->i", e, e)
    den = v[0] * e[:, 1] - v[1] * e[:, 0]
    scale = np.sqrt(max(vv, 1e-18) * np.maximum(ee, 1e-18))
    parallel = np.abs(den) <= 1e-9 * scale
    ac = edge_a - a
    off = np.abs(ac[:, 0] * v[1] - ac[:, 1] * v[0])
    collinear = parallel & (off <= 0.005 * math.sqrt(vv)) & (ee > 1e-18)
    overlap = []
    if np.any(collinear):
        tc = (ac[collinear] @ v) / vv
        td = ((edge_b[collinear] - a) @ v) / vv
        lo = np.clip(np.minimum(tc, td), 0.0, 1.0)
        hi = np.clip(np.maximum(tc, td), 0.0, 1.0)
        overlap = _merge_intervals(list(zip(lo.tolist(), hi.tolist())))
    free = ~parallel & (ee > 1e-18)
    crossings = 0
    hit_t = []
    if np.any(free):
        den_f = den[free]
        c = edge_a[free]
        ee_vec = e[free]
        t = ((c[:, 0] - a[0]) * ee_vec[:, 1] - (c[:, 1] - a[1]) * ee_vec[:, 0]) / den_f
        u = ((c[:, 0] - a[0]) * v[1] - (c[:, 1] - a[1]) * v[0]) / den_f
        hit = (t >= -1e-9) & (t <= 1.0 + 1e-9) & (u >= -1e-9) & (u <= 1.0 + 1e-9)
        if np.any(hit):
            hit_t = np.clip(t[hit], 0.0, 1.0).tolist()
            crossings = int(np.sum((t > 1e-6) & (t < 1.0 - 1e-6) & (u > 1e-6) & (u < 1.0 - 1e-6)))
    ts = sorted(set([0.0, 1.0] + [round(t, 10) for t in hit_t]))
    outside = []
    mids_t = []
    pairs = []
    for t0, t1 in zip(ts, ts[1:]):
        if t1 - t0 <= 1e-12:
            continue
        pairs.append((t0, t1))
        mids_t.append(0.5 * (t0 + t1))
    if mids_t:
        mids = a + np.asarray(mids_t)[:, None] * v
        dist = section.distance_many(mids)
        inside = section.inside_many(mids)
        for (t0, t1), d, inn in zip(pairs, dist, inside):
            if (not inn) and d > CONTACT_MM:
                outside.append((t0, t1))
            elif d <= CONTACT_MM:
                overlap.append((t0, t1))
    return _merge_intervals(overlap), crossings, _merge_intervals(outside)


def _distance_to_edges(pts: np.ndarray, edge_a: np.ndarray, edge_b: np.ndarray) -> np.ndarray:
    if len(pts) == 0 or len(edge_a) == 0:
        return np.full(len(pts), 1e6)
    ab = edge_b - edge_a
    lab2 = np.einsum("ij,ij->i", ab, ab) + 1e-18
    best = np.full(len(pts), 1e9)
    step = 64
    for j0 in range(0, len(pts), step):
        chunk = pts[j0:j0 + step]
        rel = chunk[:, None, :] - edge_a[None, :, :]
        t = np.clip(np.einsum("ijk,jk->ij", rel, ab) / lab2, 0.0, 1.0)
        proj = edge_a[None, :, :] + ab[None, :, :] * t[:, :, None]
        dist = np.sqrt(np.einsum("ijk,ijk->ij", proj - chunk[:, None, :], proj - chunk[:, None, :]))
        best[j0:j0 + step] = dist.min(axis=1)
    return best


def _segment_edges_facts(a: np.ndarray, b: np.ndarray, section: Section) -> dict:
    """Exact facts for one straight slice-plane segment. Split-invariant."""
    v = b - a
    length = float(np.linalg.norm(v))
    empty = {
        "length": length,
        "outside": 0.0,
        "overlap": 0.0,
        "near": {band: 0.0 for band in NEAR_BANDS_MM},
        "min_signed": 0.0,
        "max_excursion": 0.0,
        "crossings": 0,
    }
    if length < 1e-9 or section.empty:
        if section.empty and length >= 1e-9:
            empty["outside"] = length
            empty["min_signed"] = -1e6
            empty["max_excursion"] = 1e6
        return empty
    pad = max(section.required, 1.0) + 0.05
    edge_a, edge_b = section.edges_near(a, b, pad)
    if len(edge_a) == 0:
        inside = section.inside_one(a) and section.inside_one((a + b) * 0.5) and section.inside_one(b)
        signed = section.required + 1.0 if inside else -1e3
        return {
            "length": length,
            "outside": 0.0 if inside else length,
            "overlap": 0.0,
            "near": {band: 0.0 for band in NEAR_BANDS_MM},
            "min_signed": signed,
            "max_excursion": 0.0 if inside else section.required + 1e3,
            "crossings": 0,
            "outside_spans": [] if inside else [(0.0, 1.0)],
            "overlap_spans": [],
        }
    overlap_spans, crossings, outside_spans = _overlap_cross_outside(a, b, section, edge_a, edge_b)
    near = {
        band: _interval_measure(_vector_spans(a, b, edge_a, edge_b, band)) * length
        for band in NEAR_BANDS_MM
    }
    ts = [0.0, 1.0]
    for span in outside_spans:
        ts.extend(span)
        ts.append(0.5 * (span[0] + span[1]))
    # A fixed handful of samples. Pass/fail uses the exact intervals above.
    sample_t = list(ts)
    for i in range(1, 8):
        sample_t.append(i / 8.0)
    pts = np.vstack([a + t * v for t in sample_t])
    dist = _distance_to_edges(pts, edge_a, edge_b)
    inside = section.inside_many(pts)
    signed = np.where(dist <= CONTACT_MM, 0.0, np.where(inside, dist, -dist))
    min_signed = float(signed.min())
    required = section.required
    max_excursion = float(np.maximum(0.0, required - signed).max())
    return {
        "length": length,
        "outside": _interval_measure(outside_spans) * length,
        "overlap": _interval_measure(overlap_spans) * length,
        "near": near,
        "min_signed": min_signed,
        "max_excursion": max_excursion,
        "crossings": crossings,
        "outside_spans": outside_spans,
        "overlap_spans": overlap_spans,
    }


def _access_span(facts_point_fn, length: float, at_start: bool, at_end: bool, required: float) -> list[tuple[float, float]]:
    """Portion of t in [0, 1] that is localized inward endpoint access."""
    spans = []
    cap_t = ACCESS_CAP_MM / length if length > 1e-9 else 0.0

    def from_end(forward: bool) -> tuple[float, float] | None:
        # Walk until clearance reaches the required inset or the cap is spent.
        steps = max(2, int(math.ceil(min(ACCESS_CAP_MM, length) / 0.02)))
        if forward:
            t_values = [min(cap_t, 1.0) * i / steps for i in range(steps + 1)]
        else:
            t_values = [1.0 - min(cap_t, 1.0) * i / steps for i in range(steps + 1)]
        signed0 = facts_point_fn(t_values[0])
        if signed0 < -CONTACT_MM:
            return None
        reached = None
        for t in t_values[1:]:
            signed = facts_point_fn(t)
            if signed < -CONTACT_MM:
                return None
            if signed >= required - 1e-6:
                reached = t
                break
        if reached is None:
            return None
        signed1 = facts_point_fn(reached)
        if signed1 < signed0 + ACCESS_INWARD_MM:
            return None
        lo, hi = (t_values[0], reached) if forward else (reached, t_values[0])
        return (lo, hi)

    if at_start:
        span = from_end(True)
        if span:
            spans.append(span)
    if at_end:
        span = from_end(False)
        if span:
            spans.append(span)
    return _merge_intervals(spans)


def classify_segment(
    a: np.ndarray,
    b: np.ndarray,
    section: Section,
    extrusion_start: bool,
    extrusion_end: bool,
    access_override: list[tuple[float, float]] | None = None,
) -> dict:
    facts = _segment_edges_facts(a, b, section)
    length = facts["length"]
    required = section.required

    def signed_at(t: float) -> float:
        return section.signed_clearance(a + t * (b - a))

    if access_override is not None:
        access = _merge_intervals(access_override)
    else:
        access = _access_span(signed_at, length, extrusion_start, extrusion_end, required) if length > 1e-9 else []
    # Near-surface or outside parameter set, then remove valid access.
    bad_spans = []
    if length > 1e-9 and not section.empty:
        edge_a, edge_b = section.edges_near(a, b, required + 0.05)
        raw = list(_vector_spans(a, b, edge_a, edge_b, required))
        # Points outside are farther than `required` from the boundary only in the
        # excursion sense; include the exact outside spans so a deep exterior chord
        # is not saved by sitting more than `required` mm off the wall.
        raw.extend(facts["outside_spans"])
        raw.extend(facts["overlap_spans"])
        covered = _merge_intervals(raw)
        # Subtract access.
        remain = []
        for c0, c1 in covered:
            cursor = c0
            for a0, a1 in access:
                if a1 <= cursor or a0 >= c1:
                    continue
                if a0 > cursor:
                    remain.append((cursor, min(a0, c1)))
                cursor = max(cursor, a1)
                if cursor >= c1:
                    break
            if cursor < c1:
                remain.append((cursor, c1))
        bad_spans = _merge_intervals(remain)
    prohibited = _interval_measure(bad_spans) * length
    access_len = _interval_measure(access) * length
    reason = []
    if facts["outside"] > CONTACT_MM:
        reason.append("exterior")
    if facts["overlap"] > CONTACT_MM:
        reason.append("collinear")
    if facts["crossings"] > 0 and facts["outside"] <= CONTACT_MM and facts["overlap"] <= CONTACT_MM:
        reason.append("tangent")
    if facts["min_signed"] <= CONTACT_MM and facts["outside"] <= CONTACT_MM and "collinear" not in reason:
        reason.append("contact")
    if prohibited > CONTACT_MM and not reason:
        reason.append("surface-following")
    # A pure interior segment has no bad span. Access plus interior has bad span removed.
    if prohibited <= CONTACT_MM:
        label = "endpoint-access" if access_len > CONTACT_MM else "interior"
        reason = []
    else:
        label = "prohibited"
    return {
        "label": label,
        "reason": "+".join(reason) if reason else label,
        "length": length,
        "prohibited": prohibited if label == "prohibited" else 0.0,
        "access": access_len if label != "prohibited" else 0.0,
        "interior": max(0.0, length - prohibited - access_len) if label != "prohibited" else 0.0,
        "outside": facts["outside"],
        "overlap": facts["overlap"],
        "near": facts["near"],
        "max_excursion": facts["max_excursion"] if label == "prohibited" else 0.0,
        "min_signed": facts["min_signed"],
        "crossings": facts["crossings"],
    }


def machine_xy_to_slice(x: float, y: float) -> np.ndarray:
    return np.array([x - MACHINE_X_OF_STL_Y0, y / SQRT2], dtype=np.float64)


def travel_length_machine(x0, y0, z0, x1, y1, z1) -> float:
    dx = x1 - x0
    dy = y1 - y0
    dz = z1 - z0
    d_along = dz - dy / SQRT2
    d_height = dy / SQRT2
    return float(math.hypot(dx, d_along, d_height))


def parse_gcode(path: Path) -> dict:
    """One pass. Relative extrusion (M83) is the file convention; M82 is honored."""
    absolute_e = False
    e_abs = 0.0
    x = y = z = None
    feature = ""
    width = None
    layer_z = None
    layer_index = 0
    moves = []
    outer = []
    seam_xy_lines = set()
    pending_z_line = None
    between_seam_retract = False
    for lineno, raw in enumerate(path.open(encoding="utf-8", errors="replace"), start=1):
        if raw.startswith(";TYPE:"):
            feature = raw.split(":", 1)[1].strip()
            continue
        if raw.startswith(";Z:"):
            try:
                layer_z = float(raw.split(":", 1)[1])
            except ValueError:
                pass
            continue
        if raw.startswith(";LAYER_CHANGE"):
            layer_index += 1
            continue
        width_match = _WIDTH.match(raw.strip())
        if width_match:
            width = float(width_match.group(1))
            continue
        stripped = raw.split(";", 1)[0].strip()
        if stripped.startswith("M82"):
            absolute_e = True
            continue
        if stripped.startswith("M83"):
            absolute_e = False
            continue
        if not stripped.startswith("G0") and not stripped.startswith("G1"):
            continue
        words = dict(_AXIS.findall(stripped))
        nx, ny, nz = x, y, z
        if "X" in words:
            nx = float(words["X"])
        if "Y" in words:
            ny = float(words["Y"])
        if "Z" in words:
            nz = float(words["Z"])
        e_word = float(words["E"]) if "E" in words else None
        e_delta = None
        if e_word is not None:
            if absolute_e:
                e_delta = e_word - e_abs
                e_abs = e_word
            else:
                e_delta = e_word
        has_xy = ("X" in words) or ("Y" in words)
        has_z = "Z" in words
        kind = "other"
        if e_delta is not None and e_delta > 1e-9 and has_xy:
            kind = "extrude"
        elif e_delta is not None and e_delta < -1e-9 and not has_xy and not has_z:
            kind = "retract"
        elif e_delta is not None and e_delta > 1e-9 and not has_xy and not has_z:
            kind = "unretract"
        elif has_z and not has_xy and e_delta is None:
            kind = "z_only"
        elif has_xy and (e_delta is None or abs(e_delta) <= 1e-9):
            kind = "travel"
        elif has_xy and e_delta is not None and e_delta < -1e-9:
            kind = "travel"
        if kind == "retract" and e_delta is not None and abs(e_delta + 0.5) <= 0.02:
            between_seam_retract = True
        if kind == "unretract":
            between_seam_retract = False
        if kind == "z_only":
            pending_z_line = lineno
        if (
            kind == "travel"
            and between_seam_retract
            and y is not None
            and ny is not None
            and max(y, ny) <= 0.60
        ):
            # Belt-facing seam lift, lower, or seam approach. Y stays on the belt.
            seam_xy_lines.add(lineno)
        if kind == "travel" and pending_z_line is not None and x is not None and y is not None and nx is not None and ny is not None:
            if abs(y - SEAM_Y) <= SEAM_Y_TOL and abs(ny - SEAM_Y) <= SEAM_Y_TOL:
                hop = math.hypot((nx - x), (ny - y))
                if hop <= SEAM_HOP_MAX_MM:
                    seam_xy_lines.add(lineno)
            pending_z_line = None
        if kind == "unretract":
            pending_z_line = None
        if kind == "extrude" and feature == "Outer wall" and x is not None and nx is not None:
            outer.append({
                "line": lineno,
                "z": nz if nz is not None else layer_z,
                "x": nx,
                "y": ny,
                "width": width,
            })
        if kind in {"extrude", "travel", "z_only", "retract", "unretract"} and None not in (x, y, nx, ny):
            moves.append({
                "line": lineno,
                "kind": kind,
                "layer_z": layer_z if layer_z is not None else nz,
                "layer_index": layer_index,
                "x0": x, "y0": y, "z0": z if z is not None else 0.0,
                "x1": nx, "y1": ny, "z1": nz if nz is not None else (z if z is not None else 0.0),
                "feature": feature,
            })
        x, y, z = nx, ny, nz
    return {"moves": moves, "outer": outer, "seam_xy_lines": seam_xy_lines}


def _section_for_z(mesh: Mesh, machine_z: float, cache: dict) -> Section:
    key = round(machine_z, 3)
    if key not in cache:
        starts, ends = mesh.slice_belt(machine_z)
        loops = chain_loops(starts, ends) if starts is not None else []
        cache[key] = Section(loops)
    return cache[key]


def measure_wall_width(outer: list[dict]) -> float | None:
    widths = [row["width"] for row in outer if row.get("width")]
    if not widths:
        return None
    return float(np.median(widths))


def grade_machine_file(path: Path, mesh: Mesh, expect_sha: str | None = None) -> dict:
    digest = sha256_file(path)
    if expect_sha is not None and digest != expect_sha:
        return {
            "file": str(path),
            "sha256": digest,
            "expected_sha256": expect_sha,
            "status": "FAIL",
            "reason": "FILE-HASH",
        }
    parsed = parse_gcode(path)
    width = measure_wall_width(parsed["outer"])
    if width is None:
        return {"file": str(path), "sha256": digest, "status": "FAIL", "reason": "NO-WALL-WIDTH"}
    offset = OFFSET_FACTOR * width
    by_layer: dict[float, list] = defaultdict(list)
    for row in parsed["outer"]:
        if row["z"] is None:
            continue
        by_layer[round(float(row["z"]), 3)].append(row)
    cache: dict = {}
    frame_rows = []
    failed_layers = []
    for layer_z, rows in sorted(by_layer.items()):
        if len(rows) < 8:
            continue
        section = _section_for_z(mesh, layer_z, cache)
        pts = np.vstack([machine_xy_to_slice(r["x"], r["y"]) for r in rows])
        if section.empty:
            failed_layers.append({"z": layer_z, "reason": "empty-slice", "n": len(rows)})
            frame_rows.append(99.0)
            continue
        dist = section.distance_many(pts)
        inside = section.inside_many(pts)
        median = float(np.median(dist))
        within = float((dist <= FRAME_WITHIN_MM).mean())
        frame_rows.append(median)
        # Distance to the section, not a side-of-boundary vote. On the toe tip the
        # bead centerline straddles the polygon by a fraction of a millimetre and
        # is still on that layer's cross-section.
        ok = median <= FRAME_MEDIAN_MAX_MM and within >= FRAME_WITHIN_FRAC
        if not ok:
            failed_layers.append({
                "z": layer_z,
                "median_mm": median,
                "frac_within_1mm": within,
                "frac_inside": float(inside.mean()),
                "n": len(rows),
            })
    frame_status = "PASS" if frame_rows and not failed_layers else "FAIL"
    # Extrusion endpoints, so access is attached to a real stop of positive extrusion.
    endpoints = []
    for move in parsed["moves"]:
        if move["kind"] == "extrude":
            endpoints.append((round(move["x1"], 3), round(move["y1"], 3), round(move["z1"], 3)))
    endpoint_set = set(endpoints)

    def is_endpoint(x, y, z) -> bool:
        return (round(x, 3), round(y, 3), round(z, 3)) in endpoint_set

    metrics = _empty_metrics()
    violations = []
    max_excursion = 0.0
    pending: list[dict] = []

    def connected(prev: dict, move: dict) -> bool:
        return (
            abs(prev["x1"] - move["x0"]) <= 1e-3
            and abs(prev["y1"] - move["y0"]) <= 1e-3
            and abs(prev["z1"] - move["z0"]) <= 1e-3
            and abs((prev["layer_z"] or 0.0) - (move["layer_z"] or 0.0)) <= 1e-3
        )

    def flush() -> None:
        nonlocal max_excursion
        if not pending:
            return
        max_excursion = max(max_excursion, _grade_travel_chain(pending, mesh, cache, offset, is_endpoint, metrics, violations))
        pending.clear()

    for move in parsed["moves"]:
        kind = move["kind"]
        if kind == "retract":
            metrics["retract_count"] += 1
            continue
        if kind == "unretract":
            metrics["unretract_count"] += 1
            continue
        if kind == "extrude":
            metrics["extrude_count"] += 1
            continue
        if kind == "z_only":
            length = abs(move["z1"] - move["z0"])
            metrics["locked_seam_z_mm"] += length
            metrics["locked_seam_mm"] += length
            continue
        if kind != "travel":
            flush()
            continue
        if move["line"] in parsed["seam_xy_lines"]:
            flush()
            length = travel_length_machine(move["x0"], move["y0"], move["z0"], move["x1"], move["y1"], move["z1"])
            metrics["locked_seam_xy_mm"] += length
            metrics["locked_seam_mm"] += length
            metrics["total_travel_mm"] += length
            continue
        if move["layer_z"] is None or abs(move["z1"] - move["z0"]) > 1e-6:
            flush()
            length = travel_length_machine(move["x0"], move["y0"], move["z0"], move["x1"], move["y1"], move["z1"])
            reason = "no-layer" if move["layer_z"] is None else "travel-changes-z"
            if move["layer_z"] is None:
                metrics["unmapped_travel_mm"] += length
            metrics["prohibited_mm"] += length
            metrics["total_travel_mm"] += length
            violations.append(_violation(move, reason, length))
            continue
        if pending and not connected(pending[-1], move):
            flush()
        pending.append(move)
    flush()
    metrics["max_excursion_mm"] = max_excursion
    status = "FAIL" if frame_status != "PASS" or violations or metrics["unmapped_travel_mm"] > 0 else "PASS"
    return {
        "file": str(path),
        "sha256": digest,
        "status": status,
        "wall_width_mm": width,
        "offset_mm": offset,
        "frame": {
            "status": frame_status,
            "layers": len(frame_rows),
            "median_of_medians_mm": float(np.median(frame_rows)) if frame_rows else None,
            "worst_median_mm": float(np.max(frame_rows)) if frame_rows else None,
            "failed_layers": failed_layers,
            "map": {
                "stl_y": "machine_X - 140",
                "stl_z": "machine_Y / sqrt(2)",
                "K": "(max(stl_x - stl_z) - 0.55) - (machine_Z - 0.651)",
                "xmz_max": mesh.xmz_max,
                "origin_delta_mm": ORIGIN_DELTA_MM,
            },
        },
        "metrics": metrics,
        "violation_count": len(violations),
        "violations": violations,
    }


def _grade_travel_chain(chain, mesh, cache, offset, is_endpoint, metrics, violations) -> float:
    """Grade one connected constant-Z travel. Splitting it must not change the outcome."""
    layer_z = float(chain[0]["layer_z"])
    section = _section_for_z(mesh, layer_z, cache)
    section.ensure_clearance(offset)
    points = [machine_xy_to_slice(chain[0]["x0"], chain[0]["y0"])]
    physical = []
    for move in chain:
        points.append(machine_xy_to_slice(move["x1"], move["y1"]))
        physical.append(travel_length_machine(move["x0"], move["y0"], move["z0"], move["x1"], move["y1"], move["z1"]))
    cumulative = [0.0]
    for length in physical:
        cumulative.append(cumulative[-1] + length)
    total = cumulative[-1]
    start_flag = is_endpoint(chain[0]["x0"], chain[0]["y0"], chain[0]["z0"])
    end_flag = is_endpoint(chain[-1]["x1"], chain[-1]["y1"], chain[-1]["z1"])
    access_arcs = _access_arcs(points, cumulative, section, start_flag, end_flag)
    peak = 0.0
    for index, move in enumerate(chain):
        a = points[index]
        b = points[index + 1]
        arc0, arc1 = cumulative[index], cumulative[index + 1]
        override = _arc_to_t(access_arcs, arc0, arc1)
        classified = classify_segment(a, b, section, False, False, access_override=override)
        scale = (physical[index] / classified["length"]) if classified["length"] > 1e-9 else 1.0
        _accumulate(metrics, classified, scale)
        if classified["label"] == "prohibited":
            peak = max(peak, classified["max_excursion"])
            if classified["min_signed"] < 0:
                metrics["max_outside_stl_mm"] = max(metrics["max_outside_stl_mm"], -classified["min_signed"])
            violations.append(_violation(move, classified["reason"], classified["prohibited"] * scale, physical[index]))
    return peak


def _access_arcs(points, cumulative, section: Section, start_flag: bool, end_flag: bool) -> list[tuple[float, float]]:
    total = cumulative[-1]
    if total < 1e-9:
        return []
    spans = []

    def walk(from_start: bool):
        cap = min(ACCESS_CAP_MM, total)
        steps = max(2, int(math.ceil(cap / 0.02)))
        arcs = [i * cap / steps for i in range(steps + 1)]
        if not from_start:
            arcs = [total - arc for arc in arcs]
        samples = np.vstack([_point_at_arc(points, cumulative, arc) for arc in arcs])
        dist = section.distance_many(samples)
        inside = section.inside_many(samples)
        signed = np.where(dist <= CONTACT_MM, 0.0, np.where(inside, dist, -dist))
        if signed[0] < -CONTACT_MM:
            return None
        reached = None
        reached_value = None
        for arc, value in zip(arcs[1:], signed[1:]):
            if value < -CONTACT_MM:
                return None
            if value >= section.required - 1e-6:
                reached = arc
                reached_value = float(value)
                break
        if reached is None or reached_value < float(signed[0]) + ACCESS_INWARD_MM:
            return None
        lo, hi = (arcs[0], reached) if from_start else (reached, arcs[0])
        return (min(lo, hi), max(lo, hi))

    if start_flag:
        span = walk(True)
        if span:
            spans.append(span)
    if end_flag:
        span = walk(False)
        if span:
            spans.append(span)
    return _merge_intervals(spans)


def _point_at_arc(points, cumulative, arc: float) -> np.ndarray:
    for index in range(len(cumulative) - 1):
        if arc <= cumulative[index + 1] + 1e-9:
            span = cumulative[index + 1] - cumulative[index]
            t = 0.0 if span < 1e-12 else (arc - cumulative[index]) / span
            return points[index] + t * (points[index + 1] - points[index])
    return points[-1]


def _arc_to_t(arcs, arc0: float, arc1: float) -> list[tuple[float, float]]:
    span = arc1 - arc0
    if span < 1e-12:
        return []
    out = []
    for a0, a1 in arcs:
        lo, hi = max(a0, arc0), min(a1, arc1)
        if hi - lo > 1e-9:
            out.append(((lo - arc0) / span, (hi - arc0) / span))
    return out


def _length_scale(move: dict, slice_length: float) -> float:
    physical = travel_length_machine(move["x0"], move["y0"], move["z0"], move["x1"], move["y1"], move["z1"])
    if slice_length < 1e-9:
        return 1.0
    return physical / slice_length


def _empty_metrics() -> dict:
    return {
        "total_travel_mm": 0.0,
        "outside_permitted_mm": 0.0,
        "outside_stl_mm": 0.0,
        "max_excursion_mm": 0.0,
        "near_mm": {f"{band:.2f}": 0.0 for band in NEAR_BANDS_MM},
        "endpoint_access_mm": 0.0,
        "locked_seam_mm": 0.0,
        "locked_seam_xy_mm": 0.0,
        "locked_seam_z_mm": 0.0,
        "interior_mm": 0.0,
        "prohibited_mm": 0.0,
        "collinear_mm": 0.0,
        "extrude_count": 0,
        "retract_count": 0,
        "unretract_count": 0,
        "unmapped_travel_mm": 0.0,
        "max_outside_stl_mm": 0.0,
    }


def _accumulate(metrics: dict, classified: dict, scale: float) -> None:
    metrics["total_travel_mm"] += classified["length"] * scale
    metrics["outside_permitted_mm"] += classified["prohibited"] * scale
    metrics["outside_stl_mm"] += classified["outside"] * scale
    metrics["prohibited_mm"] += classified["prohibited"] * scale
    metrics["endpoint_access_mm"] += classified["access"] * scale
    metrics["interior_mm"] += classified["interior"] * scale
    metrics["collinear_mm"] += classified["overlap"] * scale
    for band, amount in classified["near"].items():
        metrics["near_mm"][f"{band:.2f}"] += amount * scale


def _violation(move: dict, reason: str, length: float, travel_mm: float | None = None) -> dict:
    return {
        "layer_index": move["layer_index"],
        "layer_z": move["layer_z"],
        "line": move["line"],
        "x0": move["x0"], "y0": move["y0"], "z0": move["z0"],
        "x1": move["x1"], "y1": move["y1"], "z1": move["z1"],
        "reason": reason,
        "prohibited_mm": length,
        "travel_mm": travel_mm if travel_mm is not None else length,
    }


def grade_control_file(path: Path, mesh: Mesh) -> dict:
    """Control G-code uses slice-plane coordinates in X/Y. Header selects the plane."""
    text = path.read_text(encoding="utf-8")
    plane = "belt"
    level = None
    width = 0.99
    name = path.stem
    for line in text.splitlines():
        if line.startswith(";CONTROL "):
            name = line.split(None, 1)[1].strip()
        elif line.startswith(";PLANE "):
            plane = line.split(None, 1)[1].strip()
        elif line.startswith(";LEVEL "):
            level = float(line.split(None, 1)[1])
        elif line.startswith(";WALL_SPACING_MM "):
            width = float(line.split(None, 1)[1])
    if plane == "horizontal":
        starts, ends = mesh.slice_horizontal(level)
    elif plane == "belt-k":
        starts, ends = mesh.slice_belt_k(level)
    else:
        raise ValueError(f"unsupported control plane {plane}")
    section = Section(chain_loops(starts, ends) if starts is not None else [])
    offset = OFFSET_FACTOR * width
    section.ensure_clearance(offset)
    # Parse XY travels and extrusions in slice coordinates. Z is ignored.
    x = y = None
    extrude_ends = set()
    travels = []
    absolute_e = False
    for lineno, raw in enumerate(text.splitlines(), start=1):
        stripped = raw.split(";", 1)[0].strip()
        if stripped.startswith("M83"):
            absolute_e = False
            continue
        if stripped.startswith("M82"):
            absolute_e = True
            continue
        if not stripped.startswith("G0") and not stripped.startswith("G1"):
            continue
        words = dict(_AXIS.findall(stripped))
        nx = float(words["X"]) if "X" in words else x
        ny = float(words["Y"]) if "Y" in words else y
        e_word = float(words["E"]) if "E" in words else None
        has_xy = ("X" in words) or ("Y" in words)
        if e_word is not None and e_word > 1e-9 and has_xy and nx is not None:
            extrude_ends.add((round(nx, 5), round(ny, 5)))
        elif has_xy and x is not None and (e_word is None or e_word <= 1e-9):
            travels.append((lineno, x, y, nx, ny))
        x, y = nx, ny
    labels = []
    prohibited = 0.0
    access = 0.0
    interior = 0.0
    outside = 0.0
    for lineno, x0, y0, x1, y1 in travels:
        classified = classify_segment(
            np.array([x0, y0], dtype=np.float64),
            np.array([x1, y1], dtype=np.float64),
            section,
            (round(x0, 5), round(y0, 5)) in extrude_ends,
            (round(x1, 5), round(y1, 5)) in extrude_ends,
        )
        labels.append({"line": lineno, "label": classified["label"], "reason": classified["reason"],
                       "length": classified["length"], "outside": classified["outside"],
                       "prohibited": classified["prohibited"], "min_signed": classified["min_signed"]})
        prohibited += classified["prohibited"]
        access += classified["access"]
        interior += classified["interior"]
        outside += classified["outside"]
    status = "FAIL" if prohibited > CONTACT_MM else "PASS"
    return {
        "file": str(path),
        "name": name,
        "status": status,
        "plane": plane,
        "level": level,
        "wall_spacing_mm": width,
        "offset_mm": offset,
        "max_clearance_mm": section.max_clearance,
        "required_mm": section.required,
        "loops": len(section.loops),
        "prohibited_mm": prohibited,
        "access_mm": access,
        "interior_mm": interior,
        "outside_mm": outside,
        "moves": labels,
    }


def _wall_edges(moves: list[dict]) -> dict:
    edge_a = np.array([[m["x0"], m["y0"]] for m in moves], dtype=np.float64)
    edge_b = np.array([[m["x1"], m["y1"]] for m in moves], dtype=np.float64)
    cell = 2.0
    index: dict[tuple[int, int], list[int]] = defaultdict(list)
    for i, (p, q) in enumerate(zip(edge_a, edge_b)):
        lo = np.minimum(p, q)
        hi = np.maximum(p, q)
        for ix in range(int(np.floor(lo[0] / cell)), int(np.floor(hi[0] / cell)) + 1):
            for iy in range(int(np.floor(lo[1] / cell)), int(np.floor(hi[1] / cell)) + 1):
                index[(ix, iy)].append(i)
    return {"a": edge_a, "b": edge_b, "index": index, "cell": cell}


def _edges_in_pad(bucket: dict, a: np.ndarray, b: np.ndarray, pad: float):
    cell = bucket["cell"]
    lo = np.minimum(a, b) - pad
    hi = np.maximum(a, b) + pad
    ids: list[int] = []
    for ix in range(int(np.floor(lo[0] / cell)), int(np.floor(hi[0] / cell)) + 1):
        for iy in range(int(np.floor(lo[1] / cell)), int(np.floor(hi[1] / cell)) + 1):
            ids.extend(bucket["index"].get((ix, iy), ()))
    if not ids:
        return bucket["a"][:0], bucket["b"][:0]
    ids_arr = np.unique(np.asarray(ids, dtype=np.int32))
    return bucket["a"][ids_arr], bucket["b"][ids_arr]


def grade_wall_benchmark(path: Path, expect_sha: str | None = None) -> dict:
    """Travel versus this file's own outer-wall centerlines. Not an STL check."""
    digest = sha256_file(path)
    if expect_sha is not None and digest != expect_sha:
        return {"file": str(path), "sha256": digest, "status": "FAIL", "reason": "FILE-HASH",
                "stl": "none — this file is a different part and cannot be checked against ApexCore_Single_Insole.stl"}
    parsed = parse_gcode(path)
    walls: dict[float, list] = defaultdict(list)
    for row_index, move in enumerate(parsed["moves"]):
        if move["kind"] != "extrude" or move["feature"] != "Outer wall":
            continue
        if move["layer_z"] is None:
            continue
        walls[round(float(move["layer_z"]), 3)].append(move)
    metrics = _empty_metrics()
    edge_cache: dict[float, dict] = {}
    for move in parsed["moves"]:
        if move["kind"] == "retract":
            metrics["retract_count"] += 1
            continue
        if move["kind"] == "unretract":
            metrics["unretract_count"] += 1
            continue
        if move["kind"] == "extrude":
            metrics["extrude_count"] += 1
            continue
        if move["kind"] == "z_only":
            length = abs(move["z1"] - move["z0"])
            metrics["locked_seam_z_mm"] += length
            metrics["locked_seam_mm"] += length
            continue
        if move["kind"] != "travel":
            continue
        length = travel_length_machine(move["x0"], move["y0"], move["z0"], move["x1"], move["y1"], move["z1"])
        metrics["total_travel_mm"] += length
        if move["line"] in parsed["seam_xy_lines"]:
            metrics["locked_seam_xy_mm"] += length
            metrics["locked_seam_mm"] += length
            continue
        layer = None if move["layer_z"] is None else round(float(move["layer_z"]), 3)
        segs = walls.get(layer) or []
        if not segs or length < 1e-9:
            continue
        if layer not in edge_cache:
            edge_cache[layer] = _wall_edges(segs)
        layer_edges = edge_cache[layer]
        a = np.array([move["x0"], move["y0"]], dtype=np.float64)
        b = np.array([move["x1"], move["y1"]], dtype=np.float64)
        edge_a, edge_b = _edges_in_pad(layer_edges, a, b, 1.05)
        if len(edge_a) == 0:
            continue
        for band in NEAR_BANDS_MM:
            metrics["near_mm"][f"{band:.2f}"] += _interval_measure(_vector_spans(a, b, edge_a, edge_b, band)) * length
    return {
        "file": str(path),
        "sha256": digest,
        "status": "BENCHMARK",
        "stl": "none — live Orca is model_belt270, a different part. No STL was validated. These distances are to this file's own outer-wall centerlines, not to a mesh surface.",
        "not_a_physical_surface_fail": True,
        "not_a_perfect_zero": True,
        "metrics": metrics,
    }


def self_test_square() -> dict:
    """Synthetic concave polygon. Proves the geometric rules without the STL."""
    loop = np.array([
        [0, 0], [10, 0], [10, 10], [0, 10], [0, 7], [4, 7], [4, 3], [0, 3],
    ], dtype=np.float64)
    section = Section([loop])
    section.max_clearance = 3.0
    section.required = 1.5
    section._grid_ready = True
    results = {}

    def run(a, b, start=False, end=False):
        return classify_segment(np.asarray(a, float), np.asarray(b, float), section, start, end)

    interior = run((6, 5), (7.5, 5))
    results["interior"] = interior["label"]
    crossing = run((1, 8), (1, 2))
    results["crossing"] = (crossing["label"], round(crossing["outside"], 4))
    collinear = run((0, 0), (10, 0))
    results["collinear"] = collinear["label"]
    parallel = run((1, 0.05), (9, 0.05))
    results["parallel_0.05"] = parallel["label"]
    end_cross = run((5, 2), (5, -0.05))
    results["endpoint_cross"] = (end_cross["label"], end_cross["outside"] > 0.02)
    tangent = run((2, 2), (5, 0))
    results["tangent"] = tangent["label"]
    access = run((8, 0.4), (8, 5), start=True)
    results["access"] = access["label"]
    # Uneven split of the crossing and of the interior move.
    whole_out = crossing["outside"]
    cuts = [0.0, 0.001, 0.01, 0.2, 0.5, 0.5001, 0.9, 1.0]
    split_out = 0.0
    split_fail = False
    a = np.array([1.0, 8.0])
    b = np.array([1.0, 2.0])
    for t0, t1 in zip(cuts, cuts[1:]):
        piece = run(a + t0 * (b - a), a + t1 * (b - a))
        split_out += piece["outside"]
        split_fail = split_fail or piece["label"] == "prohibited"
    results["split_crossing_match"] = abs(split_out - whole_out) < 1e-6 and split_fail
    a = np.array([6.0, 5.0])
    b = np.array([7.5, 5.0])
    split_pass = True
    for t0, t1 in zip(cuts, cuts[1:]):
        piece = run(a + t0 * (b - a), a + t1 * (b - a))
        split_pass = split_pass and piece["label"] == "interior"
    results["split_interior_pass"] = split_pass
    # A passing access move, cut into uneven pieces, stays a pass as one chain.
    whole = np.array([[8.0, 0.4], [8.0, 5.0]])
    cuts = [0.0, 0.017, 0.2, 0.21, 0.8, 1.0]
    pieces = [whole[0] + t * (whole[1] - whole[0]) for t in cuts]
    # Reuse the chain rule through classify_segment overrides computed the same way
    # the file grader does: access is measured on the whole segment, then split.
    full = run((8, 0.4), (8, 5), start=True)
    split_labels = []
    for t0, t1 in zip(cuts, cuts[1:]):
        override_src = _access_span(
            lambda t, aa=np.array([8.0, 0.4]), bb=np.array([8.0, 5.0]): section.signed_clearance(aa + t * (bb - aa)),
            float(np.linalg.norm(whole[1] - whole[0])),
            True,
            False,
            section.required,
        )
        local = []
        for a0, a1 in override_src:
            lo, hi = max(a0, t0), min(a1, t1)
            if hi - lo > 1e-9:
                local.append(((lo - t0) / (t1 - t0), (hi - t0) / (t1 - t0)))
        piece = classify_segment(pieces[cuts.index(t0)], pieces[cuts.index(t1)], section, False, False, local)
        split_labels.append(piece["label"])
    results["split_access_labels"] = split_labels
    results["split_access_pass"] = full["label"] != "prohibited" and all(label != "prohibited" for label in split_labels)
    ok = (
        results["interior"] == "interior"
        and results["crossing"][0] == "prohibited"
        and results["collinear"] == "prohibited"
        and results["parallel_0.05"] == "prohibited"
        and results["endpoint_cross"][0] == "prohibited"
        and results["tangent"] == "prohibited"
        and results["access"] in {"endpoint-access", "interior"}
        and results["split_crossing_match"]
        and results["split_interior_pass"]
        and results["split_access_pass"]
    )
    results["ok"] = ok
    return results
