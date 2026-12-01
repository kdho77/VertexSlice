"""Travel post-pass copied from the live ApexLight path.

Orca avoid-crossing-walls is on, with an unlimited detour:

- server/chains/apex_light.py:25 sets reduce_crossing_wall to "1".
- validation/apex_light.py:118-119 sets the same flag and
  max_travel_detour_distance to "0" (PrintConfig.cpp:891-896: zero disables
  the detour cap).
- AvoidCrossingPerimeters.cpp:1139 insets the slice by 1.5 * perimeter
  spacing. :398 and :665 walk the shorter way around that boundary.
  :2167 skips the detour cap when the value is 0, so the walk is kept
  however long it is.

The wall bead in this file is 1.0 mm (;WIDTH:1). Half of that is 0.5 mm, so
1.5 * spacing measured from the slice outline is about 0.85 mm inside the
outer-wall centerline. The walk uses that ring.

Thin heel layers are the post-process heel route (tools/belt_pp/pp_d.py
collapse_seam_travels, _HEEL_ACCEPT_INSET 0.5 at line 293, the 0.5 mm inset
walk in _hg_wall_approach at line 2781). A section thinner than that keeps
the deepest inset that still exists, which is the centerline, and stays in
the part. The live emitter also retracts and lifts. This pass does not: a
retract or a Z move would change a line that has to stay byte-identical.
The walk is tagged ;heel route and the last leg ;heel route seam.

A travel is rewritten only when it crosses the outer wall, leaves the part,
or rides the bead for more than 2 mm. Every other line is copied.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from shapely.geometry import LineString, Point, Polygon
from shapely.ops import unary_union

_AXIS = re.compile(r"([XYZEF])(-?[\d.]+)")

# 1.5 * perimeter spacing inside the slice, expressed from the outer-wall
# centerline. Width is 1.0 mm, so the slice is 0.5 mm outside that line.
ORCA_INSET_MM = 0.85
# Heel route: stay at least this far inside the outer-wall centerline.
HEEL_INSET_MM = 0.50
# Half the 1.0 mm bead. Closer than this, for more than RIDE_MM, is a ride.
BEAD_MM = 0.50
RIDE_MM = 2.0
RING_STEP_MM = 0.6
# An intersection this close to a travel end is the move arriving on the wall
# from a gap-fill point just past the bead, not a crossing through the wall.
END_MM = 0.75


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
    """Points along the shorter direction. Unlimited detour: the long way is used when it is shorter, and a long shorter-way is still used."""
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


def route_in_polygon(start, end, poly: Polygon):
    """Shorter boundary walk. No detour cap.

    A line already inside the ring is kept. An endpoint outside the ring is
    joined to the closest point on it (the heel/comb snap), and the path
    walks the shorter arc between those points. The straight chord's first
    boundary hit is not used: on a thin edge that hit can sit far along the
    wall, and the chord then rides the bead.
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
    """Boundary hits that are not the travel simply arriving or leaving."""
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
            if piece.length > END_MM:
                count += 1
        elif piece.geom_type == "Point":
            if piece.distance(start) > END_MM and piece.distance(end) > END_MM:
                count += 1
    return count


def _part_of(outer: Polygon, beads=()):
    """Outer wall plus its bead, extended by any extrusion that sticks past it.

    Gap fill on a thin heel sits just past the wall loop. That bead is part
    of the layer. The open interior inside the wall is already included, so
    a travel through infill is not outside.
    """
    part = outer.buffer(BEAD_MM, join_style=1, quad_segs=2)
    extra = [bead for bead in beads if not part.covers(bead)]
    if extra:
        part = unary_union([part, *extra])
    return part


def _outside_length(line: LineString, part) -> float:
    return float(line.difference(part.buffer(0.02)).length)


def _ride_length(points, outer: Polygon) -> float:
    """Length that follows the bead where a deeper interior was available.

    The middle  of the path, more than 2 mm from either end, counts when it
    is within half a bead of the outer wall and within 0.6 mm of a point
    that is 0.55 mm inside. A thin heel with no such opening is not a ride.
    """
    if len(points) < 2:
        return 0.0
    line = LineString(points)
    length = float(line.length)
    if length <= RIDE_MM * 2:
        return 0.0
    deep = outer.buffer(-(BEAD_MM + 0.05), join_style=1, quad_segs=4)
    if deep.is_empty:
        return 0.0
    core = LineString([line.interpolate(RIDE_MM), line.interpolate(length - RIDE_MM)])
    band = outer.boundary.buffer(BEAD_MM).intersection(deep.buffer(0.6))
    if band.is_empty:
        return 0.0
    return float(core.intersection(band).length)


def measure_path(points, outer: Polygon, inner: Polygon | None = None, part=None) -> dict:
    """Score the whole polyline. A vertex on the wall still counts."""
    line = LineString(points) if len(points) >= 2 else LineString()
    region = outer if part is None else part
    return {
        "outer_cross": _intersections(line, outer.boundary) if line.length else 0,
        "inner_cross": _intersections(line, inner.boundary) if inner is not None and line.length else 0,
        "outside_mm": _outside_length(line, region) if line.length else 0.0,
        "ride_mm": _ride_length(points, outer),
    }


def _clean(metrics) -> bool:
    return metrics["outer_cross"] == 0 and metrics["outside_mm"] <= 0.05 and metrics["ride_mm"] <= RIDE_MM


def _better(new, old) -> bool:
    """Improve crossings, outside length, or riding without making another worse."""
    if new["outer_cross"] > old["outer_cross"]:
        return False
    if new["outside_mm"] > old["outside_mm"] + 0.05:
        return False
    if new["ride_mm"] > old["ride_mm"] + 0.05:
        return False
    return (new["outer_cross"], round(new["outside_mm"], 3), round(new["ride_mm"], 3)) < (
        old["outer_cross"],
        round(old["outside_mm"], 3),
        round(old["ride_mm"], 3),
    )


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


def _on_boundary(point, outer: Polygon):
    ring = outer.exterior
    hit = ring.interpolate(ring.project(Point(point)))
    return (float(hit.x), float(hit.y))


def _snap_outside(path, outer: Polygon):
    """A point just past the wall enters at the nearest boundary point.

    The crossing is then that arrival, next to the endpoint, rather than a
    chord that meets the wall further along.
    """
    if len(path) < 2:
        return path
    points = list(path)
    if not outer.covers(Point(points[0])):
        door = _on_boundary(points[0], outer)
        if abs(door[0] - points[1][0]) > 0.05 or abs(door[1] - points[1][1]) > 0.05:
            points.insert(1, door)
    if not outer.covers(Point(points[-1])):
        door = _on_boundary(points[-1], outer)
        if abs(door[0] - points[-2][0]) > 0.05 or abs(door[1] - points[-2][1]) > 0.05:
            points.insert(-1, door)
    return points


def route_travel(start, end, outer: Polygon, part=None):
    """Unlimited-detour boundary walk, then the heel inset, then the centerline.

    Returns (path, kind) or (None, reason). kind is "orca" for the 0.85 mm
    ring and "heel" for a shallower ring.
    """
    start = (float(start[0]), float(start[1]))
    end = (float(end[0]), float(end[1]))
    original = measure_path([start, end], outer, part=part)
    if _clean(original):
        return [start, end], "clean"

    best = None
    for inset in (ORCA_INSET_MM, HEEL_INSET_MM, 0.40, 0.28, 0.16, 0.08):
        islands = _polygons(outer.buffer(-inset, join_style=1, quad_segs=8))
        kind = "orca" if inset >= ORCA_INSET_MM - 1e-6 else "heel"
        for island in _rank_islands(islands, start, end)[:3]:
            path = route_in_polygon(start, end, island)
            if not path or len(path) < 2:
                continue
            path[0] = start
            path[-1] = end
            path = _snap_outside(path, outer)
            metrics = measure_path(path, outer, part=part)
            if not _better(metrics, original):
                continue
            if best is None or _better(metrics, best[0]):
                best = (metrics, path, kind)
            if _clean(metrics):
                return path, kind
    if best is None:
        return None, "no_route"
    return best[1], best[2]


def _fmt(x: float, y: float, feed: float, comment: str) -> str:
    line = f"G1 X{x:.3f} Y{y:.3f} F{int(round(feed))}"
    if comment:
        line += " ;" + comment
    return line


def _parse(lines):
    layers = []
    current = None
    x = y = None
    feature = ""
    feed = 12000.0
    width = 0.5
    for lineno, raw in enumerate(lines):
        stripped = raw.strip()
        if stripped.startswith(";LAYER_CHANGE"):
            current = {"outer": [], "inner": [], "beads": [], "travels": []}
            layers.append(current)
            feature = ""
            continue
        if not stripped.startswith("G0") and not stripped.startswith("G1"):
            if stripped.startswith(";TYPE:"):
                feature = stripped.split(":", 1)[1].strip()
            elif stripped.startswith(";WIDTH:"):
                try:
                    width = float(stripped.split(":", 1)[1])
                except ValueError:
                    pass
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
        if extruding and current is not None:
            current["beads"].append(LineString([(x, y), (nx, ny)]).buffer(max(width, 0.2) / 2.0, cap_style=1))
            if feature == "Outer wall":
                current["outer"].append(((x, y), (nx, ny)))
            elif feature == "Inner wall":
                current["inner"].append(((x, y), (nx, ny)))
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
    return layers


def _layer_metrics(layer, outer, inner, part) -> dict:
    totals = {"outer_cross": 0, "inner_cross": 0, "outside_mm": 0.0, "ride_travels": 0}
    for travel in layer["travels"]:
        if "underside seam adjustment" in travel["note"]:
            continue
        metrics = measure_path([travel["start"], travel["end"]], outer, inner, part)
        totals["outer_cross"] += metrics["outer_cross"]
        totals["inner_cross"] += metrics["inner_cross"]
        totals["outside_mm"] += metrics["outside_mm"]
        if metrics["ride_mm"] > RIDE_MM:
            totals["ride_travels"] += 1
    totals["outside_mm"] = round(totals["outside_mm"], 3)
    return totals


def rewrite_text(text: str) -> tuple[str, dict]:
    lines = text.splitlines()
    layers = _parse(lines)
    replace = {}
    unrouted = []
    rerouted = 0
    per_layer = []
    for index, layer in enumerate(layers):
        outer = _as_polygon(layer["outer"])
        if outer is None:
            continue
        inner = _as_polygon(layer["inner"])
        part = _part_of(outer, layer["beads"])
        before = _layer_metrics(layer, outer, inner, part)
        changed = False
        for travel in layer["travels"]:
            if "underside seam adjustment" in travel["note"]:
                continue
            original = measure_path([travel["start"], travel["end"]], outer, part=part)
            if _clean(original):
                continue
            path, kind = route_travel(travel["start"], travel["end"], outer, part)
            if path is None:
                unrouted.append(
                    {
                        "layer": index,
                        "x0": round(travel["start"][0], 3),
                        "y0": round(travel["start"][1], 3),
                        "x1": round(travel["end"][0], 3),
                        "y1": round(travel["end"][1], 3),
                        "why": kind,
                        "outer_cross": original["outer_cross"],
                        "outside_mm": round(original["outside_mm"], 3),
                        "ride_mm": round(original["ride_mm"], 3),
                    }
                )
                continue
            comment = "heel route" if kind == "heel" else ""
            emitted = []
            for point_index, (px, py) in enumerate(path[1:]):
                this = comment
                if kind == "heel" and point_index == len(path) - 2:
                    this = "heel route seam"
                emitted.append(_fmt(px, py, travel["feed"], this))
            replace[travel["line"]] = emitted
            rerouted += 1
            changed = True
            travel["end_path"] = path
        after = before
        if changed:
            # Recompute from the travels, using the replacement path when present.
            after = {"outer_cross": 0, "inner_cross": 0, "outside_mm": 0.0, "ride_travels": 0}
            for travel in layer["travels"]:
                if "underside seam adjustment" in travel["note"]:
                    continue
                points = travel.get("end_path") or [travel["start"], travel["end"]]
                metrics = measure_path(points, outer, inner, part)
                after["outer_cross"] += metrics["outer_cross"]
                after["inner_cross"] += metrics["inner_cross"]
                after["outside_mm"] += metrics["outside_mm"]
                if metrics["ride_mm"] > RIDE_MM:
                    after["ride_travels"] += 1
            after["outside_mm"] = round(after["outside_mm"], 3)
        if any(before[key] for key in ("outer_cross", "inner_cross", "outside_mm", "ride_travels")) or changed:
            per_layer.append({"layer": index, "before": before, "after": after})

    out = []
    for lineno, raw in enumerate(lines):
        if lineno in replace:
            out.extend(replace[lineno])
        else:
            out.append(raw)
    new_text = "\n".join(out) + ("\n" if text.endswith("\n") else "")
    report = {
        "method": "reduce_crossing_wall detour 0 + heel route inset 0.5",
        "orca_inset_mm": ORCA_INSET_MM,
        "heel_inset_mm": HEEL_INSET_MM,
        "rerouted": rerouted,
        "left_unchanged": len(unrouted),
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
