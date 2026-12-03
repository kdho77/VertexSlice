"""STL to ApexCore G-code for an arbitrary orthotic section.

The Phase 1 planner only fills an axis-aligned rectangle and rejects a second
loop. A patient insole is a curved section, and a name or a leader is another
loop. This module keeps the engine's belt map, bead area, gyroid field, comb,
and heel route, and uses shapely for the offset and the clip.

No Orca slice and no later rewrite. Validation runs before the text is
returned. A failure raises and nothing is written by the caller.
"""

from __future__ import annotations

import math
import struct
import sys
import tempfile
from pathlib import Path

import numpy as np
from shapely.geometry import LineString, Point, Polygon
from shapely.ops import unary_union
from shapely.prepared import prep

from constants import (
    GYROID_K,
    H,
    OVERLAP,
    SPARSE_WALL_W,
    SQRT2,
    TEMP_C,
    feed,
    plane_z,
)
from extrusion import extrusion_length
from gyroid import gyroid_chains
from meshio import read_stl

ENGINE = Path(__file__).resolve().parent
REPO = ENGINE.parents[2]

# Approved t3038 retract. Not a new value.
RETRACT_MM = 1.5
RETRACT_F = 1800
TRAVEL_LIMIT_MM = 2.0
MIN_LAYER_S = 4.0
# Production ApexCore profile feeds (mm/s). The ramp planner keeps its own.
# travel 212, outer wall 26, inner wall 42, sparse/solid infill 26, first layer 10.
PROD_TRAVEL = 212.0
PROD_OUTER = 26.0
PROD_INNER = 42.0
PROD_INFILL = 26.0
PROD_FIRST = 10.0
# Process profile: 3 bottom shells, no top shells, gyroid at 26%.
BOTTOM_SHELL_LAYERS = 3
TOP_SHELL_LAYERS = 0
# Period scale for the approved 26% gyroid. Not retuned: the reference print
# uses this spacing. Other presets are the scale whose volumetric fraction on
# the same filled rectangle is (percent/26) times the 26% fraction.
GYROID_DENSITY_SCALE = 2.12
DENSITY_SCALE = {
    14: 3.664,
    20: 3.144,
    26: GYROID_DENSITY_SCALE,
    32: 2.018,
    38: 1.523,
}
MIN_AREA = 0.5
# An open chain longer than this is missing wall, not a coincident vertex.
OPEN_CHAIN_MAX_MM = 1.0
# Bead overlap the rectangle planner locks to the wall. Below this the shell
# does not meet the infill, which is the PR #58 failure.
BOND_MIN_MM = 0.15


class NativeValidationError(RuntimeError):
    def __init__(self, report):
        self.report = report
        failed = [item["check"] for item in report["checks"] if not item["ok"]]
        super().__init__("native ApexCore validation failed: " + ", ".join(failed))


class NativeUnsupported(RuntimeError):
    """The native path will not invent a toolpath for this input."""


def scale_for_percent(percent: int) -> float:
    if int(percent) not in DENSITY_SCALE:
        allowed = ", ".join(f"{item}%" for item in sorted(DENSITY_SCALE))
        raise NativeUnsupported(f"unsupported density {percent}% (native presets are {allowed})")
    return DENSITY_SCALE[int(percent)]


def _segments(tris: np.ndarray, c: float, eps: float = 1e-7):
    if len(tris) == 0:
        return []
    f = tris[:, :, 1] + tris[:, :, 2] - c
    p0 = tris
    p1 = np.roll(tris, -1, axis=1)
    f0 = f
    f1 = np.roll(f, -1, axis=1)
    both = (np.abs(f0) <= eps) & (np.abs(f1) <= eps)
    cross = ((f0 * f1 < 0) | (np.abs(f0) <= eps) | (np.abs(f1) <= eps)) & ~both
    denom = f0 - f1
    t = np.divide(f0, denom, out=np.zeros_like(f0), where=np.abs(denom) > 1e-15)
    np.clip(t, 0.0, 1.0, out=t)
    hit = p0 + t[:, :, None] * (p1 - p0)
    segments = []
    for i in range(len(tris)):
        pts = hit[i, cross[i]]
        if len(pts) < 2:
            continue
        kept = [pts[0]]
        for p in pts[1:]:
            if min(np.linalg.norm(p - q) for q in kept) > 1e-6:
                kept.append(p)
        if len(kept) >= 2:
            segments.append((kept[0], kept[1]))
    return segments


def _stitch(segments, tol=1e-5):
    """Closed loops. Open chains are returned separately and not extruded."""
    if not segments:
        return [], []
    unused = set(range(len(segments)))
    ends = {}
    for i, (a, b) in enumerate(segments):
        ends.setdefault(_key(a, tol), []).append(i)
        ends.setdefault(_key(b, tol), []).append(i)

    def other(i, key):
        a, b = segments[i]
        if _key(a, tol) == key:
            return b, _key(b, tol)
        return a, _key(a, tol)

    loops = []
    opens = []
    while unused:
        start = min(unused)
        a, b = segments[start]
        unused.remove(start)
        loop = [a, b]
        start_key = _key(a, tol)
        cur = _key(b, tol)
        guard = 0
        while cur != start_key and guard < len(segments) + 2:
            guard += 1
            cands = [i for i in ends.get(cur, []) if i in unused]
            if not cands:
                break
            nxt = cands[0]
            unused.remove(nxt)
            p, cur = other(nxt, cur)
            loop.append(p)
        if cur == start_key and len(loop) >= 4:
            loops.append(loop[:-1])
        else:
            opens.append(loop)
    return loops, opens


def _chain_len(points) -> float:
    total = 0.0
    for a, b in zip(points, points[1:]):
        total += float(np.linalg.norm(np.asarray(a, dtype=float) - np.asarray(b, dtype=float)))
    return total


def _key(p, tol):
    return (int(round(float(p[0]) / tol)), int(round(float(p[1]) / tol)), int(round(float(p[2]) / tol)))


def _machine(p, x_offset):
    x, _y, z = (float(p[0]), float(p[1]), float(p[2]))
    return (x + x_offset, SQRT2 * z)


def _nest(loops, x_offset):
    """Outers with holes. A hole is a loop inside another loop. A leader is its own outer."""
    shapes = []
    for loop in loops:
        xy = [_machine(p, x_offset) for p in loop]
        if len(xy) < 3:
            continue
        # Drop the duplicate close and tiny edges.
        cleaned = [xy[0]]
        for p in xy[1:]:
            if math.hypot(p[0] - cleaned[-1][0], p[1] - cleaned[-1][1]) > 1e-4:
                cleaned.append(p)
        if len(cleaned) < 3:
            continue
        poly = Polygon(cleaned)
        if not poly.is_valid:
            poly = poly.buffer(0)
        if poly.is_empty or poly.area < MIN_AREA:
            continue
        if poly.geom_type == "MultiPolygon":
            shapes.extend(g for g in poly.geoms if g.area >= MIN_AREA)
        elif poly.geom_type == "Polygon":
            shapes.append(poly)
    shapes.sort(key=lambda g: g.area, reverse=True)
    used = set()
    outers = []
    for i, poly in enumerate(shapes):
        if i in used:
            continue
        holes = []
        for j in range(i + 1, len(shapes)):
            if j in used:
                continue
            hole = shapes[j]
            if poly.contains(hole.representative_point()):
                holes.append(list(hole.exterior.coords)[:-1])
                used.add(j)
        outer = Polygon(list(poly.exterior.coords)[:-1], holes)
        if not outer.is_valid:
            outer = outer.buffer(0)
        if outer.geom_type == "Polygon" and outer.area >= MIN_AREA:
            outers.append(outer)
        elif outer.geom_type == "MultiPolygon":
            outers.extend(g for g in outer.geoms if g.area >= MIN_AREA)
    return outers


def _rings(geom):
    if geom is None or geom.is_empty:
        return []
    if geom.geom_type == "Polygon":
        return [geom]
    if geom.geom_type == "MultiPolygon":
        return [g for g in geom.geoms if g.area >= MIN_AREA]
    return []


def _rotate_bottom(coords):
    """Start at the lowest machine-Y vertex. Direction is unchanged."""
    pts = [(float(x), float(y)) for x, y in coords]
    if len(pts) >= 2 and math.hypot(pts[0][0] - pts[-1][0], pts[0][1] - pts[-1][1]) < 1e-6:
        pts = pts[:-1]
    if len(pts) < 3:
        return pts
    index = min(range(len(pts)), key=lambda i: (pts[i][1], pts[i][0]))
    spun = pts[index:] + pts[:index]
    return spun + [spun[0]]


def _length(pts):
    return sum(math.hypot(b[0] - a[0], b[1] - a[1]) for a, b in zip(pts, pts[1:]))


def sections_of(triangles: np.ndarray, x_offset: float):
    yz = triangles[:, :, 1] + triangles[:, :, 2]
    zmax = float(yz.max())
    yz_min = yz.min(axis=1)
    yz_max = yz.max(axis=1)
    sections = []
    for index in range(1, 500):
        c = plane_z(index)
        if c > zmax + 1e-4:
            break
        mask = (yz_min <= c + 1e-6) & (yz_max >= c - 1e-6)
        if not np.any(mask):
            if sections:
                break
            continue
        segments = _segments(triangles[mask], c)
        if not segments:
            if sections:
                break
            continue
        loops, opens = _stitch(segments)
        polys = _nest(loops, x_offset)
        if not polys:
            continue
        part_z = []
        for loop in loops:
            part_z.extend(float(p[2]) for p in loop)
        thickness = (max(part_z) - min(part_z)) if part_z else 0.0
        open_mm = sum(_chain_len(chain) for chain in opens)
        sections.append(
            {
                "index": index,
                "c": c,
                "polys": polys,
                "thickness": thickness,
                "open_chains": len(opens),
                "open_mm": open_mm,
                "loops": len(loops),
            }
        )
    if not sections:
        raise ValueError("mesh does not intersect any belt layer plane")
    return sections


def _clip_chains(chains, region: Polygon):
    kept = []
    for chain in chains:
        if len(chain) < 2:
            continue
        piece = LineString(chain).intersection(region)
        geoms = []
        if piece.is_empty:
            continue
        if piece.geom_type == "LineString":
            geoms = [piece]
        elif piece.geom_type == "MultiLineString":
            geoms = list(piece.geoms)
        elif piece.geom_type == "GeometryCollection":
            geoms = [g for g in piece.geoms if g.geom_type == "LineString"]
        for geom in geoms:
            coords = [(float(x), float(y)) for x, y in geom.coords]
            if len(coords) >= 2 and geom.length > 0.2:
                kept.append(coords)
    return kept


def _concentric(region, wall_w):
    """Rings inside an already-inset region. Used only for bottom shells."""
    spacing = max(wall_w - OVERLAP, 0.2)
    cursor = region
    infill = []
    guard = 0
    while guard < 8 and cursor is not None and not cursor.is_empty and cursor.area > 0.4:
        guard += 1
        ring_geom = cursor.buffer(-wall_w / 2.0)
        if ring_geom.is_empty:
            break
        for poly in _rings(ring_geom):
            infill.append(_rotate_bottom(poly.exterior.coords))
        cursor = cursor.buffer(-spacing)
    return infill


def _components(geom):
    if geom is None or geom.is_empty:
        return []
    if geom.geom_type == "Polygon":
        return [geom]
    if geom.geom_type == "MultiPolygon":
        return [g for g in geom.geoms if g.area >= MIN_AREA]
    return []


def _gyroid_in(region, machine_z, scale):
    if region is None or region.is_empty or region.area < 1.0:
        return []
    kept = []
    for piece in _components(region) or _rings(region):
        minx, miny, maxx, maxy = piece.bounds
        if maxx - minx <= 0.4 or maxy - miny <= 0.3:
            continue
        raw = gyroid_chains(
            (minx, miny, maxx, maxy),
            machine_z,
            step=0.45,
            k=GYROID_K / scale,
            anchor_rectangle=False,
        )
        kept.extend(_clip_chains(raw, piece))
    return kept


def _split_density(region, modifiers):
    """Cut the infill region into (geometry, percent) pieces. Modifiers must not overlap."""
    if not modifiers:
        return [(region, None)]
    pieces = []
    remaining = region
    for poly, percent in modifiers:
        if poly is None or poly.is_empty or remaining.is_empty:
            continue
        overlap = remaining.intersection(poly)
        if overlap.is_empty or overlap.area < 0.5:
            continue
        pieces.append((overlap, percent))
        remaining = remaining.difference(poly)
    if not remaining.is_empty and remaining.area >= 0.5:
        pieces.append((remaining, None))
    return pieces


def _plan_layer(section, *, bottom_shell: bool, density_percent: int = 26, modifiers=None):
    """Two walls, then gyroid at the requested density. A thin section stays walls only.

    Each loop is its own wall. A hole (a name letter) is walled on its boundary.
    A separate outer (the leader) is walled on its own. Bottom shells are the
    first layers, and only where an interior remains. Gyroid is clipped per
    hardness region so one region does not change another's density.
    """
    polys = section["polys"]
    material = unary_union(polys)
    wall_w = SPARSE_WALL_W
    gyroid_w = SPARSE_WALL_W
    # Outer centerline is half a bead inside the STL surface. The next wall
    # steps by one bead minus the locked overlap. Gyroid is clipped so it
    # enters that wall by OVERLAP, which is the rectangle planner's bond.
    outer_inset = wall_w / 2.0
    inner_inset = wall_w / 2.0 + (wall_w - OVERLAP)
    outers = _rings(material.buffer(-outer_inset))
    inners = _rings(material.buffer(-inner_inset))
    # Largest loop first, so the layer starts and ends on the foot, not the leader.
    outers.sort(key=lambda poly: poly.area, reverse=True)
    inners.sort(key=lambda poly: poly.area, reverse=True)
    walls = []
    for poly in outers:
        walls.append(("outer", _rotate_bottom(poly.exterior.coords), wall_w, PROD_OUTER))
        for hole in poly.interiors:
            walls.append(("inner", _rotate_bottom(hole.coords), wall_w, PROD_INNER))
    for poly in inners:
        walls.append(("inner", _rotate_bottom(poly.exterior.coords), wall_w, PROD_INNER))
        for hole in poly.interiors:
            walls.append(("inner", _rotate_bottom(hole.coords), wall_w, PROD_INNER))
    infill = []
    bond_region = None
    sparse = False
    if inners:
        gap = (gyroid_w + wall_w) / 2.0 - OVERLAP
        region = material.buffer(-(inner_inset + gap)).intersection(material)
        bond_region = region
        if not region.is_empty and region.area > 1.0:
            if bottom_shell:
                infill = _concentric(region, wall_w)
            else:
                for piece, percent in _split_density(region, modifiers or []):
                    use = density_percent if percent is None else percent
                    infill.extend(_gyroid_in(piece, section["c"], scale_for_percent(use)))
                sparse = bool(infill)
    return {
        "walls": walls,
        "infill": infill,
        "sparse": sparse,
        "wall_w": wall_w,
        "gyroid_w": gyroid_w if sparse else None,
        "material": material,
        "bond_region": bond_region,
        "outers": outers,
        "density_percent": density_percent,
    }


def _travel_cache(material, walls=None):
    """One buffered outline per layer. Buffering it on every hop was the slow step."""
    if material is None or material.is_empty:
        grown = None
        ready = None
        components = []
    else:
        grown = material.buffer(0.15)
        ready = prep(grown)
        components = _components(material)
    return {
        "material": material,
        "ready": ready,
        "components": components,
        "covers": [(poly, poly.buffer(0.2)) for poly in components],
        "walls": walls,
    }


def _inside(line: LineString, cache) -> bool:
    if line.length < 1e-6:
        return True
    ready = None if cache is None else cache.get("ready")
    if ready is None:
        return False
    return bool(ready.covers(line))


def _owner(cache, point):
    if not cache or not cache["covers"]:
        return None
    pt = Point(float(point[0]), float(point[1]))
    for poly, cover in cache["covers"]:
        if cover.covers(pt):
            return poly
    return None


def _crosses_hole(line: LineString, poly: Polygon) -> bool:
    for ring in poly.interiors:
        hole = Polygon(ring)
        if hole.is_empty:
            continue
        if line.intersection(hole).length > 0.2:
            return True
    return False


def _wall_lines(plan):
    lines = []
    for _feature, pts, _w, _s in plan.get("walls") or []:
        if len(pts) >= 2:
            lines.append(LineString(pts))
    if not lines:
        return None
    return unary_union(lines)


def _blocked_by_wall(line: LineString, walls) -> bool:
    """A chord that meets a wall away from its endpoints is a crossing."""
    if walls is None or walls.is_empty or line.length < 1e-3:
        return False
    hit = line.intersection(walls)
    if hit.is_empty:
        return False

    def interior(point) -> bool:
        dist = float(line.project(point))
        return 0.2 < dist < line.length - 0.2

    if hit.geom_type == "Point":
        return interior(hit)
    if hit.geom_type == "MultiPoint":
        return any(interior(point) for point in hit.geoms)
    return float(getattr(hit, "length", 0.0)) > 0.05


def _connect(start, end, cache, outer_poly=None):
    """Straight move inside one loop, else comb that loop, else a retracted hop.

    Comb stays in the loop that holds both ends, holes included, so a name
    stroke is not crossed. A leader is its own loop. The hop between two
    loops is a straight non-extruding move and only when it does not enter a
    hole. The 1.5 mm retract is the same hop the reference uses past 2 mm.
    """
    start = (float(start[0]), float(start[1]))
    end = (float(end[0]), float(end[1]))
    if math.hypot(end[0] - start[0], end[1] - start[1]) < 1e-4:
        return [start, end], "same"
    line = LineString([start, end])
    walls = None if cache is None else cache.get("walls")
    if _inside(line, cache) and not _blocked_by_wall(line, walls):
        return [start, end], "interior"
    components = [] if cache is None else cache["components"]
    home = _owner(cache, start)
    dest = _owner(cache, end)
    if home is not None and home is dest:
        from comb_travel import _LayerGeom, heel_route, plan_travel, route_in_polygon

        geom = _LayerGeom(home, None)
        path, kind = plan_travel(start, end, geom, False, False)
        if path is not None:
            return path, kind
        routed = route_in_polygon(start, end, home)
        if routed:
            return routed, "comb"
        heel = heel_route(start, end, home)
        if heel:
            return heel, "heel"
        return [start, end], "unrouted"
    if home is not None and dest is not None and home is not dest:
        if any(_crosses_hole(line, poly) for poly in components):
            return [start, end], "unrouted"
        return [start, end], "island"
    # One end is off the part. Keep the old single-loop comb when we still
    # have one outer, so a seam move that starts just outside can come in.
    target = home or dest or outer_poly
    if target is not None and getattr(target, "geom_type", "") == "Polygon":
        from comb_travel import _LayerGeom, heel_route, plan_travel, route_in_polygon

        geom = _LayerGeom(target, None)
        path, kind = plan_travel(start, end, geom, False, False)
        if path is not None:
            return path, kind
        routed = route_in_polygon(start, end, target)
        if routed:
            return routed, "comb"
        heel = heel_route(start, end, target)
        if heel:
            return heel, "heel"
    return [start, end], "unrouted"


def _emit_paths(section, plan):
    """One sequence: walls as closed loops, then infill, travels between them."""
    items = []
    for feature, pts, width, speed in plan["walls"]:
        if len(pts) >= 4:
            items.append((feature, pts, width, speed))
    feature = "gyroid" if plan["sparse"] else "solid"
    width = plan["gyroid_w"] if plan["sparse"] else plan["wall_w"]
    speed = PROD_INFILL
    for pts in plan["infill"]:
        if len(pts) >= 2 and width:
            items.append((feature, pts, width, speed))
    if not items:
        return []
    material = plan["material"]
    outer = max(plan["outers"], key=lambda g: g.area) if plan["outers"] else material
    if outer.geom_type != "Polygon":
        outer = max(_rings(outer), key=lambda g: g.area)
    walls = _wall_lines(plan)
    cache = _travel_cache(material, walls)
    moves = []
    cursor = None
    for feature, pts, width, speed in items:
        if cursor is not None:
            path, kind = _connect(cursor, pts[0], cache, outer)
            moves.append(("travel", path, None, PROD_TRAVEL, kind))
        moves.append((feature, pts, width, speed, "extrude"))
        cursor = pts[-1]
    return moves


class _Out:
    def __init__(self):
        self.lines = []
        self.x = self.y = self.z = None
        self.feature = None
        self.filament = 0.0

    def add(self, text):
        self.lines.append(text)

    def travel(self, pts, kind):
        length = _length(pts)
        if length > TRAVEL_LIMIT_MM and kind != "same":
            self.add(f"G1 E-{RETRACT_MM:.1f} F{RETRACT_F}")
        for x, y in pts:
            if self.x is not None and abs(x - self.x) < 5e-4 and abs(y - self.y) < 5e-4:
                continue
            self.add(f"G1 X{x:.3f} Y{y:.3f} F{feed(PROD_TRAVEL)}")
            self.x, self.y = x, y
        if length > TRAVEL_LIMIT_MM and kind != "same":
            self.add(f"G1 E{RETRACT_MM:.2f} F{RETRACT_F}")

    def extrude(self, pts, width, speed, feature):
        if feature != self.feature:
            self.add(f";TYPE:{feature}")
            self.feature = feature
        self.add(f";WIDTH:{width:.5f}")
        for x, y in pts:
            if self.x is None:
                self.add(f"G1 X{x:.3f} Y{y:.3f} F{feed(PROD_TRAVEL)}")
                self.x, self.y = x, y
                continue
            dist = math.hypot(x - self.x, y - self.y)
            if dist < 5e-4:
                continue
            e = extrusion_length(width, dist)
            self.add(f"G1 X{x:.3f} Y{y:.3f} E{e:.5f} F{feed(speed)}")
            self.x, self.y = x, y
            self.filament += e


def _production_start(density_percent: int = 26, region_percents: list[int] | None = None):
    """Executable start of an Orca ApexCore file. Temps, fans, and pressure advance are resolved."""
    region_note = ""
    if region_percents:
        shown = ", ".join(f"{item}%" for item in region_percents)
        region_note = f" regions {shown}."
    return [
        "; HEADER_BLOCK_START",
        "; native ApexCore. No Orca slice. No post-slice rewrite.",
        f"; layer height {H:.2f} mm. {TEMP_C} C. sparse infill {int(density_percent)}% gyroid.{region_note} bottom shells {BOTTOM_SHELL_LAYERS}.",
        "; CONFIG_BLOCK_START",
        "; print_direction = toe_first",
        f"; slow_down_layer_time = {MIN_LAYER_S:.0f}",
        "; CONFIG_BLOCK_END",
        "; HEADER_BLOCK_END",
        "",
        "; EXECUTABLE_BLOCK_START",
        "M73 P0 R0",
        "M201 X5000 Y5000 Z100 E5000",
        "M203 X500 Y500 Z20 E60",
        "M204 P10000 R1000 T10000",
        "M205 X10.00 Y10.00 Z0.40 E2.50 ; sets the jerk limits, mm/sec",
        ";TYPE:Custom",
        "PRINT_START",
        f"M104 S{TEMP_C}",
        "M105",
        f"M109 S{TEMP_C}",
        "SET_PRESSURE_ADVANCE ADVANCE=0.05",
        "M82 ;absolute extrusion mode",
        "",
        "M83 ;relative extrusion mode",
        "M106 S127",
        "M106 P1 S63",
    ]


def _production_end(filament, layers):
    """Fan-off prelude plus the machine end block, verbatim."""
    sys.path.insert(0, str(REPO / "validation"))
    from apex_gcode_bookends import MACHINE_END_GCODE

    lines = [
        "M106 S0",
        "M106 P1 S0",
        ";TYPE:Custom",
        "; filament end gcode ",
        ";M106 P3 S0",
    ]
    lines.extend(MACHINE_END_GCODE.splitlines())
    lines.extend(
        [
            "M73 P100 R0",
            "; EXECUTABLE_BLOCK_END",
            f"; filament used [mm] = {filament:.2f}",
            f"; total layer number: {layers}",
        ]
    )
    return lines


def _slow(moves, floor_s):
    """Scale extrusion speeds so the layer lasts at least the production minimum."""
    busy = 0.0
    for kind, pts, _w, speed, _tag in moves:
        if kind == "travel":
            continue
        busy += _length(pts) / speed if speed else 0.0
    if busy <= 1e-6 or busy >= floor_s:
        return moves, 1.0
    scale = busy / floor_s
    slowed = []
    for kind, pts, width, speed, tag in moves:
        if kind == "travel":
            slowed.append((kind, pts, width, speed, tag))
        else:
            slowed.append((kind, pts, width, speed * scale, tag))
    return slowed, scale


def _bond_gap(plan):
    """How far the infill stops short of the wall centerline. Overlap is bead sum/2 minus this."""
    if not plan["sparse"] or not plan["infill"] or not plan["walls"]:
        return None
    wall_lines = []
    for feature, pts, _w, _s in plan["walls"]:
        if feature == "inner" and len(pts) >= 2:
            wall_lines.append(LineString(pts))
    if not wall_lines:
        for _f, pts, _w, _s in plan["walls"]:
            if len(pts) >= 2:
                wall_lines.append(LineString(pts))
    if not wall_lines:
        return None
    walls = unary_union(wall_lines)
    gaps = []
    for pts in plan["infill"]:
        line = LineString(pts)
        gaps.append(float(line.distance(walls)))
    if not gaps:
        return None
    return min(gaps)


def _validate(sections, plans, moves_by_layer, text: str) -> dict:
    checks = []

    def add(name, ok, detail):
        checks.append({"check": name, "ok": bool(ok), "detail": detail})

    add("layer_count", len(sections) > 0, f"{len(sections)} layers")
    open_walls = 0
    seam_off = 0
    for plan in plans:
        for feature, pts, _w, _s in plan["walls"]:
            if len(pts) < 4:
                open_walls += 1
                continue
            if math.hypot(pts[0][0] - pts[-1][0], pts[0][1] - pts[-1][1]) > 0.05:
                open_walls += 1
            if feature == "outer":
                min_y = min(p[1] for p in pts)
                if pts[0][1] > min_y + 0.5:
                    seam_off += 1
    add("wall_continuity", open_walls == 0, f"open_walls={open_walls}")
    add("seam_bottom", seam_off == 0, f"outer_seams_off_bottom={seam_off}")
    unrouted = 0
    for moves in moves_by_layer:
        for kind, pts, _w, _s, tag in moves:
            if kind == "travel" and tag == "unrouted":
                unrouted += 1
    from native_validate import motion_defects

    zones = []
    toolpaths = []
    for plan in plans:
        zones.append(plan["material"])
        lines = []
        for _feature, pts, _w, _s in plan["walls"]:
            if len(pts) >= 2:
                lines.append(LineString(pts))
        for pts in plan["infill"]:
            if len(pts) >= 2:
                lines.append(LineString(pts))
        toolpaths.append(unary_union(lines) if lines else None)
    motion = motion_defects(text, zones, toolpaths, island_hops=True)
    outside = motion["outside"] + unrouted
    outside_mm = motion["outside_mm"]
    add(
        "travel_inside",
        outside == 0 and motion["extruding_lead_ins"] == 0,
        motion["detail"] + f" unrouted={unrouted}",
    )
    bad_e = 0
    for line in text.splitlines():
        code = line.split(";", 1)[0]
        if not code.startswith("G1") or "E" not in code:
            continue
        if "X" not in code and "Y" not in code:
            continue
        for word in code.split():
            if word.startswith("E"):
                value = float(word[1:])
                if value <= 0 or value > 20:
                    bad_e += 1
    add("e_sanity", bad_e == 0, f"bad_extrusions={bad_e}")
    gaps = []
    for plan in plans:
        gap = _bond_gap(plan)
        if gap is None:
            continue
        wall_w = plan["wall_w"]
        gyroid_w = plan["gyroid_w"] or wall_w
        overlap = (wall_w + gyroid_w) / 2.0 - gap
        gaps.append(overlap)
    if gaps:
        worst = min(gaps)
        add("skin_bond", worst >= BOND_MIN_MM, f"min_overlap_mm={worst:.3f} n={len(gaps)}")
    else:
        add("skin_bond", False, "no sparse layer produced an infill-to-wall gap")
    # Handedness from the emitted toolpath, not the file name.
    foot = "INCONCLUSIVE"
    try:
        sys.path.insert(0, str(REPO / "validation" / "handedness_gates"))
        from hand_classify import classify_points, extrusions

        with tempfile.NamedTemporaryFile(suffix=".gcode", delete=False) as handle:
            handle.write(text.encode("utf-8"))
            path = handle.name
        foot = classify_points(extrusions(path)).get("foot", "INCONCLUSIVE")
        Path(path).unlink(missing_ok=True)
    except Exception as exc:
        foot = f"ERROR {exc}"
    add("handedness", foot in ("LEFT", "RIGHT"), f"foot={foot}")
    # toe_first puts the thin blade at low machine Z and the tall heel at high Z.
    # Across-belt width is not the test: this forefoot is wider than the heel.
    ys_low, ys_high = [], []
    xs_low, xs_high = [], []
    zs = [s["c"] for s in sections]
    if zs:
        z0, z1 = min(zs), max(zs)
        span = max(z1 - z0, 1e-6)
        for section, moves in zip(sections, moves_by_layer):
            if section["c"] <= z0 + 0.15 * span:
                yb, xb = ys_low, xs_low
            elif section["c"] >= z1 - 0.15 * span:
                yb, xb = ys_high, xs_high
            else:
                continue
            for kind, pts, _w, _s, _tag in moves:
                if kind == "travel":
                    continue
                yb.extend(p[1] for p in pts)
                xb.extend(p[0] for p in pts)
    height_low = max(ys_low) if ys_low else None
    height_high = max(ys_high) if ys_high else None
    width_low = (max(xs_low) - min(xs_low)) if xs_low else None
    width_high = (max(xs_high) - min(xs_high)) if xs_high else None
    toe_first = height_low is not None and height_high is not None and height_low + 2.0 < height_high
    add(
        "print_direction",
        toe_first,
        f"low_z_height={None if height_low is None else round(height_low, 2)} "
        f"high_z_height={None if height_high is None else round(height_high, 2)} "
        f"low_z_width={None if width_low is None else round(width_low, 2)} "
        f"high_z_width={None if width_high is None else round(width_high, 2)}",
    )
    leaders = 0
    for section in sections:
        if len(section["polys"]) >= 2:
            leaders += 1
    add("leader_loops", True, f"layers_with_extra_outer={leaders}")
    report = {
        "checks": checks,
        "layers": len(sections),
        "foot": foot,
        "leaders": leaders,
        "bond_overlaps_mm": [round(v, 3) for v in gaps[:8]],
        "outside_segments": outside,
        "extruding_lead_ins": motion["extruding_lead_ins"],
        "lead_ins_outside": motion["lead_ins_outside"],
        "solid_layers": sum(1 for plan in plans if plan["infill"] and not plan["sparse"]),
        "width_low": None if width_low is None else round(width_low, 2),
        "width_high": None if width_high is None else round(width_high, 2),
        "ok": all(item["ok"] for item in checks if item["check"] != "leader_loops"),
    }
    # A missing engraved leader is reported, not a failed slice: the STL may
    # not contain one. Every other check fails closed.
    if not report["ok"]:
        raise NativeValidationError(report)
    return report


def _layer_entry(prev, moves, plan):
    """Non-extruding travel from the previous nozzle point to this layer's seam."""
    if prev is None:
        return None
    dest = None
    for kind, pts, _w, _s, _tag in moves:
        if kind != "travel" and pts:
            dest = pts[0]
            break
    if dest is None:
        return None
    cache = _travel_cache(plan["material"], _wall_lines(plan))
    if math.hypot(dest[0] - prev[0], dest[1] - prev[1]) < 1e-3:
        return None
    material = plan["material"]
    outer = max(plan["outers"], key=lambda g: g.area) if plan["outers"] else material
    if outer.geom_type != "Polygon":
        rings = _rings(outer)
        outer = max(rings, key=lambda g: g.area) if rings else material
    path, kind = _connect(prev, dest, cache, outer)
    return ("travel", path, None, PROD_TRAVEL, kind)


def _outer_seams(plan):
    seams = []
    for feature, pts, _w, _s in plan.get("walls") or []:
        if feature == "outer" and pts:
            seams.append((pts[0], None))
    # Pair each seam with the outer loop that contains it. The largest loop is the foot.
    paired = []
    for seam, _poly in seams:
        owner = None
        for poly in plan.get("outers") or []:
            if poly.buffer(0.6).covers(Point(float(seam[0]), float(seam[1]))):
                if owner is None or poly.area > owner.area:
                    owner = poly
        paired.append((seam, owner))
    return paired


def _seam_point(plan, point=None, cache=None):
    """Bottom seam of the loop the nozzle is on, else the largest loop (the foot)."""
    paired = _outer_seams(plan)
    if not paired:
        return None
    if point is not None and cache is not None:
        home = _owner(cache, point)
        if home is not None:
            for seam, owner in paired:
                if owner is home or (owner is not None and home.buffer(0.4).covers(Point(*seam))):
                    return seam
    foot = max(paired, key=lambda item: -1.0 if item[1] is None else item[1].area)
    return foot[0]


def _end_point(moves):
    for kind, pts, _w, _s, _tag in reversed(moves):
        if pts:
            return pts[-1]
    return None


def _modifier_layers(sections, regions, x_offset: float):
    """Per main layer, the modifier polygons and their densities. Overlap refuses."""
    if not regions:
        return [[] for _ in sections]
    prepared = []
    for region in regions:
        pattern = (region.get("pattern") or "gyroid").strip().lower()
        if pattern not in ("gyroid", ""):
            raise NativeUnsupported(f"unsupported region pattern {pattern}")
        percent = int(region["percent"])
        scale_for_percent(percent)
        tris = np.asarray(region["triangles"], dtype=np.float64)
        if tris.ndim != 3 or tris.shape[1:] != (3, 3) or len(tris) == 0:
            raise NativeUnsupported("hardness region has no mesh")
        try:
            mod_sections = sections_of(tris, x_offset)
        except ValueError as exc:
            raise NativeUnsupported(f"hardness region does not meet a slice plane: {exc}") from exc
        prepared.append((mod_sections, percent))
    by_c = []
    for section in sections:
        mods = []
        for mod_sections, percent in prepared:
            match = next((item for item in mod_sections if abs(item["c"] - section["c"]) < 1e-6), None)
            if match is None:
                continue
            if match.get("open_mm", 0.0) > OPEN_CHAIN_MAX_MM:
                raise NativeUnsupported(
                    f"hardness region is non-manifold ({match['open_mm']:.1f} mm open at Z {section['c']:.3f})"
                )
            shape = unary_union(match["polys"])
            mods.append((shape, percent))
        for i, (poly_a, pct_a) in enumerate(mods):
            for poly_b, pct_b in mods[i + 1 :]:
                if pct_a == pct_b:
                    continue
                shared = poly_a.intersection(poly_b)
                if not shared.is_empty and shared.area > 1.0:
                    raise NativeUnsupported(
                        f"overlapping hardness regions {pct_a}% and {pct_b}% at Z {section['c']:.3f}"
                    )
        by_c.append(mods)
    return by_c


def build_gcode(
    triangles: np.ndarray,
    *,
    x_offset: float = 0.0,
    density_percent: int = 26,
    regions: list | None = None,
) -> tuple[str, dict]:
    scale_for_percent(int(density_percent))
    sections = sections_of(triangles, x_offset)
    open_worst = max((section.get("open_mm", 0.0) for section in sections), default=0.0)
    if open_worst > OPEN_CHAIN_MAX_MM:
        raise NativeUnsupported(
            f"non-manifold or unreadable mesh: {open_worst:.1f} mm open slice chain"
        )
    modifiers = _modifier_layers(sections, regions or [], x_offset)
    count = len(sections)
    plans = []
    for ordinal, section in enumerate(sections):
        bottom = ordinal < BOTTOM_SHELL_LAYERS
        top = TOP_SHELL_LAYERS > 0 and ordinal >= count - TOP_SHELL_LAYERS
        plans.append(
            _plan_layer(
                section,
                bottom_shell=bottom or top,
                density_percent=int(density_percent),
                modifiers=modifiers[ordinal],
            )
        )
    moves_by_layer = []
    prev = None
    for ordinal, (section, plan) in enumerate(zip(sections, plans)):
        moves = _emit_paths(section, plan)
        if ordinal == 0:
            capped = []
            for kind, pts, width, speed, tag in moves:
                if kind == "travel":
                    capped.append((kind, pts, width, speed, tag))
                else:
                    capped.append((kind, pts, width, PROD_FIRST, tag))
            moves = capped
        moves, _scale = _slow(moves, MIN_LAYER_S)
        entry = _layer_entry(prev, moves, plan)
        if entry is not None:
            moves = [entry] + moves
        # Finish on this layer's seam. The next belt advance then starts on the
        # bottom face, which is where the printed reference advances the belt.
        end = _end_point(moves)
        cache = _travel_cache(plan["material"], _wall_lines(plan))
        seam = _seam_point(plan, end, cache)
        if seam is not None and end is not None and math.hypot(seam[0] - end[0], seam[1] - end[1]) > 0.05:
            outer = max(plan["outers"], key=lambda g: g.area) if plan["outers"] else plan["material"]
            path, kind = _connect(end, seam, cache, outer)
            moves.append(("travel", path, None, PROD_TRAVEL, kind))
        moves_by_layer.append(moves)
        prev = _end_point(moves) or prev
    out = _Out()
    region_percents = sorted({int(region["percent"]) for region in (regions or [])})
    for line in _production_start(int(density_percent), region_percents):
        out.add(line)
    for section, plan, moves in zip(sections, plans, moves_by_layer):
        out.add(";LAYER_CHANGE")
        out.add(f";Z:{section['c']:.3f}")
        if out.x is None:
            # The reference parks on the first seam before the first belt advance.
            seam = _seam_point(plan)
            if seam is not None:
                out.add(f"G1 X{seam[0]:.3f} Y{seam[1]:.3f} F{feed(PROD_TRAVEL)}")
                out.x, out.y = seam
        # Bare belt advance at the current nozzle X Y. The seam move is a later travel.
        out.add(f"G1 Z{section['c']:.3f} F{feed(PROD_TRAVEL)}")
        out.z = section["c"]
        for kind, pts, width, speed, tag in moves:
            if kind == "travel":
                out.travel(pts, tag)
            else:
                type_name = {
                    "outer": "Outer wall",
                    "inner": "Inner wall",
                    "gyroid": "Sparse infill",
                    "solid": "Internal solid infill",
                }.get(kind, kind)
                out.extrude(pts, width, speed, type_name)
    for line in _production_end(out.filament, len(sections)):
        out.add(line)
    text = "\n".join(out.lines) + "\n"
    report = _validate(sections, plans, moves_by_layer, text)
    report["filament_mm"] = round(out.filament, 2)
    report["density_percent"] = int(density_percent)
    report["regions"] = [
        {"percent": int(region["percent"]), "pattern": (region.get("pattern") or "gyroid")}
        for region in (regions or [])
    ]
    report["max_loops"] = max(section["loops"] for section in sections)
    report["layers_with_holes"] = sum(
        1 for section in sections if any(len(poly.interiors) for poly in section["polys"])
    )
    return text, report


def slice_stl(
    path: Path,
    *,
    x_offset: float = 0.0,
    density_percent: int = 26,
    regions: list | None = None,
) -> tuple[str, dict]:
    try:
        triangles = read_stl(Path(path))
    except (OSError, ValueError, struct.error) as exc:
        raise NativeUnsupported(f"unreadable mesh: {exc}") from exc
    return build_gcode(
        triangles,
        x_offset=x_offset,
        density_percent=density_percent,
        regions=regions,
    )
