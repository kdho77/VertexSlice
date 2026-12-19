"""Optional native toolpath passes.

ApexLight wall simplify is on at 0.025 mm unless ``VERTEXSLICE_WALL_SIMPLIFY``
is set. Every other pass, and wall simplify on every other material, stays off
unless a flag says otherwise.

Flags (environment, or the matching ``build_gcode`` argument):

- ``VERTEXSLICE_WALL_SIMPLIFY`` merges collinear wall vertices.
  ApexLight does this at 0.025 mm unless the variable is set. Every other
  material stays off unless the variable is ``1``. ``0`` disables the pass
  on ApexLight too, which is the rollback to the unsimplified wall.
  ``VERTEXSLICE_WALL_SIMPLIFY_MM`` is the Douglas-Peucker deviation in
  millimetres when the pass is on. When that is unset, the deviation is 0.025.
  0.01, 0.025, and 0.05 were measured. 0.025 is the default because it clears
  the command-count goal with margin under the 0.05 mm deviation cap.
- ``VERTEXSLICE_RETRACT_OPTIMIZE=1`` skips the 1.5 mm retract on travels that
  stay inside the outer-wall comb boundary, reroutes a travel that would leave
  it, and reorders disconnected open paths.
- ``VERTEXSLICE_COMB_MAX_FACTOR`` is how much longer that inside route may be
  than the straight hop before the travel retracts instead. Default 3.
- ``VERTEXSLICE_MOTION_OPTIMIZE=1`` drops moves that quantize to the same
  millimetre. It does not cut a new chord across a travel, and it does not
  rewrite M201 or M204.
- ``VERTEXSLICE_RETRACT_LOG=1`` records why each travel did or did not retract.
  The log is not written into the G-code.

Wall thickness, infill spacing, hardness multipliers, and the feed on each
extrusion are not inputs here. A simplified wall keeps its endpoints, so the
seam and the first belt segment stay on the points the planner already chose.
"""

from __future__ import annotations

import heapq
import math
import os

from extrusion import extrusion_length
from shapely.geometry import LineString, Point

# A vertex this far from straight is a corner (engraving, trimline, heel).
# It is an anchor, so Douglas-Peucker cannot cut it off.
CORNER_DEG = 35.0
# Validator ``e_sanity`` rejects a single extrusion word above 20 mm of filament.
E_COMMAND_MAX = 18.0
# Travel stays this far inside the inner face of the outer bead.
COMB_INSET_EXTRA_MM = 0.05
# An inside detour longer than this times the straight hop retracts instead.
COMB_MAX_FACTOR = 3.0
# ApexLight wall simplify. 0.01 and 0.05 were measured beside this. 0.025
# clears the command-count goal and stays under the 0.05 mm deviation cap.
WALL_SIMPLIFY_DEFAULT_MM = 0.025


def _wall_simplify_deviation(fallback: float) -> float:
    raw = os.environ.get("VERTEXSLICE_WALL_SIMPLIFY_MM", "").strip()
    if not raw:
        return max(0.0, float(fallback))
    return max(0.0, float(raw))


def resolve_wall_simplify_mm(override, *, default_mm: float = 0.0) -> float:
    """Max wall deviation in mm. 0 disables the pass.

    An explicit ``override`` wins, including 0. Otherwise
    ``VERTEXSLICE_WALL_SIMPLIFY`` is the switch:

    * ``0`` disables the pass. That is the ApexLight rollback.
    * ``1`` enables it. The deviation is ``VERTEXSLICE_WALL_SIMPLIFY_MM``,
      or 0.025 when that is unset.
    * unset uses ``default_mm``. ApexLight passes 0.025. Every other
      material passes 0. A positive default still honors
      ``VERTEXSLICE_WALL_SIMPLIFY_MM`` when that variable is set.

    Any other value disables the pass. Historically only ``1`` turned the
    pass on, and a typo must not enable it.
    """
    if override is not None:
        return max(0.0, float(override))
    flag = os.environ.get("VERTEXSLICE_WALL_SIMPLIFY")
    if flag is not None:
        if flag.strip() != "1":
            return 0.0
        return _wall_simplify_deviation(WALL_SIMPLIFY_DEFAULT_MM)
    if float(default_mm) <= 0.0:
        return 0.0
    return _wall_simplify_deviation(default_mm)


def resolve_flag(override, env_name: str) -> bool:
    if override is not None:
        return bool(override)
    return os.environ.get(env_name, "").strip() == "1"


def retract_log_enabled() -> bool:
    return os.environ.get("VERTEXSLICE_RETRACT_LOG", "").strip() == "1"


def resolve_comb_max_factor(override=None) -> float:
    """Longest inside route, as a multiple of the straight hop. Default 3."""
    if override is not None:
        return max(1.0, float(override))
    raw = os.environ.get("VERTEXSLICE_COMB_MAX_FACTOR", "").strip()
    if not raw:
        return COMB_MAX_FACTOR
    return max(1.0, float(raw))


class FlowPath(list):
    """Point list with a per-segment extrusion multiplier. ``flow[i]`` covers i to i+1."""

    def __init__(self, points, flow):
        super().__init__(points)
        self.flow = list(flow)


def _hypot(a, b) -> float:
    return math.hypot(b[0] - a[0], b[1] - a[1])


def path_length(points) -> float:
    return sum(_hypot(a, b) for a, b in zip(points, points[1:]))


def _closed(points) -> bool:
    return len(points) >= 4 and _hypot(points[0], points[-1]) <= 1e-6


def _turn_deg(a, b, c) -> float:
    ax, ay = b[0] - a[0], b[1] - a[1]
    bx, by = c[0] - b[0], c[1] - b[1]
    la = math.hypot(ax, ay)
    lb = math.hypot(bx, by)
    if la < 1e-12 or lb < 1e-12:
        return 180.0
    cross = ax * by - ay * bx
    dot = ax * bx + ay * by
    return abs(math.degrees(math.atan2(cross, dot)))


def _dedupe(points):
    if not points:
        return []
    out = [(float(points[0][0]), float(points[0][1]))]
    for point in points[1:]:
        xy = (float(point[0]), float(point[1]))
        if _hypot(out[-1], xy) > 1e-9:
            out.append(xy)
    return out


def _rdp(points, tol: float):
    """Douglas-Peucker. Endpoints stay. A removed vertex is at most ``tol`` from the chord."""
    count = len(points)
    if count <= 2:
        return list(points)
    keep = [False] * count
    keep[0] = keep[-1] = True
    stack = [(0, count - 1)]
    while stack:
        left, right = stack.pop()
        ax, ay = points[left]
        bx, by = points[right]
        dx, dy = bx - ax, by - ay
        span = math.hypot(dx, dy)
        best = 0.0
        best_i = None
        for index in range(left + 1, right):
            px, py = points[index]
            if span < 1e-12:
                dist = math.hypot(px - ax, py - ay)
            else:
                dist = abs(dy * px - dx * py + bx * ay - by * ax) / span
            if dist > best:
                best = dist
                best_i = index
        if best_i is not None and best > tol:
            keep[best_i] = True
            stack.append((left, best_i))
            stack.append((best_i, right))
    return [points[index] for index in range(count) if keep[index]]


def _slice_ring(ring, start: int, end: int):
    count = len(ring)
    if end < count:
        return ring[start : end + 1]
    return ring[start:] + ring[: end - count + 1]


def _anchors(ring, closed: bool) -> list[int]:
    """Seam, the first segment after it, both ends, and sharp corners."""
    count = len(ring)
    anchors = {0}
    if count > 2:
        # The first printed segment is this edge. Keeping it holds Y 0.090 and the seam.
        anchors.add(1)
    if not closed:
        anchors.add(count - 1)
    if count >= 3:
        last = count if closed else count - 1
        for index in range(0 if closed else 1, last):
            prev_i = (index - 1) % count
            next_i = (index + 1) % count
            if _turn_deg(ring[prev_i], ring[index], ring[next_i]) >= CORNER_DEG:
                anchors.add(index)
    return sorted(anchors)


def _simplify_ring(ring, tol: float, closed: bool):
    anchors = _anchors(ring, closed)
    spans = list(zip(anchors, anchors[1:]))
    if closed:
        spans.append((anchors[-1], anchors[0] + len(ring)))
    elif anchors[-1] != len(ring) - 1:
        spans.append((anchors[-1], len(ring) - 1))
    simplified = []
    for start, end in spans:
        piece = _rdp(_slice_ring(ring, start, end), tol)
        if simplified:
            simplified.extend(piece[1:])
        else:
            simplified.extend(piece)
    return simplified


def _point_segment_distance(point, start, end) -> float:
    ax, ay = start
    bx, by = end
    dx, dy = bx - ax, by - ay
    span = math.hypot(dx, dy)
    if span < 1e-12:
        return math.hypot(point[0] - ax, point[1] - ay)
    return abs(dy * point[0] - dx * point[1] + bx * ay - by * ax) / span


def _max_deviation_scan(original, simplified) -> float:
    worst = 0.0
    segments = list(zip(simplified, simplified[1:]))
    for point in original:
        nearest = min(_point_segment_distance(point, start, end) for start, end in segments)
        if nearest > worst:
            worst = nearest
    return worst


def max_deviation(original, simplified) -> float:
    """Greatest distance from an original vertex to the simplified polyline.

    Douglas-Peucker keeps an ordered subsequence of the original vertices, so
    each original vertex is measured against the one chord that spans it.
    A point that is not on that subsequence falls back to the full scan.
    The number is the same either way.
    """
    if len(simplified) < 2:
        return 0.0
    first = {}
    closing = (
        len(original) >= 2
        and original[0][0] == original[-1][0]
        and original[0][1] == original[-1][1]
    )
    for index, point in enumerate(original):
        key = (point[0], point[1])
        if key in first:
            if not (closing and index == len(original) - 1 and first[key] == 0):
                return _max_deviation_scan(original, simplified)
        else:
            first[key] = index
    positions = []
    for point in simplified:
        key = (point[0], point[1])
        found = first.get(key)
        if found is None:
            return _max_deviation_scan(original, simplified)
        positions.append(found)
    for prev, nxt in zip(positions, positions[1:]):
        if nxt > prev or nxt == 0:
            continue
        return _max_deviation_scan(original, simplified)
    worst = 0.0
    count = len(original)
    for (start, end), (left, right) in zip(zip(simplified, simplified[1:]), zip(positions, positions[1:])):
        if right > left:
            span = range(left + 1, right)
        else:
            # The chord wraps the closed ring. The duplicated close is an endpoint.
            stop = count - 1 if closing else count
            span = list(range(left + 1, stop)) + list(range(0, right))
        for index in span:
            dist = _point_segment_distance(original[index], start, end)
            if dist > worst:
                worst = dist
    return worst


def max_segment_mm(width: float, scale: float, filament_flow: float) -> float:
    """Longest chord whose emitted E stays under the sanity cap."""
    per_mm = extrusion_length(width, 1.0) * max(float(filament_flow), 1e-9) * max(float(scale), 1e-9)
    if per_mm <= 1e-12:
        return 80.0
    return min(80.0, E_COMMAND_MAX / per_mm)


def _split_long(points, limit: float):
    if len(points) < 2 or limit <= 0:
        return list(points)
    out = [points[0]]
    for end in points[1:]:
        start = out[-1]
        dist = _hypot(start, end)
        if dist <= limit + 1e-9:
            out.append(end)
            continue
        pieces = int(math.ceil(dist / limit))
        for step in range(1, pieces + 1):
            t = step / pieces
            out.append((start[0] + (end[0] - start[0]) * t, start[1] + (end[1] - start[1]) * t))
    return out


def simplify_wall_path(points, tol_mm: float, *, width: float, filament_flow: float = 1.0):
    """Return ``(points, scale, deviation_mm)``.

    ``scale`` multiplies filament length so the wall's extrusion volume matches
    the unsimplified centerline. Deviation is the max original-vertex error
    before the long-chord split; the split lies on those chords.
    """
    original = _dedupe(points)
    if tol_mm <= 0 or len(original) < 3:
        return list(points), 1.0, 0.0
    closed = _closed(original)
    ring = original[:-1] if closed else original
    if len(ring) < 3:
        return list(points), 1.0, 0.0
    simplified = _simplify_ring(ring, float(tol_mm), closed)
    if len(simplified) < 2:
        return list(points), 1.0, 0.0
    deviation = max_deviation(original, simplified)
    old_len = path_length(original)
    new_len = path_length(simplified)
    scale = 1.0 if new_len <= 1e-9 else old_len / new_len
    simplified = _split_long(simplified, max_segment_mm(width, scale, filament_flow))
    return simplified, scale, deviation


def quant_same_xy(x: float, y: float, other_x: float, other_y: float) -> bool:
    """True when both points emit the same X Y at the G-code millimetre."""
    return f"{x:.3f}" == f"{other_x:.3f}" and f"{y:.3f}" == f"{other_y:.3f}"


def drop_quantized_duplicates(points, origin=None):
    """Drop vertices that would not move the nozzle at 0.001 mm resolution."""
    kept = []
    prev = origin
    for point in points:
        if prev is not None and quant_same_xy(point[0], point[1], prev[0], prev[1]):
            continue
        kept.append(point)
        prev = point
    return kept


def _flip_path(points):
    flow = getattr(points, "flow", None)
    flipped = list(reversed(points))
    if flow is None:
        return flipped
    return FlowPath(flipped, list(reversed(flow)))


def _is_closed_path(points) -> bool:
    return len(points) >= 4 and _hypot(points[0], points[-1]) <= 1e-4


def order_disconnected(items, inside_fn, start=None):
    """Nearest open end, walls before infill. The first wall is the seam and stays first.

    ``inside_fn(a, b)`` is true when the straight hop stays in the printed region.
    An inside hop wins over a shorter hop that leaves the part, so the new order
    does not invent an outside stringing move just to save distance.
    Closed walls are not rotated: the seam vertex stays the start.
    """
    if len(items) < 3:
        return items
    walls = []
    infill = []
    for item in items:
        if item[0] in ("outer", "inner") and not infill:
            walls.append(item)
        else:
            infill.append(item)
    ordered_walls = _nearest(walls, inside_fn, lock_first=True, allow_flip=False, start=None)
    cursor = ordered_walls[-1][1][-1] if ordered_walls else start
    ordered_infill = _nearest(infill, inside_fn, lock_first=False, allow_flip=True, start=cursor)
    return ordered_walls + ordered_infill


def _nearest(items, inside_fn, *, lock_first: bool, allow_flip: bool, start):
    pending = list(items)
    ordered = []
    if lock_first and pending:
        ordered.append(pending.pop(0))
        cursor = ordered[-1][1][-1]
    else:
        cursor = start
    while pending:
        # Distance is cheap. The outline test is not, so only the nearest few
        # hops are asked whether they stay inside the part.
        ranked = []
        for index, item in enumerate(pending):
            pts = item[1]
            closed = _is_closed_path(pts)
            ends = (0,) if closed or not allow_flip else (0, 1)
            for end_i in ends:
                point = pts[0] if end_i == 0 else pts[-1]
                if cursor is None:
                    distance = 0.0
                else:
                    distance = (point[0] - cursor[0]) ** 2 + (point[1] - cursor[1]) ** 2
                ranked.append((distance, index, end_i, point))
        ranked.sort(key=lambda row: row[0])
        chosen = ranked[0]
        if cursor is not None and inside_fn is not None:
            for row in ranked[:8]:
                if inside_fn(cursor, row[3]):
                    chosen = row
                    break
        _distance, index, end_i, _point = chosen
        feature, pts, width, speed = pending.pop(index)
        if end_i == 1:
            pts = _flip_path(pts)
        ordered.append((feature, pts, width, speed))
        cursor = pts[-1]
    return ordered


def _parts(geom):
    if geom is None or geom.is_empty:
        return []
    if geom.geom_type == "Polygon":
        return [geom]
    if geom.geom_type == "MultiPolygon":
        return [part for part in geom.geoms if not part.is_empty]
    return []


def _clean_ring(coords):
    pts = []
    for x, y in coords:
        point = (float(x), float(y))
        if pts and _hypot(pts[-1], point) < 1e-6:
            continue
        pts.append(point)
    if len(pts) >= 2 and _hypot(pts[0], pts[-1]) < 1e-6:
        pts.pop()
    return pts


def _ring_area(pts) -> float:
    total = 0.0
    count = len(pts)
    for index, point in enumerate(pts):
        nxt = pts[(index + 1) % count]
        total += point[0] * nxt[1] - nxt[0] * point[1]
    return total / 2.0


def _orient_ring(coords, *, ccw: bool):
    pts = _clean_ring(coords)
    if len(pts) < 3:
        return pts
    if (_ring_area(pts) > 0) != ccw:
        pts.reverse()
    return pts


def _turn_sin(prev, point, nxt) -> float:
    ax, ay = point[0] - prev[0], point[1] - prev[1]
    bx, by = nxt[0] - point[0], nxt[1] - point[1]
    la = math.hypot(ax, ay)
    lb = math.hypot(bx, by)
    if la < 1e-9 or lb < 1e-9:
        return 0.0
    return (ax * by - ay * bx) / (la * lb)


def _segment_inside(a, b, poly) -> bool:
    if _hypot(a, b) < 1e-9:
        return True
    return poly.covers(LineString([a, b]))


def _line_of(points):
    if len(points) < 2:
        return None
    return LineString(points)


class _InsetGraph:
    """Shortest path inside one polygon. Nodes are the concave corners."""

    def __init__(self, poly):
        # Collinear mesh vertices are not corners. 0.05 mm keeps a real notch
        # and drops the arch down to the bends a shortest path can turn on.
        simplified = poly.simplify(0.05, preserve_topology=True)
        if simplified.is_empty or simplified.geom_type != "Polygon":
            simplified = poly
        self.poly = simplified
        self.rings = [_orient_ring(simplified.exterior.coords, ccw=True)]
        self.rings.extend(_orient_ring(hole.coords, ccw=False) for hole in simplified.interiors)
        self.rings = [ring for ring in self.rings if len(ring) >= 3]
        # One grown copy so a point that lands on the inset boundary still counts.
        self.room = poly.buffer(1e-4)
        self.nodes = []
        self.locate = []
        for ring_index, ring in enumerate(self.rings):
            count = len(ring)
            for index in range(count):
                # Both the outer ring and a hole use a negative turn for a
                # corner the free space has to go around.
                if _turn_sin(ring[index - 1], ring[index], ring[(index + 1) % count]) < -0.02:
                    self.nodes.append(ring[index])
                    self.locate.append((ring_index, index))
        self.edges = [[] for _ in self.nodes]
        self._built = False

    def _build(self):
        if self._built:
            return
        self._built = True
        by_ring = {}
        for node_index, (ring_index, vert_index) in enumerate(self.locate):
            by_ring.setdefault(ring_index, []).append((vert_index, node_index))
        for ring_index, found in by_ring.items():
            found.sort()
            ring = self.rings[ring_index]
            count = len(found)
            for pos, (vert_index, node_index) in enumerate(found):
                next_vert, next_node = found[(pos + 1) % count]
                self._link_boundary(node_index, next_node, ring, vert_index, next_vert)
        count = len(self.nodes)
        for i in range(count):
            for j in range(i + 1, count):
                if any(other == j for other, _length, _via in self.edges[i]):
                    continue
                if _segment_inside(self.nodes[i], self.nodes[j], self.room):
                    length = _hypot(self.nodes[i], self.nodes[j])
                    self.edges[i].append((j, length, None))
                    self.edges[j].append((i, length, None))

    def _link_boundary(self, left, right, ring, start, end):
        if _segment_inside(ring[start], ring[end], self.room):
            length = _hypot(ring[start], ring[end])
            self.edges[left].append((right, length, None))
            self.edges[right].append((left, length, None))
            return
        length, mids = self._chain(ring, start, end)
        # The other direction is this same arc reversed. Walking forward from
        # the far vertex goes the long way around the ring.
        self.edges[left].append((right, length, mids))
        self.edges[right].append((left, length, list(reversed(mids))))

    def _chain(self, ring, start, end):
        count = len(ring)
        mids = []
        index = start
        length = 0.0
        prev = ring[start]
        while index != end:
            index = (index + 1) % count
            point = ring[index]
            length += _hypot(prev, point)
            if index != end:
                mids.append(point)
            prev = point
        return length, mids

    def shortest(self, start, end):
        start = (float(start[0]), float(start[1]))
        end = (float(end[0]), float(end[1]))
        if _segment_inside(start, end, self.room):
            return [start, end]
        self._build()
        if not self.nodes:
            return None
        base = len(self.nodes)
        nodes = self.nodes + [start, end]
        adj = [list(row) for row in self.edges]
        adj.append([])
        adj.append([])
        source, target = base, base + 1
        for index, point in enumerate(self.nodes):
            if _segment_inside(start, point, self.room):
                length = _hypot(start, point)
                adj[source].append((index, length, None))
                adj[index].append((source, length, None))
            if _segment_inside(end, point, self.room):
                length = _hypot(end, point)
                adj[target].append((index, length, None))
                adj[index].append((target, length, None))
        dist = [math.inf] * len(nodes)
        prev = [None] * len(nodes)
        dist[source] = 0.0
        heap = [(0.0, source)]
        while heap:
            so_far, node = heapq.heappop(heap)
            if so_far != dist[node]:
                continue
            if node == target:
                break
            for other, length, via in adj[node]:
                nxt = so_far + length
                if nxt < dist[other]:
                    dist[other] = nxt
                    prev[other] = (node, via)
                    heapq.heappush(heap, (nxt, other))
        if dist[target] == math.inf:
            return None
        path = [end]
        node = target
        while node != source:
            came, via = prev[node]
            if via:
                path.extend(reversed(via))
            path.append(nodes[came])
            node = came
        path.reverse()
        kept = [path[0]]
        for point in path[1:]:
            if _hypot(kept[-1], point) >= 1e-6:
                kept.append(point)
        return kept


class _CombIsland:
    def __init__(self, center, inset):
        self.center = center
        self.inset = inset
        self._graphs = {}

    def _graph(self, component):
        graph = self._graphs.get(id(component))
        if graph is None:
            graph = _InsetGraph(component)
            self._graphs[id(component)] = graph
        return graph

    def covers_path(self, points, slack: float) -> bool:
        line = _line_of(points)
        if line is None or self.inset is None:
            return False
        return self.inset.buffer(max(slack, 0.0)).covers(line)

    def covers_center(self, points, tol: float) -> bool:
        line = _line_of(points)
        if line is None:
            return True
        return self.center.buffer(tol).covers(line)

    def route(self, start, end):
        best = None
        best_len = None
        for component in _parts(self.inset):
            entry = _enter(start, self.center, component)
            leave = _enter(end, self.center, component)
            if entry is None or leave is None:
                continue
            middle = self._graph(component).shortest(entry, leave)
            if middle is None:
                continue
            path = [start]
            if _hypot(start, entry) > 1e-6:
                path.append(entry)
            path.extend(middle[1:])
            if _hypot(path[-1], end) > 1e-6:
                path.append(end)
            length = path_length(path)
            if best_len is None or length < best_len:
                best, best_len = path, length
        return best


def _enter(point, center, component):
    """Where a wall point joins the inset, or None if that stub leaves the part."""
    start = (float(point[0]), float(point[1]))
    spot = Point(start)
    if not center.buffer(0.05).covers(spot):
        return None
    if component.covers(spot):
        return start
    boundary = component.boundary
    nearest = boundary.interpolate(boundary.project(spot))
    landed = (float(nearest.x), float(nearest.y))
    if _segment_inside(start, landed, center.buffer(0.05)):
        return landed
    anchor = component.representative_point()
    ray = LineString([start, (float(anchor.x), float(anchor.y))])
    hit = ray.intersection(boundary)
    candidates = []
    if hit.is_empty:
        return None
    if hit.geom_type == "Point":
        candidates = [hit]
    elif hit.geom_type == "MultiPoint":
        candidates = list(hit.geoms)
    else:
        candidates = [geom for geom in getattr(hit, "geoms", []) if geom.geom_type == "Point"]
    if not candidates:
        return None
    chosen = min(candidates, key=lambda geom: geom.distance(spot))
    landed = (float(chosen.x), float(chosen.y))
    if _segment_inside(start, landed, center.buffer(0.05)):
        return landed
    return None


def build_comb_zones(polygons, width: float):
    """Inset each outer-wall loop by half the bead plus 0.05 mm.

    ``polygons`` are the outer centerlines, holes included. A negative buffer
    shrinks the exterior and opens the holes, so a travel cannot cross either.
    """
    inset_mm = float(width) / 2.0 + COMB_INSET_EXTRA_MM
    zones = []
    for poly in polygons or []:
        for part in _parts(poly):
            inset = part.buffer(-inset_mm, join_style=2, mitre_limit=2.0)
            zones.append(_CombIsland(part, None if inset.is_empty else inset))
    return zones


def _path_in_some(points, zones, slack: float) -> bool:
    return any(zone.covers_path(points, slack) for zone in zones)


def confine_travel(points, kind, zones, *, max_factor=COMB_MAX_FACTOR):
    """Keep a travel inside the comb boundary, or say that it must retract.

    The returned path is what should be emitted. ``inside`` is true only when
    that path stays in the inset (a direct join from a wall point onto the
    inset is allowed when the join itself stays inside the outer centerline).
    """
    pts = [(float(p[0]), float(p[1])) for p in points] if points else []
    if kind == "same" or len(pts) < 2:
        return pts, kind, True
    if not zones:
        return pts, kind, True
    if _path_in_some(pts, zones, 0.02):
        return pts, kind, True
    straight = _hypot(pts[0], pts[-1])
    best = None
    best_len = None
    for zone in zones:
        route = zone.route(pts[0], pts[-1])
        if route is None or not zone.covers_center(route, 0.05):
            continue
        length = path_length(route)
        if best_len is None or length < best_len:
            best, best_len = route, length
    if best is None or best_len > float(max_factor) * max(straight, 1e-9):
        return pts, kind, False
    return best, "comb", True


def retract_decision(*, length: float, kind: str, retract_mm: float, inside: bool, travel_limit: float):
    """Whether this travel retracts, and the reason name.

    Distance and speed are not decided here. The caller still emits 1.5 mm at
    30 mm/s when this returns true. A path that stays inside the comb boundary
    does not retract. A path that leaves it retracts even when it is shorter
    than the 2 mm minimum. There is no short-travel exemption for an outside move.
    """
    if retract_mm <= 0:
        return False, "retract_disabled"
    if kind == "same" or length <= 1e-4:
        return False, "connected"
    if inside:
        if length <= travel_limit:
            return False, "short_inside"
        return False, "combing_inside"
    if length <= travel_limit:
        return True, "short_outside"
    if kind == "island":
        return True, "island_gap"
    if kind == "unrouted":
        return True, "unrouted_exposed"
    return True, "exposed_surface"


def baseline_retract_reason(*, length: float, kind: str, retract_mm: float, travel_limit: float):
    """The production rule: retract on every travel longer than 2 mm except a zero move.

    ``long_interior`` and ``long_comb`` are travels that already stay inside the
    part. They are the bulk of the retract count. The optimize flag stops those.
    """
    if retract_mm <= 0:
        return False, "retract_disabled"
    if kind == "same":
        return False, "connected"
    if length <= travel_limit:
        return False, "short_travel"
    return True, f"long_{kind}"


def marlin_motion_report() -> dict:
    """How the native start block sets acceleration, and what Marlin does with it.

    Values are the ones ``_production_start`` already emits. This report does
    not change them. No firmware capture was available to justify a different
    number, and the process-profile accelerations are not what the file emits.
    """
    return {
        "emitted": {
            "M201": "X5000 Y5000 Z100 E5000",
            "M203": "X500 Y500 Z20 E60",
            "M204": "P10000 R1000 T10000",
            "M205": "X10.00 Y10.00 Z0.40 E2.50",
        },
        "assumption": (
            "Vertex Apex machine profile gcode_flavor is marlin. "
            "M201 is the per-axis acceleration ceiling (mm/s^2). "
            "M203 is the per-axis feedrate ceiling (mm/s). "
            "M204 P is print acceleration, R is retract acceleration, T is travel acceleration. "
            "Legacy M204 S, which sets print and travel together, is not emitted. "
            "M205 is classic jerk (mm/s)."
        ),
        "effective_xy_accel_mm_s2": 5000,
        "why_effective_is_5000": (
            "M204 asks for 10000 on print and travel, but M201 caps X and Y at 5000. "
            "Marlin clamps the move to the axis ceiling, so XY print and travel acceleration "
            "are 5000 mm/s^2. Z is capped at 100. Retract acceleration 1000 is under the E cap of 5000."
        ),
        "profile_notes": {
            "vertex_apex_start_gcode": (
                "fdm_vertex_apex_common.json start gcode ends with M204 S3000. "
                "The native engine does not emit that line. The production comment already excludes it."
            ),
            "ideaformer_limits": (
                "M201, M203, and M205 match fdm_ideaformer_common.json "
                "(X/Y/Z/E accel 5000/5000/100/5000, speeds 500/500/20/60, jerk 10/10/0.4/2.5). "
                "That file's flavor is klipper and its travel accel is 9000, extruding accel 5000. "
                "Those two do not match the emitted M204."
            ),
            "marlin_machine_common": (
                "fdm_machine_common.json is marlin and sets extruding acceleration to 10000 "
                "and retracting acceleration to 1000, which matches M204 P and R. "
                "It has no separate travel acceleration; T10000 follows the X acceleration there."
            ),
            "process_profile": (
                "fdm_process_apex_insole_common.json sets default acceleration 5000, "
                "outer wall 3000, travel 5000, and initial layer 3000. "
                "The native writer never emits a per-feature M204, so those values do not reach the file."
            ),
        },
        "layer_transition": (
            "Each layer advance is one G1 Z at the travel feed (212 mm/s, F12720). "
            "There is no G4 dwell and no extra slow feed on the Z line. "
            "The 4 second minimum layer time still scales extrusion feeds when a layer is shorter than that. "
            "The first printed layer's extrusion feed stays 10 mm/s (F600). "
            "The motion flag does not change either policy."
        ),
        "values_changed": False,
    }
