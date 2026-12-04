"""Anatomical sections and paths in the ApexCore STL placement."""

from math import dist, sqrt

from shapely.geometry import LineString, Point, Polygon, box
from shapely.ops import nearest_points, substring

from constants import (
    BELT_Y,
    OVERLAP,
    SPEED_BELT,
    SPEED_INFILL,
    SPEED_WALL,
    SPARSE_WALL_W,
    GYROID_SWITCH_T,
    plane_z,
    q3,
)
from gyroid import gyroid_chains
from interior_route import slice_belt_loops
from inset import InsetRouter
from toolpath import LayerPlan, _travel, _extrude


def sections(triangles):
    levels = triangles[:, :, 0] - triangles[:, :, 2]
    lower, upper = levels.min(axis=1), levels.max(axis=1)
    origin = upper.max() - 0.55 + plane_z(1)
    index = 1
    while origin - plane_z(index) >= lower.min():
        z = plane_z(index)
        level = origin - z
        active = triangles[(lower <= level) & (upper >= level)]
        loops = slice_belt_loops(active, z, upper.max())
        if len(loops) != 1:
            raise ValueError(
                f"layer {index} requires one closed section, found {len(loops)}"
            )
        polygon = Polygon([(140 + x, y * sqrt(2)) for x, y in loops[0]])
        if not polygon.is_valid or polygon.area <= 0:
            raise ValueError(f"invalid section on layer {index}")
        yield index, z, polygon
        index += 1


def parts(geom, kind):
    if geom.is_empty:
        return []
    if geom.geom_type == kind:
        return [geom]
    return [item for group in getattr(geom, "geoms", ()) for item in parts(group, kind)]


def rounded(points):
    return [(q3(x), q3(y)) for x, y in points]


def ring_from(ring, start):
    distance = ring.project(start)
    tail = substring(ring, distance, ring.length)
    head = substring(ring, 0, distance)
    return rounded(list(tail.coords) + list(head.coords)[1:])


def wall_region(poly, depth):
    # Extend the belt-contact face before offsetting. The first bead then
    # sits at the printed Y=0.090, with the remaining faces offset normally.
    xmin, ymin, xmax, ymax = poly.bounds
    if ymin > 1e-6:
        return poly.buffer(-depth)
    floor = LineString([(xmin - 1, 0), (xmax + 1, 0)])
    extended = poly
    for edge in parts(poly.intersection(floor), "LineString"):
        a, _, b, _ = edge.bounds
        extended = extended.union(box(a, -2 * depth - 1, b, 0))
    return extended.buffer(-depth).intersection(
        box(xmin, BELT_Y + depth - SPARSE_WALL_W / 2, xmax, ymax)
    )


def plan(index, z, polygon, *, ramp_flow):
    width = SPARSE_WALL_W
    outer = wall_region(polygon, width / 2)
    if outer.geom_type != "Polygon" or outer.is_empty:
        raise ValueError(f"layer {index} has no single printable outer contour")
    xmin, ymin, xmax, ymax = outer.bounds
    low = outer.boundary.intersection(LineString([(xmin - 1, ymin), (xmax + 1, ymin)]))
    seam = nearest_points(low, Point((xmin + xmax) / 2, ymin))[0]
    cursor = rounded([seam.coords[0]])[0]
    moves = []
    depth = width / 2 + width - OVERLAP
    inner = wall_region(polygon, depth)
    thickness = (polygon.bounds[3] - polygon.bounds[1]) / sqrt(2)
    sparse = thickness >= GYROID_SWITCH_T
    router = InsetRouter(polygon, width)
    result = LayerPlan(
        index,
        z,
        z - polygon.bounds[3] / sqrt(2),
        thickness,
        "sparse" if sparse else "solid",
        2,
        width,
        width,
        ymax,
        *cursor,
        moves=moves,
    )

    def connect(dest):
        nonlocal cursor
        if dest == cursor:
            return
        path = router.route(cursor, dest, seam=(result.seam_x, result.seam_y))
        if path is None:
            raise ValueError(f"layer {index} has no interior route {cursor} -> {dest}")
        for point in path[1:]:
            _travel(moves, *point, "interior approach")
        cursor = dest

    def deposit(chain, feature, bead_width, speed):
        nonlocal cursor
        connect(chain[0])
        for point in chain[1:]:
            if point != cursor:
                feed = (
                    SPEED_BELT
                    if feature == "outer" and max(point[1], cursor[1]) <= BELT_Y + 0.001
                    else speed
                )
                _extrude(moves, *point, bead_width, feed, feature)
                cursor = point

    contours = []
    while not inner.is_empty:
        contours.extend(parts(inner, "Polygon"))
        if sparse:
            break
        depth += width - OVERLAP
        inner = wall_region(polygon, depth)

    if sparse:
        infill_width = 1.0 if index >= 36 else 0.7
        fill = inner.buffer(-((width + infill_width) / 2 - OVERLAP))
        chains = []
        for island in parts(fill, "Polygon"):
            for chain in gyroid_chains(island.bounds, z, anchor_rectangle=False):
                for line in parts(LineString(chain).intersection(island), "LineString"):
                    points = rounded(list(line.coords))
                    if len(set(points)) > 1:
                        chains.append(points)
        result.gyroid_width = infill_width
        result.gyroid_polylines = list(chains)
        while chains:
            _, pos, reverse = min(
                (dist(cursor, seq[end]), i, end == -1)
                for i, seq in enumerate(chains)
                for end in (0, -1)
            )
            chain = chains.pop(pos)
            deposit(
                chain[::-1] if reverse else chain, "gyroid", infill_width, SPEED_INFILL
            )
    for contour in reversed(contours):
        ring = LineString(contour.exterior.coords)
        start = nearest_points(ring, Point(cursor))[0]
        deposit(ring_from(ring, start), "inner", width, SPEED_WALL)
    deposit(
        ring_from(LineString(outer.exterior.coords), seam), "outer", width, SPEED_WALL
    )
    return result
