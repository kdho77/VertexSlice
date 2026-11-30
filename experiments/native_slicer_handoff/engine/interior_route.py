"""Interior travel on an inward offset of an STL cross-section.

The routing boundary is the layer slice offset inward by 1.5 wall widths
(less on a section too thin to hold that inset). A straight travel is kept
only when the whole segment stays strictly inside that region. Otherwise the
travel follows the shorter way around the offset polygon, with only a short
radial entry and exit out to the extrusion endpoints.

The offset polygon is not the outer wall. Paths are not accepted when they
cross a gap between disconnected regions, run along the slice boundary, or
leave the section.
"""

from __future__ import annotations

import math
from collections import defaultdict

import numpy as np

OFFSET_FACTOR = 1.5
THIN_FLOOR_MM = 0.25
# Trunk sits this far inside the permitted inset so a rounded G-code point
# stays strictly beyond the inset. The inset itself is 1.5 wall widths.
TRUNK_MARGIN_MM = 0.06
STRAIGHT_CLEAR_MM = 0.02
ACCESS_CAP_MM = 2.0
CONTACT_MM = 0.02
SIMPLIFY_MM = 0.03


def _hypot(x, y) -> float:
    return math.hypot(x, y)


def polygon_area(loop: np.ndarray) -> float:
    x = loop[:, 0]
    y = loop[:, 1]
    return 0.5 * float(np.sum(x * np.roll(y, -1) - np.roll(x, -1) * y))


def orient_ccw(loop: np.ndarray) -> np.ndarray:
    if polygon_area(loop) < 0.0:
        return loop[::-1].copy()
    return np.asarray(loop, dtype=np.float64)


def _rdp(points: np.ndarray, tol: float) -> np.ndarray:
    """Douglas-Peucker. `points` is an open ring (first point is not repeated)."""
    n = len(points)
    if n < 4 or tol <= 0.0:
        return points

    keep = np.zeros(n, dtype=bool)
    keep[0] = keep[-1] = True
    stack = [(0, n - 1)]
    while stack:
        i, j = stack.pop()
        if j <= i + 1:
            continue
        a = points[i]
        b = points[j]
        ab = b - a
        lab = float(np.dot(ab, ab))
        if lab < 1e-18:
            dist = np.linalg.norm(points[i + 1 : j] - a, axis=1)
        else:
            rel = points[i + 1 : j] - a
            t = np.clip((rel @ ab) / lab, 0.0, 1.0)
            proj = a + t[:, None] * ab
            dist = np.linalg.norm(points[i + 1 : j] - proj, axis=1)
        k = int(np.argmax(dist))
        if dist[k] > tol:
            idx = i + 1 + k
            keep[idx] = True
            stack.append((i, idx))
            stack.append((idx, j))
    return points[keep]


def _left_normal(a, b):
    dx = float(b[0] - a[0])
    dy = float(b[1] - a[1])
    length = _hypot(dx, dy)
    if length < 1e-12:
        return (0.0, 0.0)
    return (-dy / length, dx / length)


def _line_intersect(p, r, q, s):
    """Intersection of infinite lines p+t*r and q+u*s. Returns the point or None."""
    den = r[0] * s[1] - r[1] * s[0]
    if abs(den) < 1e-14:
        return None
    qp = (q[0] - p[0], q[1] - p[1])
    t = (qp[0] * s[1] - qp[1] * s[0]) / den
    return (p[0] + t * r[0], p[1] + t * r[1])


def _reflex_arc(center, n0, n1, dist: float):
    """Quarter-style arc at a reflex corner. Points stay `dist` from the vertex."""
    a0 = math.atan2(n0[1], n0[0])
    a1 = math.atan2(n1[1], n1[0])
    sweep = (a1 - a0) % (2.0 * math.pi)
    # Reflex corners turn clockwise (right). Take the clockwise sweep.
    if sweep > 1e-9:
        sweep -= 2.0 * math.pi
    steps = max(1, int(math.ceil(abs(sweep) / (math.pi / 24.0))))
    points = []
    for i in range(steps + 1):
        ang = a0 + sweep * (i / steps)
        points.append((center[0] + math.cos(ang) * dist, center[1] + math.sin(ang) * dist))
    return points


def _raw_inset(loop: np.ndarray, dist: float) -> np.ndarray:
    """Inward offset of a CCW ring. Reflex corners use an arc. May self-intersect."""
    n = len(loop)
    pts = []
    for i in range(n):
        a = loop[(i - 1) % n]
        b = loop[i]
        c = loop[(i + 1) % n]
        n0 = _left_normal(a, b)
        n1 = _left_normal(b, c)
        if n0 == (0.0, 0.0) or n1 == (0.0, 0.0):
            continue
        p0 = (float(b[0]) + n0[0] * dist, float(b[1]) + n0[1] * dist)
        p1 = (float(b[0]) + n1[0] * dist, float(b[1]) + n1[1] * dist)
        if _hypot(p0[0] - p1[0], p0[1] - p1[1]) < 1e-6:
            pts.append(p0)
            continue
        ab = (float(b[0] - a[0]), float(b[1] - a[1]))
        bc = (float(c[0] - b[0]), float(c[1] - b[1]))
        cross = ab[0] * bc[1] - ab[1] * bc[0]
        if cross > 1e-8:
            ip = _line_intersect(p0, ab, p1, bc)
            if ip is not None and _hypot(ip[0] - float(b[0]), ip[1] - float(b[1])) <= 2.0 * dist:
                pts.append(ip)
                continue
            pts.append(p0)
            pts.append(p1)
        elif cross < -1e-8:
            pts.extend(_reflex_arc((float(b[0]), float(b[1])), n0, n1, dist))
        else:
            pts.append(p0)
    if len(pts) < 3:
        return np.zeros((0, 2))
    cleaned = [pts[0]]
    for p in pts[1:]:
        if _hypot(p[0] - cleaned[-1][0], p[1] - cleaned[-1][1]) > 1e-6:
            cleaned.append(p)
    if _hypot(cleaned[0][0] - cleaned[-1][0], cleaned[0][1] - cleaned[-1][1]) <= 1e-6:
        cleaned.pop()
    return np.asarray(cleaned, dtype=np.float64)


def _seg_hit(a, b, c, d, eps=1e-9):
    """Proper or endpoint intersection of segments ab and cd. Returns (t, u, point) or None."""
    rx, ry = float(b[0] - a[0]), float(b[1] - a[1])
    sx, sy = float(d[0] - c[0]), float(d[1] - c[1])
    den = rx * sy - ry * sx
    if abs(den) <= 1e-14 * max(1.0, abs(rx) + abs(ry) + abs(sx) + abs(sy)):
        return None
    qpx, qpy = float(c[0] - a[0]), float(c[1] - a[1])
    t = (qpx * sy - qpy * sx) / den
    u = (qpx * ry - qpy * rx) / den
    if -eps <= t <= 1.0 + eps and -eps <= u <= 1.0 + eps:
        t = min(1.0, max(0.0, t))
        u = min(1.0, max(0.0, u))
        return t, u, (float(a[0]) + t * rx, float(a[1]) + t * ry)
    return None


def _key(point):
    return (round(point[0], 5), round(point[1], 5))


def _trace_faces(points: np.ndarray):
    """Split a self-intersecting closed polyline into simple faces.

    Each face is a CCW or CW ring. Directed edges are walked so the face lies
    to the left of travel.
    """
    n = len(points)
    if n < 3:
        return []
    splits: dict[int, list] = {i: [(0.0, (float(points[i][0]), float(points[i][1])))] for i in range(n)}
    for i in range(n):
        splits[i].append((1.0, (float(points[(i + 1) % n][0]), float(points[(i + 1) % n][1]))))
    for i in range(n):
        a = points[i]
        b = points[(i + 1) % n]
        for j in range(i + 1, n):
            if j == i or (j + 1) % n == i or (i + 1) % n == j:
                continue
            hit = _seg_hit(a, b, points[j], points[(j + 1) % n])
            if hit is None:
                continue
            t, u, p = hit
            if 1e-8 < t < 1.0 - 1e-8 and 1e-8 < u < 1.0 - 1e-8:
                splits[i].append((t, p))
                splits[j].append((u, p))
    adj: dict[tuple, set] = {}

    def add_edge(p, q):
        if p == q:
            return
        adj.setdefault(p, set()).add(q)
        adj.setdefault(q, set()).add(p)

    for i in range(n):
        splits[i].sort(key=lambda item: item[0])
        seq = []
        for _t, p in splits[i]:
            k = _key(p)
            if not seq or seq[-1] != k:
                seq.append(k)
        for u, v in zip(seq, seq[1:]):
            add_edge(u, v)
    if not adj:
        return []
    ordered = {}
    for vertex, nbrs in adj.items():
        ordered[vertex] = sorted(
            nbrs,
            key=lambda q: math.atan2(q[1] - vertex[1], q[0] - vertex[0]),
        )
    used = set()
    faces = []
    for u, nbrs in ordered.items():
        for v in nbrs:
            if (u, v) in used:
                continue
            face = []
            start = (u, v)
            cu, cv = u, v
            guard = 0
            while guard < len(used) + len(adj) + 5:
                used.add((cu, cv))
                face.append(cu)
                nbr = ordered[cv]
                try:
                    idx = nbr.index(cu)
                except ValueError:
                    break
                nxt = nbr[(idx - 1) % len(nbr)]
                cu, cv = cv, nxt
                if (cu, cv) == start:
                    break
                guard += 1
            if len(face) >= 3 and (cu, cv) == start:
                faces.append(np.asarray(face, dtype=np.float64))
    return faces


def _ring_ok(ring: np.ndarray, edge_a, edge_b, inside_fn, dist: float) -> bool:
    if len(ring) < 3 or abs(polygon_area(ring)) < 0.05:
        return False
    if polygon_area(ring) < 0.0:
        return False
    mids = (ring + np.roll(ring, -1, axis=0)) * 0.5
    if not np.all(inside_fn(mids)):
        return False
    clear = _distance_to_edges(mids, edge_a, edge_b)
    return bool(np.min(clear) >= dist)


def inward_offset(loop: np.ndarray, dist: float, edge_a=None, edge_b=None, inside_fn=None, min_clear=None) -> list:
    """Inward offset of one CCW ring. Returns zero or more CCW rings.

    Faces closer to the original section than `min_clear` (default `dist`)
    are dropped. A simplified source curve can sit a few hundredths under
    `dist` and still be strictly inside the permitted inset.
    """
    if dist <= 1e-6 or len(loop) < 3:
        return []
    raw = _raw_inset(orient_ccw(np.asarray(loop, dtype=np.float64)), dist)
    if len(raw) < 3:
        return []
    faces = _trace_faces(raw)
    if not faces:
        faces = [raw]
    if edge_a is None:
        kept = []
        for face in faces:
            if polygon_area(face) > 0.05:
                kept.append(orient_ccw(face))
        return kept
    limit = dist if min_clear is None else min_clear
    kept = []
    for face in faces:
        if _ring_ok(face, edge_a, edge_b, inside_fn, limit):
            kept.append(orient_ccw(face))
    return kept


def _distance_to_edges(pts: np.ndarray, edge_a: np.ndarray, edge_b: np.ndarray) -> np.ndarray:
    if len(pts) == 0 or len(edge_a) == 0:
        return np.full(len(pts), 1e6)
    ab = edge_b - edge_a
    lab2 = np.einsum("ij,ij->i", ab, ab) + 1e-18
    best = np.full(len(pts), 1e9)
    step = 256
    for j0 in range(0, len(pts), step):
        chunk = pts[j0 : j0 + step]
        rel = chunk[:, None, :] - edge_a[None, :, :]
        t = np.clip(np.einsum("ijk,jk->ij", rel, ab) / lab2, 0.0, 1.0)
        proj = edge_a[None, :, :] + ab[None, :, :] * t[:, :, None]
        delta = proj - chunk[:, None, :]
        dist = np.sqrt(np.einsum("ijk,ijk->ij", delta, delta))
        best[j0 : j0 + step] = dist.min(axis=1)
    return best


def _inside_edges(pts: np.ndarray, edge_a: np.ndarray, edge_b: np.ndarray) -> np.ndarray:
    if len(pts) == 0 or len(edge_a) == 0:
        return np.zeros(len(pts), dtype=bool)
    x = pts[:, 0][:, None]
    y = pts[:, 1][:, None]
    y0 = edge_a[:, 1][None, :]
    y1 = edge_b[:, 1][None, :]
    x0 = edge_a[:, 0][None, :]
    x1 = edge_b[:, 0][None, :]
    dy = y1 - y0
    straddles = (y0 > y) != (y1 > y)
    with np.errstate(divide="ignore", invalid="ignore"):
        xhit = (y - y0) / dy * (x1 - x0) + x0
    xhit = np.where(np.abs(dy) > 1e-15, xhit, x0)
    hits = straddles & (xhit > x)
    return (hits.sum(axis=1) % 2) == 1


def _segment_min_distance(a, b, edge_a, edge_b) -> float:
    """Minimum distance in 2D from segment ab to any section edge.

    Non-crossing segments realize that minimum at an endpoint. A crossing
    returns 0.
    """
    if len(edge_a) == 0:
        return 1e6
    a = np.asarray(a, dtype=np.float64)
    b = np.asarray(b, dtype=np.float64)
    if _segments_hit_any(a, b, edge_a, edge_b):
        return 0.0
    ends = np.vstack([a, b])
    d_ends = _distance_to_edges(ends, edge_a, edge_b)
    # Edge endpoints against ab.
    ab = b - a
    lab2 = float(np.dot(ab, ab)) + 1e-18
    for pool in (edge_a, edge_b):
        rel = pool - a
        t = np.clip((rel @ ab) / lab2, 0.0, 1.0)
        proj = a + t[:, None] * ab
        delta = pool - proj
        d = np.sqrt(np.einsum("ij,ij->i", delta, delta))
        d_ends = np.concatenate([d_ends, d])
    return float(np.min(d_ends))


def _segments_hit_any(a, b, edge_a, edge_b) -> bool:
    """True when ab properly crosses any edge, including a grazing touch."""
    rx, ry = float(b[0] - a[0]), float(b[1] - a[1])
    sx = edge_b[:, 0] - edge_a[:, 0]
    sy = edge_b[:, 1] - edge_a[:, 1]
    den = rx * sy - ry * sx
    qpx = edge_a[:, 0] - a[0]
    qpy = edge_a[:, 1] - a[1]
    scale = np.maximum(1.0, np.abs(rx) + np.abs(ry) + np.abs(sx) + np.abs(sy))
    parallel = np.abs(den) <= 1e-12 * scale
    den_safe = np.where(parallel, 1.0, den)
    t = (qpx * sy - qpy * sx) / den_safe
    u = (qpx * ry - qpy * rx) / den_safe
    hit = (~parallel) & (t >= -1e-9) & (t <= 1.0 + 1e-9) & (u >= -1e-9) & (u <= 1.0 + 1e-9)
    if not np.any(hit):
        # Collinear overlap: an edge endpoint lies on ab and the edge is parallel.
        if np.any(parallel):
            ab = np.array([rx, ry])
            lab2 = float(np.dot(ab, ab)) + 1e-18
            for pool in (edge_a[parallel], edge_b[parallel]):
                rel = pool - a
                tt = (rel @ ab) / lab2
                cross = np.abs(rel[:, 0] * ry - rel[:, 1] * rx)
                if np.any((tt >= -1e-6) & (tt <= 1.0 + 1e-6) & (cross <= 1e-6 * math.sqrt(lab2))):
                    return True
        return False
    return True


def _required_clearance(max_clearance: float, offset: float) -> float:
    if max_clearance >= offset:
        return offset
    return min(offset, max(THIN_FLOOR_MM, max_clearance - THIN_FLOOR_MM))


class TravelRegion:
    """One layer's STL section and the offset polygon travels may use."""

    def __init__(self, loops, wall_width: float, physical=(1.0, 1.0)):
        rings = []
        for loop in loops:
            arr = np.asarray(loop, dtype=np.float64)
            if len(arr) < 3:
                continue
            if abs(polygon_area(arr)) < 0.05:
                continue
            rings.append(orient_ccw(arr))
        self.loops = rings
        self.physical = (float(physical[0]), float(physical[1]))
        self.empty = not rings
        if rings:
            self.edge_a = np.vstack([loop for loop in rings])
            self.edge_b = np.vstack([np.roll(loop, -1, axis=0) for loop in rings])
        else:
            self.edge_a = np.zeros((0, 2))
            self.edge_b = np.zeros((0, 2))
        offset = OFFSET_FACTOR * float(wall_width)
        self.max_clearance = 0.0 if self.empty else self._max_clearance()
        self.required = 0.0 if self.empty else _required_clearance(self.max_clearance, offset)
        self.rings = []
        if not self.empty and self.max_clearance > self.required + 1e-3:
            self.rings = self._build_rings()

    def _inside(self, pts: np.ndarray) -> np.ndarray:
        return _inside_edges(np.atleast_2d(pts), self.edge_a, self.edge_b)

    def _max_clearance(self) -> float:
        mins = self.edge_a.min(axis=0)
        maxs = self.edge_a.max(axis=0)
        step = 0.5
        xs = np.arange(mins[0], maxs[0] + step, step)
        ys = np.arange(mins[1], maxs[1] + step, step)
        if len(xs) == 0 or len(ys) == 0:
            return 0.0
        gx, gy = np.meshgrid(xs, ys)
        pts = np.column_stack([gx.ravel(), gy.ravel()])
        inside = self._inside(pts)
        if not np.any(inside):
            return 0.0
        return float(_distance_to_edges(pts[inside], self.edge_a, self.edge_b).max())

    def _build_rings(self) -> list:
        built = []
        for loop in self.loops:
            simple = _rdp(loop, SIMPLIFY_MM)
            if len(simple) < 3:
                simple = loop
            found = []
            for extra in (TRUNK_MARGIN_MM, 0.03, 0.015):
                dist = self.required + extra
                if dist >= self.max_clearance:
                    continue
                # Keep a face when it stays strictly outside the permitted inset,
                # even if simplification pulled it a little under the requested margin.
                faces = inward_offset(
                    simple,
                    dist,
                    self.edge_a,
                    self.edge_b,
                    self._inside,
                    min_clear=self.required + 0.01,
                )
                if faces:
                    found = faces
                    break
            built.extend(found)
        return built

    def signed(self, point) -> float:
        pts = np.asarray(point, dtype=np.float64).reshape(1, 2)
        dist = float(_distance_to_edges(pts, self.edge_a, self.edge_b)[0])
        if dist <= CONTACT_MM:
            return 0.0
        return dist if bool(self._inside(pts)[0]) else -dist

    def straight_inside(self, start, end) -> bool:
        """True when the whole segment is strictly inside the permitted inset."""
        if self.empty:
            return False
        a = np.asarray(start, dtype=np.float64)
        b = np.asarray(end, dtype=np.float64)
        if float(np.linalg.norm(b - a)) < 1e-9:
            return self.signed(a) > self.required
        limit = self.required + STRAIGHT_CLEAR_MM
        if self.signed(a) <= limit or self.signed(b) <= limit:
            return False
        if _segment_min_distance(a, b, self.edge_a, self.edge_b) <= limit:
            return False
        mid = (a + b) * 0.5
        return bool(self._inside(mid.reshape(1, 2))[0])

    def route(self, start, end):
        """Polyline from start to end, or None when no compliant route exists."""
        start = (float(start[0]), float(start[1]))
        end = (float(end[0]), float(end[1]))
        if _hypot(end[0] - start[0], end[1] - start[1]) < 1e-9:
            return [start]
        if self.straight_inside(start, end):
            return [start, end]
        if not self.rings:
            return None
        ring = self._common_ring(start, end)
        if ring is None:
            return None
        path = self._route_on_ring(start, end, ring)
        if path is None or not self._path_ok(path):
            return None
        return _dedupe(path)

    def _common_ring(self, start, end):
        """The single offset ring both ends can reach without crossing a gap."""
        candidates = []
        for ring in self.rings:
            sg = self._gate(start, ring)
            eg = self._gate(end, ring)
            if sg is None or eg is None:
                continue
            candidates.append((sg[0] + eg[0], ring, sg, eg))
        if not candidates:
            return None
        candidates.sort(key=lambda item: item[0])
        _score, ring, sg, eg = candidates[0]
        # A nearer different ring for one end means the ends are on different islands.
        for other in self.rings:
            if other is ring:
                continue
            sg2 = self._gate(start, other)
            eg2 = self._gate(end, other)
            if sg2 is not None and sg2[0] + 1e-6 < sg[0] and (eg2 is None or eg2[0] > eg[0] + 1e-6):
                return None
            if eg2 is not None and eg2[0] + 1e-6 < eg[0] and (sg2 is None or sg2[0] > sg[0] + 1e-6):
                return None
        self._gates = (sg, eg)
        return ring

    def _gate(self, point, ring):
        """(connector length, boundary point, edge index, t) or None if the entry is illegal.

        Length is 0 when `point` is already inside the offset ring.
        """
        if _point_in_ring(point, ring) or _dist_point_ring(point, ring) <= 1e-4:
            return (0.0, point, None, None)
        proj = _nearest_on_ring(point, ring, self.physical)
        if proj is None:
            return None
        _dist, q, edge, t = proj
        if not _connector_ok(point, q, self):
            return None
        return (self._physical(point, q), q, edge, t)

    def _physical(self, a, b) -> float:
        return _hypot((b[0] - a[0]) * self.physical[0], (b[1] - a[1]) * self.physical[1])

    def _route_on_ring(self, start, end, ring):
        sg, eg = self._gates
        s_in = sg[0] <= 1e-9
        e_in = eg[0] <= 1e-9
        s_gate = start if s_in else sg[1]
        e_gate = end if e_in else eg[1]
        if s_in and e_in:
            trunk = _connect_inside(start, end, ring)
        elif s_in:
            trunk = _connect_inside(start, e_gate, ring)
        elif e_in:
            trunk = _connect_inside(s_gate, end, ring)
        else:
            trunk = _boundary_between(s_gate, e_gate, ring)
        if trunk is None:
            return None
        path = [start]
        for point in trunk:
            if _hypot(point[0] - path[-1][0], point[1] - path[-1][1]) > 1e-6:
                path.append(point)
        if _hypot(end[0] - path[-1][0], end[1] - path[-1][1]) > 1e-6:
            path.append(end)
        return path

    def _path_ok(self, path) -> bool:
        """Trunk stays strictly inside. Entry and exit are short and inward."""
        if len(path) < 2:
            return True
        # Locate the trunk as the run whose clearance stays above the inset.
        clear = [self.signed(p) for p in path]
        for a, b, c0, c1 in zip(path, path[1:], clear, clear[1:]):
            if self._physical(a, b) < 1e-9:
                continue
            if min(c0, c1) < -CONTACT_MM:
                return False
            mid = ((a[0] + b[0]) * 0.5, (a[1] + b[1]) * 0.5)
            if self.signed(mid) < -CONTACT_MM:
                return False
        # A segment that is not a prefix or suffix connector must clear the inset.
        # Prefix/suffix may be the single connector from an endpoint in the band.
        trunk_lo, trunk_hi = 0, len(path) - 1
        # An endpoint that is not safely inside the inset is the short entry
        # or exit. The trunk is everything between those hops.
        band = self.required + STRAIGHT_CLEAR_MM
        if clear[0] <= band:
            if not _connector_ok(path[0], path[1], self):
                return False
            trunk_lo = 1
        if clear[-1] <= band:
            if not _connector_ok(path[-1], path[-2], self):
                return False
            trunk_hi = len(path) - 2
        if trunk_hi < trunk_lo:
            return False
        for i in range(trunk_lo, trunk_hi):
            if not self.straight_inside(path[i], path[i + 1]):
                # On the offset edge the clearance is required+margin, which
                # passes straight_inside. A numerical dip just under the
                # straight buffer still has to clear the inset itself.
                if _segment_min_distance(path[i], path[i + 1], self.edge_a, self.edge_b) <= self.required + 0.002:
                    return False
                mid = ((path[i][0] + path[i + 1][0]) * 0.5, (path[i][1] + path[i + 1][1]) * 0.5)
                if self.signed(mid) <= self.required:
                    return False
        return True


def _connector_ok(outer, gate, region: TravelRegion) -> bool:
    """Short inward hop from an extrusion endpoint to the offset polygon."""
    length = region._physical(outer, gate)
    if length > ACCESS_CAP_MM + 1e-6:
        return False
    if length < 1e-9:
        return True
    c0 = region.signed(outer)
    c1 = region.signed(gate)
    if c0 < -CONTACT_MM:
        return False
    samples = []
    for i in range(1, 8):
        t = i / 8.0
        samples.append((outer[0] + t * (gate[0] - outer[0]), outer[1] + t * (gate[1] - outer[1])))
    signed = [region.signed(p) for p in samples]
    if any(s < -CONTACT_MM for s in signed):
        return False
    # Reaching the inset is the entry. A hop that stays under the inset
    # has to move inward, not slide along the wall.
    if c1 <= region.required and max(c1, max(signed)) - c0 < 0.05:
        return False
    if min(signed + [c1]) + 1e-6 < c0:
        return False
    return True


def _point_in_ring(point, ring: np.ndarray) -> bool:
    pts = np.asarray(point, dtype=np.float64).reshape(1, 2)
    edge_b = np.roll(ring, -1, axis=0)
    return bool(_inside_edges(pts, ring, edge_b)[0])


def _dist_point_ring(point, ring: np.ndarray) -> float:
    pts = np.asarray(point, dtype=np.float64).reshape(1, 2)
    return float(_distance_to_edges(pts, ring, np.roll(ring, -1, axis=0))[0])


def _nearest_on_ring(point, ring: np.ndarray, physical=(1.0, 1.0)):
    """Nearest ring point in the physical travel metric. `t` is still the edge fraction."""
    scale = np.asarray(physical, dtype=np.float64)
    a = ring * scale
    b = np.roll(ring, -1, axis=0) * scale
    ab = b - a
    lab2 = np.einsum("ij,ij->i", ab, ab) + 1e-18
    p = np.asarray(point, dtype=np.float64) * scale
    rel = p - a
    t = np.clip(np.einsum("ij,ij->i", rel, ab) / lab2, 0.0, 1.0)
    proj = a + ab * t[:, None]
    delta = proj - p
    dist = np.sqrt(np.einsum("ij,ij->i", delta, delta))
    idx = int(np.argmin(dist))
    q = (float(ring[idx, 0] + t[idx] * (ring[(idx + 1) % len(ring), 0] - ring[idx, 0])),
         float(ring[idx, 1] + t[idx] * (ring[(idx + 1) % len(ring), 1] - ring[idx, 1])))
    return float(dist[idx]), q, idx, float(t[idx])


def _cumlen(ring: np.ndarray):
    nxt = np.roll(ring, -1, axis=0)
    edge = np.sqrt(np.sum((nxt - ring) ** 2, axis=1))
    cum = np.zeros(len(ring) + 1)
    cum[1:] = np.cumsum(edge)
    return cum, edge


def _boundary_between(start, end, ring: np.ndarray):
    """Shorter walk on `ring` from the projection of start to the projection of end."""
    ds, qs, es, ts = _nearest_on_ring(start, ring)
    de, qe, ee, te = _nearest_on_ring(end, ring)
    if ds > 1e-3 or de > 1e-3:
        # Caller should already have snapped onto the ring.
        if _hypot(start[0] - qs[0], start[1] - qs[1]) > 1e-4:
            return None
        if _hypot(end[0] - qe[0], end[1] - qe[1]) > 1e-4:
            return None
    walk = _shorter_walk(ring, es, ts, qs, ee, te, qe)
    if _segment_inside_ring(qs, qe, ring):
        # The original chord is not this one. A chord of the offset polygon
        # that stays inside is the straight case and was already kept.
        # Between two boundary points the route stays on the polygon.
        return _dedupe([qs] + walk)
    return _dedupe([qs] + walk)


def _connect_inside(start, end, ring: np.ndarray):
    """Original chord where it stays in the ring; shorter boundary where it leaves."""
    if _segment_inside_ring(start, end, ring):
        return [start, end]
    hits = _ring_intersections(start, end, ring)
    if len(hits) < 1:
        return _boundary_between(start, end, ring)
    hits.sort(key=lambda item: item[0])
    first = hits[0]
    last = hits[-1]
    walk = _shorter_walk(ring, first[1], first[2], first[3], last[1], last[2], last[3])
    return _dedupe([start, first[3]] + walk + [end])


def _segment_inside_ring(start, end, ring: np.ndarray) -> bool:
    a = np.asarray(start, dtype=np.float64)
    b = np.asarray(end, dtype=np.float64)
    if float(np.linalg.norm(b - a)) < 1e-9:
        return _point_in_ring(start, ring) or _dist_point_ring(start, ring) <= 1e-4
    edge_b = np.roll(ring, -1, axis=0)
    if _segments_hit_any(a, b, ring, edge_b):
        # Touches at the endpoints only are still inside when the midpoint is.
        hits = _ring_intersections(start, end, ring)
        proper = [h for h in hits if 1e-4 < h[0] < 1.0 - 1e-4]
        if proper:
            return False
    mid = (a + b) * 0.5
    return bool(_inside_edges(mid.reshape(1, 2), ring, edge_b)[0]) or _dist_point_ring(tuple(mid), ring) <= 1e-4


def _ring_intersections(start, end, ring: np.ndarray):
    hits = []
    n = len(ring)
    a = np.asarray(start, dtype=np.float64)
    b = np.asarray(end, dtype=np.float64)
    for i in range(n):
        hit = _seg_hit(a, b, ring[i], ring[(i + 1) % n])
        if hit is None:
            continue
        t, u, p = hit
        if -1e-6 <= t <= 1.0 + 1e-6:
            hits.append((t, i, u, p))
    return hits


def _shorter_walk(ring, edge_a, t_a, point_a, edge_b, t_b, point_b):
    """Points strictly after point_a up to and including point_b, shorter way."""
    n = len(ring)
    cum, edge = _cumlen(ring)
    total = float(cum[-1])
    if total < 1e-9:
        return [point_b]
    pos_a = float(cum[edge_a] + t_a * edge[edge_a])
    pos_b = float(cum[edge_b] + t_b * edge[edge_b])
    forward = (pos_b - pos_a) % total
    backward = (pos_a - pos_b) % total
    points = []
    if forward <= backward + 1e-9:
        idx = (edge_a + 1) % n
        guard = 0
        while idx != (edge_b + 1) % n and guard <= n:
            vertex = (float(ring[idx][0]), float(ring[idx][1]))
            points.append(vertex)
            idx = (idx + 1) % n
            guard += 1
    else:
        idx = edge_a
        guard = 0
        while idx != edge_b and guard <= n:
            vertex = (float(ring[idx][0]), float(ring[idx][1]))
            points.append(vertex)
            idx = (idx - 1) % n
            guard += 1
    if not points or _hypot(points[-1][0] - point_b[0], points[-1][1] - point_b[1]) > 1e-6:
        points.append(point_b)
    return points


def _dedupe(points):
    if not points:
        return []
    out = [points[0]]
    for point in points[1:]:
        if _hypot(point[0] - out[-1][0], point[1] - out[-1][1]) > 1e-6:
            out.append(point)
    return out


def slice_belt_loops(triangles: np.ndarray, machine_z: float, xmz_max: float, origin_delta: float = 0.55, z0: float = 0.651):
    """Closed loops of one printed belt layer, in (stl_y, stl_z).

    The plane is the one that seats this insole's outer walls:
    stl_x - stl_z = (max(stl_x - stl_z) - origin_delta) - (machine_z - z0).
    """
    level = (float(xmz_max) - origin_delta) - (float(machine_z) - z0)
    tris = np.asarray(triangles, dtype=np.float64)
    rolled = np.roll(tris, -1, axis=1)
    va = tris[:, :, 0] - tris[:, :, 2]
    vb = rolled[:, :, 0] - rolled[:, :, 2]
    denom = va - vb
    param = np.divide(va - level, denom, out=np.zeros_like(va), where=np.abs(denom) > 1e-12)
    ok = ((va <= level) != (vb <= level)) & (param >= 0.0) & (param <= 1.0)
    ii, ee = np.where(ok)
    if len(ii) == 0:
        return []
    hits: dict[int, list] = {}
    for ti, ei, tv in zip(ii.tolist(), ee.tolist(), param[ok].tolist()):
        point = tris[ti, ei] * (1.0 - tv) + rolled[ti, ei] * tv
        hits.setdefault(int(ti), []).append((float(point[1]), float(point[2])))
    starts = []
    ends = []
    for points in hits.values():
        if len(points) >= 2:
            starts.append(points[0])
            ends.append(points[1])
    return _chain_loops(starts, ends)


def _chain_loops(starts, ends, tol: float = 1e-4):
    if not starts:
        return []

    def key(point):
        return (int(round(point[0] / tol)), int(round(point[1] / tol)))

    xy = {}
    adj = defaultdict(list)
    for a, b in zip(starts, ends):
        ka, kb = key(a), key(b)
        if ka == kb:
            continue
        xy.setdefault(ka, a)
        xy.setdefault(kb, b)
        adj[ka].append(kb)
        adj[kb].append(ka)
    if any(len(set(neighbors)) != 2 for neighbors in adj.values()):
        raise ValueError("open or branching STL intersection")
    used = set()
    loops = []
    for start in list(adj):
        for nxt in adj[start]:
            if (start, nxt) in used:
                continue
            keys = [start]
            prev, cur = start, nxt
            used.add((start, nxt))
            used.add((nxt, start))
            guard = 0
            while cur != start and guard <= len(adj) + 2:
                keys.append(cur)
                nbrs = [n for n in adj[cur] if n != prev]
                if not nbrs:
                    break
                nxt2 = nbrs[0]
                used.add((cur, nxt2))
                used.add((nxt2, cur))
                prev, cur = cur, nxt2
                guard += 1
            if cur == start and len(keys) >= 3:
                loops.append(np.asarray([xy[k] for k in keys], dtype=np.float64))
    return loops


def plane_from_machine(x: float, y: float, x_offset: float = 140.0):
    return (x - x_offset, y / math.sqrt(2.0))


def machine_from_plane(px: float, py: float, x_offset: float = 140.0):
    return (px + x_offset, py * math.sqrt(2.0))


def route_interior(start, end, loops, wall_width: float, physical=(1.0, 1.0)):
    """Route one travel on the STL section. Returns a polyline or None."""
    region = TravelRegion(loops, wall_width, physical=physical)
    return region.route(start, end)


def make_region(loops, wall_width: float, physical=(1.0, 1.0)) -> TravelRegion:
    return TravelRegion(loops, wall_width, physical=physical)
