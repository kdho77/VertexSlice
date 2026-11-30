"""Route machine XY travels through the center of the STL section.

Clearance is the distance to the section boundary in the belt plane
(machine Y divided by sqrt(2)). The path is the shortest one that stays
inside the section after G-code rounding and keeps to the local center of
the material. A thin section is crossed at that center. The fixed 1.485 mm
inset and the 2 mm entry cap are not a reason to reject a travel.
"""

from heapq import heappop, heappush
from math import hypot, sqrt

import numpy as np
from shapely import affinity, contains, distance, points
from shapely.geometry import LineString, Point
from shapely.prepared import prep

_SQRT2 = sqrt(2.0)
_COARSE = 0.50
_FINE = 0.25
_CENTER = 0.50
_AIM = 0.80
_INWARD = 0.55


class InsetRouter:
    def __init__(self, polygon, width):
        self.width = float(width)
        self.polygon = polygon if polygon.is_valid else polygon.buffer(0)
        self.plane = affinity.scale(self.polygon, yfact=1.0 / _SQRT2, origin=(0, 0))
        self._prep = prep(self.polygon)
        self._grid = None
        self.last_fail = None

    def route(self, start, end, *, seam=None):
        del seam  # the belt seam is not an entry-length exception
        self.last_fail = None
        if start == end:
            return [start]
        if not self._on_section(start) or not self._on_section(end):
            self.last_fail = "outside_section"
            return None
        self._ensure_grid(_COARSE)
        straight = self._emit([start, end])
        if straight is not None and self._central(straight[0], straight[-1], straight):
            return straight
        saw_path = False
        for step in (_COARSE, _FINE):
            if self._grid is None or abs(self._grid["step"] - step) > 1e-9:
                self._grid = None
                self._ensure_grid(step)
            path = self._search(start, end)
            if path is None:
                continue
            saw_path = True
            emitted = self._emit(path)
            if emitted is not None and self._central(emitted[0], emitted[-1], emitted):
                return emitted
        self.last_fail = "wall_or_rounding" if saw_path else "no_interior_path"
        return None

    def _on_section(self, point) -> bool:
        return self._prep.covers(Point(point))

    def _ensure_grid(self, step: float):
        if self._grid is not None and abs(self._grid["step"] - step) < 1e-9:
            return
        minx, miny, maxx, maxy = self.polygon.bounds
        xs = np.arange(minx + step / 2.0, maxx, step)
        ys = np.arange(miny + step / 2.0, maxy, step)
        if len(xs) == 0 or len(ys) == 0:
            self._grid = {"step": step, "xs": xs, "ys": ys, "inside": np.zeros((0, 0), dtype=bool),
                          "clear": np.zeros((0, 0)), "peak": np.zeros((0, 0)), "ids": np.full((0, 0), -1)}
            return
        xx, yy = np.meshgrid(xs, ys)
        flat = points(xx.ravel(), yy.ravel() / _SQRT2)
        inside = np.asarray(contains(self.plane, flat), dtype=bool)
        clear = np.zeros(flat.shape[0], dtype=np.float64)
        if inside.any():
            clear[inside] = np.asarray(distance(flat[inside], self.plane.boundary), dtype=np.float64)
        ny, nx = len(ys), len(xs)
        inside = inside.reshape(ny, nx)
        clear = clear.reshape(ny, nx)
        peak = self._peaks(inside, clear)
        ids = np.full((ny, nx), -1, dtype=np.int32)
        ids[inside] = np.arange(int(inside.sum()), dtype=np.int32)
        self._grid = {
            "step": step,
            "xs": xs,
            "ys": ys,
            "inside": inside,
            "clear": clear,
            "peak": peak,
            "ids": ids,
            "neighbors": None,
        }

    def _peaks(self, inside, clear):
        """Clearance where the inward ray from each cell meets the local center.

        The ray direction is fixed from the clearance gradient, so a thin
        neck stays centered on itself instead of climbing into a thicker bay.
        """
        peak = clear.copy()
        if not inside.any():
            return peak
        gy, gx = np.gradient(np.where(inside, clear, 0.0))
        ny, nx = clear.shape
        limit = int(max(ny, nx) * 1.5) + 2
        for i, j in np.argwhere(inside):
            vx, vy = float(gx[i, j]), float(gy[i, j])
            norm = hypot(vx, vy)
            if norm < 1e-9:
                continue
            vx, vy = vx / norm, vy / norm
            ci, cj = int(i), int(j)
            best = float(clear[ci, cj])
            for _ in range(limit):
                ni = int(round(ci + vy))
                nj = int(round(cj + vx))
                if ni == ci and nj == cj:
                    if abs(vy) >= abs(vx):
                        ni = ci + (1 if vy >= 0 else -1)
                    else:
                        nj = cj + (1 if vx >= 0 else -1)
                if ni < 0 or nj < 0 or ni >= ny or nj >= nx or not inside[ni, nj]:
                    break
                height = float(clear[ni, nj])
                if height + 1e-9 < best:
                    break
                best = height
                ci, cj = ni, nj
            peak[i, j] = best
        return peak

    def _lookup(self, x, y):
        grid = self._grid
        xs, ys = grid["xs"], grid["ys"]
        if len(xs) == 0 or len(ys) == 0:
            return None
        step = grid["step"]
        j = int(round((x - xs[0]) / step))
        i = int(round((y - ys[0]) / step))
        inside = grid["inside"]
        ny, nx = inside.shape
        best = None
        for di in range(-2, 3):
            for dj in range(-2, 3):
                ni, nj = i + di, j + dj
                if ni < 0 or nj < 0 or ni >= ny or nj >= nx or not inside[ni, nj]:
                    continue
                d = hypot(xs[nj] - x, ys[ni] - y)
                if best is None or d < best[0]:
                    best = (d, ni, nj)
        if best is None:
            return None
        _, ni, nj = best
        return float(grid["clear"][ni, nj]), float(grid["peak"][ni, nj]), int(grid["ids"][ni, nj])

    def _true_clearance(self, samples):
        xs = [p[0] for p in samples]
        ys = [p[1] / _SQRT2 for p in samples]
        return list(np.asarray(distance(points(xs, ys), self.plane.boundary), dtype=np.float64))

    def _samples(self, a, b):
        length = hypot(b[0] - a[0], b[1] - a[1])
        n = max(1, int(length / 0.35))
        for i in range(n + 1):
            t = i / n
            yield (a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1]))

    def _central(self, start, end, path) -> bool:
        """True when the polyline stays inside and does not trace one wall."""
        if len(path) < 2 or path[0] != start or path[-1] != end:
            return False
        if not self.polygon.covers(LineString(path)):
            return False
        for a, b in zip(path, path[1:]):
            if not self._segment_central(a, b, start, end):
                return False
        return True

    def _segment_central(self, a, b, start, end) -> bool:
        if not self._prep.covers(LineString([a, b])):
            return False
        samples = list(self._samples(a, b))
        if len(samples) <= 2:
            return True
        clears = self._true_clearance(samples)
        rows = []
        for (x, y), clear in zip(samples, clears):
            # The extrusion endpoint itself sits on the bead. Only the run
            # away from both ends has to be in the local center.
            if min(hypot(x - start[0], y - start[1]), hypot(x - end[0], y - end[1])) <= 1.0:
                continue
            got = self._lookup(x, y)
            if got is None:
                return False
            peak = got[1] if got[1] > 1e-6 else float(clear)
            rows.append((x, y, float(clear), peak))
        if len(rows) < 2:
            return True
        # A radial entry climbs. Along-wall travel does not.
        i = 0
        while i < len(rows) - 1 and self._inward(rows[i], rows[i + 1]):
            i += 1
        j = len(rows) - 1
        while j > 0 and self._inward(rows[j], rows[j - 1]):
            j -= 1
        # A pure radial entry or exit has no along-wall middle.
        if i >= j:
            return True
        for _x, _y, clear, peak in rows[i:j + 1]:
            # 0.05 mm absorbs grid clearance quantization, not a wall run.
            if clear + 0.05 < _CENTER * peak:
                return False
        return True

    def _inward(self, left, right) -> bool:
        x0, y0, c0, _p0 = left
        x1, y1, c1, _p1 = right
        plane = hypot(x1 - x0, (y1 - y0) / _SQRT2)
        if plane < 1e-6:
            return False
        return (c1 - c0) / plane >= _INWARD

    def _search(self, start, end):
        grid = self._grid
        inside = grid["inside"]
        if inside.size == 0 or not inside.any():
            return None
        ids = grid["ids"]
        n = int(inside.sum())
        xs, ys = grid["xs"], grid["ys"]
        ny, nx = inside.shape
        index = [None] * n
        coords = np.argwhere(inside)
        for i, j in coords:
            index[int(ids[i, j])] = (int(i), int(j))
        start_links = self._links(start, index, xs, ys)
        end_links = self._links(end, index, xs, ys)
        if not start_links or not end_links:
            return None
        end_cost = {nid: cost for nid, cost in end_links}
        dist = {}
        prev = {}
        heap = []
        seq = 0
        for nid, cost in start_links:
            dist[nid] = cost
            prev[nid] = -1
            heappush(heap, (cost, seq, nid))
            seq += 1
        best = None
        best_node = None
        nbrs = self._neighbor_table(index, xs, ys, grid)
        while heap:
            cost, _, nid = heappop(heap)
            if cost > dist.get(nid, 1e300) + 1e-12:
                continue
            if nid in end_cost:
                total = cost + end_cost[nid]
                if best is None or total < best - 1e-12:
                    best = total
                    best_node = nid
            if best is not None and cost > best + 1e-12:
                break
            for nb, step_cost in nbrs[nid]:
                nxt = cost + step_cost
                if nxt + 1e-12 < dist.get(nb, 1e300):
                    dist[nb] = nxt
                    prev[nb] = nid
                    heappush(heap, (nxt, seq, nb))
                    seq += 1
        if best_node is None:
            return None
        nodes = []
        cur = best_node
        guard = 0
        while cur != -1 and guard <= n + 2:
            nodes.append(cur)
            cur = prev[cur]
            guard += 1
        nodes.reverse()
        path = [start]
        for nid in nodes:
            i, j = index[nid]
            path.append((float(xs[j]), float(ys[i])))
        path.append(end)
        return self._simplify(path, start, end)

    def _links(self, point, index, xs, ys):
        step = self._grid["step"]
        ranked = []
        for nid, (i, j) in enumerate(index):
            x, y = float(xs[j]), float(ys[i])
            length = hypot(x - point[0], y - point[1])
            if length > max(4.0 * step, 2.2):
                continue
            ranked.append((length, nid, x, y))
        ranked.sort()
        links = []
        for length, nid, x, y in ranked[:28]:
            if not self._prep.covers(LineString([point, (x, y)])):
                continue
            got = self._lookup(point[0], point[1])
            c0 = got[0] if got else 0.0
            c1 = float(self._grid["clear"][index[nid]])
            penalty = 1.0 if c1 + 0.05 >= c0 else 6.0
            links.append((nid, length * penalty))
            if len(links) == 8:
                break
        return links

    def _neighbor_table(self, index, xs, ys, grid):
        cached = grid.get("neighbors")
        if cached is not None:
            return cached
        clear = grid["clear"]
        peak = grid["peak"]
        ids = grid["ids"]
        ny, nx = ids.shape
        nbrs = [[] for _ in index]
        for nid, (i, j) in enumerate(index):
            for di in (-1, 0, 1):
                for dj in (-1, 0, 1):
                    if di == 0 and dj == 0:
                        continue
                    # Diagonals cut concave corners that the cell centers clear.
                    if di != 0 and dj != 0:
                        continue
                    ni, nj = i + di, j + dj
                    if ni < 0 or nj < 0 or ni >= ny or nj >= nx or ids[ni, nj] < 0:
                        continue
                    length = hypot(float(xs[nj] - xs[j]), float(ys[ni] - ys[i]))
                    c = min(float(clear[i, j]), float(clear[ni, nj]))
                    p = min(float(peak[i, j]), float(peak[ni, nj]))
                    ratio = c / p if p > 1e-6 else 1.0
                    if ratio < _AIM:
                        length *= (_AIM / max(ratio, 0.08)) ** 2
                    nbrs[nid].append((int(ids[ni, nj]), length))
        grid["neighbors"] = nbrs
        return nbrs

    def _simplify(self, path, start, end):
        kept = [path[0]]
        i = 0
        last = len(path) - 1
        while i < last:
            lo, hi = i + 1, last
            best = i + 1
            while lo <= hi:
                mid = (lo + hi) // 2
                if self._segment_central(path[i], path[mid], start, end):
                    best = mid
                    lo = mid + 1
                else:
                    hi = mid - 1
            kept.append(path[best])
            i = best
        return kept

    def _emit(self, path):
        if len(path) < 2:
            return None
        out = [path[0]]
        for x, y in path[1:-1]:
            px, py = self._pull_inside(round(x, 3), round(y, 3))
            if px is None:
                return None
            if hypot(px - out[-1][0], py - out[-1][1]) >= 0.001:
                out.append((px, py))
        end = path[-1]
        if hypot(end[0] - out[-1][0], end[1] - out[-1][1]) < 1e-9:
            out[-1] = end
        else:
            out.append(end)
        if not self.polygon.covers(LineString(out)):
            return None
        return out

    def _pull_inside(self, x, y):
        point = Point(x, y)
        if self._prep.covers(point):
            return x, y
        for _ in range(6):
            # A point just outside steps back through the boundary.
            nearest = self.plane.boundary.interpolate(self.plane.boundary.project(Point(x, y / _SQRT2)))
            vx, vy = x - nearest.x, y / _SQRT2 - nearest.y
            norm = hypot(vx, vy)
            if norm < 1e-9:
                return None
            x = round(x - vx / norm * 0.02, 3)
            y = round(y - (vy / norm) * 0.02 * _SQRT2, 3)
            if self._prep.covers(Point(x, y)):
                return x, y
        return None
