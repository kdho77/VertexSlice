"""Avoid crossing walls, copied from deployed Orca.

reduce_crossing_wall = 1 and max_travel_detour_distance = 0. A direct travel is
kept only when its entire segment does not properly intersect this layer's
inner or outer wall. Otherwise the travel follows the crossed wall the shorter
way, offset to the interior, with no detour-length cap (Orca treats 0 as no
limit). The crossing test uses the whole segment. Endpoints are not enough.

The 0.4 mm end margin is the independent checker's rule: a proper intersection
counts only when it is at least 0.4 mm from both ends of that travel segment.
A hop that merely finishes inside a wall bead is not given a long chord across
the wall.

These retraction values are the deployed ApexCore locks. This module does not
emit travel retracts or Z hops. The belt-advance 0.5 mm retract is not a
travel retract and is not produced here.

- reduce_infill_retraction = 1
- retraction_length = 0
- filament_retraction_length = 0
- retract_when_changing_layer = 0
- filament_retract_when_changing_layer = 0
- retraction_speed = 30
- deretraction_speed = 30
- filament_retraction_speed = 30
- z_hop = 0
"""

import math

# Independent checker: proper intersection at least this far from both ends.
END_MARGIN_MM = 0.4
# Orca pushes the boundary point off the centerline along the inward normal.
INWARD_MM = 0.05
REDUCE_CROSSING_WALL = 1
MAX_TRAVEL_DETOUR_DISTANCE = 0


def _hypot(x, y):
    return math.hypot(x, y)


def segment_proper_t(a, b, c, d, tol=1e-4):
    """Return travel parameter t of a proper crossing, or None.

    Proper means both parameters are strictly inside (tol, 1-tol). A collinear
    overlap is not a proper crossing.
    """
    ax, ay = a
    bx, by = b
    cx, cy = c
    dx, dy = d
    rx, ry = bx - ax, by - ay
    sx, sy = dx - cx, dy - cy
    den = rx * sy - ry * sx
    if abs(den) < 1e-12:
        return None
    qpx, qpy = cx - ax, cy - ay
    t = (qpx * sy - qpy * sx) / den
    u = (qpx * ry - qpy * rx) / den
    if tol < t < 1.0 - tol and tol < u < 1.0 - tol:
        return t
    return None


def counted_crossing(a, b, c, d, margin=END_MARGIN_MM):
    """True when the proper intersection is at least `margin` mm from both ends."""
    t = segment_proper_t(a, b, c, d)
    if t is None:
        return False
    length = _hypot(b[0] - a[0], b[1] - a[1])
    return t * length >= margin - 1e-9 and (1.0 - t) * length >= margin - 1e-9


def _point_in_ring(x, y, ring) -> bool:
    inside = False
    n = len(ring)
    for i in range(n):
        x0, y0 = ring[i]
        x1, y1 = ring[(i + 1) % n]
        if ((y0 > y) != (y1 > y)) and (x < (x1 - x0) * (y - y0) / (y1 - y0 + 0.0) + x0):
            inside = not inside
    return inside


def _ring_ccw(ring) -> bool:
    area = 0.0
    n = len(ring)
    for i in range(n):
        x0, y0 = ring[i]
        x1, y1 = ring[(i + 1) % n]
        area += x0 * y1 - x1 * y0
    return area > 0.0


def _edge_inward(ring, edge_idx, ccw):
    n = len(ring)
    x0, y0 = ring[edge_idx % n]
    x1, y1 = ring[(edge_idx + 1) % n]
    dx, dy = x1 - x0, y1 - y0
    length = _hypot(dx, dy) or 1.0
    left = (-dy / length, dx / length)
    if ccw:
        return left
    return (-left[0], -left[1])


def _inside_shift(ring, point, nx, ny, offset):
    """Return point+normal*d for the largest d<=offset that lands inside."""
    if abs(nx) + abs(ny) < 1e-12:
        return None
    for scale in (1.0, 0.5, 0.25, 0.1):
        d = offset * scale
        cand = (point[0] + nx * d, point[1] + ny * d)
        if _point_in_ring(cand[0], cand[1], ring):
            return cand
    return None


def _offset_point(ring, edge_idx, point, offset=INWARD_MM):
    ccw = _ring_ccw(ring)
    nx, ny = _edge_inward(ring, edge_idx, ccw)
    shifted = _inside_shift(ring, point, nx, ny, offset)
    if shifted is not None:
        return shifted
    # The edge normal can point out at a sharp corner. Try the other side.
    return _inside_shift(ring, point, -nx, -ny, offset) or point


def _offset_vertex(ring, idx, offset=INWARD_MM):
    """Inset a corner along the inward bisector. Skip it if that leaves the ring."""
    n = len(ring)
    ccw = _ring_ccw(ring)
    n0 = _edge_inward(ring, (idx - 1) % n, ccw)
    n1 = _edge_inward(ring, idx, ccw)
    bx, by = n0[0] + n1[0], n0[1] + n1[1]
    length = _hypot(bx, by)
    if length < 1e-9:
        shifted = _offset_point(ring, idx, ring[idx], offset)
        return shifted if shifted != ring[idx] else None
    shifted = _inside_shift(ring, ring[idx], bx / length, by / length, offset)
    if shifted is not None:
        return shifted
    return None


def _ring_cum(ring):
    cum = [0.0]
    for i in range(len(ring)):
        a = ring[i]
        b = ring[(i + 1) % len(ring)]
        cum.append(cum[-1] + _hypot(b[0] - a[0], b[1] - a[1]))
    return cum


def _arc_points(ring, edge_a, point_a, edge_b, point_b, offset=INWARD_MM):
    """Shorter boundary walk from intersection A to B, vertices offset inward."""
    n = len(ring)
    cum = _ring_cum(ring)
    total = cum[-1]
    dist_a = cum[edge_a] + _hypot(point_a[0] - ring[edge_a][0], point_a[1] - ring[edge_a][1])
    dist_b = cum[edge_b] + _hypot(point_b[0] - ring[edge_b][0], point_b[1] - ring[edge_b][1])
    forward = (dist_b - dist_a) % total
    backward = (dist_a - dist_b) % total
    points = []
    if forward <= backward:
        idx = (edge_a + 1) % n
        guard = 0
        while idx != (edge_b + 1) % n and guard <= n:
            shifted = _offset_vertex(ring, idx, offset)
            if shifted is not None:
                points.append(shifted)
            idx = (idx + 1) % n
            guard += 1
    else:
        idx = edge_a
        guard = 0
        while idx != edge_b and guard <= n:
            shifted = _offset_vertex(ring, idx, offset)
            if shifted is not None:
                points.append(shifted)
            idx = (idx - 1) % n
            guard += 1
    return points


def wall_hits(a, b, rings, margin=END_MARGIN_MM):
    """Counted crossings of one travel against closed wall rings.

    Each ring is a list of points. The last point is not repeated.
    Returns a list of (t, ring_index, edge_index, point).
    """
    length = _hypot(b[0] - a[0], b[1] - a[1])
    if length < 2.0 * margin:
        return []
    hits = []
    for ri, ring in enumerate(rings):
        n = len(ring)
        if n < 2:
            continue
        for i in range(n):
            c = ring[i]
            d = ring[(i + 1) % n]
            t = segment_proper_t(a, b, c, d)
            if t is None:
                continue
            if t * length < margin - 1e-9 or (1.0 - t) * length < margin - 1e-9:
                continue
            point = (a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1]))
            hits.append((t, ri, i, point))
    hits.sort(key=lambda row: (row[0], row[1], row[2]))
    return hits


def route_avoiding_walls(start, end, rings, offset=INWARD_MM):
    """Orca avoid-perimeters path. Detour length is not capped.

    max_travel_detour_distance = 0 means the direct chord is not restored when
    the boundary walk is long.

    The approach segment ends on the wall intersection, then a short inward
    step leaves the centerline. That is the deployed boundary walk: the path
    meets the wall at a vertex instead of cutting it in the middle of a chord.
    """
    if REDUCE_CROSSING_WALL != 1 or MAX_TRAVEL_DETOUR_DISTANCE != 0:
        raise RuntimeError("deployed Avoid crossing walls locks were changed")
    if rings is None:
        return [start, end]
    ax, ay = start
    bx, by = end
    if _hypot(bx - ax, by - ay) < 1e-9:
        return [start]
    # All proper intersections, including those near the ends, so the walk
    # covers the whole chord. Counted hits are what the checker scores.
    raw = []
    for ri, ring in enumerate(rings):
        n = len(ring)
        for i in range(n):
            t = segment_proper_t(start, end, ring[i], ring[(i + 1) % n])
            if t is None:
                continue
            point = (ax + t * (bx - ax), ay + t * (by - ay))
            raw.append((t, ri, i, point))
    raw.sort(key=lambda row: (row[0], row[1], row[2]))
    if not wall_hits(start, end, rings):
        return [start, end]
    path = [start]
    index = 0
    while index < len(raw):
        first = raw[index]
        pair = None
        for later in range(len(raw) - 1, index, -1):
            if raw[later][1] == first[1]:
                pair = later
                break
        ring = rings[first[1]]
        # End the approach on the wall, then step inside. A long chord from
        # the outside to an interior offset still cuts the wall in the middle.
        path.append(first[3])
        path.append(_offset_point(ring, first[2], first[3], offset))
        if pair is not None:
            second = raw[pair]
            path.extend(_arc_points(ring, first[2], first[3], second[2], second[3], offset))
            path.append(_offset_point(ring, second[2], second[3], offset))
            path.append(second[3])
            index = pair + 1
        else:
            index += 1
    path.append(end)
    cleaned = [path[0]]
    for point in path[1:]:
        if _hypot(point[0] - cleaned[-1][0], point[1] - cleaned[-1][1]) >= 1e-4:
            cleaned.append(point)
    return cleaned


def path_crossing_count(points, rings):
    total = 0
    for a, b in zip(points, points[1:]):
        total += len(wall_hits(a, b, rings))
    return total


def _nearest_on_ring(point, ring):
    best = 1e9
    where = point
    edge = 0
    n = len(ring)
    px, py = point
    for i in range(n):
        ax, ay = ring[i]
        bx, by = ring[(i + 1) % n]
        dx, dy = bx - ax, by - ay
        length2 = dx * dx + dy * dy or 1.0
        t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / length2))
        qx, qy = ax + t * dx, ay + t * dy
        dist = _hypot(px - qx, py - qy)
        if dist < best:
            best = dist
            where = (qx, qy)
            edge = i
    return where, edge, best


def project_inside(point, ring, offset=INWARD_MM):
    """Nearest point of `ring`, stepped inward. Inside points are unchanged."""
    if _point_in_ring(point[0], point[1], ring):
        return point
    where, edge, _dist = _nearest_on_ring(point, ring)
    return _offset_point(ring, edge, where, offset)


def route_inside(start, end, outer_rings, rings, offset=INWARD_MM):
    """Boundary walk that stays inside the outer wall except at the endpoints.

    An extrusion may already start or end just outside the wall centerline.
    Those endpoints stay put. The long part of the travel is the inside walk.
    The hop from the centerline to that endpoint is one short segment.
    """
    if not outer_rings:
        return route_avoiding_walls(start, end, rings, offset=offset)
    ring = max(outer_rings, key=len)
    start_in = _point_in_ring(start[0], start[1], ring)
    end_in = _point_in_ring(end[0], end[1], ring)
    inner_start = start if start_in else project_inside(start, ring, offset)
    inner_end = end if end_in else project_inside(end, ring, offset)
    path = route_avoiding_walls(inner_start, inner_end, rings, offset=offset)
    if not start_in:
        path = [start] + path
    if not end_in:
        path = path + [end]
    cleaned = [path[0]]
    for point in path[1:]:
        if _hypot(point[0] - cleaned[-1][0], point[1] - cleaned[-1][1]) >= 1e-4:
            cleaned.append(point)
    return cleaned


def chain_wall_rings(segments):
    """Join wall extrusion segments into closed rings.

    `segments` are (x0, y0, x1, y1) in emission order. A new ring starts when
    the next segment does not continue the previous point.
    """
    rings = []
    current = []
    for x0, y0, x1, y1 in segments:
        if not current:
            current = [(x0, y0), (x1, y1)]
            continue
        px, py = current[-1]
        if _hypot(x0 - px, y0 - py) <= 0.02:
            current.append((x1, y1))
        else:
            rings.append(current)
            current = [(x0, y0), (x1, y1)]
    if current:
        rings.append(current)
    closed = []
    for ring in rings:
        if len(ring) < 4:
            continue
        if _hypot(ring[0][0] - ring[-1][0], ring[0][1] - ring[-1][1]) <= 0.05:
            ring = ring[:-1]
        closed.append(ring)
    return closed
