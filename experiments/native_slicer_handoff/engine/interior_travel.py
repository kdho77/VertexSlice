"""Legal interior travel for one belt layer.

Machine XY is the unfolded 45-degree belt: a millimetre of machine Y is a
millimetre along the belt (Y = √2 · model Z). Path length is Euclidean in
that plane. The belt edge is the half-plane Y >= 0, cut into the free space
before the search. A vertex below that plane is not generated and is not
clamped onto the plane afterwards.

The free space is the layer material (holes and engraving stay outside it)
in that half-plane. Already deposited outer and inner walls are obstacles:
an edge that crosses a printed centerline is not in the graph, and each wall
tip contributes clearance vertices so a route can turn around the end of a
bead. Infill stays combable, which is the same rule the rest of the slicer uses.

A straight chord that already lies in this region is returned immediately.
The general search runs only for a chord that does not. The search is a
visibility graph on the polygon vertices plus those tip clearances, capped
at ``max_nodes``. ``disconnected`` is only returned when the endpoints are
proven to lie in different connected components of the free space (the layer
polygon, the Y floor, or deposited walls that actually seal the region).
A visibility search that does not find a path, including an exact search on
polygon vertices alone, is ``search_failed``. Nothing in this module emits
a Z move.
"""

from __future__ import annotations

import heapq
import math

import numpy as np
import shapely
from shapely.geometry import LineString, Point, Polygon, box
from shapely.ops import unary_union
from shapely.prepared import prep

from constants import NOZZLE_RADIUS

# Full visibility stays cheap at this size. Above it the graph keeps each
# ring connected and a short window of shortcuts, and a miss is search_failed.
_FULL_PAIRS = 96
_SHORTCUT_STEPS = 8
_RIM_STUB_MM = 4.0
_OWN_MM = 0.60
_INSET_MM = 0.25
_TIGHT_MM = 0.02
_CACHE_MAX = 32
# Nozzle body. Tip vertices sit just outside this radius so a chord between
# neighbours stays clear of the bead end. This does not change the crossing
# test: a segment that cuts a wall is still rejected by grid.hits.
_OBSTACLE_CLEAR_MM = float(NOZZLE_RADIUS)
_WALL_SPLIT_MM = 1e-4


class RouteResult:
    """One routing answer.

    ``status`` is ``direct``, ``routed``, ``disconnected``, or ``search_failed``.
    ``path`` is None unless a legal polyline was found. ``disconnected`` means
    the endpoints were proven to lie in different components of the free space.
    ``search_failed`` means the search did not find a corridor and that split
    was not proven.
    """

    __slots__ = ("status", "path", "detail")

    def __init__(self, status: str, path=None, detail: str = ""):
        self.status = status
        self.path = path
        self.detail = detail


def _polygons(geom):
    if geom is None or geom.is_empty:
        return []
    if not geom.is_valid:
        geom = geom.buffer(0)
    if geom.is_empty:
        return []
    kind = geom.geom_type
    if kind == "Polygon":
        return [geom] if geom.area > 1e-6 else []
    if kind == "MultiPolygon":
        return [part for part in geom.geoms if not part.is_empty and part.area > 1e-6]
    if kind == "GeometryCollection":
        parts = []
        for piece in geom.geoms:
            parts.extend(_polygons(piece))
        return parts
    return []


def _vertex_count(poly: Polygon) -> int:
    count = max(0, len(poly.exterior.coords) - 1)
    for ring in poly.interiors:
        count += max(0, len(ring.coords) - 1)
    return count


def _clip_floor(zone, y_floor: float):
    """Intersect the layer with Y >= y_floor. The free space never crosses it."""
    minx, miny, maxx, maxy = zone.bounds
    if miny >= y_floor - 1e-9:
        return zone
    span_x = max(maxx - minx, 1.0)
    span_y = max(maxy - y_floor, 1.0)
    window = box(minx - span_x - 1.0, y_floor, maxx + span_x + 1.0, maxy + span_y + 1.0)
    clipped = zone.intersection(window)
    if not clipped.is_valid:
        clipped = clipped.buffer(0)
    return clipped


def _own(parts, point, tol: float, prepared=None):
    """Index of the part that contains ``point``, or the nearest within ``tol``."""
    pt = Point(float(point[0]), float(point[1]))
    if prepared:
        for index, ready in enumerate(prepared):
            if ready.covers(pt):
                return index
    best_i = None
    best_d = float(tol)
    for index, poly in enumerate(parts):
        dist = float(pt.distance(poly))
        if dist <= 1e-8:
            return index
        if dist <= best_d + 1e-12 and (best_i is None or dist < best_d):
            best_i = index
            best_d = dist
    return best_i


def _ring_pts(ring):
    pts = [(float(x), float(y)) for x, y in ring.coords]
    if len(pts) >= 2 and math.hypot(pts[0][0] - pts[-1][0], pts[0][1] - pts[-1][1]) <= 1e-9:
        pts.pop()
    return pts


def _decimate(pts, limit: int):
    if limit <= 0 or len(pts) <= limit:
        return list(pts), False
    if limit < 3:
        return list(pts[:limit]), True
    step = int(math.ceil(len(pts) / float(limit)))
    return list(pts[::step]), True


def _simplify(poly: Polygon, limit: int):
    """Topology-preserving simplify. ``approximate`` once vertices were dropped."""
    current = poly
    approximate = False
    tol = 0.08
    while _vertex_count(current) > limit and tol <= 0.45:
        nxt = current.simplify(tol, preserve_topology=True)
        parts = _polygons(nxt)
        if not parts:
            break
        probe = current.representative_point()
        owned = [part for part in parts if float(part.distance(probe)) <= 0.4]
        current = max(owned or parts, key=lambda part: part.area)
        approximate = True
        tol *= 1.5
    if _vertex_count(current) > limit:
        approximate = True
    return current, approximate


def _blocked(grid, a, b) -> bool:
    if grid is None:
        return False
    return bool(grid.hits(float(a[0]), float(a[1]), float(b[0]), float(b[1])))


def _obstacle_segments(grid):
    """Deposited wall segments. Both test grids and ``_PrintedEdgeGrid`` store ``edges``."""
    raw = getattr(grid, "edges", None) if grid is not None else None
    if not raw:
        return []
    segments = []
    for edge in raw:
        if edge is None or len(edge) < 4:
            continue
        x0, y0, x1, y1 = float(edge[0]), float(edge[1]), float(edge[2]), float(edge[3])
        if math.hypot(x1 - x0, y1 - y0) <= 1e-9:
            continue
        segments.append((x0, y0, x1, y1))
    return segments


def _orient(ax, ay, bx, by, cx, cy) -> float:
    return (bx - ax) * (cy - ay) - (by - ay) * (cx - ax)


def _segments_cross(ax, ay, bx, by, cx, cy, dx, dy) -> bool:
    o1 = _orient(ax, ay, bx, by, cx, cy)
    o2 = _orient(ax, ay, bx, by, dx, dy)
    o3 = _orient(cx, cy, dx, dy, ax, ay)
    o4 = _orient(cx, cy, dx, dy, bx, by)
    eps = 1e-9
    if abs(o1) <= eps or abs(o2) <= eps or abs(o3) <= eps or abs(o4) <= eps:
        return False
    return o1 * o2 < 0.0 and o3 * o4 < 0.0


def _point_seg_dist(px, py, ax, ay, bx, by) -> float:
    dx, dy = bx - ax, by - ay
    len2 = dx * dx + dy * dy
    if len2 <= 1e-18:
        return math.hypot(px - ax, py - ay)
    scale = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / len2))
    return math.hypot(px - (ax + scale * dx), py - (ay + scale * dy))


def _seg_seg_dist(ax, ay, bx, by, cx, cy, dx, dy) -> float:
    if _segments_cross(ax, ay, bx, by, cx, cy, dx, dy):
        return 0.0
    return min(
        _point_seg_dist(ax, ay, cx, cy, dx, dy),
        _point_seg_dist(bx, by, cx, cy, dx, dy),
        _point_seg_dist(cx, cy, ax, ay, bx, by),
        _point_seg_dist(dx, dy, ax, ay, bx, by),
    )


class _ObstacleIndex:
    """Nearby deposited segments, for the clearance test around wall tips."""

    def __init__(self, segments, cell=4.0):
        self.segments = segments
        self.cell = float(cell)
        self.cells = {}
        for index, (x0, y0, x1, y1) in enumerate(segments):
            for key in self._keys(x0, y0, x1, y1, 0):
                self.cells.setdefault(key, []).append(index)

    def _bucket(self, x, y):
        return int(math.floor(x / self.cell)), int(math.floor(y / self.cell))

    def _keys(self, x0, y0, x1, y1, pad):
        c0x, c0y = self._bucket(x0, y0)
        c1x, c1y = self._bucket(x1, y1)
        keys = []
        for ix in range(min(c0x, c1x) - pad, max(c0x, c1x) + 1 + pad):
            for iy in range(min(c0y, c1y) - pad, max(c0y, c1y) + 1 + pad):
                keys.append((ix, iy))
        return keys

    def too_close(self, ax, ay, bx, by, clearance: float) -> bool:
        if not self.segments or clearance <= 0.0:
            return False
        limit = clearance - 1e-4
        pad = int(math.ceil(clearance / self.cell)) + 1
        seen = set()
        for key in self._keys(ax, ay, bx, by, pad):
            for index in self.cells.get(key, ()):
                if index in seen:
                    continue
                seen.add(index)
                if _seg_seg_dist(ax, ay, bx, by, *self.segments[index]) < limit:
                    return True
        return False


def _tip_samples(segments, poly, y_floor: float, clearance: float, budget: int):
    """Vertices on the free semicircle past each wall tip.

    The radius is a little past ``clearance`` so the chord between neighbouring
    samples stays at least ``clearance`` off the bead. Points outside the
    layer, below the floor, or inside another bead's clearance are dropped.
    """
    if not segments or budget <= 0 or poly is None or poly.is_empty:
        return [], False
    half = math.pi / 8.0
    # Neighbour chords sag inside the sample circle. The extra radius keeps
    # that sag at or outside the nozzle clearance.
    radius = (clearance / math.cos(half)) + 0.05
    inner = poly.buffer(-1e-4)
    if inner.is_empty:
        return [], False
    index = _ObstacleIndex(segments)
    samples = []
    seen = set()
    angles = (-math.pi / 2.0, -math.pi / 4.0, 0.0, math.pi / 4.0, math.pi / 2.0)
    # A collinear joint is not a place the path can turn. Free tips and corners are.
    outwards = {}
    ends = []
    for x0, y0, x1, y1 in segments:
        dx, dy = x1 - x0, y1 - y0
        length = math.hypot(dx, dy)
        ux, uy = dx / length, dy / length
        for tip, ox, oy in (((x1, y1), ux, uy), ((x0, y0), -ux, -uy)):
            key = (round(tip[0], 4), round(tip[1], 4))
            outwards.setdefault(key, []).append((ox, oy))
            ends.append((tip, ox, oy, key))
    for tip, ox, oy, key in ends:
        dirs = outwards[key]
        if len(dirs) == 2:
            dot = dirs[0][0] * dirs[1][0] + dirs[0][1] * dirs[1][1]
            if dot < -0.985:
                continue
        elif len(dirs) > 2:
            continue
        for ang in angles:
            cosine, sine = math.cos(ang), math.sin(ang)
            vx = ox * cosine - oy * sine
            vy = oy * cosine + ox * sine
            sx = tip[0] + radius * vx
            sy = tip[1] + radius * vy
            sample_key = (round(sx, 4), round(sy, 4))
            if sample_key in seen or sy < y_floor - 1e-9:
                continue
            if not inner.covers(Point(sx, sy)):
                continue
            if index.too_close(sx, sy, sx, sy, clearance):
                continue
            seen.add(sample_key)
            samples.append((sx, sy))
    if len(samples) <= budget:
        return samples, False
    step = int(math.ceil(len(samples) / float(budget)))
    return list(samples[::step])[:budget], True


def _own_exact(parts, point):
    """Component index when ``point`` belongs to exactly one part."""
    pt = Point(float(point[0]), float(point[1]))
    found = []
    for index, poly in enumerate(parts):
        dist = float(pt.distance(poly))
        if dist <= 5e-4:
            found.append((dist, index))
    if not found:
        return None
    found.sort()
    if len(found) > 1 and found[1][0] <= found[0][0] + 1e-9:
        return None
    return found[0][1]


def _walls_separate(poly, grid, start, end, cache) -> bool:
    """True only when deposited walls provably put the ends in different components.

    A hairline buffer seals corners where segments already meet. It does not
    close a gap the nozzle can still pass. An ambiguous point is not a proof.
    """
    segments = _obstacle_segments(grid)
    if not segments:
        return False
    key = ("walls", id(poly), id(grid))
    packed = cache.get(key) if cache is not None else None
    # The cache keeps the polygon alive. ``id(poly)`` is reused once the
    # geometry is freed, and a later layer would then read this split.
    parts = None if packed is None else packed[2]
    if parts is None:
        cuts = []
        for x0, y0, x1, y1 in segments:
            piece = LineString([(x0, y0), (x1, y1)]).intersection(poly)
            if piece.is_empty or float(getattr(piece, "length", 0.0) or 0.0) <= 1e-9:
                continue
            cuts.append(piece.buffer(_WALL_SPLIT_MM, cap_style=1, join_style=1))
        if not cuts:
            parts = [poly]
        else:
            remain = poly.difference(unary_union(cuts))
            parts = _polygons(remain) or [poly]
        if cache is not None:
            cache[key] = (poly, grid, parts)
            _trim_cache(cache)
    if len(parts) <= 1:
        return False
    home = _own_exact(parts, start)
    dest = _own_exact(parts, end)
    return home is not None and dest is not None and home != dest


def _covered_mask(cover, starts, ends):
    count = len(starts)
    if count == 0:
        return np.zeros(0, dtype=bool)
    arr = np.empty((count, 2, 2), dtype=np.float64)
    arr[:, 0, :] = starts
    arr[:, 1, :] = ends
    return np.asarray(shapely.covers(cover, shapely.linestrings(arr)), dtype=bool)


def _trim_cache(cache: dict) -> None:
    while len(cache) > _CACHE_MAX:
        cache.pop(next(iter(cache)))


def _build_graph(poly: Polygon, grid, y_floor: float, max_nodes: int, clearance: float = _OBSTACLE_CLEAR_MM):
    """Visibility (or ring-window) graph inside ``poly``.

    Returns ``(approximate, coords, neighbors)`` or None when the ring is empty.
    """
    simplified, approximate = _simplify(poly, max_nodes)
    rings = [_ring_pts(simplified.exterior)]
    rings.extend(_ring_pts(ring) for ring in simplified.interiors)
    # Keep hole corners when the exterior has to be thinned to the budget.
    hole_count = sum(len(ring) for ring in rings[1:])
    exterior_budget = max(8, max_nodes - hole_count)
    if len(rings[0]) > exterior_budget:
        rings[0], dropped = _decimate(rings[0], exterior_budget)
        approximate = approximate or dropped
    if hole_count > max_nodes // 2 and len(rings) > 1:
        share = max(4, (max_nodes // 2) // (len(rings) - 1))
        thinned = []
        for ring in rings[1:]:
            kept, dropped = _decimate(ring, share)
            thinned.append(kept)
            approximate = approximate or dropped
        rings = [rings[0], *thinned]
    nodes = []
    seen = {}
    groups = []
    for ring in rings:
        above = [pt for pt in ring if pt[1] >= y_floor - 1e-9]
        closed = len(above) == len(ring) and len(ring) >= 3
        if len(above) != len(ring):
            approximate = True
        indices = []
        for pt in above:
            key = (round(pt[0], 4), round(pt[1], 4))
            index = seen.get(key)
            if index is None:
                index = len(nodes)
                nodes.append((float(pt[0]), float(pt[1])))
                seen[key] = index
            indices.append(index)
        if len(indices) >= 2:
            groups.append((indices, closed))
    if len(nodes) < 2 and not _obstacle_segments(grid):
        return None if not approximate else ("empty", True)
    segments = _obstacle_segments(grid)
    obstacles = _ObstacleIndex(segments) if segments else None
    room = max(0, max_nodes - len(nodes))
    samples, thinned = _tip_samples(segments, simplified, y_floor, clearance, room)
    approximate = approximate or thinned
    obstacle_ids = []
    for pt in samples:
        key = (round(pt[0], 4), round(pt[1], 4))
        index = seen.get(key)
        if index is None:
            index = len(nodes)
            nodes.append((float(pt[0]), float(pt[1])))
            seen[key] = index
        obstacle_ids.append(index)
    if len(nodes) < 2:
        return None if not approximate else ("empty", True)
    pairs = []
    pair_seen = set()

    def add_pair(left, right):
        if left == right:
            return
        key = (left, right) if left < right else (right, left)
        if key in pair_seen:
            return
        pair_seen.add(key)
        pairs.append(key)

    full = len(nodes) <= _FULL_PAIRS and not approximate
    if full:
        for left in range(len(nodes)):
            for right in range(left + 1, len(nodes)):
                pairs.append((left, right))
    else:
        approximate = True
        for indices, closed in groups:
            count = len(indices)
            reach = min(_SHORTCUT_STEPS, count - 1)
            for pos, left in enumerate(indices):
                for step in range(1, reach + 1):
                    nxt = pos + step
                    if nxt >= count and not closed:
                        break
                    add_pair(left, indices[nxt % count])
        # Ring windows never see a wall tip. Link each kept tip to the graph.
        for oid in obstacle_ids:
            for other in range(len(nodes)):
                add_pair(oid, other)
    cover = simplified.buffer(_TIGHT_MM)
    starts = np.array([nodes[i] for i, _j in pairs], dtype=np.float64) if pairs else np.zeros((0, 2))
    ends = np.array([nodes[j] for _i, j in pairs], dtype=np.float64) if pairs else np.zeros((0, 2))
    inside = _covered_mask(cover, starts, ends) if pairs else np.zeros(0, dtype=bool)
    neighbors = [[] for _ in nodes]
    # An edge removed only by nozzle clearance can be the only corridor.
    # The caller retries with clearance 0 when this flag is set and the
    # preferred search misses. A centerline cut is not retried: grid.hits
    # already dropped it.
    clearance_blocked = False
    for keep, (left, right) in zip(inside, pairs):
        if not keep:
            continue
        if _blocked(grid, nodes[left], nodes[right]):
            continue
        if clearance > 0.0 and obstacles is not None and obstacles.too_close(
            nodes[left][0], nodes[left][1], nodes[right][0], nodes[right][1], clearance
        ):
            clearance_blocked = True
            continue
        neighbors[left].append(right)
        neighbors[right].append(left)
    for bucket in neighbors:
        bucket.sort()
    return ("graph", approximate, nodes, neighbors, clearance_blocked)


def _segment_ok(a, b, tight, rim, grid, y_floor: float, allow_stub: bool, obstacles=None, clearance: float = 0.0) -> bool:
    if a[1] < y_floor - 1e-9 or b[1] < y_floor - 1e-9:
        return False
    if _blocked(grid, a, b):
        return False
    if obstacles is not None and clearance > 0.0 and obstacles.too_close(a[0], a[1], b[0], b[1], clearance):
        return False
    line = LineString([a, b])
    if line.length <= 1e-9:
        return True
    if tight is not None and tight.covers(line):
        return True
    if allow_stub and line.length <= _RIM_STUB_MM and rim is not None and rim.covers(line):
        return True
    return False


def _attach(coords, neighbors, origin, tight, rim, grid, y_floor: float):
    """Link ``origin`` to every visible node. Returns the new node index."""
    index = len(coords)
    coords.append((float(origin[0]), float(origin[1])))
    neighbors.append([])
    if len(coords) == 1:
        return index
    starts = np.tile(np.asarray(origin, dtype=np.float64), (index, 1))
    ends = np.asarray(coords[:index], dtype=np.float64)
    inside = _covered_mask(tight, starts, ends) if tight is not None else np.zeros(index, dtype=bool)
    for other in range(index):
        allow = bool(inside[other])
        if not allow and rim is not None:
            allow = True  # _segment_ok applies the stub length cap
        if allow and _segment_ok(origin, coords[other], tight, rim, grid, y_floor, allow_stub=not bool(inside[other])):
            neighbors[index].append(other)
            neighbors[other].append(index)
    neighbors[index].sort()
    return index


def _astar(coords, neighbors, start: int, goal: int):
    if start == goal:
        return [coords[start]]
    gx, gy = coords[goal]

    def heuristic(node: int) -> float:
        x, y = coords[node]
        return math.hypot(x - gx, y - gy)

    heap = [(heuristic(start), 0.0, start)]
    came = {start: None}
    best = {start: 0.0}
    closed = set()
    while heap:
        _rank, spent, node = heapq.heappop(heap)
        if node in closed:
            continue
        if spent > best.get(node, 1e300) + 1e-9:
            continue
        if node == goal:
            path = []
            while node is not None:
                path.append(coords[node])
                node = came[node]
            path.reverse()
            return path
        closed.add(node)
        x, y = coords[node]
        for nxt in neighbors[node]:
            if nxt in closed:
                continue
            ox, oy = coords[nxt]
            total = spent + math.hypot(ox - x, oy - y)
            if total + 1e-9 < best.get(nxt, 1e300):
                best[nxt] = total
                came[nxt] = node
                heapq.heappush(heap, (total + heuristic(nxt), total, nxt))
    return None


def _same_point(a, b) -> bool:
    return math.hypot(a[0] - b[0], a[1] - b[1]) <= 1e-6


def _shortcut(path, tight, grid, y_floor: float, obstacles=None, clearance: float = 0.0):
    """Drop vertices whose removal stays inside the legal region.

    Segments that leave the real start or end skip the tip clearance. The
    nozzle is often already on a bead. Every other chord keeps that clearance
    so a shortcut cannot cut back through a wall tip.
    """
    if len(path) < 3:
        return path
    origin, goal = path[0], path[-1]

    def ok(left, right) -> bool:
        use_clearance = not (
            _same_point(left, origin) or _same_point(right, origin) or _same_point(left, goal) or _same_point(right, goal)
        )
        return _segment_ok(
            left,
            right,
            tight,
            None,
            grid,
            y_floor,
            False,
            obstacles if use_clearance else None,
            clearance if use_clearance else 0.0,
        )

    kept = [path[0]]
    index = 0
    last = len(path) - 1
    while index < last:
        nxt = last
        while nxt > index + 1 and not ok(path[index], path[nxt]):
            nxt -= 1
        kept.append(path[nxt])
        index = nxt
    return kept


def _dedupe(path):
    if not path:
        return path
    out = [path[0]]
    for point in path[1:]:
        if math.hypot(point[0] - out[-1][0], point[1] - out[-1][1]) > 1e-6:
            out.append(point)
    return out


def _path_cuts_wall(path, grid) -> bool:
    """True when a non-terminal point of ``path`` lies on a deposited wall.

    ``grid.hits`` ignores a touch at a segment end, so a polyline can step
    onto a centerline and leave on the other side without a proper crossing.
    The travel may start or finish on a bead. A touch anywhere else is a cut.
    """
    segments = _obstacle_segments(grid)
    if not path or len(path) < 2 or not segments:
        return False
    origin, goal = path[0], path[-1]
    line = LineString(path)
    for x0, y0, x1, y1 in segments:
        hit = line.intersection(LineString([(x0, y0), (x1, y1)]))
        if hit.is_empty:
            continue
        if hit.geom_type == "Point":
            points = [hit.coords[0]]
        elif hit.geom_type == "MultiPoint":
            points = [piece.coords[0] for piece in hit.geoms]
        else:
            return True
        for cx, cy in points:
            if math.hypot(cx - origin[0], cy - origin[1]) <= 1e-3:
                continue
            if math.hypot(cx - goal[0], cy - goal[1]) <= 1e-3:
                continue
            return True
    return False


def _path_legal(path, tight, grid, y_floor: float, obstacles=None, clearance: float = 0.0) -> bool:
    """Every segment lies in the original polygon, not the simplified one."""
    if not path or len(path) < 2:
        return False
    for point in path:
        if point[1] < y_floor - 1e-9:
            return False
    origin, goal = path[0], path[-1]
    for left, right in zip(path, path[1:]):
        # The nozzle may start or finish on a bead. Clearance applies once
        # the chord is between generated vertices.
        use_clearance = not (
            _same_point(left, origin) or _same_point(right, origin) or _same_point(left, goal) or _same_point(right, goal)
        )
        if not _segment_ok(
            left,
            right,
            tight,
            None,
            grid,
            y_floor,
            False,
            obstacles if use_clearance else None,
            clearance if use_clearance else 0.0,
        ):
            return False
    # Clearance 0 still may not step onto a centerline. The preferred
    # clearance already sits off the bead, so this only guards the retry.
    if clearance <= 0.0 and _path_cuts_wall(path, grid):
        return False
    return True


def _finish(path, start, end, tight, grid, y_floor: float, obstacles=None, clearance: float = 0.0):
    if not path or len(path) < 2:
        return None
    base = _dedupe(path)
    base[0] = (float(start[0]), float(start[1]))
    base[-1] = (float(end[0]), float(end[1]))
    base = _dedupe(base)
    if len(base) < 2:
        return None
    short = _dedupe(_shortcut(list(base), tight, grid, y_floor, obstacles, clearance))
    if short:
        short[0] = base[0]
        short[-1] = base[-1]
        short = _dedupe(short)
    # A shortcut that leaves the real outline is dropped. The unsimplified
    # path is kept when it still lies in that outline. A simplified edge that
    # cuts a notch does not become a travel.
    if _path_legal(short, tight, grid, y_floor, obstacles, clearance):
        return short
    if _path_legal(base, tight, grid, y_floor, obstacles, clearance):
        return base
    return None


def _direct(start, end, poly, grid, y_floor: float):
    if start[1] < y_floor - 1e-9 or end[1] < y_floor - 1e-9:
        return False
    line = LineString([start, end])
    if line.length <= 1e-6:
        return True
    if not poly.buffer(_TIGHT_MM).covers(line):
        return False
    return not _blocked(grid, start, end)


def _prepare(zone, y_floor: float, cache: dict):
    key = ("zone", id(zone), round(float(y_floor), 5))
    found = cache.get(key)
    if found is not None:
        return found[1], found[2]
    clipped = _clip_floor(zone, y_floor)
    parts = _polygons(clipped)
    prepared = [prep(part) for part in parts]
    # Retain ``zone`` so its id cannot be recycled onto a different outline
    # while this entry is still in the cache.
    cache[key] = (zone, parts, prepared)
    _trim_cache(cache)
    return parts, prepared


def _drop_illegal_query_edges(coords, neighbors, node, tight, grid, y_floor: float) -> None:
    """Drop rim stubs once the endpoint already has an edge inside the outline.

    A chord across a notch can sit inside the 0.6 mm rim and be shorter than
    the walk around that notch. The stub rule adds it, the search returns it,
    and the finish step then rejects the only answer it was given. An
    endpoint that already touches the outline through a legal edge does not
    need that stub. An endpoint that only meets the outline through a stub
    keeps it.
    """
    legal = []
    dropped = []
    for other in neighbors[node]:
        if _segment_ok(coords[node], coords[other], tight, None, grid, y_floor, False):
            legal.append(other)
        else:
            dropped.append(other)
    if not legal:
        return
    neighbors[node] = legal
    drop = set(dropped)
    for other in drop:
        neighbors[other] = [item for item in neighbors[other] if item != node]


def _search_inset(poly, start, end, grid, y_floor: float, depth: float, max_nodes: int, cache: dict, clearance: float = _OBSTACLE_CLEAR_MM):
    key = (
        "graph",
        id(poly),
        round(depth, 3),
        id(grid) if grid is not None else 0,
        round(y_floor, 5),
        int(max_nodes),
        round(float(clearance), 3),
    )
    packed = cache.get(key)
    built = None if packed is None else packed[2]
    if built is None:
        target = poly
        if depth > 0:
            shrunk = poly.buffer(-float(depth), join_style=2, mitre_limit=2.0)
            parts = _polygons(shrunk)
            owned = _own(parts, start, _OWN_MM + depth)
            other = _own(parts, end, _OWN_MM + depth)
            if not parts or owned is None or owned != other:
                built = ("skip", False)
            else:
                target = parts[owned]
                built = _build_graph(target, grid, y_floor, max_nodes, clearance)
                if built is None:
                    built = ("empty", False)
        else:
            built = _build_graph(poly, grid, y_floor, max_nodes, clearance)
            if built is None:
                built = ("empty", False)
        cache[key] = (poly, grid, built)
        _trim_cache(cache)
    if built[0] != "graph":
        return None, bool(built[1]), False
    _tag, approximate, coords, neighbors, clearance_blocked = built
    coords = list(coords)
    neighbors = [list(bucket) for bucket in neighbors]
    tight = poly.buffer(_TIGHT_MM)
    rim = poly.buffer(_OWN_MM)
    sid = _attach(coords, neighbors, start, tight, rim, grid, y_floor)
    eid = _attach(coords, neighbors, end, tight, rim, grid, y_floor)
    _drop_illegal_query_edges(coords, neighbors, sid, tight, grid, y_floor)
    _drop_illegal_query_edges(coords, neighbors, eid, tight, grid, y_floor)
    if not neighbors[sid] or not neighbors[eid]:
        return None, approximate, clearance_blocked
    path = _astar(coords, neighbors, sid, eid)
    if not path:
        return None, approximate, clearance_blocked
    segments = _obstacle_segments(grid)
    obstacles = _ObstacleIndex(segments) if segments else None
    done = _finish(path, start, end, tight, grid, y_floor, obstacles, clearance if obstacles is not None else 0.0)
    return done, approximate, clearance_blocked or done is None


def route_legal_interior(start, end, zone, grid=None, *, y_floor: float = 0.0, max_nodes: int = _FULL_PAIRS, cache=None) -> RouteResult:
    """Route inside one layer's legal region, or say why no path exists.

    ``grid.hits(x0, y0, x1, y1)`` is the deposited-wall test. None means the
    layer has no printed wall yet. ``cache`` reuses the visibility graph for
    the same polygon; omit it for a one-off query.
    """
    start = (float(start[0]), float(start[1]))
    end = (float(end[0]), float(end[1]))
    y_floor = float(y_floor)
    if zone is None or zone.is_empty:
        return RouteResult("disconnected", detail="layer has no material")
    if start[1] < y_floor - 1e-9 or end[1] < y_floor - 1e-9:
        return RouteResult("disconnected", detail="endpoint is below the Y floor")
    if cache is None:
        cache = {}
    parts, prepared = _prepare(zone, y_floor, cache)
    if not parts:
        return RouteResult("disconnected", detail="nothing remains above the Y floor")
    home = _own(parts, start, _OWN_MM, prepared)
    dest = _own(parts, end, _OWN_MM, prepared)
    if home is None or dest is None:
        return RouteResult("disconnected", detail="endpoint is outside the legal region")
    if home != dest:
        return RouteResult("disconnected", detail="endpoints are different legal components")
    poly = parts[home]
    if math.hypot(end[0] - start[0], end[1] - start[1]) <= 1e-6:
        return RouteResult("direct", [start, end], "coincident endpoints")
    if _direct(start, end, poly, grid, y_floor):
        return RouteResult("direct", [start, end], "straight chord is inside the legal region")
    if max_nodes <= 0:
        return RouteResult("search_failed", detail="vertex budget exhausted before the search")
    # Preferred clearance first. Retry without it only when that clearance
    # deleted an edge. A centerline cut is not a reason to search again.
    blocked_by_clearance = False
    for depth in (_INSET_MM, 0.0):
        path, _approximate, blocked = _search_inset(
            poly, start, end, grid, y_floor, depth, max_nodes, cache, _OBSTACLE_CLEAR_MM
        )
        blocked_by_clearance = blocked_by_clearance or blocked
        if path and len(path) >= 2:
            return RouteResult("routed", path, "interior visibility path")
    if blocked_by_clearance and _obstacle_segments(grid):
        for depth in (_INSET_MM, 0.0):
            path, _approximate, _blocked = _search_inset(
                poly, start, end, grid, y_floor, depth, max_nodes, cache, 0.0
            )
            if path and len(path) >= 2:
                return RouteResult("routed", path, "interior path inside nozzle clearance")
    # A miss on the visibility graph is not a proof. Polygon components were
    # already checked. Deposited walls separate the ends only when the free
    # space itself does.
    if _walls_separate(poly, grid, start, end, cache):
        return RouteResult("disconnected", detail="deposited walls separate the endpoints")
    return RouteResult("search_failed", detail="visibility search did not prove a corridor")
