"""Travel post-pass: stay inside the innermost perimeter.

Orca avoid-crossing-walls, with no detour cap. The comb region is the
inside of the innermost wall, which is the inner wall when that loop
exists and the outer wall when the section has no inner wall:

- server/chains/apex_light.py:25 sets reduce_crossing_wall to "1".
- validation/apex_light.py:118-119 sets that flag and
  max_travel_detour_distance to "0".
- PrintConfig.cpp:891-896: a detour of 0 disables the cap.
- AvoidCrossingPerimeters.cpp:1220 builds the innermost wall.
  :1274 get_comb_boundary uses it, and :1299 shrinks it by half the
  inner-wall width. :398 and :665 walk the shorter way around that
  boundary. :2167 skips the cap when the value is 0.

The wall bead in this file is 1.0 mm (;WIDTH:1), so half a bead is
0.5 mm. The walk is 0.55 mm inside the centerline, just clear of the
bead. A thinner section uses the deepest inset that still connects the
two points. There is no length cap.

A travel that ends on a wall start may finish with one straight move
from inside the loop to that point. A travel that starts on a wall end
may begin with one straight move into the loop. Every other point of an
infill or gap-fill travel stays inside the loop. An endpoint that sits
outside the outer wall has no such path: the move is left unchanged and
reported. No retract and no Z hop is added.

Underside seam moves are copied unchanged. Every other line is copied.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from shapely.geometry import LineString, Point, Polygon
from shapely.ops import substring, unary_union
from shapely.prepared import prep

_AXIS = re.compile(r"([XYZEF])(-?[\d.]+)")

# Half of the 1.0 mm bead, plus 0.05 mm so the walk is not on the bead.
ORCA_INSET_MM = 0.55
BEAD_MM = 0.50
RIDE_MM = 2.0
RING_STEP_MM = 0.6
# A hit this close to a segment end is the move arriving on or leaving that point.
END_MM = 0.75
# An extrusion point farther outside the outer wall than this has no inside path.
OUTSIDE_WALL_MM = 0.30
_INSETS = (0.55, 0.40, 0.25, 0.12, 0.05)
_WALLS = ("Inner wall", "Outer wall")


def _axes(cmd: str) -> dict:
    return {match.group(1): float(match.group(2)) for match in _AXIS.finditer(cmd)}


def _polygons(geom):
    if geom is None or geom.is_empty:
        return []
    kind = geom.geom_type
    if kind == "Polygon":
        return [geom] if geom.area > 0.05 else []
    if kind == "MultiPolygon":
        return [poly for poly in geom.geoms if poly.area > 0.05]
    if kind == "GeometryCollection":
        out = []
        for piece in geom.geoms:
            out.extend(_polygons(piece))
        return out
    return []


def _chain(segments):
    points = []
    for start, end in segments:
        if not points or points[-1] != start:
            points.append(start)
        points.append(end)
    return points


def _as_polygon(segments):
    if len(segments) < 3:
        return None
    geom = Polygon(_chain(segments)).buffer(0)
    if geom.is_empty:
        return None
    if geom.geom_type == "MultiPolygon":
        geom = max(geom.geoms, key=lambda poly: poly.area)
    if geom.geom_type != "Polygon" or geom.area < 0.5:
        return None
    return geom


def _rings(poly: Polygon):
    return [poly.exterior, *list(poly.interiors)]


def _project(poly: Polygon, point):
    best = None
    target = Point(point)
    for index, ring in enumerate(_rings(poly)):
        if ring.is_empty or ring.length < 1e-6:
            continue
        distance = float(ring.project(target))
        hit = ring.interpolate(distance)
        gap = float(hit.distance(target))
        if best is None or gap < best[0]:
            best = (gap, index, distance, (float(hit.x), float(hit.y)))
    return best


def _arc(ring, start_d: float, end_d: float, step: float):
    """Points along the shorter direction. A long shorter-way is still used."""
    length = float(ring.length)
    if length < 1e-6:
        return []
    forward = (end_d - start_d) % length
    backward = (start_d - end_d) % length
    if forward <= backward:
        span = forward
        direction = 1.0
    else:
        span = backward
        direction = -1.0
    count = max(1, int(span / step))
    points = []
    for index in range(count + 1):
        dist = (start_d + direction * span * index / count) % length
        hit = ring.interpolate(dist)
        point = (float(hit.x), float(hit.y))
        if not points or abs(point[0] - points[-1][0]) > 1e-4 or abs(point[1] - points[-1][1]) > 1e-4:
            points.append(point)
    return points


def _join(start, arc, end):
    points = [start]
    for point in arc:
        if abs(point[0] - points[-1][0]) > 0.02 or abs(point[1] - points[-1][1]) > 0.02:
            points.append(point)
    if abs(end[0] - points[-1][0]) > 0.02 or abs(end[1] - points[-1][1]) > 0.02:
        points.append(end)
    else:
        points[-1] = end
    points[0] = start
    return points


# tools/belt_pp/pp_d.py:293. A heel travel stays this far inside the outer-wall centerline.
HEEL_INSET_MM = 0.5
_HEEL_RING_CACHE: dict = {}


def clear_heel_ring_cache() -> None:
    """Drop cached heel rings. A new slice must not reuse another mesh's ids."""
    _HEEL_RING_CACHE.clear()


def _heel_ring(outer: Polygon, target: float = HEEL_INSET_MM, step: float = 0.35):
    """Points 0.5 mm inside the outer edge, clamped to the middle of a thin section.

    pp_d.py:1593 keeps the offset at 0.5 mm and stops it short of the far wall.
    A tip thinner than 1 mm (pp_d.py:310) cannot hold 0.5 mm, so the point sits
    at the center of that section instead of jumping across it.
    """
    cache_key = (id(outer), float(target), float(step))
    cached = _HEEL_RING_CACHE.get(cache_key)
    if cached is not None:
        return cached
    ring = outer.exterior
    length = float(ring.length)
    if length < 1e-6:
        _HEEL_RING_CACHE[cache_key] = []
        return []
    count = max(12, int(length / step))
    points = []
    ready = prep(outer)
    for index in range(count):
        dist = length * index / count
        before = ring.interpolate((dist - 0.25) % length)
        after = ring.interpolate((dist + 0.25) % length)
        place = ring.interpolate(dist)
        tx = after.x - before.x
        ty = after.y - before.y
        norm = (tx * tx + ty * ty) ** 0.5
        if norm < 1e-9:
            continue
        nx, ny = -ty / norm, tx / norm
        probe = Point(place.x + nx * 0.04, place.y + ny * 0.04)
        if not ready.covers(probe):
            nx, ny = -nx, -ny
        lo, hi = 0.0, 6.0
        if ready.covers(Point(place.x + nx * hi, place.y + ny * hi)):
            width = hi
        else:
            for _ in range(14):
                mid = 0.5 * (lo + hi)
                if ready.covers(Point(place.x + nx * mid, place.y + ny * mid)):
                    lo = mid
                else:
                    hi = mid
            width = lo
        inset = min(target, max(0.0, width * 0.5 - 0.02))
        landed = _pull_inside(place.x, place.y, nx, ny, inset, outer, ready)
        if not points or _dist(landed, points[-1]) > 0.04:
            points.append(landed)
    _HEEL_RING_CACHE[cache_key] = points
    return points


def _pull_inside(px, py, nx, ny, inset, outer: Polygon, ready=None):
    """The offset point. A curved tip can overshoot, so that point is pulled back inside."""
    if inset <= 1e-6:
        return (px, py)
    covers = outer.covers if ready is None else ready.covers
    if covers(Point(px + nx * inset, py + ny * inset)):
        return (px + nx * inset, py + ny * inset)
    lo, hi = 0.0, inset
    for _ in range(10):
        mid = 0.5 * (lo + hi)
        if covers(Point(px + nx * mid, py + ny * mid)):
            lo = mid
        else:
            hi = mid
    return (px + nx * lo, py + ny * lo)


def _shorter_arc(ring, start, end):
    """The shorter direction around a closed ring, plus the straight end connectors."""
    if len(ring) < 2:
        return None

    def nearest(point):
        best_i = 0
        best_d = 1e18
        for index, sample in enumerate(ring):
            gap = _dist(sample, point)
            if gap < best_d:
                best_i = index
                best_d = gap
        return best_i

    i0 = nearest(start)
    i1 = nearest(end)
    count = len(ring)

    def walk(step):
        points = [ring[i0]]
        index = i0
        for _ in range(count):
            if index == i1:
                return points
            index = (index + step) % count
            points.append(ring[index])
        return points

    forward = walk(1)
    backward = walk(-1)

    def length(points):
        return sum(_dist(a, b) for a, b in zip(points, points[1:]))

    arc = forward if length(forward) <= length(backward) else backward
    path = [start]
    for point in arc:
        if _dist(point, path[-1]) > 0.02:
            path.append(point)
    if _dist(end, path[-1]) > 0.02:
        path.append(end)
    else:
        path[-1] = end
    path[0] = start
    return path


def heel_route(start, end, outer: Polygon):
    """Walk 0.5 mm inside the outer edge, the shorter way.

    This is the ApexLight heel route in tools/belt_pp/pp_d.py:2781 without
    the lift or the retract. Both ends snap to the nearest point on that
    path. An endpoint outside the outer wall keeps only that straight
    connector. Returns the path, or None when the layer has no outer wall.
    """
    start = (float(start[0]), float(start[1]))
    end = (float(end[0]), float(end[1]))
    if outer is None:
        return None
    ring = _heel_ring(outer)
    if len(ring) < 2:
        return None
    return _shorter_arc(ring, start, end)


def route_in_polygon(start, end, poly: Polygon):
    """Shorter boundary walk. No detour cap.

    A line already inside the ring is kept. An endpoint outside the ring is
    joined to the closest point on it, and the path walks the shorter arc
    between those points.
    """
    start = (float(start[0]), float(start[1]))
    end = (float(end[0]), float(end[1]))
    line = LineString([start, end])
    if line.length < 1e-9:
        return [start, end]
    if poly.buffer(1e-4).covers(line):
        return [start, end]

    start_hit = _project(poly, start)
    end_hit = _project(poly, end)
    if start_hit is None or end_hit is None or start_hit[1] != end_hit[1]:
        return None
    arc = _arc(_rings(poly)[start_hit[1]], start_hit[2], end_hit[2], RING_STEP_MM)
    path = _join(start_hit[3], arc, end_hit[3])
    return _join(start, path, end)


def _intersections(line: LineString, boundary) -> int:
    """Boundary hits that are not the travel simply arriving or leaving.

    A point hit at a segment end is the door. A run along the boundary
    counts even when the run is short.
    """
    if line.length < 1e-9:
        return 0
    hit = line.intersection(boundary)
    if hit.is_empty:
        return 0
    pieces = list(hit.geoms) if hasattr(hit, "geoms") else [hit]
    start = Point(line.coords[0])
    end = Point(line.coords[-1])
    count = 0
    for piece in pieces:
        if piece.geom_type == "LineString":
            if piece.length > 0.15:
                count += 1
        elif piece.geom_type == "Point":
            if piece.distance(start) > END_MM and piece.distance(end) > END_MM:
                count += 1
    return count


def _outside_length(line: LineString, part) -> float:
    if part is None or line.length < 1e-9:
        return 0.0
    return float(line.difference(part).length)


def _ride_length(points, wall: Polygon, band=None) -> float:
    """Length that follows the bead where a deeper interior was available.

    The middle of the path, more than 2 mm from either end, counts when it
    is within half a bead of the wall and a point further inside is beside it.
    A section with no such opening is not a ride.
    """
    if wall is None or len(points) < 2 or band is None or band.is_empty:
        return 0.0
    line = LineString(points)
    length = float(line.length)
    if length <= RIDE_MM * 2:
        return 0.0
    # The middle of the actual path, not the straight chord between those distances.
    core = substring(line, RIDE_MM, length - RIDE_MM)
    if core.is_empty:
        return 0.0
    return float(core.intersection(band).length)


class _LayerGeom:
    """Walls for one layer, with the insets cached."""

    def __init__(self, outer, inner):
        self.outer = outer
        self.inner = inner
        self.perimeter = inner if inner is not None else outer
        self._islands = {}
        self._prep = {}
        self._band = {}
        self.part = None
        self.part_prep = None
        if outer is not None:
            self.part = outer.buffer(BEAD_MM, join_style=1, quad_segs=2)
            self.part_prep = prep(self.part)
        self._loose = None

    def loose(self):
        """Perimeter grown by 0.08 mm. Built once; the acceptance test used to offset every segment."""
        if self._loose is None and self.perimeter is not None:
            self._loose = self.perimeter.buffer(0.08)
        return self._loose

    def islands(self, inset: float):
        key = round(inset, 3)
        if key not in self._islands:
            if self.perimeter is None or inset <= 0:
                self._islands[key] = [self.perimeter] if self.perimeter is not None else []
            else:
                self._islands[key] = _polygons(self.perimeter.buffer(-inset, join_style=1, quad_segs=4))
        return self._islands[key]

    def covers(self, inset: float, line: LineString) -> bool:
        key = round(inset, 3)
        if key not in self._prep:
            islands = self.islands(inset)
            if not islands:
                self._prep[key] = None
            elif len(islands) == 1:
                self._prep[key] = prep(islands[0])
            else:
                self._prep[key] = prep(unary_union(islands))
        zone = self._prep[key]
        return zone is not None and zone.covers(line)

    def band(self, wall: Polygon):
        if wall is None:
            return None
        key = id(wall)
        if key not in self._band:
            deep = wall.buffer(-(BEAD_MM + 0.05), join_style=1, quad_segs=2)
            if deep.is_empty:
                self._band[key] = None
            else:
                # 0.49 mm, so a walk at 0.55 mm is clear of the bead.
                self._band[key] = wall.boundary.buffer(BEAD_MM - 0.01).intersection(deep.buffer(0.6))
        return self._band[key]


def _dist(a, b) -> float:
    return ((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2) ** 0.5


def _rank_islands(islands, start, end):
    ranked = []
    for island in islands:
        start_hit = _project(island, start)
        end_hit = _project(island, end)
        if start_hit is None or end_hit is None or start_hit[1] != end_hit[1]:
            continue
        ranked.append((start_hit[0] + end_hit[0], island))
    ranked.sort(key=lambda item: item[0])
    return [island for _gap, island in ranked]


def _force_ends(path, start, end):
    points = [start]
    for point in path[1:-1]:
        if _dist(point, points[-1]) > 0.02:
            points.append((float(point[0]), float(point[1])))
    if _dist(points[-1], end) > 0.02:
        points.append(end)
    else:
        points[-1] = end
    points[0] = start
    return points


def _single_door(seg: LineString, boundary) -> bool:
    """True when the segment meets the boundary once, which is the entry or exit."""
    hit = seg.intersection(boundary)
    if hit.is_empty:
        return True
    pieces = list(hit.geoms) if hasattr(hit, "geoms") else [hit]
    points = 0
    for piece in pieces:
        if piece.geom_type == "LineString":
            return False
        if piece.geom_type == "Point":
            points += 1
    return points <= 1


def _stub_ok(seg: LineString, perimeter: Polygon, outer: Polygon, endpoint, loose=None) -> bool:
    """The connector may leave the loop only beside its outside endpoint.

    It has to be the straight step to the boundary, and it may meet the
    outer wall only at that endpoint.
    """
    if seg.length < 1e-9:
        return True
    # The connector is the short step onto the loop, not a run along the outside.
    gap = float(Point(endpoint).distance(perimeter))
    if float(seg.length) > gap + 0.75:
        return False
    zone = loose if loose is not None else perimeter.buffer(0.08)
    outside = seg.difference(zone)
    if not outside.is_empty:
        if outside.distance(Point(endpoint)) > 0.05:
            return False
        gap = float(Point(endpoint).distance(perimeter))
        if float(outside.length) > gap + 0.45:
            return False
    if outer is None:
        return True
    return _single_door(seg, outer.boundary)


def _acceptable(path, geom: _LayerGeom, start_wall: bool, end_wall: bool) -> bool:
    perimeter = geom.perimeter
    if perimeter is None or len(path) < 2:
        return False
    loose = geom.loose()
    if (
        not start_wall
        and not end_wall
        and not perimeter.covers(Point(path[0]))
        and not perimeter.covers(Point(path[-1]))
    ):
        # Reaching the loop, even at one shared door, counts. A chord that
        # never touches the loop does not.
        entered = any(
            perimeter.covers(Point(point)) or perimeter.distance(Point(point)) <= 0.05
            for point in path[1:-1]
        )
        if not entered:
            return False
    last = len(path) - 2
    for index in range(last + 1):
        seg = LineString([path[index], path[index + 1]])
        if seg.length < 1e-9:
            continue
        is_first = index == 0
        is_last = index == last
        # A one-segment move is the approach or the exit, not two doors.
        # Two gap-fill points that both sit outside the loop cannot be joined
        # by a chord that never enters.
        if is_first and is_last:
            start_out = not perimeter.covers(Point(path[0]))
            end_out = not perimeter.covers(Point(path[-1]))
            if start_out and end_out and not start_wall and not end_wall:
                return False
            if end_wall or not perimeter.covers(Point(path[-1])):
                if not _stub_ok(seg, perimeter, geom.outer, path[-1], loose):
                    return False
            elif start_wall or not perimeter.covers(Point(path[0])):
                if not _stub_ok(seg, perimeter, geom.outer, path[0], loose):
                    return False
            elif loose is None or not loose.covers(seg):
                return False
            continue
        start_stub = is_first and (start_wall or not perimeter.covers(Point(path[0])))
        end_stub = is_last and (end_wall or not perimeter.covers(Point(path[-1])))
        if start_stub or end_stub:
            endpoint = path[0] if start_stub else path[-1]
            door = path[1] if start_stub else path[-2]
            if not _stub_ok(seg, perimeter, geom.outer, endpoint, loose):
                return False
            if not perimeter.covers(Point(door)) and perimeter.distance(Point(door)) > 0.2:
                return False
            continue
        if loose is None or not loose.covers(seg):
            return False
        if geom.outer is not None and _intersections(seg, geom.outer.boundary):
            return False
    return True


def score_path(points, geom: _LayerGeom, start_wall: bool = False, end_wall: bool = False) -> dict:
    """Crossings, outside length, and bead ride for one travel polyline.

    A single meeting with a wall at the end of a connector is the door
    into or out of the loop, including the final move onto a wall start.
    A hit in the middle of a segment, or a run along the wall, counts.
    """
    result = {"outer_cross": 0, "inner_cross": 0, "outside_mm": 0.0, "ride_mm": 0.0}
    if geom is None or geom.outer is None or len(points) < 2:
        return result
    line = LineString(points)
    if line.length < 1e-9:
        return result
    deep_ok = geom.covers(ORCA_INSET_MM, line)
    if not deep_ok:
        last = len(points) - 2
        perimeter = geom.perimeter
        for index in range(last + 1):
            seg = LineString([points[index], points[index + 1]])
            if seg.length < 1e-9:
                continue
            start_stub = index == 0 and (
                start_wall or (perimeter is not None and not perimeter.covers(Point(points[0])))
            )
            end_stub = index == last and (
                end_wall or (perimeter is not None and not perimeter.covers(Point(points[-1])))
            )
            if geom.outer is not None and not (start_stub and _single_door(seg, geom.outer.boundary)):
                if not (end_stub and _single_door(seg, geom.outer.boundary)):
                    result["outer_cross"] += _intersections(seg, geom.outer.boundary)
            if geom.inner is not None and not (start_stub and _single_door(seg, geom.inner.boundary)):
                if not (end_stub and _single_door(seg, geom.inner.boundary)):
                    result["inner_cross"] += _intersections(seg, geom.inner.boundary)
    if geom.part is not None and not (geom.part_prep is not None and geom.part_prep.covers(line)):
        result["outside_mm"] = _outside_length(line, geom.part)
    if not deep_ok:
        ride = _ride_length(points, geom.outer, geom.band(geom.outer))
        if geom.inner is not None:
            ride = max(ride, _ride_length(points, geom.inner, geom.band(geom.inner)))
        result["ride_mm"] = ride
    return result


def _score_ok(metrics) -> bool:
    return (
        metrics["outer_cross"] == 0
        and metrics["inner_cross"] == 0
        and metrics["outside_mm"] <= 0.05
        and metrics["ride_mm"] <= RIDE_MM
    )


def _outside_reason(start, end, geom: _LayerGeom, start_wall: bool, end_wall: bool):
    """Why an endpoint has no path that stays inside the outer wall."""
    if geom.outer is None:
        return "no outer wall on this layer"
    notes = []
    for label, point, is_wall in (("start", start, start_wall), ("end", end, end_wall)):
        if is_wall:
            continue
        gap = float(Point(point).distance(geom.outer)) if not geom.outer.covers(Point(point)) else 0.0
        if gap > OUTSIDE_WALL_MM:
            notes.append(
                f"{label} ({point[0]:.3f}, {point[1]:.3f}) is {gap:.2f} mm outside the outer wall"
            )
    if not notes:
        return None
    which = "outer"
    if geom.inner is not None:
        return (
            "no inside path: "
            + "; ".join(notes)
            + ". The inner loop does not reach that point, and every move into the loop crosses the outer wall"
        ), which
    return ("no inside path: " + "; ".join(notes) + ". Every move into the loop crosses the outer wall"), which


def _push_inward(path, perimeter: Polygon, cap: float = 0.75):
    """Move a boundary walk toward the middle of the loop, up to `cap`.

    A shallow inset follows the wall. Where the section is wide enough, the
    same route can sit 0.55 mm or more off the bead. A thin neck stays at
    the clearance it actually has.
    """
    if perimeter is None or len(path) < 3:
        return path
    boundary = perimeter.boundary
    pushed = [path[0]]
    for point in path[1:-1]:
        place = Point(point)
        hit = boundary.interpolate(boundary.project(place))
        vx = point[0] - hit.x
        vy = point[1] - hit.y
        norm = (vx * vx + vy * vy) ** 0.5
        if norm < 1e-6:
            pushed.append(point)
            continue
        ux, uy = vx / norm, vy / norm
        best = point
        best_d = place.distance(boundary)
        step = 0.15
        while step <= cap + 1e-9:
            candidate = (hit.x + ux * step, hit.y + uy * step)
            landed = Point(candidate)
            if not perimeter.covers(landed):
                break
            clearance = landed.distance(boundary)
            if clearance > best_d + 0.02:
                best = candidate
                best_d = clearance
            step += 0.1
        pushed.append(best)
    pushed.append(path[-1])
    return pushed


def plan_travel(start, end, geom: _LayerGeom, start_wall: bool = False, end_wall: bool = False):
    """Route one move inside the innermost perimeter.

    Returns (path, kind) or (None, reason). kind is "clean" when the
    straight line already stays clear, "orca" on the half-bead inset, and
    "heel" on a shallower inset.
    """
    start = (float(start[0]), float(start[1]))
    end = (float(end[0]), float(end[1]))
    if geom is None or geom.perimeter is None:
        return None, "no_wall"
    outside = _outside_reason(start, end, geom, start_wall, end_wall)
    if outside is not None:
        return None, outside[0]

    straight = [start, end]
    straight_score = score_path(straight, geom, start_wall, end_wall)
    if _score_ok(straight_score) and _acceptable(straight, geom, start_wall, end_wall):
        return straight, "clean"

    door_s = _entry_door(start, geom.perimeter)
    door_e = _entry_door(end, geom.perimeter)
    for inset in _INSETS:
        islands = geom.islands(inset)
        if not islands:
            continue
        kind = "orca" if inset >= ORCA_INSET_MM - 1e-6 else "heel"
        for island in _rank_islands(islands, door_s, door_e)[:3]:
            for path in _path_choices(start, end, door_s, door_e, island):
                if not _acceptable(path, geom, start_wall, end_wall):
                    continue
                metrics = score_path(path, geom, start_wall, end_wall)
                if (
                    not _score_ok(metrics)
                    and metrics["outer_cross"] == 0
                    and metrics["inner_cross"] == 0
                    and metrics["outside_mm"] <= 0.05
                ):
                    lifted = _push_inward(path, geom.perimeter)
                    if _acceptable(lifted, geom, start_wall, end_wall):
                        lifted_score = score_path(lifted, geom, start_wall, end_wall)
                        if _score_ok(lifted_score):
                            return lifted, kind
                if _score_ok(metrics):
                    return path, kind
    return None, "no connected path inside the innermost perimeter that avoids the wall bead"


def _entry_door(point, perimeter: Polygon):
    """Nearest point on the loop. An endpoint already inside stays put."""
    if perimeter.covers(Point(point)):
        return point
    hit = _project(perimeter, point)
    return point if hit is None else hit[3]


def _path_choices(start, end, door_s, door_e, island):
    """The inset walk, and the same walk entered at the nearest loop point.

    Projecting an outside tip straight onto a deep inset can cross the
    wall band. The door is the short step onto the loop; the walk starts there.
    """
    if _dist(door_s, start) > 0.02 or _dist(door_e, end) > 0.02:
        inside = route_in_polygon(door_s, door_e, island)
        if inside and len(inside) >= 2:
            path = [start]
            for point in inside:
                if _dist(point, path[-1]) > 0.02:
                    path.append(point)
            if _dist(path[-1], end) > 0.02:
                path.append(end)
            else:
                path[-1] = end
            path[0] = start
            yield path
    direct = route_in_polygon(start, end, island)
    if direct and len(direct) >= 2:
        yield _force_ends(direct, start, end)


def _clean(metrics) -> bool:
    return _score_ok(metrics)


def measure_path(points, outer: Polygon, inner: Polygon | None = None, part=None) -> dict:
    """Score a polyline. Used by the unit tests and the per-layer table."""
    geom = _LayerGeom(outer, inner)
    if part is not None:
        geom.part = part
        geom.part_prep = prep(part)
    return score_path(points, geom)


def route_travel(start, end, outer: Polygon, part=None, inner: Polygon | None = None):
    """Inside-perimeter walk used by the unit tests.

    Returns (path, kind) or (None, reason).
    """
    geom = _LayerGeom(outer, inner)
    if part is not None:
        geom.part = part
        geom.part_prep = prep(part)
    return plan_travel(start, end, geom, False, False)


def _fmt(x: float, y: float, feed: float) -> str:
    return f"G1 X{x:.3f} Y{y:.3f} F{int(round(feed))}"


def _emit(path, feed: float, end) -> list:
    lines = []
    prev = None
    points = list(path[1:])
    if not points or _dist(points[-1], end) > 1e-6:
        points.append(end)
    points[-1] = end
    for x, y in points:
        key = (round(float(x), 3), round(float(y), 3))
        if key == prev:
            continue
        prev = key
        lines.append(_fmt(key[0], key[1], feed))
    if lines:
        # The arrival has to be the extrusion point, not a rounded waypoint.
        lines[-1] = _fmt(round(float(end[0]), 3), round(float(end[1]), 3), feed)
    return lines


def load(lines):
    """Wall loops and travel chains. Seam moves are not chains."""
    layers = []
    current = None
    chains = []
    chain = None
    x = y = None
    feature = ""
    last_extrude = ""
    layer_index = -1

    def close():
        nonlocal chain
        if chain is not None and len(chain["pts"]) >= 2:
            chains.append(chain)
        chain = None

    for lineno, raw in enumerate(lines):
        stripped = raw.strip()
        if stripped.startswith(";LAYER_CHANGE"):
            close()
            layer_index += 1
            current = {"outer": [], "inner": [], "index": layer_index}
            layers.append(current)
            feature = ""
            continue
        if stripped.startswith(";TYPE:"):
            feature = stripped.split(":", 1)[1].strip()
            continue
        if not stripped.startswith("G0") and not stripped.startswith("G1"):
            continue
        code, _, comment = stripped.partition(";")
        axes = _axes(code)
        nx = axes.get("X", x)
        ny = axes.get("Y", y)
        if x is None or nx is None or ny is None:
            x, y = nx, ny
            continue
        has_xy = "X" in axes or "Y" in axes
        extruding = "E" in axes and axes["E"] > 0 and has_xy
        note = comment.strip()
        if extruding and current is not None:
            close()
            if chains and chains[-1]["layer"] == layer_index and chains[-1]["next"] is None:
                chains[-1]["next"] = feature
            if feature == "Outer wall":
                current["outer"].append(((x, y), (nx, ny)))
            elif feature == "Inner wall":
                current["inner"].append(((x, y), (nx, ny)))
            last_extrude = feature
        elif has_xy and "E" not in axes and "Z" not in axes and (nx, ny) != (x, y):
            if "underside seam adjustment" in note:
                close()
            elif current is None:
                pass
            elif (
                chain is not None
                and chain["layer"] == layer_index
                and _dist(chain["pts"][-1], (x, y)) <= 1e-3
            ):
                chain["pts"].append((nx, ny))
                chain["lines"].append(lineno)
            else:
                close()
                chain = {
                    "layer": layer_index,
                    "pts": [(x, y), (nx, ny)],
                    "lines": [lineno],
                    "feed": axes.get("F", 12000.0),
                    "prev": last_extrude,
                    "next": None,
                }
        else:
            close()
        x, y = nx, ny
    close()
    for item in chains:
        item["start_wall"] = item["prev"] in _WALLS
        item["end_wall"] = item["next"] in _WALLS
    return layers, chains


def _layer_geom(layer) -> _LayerGeom:
    return _LayerGeom(_as_polygon(layer["outer"]), _as_polygon(layer["inner"]))


def _which_wall(chain, geom: _LayerGeom, reason: str) -> str:
    if reason.startswith("no inside path") or "outer wall" in reason:
        return "outer"
    start = chain["pts"][0]
    end = chain["pts"][-1]
    if geom.inner is not None:
        start_out = not geom.inner.covers(Point(start))
        end_out = not geom.inner.covers(Point(end))
        if start_out or end_out:
            return "inner"
    return "inner" if geom.inner is not None else "outer"


def rewrite_text(text: str) -> tuple[str, dict]:
    lines = text.splitlines()
    layers, chains = load(lines)
    geoms = {}
    replace = {}
    unrouted = []
    rerouted = 0
    kept = 0
    for chain in chains:
        index = chain["layer"]
        if index not in geoms:
            if 0 <= index < len(layers):
                geoms[index] = _layer_geom(layers[index])
            else:
                geoms[index] = _LayerGeom(None, None)
        geom = geoms[index]
        original = score_path(chain["pts"], geom, chain["start_wall"], chain["end_wall"])
        chain["before"] = original
        if geom.perimeter is None:
            unrouted.append(_unrouted(chain, "no wall loop on this layer", "outer", original))
            chain["after"] = original
            continue
        if _score_ok(original) and _acceptable(chain["pts"], geom, chain["start_wall"], chain["end_wall"]):
            kept += 1
            chain["after"] = original
            chain["path"] = chain["pts"]
            continue
        path, kind = plan_travel(
            chain["pts"][0], chain["pts"][-1], geom, chain["start_wall"], chain["end_wall"]
        )
        if path is None:
            which = _which_wall(chain, geom, kind)
            unrouted.append(_unrouted(chain, kind, which, original))
            chain["after"] = original
            continue
        emitted = _emit(path, chain["feed"], chain["pts"][-1])
        if not emitted:
            unrouted.append(_unrouted(chain, "empty path", _which_wall(chain, geom, ""), original))
            chain["after"] = original
            continue
        replace[chain["lines"][0]] = emitted
        for extra in chain["lines"][1:]:
            replace[extra] = []
        chain["path"] = path
        chain["after"] = score_path(path, geom, chain["start_wall"], chain["end_wall"])
        chain["kind"] = kind
        rerouted += 1

    out = []
    for lineno, raw in enumerate(lines):
        if lineno in replace:
            out.extend(replace[lineno])
        else:
            out.append(raw)
    new_text = "\n".join(out) + ("\n" if text.endswith("\n") else "")
    per_layer = _per_layer(chains)
    report = {
        "method": "innermost perimeter, shorter way, no detour cap",
        "orca_inset_mm": ORCA_INSET_MM,
        "rerouted": rerouted,
        "kept": kept,
        "unrouted_count": len(unrouted),
        "unrouted": unrouted,
        "per_layer": per_layer,
    }
    return new_text, report


def _unrouted(chain, why: str, which: str, metrics: dict) -> dict:
    start = chain["pts"][0]
    end = chain["pts"][-1]
    return {
        "layer": chain["layer"],
        "x0": round(start[0], 3),
        "y0": round(start[1], 3),
        "x1": round(end[0], 3),
        "y1": round(end[1], 3),
        "from": chain["prev"] or "",
        "to": chain["next"] or "",
        "which_wall": which,
        "why": why,
        "outer_cross": metrics["outer_cross"],
        "inner_cross": metrics["inner_cross"],
        "outside_mm": round(metrics["outside_mm"], 3),
        "ride_mm": round(metrics["ride_mm"], 3),
    }


def _blank():
    return {"outer_cross": 0, "inner_cross": 0, "outside_mm": 0.0, "ride_travels": 0}


def _add(bucket, metrics):
    bucket["outer_cross"] += metrics["outer_cross"]
    bucket["inner_cross"] += metrics["inner_cross"]
    bucket["outside_mm"] += metrics["outside_mm"]
    if metrics["ride_mm"] > RIDE_MM:
        bucket["ride_travels"] += 1


def _per_layer(chains):
    rows = {}
    for chain in chains:
        row = rows.setdefault(chain["layer"], {"layer": chain["layer"], "before": _blank(), "after": _blank()})
        _add(row["before"], chain["before"])
        _add(row["after"], chain.get("after", chain["before"]))
    out = []
    for index in sorted(rows):
        row = rows[index]
        for side in ("before", "after"):
            row[side]["outside_mm"] = round(row[side]["outside_mm"], 3)
        out.append(row)
    return out


def rewrite_listed(text: str, targets) -> tuple[str, dict]:
    """Replace only the listed travels with the heel-route walk.

    Every other line, including every other travel, is copied unchanged.
    """
    lines = text.splitlines()
    layers, chains = load(lines)
    wanted = {
        (item["layer"], round(item["x0"], 3), round(item["y0"], 3), round(item["x1"], 3), round(item["y1"], 3))
        for item in targets
    }
    geoms = {}
    replace = {}
    routed = []
    missed = []
    for chain in chains:
        start = chain["pts"][0]
        end = chain["pts"][-1]
        key = (chain["layer"], round(start[0], 3), round(start[1], 3), round(end[0], 3), round(end[1], 3))
        if key not in wanted:
            continue
        wanted.remove(key)
        index = chain["layer"]
        if index not in geoms:
            geoms[index] = _layer_geom(layers[index]) if 0 <= index < len(layers) else _LayerGeom(None, None)
        geom = geoms[index]
        path = heel_route(start, end, geom.outer)
        if path is None:
            missed.append({"layer": index, "x0": key[1], "y0": key[2], "x1": key[3], "y1": key[4]})
            continue
        emitted = _emit(path, chain["feed"], end)
        replace[chain["lines"][0]] = emitted
        for extra in chain["lines"][1:]:
            replace[extra] = []
        routed.append(
            {
                "layer": index,
                "x0": key[1],
                "y0": key[2],
                "x1": key[3],
                "y1": key[4],
                "from": chain["prev"] or "",
                "to": chain["next"] or "",
                "inset_mm": HEEL_INSET_MM,
                "points": len(emitted),
                "lines": list(chain["lines"]),
            }
        )
    out = []
    for lineno, raw in enumerate(lines):
        if lineno in replace:
            out.extend(replace[lineno])
        else:
            out.append(raw)
    new_text = "\n".join(out) + ("\n" if text.endswith("\n") else "")
    report = {
        "method": "heel route, 0.5 mm inside the outer edge, shorter way",
        "heel_inset_mm": HEEL_INSET_MM,
        "routed_count": len(routed),
        "routed": routed,
        "missed": missed,
        "unmatched": [{"layer": key[0], "x0": key[1], "y0": key[2], "x1": key[3], "y1": key[4]} for key in sorted(wanted)],
    }
    return new_text, report


def rewrite_file(source: Path, dest: Path, report_path: Path) -> dict:
    text = source.read_text(encoding="utf-8")
    rewritten, report = rewrite_text(text)
    dest.write_text(rewritten, encoding="utf-8")
    report_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return report
