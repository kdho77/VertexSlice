"""Legal interior travel for one belt layer.

Machine XY is the unfolded 45-degree belt: a millimetre of machine Y is a
millimetre along the belt (Y = √2 · model Z). Path length is Euclidean in
that plane. The belt edge is the half-plane Y >= 0, cut into the free space
before the search. A vertex below that plane is not generated and is not
clamped onto the plane afterwards.

The free space is the layer material (holes and engraving stay outside it)
in that half-plane. Already deposited outer and inner walls are obstacles:
an edge that crosses a printed centerline is not in the graph. Infill stays
combable, which is the same rule the rest of the slicer uses.

A straight chord that already lies in this region is returned immediately.
The general search runs only for a chord that does not. The search is a
visibility graph on the polygon vertices, capped at ``max_nodes``. Under
that cap a failed search means the endpoints are not in the same wall-free
component (``disconnected``). Over the cap, or after topology-preserving
simplification, a failed search is ``search_failed`` and is not reported as
a disconnected island. Nothing in this module emits a Z move.
"""

from __future__ import annotations

import heapq
import math

import numpy as np
import shapely
from shapely.geometry import LineString, Point, Polygon, box

# Full visibility stays cheap at this size. Above it the graph keeps each
# ring connected and a short window of shortcuts, and a miss is search_failed.
_FULL_PAIRS = 96
_SHORTCUT_STEPS = 8
_RIM_STUB_MM = 4.0
_OWN_MM = 0.60
_INSET_MM = 0.25
_TIGHT_MM = 0.02
_CACHE_MAX = 32


class RouteResult:
    """One routing answer.

    ``status`` is ``direct``, ``routed``, ``disconnected``, or ``search_failed``.
    ``path`` is None unless a legal polyline was found. ``disconnected`` is a
    mathematical miss (the legal region does not connect the ends). 
    ``search_failed`` means the capped search did not finish the corridor.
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


def _own(parts, point, tol: float):
    """Index of the part that contains ``point``, or the nearest within ``tol``."""
    pt = Point(float(point[0]), float(point[1]))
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


def _build_graph(poly: Polygon, grid, y_floor: float, max_nodes: int):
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

    if len(nodes) <= _FULL_PAIRS and not approximate:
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
    cover = simplified.buffer(_TIGHT_MM)
    starts = np.array([nodes[i] for i, _j in pairs], dtype=np.float64) if pairs else np.zeros((0, 2))
    ends = np.array([nodes[j] for _i, j in pairs], dtype=np.float64) if pairs else np.zeros((0, 2))
    inside = _covered_mask(cover, starts, ends) if pairs else np.zeros(0, dtype=bool)
    neighbors = [[] for _ in nodes]
    for keep, (left, right) in zip(inside, pairs):
        if not keep:
            continue
        if _blocked(grid, nodes[left], nodes[right]):
            continue
        neighbors[left].append(right)
        neighbors[right].append(left)
    for bucket in neighbors:
        bucket.sort()
    return ("graph", approximate, nodes, neighbors)


def _segment_ok(a, b, tight, rim, grid, y_floor: float, allow_stub: bool) -> bool:
    if a[1] < y_floor - 1e-9 or b[1] < y_floor - 1e-9:
        return False
    if _blocked(grid, a, b):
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


def _shortcut(path, tight, grid, y_floor: float):
    """Drop vertices whose removal stays inside the legal region."""
    if len(path) < 3:
        return path
    kept = [path[0]]
    index = 0
    last = len(path) - 1
    while index < last:
        nxt = last
        while nxt > index + 1 and not _segment_ok(path[index], path[nxt], tight, None, grid, y_floor, False):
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


def _path_legal(path, tight, grid, y_floor: float) -> bool:
    """Every segment lies in the original polygon, not the simplified one."""
    if not path or len(path) < 2:
        return False
    for point in path:
        if point[1] < y_floor - 1e-9:
            return False
    for left, right in zip(path, path[1:]):
        if not _segment_ok(left, right, tight, None, grid, y_floor, False):
            return False
    return True


def _finish(path, start, end, tight, grid, y_floor: float):
    if not path or len(path) < 2:
        return None
    base = _dedupe(path)
    base[0] = (float(start[0]), float(start[1]))
    base[-1] = (float(end[0]), float(end[1]))
    base = _dedupe(base)
    if len(base) < 2:
        return None
    short = _dedupe(_shortcut(list(base), tight, grid, y_floor))
    if short:
        short[0] = base[0]
        short[-1] = base[-1]
        short = _dedupe(short)
    # A shortcut that leaves the real outline is dropped. The unsimplified
    # path is kept when it still lies in that outline. A simplified edge that
    # cuts a notch does not become a travel.
    if _path_legal(short, tight, grid, y_floor):
        return short
    if _path_legal(base, tight, grid, y_floor):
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
        return found
    clipped = _clip_floor(zone, y_floor)
    parts = _polygons(clipped)
    cache[key] = parts
    _trim_cache(cache)
    return parts


def _search_inset(poly, start, end, grid, y_floor: float, depth: float, max_nodes: int, cache: dict):
    key = ("graph", id(poly), round(depth, 3), id(grid) if grid is not None else 0, round(y_floor, 5), int(max_nodes))
    built = cache.get(key)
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
                built = _build_graph(target, grid, y_floor, max_nodes)
                if built is None:
                    built = ("empty", False)
        else:
            built = _build_graph(poly, grid, y_floor, max_nodes)
            if built is None:
                built = ("empty", False)
        cache[key] = built
        _trim_cache(cache)
    if built[0] != "graph":
        return None, bool(built[1])
    _tag, approximate, coords, neighbors = built
    coords = list(coords)
    neighbors = [list(bucket) for bucket in neighbors]
    tight = poly.buffer(_TIGHT_MM)
    rim = poly.buffer(_OWN_MM)
    sid = _attach(coords, neighbors, start, tight, rim, grid, y_floor)
    eid = _attach(coords, neighbors, end, tight, rim, grid, y_floor)
    if not neighbors[sid] or not neighbors[eid]:
        return None, approximate
    path = _astar(coords, neighbors, sid, eid)
    if not path:
        return None, approximate
    done = _finish(path, start, end, tight, grid, y_floor)
    return done, approximate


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
    parts = _prepare(zone, y_floor, cache)
    if not parts:
        return RouteResult("disconnected", detail="nothing remains above the Y floor")
    home = _own(parts, start, _OWN_MM)
    dest = _own(parts, end, _OWN_MM)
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
    saw_exact = False
    saw_approx = False
    for depth in (_INSET_MM, 0.0):
        path, approximate = _search_inset(poly, start, end, grid, y_floor, depth, max_nodes, cache)
        if path and len(path) >= 2:
            return RouteResult("routed", path, "interior visibility path")
        if approximate:
            saw_approx = True
        elif depth == 0.0:
            saw_exact = True
    if saw_exact:
        return RouteResult("disconnected", detail="no wall-free corridor inside this component")
    if saw_approx:
        return RouteResult("search_failed", detail="capped search did not find the corridor")
    return RouteResult("disconnected", detail="no wall-free corridor inside this component")
