"""Seam-anchored wall loops and interior travel for the ApexCore insole.

Wall contours stay on their baseline paths. A closed contour is one
uninterrupted extrusion, and its start vertex is the point nearest the
layer's underside seam. Non-extruding moves are routed through the
interior of that wall, off the wall centerline, except for a short radial
entry and exit at the extrusion endpoints.

The layer-change retract, bare Z, underside seam adjustment, and unretract
are copied unchanged. No travel retract and no Z hop is inserted.
"""

from __future__ import annotations

import json
import math
import re
from heapq import heappop, heappush
from pathlib import Path

import numpy as np

from interior_route import _distance_to_edges, _inside_edges, orient_ccw, polygon_area

_AXIS = re.compile(r"([XYZEF])(-?(?:\d+\.?\d*|\.\d+))")

# Standoff at which a cell costs the same as open space. Closer cells cost
# more, which is what pulls a route off a wall. The nozzle radius is 0.5 mm.
PREFER_CLEAR_MM = 2.0
RIDE_CLEAR_MM = 0.50
RIDE_PEAK_MM = 1.25
RIDE_RUN_MM = 3.0
ACCESS_MIN_MM = 1.5
ACCESS_MAX_MM = 4.0
OUTSIDE_TOL_MM = 0.15
SAMPLE_MM = 0.30
GRID_MM = 0.25
SEAM_TIE_MM = 0.02
Z_SPLIT = 113.2

_NEIGHBORS = (
    (-1, 0, 1.0),
    (1, 0, 1.0),
    (0, -1, 1.0),
    (0, 1, 1.0),
    (-1, -1, math.sqrt(2.0)),
    (-1, 1, math.sqrt(2.0)),
    (1, -1, math.sqrt(2.0)),
    (1, 1, math.sqrt(2.0)),
)


def _hypot(x, y) -> float:
    return math.hypot(x, y)


def _axes(cmd: str) -> dict:
    return {m.group(1): float(m.group(2)) for m in _AXIS.finditer(cmd)}


def _fmt(x: float, y: float, feed: float) -> str:
    return f"G1 X{x:.3f} Y{y:.3f} F{int(round(float(feed)))} ;interior"


def _q3(value: float) -> float:
    return float(f"{value:.3f}")


def _weight(clear: float) -> float:
    """Cheaper as the nozzle moves off the wall, up to a 2 mm standoff.

    Past 2 mm every cell costs the same, so a wide bay is crossed rather
    than pulled to its exact center. Under 2 mm the cost rises with the
    square of the missing clearance, which is what pulls a route off a wall
    it would otherwise follow.
    """
    span = min(max(clear, 0.15), 2.0)
    return (2.0 / span) ** 2


def _box_max(values: np.ndarray, rad: int) -> np.ndarray:
    """Max in a square neighborhood. The border outside the array is zero."""
    horiz = values.copy()
    for delta in range(1, rad + 1):
        left = np.zeros_like(values)
        right = np.zeros_like(values)
        left[:, :-delta] = values[:, delta:]
        right[:, delta:] = values[:, :-delta]
        np.maximum(horiz, left, out=horiz)
        np.maximum(horiz, right, out=horiz)
    peak = horiz.copy()
    for delta in range(1, rad + 1):
        up = np.zeros_like(horiz)
        down = np.zeros_like(horiz)
        up[:-delta] = horiz[delta:]
        down[delta:] = horiz[:-delta]
        np.maximum(peak, up, out=peak)
        np.maximum(peak, down, out=peak)
    return peak


def _too_close(clearance: float, peak: float) -> bool:
    """True when a sample follows a wall that has room beside it."""
    if clearance < RIDE_CLEAR_MM and peak >= RIDE_PEAK_MM:
        return True
    return peak >= 2.0 and clearance < 1.2


def _open_ring(points) -> np.ndarray:
    arr = np.asarray(points, dtype=np.float64)
    if len(arr) >= 2 and _hypot(arr[0, 0] - arr[-1, 0], arr[0, 1] - arr[-1, 1]) <= 1e-6:
        arr = arr[:-1]
    return arr


def seam_vertex(points, seam) -> int:
    """Index of the vertex nearest the underside seam.

    Ties keep the lower point, then the lower X. `points` may repeat the
    first vertex at the end; that repeat is not a candidate.
    """
    ring = _open_ring(points)
    sx, sy = seam
    best = None
    for i, (x, y) in enumerate(ring):
        key = (_hypot(x - sx, y - sy), y, x, i)
        if best is None or key < best[0]:
            best = (key, i)
    return 0 if best is None else best[1]


def rotate_closed(points, seam):
    """Rotate a closed loop so extrusion starts at the seam vertex.

    The cyclic order is unchanged. The returned list repeats the start at
    the end. A loop that already starts on a nearest vertex is returned in
    its original order.
    """
    ring = [(float(x), float(y)) for x, y in _open_ring(points)]
    if len(ring) < 3:
        return list(points)
    index = seam_vertex(ring, seam)
    start = ring[0]
    chosen = ring[index]
    if _hypot(start[0] - chosen[0], start[1] - chosen[1]) <= SEAM_TIE_MM:
        rotated = ring
    else:
        rotated = ring[index:] + ring[:index]
    return rotated + [rotated[0]]


def _edges(loops) -> tuple[np.ndarray, np.ndarray]:
    parts_a = []
    parts_b = []
    for loop in loops:
        ring = _open_ring(loop)
        if len(ring) < 2:
            continue
        parts_a.append(ring)
        parts_b.append(np.roll(ring, -1, axis=0))
    if not parts_a:
        return np.zeros((0, 2)), np.zeros((0, 2))
    return np.vstack(parts_a), np.vstack(parts_b)


def _proper_hits(a, b, edge_a, edge_b):
    """Parameters on ab where it properly crosses a wall edge."""
    if len(edge_a) == 0:
        return []
    ax, ay = float(a[0]), float(a[1])
    bx, by = float(b[0]), float(b[1])
    rx, ry = bx - ax, by - ay
    sx = edge_b[:, 0] - edge_a[:, 0]
    sy = edge_b[:, 1] - edge_a[:, 1]
    den = rx * sy - ry * sx
    scale = np.maximum(1.0, np.abs(rx) + np.abs(ry) + np.abs(sx) + np.abs(sy))
    parallel = np.abs(den) <= 1e-12 * scale
    den_safe = np.where(parallel, 1.0, den)
    qpx = edge_a[:, 0] - ax
    qpy = edge_a[:, 1] - ay
    t = (qpx * sy - qpy * sx) / den_safe
    u = (qpx * ry - qpy * rx) / den_safe
    hit = (~parallel) & (t > 1e-3) & (t < 1.0 - 1e-3) & (u >= -1e-9) & (u <= 1.0 + 1e-9)
    if not np.any(hit):
        return []
    return [float(v) for v in t[hit]]


class WallInteriorRouter:
    """Clearance-biased routes inside one wall loop.

    `free_loop` is the cavity the trunk must stay in (the inner wall when
    the layer has one, otherwise the outer wall). `wall_loops` are the
    centerlines a route must not cross or follow.
    """

    def __init__(self, free_loop, wall_loops, step: float = GRID_MM):
        ring = orient_ccw(_open_ring(free_loop))
        self.free = ring
        self.empty = len(ring) < 3 or abs(polygon_area(ring)) < 1.0
        self.edge_a, self.edge_b = _edges([ring])
        self.wall_a, self.wall_b = _edges(wall_loops if wall_loops else [ring])
        self.step = float(step)
        self._grid = None
        if not self.empty:
            self._build_grid()

    def _build_grid(self) -> None:
        step = self.step
        mins = self.free.min(axis=0) - step
        maxs = self.free.max(axis=0) + step
        xs = np.arange(mins[0], maxs[0] + step * 0.5, step)
        ys = np.arange(mins[1], maxs[1] + step * 0.5, step)
        if len(xs) < 2 or len(ys) < 2:
            self.empty = True
            return
        xx, yy = np.meshgrid(xs, ys)
        pts = np.column_stack([xx.ravel(), yy.ravel()])
        inside = _inside_edges(pts, self.edge_a, self.edge_b).reshape(len(ys), len(xs))
        clear = np.zeros(inside.shape, dtype=np.float64)
        if inside.any():
            flat = _distance_to_edges(pts, self.wall_a, self.wall_b)
            clear = flat.reshape(inside.shape)
            clear = np.where(inside, clear, 0.0)
        rad = max(1, int(round(3.0 / step)))
        peak = _box_max(clear, rad)
        self._grid = {"xs": xs, "ys": ys, "inside": inside, "clear": clear, "peak": peak}

    def signed_clear(self, point) -> float:
        pts = np.asarray(point, dtype=np.float64).reshape(1, 2)
        dist = float(_distance_to_edges(pts, self.wall_a, self.wall_b)[0])
        if self.edge_a.size == 0:
            return -dist
        inside = bool(_inside_edges(pts, self.edge_a, self.edge_b)[0])
        return dist if inside else -dist

    def _caps(self, start, end) -> tuple[float, float]:
        def cap(point):
            # A bead in the shell sits outside the inner wall. The radial
            # access is the gap from that bead to the boundary, not a fixed
            # 4 mm, and it must not grow long enough to hide a trunk cut.
            if self.edge_a.size == 0 or self.signed_clear(point) > 0.15:
                return ACCESS_MAX_MM
            _point, dist = self._project(point)
            return min(8.0, max(ACCESS_MAX_MM, dist + 0.8))

        return cap(start), cap(end)

    def _lookup(self, x: float, y: float):
        grid = self._grid
        if grid is None:
            return None
        xs, ys = grid["xs"], grid["ys"]
        j = int(round((x - xs[0]) / self.step))
        i = int(round((y - ys[0]) / self.step))
        if i < 0 or j < 0 or i >= len(ys) or j >= len(xs):
            return None
        return i, j, float(grid["clear"][i, j]), float(grid["peak"][i, j]), bool(grid["inside"][i, j])

    def measure(self, path) -> dict:
        """Crossing, ride, and outside length beyond the radial access caps."""
        result = {"cross": 0, "ride_mm": 0.0, "outside_mm": 0.0, "length_mm": 0.0}
        if self.empty or len(path) < 2:
            return result
        cap0, cap1 = self._caps(path[0], path[-1])
        samples = []
        spacing = []
        hits = []
        along = 0.0
        for a, b in zip(path, path[1:]):
            a = np.asarray(a, dtype=np.float64)
            b = np.asarray(b, dtype=np.float64)
            length = float(np.linalg.norm(b - a))
            result["length_mm"] += length
            if length < 1e-9:
                continue
            for t in _proper_hits(a, b, self.wall_a, self.wall_b):
                hits.append(along + t * length)
            n = max(1, int(math.ceil(length / SAMPLE_MM)))
            ds = length / n
            ts = (np.arange(n) + 0.5) / n
            pts = a + (b - a) * ts[:, None]
            samples.append(pts)
            spacing.append(np.full(n, ds))
            along += length
        total = result["length_mm"]
        result["cross"] = sum(1 for dist_s in hits if dist_s > cap0 and total - dist_s > cap1)
        if not samples:
            return result
        pts = np.vstack(samples)
        ds = np.concatenate(spacing)
        dist_s = np.cumsum(ds) - ds * 0.5
        # cumsum above is not the true along-distance when segments differ.
        # Rebuild along-distance from the recorded segment samples.
        dist_s = []
        cursor = 0.0
        for block, block_ds in zip(samples, spacing):
            # block_ds is an array of equal steps; the block starts at `cursor`.
            step = float(block_ds[0])
            for i in range(len(block)):
                dist_s.append(cursor + (i + 0.5) * step)
            cursor += step * len(block)
        dist_s = np.asarray(dist_s)
        active = (dist_s > cap0) & (total - dist_s > cap1)
        if not np.any(active):
            return result
        active_pts = pts[active]
        active_ds = ds[active]
        inside = _inside_edges(active_pts, self.edge_a, self.edge_b)
        clearance = _distance_to_edges(active_pts, self.wall_a, self.wall_b)
        peaks = np.empty(len(active_pts))
        for i, point in enumerate(active_pts):
            got = self._lookup(float(point[0]), float(point[1]))
            peaks[i] = got[3] if got is not None else float(clearance[i])
        outside = (~inside) & (clearance > OUTSIDE_TOL_MM)
        result["outside_mm"] = float(active_ds[outside].sum())
        riding = np.array(
            [_too_close(float(clearance[i]), float(peaks[i])) for i in range(len(active_pts))],
            dtype=bool,
        ) & (~outside)
        run = 0.0
        for flag, step in zip(riding, active_ds):
            if flag:
                run += float(step)
            else:
                if run > RIDE_RUN_MM:
                    result["ride_mm"] += run
                run = 0.0
        if run > RIDE_RUN_MM:
            result["ride_mm"] += run
        return result

    def violates(self, path) -> str:
        stats = self.measure(path)
        if stats["cross"]:
            return "cross"
        if stats["outside_mm"] > 0.4:
            return "outside"
        if stats["ride_mm"] > 0.0:
            return "ride"
        return ""

    def _snap(self, point):
        """Nearest interior cell that has stepped off the wall when one is close.

        A cell that merely clips the boundary is a poor gate: the search can
        start in a disconnected sliver. A cell about 1 mm inside is preferred
        when it is only a short radial step farther than the nearest cell.
        """
        grid = self._grid
        xs, ys = grid["xs"], grid["ys"]
        inside, clear = grid["inside"], grid["clear"]
        j0 = int(round((point[0] - xs[0]) / self.step))
        i0 = int(round((point[1] - ys[0]) / self.step))
        reach = 14.0
        rad = int(math.ceil(reach / self.step))
        found = []
        ny, nx = inside.shape
        for di in range(-rad, rad + 1):
            i = i0 + di
            if i < 0 or i >= ny:
                continue
            for dj in range(-rad, rad + 1):
                j = j0 + dj
                if j < 0 or j >= nx or not inside[i, j]:
                    continue
                dist = _hypot(xs[j] - point[0], ys[i] - point[1])
                if dist > reach:
                    continue
                found.append((dist, float(clear[i, j]), i, j))
        if not found:
            return None
        # A boundary sliver is often disconnected from the cavity. Step in
        # until the cell has real clearance when any such cell is in reach.
        for floor in (0.8, 0.45, 0.2, 0.0):
            pool = [item for item in found if item[1] >= floor]
            if pool:
                pool.sort()
                return pool[0][2], pool[0][3]
        return None

    def _main_component(self):
        """Inside cells connected to the widest part of the cavity.

        Boundary slivers are inside the polygon and closer to a tip than the
        real corridor, but a search that starts in one never reaches the bay.
        """
        cached = getattr(self, "_main", None)
        if cached is not None:
            return cached
        grid = self._grid
        inside, clear = grid["inside"], grid["clear"]
        ny, nx = inside.shape
        peak = np.where(inside, clear, -1.0)
        iy, ix = np.unravel_index(int(np.argmax(peak)), peak.shape)
        seen = np.zeros_like(inside)
        if inside[iy, ix]:
            stack = [(int(iy), int(ix))]
            seen[iy, ix] = True
            while stack:
                i, j = stack.pop()
                for di, dj in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                    ni, nj = i + di, j + dj
                    if 0 <= ni < ny and 0 <= nj < nx and inside[ni, nj] and not seen[ni, nj]:
                        seen[ni, nj] = True
                        stack.append((ni, nj))
        self._main = seen
        return seen

    def _project(self, point):
        """Closest point on the free-loop boundary and its distance."""
        p = np.asarray(point, dtype=np.float64)
        edge = self.edge_b - self.edge_a
        length2 = np.maximum(np.sum(edge * edge, axis=1), 1e-12)
        t = np.clip(np.sum((p - self.edge_a) * edge, axis=1) / length2, 0.0, 1.0)
        projected = self.edge_a + edge * t[:, None]
        dist = np.linalg.norm(projected - p, axis=1)
        index = int(np.argmin(dist))
        return (float(projected[index, 0]), float(projected[index, 1])), float(dist[index])

    def _nearest_main(self, point, reach: float = 8.0):
        """Nearest main-cavity cell to `point`, within `reach` mm."""
        grid = self._grid
        xs, ys = grid["xs"], grid["ys"]
        seen = self._main_component()
        j0 = int(round((point[0] - xs[0]) / self.step))
        i0 = int(round((point[1] - ys[0]) / self.step))
        rad = int(math.ceil(reach / self.step))
        ny, nx = seen.shape
        best = None
        best_dist = reach
        for di in range(-rad, rad + 1):
            i = i0 + di
            if i < 0 or i >= ny:
                continue
            row = seen[i]
            for dj in range(-rad, rad + 1):
                j = j0 + dj
                if j < 0 or j >= nx or not row[j]:
                    continue
                dist = _hypot(xs[j] - point[0], ys[i] - point[1])
                if dist < best_dist:
                    best_dist = dist
                    best = (i, j)
        return best

    def _approach(self, point, gate):
        """Reach an interior cell from an endpoint without cutting the wall.

        A straight hop to the clearance gate is kept when it stays inside.
        A tip that the straight hop would cut is entered at the boundary
        point nearest the endpoint, then at the closest cell of the main
        cavity. The crossing sits on that boundary point, inside the radial
        access, instead of on a chord across the hollow.
        """
        xs, ys = self._grid["xs"], self._grid["ys"]
        target = (float(xs[gate[1]]), float(ys[gate[0]]))
        # The gate is an interior cell, not an extrusion endpoint, so a
        # crossing next to it is a cut. Only the real endpoint gets a cap.
        access = self._caps(point, point)[0]
        if self._segment_ok(point, target, point, target, access, 0.4):
            return [point], gate
        signed = self.signed_clear(point)
        if signed < 0.3 and self.edge_a.size:
            anchor, dist = self._project(point)
            path = [point]
            if dist > 0.05:
                path.append(anchor)
        else:
            anchor = point
            path = [point]
        near = self._nearest_main(anchor)
        if near is None:
            return path, gate
        cell = (float(xs[near[1]]), float(ys[near[0]]))
        if _hypot(cell[0] - path[-1][0], cell[1] - path[-1][1]) > 1e-6:
            path.append(cell)
        return path, near

    def _search(self, i0, j0, i1, j1, forbid_cuts: bool = True):
        grid = self._grid
        inside, clear = grid["inside"], grid["clear"]
        xs, ys = grid["xs"], grid["ys"]
        ny, nx = inside.shape
        if not inside[i0, j0] or not inside[i1, j1]:
            return None
        n = ny * nx
        g_score = np.full(n, np.inf)
        parent = np.full(n, -1, dtype=np.int32)
        closed = np.zeros(n, dtype=bool)
        start = i0 * nx + j0
        goal = i1 * nx + j1
        g_score[start] = 0.0
        heap = [(0.0, i0, j0)]
        expansions = 0
        while heap:
            _f, ci, cj = heappop(heap)
            cur = ci * nx + cj
            if closed[cur]:
                continue
            closed[cur] = True
            expansions += 1
            if cur == goal:
                break
            if expansions > n * 2:
                return None
            base = float(clear[ci, cj])
            for di, dj, scale in _NEIGHBORS:
                ni, nj = ci + di, cj + dj
                if ni < 0 or nj < 0 or ni >= ny or nj >= nx or not inside[ni, nj]:
                    continue
                if di != 0 and dj != 0 and (not inside[ci + di, cj] or not inside[ci, nj]):
                    continue
                nid = ni * nx + nj
                if closed[nid]:
                    continue
                dest = float(clear[ni, nj])
                # Only a step near the centerline can cut a corner of the wall.
                # Cells clear of the wall by more than the step cannot reach it.
                # A thin toe is entirely near the centerline, so the filter is
                # optional: the caller retries without it when it disconnects.
                if (
                    forbid_cuts
                    and min(base, dest) < self.step * 1.2
                    and _proper_hits((xs[cj], ys[ci]), (xs[nj], ys[ni]), self.wall_a, self.wall_b)
                ):
                    continue
                step = self.step * scale
                cost = g_score[cur] + step * max(_weight(base), _weight(dest))
                if cost < g_score[nid]:
                    g_score[nid] = cost
                    parent[nid] = cur
                    heuristic = _hypot(xs[nj] - xs[j1], ys[ni] - ys[i1])
                    heappush(heap, (cost + heuristic, ni, nj))
        if not np.isfinite(g_score[goal]):
            return None
        cells = []
        cur = goal
        guard = 0
        while cur != -1 and guard <= n:
            i, j = divmod(cur, nx)
            cells.append((float(xs[j]), float(ys[i])))
            if cur == start:
                break
            cur = int(parent[cur])
            guard += 1
        cells.reverse()
        return cells

    def _segment_ok(self, a, b, start, end, cap0, cap1) -> bool:
        a = np.asarray(a, dtype=np.float64)
        b = np.asarray(b, dtype=np.float64)
        length = float(np.linalg.norm(b - a))
        if length < 1e-9:
            return True
        for t in _proper_hits(a, b, self.wall_a, self.wall_b):
            point = a + (b - a) * t
            if _hypot(point[0] - start[0], point[1] - start[1]) > cap0 and _hypot(
                point[0] - end[0], point[1] - end[1]
            ) > cap1:
                return False
        n = max(2, int(math.ceil(length / SAMPLE_MM)))
        ts = np.linspace(0.0, 1.0, n)
        pts = a + (b - a) * ts[:, None]
        inside = _inside_edges(pts, self.edge_a, self.edge_b)
        dist = _distance_to_edges(pts, self.wall_a, self.wall_b)
        start_a = np.asarray(start, dtype=np.float64)
        end_a = np.asarray(end, dtype=np.float64)
        for point, inn, clearance in zip(pts, inside, dist):
            if _hypot(point[0] - start_a[0], point[1] - start_a[1]) <= cap0:
                continue
            if _hypot(point[0] - end_a[0], point[1] - end_a[1]) <= cap1:
                continue
            if not inn and clearance > OUTSIDE_TOL_MM:
                return False
            got = self._lookup(float(point[0]), float(point[1]))
            peak = got[3] if got is not None else float(clearance)
            if _too_close(float(clearance), peak):
                return False
        return True

    def _pull(self, points, start, end, cap0, cap1):
        if len(points) <= 2:
            return points
        out = [points[0]]
        i = 0
        last = len(points) - 1
        while i < last:
            best = i + 1
            lo, hi = i + 1, last
            while lo <= hi:
                mid = (lo + hi) // 2
                if self._segment_ok(points[i], points[mid], start, end, cap0, cap1):
                    best = mid
                    lo = mid + 1
                else:
                    hi = mid - 1
            out.append(points[best])
            i = best
        return out

    def route(self, start, end):
        """Polyline from start to end, or None when no interior route exists."""
        start = (float(start[0]), float(start[1]))
        end = (float(end[0]), float(end[1]))
        if _hypot(end[0] - start[0], end[1] - start[1]) < 1e-9:
            return [start]
        if self.empty or self._grid is None:
            return None
        cap0, cap1 = self._caps(start, end)
        if self._segment_ok(start, end, start, end, cap0, cap1):
            return [start, end]
        gate_s = self._snap(start)
        gate_e = self._snap(end)
        if gate_s is None or gate_e is None:
            return None
        entry, snapped_s = self._approach(start, gate_s)
        exit_walk, snapped_e = self._approach(end, gate_e)
        if snapped_s is None or snapped_e is None:
            return None
        if snapped_s == snapped_e:
            cells = []
        else:
            cells = self._search(snapped_s[0], snapped_s[1], snapped_e[0], snapped_e[1])
            if cells is None:
                cells = self._search(snapped_s[0], snapped_s[1], snapped_e[0], snapped_e[1], forbid_cuts=False)
            if cells is None:
                return None
        dense = list(entry)
        for point in cells:
            if _hypot(point[0] - dense[-1][0], point[1] - dense[-1][1]) > 1e-6:
                dense.append(point)
        for point in reversed(exit_walk):
            if _hypot(point[0] - dense[-1][0], point[1] - dense[-1][1]) > 1e-6:
                dense.append(point)
        dense[-1] = end
        pulled = self._pull(dense, start, end, cap0, cap1)
        pulled[0] = start
        pulled[-1] = end
        if not self.violates(pulled):
            return pulled
        if not self.violates(dense):
            return dense
        return None


def _is_motion(raw: str) -> bool:
    cmd = raw.split(";", 1)[0].strip()
    return cmd.startswith("G0") or cmd.startswith("G1")


def _motion_kind(raw: str, x, y):
    """Classify one motion. Returns (kind, x, y, nx, ny, e, feed) or None."""
    cmd = raw.split(";", 1)[0].strip()
    if not cmd.startswith("G0") and not cmd.startswith("G1"):
        return None
    axes = _axes(cmd)
    nx = axes.get("X", x)
    ny = axes.get("Y", y)
    has_xy = "X" in axes or "Y" in axes
    has_z = "Z" in axes
    e = axes.get("E")
    feed = axes.get("F")
    if e is not None and e > 1e-9 and has_xy and x is not None and nx is not None:
        kind = "extrude"
    elif e is not None and e < -1e-9 and not has_xy and not has_z:
        kind = "retract"
    elif e is not None and e > 1e-9 and not has_xy and not has_z:
        kind = "unretract"
    elif has_z and not has_xy and e is None:
        kind = "z"
    elif has_xy and (e is None or abs(e) <= 1e-9) and not has_z and x is not None:
        kind = "travel"
    else:
        kind = "other"
    return kind, x, y, nx, ny, e, feed


def _band(z) -> str:
    if z is None:
        return "first"
    return "first" if z < Z_SPLIT else "second"


def _empty_band():
    return {
        "chains": 0,
        "locked": 0,
        "kept": 0,
        "rerouted": 0,
        "unrouted": 0,
        "travel_mm_before": 0.0,
        "travel_mm_after": 0.0,
        "cross_before": 0,
        "cross_after": 0,
        "ride_mm_before": 0.0,
        "ride_mm_after": 0.0,
        "outside_mm_before": 0.0,
        "outside_mm_after": 0.0,
    }


def _add_measure(bucket, stats, key_cross, key_ride, key_out, key_len):
    bucket[key_cross] += stats["cross"]
    bucket[key_ride] += stats["ride_mm"]
    bucket[key_out] += stats["outside_mm"]
    bucket[key_len] += stats["length_mm"]


def _split_contours(wall_loops) -> list:
    """Wall chains of one feature on one layer whose ends meet."""
    groups = {}
    for loop in wall_loops:
        groups.setdefault((loop["layer"], loop["feature"]), []).append(loop)
    splits = []
    for (layer, feature), loops in groups.items():
        if len(loops) < 2:
            continue
        for left, right in zip(loops, loops[1:]):
            a = left["pts"][-1]
            b = right["pts"][0]
            if _hypot(a[0] - b[0], a[1] - b[1]) <= 0.05:
                splits.append({"layer": layer, "feature": feature})
    return splits


def _unrouted(chain, why: str) -> dict:
    start, end = chain["pts"][0], chain["pts"][-1]
    return {
        "layer": chain["layer"],
        "z": chain["z"],
        "line": chain["lines"][0] + 1,
        "end_line": chain["lines"][-1] + 1,
        "x0": round(start[0], 3),
        "y0": round(start[1], 3),
        "x1": round(end[0], 3),
        "y1": round(end[1], 3),
        "why": why,
    }


def _emit_points(path) -> list:
    emitted = []
    prev = (_q3(path[0][0]), _q3(path[0][1]))
    for x, y in path[1:-1]:
        point = (_q3(x), _q3(y))
        if point != prev:
            emitted.append(point)
            prev = point
    end = (_q3(path[-1][0]), _q3(path[-1][1]))
    if not emitted or emitted[-1] != end:
        emitted.append(end)
    return emitted


def _parse(lines):
    """One pass: travels, wall loops, seam points, and the pre-Z lock."""
    motions = []
    x = y = None
    feature = ""
    layer = 0
    z = None
    for lineno, raw in enumerate(lines):
        if raw.startswith(";LAYER_CHANGE"):
            layer += 1
            z = None
            continue
        if layer and raw.startswith(";Z:") and z is None:
            try:
                z = float(raw.split(":", 1)[1])
            except ValueError:
                z = None
        if raw.startswith(";TYPE:"):
            feature = raw.split(":", 1)[1].strip()
            continue
        kind_row = _motion_kind(raw, x, y)
        if kind_row is None:
            continue
        kind, x0, y0, nx, ny, _e, feed = kind_row
        motions.append(
            {
                "line": lineno,
                "kind": kind,
                "x": x0,
                "y": y0,
                "nx": nx,
                "ny": ny,
                "feed": 12000.0 if feed is None else feed,
                "feature": feature,
                "raw": raw,
                "layer": layer,
                "z": z,
            }
        )
        x, y = nx, ny
    before_z = set()
    for pos, rec in enumerate(motions[:-1]):
        if rec["kind"] == "travel" and motions[pos + 1]["kind"] == "z":
            before_z.add(rec["line"])
    pending_retract = False
    chains = []
    current = None
    wall_loops = []
    wall_current = None
    layer_seam = {}

    def close_travel():
        nonlocal current
        if current is not None:
            chains.append(current)
            current = None

    def close_wall():
        nonlocal wall_current
        if wall_current is not None and len(wall_current["pts"]) >= 2:
            wall_loops.append(wall_current)
        wall_current = None

    for rec in motions:
        kind = rec["kind"]
        raw = rec["raw"]
        if kind == "retract":
            close_travel()
            close_wall()
            pending_retract = True
            continue
        if kind == "unretract":
            close_travel()
            close_wall()
            pending_retract = False
            continue
        if kind == "z":
            close_travel()
            close_wall()
            continue
        if kind == "extrude":
            close_travel()
            feat = rec["feature"]
            if feat in ("Inner wall", "Outer wall"):
                start_mismatch = (
                    wall_current is None
                    or wall_current["feature"] != feat
                    or wall_current["layer"] != rec["layer"]
                    or _hypot(wall_current["pts"][-1][0] - rec["x"], wall_current["pts"][-1][1] - rec["y"]) > 0.02
                )
                if start_mismatch:
                    close_wall()
                    wall_current = {
                        "feature": feat,
                        "layer": rec["layer"],
                        "z": rec["z"],
                        "pts": [(rec["x"], rec["y"])],
                        "lines": [],
                    }
                wall_current["pts"].append((rec["nx"], rec["ny"]))
                wall_current["lines"].append(rec["line"])
            else:
                close_wall()
            continue
        if kind != "travel":
            close_travel()
            close_wall()
            continue
        if "underside seam adjustment" in raw and rec["nx"] is not None:
            layer_seam[rec["layer"]] = (rec["nx"], rec["ny"])
        locked = pending_retract or rec["line"] in before_z or "underside seam adjustment" in raw
        point = (rec["nx"], rec["ny"])
        joined = (
            current is not None
            and not current["locked"]
            and not locked
            and current["layer"] == rec["layer"]
            and _hypot(current["pts"][-1][0] - rec["x"], current["pts"][-1][1] - rec["y"]) <= 1e-3
        )
        if joined:
            current["pts"].append(point)
            current["lines"].append(rec["line"])
            continue
        close_travel()
        current = {
            "layer": rec["layer"],
            "z": rec["z"],
            "pts": [(rec["x"], rec["y"]), point],
            "lines": [rec["line"]],
            "feed": rec["feed"],
            "locked": locked,
        }
    close_travel()
    close_wall()
    if 1 not in layer_seam:
        for rec in motions:
            if rec["layer"] == 1 and rec["kind"] == "travel" and rec["line"] in before_z:
                layer_seam[1] = (rec["nx"], rec["ny"])
                break
    return chains, wall_loops, layer_seam


def _pick_free_ring(walls: list, *, require_closed_wall_loops: bool):
    inner = [w for w in walls if w["feature"] == "Inner wall"]
    outer = [w for w in walls if w["feature"] == "Outer wall"]
    pool = inner if inner else outer
    if not pool:
        return None
    if require_closed_wall_loops or len(pool) == 1:
        return pool[0]["pts"]
    return max(pool, key=lambda w: len(w["pts"]))["pts"]


def rewrite_text(
    text: str,
    *,
    require_closed_wall_loops: bool = True,
    z_split: float | None = None,
) -> tuple[str, dict]:
    """Return G-code with interior travels, plus a count report.

    Extrusion lines are copied unchanged. A wall loop that does not already
    start at its underside seam aborts the rewrite instead of moving beads.
    When ``require_closed_wall_loops`` is False, split wall extrusion chains are
  left in the file; routing uses the longest inner (or outer) loop on the layer.
    """
    split_z = Z_SPLIT if z_split is None else float(z_split)

    def band(z) -> str:
        if z is None:
            return "first"
        return "first" if z < split_z else "second"

    lines = text.splitlines()
    chains, wall_loops, layer_seam = _parse(lines)
    rotations = []
    for loop in wall_loops:
        seam = layer_seam.get(loop["layer"])
        if seam is None:
            continue
        ring = _open_ring(loop["pts"])
        index = seam_vertex(ring, seam)
        start = ring[0]
        chosen = ring[index]
        if _hypot(start[0] - chosen[0], start[1] - chosen[1]) > SEAM_TIE_MM:
            rotations.append(
                {
                    "layer": loop["layer"],
                    "z": loop["z"],
                    "feature": loop["feature"],
                    "from": [round(start[0], 3), round(start[1], 3)],
                    "to": [round(chosen[0], 3), round(chosen[1], 3)],
                }
            )
    if rotations:
        raise RuntimeError(
            f"{len(rotations)} wall loops do not start at the underside seam; "
            "refusing to emit until the extrusion order is rotated"
        )
    splits = _split_contours(wall_loops)
    if splits and require_closed_wall_loops:
        raise RuntimeError(f"{len(splits)} wall contours are split by a travel")

    by_layer = {}
    for loop in wall_loops:
        by_layer.setdefault(loop["layer"], []).append(loop)
    bands = {"first": _empty_band(), "second": _empty_band()}
    unrouted = []
    replace = {}
    routers = {}
    kept = rerouted = locked = 0
    for chain in chains:
        bucket = bands[band(chain["z"])]
        bucket["chains"] += 1
        if chain["locked"] or chain["layer"] == 0:
            bucket["locked"] += 1
            locked += 1
            continue
        walls = by_layer.get(chain["layer"], [])
        inner = [w for w in walls if w["feature"] == "Inner wall"]
        outer = [w for w in walls if w["feature"] == "Outer wall"]
        free = _pick_free_ring(walls, require_closed_wall_loops=require_closed_wall_loops)
        if free is None:
            unrouted.append(_unrouted(chain, "no_wall"))
            bucket["unrouted"] += 1
            continue
        if chain["layer"] not in routers:
            wall_pts = [w["pts"] for w in walls]
            router = WallInteriorRouter(free, wall_pts)
            # Below 0.4 mm the inner loop has pinched shut and is not a
            # cavity. The outer wall is the section there. A wider inner
            # loop stays the free space so the route does not cross it.
            if (
                inner
                and outer
                and router._grid is not None
                and float(router._grid["clear"].max()) < 0.40
            ):
                router = WallInteriorRouter(outer[0]["pts"], wall_pts)
            routers[chain["layer"]] = router
            if chain["layer"] % 25 == 0:
                print(f"layer {chain['layer']}", flush=True)
        router = routers[chain["layer"]]
        before = router.measure(chain["pts"])
        _add_measure(bucket, before, "cross_before", "ride_mm_before", "outside_mm_before", "travel_mm_before")
        bad = before["cross"] or before["outside_mm"] > 0.4 or before["ride_mm"] > 0.0
        if not bad:
            _add_measure(bucket, before, "cross_after", "ride_mm_after", "outside_mm_after", "travel_mm_after")
            bucket["kept"] += 1
            kept += 1
            continue
        path = router.route(chain["pts"][0], chain["pts"][-1])
        if path is None:
            _add_measure(bucket, before, "cross_after", "ride_mm_after", "outside_mm_after", "travel_mm_after")
            unrouted.append(_unrouted(chain, "no_interior_route"))
            bucket["unrouted"] += 1
            continue
        emitted = _emit_points(path)
        full = [chain["pts"][0]] + emitted
        after_reason = router.violates(full)
        if after_reason:
            _add_measure(bucket, before, "cross_after", "ride_mm_after", "outside_mm_after", "travel_mm_after")
            unrouted.append(_unrouted(chain, after_reason))
            bucket["unrouted"] += 1
            continue
        after = router.measure(full)
        _add_measure(bucket, after, "cross_after", "ride_mm_after", "outside_mm_after", "travel_mm_after")
        replace[chain["lines"][0]] = [_fmt(px, py, chain["feed"]) for px, py in emitted]
        for extra in chain["lines"][1:]:
            replace[extra] = []
        bucket["rerouted"] += 1
        rerouted += 1

    out = []
    for lineno, raw in enumerate(lines):
        if lineno in replace:
            out.extend(replace[lineno])
        else:
            out.append(raw)
    new_text = "\n".join(out) + ("\n" if text.endswith("\n") else "")
    for bucket in bands.values():
        for key, value in list(bucket.items()):
            if isinstance(value, float):
                bucket[key] = round(value, 3)
    report = {
        "routing": "wall_interior",
        "prefer_clear_mm": PREFER_CLEAR_MM,
        "z_split": split_z,
        "require_closed_wall_loops": require_closed_wall_loops,
        "wall_loops": len(wall_loops),
        "wall_rotations": rotations,
        "split_contours": splits,
        "travel_chains": len(chains),
        "locked": locked,
        "kept": kept,
        "rerouted": rerouted,
        "unrouted": unrouted,
        "bands": bands,
        "layers_routed": len(routers),
    }
    return new_text, report


def rewrite_file(source: Path, dest: Path, report_path: Path | None = None) -> dict:
    text = source.read_text(encoding="utf-8")
    rewritten, report = rewrite_text(text)
    dest.write_text(rewritten, encoding="utf-8")
    if report_path is not None:
        report_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return report


def main(argv=None) -> int:
    import argparse
    import hashlib

    here = Path(__file__).resolve()
    phase1 = here.parents[1] / "phase1"
    parser = argparse.ArgumentParser(description="Route insole travels through the wall interior")
    parser.add_argument(
        "--source",
        type=Path,
        default=phase1 / "ApexCore_Single_Insole_InteriorTravel_t2962.gcode",
    )
    parser.add_argument(
        "--dest",
        type=Path,
        default=phase1 / "ApexCore_Single_Insole_ContinuousWalls_t2979.gcode",
    )
    parser.add_argument(
        "--report",
        type=Path,
        default=phase1 / "continuous_walls_t2979_report.json",
    )
    args = parser.parse_args(argv)
    report = rewrite_file(args.source, args.dest, args.report)
    digest = hashlib.sha256(args.dest.read_bytes()).hexdigest()
    report["output_sha256"] = digest
    repo = here.parents[3]
    try:
        report["output"] = str(args.dest.resolve().relative_to(repo))
    except ValueError:
        report["output"] = str(args.dest)
    args.report.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(
        f"rerouted {report['rerouted']} kept {report['kept']} "
        f"locked {report['locked']} unrouted {len(report['unrouted'])} sha {digest}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
