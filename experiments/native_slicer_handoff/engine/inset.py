"""Route machine XY moves against the actual section, after G-code rounding."""

from math import dist, sqrt
from shapely import affinity
from shapely.geometry import LineString, Point
from shapely.ops import nearest_points, substring, polylabel

from interior_route import ACCESS_CAP_MM, OFFSET_FACTOR, THIN_FLOOR_MM


class InsetRouter:
    def __init__(self, polygon, width):
        self.polygon = polygon
        # The surface grader measures clearance in STL transverse/height
        # coordinates and access length in machine XY coordinates.
        plane = affinity.scale(polygon, yfact=1 / sqrt(2), origin=(0, 0))
        inset = OFFSET_FACTOR * width
        if plane.buffer(-inset).is_empty:
            radius = plane.boundary.distance(polylabel(plane, tolerance=0.005))
            inset = max(THIN_FLOOR_MM, radius - THIN_FLOOR_MM)
        self.limit = inset
        self.plane = plane
        core = plane.buffer(-(inset + 0.005), quad_segs=24)
        core = affinity.scale(core, yfact=sqrt(2), origin=(0, 0))
        self.cores = [core] if core.geom_type == "Polygon" else list(core.geoms)

    def route(self, start, end, *, seam=None):
        if start == end:
            return [start]
        if not all(self.polygon.covers(Point(p)) for p in (start, end)):
            return None
        for core in self.cores:
            if core.is_empty:
                continue
            gates = [nearest_points(Point(p), core)[1] for p in (start, end)]
            coords = [g.coords[0] for g in gates]
            if any(
                p != seam and dist(p, q) > ACCESS_CAP_MM + 0.001
                for p, q in zip((start, end), coords)
            ):
                continue
            a, b = coords
            if a == b or core.covers(LineString([a, b])):
                trunk = [a, b]
            else:
                ring = LineString(core.exterior.coords)
                pa, pb = [nearest_points(g, ring)[1] for g in gates]
                lo, hi = sorted([ring.project(pa), ring.project(pb)])
                forward = list(substring(ring, lo, hi).coords)
                back = (
                    list(substring(ring, lo, 0).coords)
                    + list(substring(ring, ring.length, hi).coords)[1:]
                )
                arc = forward if hi - lo <= ring.length - (hi - lo) else back
                if ring.project(pa) > ring.project(pb):
                    arc.reverse()
                trunk = [a, *arc, b]
            trunk = [(round(x, 3), round(y, 3)) for x, y in trunk]
            # G-code is emitted at 0.001 mm. A gate that was inside the cap
            # can round to a hair over it; that is still the same entry.
            if any(
                p != seam and dist(p, q) > ACCESS_CAP_MM + 0.001
                for p, q in ((start, trunk[0]), (end, trunk[-1]))
            ):
                continue
            path = [start, *trunk, end]
            if not self.polygon.covers(LineString(path)):
                continue
            trunk_line = affinity.scale(
                LineString(trunk), yfact=1 / sqrt(2), origin=(0, 0)
            )
            if trunk_line.distance(self.plane.boundary) < self.limit:
                continue
            return [p for i, p in enumerate(path) if not i or p != path[i - 1]]
        return None
