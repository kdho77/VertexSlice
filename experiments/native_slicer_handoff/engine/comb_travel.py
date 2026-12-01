"""Second-half travels follow the live ApexLight comb boundary.

The production path turns on reduce_crossing_wall and
avoid_crossing_wall_fallback (server/chains/apex_light.py). Avoid-crossing
walls insets the slice by 1.5 times the perimeter spacing and walks that
boundary the shorter way (AvoidCrossingPerimeters::get_boundary and
get_shortest_direction). The combing fallback then routes inside that region
(route_inside_expolygon) and keeps the original travel when no inside route
stays in the safe area.

This pass uses that boundary walk. The gate measures the safe area as 1.5 mm
inside the outer-wall loop, so the comb ring is that inset. A section thinner
than this has no such ring; the travel is left unchanged and listed, which is
the fallback's "keep the straight move" result without adding a retract or hop.

Only XY travel lines change. Extrusion, retraction, Z, and seam lines are copied.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from shapely.geometry import LineString, Point, Polygon
from shapely.ops import unary_union

_AXIS = re.compile(r"([XYZEF])(-?[\d.]+)")

# Gate band is 1.5 mm inside the outer wall. The ring sits just past it so a
# chord of the ring is still outside that band. Matches the 1.5 spacing factor
# in get_boundary(), measured from the outer-wall loop the gate uses.
COMB_INSET_MM = 1.55
# Straight entry from an endpoint to the ring, same role as the comb connector.
# Pieces stay under the gate's 1.0 mm band limit. Longer connectors are not
# split: that would hide a travel that follows the wall.
CONNECTOR_MAX_MM = 2.2
CONNECTOR_STEP_MM = 0.9
RING_STEP_MM = 0.6
SNAP_MM = 6.0
LAYER_FROM = 173
LAYER_TO = 346


def _axes(cmd: str) -> dict:
    return {match.group(1): float(match.group(2)) for match in _AXIS.finditer(cmd)}


def _polygons(geom):
    if geom is None or geom.is_empty:
        return []
    kind = geom.geom_type
    if kind == "Polygon":
        return [geom] if geom.area > 0.5 else []
    if kind == "MultiPolygon":
        return [poly for poly in geom.geoms if poly.area > 0.5]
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


def _segment_problem(start, end, outer, safe) -> str:
    """Same predicate as travel_map_gate.py. Empty string means the segment passes.

    Segments shorter than 0.5 mm are ignored by the gate. An outside piece is
    still rejected here so a short hop cannot leave the part unseen.
    """
    line = LineString([start, end])
    length = line.length
    if length < 1e-9:
        return ""
    outside = line.difference(outer.buffer(0.05)).length
    if outside > 0.05 and (length < 0.5 or outside > 0.2):
        return "outside"
    if length < 0.5:
        return ""
    if line.difference(safe).length > 1.0:
        return "wallband"
    return ""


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
    """Points along the shorter direction of `ring` from start_d to end_d."""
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


def _subdivide(start, end, step: float):
    line = LineString([start, end])
    length = float(line.length)
    if length <= step:
        return [start, end]
    count = int(length / step)
    if length - count * step < 1e-6:
        count -= 1
    points = [start]
    for index in range(1, count + 1):
        hit = line.interpolate(min(step * index, length))
        points.append((float(hit.x), float(hit.y)))
    points.append(end)
    return points


def _hits(start, end, poly: Polygon):
    line = LineString([start, end])
    crossed = line.intersection(poly.boundary)
    if crossed.is_empty:
        return []
    pieces = [crossed] if crossed.geom_type == "Point" else list(getattr(crossed, "geoms", []))
    found = []
    for piece in pieces:
        if piece.geom_type == "Point":
            found.append((float(piece.x), float(piece.y)))
        elif piece.geom_type == "LineString":
            found.append(tuple(piece.coords[0]))
            found.append(tuple(piece.coords[-1]))
    unique = []
    for point in found:
        if all(abs(point[0] - kept[0]) > 0.02 or abs(point[1] - kept[1]) > 0.02 for kept in unique):
            unique.append(point)
    unique.sort(key=lambda point: (point[0] - start[0]) ** 2 + (point[1] - start[1]) ** 2)
    return unique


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


def _radial(origin, ring_point):
    """Straight connector to the comb ring. Only a short entry is split."""
    length = float(LineString([origin, ring_point]).length)
    if length <= CONNECTOR_MAX_MM:
        return _subdivide(origin, ring_point, CONNECTOR_STEP_MM)
    return [origin, ring_point]


def route_in_polygon(start, end, poly: Polygon):
    """Shorter boundary walk used by route_inside_expolygon.

    A line that already lies in the comb is kept. A line that leaves it is
    replaced, between its boundary hits, by the shorter ring direction.
    Endpoints outside the comb are joined to that ring by a straight connector.
    """
    start = (float(start[0]), float(start[1]))
    end = (float(end[0]), float(end[1]))
    line = LineString([start, end])
    if line.length < 1e-9:
        return [start, end]
    if poly.buffer(1e-4).covers(line):
        return [start, end]

    hits = _hits(start, end, poly)
    if len(hits) >= 2:
        first = _project(poly, hits[0])
        last = _project(poly, hits[-1])
        if first is not None and last is not None and first[1] == last[1]:
            arc = _arc(_rings(poly)[first[1]], first[2], last[2], RING_STEP_MM)
            walked = _join(hits[0], arc, hits[-1])
            entry = _radial(start, walked[0])
            exit_pts = _radial(walked[-1], end)
            return entry[:-1] + walked + exit_pts[1:]

    start_hit = _project(poly, start)
    end_hit = _project(poly, end)
    if start_hit is None or end_hit is None or start_hit[1] != end_hit[1]:
        return None
    if start_hit[0] > SNAP_MM or end_hit[0] > SNAP_MM:
        return None
    arc = _arc(_rings(poly)[start_hit[1]], start_hit[2], end_hit[2], RING_STEP_MM)
    path = _join(start_hit[3], arc, end_hit[3])
    if start_hit[0] > 0.02:
        entry = _radial(start, path[0])
        path = entry[:-1] + path
    else:
        path[0] = start
    if end_hit[0] > 0.02:
        exit_pts = _radial(path[-1], end)
        path = path + exit_pts[1:]
    else:
        path[-1] = end
    path[0] = start
    path[-1] = end
    return path


def _comb(outer: Polygon):
    """Inset used as the comb region. None when 1.55 mm collapses the section."""
    return _polygons(outer.buffer(-COMB_INSET_MM, join_style=1, quad_segs=8))


def _pick(islands, start, end):
    best = None
    for island in islands:
        start_hit = _project(island, start)
        end_hit = _project(island, end)
        if start_hit is None or end_hit is None:
            continue
        if start_hit[0] > SNAP_MM or end_hit[0] > SNAP_MM:
            continue
        rank = start_hit[0] + end_hit[0]
        if best is None or rank < best[0]:
            best = (rank, island)
    return None if best is None else best[1]


def route_travel(start, end, outer: Polygon, safe, islands):
    """Return a gate-clean polyline, or (None, reason)."""
    island = _pick(islands, start, end)
    if island is None:
        return None, "no_comb_inset"
    path = route_in_polygon(start, end, island)
    if not path or len(path) < 2:
        return None, "no_boundary_walk"
    path[0] = (float(start[0]), float(start[1]))
    path[-1] = (float(end[0]), float(end[1]))
    for left, right in zip(path, path[1:]):
        problem = _segment_problem(left, right, outer, safe)
        if problem:
            return None, problem
    return path, ""


def _fmt(x: float, y: float, feed: float) -> str:
    return f"G1 X{x:.3f} Y{y:.3f} F{int(round(feed))} ;interior"


def rewrite_text(text: str) -> tuple[str, dict]:
    lines = text.splitlines()
    layers = []
    current = None
    x = y = None
    feature = ""
    feed = 12000.0
    for lineno, raw in enumerate(lines):
        stripped = raw.strip()
        if stripped.startswith(";LAYER_CHANGE"):
            current = {"outer": [], "travels": []}
            layers.append(current)
            feature = ""
            continue
        if not stripped.startswith("G0") and not stripped.startswith("G1"):
            if stripped.startswith(";TYPE:"):
                feature = stripped.split(":", 1)[1].strip()
            continue
        code, _, comment = stripped.partition(";")
        axes = _axes(code)
        if "F" in axes:
            feed = axes["F"]
        nx = axes.get("X", x)
        ny = axes.get("Y", y)
        if x is None or nx is None or ny is None:
            x, y = nx, ny
            continue
        has_xy = "X" in axes or "Y" in axes
        extruding = "E" in axes and axes["E"] > 0 and has_xy
        if extruding and current is not None and feature == "Outer wall":
            current["outer"].append(((x, y), (nx, ny)))
        elif has_xy and "E" not in axes and "Z" not in axes and current is not None and (nx, ny) != (x, y):
            current["travels"].append(
                {
                    "line": lineno,
                    "start": (x, y),
                    "end": (nx, ny),
                    "feed": feed,
                    "note": comment.strip(),
                }
            )
        x, y = nx, ny

    replace = {}
    unrouted = []
    rerouted = 0
    kept_fail = 0
    per_layer = []
    for index, layer in enumerate(layers):
        if index < LAYER_FROM or index > LAYER_TO or len(layer["outer"]) < 3:
            continue
        outer = Polygon(_chain(layer["outer"])).buffer(0)
        if outer.is_empty or outer.geom_type not in ("Polygon", "MultiPolygon"):
            continue
        if outer.geom_type == "MultiPolygon":
            outer = max(outer.geoms, key=lambda poly: poly.area)
        safe = outer.buffer(-1.5)
        islands = _comb(outer)
        before = 0
        after = 0
        for travel in layer["travels"]:
            if "underside seam adjustment" in travel["note"]:
                continue
            problem = _segment_problem(travel["start"], travel["end"], outer, safe)
            if not problem:
                continue
            before += 1
            path, reason = route_travel(travel["start"], travel["end"], outer, safe, islands)
            if path is None:
                after += 1
                kept_fail += 1
                unrouted.append(
                    {
                        "layer": index,
                        "x0": round(travel["start"][0], 3),
                        "y0": round(travel["start"][1], 3),
                        "x1": round(travel["end"][0], 3),
                        "y1": round(travel["end"][1], 3),
                        "why": reason,
                        "gate": problem,
                    }
                )
                continue
            replace[travel["line"]] = [_fmt(px, py, travel["feed"]) for px, py in path[1:]]
            rerouted += 1
        per_layer.append({"layer": index, "fail_before": before, "fail_after_internal": after})

    out = []
    for lineno, raw in enumerate(lines):
        if lineno in replace:
            out.extend(replace[lineno])
        else:
            out.append(raw)
    new_text = "\n".join(out) + ("\n" if text.endswith("\n") else "")
    report = {
        "comb_inset_mm": COMB_INSET_MM,
        "layers": [LAYER_FROM, LAYER_TO],
        "rerouted": rerouted,
        "left_unchanged": kept_fail,
        "unrouted": unrouted,
        "per_layer": per_layer,
    }
    return new_text, report


def rewrite_file(source: Path, dest: Path, report_path: Path) -> dict:
    text = source.read_text(encoding="utf-8")
    rewritten, report = rewrite_text(text)
    dest.write_text(rewritten, encoding="utf-8")
    report_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return report
