"""Clearance-aware gyroid traversal. Extrusion geometry is not modified here.

Same-layer interior contact matches the independent measurement: a non-extruding
move, 0.15 mm trimmed at each end, sampled every 0.05 mm, counts when the
nozzle center is inside an already deposited non-belt bead (distance <= w/2)
for more than 0.05 mm.
"""

import math

CONTACT_COUNT_MM = 0.050
TRIM_MM = 0.15
SAMPLE_MM = 0.05


def _point_seg_dist(px, py, ax, ay, bx, by) -> float:
    dx, dy = bx - ax, by - ay
    length2 = dx * dx + dy * dy
    if length2 < 1e-18:
        return math.hypot(px - ax, py - ay)
    t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / length2))
    return math.hypot(px - (ax + t * dx), py - (ay + t * dy))


def interior_contact_length(x0, y0, x1, y1, beads) -> float:
    length = math.hypot(x1 - x0, y1 - y0)
    if length < 0.2 or not beads:
        return 0.0
    near = []
    pad = 1.0
    for bead in beads:
        ax, ay, bx, by, w = bead
        if max(x0, x1) < min(ax, bx) - w / 2 - pad or min(x0, x1) > max(ax, bx) + w / 2 + pad:
            continue
        if max(y0, y1) < min(ay, by) - w / 2 - pad or min(y0, y1) > max(ay, by) + w / 2 + pad:
            continue
        near.append(bead)
    if not near:
        return 0.0
    n = max(1, int(math.ceil(length / SAMPLE_MM)))
    dt = length / n
    hit = 0.0
    for i in range(n):
        dist_along = (i + 0.5) * dt
        if dist_along < TRIM_MM or length - dist_along < TRIM_MM:
            continue
        t = (i + 0.5) / n
        px = x0 + t * (x1 - x0)
        py = y0 + t * (y1 - y0)
        for ax, ay, bx, by, w in near:
            if _point_seg_dist(px, py, ax, ay, bx, by) <= w / 2.0 + 1e-9:
                hit += dt
                break
    return hit


def crosses_top_or_side(x0, y0, x1, y1, xmin, xmax, ymax) -> bool:
    """Proper crossing of the open top edge or a side edge of the outer wall."""
    dx, dy = x1 - x0, y1 - y0
    if abs(dy) > 1e-12:
        t = (ymax - y0) / dy
        if 1e-4 < t < 1.0 - 1e-4:
            x = x0 + t * dx
            if xmin + 1e-4 < x < xmax - 1e-4:
                return True
    for x_edge in (xmin, xmax):
        if abs(dx) < 1e-12:
            continue
        t = (x_edge - x0) / dx
        if 1e-4 < t < 1.0 - 1e-4:
            y = y0 + t * dy
            if 0.09 + 1e-4 < y < ymax - 1e-4:
                return True
    return False


def _belt_via(cursor, start, seam_y):
    """Drop to the belt centerline, cross, then rise. Stays off the top and the sides."""
    points = [cursor]
    down = (cursor[0], seam_y)
    over = (start[0], seam_y)
    if down != points[-1]:
        points.append(down)
    if over != points[-1]:
        points.append(over)
    if start != points[-1]:
        points.append(start)
    return points


def _rect_ring(xmin, ymin, xmax, ymax):
    return [(xmin, ymin), (xmax, ymin), (xmax, ymax), (xmin, ymax)]


def _contained_connector(start, end, outline, wall_width):
    """Straight inside the STL inset, otherwise the shorter path on that inset.

    Returns None when the section has no compliant route. The caller does not
    substitute a walk along the outer perimeter.
    """
    from interior_route import route_interior

    if not outline or wall_width is None or wall_width <= 0:
        return [start, end] if start != end else [start]
    return route_interior(start, end, [outline], wall_width)


def order_chains(chains, seam_x, seam_y, width, xmin, xmax, ymax, inner=None, outline=None, wall_width=None):
    """Deterministic chain order. Connectors use the STL inset router.

    Returns a list of (connector, chain). `connector` is the polyline from the
    previous nozzle position to the chain start, including both ends. A chain
    may be reversed. That does not change the deposited segments.

    `outline` is the layer's STL cross-section in the same plane as the
    chains. When it is omitted, the outer rectangle is that section. The
    inset is 1.5 wall widths. A connector that cannot stay inside it is left
    as the straight segment and is not walked along the perimeter.
    """
    if outline is None and None not in (xmin, xmax, ymax):
        outline = _rect_ring(xmin, seam_y, xmax, ymax)
    spacing = width if wall_width is None else wall_width
    remaining = [(i, list(chain)) for i, chain in enumerate(chains)]
    cursor = (seam_x, seam_y)
    beads = []
    planned = []
    while remaining:
        # Distance is cheap. Contact is scored only for the nearest endpoints
        # so a long chord through deposited beads can lose to a short safe hop.
        ranked = []
        for pos, (index, chain) in enumerate(remaining):
            options = ((chain, 0), (list(reversed(chain)), 1))
            for seq, rev in options:
                start = seq[0]
                dist = math.hypot(start[0] - cursor[0], start[1] - cursor[1])
                ranked.append((round(dist, 6), index, rev, pos, seq, start))
        ranked.sort()
        best = None
        for dist, index, rev, pos, seq, start in ranked[:8]:
            candidates = []
            if not crosses_top_or_side(cursor[0], cursor[1], start[0], start[1], xmin, xmax, ymax):
                candidates.append([cursor, start] if cursor != start else [cursor])
            via = _belt_via(cursor, start, seam_y)
            via_ok = all(
                not crosses_top_or_side(a[0], a[1], b[0], b[1], xmin, xmax, ymax)
                for a, b in zip(via, via[1:])
            )
            # A belt detour is only a candidate when the direct hop is blocked
            # or its contact is long. It is not the default route.
            direct_contact = None
            if candidates:
                direct_contact = interior_contact_length(cursor[0], cursor[1], start[0], start[1], beads)
                if direct_contact > 8.0 and via_ok:
                    candidates.append(via)
            elif via_ok:
                candidates.append(via)
            for path in candidates:
                worst = 0.0
                total = 0.0
                length = 0.0
                blocked = False
                for a, b in zip(path, path[1:]):
                    if crosses_top_or_side(a[0], a[1], b[0], b[1], xmin, xmax, ymax):
                        blocked = True
                        break
                    piece = interior_contact_length(a[0], a[1], b[0], b[1], beads)
                    worst = max(worst, piece)
                    total += piece
                    length += math.hypot(b[0] - a[0], b[1] - a[1])
                if blocked:
                    continue
                key = (round(worst, 6), round(total, 6), round(length, 6), index, rev)
                if best is None or key < best[0]:
                    best = (key, pos, seq, path)
        if best is None:
            _dist, index, rev, pos, seq, start = ranked[0]
            path = [cursor, start] if cursor != start else [cursor]
            best = ((0, 0, 0, index, rev), pos, seq, path)
        _, pos, seq, path = best
        # Chain choice can use a short list. The emitted connector cannot.
        # A direct hop that misses the open top can still cut the inner wall.
        start = seq[0]
        path = _contained_connector(cursor, start, outline, spacing)
        if not path:
            path = [cursor, start] if cursor != start else [cursor]
        remaining.pop(pos)
        planned.append((path, seq))
        _deposit(seq, width, beads)
        cursor = seq[-1]
    back = _contained_connector(cursor, (seam_x, seam_y), outline, spacing)
    if not back:
        back = [cursor, (seam_x, seam_y)] if cursor != (seam_x, seam_y) else [cursor]
    planned.append((back, None))
    return planned


def _deposit(seq, width, beads):
    for a, b in zip(seq, seq[1:]):
        if a != b:
            beads.append((a[0], a[1], b[0], b[1], width))
