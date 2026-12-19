"""Measure sparse-infill density inside modifier volumes from finished G-code.

The 3MF is the geometry. The G-code is the evidence. This module decides
whether they agree. It does not read the slicer's own area estimate, the
toolpath's bounding box, or the requested density.

Belt G-code is machine space. A point maps back to the placed model frame
(the frame ``prepare_belt_3mf`` writes) as::

    model X = gcode X
    model Z = (gcode Y - y_mach_offset) / √2
    model Y = gcode Z - model Z

Orca keeps its locked gantry trim: -1.146 mm on ApexCore, -1.151 mm on
ApexLight. Native ApexCore does not apply that trim, so native G-code is
read with ``y_mach_offset = 0``. Passing ``engine="native"`` selects that.
A file whose header says ``native ApexCore`` or ``native ApexLight`` is
read the same way when the caller does not name an engine.

Each belt plane ``model Y + model Z = gcode Z`` is cut from the placed part
mesh and from the modifier mesh. The wall band (two 1.00 mm beads, overlap
0.230 mm, or one bead on an Extra Soft / Soft ApexCore-family shell) is
removed, and the first three belt layers are bottom shells.
What remains inside the modifier is the pad. What remains outside every
modifier is the baseline. Sparse extrusions are clipped to those polygons
in machine millimetres. The rate is deposited filament length (the E word,
which is the volume up to the constant 1.75 mm filament area) divided by
that area. A full-width wall bond is the outer 0.230 mm of the sparse
interior and is printed at the reference bead. When that band's filament
per millimetre differs from the interior it belongs to, on the pad or on
the baseline, the band is left out of that side so the reference bead does
not read as the preset. The equivalent percent is the global density times
the volume-per-area ratio, which is 26% times the multiplier ratio when
every centerline is the 26% gyroid. A layer counts only when that same layer has
both an eligible pad and an eligible outside. A pad that covers the whole
sparse interior on a layer is not compared with some other layer; that
layer is insufficient evidence and the region fails. A layer with pad area
and no pad infill still counts, at rate 0. There is no line-footprint area
and no cloud area.
"""
from __future__ import annotations

import math
import re
import tempfile
from pathlib import Path

import numpy as np
import shapely
from shapely.geometry import LineString, Polygon
from shapely.ops import polygonize, unary_union

from server.region_partition import partition_modifier_polygons


def _active_region_clock(phase_clock):
    """Return the collector only when regional profiling is on.

    ``VERTEXSLICE_PHASE_PROFILE=0`` drops the collector so this module does
    not read the timer. The collector is never copied onto the measurement.
    """
    if phase_clock is None or not getattr(phase_clock, "enabled", False):
        return None
    from server.phase_profile import clock_module

    if not clock_module().phase_profile_enabled():
        return None
    return phase_clock


def _timed(clock, key, fn, /, *args, **kwargs):
    if clock is None:
        return fn(*args, **kwargs)
    token = clock.begin(key)
    try:
        return fn(*args, **kwargs)
    finally:
        clock.end(token)

_SQRT2 = math.sqrt(2.0)
# Locked in slice_apexcore_g2b.CORE_Y_OFFSET and apex_light VS_FORCE_OFFSET.
CORE_Y_MACH_OFFSET_MM = -1.146
LIGHT_Y_MACH_OFFSET_MM = -1.151
_MATCH_ABS_PCT = 3.5


def y_mach_offset_mm(material: str | None, fallback: float | None = None) -> float:
    if material == "apex_core":
        return CORE_Y_MACH_OFFSET_MM
    if material == "apex_light":
        return LIGHT_Y_MACH_OFFSET_MM
    if fallback is not None:
        return float(fallback)
    return 0.0


def model_to_gcode(mx: float, my: float, mz: float, y_off: float) -> tuple[float, float, float]:
    """Inverse of the belt map, for tests that build G-code in model space."""
    return mx, mz * _SQRT2 + y_off, my + mz


def gcode_to_model(gx: float, gy: float, gz: float, y_off: float) -> tuple[float, float, float]:
    mz = (gy - y_off) / _SQRT2
    return gx, gz - mz, mz


def parse_sparse_segments(gcode: str, y_off: float) -> list[dict]:
    """Sparse-infill extrusions in the placed model frame."""
    segments, _grouped, _heights, _shells = _index_sparse(gcode, y_off)
    return segments


def _index_sparse(gcode: str, y_off: float):
    """One pass: sparse segments, those segments grouped by belt Z, layer order, bottom shells.

    The motion parse is the same one ``parse_sparse_segments`` has always used.
    Layer order matches ``_layer_heights`` and the shell set matches
    ``_bottom_shell_zs``. Each bucket is the list ``_segments_on`` would build
    for that rounded Z, so a later measurement does not scan the whole file again.
    """
    feature = ""
    x = y = z = e_abs = None
    absolute_xyz = True
    absolute_e = False
    segments: list[dict] = []
    grouped: dict[float, list[dict]] = {}
    z_comments: list[float] = []
    seen_z: set[float] = set()
    shell_seq: list[float] = []
    for raw in gcode.splitlines():
        zmatch = _Z_COMMENT.match(raw.strip())
        if zmatch:
            marker = round(float(zmatch.group(1)), 3)
            if not shell_seq or shell_seq[-1] != marker:
                shell_seq.append(marker)
            if marker not in seen_z:
                seen_z.add(marker)
                z_comments.append(marker)
        if raw.startswith(";TYPE:"):
            feature = raw.split(":", 1)[1].strip()
            continue
        line = raw.split(";", 1)[0].strip()
        if not line:
            continue
        head = line.split()[0]
        if head == "G90":
            absolute_xyz = True
            continue
        if head == "G91":
            absolute_xyz = False
            continue
        if head == "M82":
            absolute_e = True
            continue
        if head == "M83":
            absolute_e = False
            continue
        if head not in ("G0", "G1", "G2", "G3"):
            continue
        words: dict[str, float] = {}
        for part in line.split()[1:]:
            if len(part) > 1 and part[0] in "XYZEF":
                try:
                    words[part[0]] = float(part[1:])
                except ValueError:
                    pass
        px, py = x, y
        if absolute_xyz:
            x = words.get("X", x)
            y = words.get("Y", y)
            z = words.get("Z", z)
        else:
            if "X" in words and x is not None:
                x += words["X"]
            if "Y" in words and y is not None:
                y += words["Y"]
            if "Z" in words and z is not None:
                z += words["Z"]
        extruded = None
        if "E" in words:
            if absolute_e:
                if e_abs is None:
                    e_abs = words["E"]
                else:
                    extruded = words["E"] - e_abs
                    e_abs = words["E"]
            else:
                extruded = words["E"]
        if (
            feature != "Sparse infill"
            or extruded is None
            or extruded <= 1e-6
            or None in (px, py, x, y, z)
        ):
            continue
        mx0, my0, mz0 = gcode_to_model(px, py, z, y_off)
        mx1, my1, mz1 = gcode_to_model(x, y, z, y_off)
        length = math.hypot(mx1 - mx0, mz1 - mz0)
        if length <= 0.15:
            continue
        segment = {
            "mx0": mx0,
            "my0": my0,
            "mz0": mz0,
            "mx1": mx1,
            "my1": my1,
            "mz1": mz1,
            "mx": (mx0 + mx1) / 2,
            "my": (my0 + my1) / 2,
            "mz": (mz0 + mz1) / 2,
            "gx0": px,
            "gy0": py,
            "gx1": x,
            "gy1": y,
            "gz": z,
            "length": length,
            "e": extruded,
        }
        segments.append(segment)
        gz_key = round(float(z), 3)
        bucket = grouped.get(gz_key)
        if bucket is None:
            grouped[gz_key] = [segment]
        else:
            bucket.append(segment)
    heights = list(z_comments)
    for seg in segments:
        height = round(float(seg["gz"]), 3)
        if height not in seen_z:
            seen_z.add(height)
            heights.append(height)
    return segments, grouped, heights, set(shell_seq[:APEX_BOTTOM_SHELL_LAYERS])


def _box_volume(box: dict) -> float:
    return max(0.0, box["xmax"] - box["xmin"]) * max(0.0, box["ymax"] - box["ymin"]) * max(0.0, box["zmax"] - box["zmin"])


def _intersection_volume(a: dict, b: dict) -> float:
    dx = min(a["xmax"], b["xmax"]) - max(a["xmin"], b["xmin"])
    dy = min(a["ymax"], b["ymax"]) - max(a["ymin"], b["ymin"])
    dz = min(a["zmax"], b["zmax"]) - max(a["zmin"], b["zmin"])
    if dx <= 0 or dy <= 0 or dz <= 0:
        return 0.0
    return dx * dy * dz


# Approved ApexCore process. Not read from a toolpath and not from the
# requested density. Two 1.00 mm walls, 0.230 mm overlap, three bottom shells.
# Extra Soft and Soft on the ApexCore family use one wall; the sparse
# interior then starts one bond past the outer centerline. The outer
# centerline is half a bead in from the STL. Each further wall steps by one
# bead minus the overlap. The sparse interior starts one bond past the last
# wall centerline, where a bead of the same width overlaps that wall by 0.230.
APEX_WALL_LOOPS = 2
APEX_WALL_WIDTH_MM = 1.0
APEX_WALL_OVERLAP_MM = 0.230
APEX_BOTTOM_SHELL_LAYERS = 3
# The gyroid filler drops a region under 1.0 mm². The density splitter keeps
# pieces down to 0.5 mm², so a sliver between those two is cut out of the base
# and then not filled. This check uses the filler's cutoff. The splitter is
# left as it is.
_MIN_REGION_AREA = 1.0
_SECTION_SNAP_MM = 0.02
# Wall-bond band matches the slicer's OVERLAP. A softer element leaves this
# band at full extrusion. It is dropped from the pad measure only when its
# filament per millimetre is fuller than the pad interior.
_BOND_BAND_MM = APEX_WALL_OVERLAP_MM
_BOND_FULL_RATIO = 1.08
_Z_COMMENT = re.compile(r"^;Z:([+-]?(?:\d+\.\d*|\.\d+|\d+))")


def sparse_inset_mm(
    wall_loops: int = APEX_WALL_LOOPS,
    wall_width: float = APEX_WALL_WIDTH_MM,
    overlap: float = APEX_WALL_OVERLAP_MM,
) -> float:
    """Distance from the STL surface to the sparse interior, in machine mm."""
    if wall_loops <= 0 or wall_width <= 0:
        return 0.0
    inner_center = wall_width / 2.0 + (wall_loops - 1) * (wall_width - overlap)
    bond = wall_width - overlap
    return inner_center + bond


SPARSE_INSET_MM = sparse_inset_mm()



def _percent(value) -> float:
    if isinstance(value, str):
        return float(value.strip().rstrip("%"))
    return float(value)


def _polygonal(geom):
    if geom is None or geom.is_empty:
        return Polygon()
    kind = geom.geom_type
    if kind == "Polygon":
        return geom
    if kind == "MultiPolygon":
        return geom
    if kind == "GeometryCollection":
        parts = [part for part in geom.geoms if part.geom_type in ("Polygon", "MultiPolygon") and not part.is_empty]
        if not parts:
            return Polygon()
        return unary_union(parts)
    return Polygon()


def _poly_difference(geom, other):
    return _polygonal(geom.difference(other))


def _poly_intersection(geom, other):
    return _polygonal(geom.intersection(other))


def _ring_contains(solid, point) -> bool:
    if solid is None or solid.is_empty:
        return False
    if solid.geom_type == "MultiPolygon":
        return any(_ring_contains(part, point) for part in solid.geoms)
    if solid.geom_type != "Polygon":
        return False
    shell = Polygon(solid.exterior)
    return (not shell.is_empty) and bool(shell.contains(point))


def _assemble_faces(faces: list):
    """Solids from polygonize faces, with hole faces removed.

    A closed section is one polygon. A section with a hole comes back as the
    material ring plus the hole's interior. The hole sits inside the outer
    ring and is not part of the material, so it is dropped. A face that
    overlaps the material is subtracted. A separate solid, such as a leader,
    does not sit inside that ring and is kept.
    """
    pending = sorted((face for face in faces if face.area > 0.05), key=lambda face: face.area, reverse=True)
    kept = []
    for face in pending:
        point = face.representative_point()
        absorbed = False
        for index, solid in enumerate(kept):
            if not _ring_contains(solid, point):
                continue
            if solid.contains(point):
                kept[index] = _polygonal(solid.difference(face))
            absorbed = True
            break
        if not absorbed:
            kept.append(face)
    kept = [solid for solid in kept if solid is not None and not solid.is_empty]
    if not kept:
        return Polygon()
    return _polygonal(unary_union(kept))


def load_stl_triangles(path: Path) -> np.ndarray:
    """Triangles from a binary or ASCII STL, shape ``(n, 3, 3)``."""
    data = Path(path).read_bytes()
    if len(data) >= 84:
        count = int.from_bytes(data[80:84], "little")
        if count >= 0 and 84 + count * 50 == len(data):
            dtype = np.dtype([("normal", "<f4", (3,)), ("verts", "<f4", (3, 3)), ("attr", "<u2")])
            return np.asarray(np.frombuffer(data, dtype=dtype, offset=84, count=count)["verts"], dtype=np.float64)
    text = data.decode("utf-8", errors="replace")
    verts: list[list[float]] = []
    for line in text.splitlines():
        parts = line.split()
        if len(parts) >= 4 and parts[0] == "vertex":
            verts.append([float(parts[1]), float(parts[2]), float(parts[3])])
    if len(verts) < 3 or len(verts) % 3:
        raise ValueError(f"unreadable STL: {path}")
    return np.asarray(verts, dtype=np.float64).reshape(-1, 3, 3)


def _as_tris(tris) -> np.ndarray:
    arr = np.asarray(tris, dtype=np.float64)
    if arr.size == 0:
        return np.zeros((0, 3, 3), dtype=np.float64)
    return arr.reshape(-1, 3, 3)


def _snap_xy(point, y_off: float) -> tuple[float, float]:
    x = float(point[0])
    y = float(point[2]) * _SQRT2 + y_off
    step = _SECTION_SNAP_MM
    return (round(x / step) * step, round(y / step) * step)


def _yz_bounds(tris):
    """Per-triangle min and max of model Y + model Z.

    A belt layer is the plane ``Y + Z = gz``. A triangle whose range misses
    that plane by more than the section tolerance cannot contribute an edge,
    so each layer intersects only the triangles that reach it.
    """
    raw = _as_tris(tris)
    if raw.shape[0] == 0:
        empty = np.zeros(0, dtype=np.float64)
        return raw, empty, empty
    yz = raw[:, :, 1] + raw[:, :, 2]
    return raw, yz.min(axis=1), yz.max(axis=1)


def section_machine_polygon(tris, gz: float, y_off: float, bounds=None):
    """Belt-plane cross-section as a polygon in gcode X, Y.

    The plane is ``model Y + model Z = gz``. Machine Y is
    ``model Z * √2 + y_off``, so the polygon lines up with the G-code that
    was parsed with the same offset. Wall inset in this plane is isotropic
    millimetres.

    ``bounds`` is the ``_yz_bounds`` of this mesh. Passing it keeps the
    triangle filter from rebuilding those ranges on every layer.
    """
    if bounds is None:
        raw, lo, hi = _yz_bounds(tris)
    else:
        raw, lo, hi = bounds
    if raw.shape[0] == 0:
        return Polygon()
    gz = float(gz)
    if lo.size == 0 or gz < float(lo.min()) - 1e-6 or gz > float(hi.max()) + 1e-6:
        return Polygon()
    # The edge test below treats 1e-7 as on the plane. Keeping every triangle
    # that comes within 1e-6 leaves that test the same set of edges.
    sel = np.flatnonzero((lo <= gz + 1e-6) & (hi >= gz - 1e-6))
    if sel.size == 0:
        return Polygon()
    if sel.size != raw.shape[0]:
        raw = raw[sel]
    yz = raw[:, :, 1] + raw[:, :, 2]
    if gz < float(yz.min()) - 1e-6 or gz > float(yz.max()) + 1e-6:
        return Polygon()
    field = yz - float(gz)
    tol = 1e-7
    order = ((0, 1), (1, 2), (2, 0))
    f0 = np.stack([field[:, a] for a, _b in order], axis=1)
    f1 = np.stack([field[:, b] for _a, b in order], axis=1)
    on_plane = (np.abs(f0) <= tol) & (np.abs(f1) <= tol)
    crosses = (f0 * f1) < 0.0
    touches = (np.abs(f0) <= tol) ^ (np.abs(f1) <= tol)
    used = on_plane | crosses | touches
    if not np.any(used):
        return Polygon()
    denom = f0 - f1
    param = np.zeros_like(f0)
    np.divide(f0, denom, out=param, where=np.abs(denom) > 1e-15)
    np.clip(param, 0.0, 1.0, out=param)
    param = np.where(np.abs(f0) <= tol, 0.0, param)
    param = np.where((np.abs(f1) <= tol) & (np.abs(f0) > tol), 1.0, param)
    start = np.stack([raw[:, a, :] for a, _b in order], axis=1)
    end = np.stack([raw[:, b, :] for _a, b in order], axis=1)
    hit = start + param[..., None] * (end - start)
    lines = []
    for index in np.flatnonzero(np.any(used, axis=1)):
        points = []
        for edge in range(3):
            if on_plane[index, edge]:
                points.append(_snap_xy(start[index, edge], y_off))
                points.append(_snap_xy(end[index, edge], y_off))
            elif crosses[index, edge] or touches[index, edge]:
                points.append(_snap_xy(hit[index, edge], y_off))
        unique = []
        for point in points:
            if all((point[0] - other[0]) ** 2 + (point[1] - other[1]) ** 2 > 1e-12 for other in unique):
                unique.append(point)
        if len(unique) == 2:
            lines.append(LineString(unique))
        elif len(unique) >= 3:
            ring = unique + unique[:1]
            for left, right in zip(ring, ring[1:]):
                if (left[0] - right[0]) ** 2 + (left[1] - right[1]) ** 2 > 1e-12:
                    lines.append(LineString([left, right]))
    if not lines:
        return Polygon()
    faces = [face for face in polygonize(unary_union(lines)) if face.area > 0.05]
    geom = _assemble_faces(faces)
    if not geom.is_valid:
        geom = _polygonal(geom.buffer(0))
    return geom


def _sparse_interior(section, inset: float):
    if section is None or section.is_empty:
        return Polygon()
    solid = section if section.is_valid else _polygonal(section.buffer(0))
    if solid.is_empty:
        return Polygon()
    opened = solid.buffer(-float(inset), join_style=2, mitre_limit=2.0)
    opened = _polygonal(opened)
    if opened.is_empty or opened.area < _MIN_REGION_AREA:
        return Polygon()
    return opened


def _bottom_shell_zs(gcode: str, count: int = APEX_BOTTOM_SHELL_LAYERS) -> set[float]:
    """First ``count`` belt planes named by ``;Z:``. No marker means no shells to drop.

    The synthetic parallel-line fixture has no ``;Z:`` lines, so none of its
    layers are treated as bottom shells. Native files emit ``;Z:`` in print
    order, and the first three of those are the approved bottom shells.
    """
    found: list[float] = []
    for raw in gcode.splitlines():
        match = _Z_COMMENT.match(raw.strip())
        if not match:
            continue
        height = round(float(match.group(1)), 3)
        if not found or found[-1] != height:
            found.append(height)
        if len(found) >= count:
            break
    return set(found[:count])


def _layer_heights(gcode: str, segments: list[dict]) -> list[float]:
    heights: list[float] = []
    seen: set[float] = set()
    for raw in gcode.splitlines():
        match = _Z_COMMENT.match(raw.strip())
        if not match:
            continue
        height = round(float(match.group(1)), 3)
        if height not in seen:
            seen.add(height)
            heights.append(height)
    for seg in segments:
        height = round(float(seg["gz"]), 3)
        if height not in seen:
            seen.add(height)
            heights.append(height)
    return heights


def _segments_on(segments: list[dict], height: float) -> list[dict]:
    return [seg for seg in segments if round(float(seg["gz"]), 3) == height]


def _clipped_length(segments: list[dict], poly) -> float:
    length, _volume = _clipped_deposit(segments, poly)
    return length


def _layer_lines(segments):
    """One linestring array for every later clip of this layer.

    The coordinates, span, and E match the arrays ``_clipped_deposit`` used
    to build on every polygon of the same segments.
    """
    if not segments:
        return None
    coords = np.empty((len(segments), 2, 2), dtype=np.float64)
    spans = np.empty(len(segments), dtype=np.float64)
    extrusions = np.empty(len(segments), dtype=np.float64)
    count = 0
    for seg in segments:
        x0 = float(seg["gx0"])
        y0 = float(seg["gy0"])
        x1 = float(seg["gx1"])
        y1 = float(seg["gy1"])
        span = math.hypot(x1 - x0, y1 - y0)
        if span < 1e-9:
            continue
        coords[count, 0, 0] = x0
        coords[count, 0, 1] = y0
        coords[count, 1, 0] = x1
        coords[count, 1, 1] = y1
        spans[count] = span
        extrusions[count] = float(seg["e"])
        count += 1
    if count == 0:
        return None
    return shapely.linestrings(coords[:count]), spans[:count], extrusions[:count]


def _clipped_deposit(segments, poly, *, min_area: float = _MIN_REGION_AREA, lines=None) -> tuple[float, float]:
    """Machine path length and filament length (E) clipped to ``poly``.

    E is the deposited volume divided by the 1.75 mm filament area, so a
    ratio of E per area is a ratio of volume per area. A segment that crosses
    the polygon contributes the fraction of its E that lies inside.
    ``lines`` is the ``_layer_lines`` value for these segments.
    """
    if poly is None or poly.is_empty or poly.area < min_area:
        return 0.0, 0.0
    prepared = lines if lines is not None else _layer_lines(segments)
    if prepared is None:
        return 0.0, 0.0
    geom, spans, extrusions = prepared
    count = int(spans.shape[0])
    clipped = shapely.intersection(geom, poly)
    clipped_len = np.asarray(shapely.length(clipped), dtype=np.float64)
    frac = np.zeros(count, dtype=np.float64)
    np.divide(clipped_len, spans, out=frac, where=spans > 1e-12)
    np.clip(frac, 0.0, 1.0, out=frac)
    return float(clipped_len.sum()), float(np.dot(extrusions, frac))


def _baseline_pack(outside_geom, lines, bond, phase_clock=None) -> dict:
    """Deposits on the sparse interior outside every modifier.

    That polygon does not depend on which modifier is being scored, so each
    layer builds it once and every region adds the same numbers.
    """
    out_len, out_vol = _timed(
        phase_clock, "region_clip_s", _clipped_deposit, None, outside_geom, lines=lines
    )
    if not bond.is_empty:
        out_core = _timed(phase_clock, "region_polygon_s", _poly_difference, outside_geom, bond)
        out_band = _timed(phase_clock, "region_polygon_s", _poly_intersection, outside_geom, bond)
    else:
        out_core = outside_geom
        out_band = Polygon()
    core_area = float(out_core.area)
    if core_area >= _MIN_REGION_AREA:
        core_len, core_vol = _timed(
            phase_clock, "region_clip_s", _clipped_deposit, None, out_core, lines=lines
        )
    else:
        core_len = core_vol = 0.0
    if out_band.area >= 0.05:
        band_len, band_vol = _timed(
            phase_clock,
            "region_clip_s",
            _clipped_deposit,
            None,
            out_band,
            lines=lines,
            min_area=0.05,
        )
    else:
        band_len = band_vol = 0.0
    return {
        "area": float(outside_geom.area),
        "len": out_len,
        "vol": out_vol,
        "core_area": core_area,
        "core_len": core_len,
        "core_vol": core_vol,
        "band_len": band_len,
        "band_vol": band_vol,
    }


def _wall_bond(sparse):
    """Outer 0.230 mm of the sparse interior, where the gyroid meets the wall."""
    if sparse is None or sparse.is_empty:
        return Polygon()
    core = _polygonal(sparse.buffer(-_BOND_BAND_MM, join_style=2, mitre_limit=2.0))
    if core.is_empty:
        return sparse
    return _polygonal(sparse.difference(core))


def _model_z_span(poly, y_off: float) -> tuple[float, float] | None:
    if poly is None or poly.is_empty:
        return None
    _minx, miny, _maxx, maxy = poly.bounds
    z0 = (miny - y_off) / _SQRT2
    z1 = (maxy - y_off) / _SQRT2
    return (min(z0, z1), max(z0, z1))


def _native_gcode(gcode: str) -> bool:
    return "native ApexCore" in gcode or "native ApexLight" in gcode


def resolve_y_offset(material: str | None, fallback: float | None, engine: str | None, gcode: str) -> float:
    """Native toolpaths stay on the mesh. Orca keeps the locked gantry trim."""
    if engine == "native" or (engine is None and _native_gcode(gcode)):
        return 0.0
    return y_mach_offset_mm(material, fallback)


def _measure_region(
    gcode,
    segments,
    part_tris,
    regions,
    y_off: float,
    inset: float,
    grouped=None,
    heights=None,
    shells=None,
    phase_clock=None,
) -> list[dict]:
    """Volume per area for each modifier, one denominator definition.

    Volume is the clipped E. When a wall-bond band carries a different
    filament per millimetre than the interior beside it, that band is
    removed from the side it sits on.
    """
    if shells is None:
        shells = _bottom_shell_zs(gcode)
    if heights is None:
        heights = _layer_heights(gcode, segments)
    if grouped is None:
        grouped = {}
        for seg in segments:
            height = round(float(seg["gz"]), 3)
            bucket = grouped.get(height)
            if bucket is None:
                grouped[height] = [seg]
            else:
                bucket.append(seg)
    by_height = grouped
    part_cache: dict[float, object] = {}
    bond_cache: dict[float, object] = {}
    mod_cache: dict[tuple[int, float], object] = {}
    clock = phase_clock
    part_bounds = _timed(clock, "region_section_s", _yz_bounds, part_tris)
    mod_bounds = [_timed(clock, "region_section_s", _yz_bounds, region["triangles"]) for region in regions]

    def part_at(height: float):
        if height not in part_cache:
            section = _timed(
                clock,
                "region_section_s",
                section_machine_polygon,
                part_tris,
                height,
                y_off,
                part_bounds,
            )
            part_cache[height] = _timed(clock, "region_polygon_s", _sparse_interior, section, inset)
        return part_cache[height]

    def bond_at(height: float):
        if height not in bond_cache:
            bond_cache[height] = _timed(clock, "region_polygon_s", _wall_bond, part_at(height))
        return bond_cache[height]

    def mod_at(index: int, height: float):
        key = (index, height)
        if key not in mod_cache:
            mod_cache[key] = _timed(
                clock,
                "region_section_s",
                section_machine_polygon,
                regions[index]["triangles"],
                height,
                y_off,
                mod_bounds[index],
            )
        return mod_cache[key]

    prepared_layers = []
    for height in heights:
        if height in shells:
            continue
        sparse = part_at(height)
        if sparse.is_empty:
            continue
        mod_sections = [mod_at(other, height) for other in range(len(regions))]
        # Disjoint sections come back as the same list. Only a real contact
        # replaces a polygon, and the baseline still subtracts the original
        # meshes so the shared area is not scored as outside.
        owned_sections, _layer_partition = partition_modifier_polygons(mod_sections, regions)
        outside_geom = sparse
        for section in mod_sections:
            if section is None or section.is_empty:
                continue
            outside_geom = _timed(clock, "region_polygon_s", _poly_difference, outside_geom, section)
        layer_segments = by_height.get(height, [])
        prepared_layers.append(
            (
                height,
                sparse,
                mod_sections,
                owned_sections,
                outside_geom,
                layer_segments,
                _timed(clock, "region_clip_s", _layer_lines, layer_segments),
                bond_at(height),
            )
        )
    # Outside every modifier is the same polygon on a layer. Score it once.
    baseline_cache: dict[float, dict] = {}

    measured = []
    for index, region in enumerate(regions):
        area_in = 0.0
        len_in = 0.0
        vol_in = 0.0
        area_core = 0.0
        len_core = 0.0
        vol_core = 0.0
        len_bond = 0.0
        vol_bond = 0.0
        area_out = 0.0
        len_out = 0.0
        vol_out = 0.0
        area_out_core = 0.0
        len_out_core = 0.0
        vol_out_core = 0.0
        len_out_bond = 0.0
        vol_out_bond = 0.0
        layers = 0
        full_cover = 0
        priority_absorbed = 0
        z_vals: list[float] = []
        segment_count = 0
        for height, sparse, mod_sections, owned_sections, outside_geom, layer_segments, lines, bond in prepared_layers:
            raw_section = mod_sections[index]
            owned_section = owned_sections[index]
            if owned_section is raw_section:
                inside = _timed(clock, "region_polygon_s", _poly_intersection, sparse, raw_section)
                absorbed_here = False
            else:
                raw_inside = _timed(clock, "region_polygon_s", _poly_intersection, sparse, raw_section)
                inside = _timed(clock, "region_polygon_s", _poly_intersection, sparse, owned_section)
                absorbed_here = raw_inside.area >= _MIN_REGION_AREA and inside.area < _MIN_REGION_AREA
            if absorbed_here:
                priority_absorbed += 1
            inside_ok = inside.area >= _MIN_REGION_AREA
            outside_ok = outside_geom.area >= _MIN_REGION_AREA
            if inside_ok and not outside_ok:
                # This layer has a pad and no outside on the same section.
                # Another layer's field is not a baseline for it.
                full_cover += 1
                layers += 1
                span = _model_z_span(inside, y_off)
                if span is not None:
                    z_vals.extend(span)
                continue
            if not inside_ok or not outside_ok:
                continue
            layers += 1
            area_in += float(inside.area)
            clipped, deposited = _timed(
                clock, "region_clip_s", _clipped_deposit, layer_segments, inside, lines=lines
            )
            len_in += clipped
            vol_in += deposited
            base = baseline_cache.get(height)
            if base is None:
                base = _baseline_pack(outside_geom, lines, bond, phase_clock=clock)
                baseline_cache[height] = base
            area_out += base["area"]
            len_out += base["len"]
            vol_out += base["vol"]
            if not bond.is_empty:
                core = _timed(clock, "region_polygon_s", _poly_difference, inside, bond)
                band = _timed(clock, "region_polygon_s", _poly_intersection, inside, bond)
            else:
                core = inside
                band = Polygon()
            if core.area >= _MIN_REGION_AREA:
                area_core += float(core.area)
                core_len, core_vol = _timed(
                    clock, "region_clip_s", _clipped_deposit, layer_segments, core, lines=lines
                )
                len_core += core_len
                vol_core += core_vol
            if band.area >= 0.05:
                band_len, band_vol = _timed(
                    clock,
                    "region_clip_s",
                    _clipped_deposit,
                    layer_segments,
                    band,
                    lines=lines,
                    min_area=0.05,
                )
                len_bond += band_len
                vol_bond += band_vol
            if base["core_area"] >= _MIN_REGION_AREA:
                area_out_core += base["core_area"]
                len_out_core += base["core_len"]
                vol_out_core += base["core_vol"]
            len_out_bond += base["band_len"]
            vol_out_bond += base["band_vol"]
            if clipped > 0:
                minx, miny, maxx, maxy = inside.bounds
                segment_count += sum(
                    1
                    for seg in layer_segments
                    if minx <= (float(seg["gx0"]) + float(seg["gx1"])) / 2.0 <= maxx
                    and miny <= (float(seg["gy0"]) + float(seg["gy1"])) / 2.0 <= maxy
                )
            span = _model_z_span(inside, y_off)
            if span is not None:
                z_vals.extend(span)
        def _density_ratio():
            ratio = None
            if (
                full_cover == 0
                and area_in >= _MIN_REGION_AREA
                and area_out >= _MIN_REGION_AREA
                and len_out > 0
                and vol_out > 0
            ):
                def _apart(vol_a, len_a, vol_b, len_b) -> bool:
                    if min(len_a, len_b) <= 1.0 or vol_a <= 0 or vol_b <= 0:
                        return False
                    rate_a = vol_a / len_a
                    rate_b = vol_b / len_b
                    return rate_a > rate_b * _BOND_FULL_RATIO or rate_b > rate_a * _BOND_FULL_RATIO

                pad_apart = _apart(vol_bond, len_bond, vol_core, len_core)
                base_apart = _apart(vol_out_bond, len_out_bond, vol_out_core, len_out_core)
                use_core = (
                    (pad_apart or base_apart)
                    and len_core > 1.0
                    and area_core >= _MIN_REGION_AREA
                    and vol_core > 0
                    and len_out_core > 1.0
                    and area_out_core >= _MIN_REGION_AREA
                    and vol_out_core > 0
                )
                if use_core:
                    ratio = (vol_core / area_core) / (vol_out_core / area_out_core)
                else:
                    ratio = (vol_in / area_in) / (vol_out / area_out)
            return ratio

        ratio = _timed(clock, "region_verdict_s", _density_ratio)
        measured.append(
            {
                "area_in": area_in,
                "len_in": len_in,
                "area_out": area_out,
                "len_out": len_out,
                "layers": layers,
                "full_cover": full_cover,
                "priority_absorbed": priority_absorbed,
                "z_vals": z_vals,
                "segments": segment_count,
                "ratio": ratio,
            }
        )
    return measured


def analyze_regions(
    gcode: str,
    *,
    regions: list[dict],
    part_bounds: dict,
    global_density_pct: float,
    y_off: float,
    part_tris=None,
    wall_inset_mm: float | None = None,
    phase_clock=None,
) -> dict:
    """Compare each modifier's sparse infill with the rest of the part.

    ``part_tris`` is the placed part mesh. Without it there is no geometry
    to measure, and the region is not verified.
    ``phase_clock`` collects spans for the caller. It is not stored on the
    returned measurement.
    """
    clock = _active_region_clock(phase_clock)
    segments, grouped, heights, shells = _timed(clock, "region_parse_s", _index_sparse, gcode, y_off)
    inset = SPARSE_INSET_MM if wall_inset_mm is None else float(wall_inset_mm)
    if part_tris is None:
        rows = [
            {
                "area_in": 0.0,
                "len_in": 0.0,
                "area_out": 0.0,
                "len_out": 0.0,
                "layers": 0,
                "full_cover": 0,
                "z_vals": [],
                "segments": 0,
                "ratio": None,
            }
            for _region in regions
        ]
    else:
        rows = _measure_region(
            gcode,
            segments,
            part_tris,
            regions,
            y_off,
            inset,
            grouped=grouped,
            heights=heights,
            shells=shells,
            phase_clock=clock,
        )

    def _accept():
        accepted = []
        for region, row in zip(regions, rows):
            requested = _percent(region["density"])
            absorbed_only = (
                int(row.get("priority_absorbed") or 0) > 0
                and row["area_in"] < _MIN_REGION_AREA
                and row["layers"] == 0
            )
            if absorbed_only:
                # The pad's section was real and a higher-priority modifier
                # owns all of it. That is the prescription, not a missing pad.
                measured = None
                verified, reason = True, "exclusive area assigned to a higher-priority modifier"
            else:
                measured = None if row["ratio"] is None else global_density_pct * row["ratio"]
                verified, reason = _verdict(
                    measured,
                    requested,
                    global_density_pct,
                    row["area_in"],
                    row["area_out"],
                    row["len_out"],
                    full_cover=row.get("full_cover", 0),
                )
            overlap = _intersection_volume(region, part_bounds)
            volume = _box_volume(region)
            z_vals = row["z_vals"]
            accepted.append(
                {
                    "id": region.get("id"),
                    "requested_pct": region["density"],
                    "measured_pct": None if measured is None else round(measured, 2),
                    "method": "deposit" if measured is not None else "none",
                    "spacing_mm": None,
                    "base_spacing_mm": None,
                    "length_mm": round(row["len_in"], 2),
                    "base_length_mm": round(row["len_out"], 2),
                    "length_pct": None if measured is None else round(measured, 2),
                    "area_in_mm2": round(row["area_in"], 2),
                    "area_out_mm2": round(row["area_out"], 2),
                    "overlap_mm3": round(overlap, 1),
                    "overlap_fraction": round(overlap / volume, 3) if volume else 0.0,
                    "layers": row["layers"],
                    "z_min_mm": None if not z_vals else round(min(z_vals), 2),
                    "z_max_mm": None if not z_vals else round(max(z_vals), 2),
                    "segments": row["segments"],
                    "verified": verified,
                    "reason": reason,
                }
            )
        return accepted

    reports = _timed(clock, "region_verdict_s", _accept)
    return {
        "prepared": len(regions),
        "verified": sum(1 for item in reports if item["verified"]),
        "global_density_pct": global_density_pct,
        "base_segments": len(segments),
        "regions": reports,
    }


def _verdict(
    measured: float | None,
    requested: float,
    global_pct: float,
    area_in: float,
    area_out: float,
    length_out: float,
    full_cover: int = 0,
) -> tuple[bool, str]:
    if full_cover:
        return False, (
            f"pad covers the sparse interior on {full_cover} layers; "
            "no same-layer baseline"
        )
    if area_in < _MIN_REGION_AREA:
        return False, "no sparse interior inside the modifier"
    if area_out < _MIN_REGION_AREA or length_out <= 0 or measured is None:
        return False, "no base sparse infill to compare against"
    tol = max(_MATCH_ABS_PCT, 0.15 * requested)
    err = abs(measured - requested)
    gap = abs(requested - global_pct)
    if err > tol:
        return False, f"measured {measured:.1f}% vs requested {requested:.0f}% (limit {tol:.1f} points)"
    if gap >= 2 and abs(measured - global_pct) < 0.45 * gap:
        return False, f"measured {measured:.1f}% stayed near the global {global_pct:.0f}% instead of {requested:.0f}%"
    return True, "measured density matches the requested preset"


def format_region_failure(report: dict) -> str:
    lines = [
        f"{report['verified']} of {report['prepared']} modifier regions changed the sparse infill to the requested preset.",
    ]
    for region in report["regions"]:
        if region["verified"]:
            continue
        depth = ""
        if region["z_min_mm"] is not None:
            depth = f", model Z {region['z_min_mm']}–{region['z_max_mm']} mm across {region['layers']} layers"
        lines.append(
            f"region {region['id']}: requested {region['requested_pct']}% "
            f"measured {region['measured_pct']}% ({region['reason']}); "
            f"overlap {region['overlap_fraction']:.0%} of the modifier box{depth}"
        )
    lines.append("Refusing to return G-code that does not show those modifiers.")
    return " ".join(lines)


def attach_region_placement(stats: dict, prep_meta: dict) -> None:
    """Remember a belt placement so verification can skip a second prepare.

    The measurement still reads the placed solid and the modifier meshes.
    It does not read the slicer's density estimate. Callers that omit this
    leave verification to prepare the 3MF itself.
    """
    stl = prep_meta.get("placed_main_stl")
    if not stl or prep_meta.get("placed_modifiers") is None or not prep_meta.get("placed_main_bounds"):
        return
    stats["_region_placement"] = {
        "placed_main_stl": stl,
        "placed_main_bounds": prep_meta.get("placed_main_bounds"),
        "placed_modifiers": prep_meta.get("placed_modifiers"),
    }


def _load_placement(meta: dict):
    """Copy placed triangles out of a prepare result."""
    part_tris = np.array(load_stl_triangles(meta["placed_main_stl"]), dtype=np.float64, copy=True)
    regions = []
    for mod in meta.get("placed_modifiers") or []:
        copied = dict(mod)
        copied["triangles"] = [tuple(tuple(float(v) for v in point) for point in tri) for tri in mod.get("triangles") or []]
        regions.append(copied)
    return part_tris, regions, meta["placed_main_bounds"]


def verify_sliced_regions(
    model_path: Path,
    gcode: str,
    *,
    material: str | None,
    global_density_pct: float,
    print_direction: str = "toe_first",
    belt_insole_place: bool = True,
    y_offset_fallback: float | None = None,
    engine: str | None = None,
    placement: dict | None = None,
    phase_clock=None,
) -> dict:
    """Place the 3MF the same way the slice did, then measure each modifier.

    ``placement`` is the meta from the prepare that already fed the slicer.
    When it is missing, this prepares again. Either way the G-code is scored
    against the placed meshes, not against the toolpath's own report.

    ``phase_clock`` receives the regional spans. The measurement dict stays
    free of timing, so a reused placement compares equal to a fresh prepare.
    """
    from server.threemf_modifiers import prepare_belt_3mf

    clock = _active_region_clock(phase_clock)
    ready = (
        placement is not None
        and placement.get("placed_main_stl")
        and Path(placement["placed_main_stl"]).is_file()
        and placement.get("placed_modifiers") is not None
        and placement.get("placed_main_bounds")
    )

    def _load():
        if ready:
            return _load_placement(placement)
        direction = "toe_first" if material == "apex_core" else print_direction
        with tempfile.TemporaryDirectory(prefix="region_infill_") as tmp:
            _dest, meta = prepare_belt_3mf(
                Path(model_path),
                dest_dir=Path(tmp),
                print_direction=direction,
                place=belt_insole_place,
            )
            # Read the placed solid before this directory is removed. Modifier
            # triangles are already in memory on the meta dict; copy them so the
            # verdict does not keep a path into the temp dir.
            return _load_placement(meta)

    part_tris, regions, part_bounds = _timed(clock, "region_load_s", _load)
    if not regions:
        return {
            "prepared": 0,
            "verified": 0,
            "global_density_pct": global_density_pct,
            "base_segments": 0,
            "regions": [],
        }
    return analyze_regions(
        gcode,
        regions=regions,
        part_bounds=part_bounds,
        global_density_pct=global_density_pct,
        y_off=resolve_y_offset(material, y_offset_fallback, engine, gcode),
        part_tris=part_tris,
        wall_inset_mm=_one_wall_inset_mm(material, global_density_pct),
        phase_clock=clock,
    )


def _one_wall_inset_mm(material: str | None, density_percent: float) -> float | None:
    """Sparse inset for a one-wall shell. None keeps the two-wall constant.

    Medium and harder, and ApexLight at every hardness, return None so the
    measurement uses ``SPARSE_INSET_MM`` exactly as before.
    """
    import sys

    root = Path(__file__).resolve().parents[1]
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
    from validation.apex_insole_densities import shell_wall_loops

    if shell_wall_loops(material, density_percent) >= APEX_WALL_LOOPS:
        return None
    return sparse_inset_mm(1)
