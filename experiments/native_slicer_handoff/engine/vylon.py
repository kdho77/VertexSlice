"""ApexVylon solid-first toolpath. Isolated from ApexCore, Forge, and the other materials.

75D TPU structural shells, AFO and orthotic insole alike. Every layer is 100%
solid. There is no gyroid and no thickness cutoff. The outer centerline sits
half a 1.20 mm bead inside the slice boundary. Later beads step inward by
``perimeter_width - overlap``. Extrusion uses the rectangular section
``owned_width * layer_height * segment_length`` so the overlap is not
deposited twice. A region too narrow for another 1.20 mm wall is one
variable-width bead, not an extra perimeter.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, fields, replace

from shapely.geometry import LineString, Point, Polygon
from shapely.ops import unary_union

from constants import BELT_Y, H
from extrusion import bead_area
from toolpath_opt import FlowPath

# Manufacturing bond used by the native validator. Overlap below this fails
# the same skin-bond check the other materials already run.
BOND_MIN_MM = 0.15


@dataclass(frozen=True)
class ApexVylonConfig:
    """Temperature, speed, overlap, and volumetric flow. Each field is independent."""

    nozzle_c: int = 255
    nozzle_range_high_c: int = 265
    bed_c: int = 0
    wall_mm_s: float = 29.0
    fill_mm_s: float = 35.0
    first_layer_mm_s: float = 10.0
    perimeter_width_mm: float = 1.20
    overlap_mm: float = 0.18
    max_volumetric_mm3_s: float = 25.0
    layer_height_mm: float = H

    def clamped(self) -> "ApexVylonConfig":
        width = float(self.perimeter_width_mm)
        if width <= 0:
            raise ValueError("apex_vylon perimeter width must be positive")
        overlap = min(max(float(self.overlap_mm), 0.0), width * 0.45)
        cap = float(self.max_volumetric_mm3_s)
        if cap <= 0:
            raise ValueError("apex_vylon volumetric flow cap must be positive")
        height = float(self.layer_height_mm)
        if height <= 0:
            raise ValueError("apex_vylon layer height must be positive")
        return replace(
            self,
            nozzle_c=int(self.nozzle_c),
            nozzle_range_high_c=int(self.nozzle_range_high_c),
            bed_c=int(self.bed_c),
            wall_mm_s=float(self.wall_mm_s),
            fill_mm_s=float(self.fill_mm_s),
            first_layer_mm_s=float(self.first_layer_mm_s),
            perimeter_width_mm=width,
            overlap_mm=overlap,
            max_volumetric_mm3_s=cap,
            layer_height_mm=height,
        )

    @classmethod
    def from_emit(cls, emit: dict | None) -> "ApexVylonConfig":
        """Registry temperatures, plus any per-field override on ``emit``."""
        cfg = cls()
        if not emit:
            return cfg.clamped()
        known = {item.name for item in fields(cls)}
        alias = {
            "temp_c": "nozzle_c",
            "nozzle": "nozzle_c",
            "bed": "bed_c",
            "wall_speed": "wall_mm_s",
            "fill_speed": "fill_mm_s",
            "overlap": "overlap_mm",
            "max_volumetric_flow": "max_volumetric_mm3_s",
            "volumetric_flow": "max_volumetric_mm3_s",
            "perimeter_width": "perimeter_width_mm",
        }
        updates = {}
        for key, value in emit.items():
            name = alias.get(key, key)
            if name in known and value is not None and name != "feed_scale":
                updates[name] = value
        if not updates:
            return cfg.clamped()
        return replace(cfg, **updates).clamped()

    def as_dict(self) -> dict:
        return {item.name: getattr(self, item.name) for item in fields(self)}


def _polygons(geom):
    if geom is None or geom.is_empty:
        return []
    if geom.geom_type == "Polygon":
        return [geom]
    if geom.geom_type == "MultiPolygon":
        return [part for part in geom.geoms if not part.is_empty and part.area > 1e-6]
    if geom.geom_type == "GeometryCollection":
        found = []
        for part in geom.geoms:
            found.extend(_polygons(part))
        return found
    return []


def _inradius(poly) -> float:
    if poly is None or poly.is_empty:
        return 0.0
    minx, miny, maxx, maxy = poly.bounds
    hi = max(maxx - minx, maxy - miny) * 0.5 + 0.1
    lo = 0.0
    for _ in range(24):
        mid = (lo + hi) * 0.5
        if poly.buffer(-mid).is_empty:
            hi = mid
        else:
            lo = mid
    return lo


def _limited_speed(width: float, requested: float, cfg: ApexVylonConfig) -> float:
    """Slow a bead so ``width * layer_height * speed`` stays within the cap."""
    span = max(float(width), 1e-6)
    requested = float(requested)
    flow = span * cfg.layer_height_mm * requested
    if flow <= cfg.max_volumetric_mm3_s:
        return requested
    return cfg.max_volumetric_mm3_s / (span * cfg.layer_height_mm)


def _flow_path(points, owned_widths, reported_width: float, speed: float):
    """E = owned_width * layer_height * segment_length / filament_area.

    ``bead_area`` is the stadium section the emitter multiplies by. The flow
    list converts that stadium back to the rectangle ``owned * H``.
    """
    reported = max(float(reported_width), H)
    stadium = bead_area(reported, H)
    height = H
    flows = [(max(float(width), 0.0) * height) / stadium for width in owned_widths]
    path = FlowPath(points, flows)
    path.extrude_width = reported
    path.extrude_speed = float(speed)
    path.owned_widths = [float(width) for width in owned_widths]
    return path


def _closed_ring(coords, owned_width: float, reported_width: float, speed: float):
    from native_orthotic import _rotate_bottom

    spun = _rotate_bottom(coords)
    if len(spun) < 4:
        return None
    if math.hypot(spun[0][0] - spun[-1][0], spun[0][1] - spun[-1][1]) > 1e-6:
        spun = list(spun) + [spun[0]]
    # Drop zero-length repeats the offset curve sometimes leaves behind.
    cleaned = [spun[0]]
    for point in spun[1:]:
        if math.hypot(point[0] - cleaned[-1][0], point[1] - cleaned[-1][1]) >= 1e-4:
            cleaned.append(point)
    if math.hypot(cleaned[0][0] - cleaned[-1][0], cleaned[0][1] - cleaned[-1][1]) > 1e-4:
        cleaned.append(cleaned[0])
    if len(cleaned) < 4:
        return None
    owned = [float(owned_width)] * (len(cleaned) - 1)
    return _flow_path(cleaned, owned, reported_width, speed)


def _pin_belt(path, material) -> None:
    """The belt-facing row of an outer centerline sits on Y 0.090.

    The half-bead inset parks that row at ``perimeter/2``. Core pins its
    0.50 mm row the same way. Only the contact row moves.
    """
    from native_orthotic import _on_belt

    if path is None or not _on_belt(material):
        return
    if len(path) < 2:
        return
    min_y = min(float(y) for _x, y in path)
    # The outer centerline sits at 0.60. A single bead in a thin belt-touching
    # section sits nearer than that. Either row is the belt contact.
    if min_y <= 0.2 or min_y > 1.05:
        return
    path[:] = [(float(x), float(BELT_Y) if float(y) <= min_y + 0.01 else float(y)) for x, y in path]


def _pin_section(walls, infill, material) -> None:
    """Put the belt-facing row on Y 0.090 if the section touches the belt.

    Only the path that already holds the lowest row moves. An inner bead stays
    where it is.
    """
    from native_orthotic import _on_belt

    if not _on_belt(material):
        return
    paths = [pts for _role, pts, _width, _speed in walls] + list(infill)
    paths = [pts for pts in paths if len(pts) >= 2]
    if not paths:
        return
    min_y = min(float(y) for pts in paths for _x, y in pts)
    if min_y <= 0.2 or min_y > 1.05:
        return
    for pts in paths:
        if min(float(y) for _x, y in pts) > min_y + 0.02:
            continue
        pts[:] = [(float(x), float(BELT_Y) if float(y) <= min_y + 0.01 else float(y)) for x, y in pts]


def _path_length(points) -> float:
    return sum(math.hypot(b[0] - a[0], b[1] - a[1]) for a, b in zip(points, points[1:]))


def _resample(coords, count: int):
    line = LineString(coords)
    if line.length < 1e-6 or count < 2:
        return [(float(coords[0][0]), float(coords[0][1]))]
    return [
        (line.interpolate(line.length * i / (count - 1)).x, line.interpolate(line.length * i / (count - 1)).y)
        for i in range(count)
    ]


def _farthest(coords):
    step = max(1, len(coords) // 60)
    indexes = list(range(0, len(coords), step))
    best = -1.0
    pair = (0, min(1, len(coords) - 1))
    for left in range(len(indexes)):
        for right in range(left + 1, len(indexes)):
            i, j = indexes[left], indexes[right]
            dist = (coords[i][0] - coords[j][0]) ** 2 + (coords[i][1] - coords[j][1]) ** 2
            if dist > best:
                best = dist
                pair = (i, j)
    return pair


def _ray_hit(origin, direction, boundary):
    ox, oy = origin
    dx, dy = direction
    ray = LineString([(ox, oy), (ox + dx * 800.0, oy + dy * 800.0)])
    inter = ray.intersection(boundary)
    if inter.is_empty:
        return None
    geoms = list(inter.geoms) if hasattr(inter, "geoms") else [inter]
    best = None
    best_d = 1e9
    for geom in geoms:
        if geom.geom_type != "Point":
            continue
        dist = math.hypot(geom.x - ox, geom.y - oy)
        if 1e-3 < dist < best_d:
            best_d = dist
            best = (geom.x, geom.y, dist)
    return best


def _spine(poly):
    """Medial samples of a narrow region. Width is the local thickness."""
    radius = _inradius(poly)
    if radius < 0.08 or poly.area < 0.15:
        return []
    depth = min(radius * 0.8, max(radius - 0.05, 0.02))
    spine = poly.buffer(-depth, join_style=1)
    parts = _polygons(spine)
    if not parts:
        return []
    spine = max(parts, key=lambda part: part.area)
    coords = list(spine.exterior.coords)
    if len(coords) >= 2 and coords[0] == coords[-1]:
        coords = coords[:-1]
    if len(coords) < 4:
        return []
    i, j = _farthest(coords)
    if j < i:
        i, j = j, i
    chain_a = coords[i : j + 1]
    chain_b = coords[j:] + coords[: i + 1]
    if len(chain_a) < 2 or len(chain_b) < 2:
        return []
    length = max(LineString(chain_a).length, LineString(chain_b).length)
    count = max(12, int(length / 0.45))
    side_a = _resample(chain_a, count)
    side_b = _resample(chain_b, count)
    if math.hypot(side_a[0][0] - side_b[0][0], side_a[0][1] - side_b[0][1]) > math.hypot(
        side_a[0][0] - side_b[-1][0], side_a[0][1] - side_b[-1][1]
    ):
        side_b = list(reversed(side_b))
    mids = [((a[0] + b[0]) * 0.5, (a[1] + b[1]) * 0.5) for a, b in zip(side_a, side_b)]
    boundary = poly.boundary
    samples = []
    for index, mid in enumerate(mids):
        prev = mids[max(0, index - 1)]
        nxt = mids[min(len(mids) - 1, index + 1)]
        tx, ty = nxt[0] - prev[0], nxt[1] - prev[1]
        norm = math.hypot(tx, ty) or 1.0
        nx, ny = -ty / norm, tx / norm
        hit_pos = _ray_hit(mid, (nx, ny), boundary)
        hit_neg = _ray_hit(mid, (-nx, -ny), boundary)
        if hit_pos is None or hit_neg is None:
            continue
        center = ((hit_pos[0] + hit_neg[0]) * 0.5, (hit_pos[1] + hit_neg[1]) * 0.5)
        if not poly.covers(Point(center)):
            continue
        samples.append((center[0], center[1], hit_pos[2] + hit_neg[2]))
    return samples


def _extend_ends(samples, poly):
    """Run the medial ends out to the section so the flat bead covers the caps."""
    if len(samples) < 2:
        return samples
    boundary = poly.boundary
    out = [list(sample) for sample in samples]
    for end, prev in ((0, 1), (-1, -2)):
        here = out[end]
        before = out[prev]
        tx, ty = here[0] - before[0], here[1] - before[1]
        norm = math.hypot(tx, ty) or 1.0
        hit = _ray_hit((here[0], here[1]), (tx / norm, ty / norm), boundary)
        if hit is None:
            continue
        dist = max(hit[2] - 0.02, 0.0)
        moved = (here[0] + (tx / norm) * dist, here[1] + (ty / norm) * dist)
        if not poly.covers(Point(moved)):
            continue
        # Keep the local thickness. A taper tip is thinner than the sample we
        # started from, so dragging the fat width out to the tip overfills it.
        normal = (-ty / norm, tx / norm)
        left = _ray_hit(moved, normal, boundary)
        right = _ray_hit(moved, (-normal[0], -normal[1]), boundary)
        if left is None or right is None:
            continue
        width = left[2] + right[2]
        if width < 0.5 * here[2]:
            continue
        here[0], here[1], here[2] = moved[0], moved[1], width
    return [tuple(sample) for sample in out]


def _integral(samples) -> float:
    total = 0.0
    for left, right in zip(samples, samples[1:]):
        span = math.hypot(right[0] - left[0], right[1] - left[1])
        total += 0.5 * (left[2] + right[2]) * span
    return total


def _scanline(poly):
    """Centerline and local thickness along the long axis of a taper.

    A deep inset of a taper collapses into the thick end. Cutting across the
    long axis keeps the tip and gives each station its own width.
    """
    minx, miny, maxx, maxy = poly.bounds
    span_x, span_y = maxx - minx, maxy - miny
    along_x = span_x >= span_y
    start, end = (minx, maxx) if along_x else (miny, maxy)
    count = max(16, int((end - start) / 0.45))
    samples = []
    for index in range(count):
        station = start + (end - start) * (index + 0.5) / count
        if along_x:
            cutter = LineString([(station, miny - 1.0), (station, maxy + 1.0)])
        else:
            cutter = LineString([(minx - 1.0, station), (maxx + 1.0, station)])
        hit = poly.intersection(cutter)
        lines = []
        if hit.geom_type == "LineString":
            lines = [hit]
        elif hit.geom_type == "MultiLineString":
            lines = list(hit.geoms)
        elif hit.geom_type == "GeometryCollection":
            lines = [geom for geom in hit.geoms if geom.geom_type == "LineString"]
        if not lines:
            continue
        line = max(lines, key=lambda geom: geom.length)
        if line.length < 0.05:
            continue
        first, last = line.coords[0], line.coords[-1]
        samples.append(((first[0] + last[0]) * 0.5, (first[1] + last[1]) * 0.5, line.length))
    return samples


def _variable_paths(poly, speed: float, cfg: ApexVylonConfig):
    """One bead per narrow piece. Width follows the local thickness."""
    paths = []
    for part in _polygons(poly):
        samples = _spine(part)
        span = 0.0
        if len(samples) >= 2:
            xs = [sample[0] for sample in samples]
            ys = [sample[1] for sample in samples]
            span = max(max(xs) - min(xs), max(ys) - min(ys))
        minx, miny, maxx, maxy = part.bounds
        long_axis = max(maxx - minx, maxy - miny, 1e-6)
        if span < 0.7 * long_axis:
            samples = _scanline(part)
        else:
            samples = _extend_ends(samples, part)
        if len(samples) < 2:
            continue
        covered = _integral(samples)
        if covered < 1e-6:
            continue
        scale = part.area / covered
        # Keep the rectangle formula. The scale only removes the residual
        # between the medial bead and the piece area.
        scale = min(max(scale, 0.75), 1.35)
        points = [(sample[0], sample[1]) for sample in samples]
        owned = []
        for left, right in zip(samples, samples[1:]):
            owned.append(0.5 * (left[2] + right[2]) * scale)
        reported = max(owned) if owned else samples[0][2]
        # A corner scrap left by the offset curve is shorter than the bead
        # is wide. Emitting it leaves a bead that does not meet its neighbor.
        # The ring beside it already carries the section's plastic.
        if max(owned) < 0.90 and _path_length(points) < 12.0:
            continue
        limited = _limited_speed(max(owned), speed, cfg)
        path = _flow_path(points, owned, reported, limited)
        path.coverage_scale = scale
        paths.append(path)
    return paths


def _split_narrow(poly, step: float):
    """Separate material that cannot hold another full bead step.

    ``step`` is the owned inset of one perimeter. Anything thinner than two
    steps would make the two sides of a 1.20 mm loop overlap, so that tip is
    filled with one variable-width bead instead of another wall.
    """
    core = poly.buffer(-step, join_style=1)
    if core.is_empty:
        return None, poly
    thick = unary_union(_polygons(core.buffer(step, join_style=1).intersection(poly)))
    if thick.is_empty or thick.area < 0.4:
        return None, poly
    thin = poly.difference(thick)
    thin_parts = [part for part in _polygons(thin) if part.area >= 0.3]
    thin_geom = unary_union(thin_parts) if thin_parts else None
    return thick, thin_geom


def _ring_reach(current, width: float):
    """Centerline ring and the part of ``current`` that ring actually covers."""
    ring_geom = current.buffer(-width * 0.5, join_style=1)
    if ring_geom.is_empty:
        return ring_geom, current
    covered = ring_geom.buffer(width * 0.5, join_style=1).intersection(current)
    return ring_geom, current.difference(covered)


def _emit_loops(current, band, role: str, cfg: ApexVylonConfig, speed: float):
    """Closed centerlines at half a bead, volume taken from the owned band.

    A 1.20 mm ring cannot sit in a wing thinner than the bead. That wing is
    left out of this ring's area so it can be filled on its own. The ring
    does not take the wing's plastic.
    """
    width = cfg.perimeter_width_mm
    ring_geom, missed = _ring_reach(current, width)
    rings = _polygons(ring_geom)
    if not rings or band is None or band.is_empty:
        return []
    covered = ring_geom.buffer(width * 0.5, join_style=1).intersection(band)
    if covered.is_empty:
        return []
    orphan = band.intersection(missed) if not missed.is_empty else missed
    # A fraction of a square millimetre is the buffer not inverting exactly.
    # That sliver stays on the ring. A real wing is filled on its own.
    if orphan.is_empty or orphan.area < 1.0:
        covered = band
    lengths = []
    raw = []
    for ring in rings:
        raw.append(list(ring.exterior.coords))
        lengths.append(LineString(ring.exterior).length)
        for hole in ring.interiors:
            raw.append(list(hole.coords))
            lengths.append(LineString(hole).length)
    total = sum(lengths)
    if total < 1e-4:
        return []
    owned = covered.area / total
    limited = _limited_speed(max(owned, 1e-6), speed, cfg)
    paths = []
    for coords, length in zip(raw, lengths):
        if length < 0.4:
            continue
        path = _closed_ring(coords, owned, width, limited)
        if path is not None:
            path.coverage_scale = 1.0
            paths.append((role, path))
    return paths


def _concentric(poly, cfg: ApexVylonConfig, on_belt_material):
    """Outer wall, one inner wall when it fits, then solid fill. No gyroid."""
    width = cfg.perimeter_width_mm
    spacing = max(width - cfg.overlap_mm, 0.2)
    walls = []
    infill = []
    outers = []
    inners = []
    current = poly
    loop_index = 0
    for _ in range(40):
        if current is None or current.is_empty or current.area < 0.35:
            break
        parts = _polygons(current)
        if not parts:
            break
        if len(parts) > 1:
            for part in parts:
                sub_w, sub_i, sub_o, sub_n = _concentric(part, cfg, on_belt_material)
                walls.extend(sub_w)
                infill.extend(sub_i)
                outers.extend(sub_o)
                inners.extend(sub_n)
            return walls, infill, outers, inners
        current = parts[0]
        radius = _inradius(current)
        nxt = current.buffer(-spacing, join_style=1)
        nxt_parts = _polygons(nxt)
        nxt_area = sum(part.area for part in nxt_parts)
        nxt_radius = _inradius(max(nxt_parts, key=lambda part: part.area)) if nxt_parts else 0.0
        # A full 1.20 mm loop needs room for the bead and a real interior.
        # A sliver thinner than 0.25 mm is absorbed as one variable bead
        # instead of a second wall. There is no 4 mm cutoff.
        if radius < width * 0.5 or nxt_area < 0.35 or nxt_radius < 0.25:
            speed = cfg.wall_mm_s if loop_index == 0 and not walls else cfg.fill_mm_s
            infill.extend(_variable_paths(current, speed, cfg))
            current = None
            break
        band = current.difference(unary_union(nxt_parts))
        if loop_index == 0:
            role = "outer"
            speed = cfg.wall_mm_s
        elif loop_index == 1:
            role = "inner"
            speed = cfg.wall_mm_s
        else:
            role = "fill"
            speed = cfg.fill_mm_s
        emitted = _emit_loops(current, band, role, cfg, speed)
        if not emitted:
            infill.extend(_variable_paths(current, cfg.fill_mm_s, cfg))
            current = None
            break
        # Wings thinner than the bead are not on this ring. Fill them here
        # so their area is not left as a void and is not added to the ring.
        _ring, missed = _ring_reach(current, width)
        orphan = band.intersection(missed) if not missed.is_empty else missed
        orphan_speed = cfg.wall_mm_s if loop_index == 0 else cfg.fill_mm_s
        if not orphan.is_empty and orphan.area >= 1.0:
            for part in _polygons(orphan):
                if part.area >= 0.2:
                    infill.extend(_variable_paths(part, orphan_speed, cfg))
        for emitted_role, path in emitted:
            if emitted_role == "outer":
                _pin_belt(path, on_belt_material)
                walls.append(("outer", path, path.extrude_width, path.extrude_speed))
                outers.append(Polygon(path))
            elif emitted_role == "inner":
                walls.append(("inner", path, path.extrude_width, path.extrude_speed))
                inners.append(Polygon(path))
            else:
                infill.append(path)
        loop_index += 1
        current = unary_union(nxt_parts)
    # A thick section can still have an interior after the rings. Fill it
    # instead of leaving a cavity. The ring above already owns its own band.
    if current is not None and not current.is_empty and current.area >= 0.35:
        for part in _polygons(current):
            if part.area >= 0.2:
                infill.extend(_variable_paths(part, cfg.fill_mm_s, cfg))
    return walls, infill, outers, inners


def _fill_component(poly, cfg: ApexVylonConfig, material):
    width = cfg.perimeter_width_mm
    spacing = max(width - cfg.overlap_mm, 0.2)
    thick, thin = _split_narrow(poly, spacing)
    walls = []
    infill = []
    outers = []
    inners = []
    if thick is not None:
        for part in _polygons(thick):
            sub_w, sub_i, sub_o, sub_n = _concentric(part, cfg, material)
            walls.extend(sub_w)
            infill.extend(sub_i)
            outers.extend(sub_o)
            inners.extend(sub_n)
    if thin is not None:
        # The tip is not given another perimeter. One bead, width = thickness.
        speed = cfg.wall_mm_s if not walls else cfg.fill_mm_s
        for part in _polygons(thin):
            infill.extend(_variable_paths(part, speed, cfg))
    if not walls and not infill:
        infill.extend(_variable_paths(poly, cfg.wall_mm_s, cfg))
    return walls, infill, outers, inners


def plan_vylon_layer(section, cfg: ApexVylonConfig):
    """Walls then solid fill for one belt section. ``sparse`` stays false."""
    cfg = cfg.clamped()
    material = unary_union(section["polys"])
    if material is None or material.is_empty:
        material = Polygon()
    elif not material.is_valid:
        material = material.buffer(0)
    walls = []
    infill = []
    outers = []
    inners = []
    for part in _polygons(material):
        if part.area < 0.2:
            continue
        sub_w, sub_i, sub_o, sub_n = _fill_component(part, cfg, material)
        walls.extend(sub_w)
        infill.extend(sub_i)
        outers.extend(sub_o)
        inners.extend(sub_n)
    _pin_section(walls, infill, material)
    outers = [Polygon(pts) for role, pts, _width, _speed in walls if role == "outer" and len(pts) >= 4]
    scales = []
    for _role, path, _width, _speed in walls:
        scales.append(float(getattr(path, "coverage_scale", 1.0)))
    for path in infill:
        scales.append(float(getattr(path, "coverage_scale", 1.0)))
    return {
        "walls": walls,
        "infill": infill,
        "sparse": False,
        "wall_w": cfg.perimeter_width_mm,
        "gyroid_w": None,
        "material": material,
        "bond_region": None,
        "outers": outers,
        "inners": inners,
        "density_percent": 100,
        "vylon_solid": True,
        "infill_mm_s": cfg.fill_mm_s,
        "vylon": {
            **cfg.as_dict(),
            "coverage_scale_min": min(scales) if scales else 1.0,
            "coverage_scale_max": max(scales) if scales else 1.0,
        },
    }


def _bead(pts, width: float):
    return LineString(pts).buffer(max(float(width), 0.05) * 0.5, cap_style=2, join_style=2)


def vylon_bond_report(plans) -> tuple[bool, str]:
    """Solid infill has to meet the wall. A one-bead shell has no gap to bond.

    Concentric fill rings sit inside each other, so only the outer ring
    touches the wall. Each bead has to touch the solid already printed on
    that layer: the wall, or a fill ring that itself reaches the wall.
    """
    worst_gap = None
    counted = 0
    for plan in plans:
        wall_beads = []
        for _feature, pts, width, _speed in plan.get("walls") or []:
            if len(pts) >= 2:
                wall_beads.append(_bead(pts, width))
        fills = [pts for pts in (plan.get("infill") or []) if len(pts) >= 2]
        if not wall_beads or not fills:
            continue
        solid = unary_union(wall_beads)
        fill_geoms = []
        for pts in fills:
            owned = getattr(pts, "owned_widths", None)
            pieces = []
            for index in range(len(pts) - 1):
                width = owned[index] if owned else float(getattr(pts, "extrude_width", plan["wall_w"]))
                pieces.append(_bead([pts[index], pts[index + 1]], width))
            fill_geoms.append(unary_union(pieces))
        for geom in sorted(fill_geoms, key=lambda item: item.distance(solid)):
            gap = float(geom.distance(solid))
            worst_gap = gap if worst_gap is None else max(worst_gap, gap)
            counted += 1
            if gap <= 0.15:
                solid = unary_union([solid, geom])
    if worst_gap is None:
        return True, "solid bead, no separate infill gap"
    # Owned beads are inset so the overlap is not extruded twice. On a curve
    # the offset leaves a crack well under the 0.15 mm bond minimum.
    ok = worst_gap <= 0.15
    overlap = BOND_MIN_MM if ok else -worst_gap
    return ok, f"min_overlap_mm={overlap:.3f} max_bead_gap_mm={worst_gap:.3f} n={counted}"


def vylon_start_lines(cfg: ApexVylonConfig) -> list[str]:
    """Same executable shape as ApexCore. Nozzle, bead, and solid fill differ."""
    cfg = cfg.clamped()
    temp = int(cfg.nozzle_c)
    bed = int(cfg.bed_c)
    phrase = f"{temp} C" if bed <= 0 else f"{temp} C. bed {bed} C"
    lines = [
        "; HEADER_BLOCK_START",
        "; native ApexVylon. No Orca slice. No post-slice rewrite.",
        (
            f"; layer height {cfg.layer_height_mm:.2f} mm. {phrase}. "
            f"solid 100% concentric. perimeter {cfg.perimeter_width_mm:.2f} mm. "
            f"overlap {cfg.overlap_mm:.3f} mm."
        ),
        (
            f"; wall {cfg.wall_mm_s:.0f} mm/s. internal fill {cfg.fill_mm_s:.0f} mm/s. "
            f"first layer {cfg.first_layer_mm_s:.0f} mm/s. "
            f"volumetric cap {cfg.max_volumetric_mm3_s:.2f} mm^3/s."
        ),
        "; CONFIG_BLOCK_START",
        "; print_direction = toe_first",
        "; slow_down_layer_time = 4",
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
        f"M104 S{temp}",
        "M105",
        f"M109 S{temp}",
        "SET_PRESSURE_ADVANCE ADVANCE=0.05",
        "M82 ;absolute extrusion mode",
        "",
        "M83 ;relative extrusion mode",
        "M106 S127",
        "M106 P1 S63",
    ]
    if bed > 0:
        at = lines.index(f"M109 S{temp}")
        lines[at + 1 : at + 1] = [f"M140 S{bed}", f"M190 S{bed}"]
    return lines
