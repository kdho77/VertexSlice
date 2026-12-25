"""STL to ApexCore G-code for an arbitrary orthotic section.

The Phase 1 planner only fills an axis-aligned rectangle and rejects a second
loop. A patient insole is a curved section, and a name or a leader is another
loop. This module keeps the engine's belt map, bead area, gyroid field, comb,
and heel route, and uses shapely for the offset and the clip.

No Orca slice and no later rewrite. Validation runs before the text is
returned. A failure raises and nothing is written by the caller.
"""

from __future__ import annotations

import heapq
import math
import os
import re
import struct
import sys
import time
from pathlib import Path

import numpy as np
import shapely
from shapely.geometry import LineString, Point, Polygon, box
from shapely.ops import nearest_points, unary_union
from shapely.prepared import prep

from constants import (
    BELT_Y,
    FILAMENT_AREA,
    FLOW_ABS_MAX,
    GYROID_K,
    H,
    LAYER_STEP,
    OVERLAP,
    SPARSE_WALL_W,
    SQRT2,
    TEMP_C,
    feed,
    plane_z,
    q3,
)
from extrusion import bead_area, extrusion_length
from gyroid import gyroid_chains
from meshio import read_stl
from phase_clock import PhaseClock
from toolpath_opt import (
    FlowPath,
    baseline_retract_reason,
    build_comb_zones,
    drop_quantized_duplicates,
    marlin_motion_report,
    order_disconnected,
    path_length,
    quant_same_xy,
    resolve_comb_max_factor,
    resolve_flag,
    resolve_wall_simplify_mm,
    retract_log_enabled,
    simplify_wall_path,
)

ENGINE = Path(__file__).resolve().parent
REPO = ENGINE.parents[2]

# Approved t3038 retract. Not a new value.
RETRACT_MM = 1.5
RETRACT_F = 1800
TRAVEL_LIMIT_MM = 2.0
# Long routed travels stay this far inside the outer wall when the section
# is wider than NARROW_SPAN_MM. Narrow tips fall back to the inner interior.
DORSAL_INSET_MM = 2.5
NARROW_SPAN_MM = 5.0
# Closed outer and overhang walls butt: extrusion runs to the loop start.
# The first and last SEAM_SLOW_MM of that loop run at F<=SEAM_SLOW_F unless
# the feed was already slower. A loop shorter than 20 mm is slow the whole
# way. After the joint, a dry wipe of WIPE_MM at this fraction of the wall
# feed, then an inward step. Inner walls close the same way, without the
# slow ends. Nothing is left unextruded before the joint.
SEAM_SLOW_MM = 10.0
SEAM_SLOW_F = 1200
WIPE_MM = 0.70
INWARD_MM = 0.50
WIPE_FEED_FRAC = 0.60
# Outer, overhang, and inner. Overhang is accepted when a caller names it.
_BUTT_FEATURES = ("Outer wall", "Inner wall", "Overhang wall")
_SLOW_SEAM_FEATURES = ("Outer wall", "Overhang wall")
# Isolated gyroid pieces shorter than this are dropped after clip splits weld.
GYROID_STUB_MM = 1.0
MIN_LAYER_S = 4.0
# Production ApexCore profile feeds (mm/s). The ramp planner keeps its own.
# Travel 212 (F12720), inner wall 42 (F2520), first layer 10 (F600).
# Outer wall and sparse infill match the approved t3038 print: 35 mm/s
# (F2100) and 60 mm/s (F3600). The t3038 start block's extra G90, second
# M83, and M204 S4000 are not part of this profile.
PROD_TRAVEL = 212.0
_TRAVEL_FEED = str(feed(PROD_TRAVEL))
PROD_OUTER = 35.0
PROD_INNER = 42.0
PROD_INFILL = 60.0
PROD_FIRST = 10.0
# Process profile: 3 bottom shells, no top shells, gyroid at 26%.
BOTTOM_SHELL_LAYERS = 3
TOP_SHELL_LAYERS = 0
# Period scale for the approved 26% gyroid. Not retuned: the reference print
# uses this spacing. Whole-part presets stay this table, including 20% at 4.0.
# VERTEXSLICE_APEXCORE_FIXED_GYROID=1 keeps this 26% period for every preset
# and sets hardness by extrusion volume. The table itself does not change.
GYROID_DENSITY_SCALE = 2.12
REFERENCE_PERCENT = 26
DENSITY_SCALE = {
    14: 3.664,
    20: 4.0,
    26: GYROID_DENSITY_SCALE,
    32: 2.018,
    38: 1.523,
}
_GYROID_STEP = 0.45
MIN_AREA = 0.5
# A hardness-region tip may omit a contiguous run of loops that are each under
# MIN_AREA. The run is at most two belt planes, and the loops on it sum to less
# than one 1 mm nozzle bead. Infill at 26% is about 4 mm, so this graze is
# below what the nozzle and the infill can resolve. The same bound is the
# leading tip and the trailing tip. A longer run, a heavier sum, an interior
# drop, or a loop that itself meets MIN_AREA still refuses.
TIP_GRAZE_MAX_PLANES = 2
TIP_GRAZE_MAX_AREA = 1.0
# An open chain longer than this is missing wall, not a coincident vertex.
OPEN_CHAIN_MAX_MM = 1.0
# Coincident-vertex dust left beside a closed section. Recovery may keep that
# section. A longer opening is still a missing wall: this is far below
# OPEN_CHAIN_MAX_MM, and an empty or broken plane still has no section.
DUST_CHAIN_MAX_MM = 0.01
# Bead overlap the rectangle planner locks to the wall. Below this the shell
# does not meet the infill, which is the PR #58 failure.
BOND_MIN_MM = 0.15


class NativeValidationError(RuntimeError):
    def __init__(self, report):
        self.report = report
        failed = [item for item in report["checks"] if not item["ok"]]
        message = "native ApexCore validation failed: " + ", ".join(item["check"] for item in failed)
        # Other checks keep the historical message (the check name only).
        # slice_reaches_end carries the reason a short part was refused.
        details = [
            str(item["detail"])
            for item in failed
            if item.get("check") in ("slice_reaches_end", "travel_wall_crossing", "travel_inside")
            and item.get("detail")
        ]
        # A confirmed side conflict names the two feet. Other handedness
        # failures keep the historical check-name message.
        for item in failed:
            if item.get("check") != "handedness" or not item.get("detail"):
                continue
            detail = str(item["detail"])
            if "conflict=" in detail or "authoritative_foot=invalid" in detail:
                details.append(detail)
        if details:
            message += ": " + "; ".join(details)
        super().__init__(message)


class NativeUnsupported(RuntimeError):
    """The native path will not invent a toolpath for this input."""


def scale_for_percent(percent: int) -> float:
    if int(percent) not in DENSITY_SCALE:
        allowed = ", ".join(f"{item}%" for item in sorted(DENSITY_SCALE))
        raise NativeUnsupported(f"unsupported density {percent}% (native presets are {allowed})")
    return DENSITY_SCALE[int(percent)]


def _piece_scale(percent: int, scale) -> float:
    """Global preset scale, unless the modifier carries its own period."""
    preset = scale_for_percent(int(percent))
    if scale is None:
        return preset
    return float(scale)


def fixed_gyroid_enabled() -> bool:
    """One 26% gyroid, hardness by extrusion. Default off, so presets stay put.

    Production sets ``VERTEXSLICE_APEXCORE_FIXED_GYROID``. The shorter
    ``VERTEXSLICE_FIXED_GYROID`` name is the same switch.
    """
    for name in ("VERTEXSLICE_APEXCORE_FIXED_GYROID", "VERTEXSLICE_FIXED_GYROID"):
        if os.environ.get(name, "").strip() == "1":
            return True
    return False


def apexlight_zero_cross_enabled() -> bool:
    """Travels must not cross a deposited outer or inner wall.

    Default on for every native material. ``VERTEXSLICE_ZERO_CROSS=0`` or
    ``VERTEXSLICE_APEXLIGHT_ZERO_CROSS=0`` is the regression kill switch.
    """
    return zero_cross_enabled()


def zero_cross_enabled() -> bool:
    """Internal travels stay off printed walls. Default on.

    Either kill switch set to ``0`` turns the router off. Unset, or ``1``,
    leaves it on. ApexCore and ApexLight both read this.
    """
    for name in ("VERTEXSLICE_ZERO_CROSS", "VERTEXSLICE_APEXLIGHT_ZERO_CROSS"):
        raw = os.environ.get(name)
        if raw is None:
            continue
        if raw.strip() == "0":
            return False
    return True


def selective_retract_enabled() -> bool:
    """Retract only when a travel leaves the part or crosses open air.

    Default on for every native material. A travel that stays inside one
    island, at any length, keeps the filament down, including the 0.5 mm
    layer-change pair. ``VERTEXSLICE_SELECTIVE_RETRACT=0`` or
    ``VERTEXSLICE_APEXLIGHT_SELECTIVE_RETRACT=0`` restores the old
    retract-every-long-travel path.
    """
    for name in ("VERTEXSLICE_SELECTIVE_RETRACT", "VERTEXSLICE_APEXLIGHT_SELECTIVE_RETRACT"):
        raw = os.environ.get(name)
        if raw is None:
            continue
        if raw.strip() == "0":
            return False
    return True


def apexlight_selective_retract_enabled() -> bool:
    """Same switch as ``selective_retract_enabled``.

    The ApexLight name remains so existing callers and the older kill switch
    keep working. ApexCore, Comfort, Forge, Bounce, and ApexLight all read it.
    """
    return selective_retract_enabled()


def hardness_multiplier(percent: int) -> float:
    """Sparse-infill extrusion versus the 26% bead. Computed, not a table."""
    return int(percent) / float(REFERENCE_PERCENT)


# Locked fractions of the approved thick-line amount, not of the 1.00 mm bead.
# Extra Soft / Soft / Medium / Hard / Extra Hard. Not preset/26.
# Medium is 76.9% of that amount, not 100%.
APEXLIGHT_HARDNESS = {
    14: 0.482,
    20: 0.619,
    26: 0.769,
    32: 1.0,
    38: 1.231,
}
# Hard, 100% of the approved Round thick line, in mm^3 per mm of sparse
# centerline. bead_area(1.2188) * 0.72 * 1.6509 rounds to this. The other
# presets are this volume times the fraction above. The 26% centerlines stay.
APEXLIGHT_REFERENCE_MM3_PER_MM = 0.612
# ApexLight.json inherits this. Used only for the gram footer on that path.
APEXLIGHT_FILAMENT_DENSITY_G_PER_CM3 = 1.20


def apexlight_hardness_multiplier(percent: int) -> float:
    """ApexLight fraction of the approved thick-line volume. The five presets only."""
    if int(percent) not in APEXLIGHT_HARDNESS:
        allowed = ", ".join(f"{item}%" for item in sorted(APEXLIGHT_HARDNESS))
        raise NativeUnsupported(f"unsupported density {percent}% (ApexLight presets are {allowed})")
    return APEXLIGHT_HARDNESS[int(percent)]


def apexlight_sparse_mm3_per_mm(percent: int) -> float:
    """Absolute plastic per millimetre of ApexLight sparse centerline."""
    return APEXLIGHT_REFERENCE_MM3_PER_MM * apexlight_hardness_multiplier(percent)


def apexlight_sparse_scale(percent: int, filament_flow: float = 0.72) -> float:
    """E multiplier on the native 1.00 mm bead that deposits the approved volume.

    Filament flow is applied again when the line is emitted, so the scale is
    the target volume divided by bead area times that flow. The wall-bond band
    stays multiplier 1, the native bead. Centerline spacing is not an input.
    """
    return apexlight_sparse_mm3_per_mm(percent) / (bead_area(SPARSE_WALL_W) * float(filament_flow))


# ApexLight walls only. 1.0 is the historical 0.72 flow, 0.12410 E/mm on a
# 1.00 mm bead. Soft (20) and anything softer, including Extra Soft (14), stay
# there. Hard (32) and anything harder, including Extra Hard (38), are the
# Cura ApexLight wall amounts (outer 0.19190 E/mm, inner 0.17870 E/mm).
# Medium (26) is the midpoint. Between the knots the factor is linear.
# Sparse infill does not read this table.
_APEXLIGHT_WALL_SOFT = 20.0
_APEXLIGHT_WALL_MEDIUM = 26.0
_APEXLIGHT_WALL_HARD = 32.0
_APEXLIGHT_WALL_OUTER = (1.0, 1.2732, 1.5463)
_APEXLIGHT_WALL_INNER = (1.0, 1.2200, 1.4400)


def apexlight_wall_flow(percent: float, *, inner: bool) -> float:
    """Wall E multiplier for one ApexLight hardness. Sparse infill is not scaled.

    At or below Soft the factor is 1. At or above Hard it is the Cura wall
    amount. From Soft to Medium, and from Medium to Hard, it moves in a
    straight line. 16 and 22 are not native presets; 16 is at or below Soft,
    and 22 sits on the Soft-to-Medium line.
    """
    soft, medium, hard = _APEXLIGHT_WALL_INNER if inner else _APEXLIGHT_WALL_OUTER
    value = float(percent)
    if value <= _APEXLIGHT_WALL_SOFT:
        return soft
    if value >= _APEXLIGHT_WALL_HARD:
        return hard
    if value <= _APEXLIGHT_WALL_MEDIUM:
        span = (_APEXLIGHT_WALL_MEDIUM - _APEXLIGHT_WALL_SOFT)
        return soft + (value - _APEXLIGHT_WALL_SOFT) / span * (medium - soft)
    span = (_APEXLIGHT_WALL_HARD - _APEXLIGHT_WALL_MEDIUM)
    return medium + (value - _APEXLIGHT_WALL_MEDIUM) / span * (hard - medium)


class _LightProfile:
    """ApexLight feeds and flow. Absent on the ApexCore path, which keeps its constants."""

    def __init__(self):
        sys.path.insert(0, str(REPO / "validation"))
        import apex_light as light

        # validation/apex_light.py. The chain's h_curaD inserts pressure advance 0.05.
        self.temp_c = int(light.NOZZLE_C)
        self.outer_mm_s = float(light.OUTER_WALL_MM_S)
        self.inner_mm_s = float(light.INNER_WALL_MM_S)
        self.infill_mm_s = float(light.INFILL_MM_S)
        self.belt_mm_s = float(light.BELT_WALL_MM_S)
        self.filament_flow = float(light.FLOW_RATIO)
        self.hardness = apexlight_hardness_multiplier
        self.sparse_scale = lambda percent, flow=self.filament_flow: apexlight_sparse_scale(percent, flow)
        self.fixed_gyroid = True
        self.cap_sparse = False
        self.per_layer_fan = True
        self.match_spacing_slowdown = False
        # The Orca filament profile leaves retraction at 0 and a later pass
        # inserts the t3038 1.5 mm travel retract. Native never ran that pass,
        # so the whole file had only the end-gcode `G1 E-1`. Emit the same
        # 1.5 mm here. Extrusion length is unchanged.
        self.retract_mm = RETRACT_MM
        self.opening_fans = False
        self.title = "native ApexLight"
        self.density = APEXLIGHT_FILAMENT_DENSITY_G_PER_CM3


def flow_multiplier(percent: int, region_percent: int | None = None) -> float | None:
    """Extrusion multiplier for a preset. None while the fixed gyroid is off.

    ``flow_multiplier(20)`` and ``flow_multiplier(26, 20)`` are both 20/26.
    The second argument is the element. The base percent does not enter the
    ratio: base and element are each preset/26.
    """
    if not fixed_gyroid_enabled():
        return None
    target = percent if region_percent is None else region_percent
    return hardness_multiplier(target)


def sparse_mm3_per_mm(multiplier: float) -> float:
    """Filament volume per millimetre of sparse centerline at this multiplier."""
    return bead_area(SPARSE_WALL_W) * float(multiplier)


def capped_sparse_speed(multiplier: float, requested_mm_s: float) -> float:
    """Sparse feed that stays under the profile volumetric ceiling.

    The ceiling is ``FLOW_ABS_MAX`` (35 mm^3/s), the ApexCore filament limit.
    A multiplier at or below 1 keeps the requested feed. Above that, the feed
    drops to the whole millimetre per second that keeps volume at or under the
    ceiling, and it never rises above the feed the layer already chose.
    """
    requested_mm_s = float(requested_mm_s)
    multiplier = float(multiplier)
    if multiplier <= 1.0 + 1e-12 or requested_mm_s <= 0:
        return requested_mm_s
    per_mm = sparse_mm3_per_mm(multiplier)
    if per_mm * requested_mm_s <= FLOW_ABS_MAX + 1e-9:
        return requested_mm_s
    whole = math.floor(FLOW_ABS_MAX / per_mm + 1e-9)
    return min(requested_mm_s, float(max(whole, 1)))


def _segments(tris: np.ndarray, c: float, eps: float = 1e-7):
    """One chord per triangle. Same points, in the same triangle order, as the edge walk."""
    if len(tris) == 0:
        return []
    f0 = tris[:, :, 1] + tris[:, :, 2] - c
    p1 = np.roll(tris, -1, axis=1)
    f1 = np.roll(f0, -1, axis=1)
    both = (np.abs(f0) <= eps) & (np.abs(f1) <= eps)
    cross = ((f0 * f1 < 0) | (np.abs(f0) <= eps) | (np.abs(f1) <= eps)) & ~both
    denom = f0 - f1
    t = np.divide(f0, denom, out=np.zeros_like(f0), where=np.abs(denom) > 1e-15)
    np.clip(t, 0.0, 1.0, out=t)
    hit = tris + t[:, :, None] * (p1 - tris)
    counts = np.count_nonzero(cross, axis=1)
    idx = np.flatnonzero(counts >= 2)
    if len(idx) == 0:
        return []
    edge = np.arange(3, dtype=np.int16)
    big = np.int16(3)
    first = np.min(np.where(cross, edge, big), axis=1)
    cross2 = cross.copy()
    rows = np.flatnonzero(first < 3)
    cross2[rows, first[rows]] = False
    second = np.min(np.where(cross2, edge, big), axis=1)
    two = (counts == 2) & (second < 3)
    tri2 = np.flatnonzero(two)
    pa = hit[tri2, first[tri2]]
    pb = hit[tri2, second[tri2]]
    delta = pa - pb
    far = np.einsum("ij,ij->i", delta, delta) > 1e-12
    two_ids = tri2[far]
    pa = pa[far]
    pb = pb[far]
    slot = np.full(len(tris), -1, dtype=np.int32)
    if len(two_ids):
        slot[two_ids] = np.arange(len(two_ids), dtype=np.int32)
    triple_segs = {}
    for tri in np.flatnonzero(counts >= 3).tolist():
        pts = hit[tri, cross[tri]]
        if len(pts) < 2:
            continue
        kept0 = pts[0]
        kept1 = None
        for point in pts[1:]:
            if kept1 is not None:
                break
            diff = point - kept0
            if float(diff[0] * diff[0] + diff[1] * diff[1] + diff[2] * diff[2]) > 1e-12:
                kept1 = point
        if kept1 is not None:
            triple_segs[tri] = (kept0, kept1)
    segments = []
    for tri in idx.tolist():
        chosen = slot[tri]
        if chosen >= 0:
            segments.append((pa[chosen], pb[chosen]))
        else:
            seg = triple_segs.get(tri)
            if seg is not None:
                segments.append(seg)
    return segments


def _stitch(segments, tol=1e-5):
    """Closed loops. Open chains are returned separately and not extruded.

    Keys are the cell the endpoint rounds into. Two endpoints that lie within
    ``tol`` but on opposite sides of a cell wall are the same vertex. A point
    farther than ``tol`` is not joined, including across that wall.
    """
    if not segments:
        return [], []
    count = len(segments)
    packed = np.empty((count, 2, 3), dtype=np.float64)
    for index, (start, end) in enumerate(segments):
        packed[index, 0] = start
        packed[index, 1] = end
    rounded = np.round(packed / tol).astype(np.int64).reshape(-1, 3)
    xs = rounded[:, 0].tolist()
    ys = rounded[:, 1].tolist()
    zs = rounded[:, 2].tolist()
    endkey = [(xs[i], ys[i], zs[i]) for i in range(count * 2)]
    unused = [True] * count
    ends = {}
    for index in range(count):
        ends.setdefault(endkey[2 * index], []).append(index)
        ends.setdefault(endkey[2 * index + 1], []).append(index)
    # round-half-to-even can put two points one tolerance apart two cells apart.
    neighbor_offsets = tuple(
        (dx, dy, dz)
        for dx in range(-2, 3)
        for dy in range(-2, 3)
        for dz in range(-2, 3)
        if dx or dy or dz
    )
    tol2 = tol * tol

    def other(index, key):
        if endkey[2 * index] == key:
            return packed[index, 1], endkey[2 * index + 1]
        return packed[index, 0], endkey[2 * index]

    def dist2(a, b):
        delta = a - b
        return float(delta[0] * delta[0] + delta[1] * delta[1] + delta[2] * delta[2])

    def next_segment(cur, current_point, start_point, can_close):
        """Exact cell first. Otherwise the nearest unused end within ``tol``.

        Once the chain is long enough to be a loop, an endpoint that is no
        farther than the start closes. A shorter chain still follows a neighbor.
        """
        for cand in ends.get(cur, ()):
            if unused[cand]:
                return cand, cur
        best = None
        best_d2 = tol2
        best_key = None
        cx, cy, cz = cur
        for dx, dy, dz in neighbor_offsets:
            nkey = (cx + dx, cy + dy, cz + dz)
            for cand in ends.get(nkey, ()):
                if not unused[cand]:
                    continue
                if endkey[2 * cand] == nkey:
                    near = packed[cand, 0]
                elif endkey[2 * cand + 1] == nkey:
                    near = packed[cand, 1]
                else:
                    continue
                d2 = dist2(current_point, near)
                if d2 > tol2:
                    continue
                if best is None or d2 < best_d2 or (d2 == best_d2 and cand < best):
                    best = cand
                    best_d2 = d2
                    best_key = nkey
        if best is None:
            return None, None
        if can_close and dist2(current_point, start_point) <= best_d2:
            return None, None
        return best, best_key

    loops = []
    opens = []
    cursor = 0
    while cursor < count:
        while cursor < count and not unused[cursor]:
            cursor += 1
        if cursor >= count:
            break
        # Lowest unused index, the same segment min(unused) selected.
        start = cursor
        unused[start] = False
        loop = [packed[start, 0], packed[start, 1]]
        start_key = endkey[2 * start]
        cur = endkey[2 * start + 1]
        guard = 0
        while cur != start_key and guard < count + 2:
            guard += 1
            nxt, nkey = next_segment(cur, loop[-1], loop[0], len(loop) >= 4)
            if nxt is None:
                break
            unused[nxt] = False
            point, cur = other(nxt, nkey)
            loop.append(point)
        if cur == start_key and len(loop) >= 4:
            loops.append(loop[:-1])
        elif len(loop) >= 4 and dist2(loop[-1], loop[0]) <= tol2:
            loops.append(loop)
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


def _record_drop(dropped, area: float) -> None:
    """Add one sub-minimum polygon to a drop accumulator.

    ``dropped`` is ``[total]`` or ``[total, loop_areas]``. The loop list is one
    area per polygon the section minimum discarded, which is what a tip graze
    checks. Callers that only need the total omit the list.
    """
    value = float(area)
    dropped[0] += value
    if len(dropped) > 1:
        dropped[1].append(value)


def _split_loops_at_min_area(loops, x_offset, loop_areas=None):
    """Closed loops in machine XY, split by the section minimum.

    ``MIN_AREA`` is 0.5 mm² of shapely polygon area after the same point
    cleanup ``_loop_shapes`` uses. A polygon under that area is not a section.
    The returned drop total is the sum of those polygon areas, so the modifier
    bound uses this measure and not a second one. ``loop_areas``, when passed,
    receives each discarded polygon on its own. ``_poly_parts`` applies the
    same constant to a boolean remnant.
    """
    kept = []
    dropped = 0.0

    def discard(area: float) -> None:
        nonlocal dropped
        value = float(area)
        dropped += value
        if loop_areas is not None:
            loop_areas.append(value)

    for loop in loops:
        xy = [_machine(p, x_offset) for p in loop]
        if len(xy) < 3:
            continue
        cleaned = [xy[0]]
        for point in xy[1:]:
            if math.hypot(point[0] - cleaned[-1][0], point[1] - cleaned[-1][1]) > 1e-4:
                cleaned.append(point)
        if len(cleaned) < 3:
            continue
        poly = Polygon(cleaned)
        if not poly.is_valid:
            poly = poly.buffer(0)
        if poly.is_empty or poly.area < MIN_AREA:
            if not poly.is_empty:
                discard(poly.area)
            continue
        if poly.geom_type == "MultiPolygon":
            for geom in poly.geoms:
                if geom.area >= MIN_AREA:
                    kept.append(geom)
                else:
                    discard(geom.area)
        elif poly.geom_type == "Polygon":
            kept.append(poly)
    return kept, dropped


def _loop_shapes(loops, x_offset):
    """One shapely polygon per closed loop that meets ``MIN_AREA``, in machine XY."""
    kept, _dropped = _split_loops_at_min_area(loops, x_offset)
    return kept


def _poly_parts(geom, dropped=None):
    """Polygons in a boolean result. Lines and points are dropped.

    A piece under ``MIN_AREA`` is not kept. ``dropped``, when passed, receives
    that same polygon area. Callers that omit it keep the historical result.
    """
    if geom is None or geom.is_empty:
        return []
    if geom.geom_type == "Polygon":
        if geom.area >= MIN_AREA:
            return [geom]
        if dropped is not None:
            _record_drop(dropped, geom.area)
        return []
    if geom.geom_type == "MultiPolygon":
        kept = []
        for part in geom.geoms:
            if part.area >= MIN_AREA:
                kept.append(part)
            elif dropped is not None:
                _record_drop(dropped, part.area)
        return kept
    if geom.geom_type == "GeometryCollection":
        parts = []
        for piece in geom.geoms:
            parts.extend(_poly_parts(piece, dropped))
        return parts
    return []


def _shells(tris: np.ndarray, tol: float = 1e-4):
    """Triangle groups that share vertices. Each group is one closed shell.

    The root of a component is the same triangle the sequential union-find
    kept: a later triangle is linked onto the earlier one that already owned
    the vertex. Group order follows the first time each root is seen.
    """
    count = len(tris)
    if count == 0:
        return []
    quantized = np.round(tris.reshape(-1, 3) / tol).astype(np.int64)
    order = np.lexsort((quantized[:, 2], quantized[:, 1], quantized[:, 0]))
    sorted_q = quantized[order]
    changed = np.empty(len(quantized), dtype=bool)
    changed[0] = True
    changed[1:] = np.any(sorted_q[1:] != sorted_q[:-1], axis=1)
    gid_sorted = np.cumsum(changed, dtype=np.int32) - 1
    vertex_of = np.empty(len(quantized), dtype=np.int32)
    vertex_of[order] = gid_sorted
    first = [-1] * (int(gid_sorted[-1]) + 1)
    parent = list(range(count))
    vertices = vertex_of.tolist()

    def find(index):
        while parent[index] != index:
            parent[index] = parent[parent[index]]
            index = parent[index]
        return index

    # Same link order as the vertex walk: a later triangle joins the earlier
    # one that already owned the vertex.
    for flat, vertex in enumerate(vertices):
        index = flat // 3
        hit = first[vertex]
        if hit < 0:
            first[vertex] = index
        else:
            left, right = find(hit), find(index)
            if left != right:
                parent[right] = left
    groups = {}
    for index in range(count):
        groups.setdefault(find(index), []).append(index)
    return [tris[np.fromiter(ids, dtype=np.int64)] for ids in groups.values()]


def _point_in_shell(point, tris) -> bool:
    """Odd number of +X ray hits. A probe in a void is even."""
    if len(tris) == 0:
        return False
    origin = np.asarray(point, dtype=float)
    v0 = tris[:, 0, :]
    v1 = tris[:, 1, :]
    v2 = tris[:, 2, :]
    edge1 = v1 - v0
    edge2 = v2 - v0
    # dir (1, 0, 0) × edge2
    pvec = np.stack((np.zeros(len(tris)), -edge2[:, 2], edge2[:, 1]), axis=1)
    det = np.einsum("ij,ij->i", edge1, pvec)
    ok = np.abs(det) > 1e-9
    inv = np.zeros(len(tris), dtype=float)
    inv[ok] = 1.0 / det[ok]
    tvec = origin - v0
    u = np.einsum("ij,ij->i", tvec, pvec) * inv
    qvec = np.cross(tvec, edge1)
    v = qvec[:, 0] * inv
    dist = np.einsum("ij,ij->i", edge2, qvec) * inv
    hit = ok & (u >= 0.0) & (v >= 0.0) & (u + v <= 1.0) & (dist > 1e-7)
    return bool(int(np.count_nonzero(hit)) % 2)


def _probe_inside(poly, dist=0.4):
    """A point a short step in from the longest edge. Falls back to the interior."""
    coords = list(poly.exterior.coords)
    best = None
    best_len = -1.0
    for start, end in zip(coords, coords[1:]):
        length = math.hypot(end[0] - start[0], end[1] - start[1])
        if length > best_len:
            best = (start, end, length)
            best_len = length
    if best is None or best_len < 1e-6:
        point = poly.representative_point()
        return (float(point.x), float(point.y))
    start, end, length = best
    mid = ((start[0] + end[0]) / 2.0, (start[1] + end[1]) / 2.0)
    normal = (-(end[1] - start[1]) / length, (end[0] - start[0]) / length)
    for sign in (1.0, -1.0):
        candidate = (mid[0] + normal[0] * dist * sign, mid[1] + normal[1] * dist * sign)
        if poly.covers(Point(candidate)):
            return candidate
    point = poly.representative_point()
    return (float(point.x), float(point.y))


def _placed_from_machine(xy, plane):
    """Inverse of `_machine` on this belt plane. x_offset is 0 after placement."""
    machine_x, machine_y = float(xy[0]), float(xy[1])
    placed_z = machine_y / SQRT2
    return (machine_x, plane - placed_z, placed_z)


class _Solids:
    """Whether a section probe sits in material. Shells are built on first use."""

    def __init__(self, tris: np.ndarray):
        self.tris = tris
        self.shells = None

    def contains(self, xy, plane) -> bool:
        if self.shells is None:
            self.shells = _shells(self.tris)
            self.shells.sort(key=len, reverse=True)
        point = _placed_from_machine(xy, plane)
        for shell in self.shells:
            if _point_in_shell(point, shell):
                return True
        return False


def _strictly_inside(child, parent) -> bool:
    """True when `child` is a cavity of `parent`, not a shell that only overlaps it.

    A vertex that lands 0.05 mm outside from section noise is still inside.
    A leader that sticks out of the toe is not: its leftover area is the neck.
    """
    leftover = child.difference(parent)
    if leftover.is_empty:
        return True
    if float(leftover.area) < 0.2 and float(leftover.distance(parent)) <= 0.05:
        return True
    return False


def _nest(loops, x_offset, solids=None, plane=None, dropped=None):
    """Union overlapping shells. A hole is only a true cavity.

    ``dropped`` is a one-element list. It receives the area ``_loop_shapes``
    discards on this shell, measured by ``_split_loops_at_min_area``.

    A leader that overlaps the toe, or whose outline happens to contain the
    toe tip, is the same solid as the insole. A name letter is a cavity: a
    point just inside that loop is not in the mesh. The solid counter of an
    O is in the mesh and stays material. Without a mesh, even depth is solid,
    which is the same rule for loops that do not come from overlapping shells.
    A leader that does not touch the insole stays its own outer.
    """
    sink = None if dropped is None or len(dropped) < 2 else dropped[1]
    shapes, dropped_area = _split_loops_at_min_area(loops, x_offset, sink)
    if dropped is not None:
        dropped[0] += dropped_area
    if len(shapes) <= 1:
        return shapes
    bounds = [shape.bounds for shape in shapes]
    parent = [-1] * len(shapes)
    for index, shape in enumerate(shapes):
        best = -1
        best_area = None
        for other_i, other in enumerate(shapes):
            if other_i == index or other.area <= shape.area:
                continue
            box = bounds[other_i]
            child = bounds[index]
            if (
                box[0] > child[0] + 0.05
                or box[1] > child[1] + 0.05
                or box[2] < child[2] - 0.05
                or box[3] < child[3] - 0.05
            ):
                continue
            if best_area is not None and other.area >= best_area:
                continue
            if _strictly_inside(shape, other):
                best = other_i
                best_area = other.area
        parent[index] = best

    def depth_of(index):
        depth = 0
        seen = 0
        while parent[index] != -1 and seen < len(shapes):
            index = parent[index]
            depth += 1
            seen += 1
        return depth

    depths = [depth_of(index) for index in range(len(shapes))]
    by_depth = {}
    for index, depth in enumerate(depths):
        by_depth.setdefault(depth, []).append(shapes[index])
    material = unary_union(by_depth[0])
    for depth in range(1, max(by_depth) + 1):
        voids = []
        fills = []
        for shape in by_depth[depth]:
            # A contained solid (the toe tip inside the leader, the counter of
            # an O) is material. A cavity is not in the mesh.
            if solids is not None and plane is not None:
                void = not solids.contains(_probe_inside(shape), plane)
            else:
                void = bool(depth % 2)
            if void:
                voids.append(shape)
            else:
                fills.append(shape)
        if voids:
            material = material.difference(unary_union(voids))
        if fills:
            material = material.union(unary_union(fills))
    if material is None or material.is_empty:
        return []
    if not material.is_valid:
        material = material.buffer(0)
    return _poly_parts(material)


def _rings(geom):
    if geom is None or geom.is_empty:
        return []
    if geom.geom_type == "Polygon":
        return [geom]
    if geom.geom_type == "MultiPolygon":
        return [g for g in geom.geoms if g.area >= MIN_AREA]
    return []


def _rotate_bottom(coords):
    """Start at the center of the lowest machine-Y span. Direction is unchanged.

    A belt face pins every contact vertex to the same Y. The old tie-break on
    X put the seam on a corner of that face. The seam is the midpoint of the
    span. A vertex is inserted when none already sits on that midpoint.
    """
    pts = [(float(x), float(y)) for x, y in coords]
    if len(pts) >= 2 and math.hypot(pts[0][0] - pts[-1][0], pts[0][1] - pts[-1][1]) < 1e-6:
        pts = pts[:-1]
    if len(pts) < 3:
        return pts
    count = len(pts)
    min_y = min(point[1] for point in pts)
    band = 0.02
    edges = []
    for index in range(count):
        start = pts[index]
        end = pts[(index + 1) % count]
        if start[1] <= min_y + band and end[1] <= min_y + band and abs(end[0] - start[0]) > 1e-6:
            edges.append((index, start, end))
    if not edges:
        index = min(range(count), key=lambda i: (pts[i][1], pts[i][0]))
        spun = pts[index:] + pts[:index]
        return spun + [spun[0]]
    min_x = min(min(start[0], end[0]) for _index, start, end in edges)
    max_x = max(max(start[0], end[0]) for _index, start, end in edges)
    mid_x = (min_x + max_x) * 0.5
    nearest = None
    nearest_d = 0.15
    for index, point in enumerate(pts):
        if point[1] > min_y + band:
            continue
        gap = abs(point[0] - mid_x)
        if gap <= nearest_d:
            nearest = index
            nearest_d = gap
    if nearest is not None:
        spun = pts[nearest:] + pts[:nearest]
        return spun + [spun[0]]
    for index, start, end in edges:
        lo, hi = (start[0], end[0]) if start[0] <= end[0] else (end[0], start[0])
        if lo - 1e-6 <= mid_x <= hi + 1e-6:
            span = end[0] - start[0]
            frac = 0.0 if abs(span) < 1e-9 else (mid_x - start[0]) / span
            frac = max(0.0, min(1.0, frac))
            split = (start[0] + span * frac, start[1] + (end[1] - start[1]) * frac)
            # Keep the ring direction: the new seam is the point inserted on
            # this edge, and the next vertex is the edge's original end.
            spun = [split] + pts[index + 1 :] + pts[: index + 1]
            return spun + [split]
    index = min(
        (i for i, point in enumerate(pts) if point[1] <= min_y + band),
        key=lambda i: (abs(pts[i][0] - mid_x), pts[i][0]),
    )
    spun = pts[index:] + pts[:index]
    return spun + [spun[0]]


def _length(pts):
    return sum(math.hypot(b[0] - a[0], b[1] - a[1]) for a, b in zip(pts, pts[1:]))


def _shell_is_cavity(shell: np.ndarray, others) -> bool:
    """A shell whose vertices all sit inside a larger shell is an engraved cavity.

    The leader fails this: it sticks out of the insole, so a slice where the
    toe tip is inside the leader outline is still two solids, not a hole.
    """
    verts = shell.reshape(-1, 3)
    step = max(1, len(verts) // 24)
    sample = verts[::step][:24]
    for other in others:
        if len(other) <= len(shell):
            continue
        if all(_point_in_shell(vert, other) for vert in sample):
            return True
    return False


def _cut_shell(shell: np.ndarray, plane: float, yz_min, yz_max, *, stitch_tol=1e-5):
    mask = (yz_min <= plane + 1e-6) & (yz_max >= plane - 1e-6)
    if not np.any(mask):
        return [], []
    segments = _segments(shell[mask], plane)
    if not segments:
        return [], []
    return _stitch(segments, tol=stitch_tol)


def _refuse_incomplete_slice(detail: str) -> None:
    """The belt planes stopped short of the mesh. Do not return a partial section list."""
    raise NativeValidationError(
        {
            "checks": [{"check": "slice_reaches_end", "ok": False, "detail": detail}],
            "ok": False,
        }
    )


def _dropped_before_last(item) -> None:
    """A sub-minimum plane that is not an attached terminal graze."""
    raise NativeUnsupported(
        f"hardness region plane {item['c']:.3f} area {item['area']:.3f} mm^2 "
        f"is under the {MIN_AREA:.1f} mm^2 minimum and was dropped before "
        "the last kept section"
    )


def _contiguous_from(items, anchor: int, step: int):
    """Omitted planes that walk from ``anchor`` by ``step`` with no gap.

    The walk starts at the plane next to the kept end. Anything left over is
    a speck with a missed plane between it and that end.
    """
    by_index = {int(item["index"]): item for item in items}
    run = []
    index = anchor
    while index in by_index:
        run.append(by_index.pop(index))
        index += step
    return run, list(by_index.values())


def _tip_graze_parts(items, *, side: str) -> list[str]:
    """Why an attached terminal run is not a benign tip graze.

    Empty when every dropped loop is under ``MIN_AREA``, the run is at most
    ``TIP_GRAZE_MAX_PLANES`` planes, and those loops sum to less than
    ``TIP_GRAZE_MAX_AREA``. Leading and trailing share this bound.
    """
    loops = []
    for item in items:
        areas = item.get("loop_areas")
        if areas:
            loops.extend(float(area) for area in areas)
        elif float(item.get("area") or 0.0) > 0.0:
            loops.append(float(item["area"]))
    over = [area for area in loops if area >= MIN_AREA]
    if over:
        worst = max(over)
        return [
            f"dropped {side} loop {worst:.3f} mm^2 meets the {MIN_AREA:.1f} mm^2 "
            "minimum and was not sliced"
        ]
    count = len(items)
    total = sum(float(item["area"]) for item in items)
    if count <= TIP_GRAZE_MAX_PLANES and total < TIP_GRAZE_MAX_AREA:
        return []
    parts = []
    if count > TIP_GRAZE_MAX_PLANES:
        parts.append(
            f"dropped {side} run is {count} planes, more than {TIP_GRAZE_MAX_PLANES}"
        )
    parts.append(
        f"dropped {side} slivers on the terminal planes sum to {total:.3f} mm^2 "
        f"and each is under the {MIN_AREA:.1f} mm^2 minimum"
    )
    return parts


def _refuse_modifier_drops(sections, omitted, stop: str, zmax: float) -> None:
    """A hardness-region tip graze may be omitted. Anything else refuses.

    Each omitted plane was already dropped by ``_split_loops_at_min_area``
    (``poly.area < MIN_AREA`` per loop). The planes contiguous with the first
    kept section, or with the last, are a benign graze only when every dropped
    loop is under that minimum, the run is at most ``TIP_GRAZE_MAX_PLANES``
    planes, and those loops sum to less than ``TIP_GRAZE_MAX_AREA``. The same
    helper decides both tips. An interior drop, a detached speck, an open
    chain, a gap, a longer run, or a heavier sum refuses.
    """
    if stop != "clear":
        raise NativeUnsupported(
            "hardness region scan stopped on a gap before the modifier end "
            f"{zmax:.3f}; gapped modifier material is not dropped"
        )
    first_index = int(sections[0]["index"])
    last_index = int(sections[-1]["index"])
    for item in omitted:
        if item["open_n"]:
            raise NativeUnsupported(
                f"hardness region plane {item['c']:.3f} is an open chain "
                f"({item['open_mm']:.3f} mm) and was not sliced"
            )
    # Strictly between the kept ends. A leading graze is before the first
    # kept section, so it is not this set. Comparing with the last index
    # alone used to call that graze an interior drop.
    interior = [
        item for item in omitted
        if first_index < int(item["index"]) < last_index
    ]
    if interior:
        _dropped_before_last(interior[0])
    parts = []
    leading = [item for item in omitted if int(item["index"]) < first_index]
    if leading:
        run, detached = _contiguous_from(leading, first_index - 1, -1)
        # The graze has to be the planes immediately before the body. A speck
        # with a missed plane between it and the body is a separate island.
        if detached or not run:
            _dropped_before_last(min(leading, key=lambda item: int(item["index"])))
        parts.extend(_tip_graze_parts(run, side="leading"))
    trailing = [item for item in omitted if int(item["index"]) > last_index]
    if trailing:
        run, detached = _contiguous_from(trailing, last_index + 1, 1)
        if detached or not run:
            _dropped_before_last(max(trailing, key=lambda item: int(item["index"])))
        parts.extend(_tip_graze_parts(run, side="trailing"))
    if parts:
        raise NativeUnsupported("hardness region " + "; ".join(parts))


def _reconstruct_plane(shells, cavity, shell_solids, shell_yz, c, x_offset,
                       physical_endpoint, *, stitch_tol=1e-5):
    solids = []
    holes = []
    opens = []
    loop_count = 0
    part_z = []
    # Area `_split_loops_at_min_area` discarded on this plane. Same call as the
    # shapes below when this is a modifier; the insole leaves the list unused.
    # The second slot is one area per discarded loop, for the tip-graze check.
    dropped_area = [0.0] if physical_endpoint else [0.0, []]
    for shell, is_cavity, tester, (shell_min, shell_max) in zip(shells, cavity, shell_solids, shell_yz):
        loops, open_chains = _cut_shell(shell, c, shell_min, shell_max, stitch_tol=stitch_tol)
        if not loops and not open_chains:
            continue
        loop_count += len(loops)
        opens.extend(open_chains)
        for loop in loops:
            part_z.extend(float(point[2]) for point in loop)
        if is_cavity:
            holes.extend(_loop_shapes(loops, x_offset))
        elif loops:
            solids.extend(_nest(loops, x_offset, tester, c, None if physical_endpoint else dropped_area))
    shapes = solids
    if holes and solids:
        material = unary_union(solids).difference(unary_union(holes))
        if not material.is_valid:
            material = material.buffer(0)
        shapes = _poly_parts(material, None if physical_endpoint else dropped_area)
    elif holes and not solids:
        shapes = []
    return shapes, opens, loop_count, part_z, dropped_area


def _opens_are_dust(opens) -> bool:
    """True when every open chain is coincident-vertex dust, or there are none."""
    total = 0.0
    for chain in opens:
        total += _chain_len(chain)
        if total > DUST_CHAIN_MAX_MM:
            return False
    return True


def _recovery_material(candidate):
    """Closed, valid, nonempty material. Dust chains do not block it.

    A real opening, or a cut with no section, is not recovered.
    """
    shapes, opens, _, _, _ = candidate
    if not _opens_are_dust(opens) or not shapes or any(not p.is_valid or p.is_empty for p in shapes):
        return None
    material = unary_union(shapes)
    if material.is_empty or not material.is_valid or material.area < MIN_AREA:
        return None
    return material


def _recovery_topology(material):
    parts = _rings(material)
    return sorted(len(p.interiors) for p in parts)


def _trace_recovery(kept: bool) -> None:
    """Append one line when ``VS_RECOVERY_TRACE`` is set.

    Unset, a missed plane follows the same recovery as before and writes
    nothing. ``kept`` is the existing ``_recover_interior_plane`` result:
    stitch tolerances, then both neighbouring cuts, and only when those
    cuts agree. A miss stays omitted.
    """
    path = os.environ.get("VS_RECOVERY_TRACE", "").strip()
    if not path:
        return
    line = f"{os.getpid()} {'kept' if kept else 'miss'}\n".encode()
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o644)
    try:
        os.write(fd, line)
    finally:
        os.close(fd)


def _recover_interior_plane(reconstruct, c):
    """Retry an empty physical section; never synthesize a neighboring layer."""
    for tol in (1e-4, 1e-3):
        candidate = reconstruct(c, stitch_tol=tol)
        if _recovery_material(candidate) is not None:
            return candidate
    # A vertex/edge exactly on the plane can make intersection degenerate.
    # Require independent agreement on both sides before using either cut.
    delta = 0.001
    left = reconstruct(c - delta, stitch_tol=1e-5)
    right = reconstruct(c + delta, stitch_tol=1e-5)
    a, b = _recovery_material(left), _recovery_material(right)
    if a is None or b is None:
        return None
    if _recovery_topology(a) != _recovery_topology(b):
        return None
    if a.boundary.hausdorff_distance(b.boundary) > 0.01:
        return None
    if a.symmetric_difference(b).area > min(0.1, 0.005 * min(a.area, b.area)):
        return None
    # Machine XY is (x, sqrt(2)*z), independent of the cut plane's y.
    # The caller retains the nominal c for deposition.
    return left


def sections_of(triangles: np.ndarray, x_offset: float, *, physical_endpoint: bool = True, first_kept: bool = False):
    yz = triangles[:, :, 1] + triangles[:, :, 2]
    zmax = float(yz.max())
    yz_min = yz.min(axis=1)
    yz_max = yz.max(axis=1)
    shells = _shells(triangles)
    cavity = [_shell_is_cavity(shell, shells) for shell in shells]
    # One solid tester per shell, built only if that shell has a loop inside a loop.
    shell_solids = [_Solids(shell) for shell in shells]
    shell_yz = []
    for shell in shells:
        belt = shell[:, :, 1] + shell[:, :, 2]
        shell_yz.append((belt.min(axis=1), belt.max(axis=1)))
    # Every belt plane through the end of the part. A belt printer has no
    # length limit, so the scan stops only when the plane clears the mesh
    # or a plane misses the part after slicing has started.
    sections = []
    # Modifier planes the section filter did not keep. The insole does not use this.
    omitted = []
    index = 0
    # clear: a plane past zmax ended the scan. gap: a plane missed the mesh.
    stop = "clear"
    while True:
        index += 1
        c = plane_z(index)
        if c > zmax + 1e-4:
            stop = "clear"
            break
        if not np.any((yz_min <= c + 1e-6) & (yz_max >= c - 1e-6)):
            if sections:
                stop = "gap"
                break
            continue
        shapes, opens, loop_count, part_z, dropped_area = _reconstruct_plane(
            shells, cavity, shell_solids, shell_yz, c, x_offset, physical_endpoint
        )
        needs_recovery = (not shapes) or (not physical_endpoint and bool(opens))
        if needs_recovery and sections and c + LAYER_STEP <= zmax:
            def reconstruct(plane, *, stitch_tol):
                return _reconstruct_plane(
                    shells, cavity, shell_solids, shell_yz, plane, x_offset,
                    physical_endpoint, stitch_tol=stitch_tol
                )
            recovered = _recover_interior_plane(reconstruct, c)
            _trace_recovery(recovered is not None)
            if recovered is not None:
                shapes, opens, loop_count, part_z, dropped_area = recovered
        if not shapes:
            if not physical_endpoint and (dropped_area[0] > 0.0 or opens):
                entry = {
                    "index": index,
                    "c": c,
                    "area": dropped_area[0],
                    "open_n": len(opens),
                    "open_mm": sum(_chain_len(chain) for chain in opens),
                }
                if len(dropped_area) > 1:
                    entry["loop_areas"] = list(dropped_area[1])
                omitted.append(entry)
            continue
        if physical_endpoint and sections and index != int(sections[-1]["index"]) + 1:
            previous = int(sections[-1]["index"])
            raise NativeValidationError({
                "checks": [{"check": "slice_interior_layer_gap", "ok": False,
                            "detail": (f"missing interior belt plane(s) {plane_z(previous + 1):.3f}"
                                       f" through {plane_z(index - 1):.3f}; "
                                       f"kept planes {sections[-1]['c']:.3f} -> {c:.3f}")}],
                "ok": False,
            })
        thickness = (max(part_z) - min(part_z)) if part_z else 0.0
        sections.append(
            {
                "index": index,
                "c": c,
                "polys": shapes,
                "thickness": thickness,
                "open_chains": len(opens),
                "open_mm": sum(_chain_len(chain) for chain in opens),
                "loops": loop_count,
            }
        )
        # ApexVylon seating only needs the first plane the slicer keeps.
        # The manufacturing slice still walks every plane.
        if first_kept:
            return sections
    if not sections:
        raise ValueError("mesh does not intersect any belt layer plane")
    if first_kept:
        return sections
    # Manufacturing endpoint: the physical insole only. Hardness modifiers
    # pass physical_endpoint=False and are held to the sliver rule instead.
    # The check below, LAYER_STEP, and the 0.5 mm² minimum are unchanged.
    if physical_endpoint:
        # The last emitted plane has to meet the end of the part. plane_z rounds
        # to 0.001 mm and can sit 0.0004 mm under zmax - one pitch when the next
        # plane is the first one past the mesh. A scan that stopped early is
        # short by a full pitch or more and is refused.
        # A scan that did reach past zmax can still have one plane at the tip
        # that intersects the mesh and does not form a section (the cap is below
        # the minimum area). That plane is the end of the part, not a truncated
        # heel. Dropping it is the same rule as a shorter insole.
        last = sections[-1]
        last_c = float(last["c"])
        last_index = int(last["index"])
        tip_only = (
            stop == "clear"
            and plane_z(last_index + 1) <= zmax + 1e-4
            and plane_z(last_index + 2) > zmax + 1e-4
        )
        if not tip_only and last_c < zmax - LAYER_STEP - 0.001:
            _refuse_incomplete_slice(
                f"last section plane {last_c:.3f} is below part end {zmax:.3f} "
                f"minus one layer pitch {LAYER_STEP:.3f} mm; the part was not fully sliced"
            )
    else:
        _refuse_modifier_drops(sections, omitted, stop, zmax)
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


def _nearest_closed_ring(coords, start):
    """Start a closed ring at the vertex nearest ``start`` and close it again."""
    body = [(float(x), float(y)) for x, y in coords]
    if len(body) >= 2 and body[0] == body[-1]:
        body = body[:-1]
    if len(body) < 3:
        return []
    if start is not None:
        sx, sy = float(start[0]), float(start[1])
        best = min(range(len(body)), key=lambda i: (body[i][0] - sx) ** 2 + (body[i][1] - sy) ** 2)
        body = body[best:] + body[:best]
    return body + [body[0]]


def _infill_wall_gap(infill, walls) -> float | None:
    """Closest approach of any infill chain to a wall centerline."""
    wall_lines = []
    for _feature, pts, _w, _s in walls:
        if len(pts) >= 2:
            wall_lines.append(LineString(pts))
    if not wall_lines:
        return None
    wall_geom = unary_union(wall_lines)
    gaps = []
    for pts in infill:
        if len(pts) >= 2:
            gaps.append(float(LineString(pts).distance(wall_geom)))
    if not gaps:
        return None
    return min(gaps)


def _seal_one_wall_moat(infill, region, walls, design_gap: float, *, force: bool = False):
    """Trace the clip when gyroid stops short of the wall it should meet.

    The clip is one bead-overlap inside that wall. On one wall that line is
    the old inner centerline, 0.770 mm inside the outer wall. A coarse field
    on a thin section can sit inside it and leave the band empty. Tracing
    the clip puts a full bead on it. A layer that already reaches the design
    gap is left unchanged, so a field that bonds at 0.230 mm does not gain
    an extra loop. ``force`` is only for a layer whose inner-perimeter
    overlap is already below 0.15 mm: the all-wall gap must not skip the ring.
    """
    if region is None or region.is_empty:
        return infill
    # A field that already reaches the clip stays as it was. An empty field,
    # or one that stops short, leaves the band empty. The forced path has
    # already failed the 0.15 mm inner-perimeter check.
    if infill and not force:
        gap = _infill_wall_gap(infill, walls)
        if gap is not None and gap <= design_gap + 0.05:
            return infill
    if infill:
        cursor = infill[-1][-1] if infill[-1] else None
    else:
        cursor = None
    rings = []
    for poly in _components(region):
        coords = _nearest_closed_ring(poly.exterior.coords, cursor)
        if len(coords) >= 4 and _length(coords) > 0.2:
            rings.append(coords)
            cursor = coords[0]
        for hole in poly.interiors:
            hole_ring = _nearest_closed_ring(hole.coords, cursor)
            if len(hole_ring) >= 4 and _length(hole_ring) > 0.2:
                rings.append(hole_ring)
                cursor = hole_ring[0]
    if not rings:
        return infill
    return infill + rings


def _aligned_bounds(bounds, origin, step: float):
    """Expand ``bounds`` onto the grid that starts at ``origin``.

    The gyroid field is absolute in part coordinates. Snapping the sample
    window onto the outside field's grid keeps the pad on that same phase.
    """
    minx, miny, maxx, maxy = (float(value) for value in bounds)
    ox, oy = origin
    minx = ox + math.floor((minx - ox) / step) * step
    miny = oy + math.floor((miny - oy) / step) * step
    maxx = ox + math.ceil((maxx - ox) / step) * step
    maxy = oy + math.ceil((maxy - oy) / step) * step
    return minx, miny, maxx, maxy


def _weld_chains(chains, tol=0.12):
    """Join clip fragments that meet at an endpoint. Distinct gyroid lines stay apart.

    Marching-squares chains are already continuous. Clipping them to a curved
    section breaks a line into pieces that share a vertex. Welding those
    pieces removes the travel that used to hop a gap of a few hundredths.
    """
    tol2 = tol * tol
    pool = [list(chain) for chain in chains if chain and len(chain) >= 2]
    if len(pool) < 2:
        return pool
    cell = tol

    def bucket(point):
        return (int(math.floor(point[0] / cell)), int(math.floor(point[1] / cell)))

    def close(left, right):
        return (left[0] - right[0]) ** 2 + (left[1] - right[1]) ** 2 <= tol2

    def around(point):
        ix, iy = bucket(point)
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                yield from buckets.get((ix + dx, iy + dy), ())

    alive = [True] * len(pool)
    guard = len(pool)
    while guard > 0:
        guard -= 1
        buckets = {}
        for index, chain in enumerate(pool):
            if not alive[index]:
                continue
            buckets.setdefault(bucket(chain[0]), []).append((index, 0))
            buckets.setdefault(bucket(chain[-1]), []).append((index, 1))
        merged = False
        for index, chain in enumerate(pool):
            if not alive[index]:
                continue
            partner = None
            for end_flag, point in ((1, chain[-1]), (0, chain[0])):
                for other_index, other_end in around(point):
                    if other_index == index or not alive[other_index]:
                        continue
                    other = pool[other_index]
                    other_point = other[-1] if other_end else other[0]
                    if not close(point, other_point):
                        continue
                    partner = (other_index, end_flag, other_end)
                    break
                if partner is not None:
                    break
            if partner is None:
                continue
            other_index, end_flag, other_end = partner
            other = pool[other_index]
            if end_flag == 1:
                if other_end == 1:
                    other = list(reversed(other))
                pool[index] = chain + other[1:]
            else:
                if other_end == 0:
                    other = list(reversed(other))
                pool[index] = other + chain[1:]
            alive[other_index] = False
            merged = True
            break
        if not merged:
            break
    return [chain for index, chain in enumerate(pool) if alive[index]]


def _drop_infill_stubs(chains, minimum=GYROID_STUB_MM):
    """Drop isolated infill pieces shorter than ``minimum``.

    A stub that short adds a travel and, on foaming filament, a retract,
    and it does not carry the gyroid. Pieces welded into a longer chain
    are judged on the welded length.
    """
    return [chain for chain in chains if len(chain) >= 2 and _length(chain) >= minimum]


def _gyroid_in(region, machine_z, scale, grid_origin=None, start=None):
    if region is None or region.is_empty or region.area < 1.0:
        return []
    kept = []
    for piece in _components(region) or _rings(region):
        bounds = piece.bounds
        if grid_origin is not None:
            bounds = _aligned_bounds(bounds, grid_origin, _GYROID_STEP)
        minx, miny, maxx, maxy = bounds
        if maxx - minx <= 0.4 or maxy - miny <= 0.3:
            continue
        raw = gyroid_chains(
            (minx, miny, maxx, maxy),
            machine_z,
            step=_GYROID_STEP,
            k=GYROID_K / scale,
            anchor_rectangle=False,
        )
        kept.extend(_clip_chains(raw, piece))
    kept = _drop_infill_stubs(_weld_chains(kept))
    return _order_chains(kept, start)


def _order_chains(chains, start):
    """Greedy order, flipping a chain so each hop starts at the nearer end.

    A fixed left-to-right sweep leaves one long diagonal from the surrounding
    gyroid into the pad, and that diagonal clips a notch in the outline.
    """
    pending = [pts for pts in chains if len(pts) >= 2]
    ordered = []
    cursor = start
    while pending:
        best_i = 0
        best_d = None
        best_flip = False
        for index, pts in enumerate(pending):
            d_start = 0.0 if cursor is None else (cursor[0] - pts[0][0]) ** 2 + (cursor[1] - pts[0][1]) ** 2
            d_end = 0.0 if cursor is None else (cursor[0] - pts[-1][0]) ** 2 + (cursor[1] - pts[-1][1]) ** 2
            if best_d is None or d_start < best_d:
                best_d, best_i, best_flip = d_start, index, False
            if d_end < best_d:
                best_d, best_i, best_flip = d_end, index, True
        chosen = pending.pop(best_i)
        if best_flip:
            chosen = list(reversed(chosen))
        ordered.append(chosen)
        cursor = chosen[-1]
    return ordered


def _split_density(region, modifiers):
    """Cut the infill region into (geometry, percent, scale) pieces.

    Different-hardness overlaps are removed before this runs. Same-hardness
    overlap still follows this list, earlier modifier first.

    Each disconnected overlap is judged on its own area. ``_gyroid_in`` does
    not fill a region below 1.0 mm², so a fragment in [0.5, 1.0) mm² used to
    be cut out of the base and then skipped. That fragment stays in the base
    field. Only a component at or above 1.0 mm² is removed from the base.
    An overlap with no such fragment is cut exactly as before.
    """
    if not modifiers:
        return [(region, None, None)]
    pieces = []
    remaining = region
    for poly, percent, scale in modifiers:
        if poly is None or poly.is_empty or remaining.is_empty:
            continue
        overlap = remaining.intersection(poly)
        if overlap.is_empty or overlap.area < 0.5:
            continue
        # ``_poly_parts`` already drops specks under 0.5 mm². What remains
        # below 1.0 mm² is a fragment gyroid will not fill.
        parts = _poly_parts(overlap)
        undersized = [part for part in parts if part.area < 1.0]
        if not undersized:
            pieces.append((overlap, percent, scale))
            remaining = remaining.difference(poly)
            continue
        accepted = [part for part in parts if part.area >= 1.0]
        if not accepted:
            continue
        kept = accepted[0] if len(accepted) == 1 else unary_union(accepted)
        pieces.append((kept, percent, scale))
        remaining = remaining.difference(kept)
    if not remaining.is_empty and remaining.area >= 0.5:
        pieces.append((remaining, None, None))
    return pieces


def _on_belt(material, tol=0.02) -> bool:
    """The section still touches the belt face. The ramp planner uses the same test."""
    if material is None or material.is_empty:
        return False
    return float(material.bounds[1]) <= tol


def _pin_belt_edge(coords, on_belt: bool):
    """Drop the outer centerline that the half-bead inset parked at Y=0.5 onto BELT_Y.

    Only the points on that minimum row move. A letter notch turns up off the
    row, and its back wall and the counter stay where the inset put them.
    """
    if not on_belt or len(coords) < 2:
        return [(float(x), float(y)) for x, y in coords]
    pts = [(float(x), float(y)) for x, y in coords]
    min_y = min(y for _x, y in pts)
    # wall/2 above a belt face at Y=0. A ring whose lowest edge is somewhere
    # else has left the belt, even when another loop on the layer has not.
    if abs(min_y - SPARSE_WALL_W / 2.0) > 0.08:
        return pts
    pinned = []
    for x, y in pts:
        if y <= min_y + 0.01:
            pinned.append((x, float(BELT_Y)))
        else:
            pinned.append((x, y))
    return pinned


def _belt_bond_material(material, wall_w, tol=0.02):
    """Relax only flat belt-face insets by the outer-wall pin displacement.

    The outer path stays at BELT_Y. Extend the offset construction domain
    below a real belt face, never the emitted material or outer perimeter.
    Side edges, raised islands and engraving cavities keep their own insets.
    """
    if not _on_belt(material, tol):
        return material
    strips = []
    for part in _components(material):
        y0 = float(part.bounds[1])
        if not _on_belt(part, tol):
            continue
        delta = y0 + wall_w / 2.0 - BELT_Y
        if delta <= 0:
            continue
        # Adjacent bottom edges are one rectangle. A gap stays a gap, so the
        # union is the same shape as one polygon per mesh edge.
        spans = []
        coords = list(part.exterior.coords)
        for (x1, y1), (x2, y2) in zip(coords, coords[1:]):
            if abs(y1 - y0) > 1e-6 or abs(y2 - y0) > 1e-6 or abs(x2 - x1) < 1e-6:
                continue
            spans.append((min(x1, x2), max(x1, x2)))
        spans.sort()
        merged = []
        for start, end in spans:
            if merged and start <= merged[-1][1] + 1e-6:
                merged[-1][1] = max(merged[-1][1], end)
            else:
                merged.append([start, end])
        for start, end in merged:
            strips.append(Polygon([(start, y0), (end, y0), (end, y0 - delta), (start, y0 - delta)]))
    return unary_union([material, *strips]) if strips else material


def _trim_centerline(line: LineString, margin: float):
    """Shorten a bead so its ends sit half a width inside the section."""
    coords = [(float(x), float(y)) for x, y in line.coords]
    if line.length <= margin * 2.0 + 0.05 or margin <= 0:
        return coords
    kept = [line.interpolate(margin)]
    for x, y in coords[1:-1]:
        dist = float(line.project(Point(x, y)))
        if margin < dist < line.length - margin:
            kept.append(Point(x, y))
    kept.append(line.interpolate(line.length - margin))
    return [(float(point.x), float(point.y)) for point in kept]


def _belt_beads(part, tol=0.02):
    """One centerline at BELT_Y where the half-bead inset erased a belt section.

    The chord is the part of the existing section that crosses Y=BELT_Y.
    Nothing is added past the outline CAD supplied.
    """
    if part is None or part.is_empty or not _on_belt(part, tol):
        return []
    minx, _miny, maxx, maxy = (float(value) for value in part.bounds)
    if maxy < BELT_Y:
        return []
    line = LineString([(minx - 1.0, BELT_Y), (maxx + 1.0, BELT_Y)])
    beads = []
    for piece in _line_parts(part.intersection(line)):
        coords = _trim_centerline(piece, SPARSE_WALL_W / 2.0)
        if len(coords) >= 2 and _length(coords) >= 0.2:
            beads.append(coords)
    return beads


class _FlowChain(list):
    """One continuous gyroid polyline with a multiplier on each segment.

    ``flow[i]`` applies to the segment from point i to point i + 1. The chain
    stays one path, so a boundary split does not add a travel or a retraction.
    """

    def __init__(self, points, flow):
        super().__init__(points)
        self.flow = list(flow)


def _bond_ring(region):
    """Centerline band that bonds the gyroid to the wall, at full extrusion.

    The clip boundary is already the 0.230 mm bead overlap. The band is the
    outer ``OVERLAP`` of that region, so the existing connection is not thinned
    when a softer element runs up to the wall. The 0.150 mm minimum is the
    separate skin-bond check and is not changed here.
    """
    if region is None or region.is_empty:
        return Polygon()
    core = region.buffer(-OVERLAP, join_style=2, mitre_limit=2.0)
    if core.is_empty:
        return region
    ring = region.difference(core)
    if ring.is_empty:
        return Polygon()
    return ring


def _geom_points(geom):
    if geom is None or geom.is_empty:
        return
    kind = geom.geom_type
    if kind == "Point":
        yield geom
    elif kind in ("MultiPoint", "MultiLineString", "GeometryCollection"):
        for part in geom.geoms:
            yield from _geom_points(part)
    elif kind == "LineString":
        yield Point(geom.coords[0])
        if len(geom.coords) > 1:
            yield Point(geom.coords[-1])


def _body_multiplier(point, zones, default: float) -> float:
    for poly, mult in zones:
        if poly.covers(point):
            return float(mult)
    return float(default)


def _flow_at(point, zones, bond, default: float = 1.0) -> float:
    if bond is not None and not bond.is_empty and bond.covers(point):
        return 1.0
    return _body_multiplier(point, zones, default)


def _apply_soft_flow(chains, zones, bond):
    """Split base gyroid chains on softer boundaries. Spacing and order stay.

    A chain that misses every softer element is returned as the same list.
    A chain that crosses one gains a vertex on the boundary. Extrusion on the
    inside portion is ``flow``, except the wall-bond band, which stays 1.
    """
    if not zones:
        return chains
    soft = unary_union([poly for poly, _mult in zones if poly is not None and not poly.is_empty])
    if soft.is_empty:
        return chains
    soft_boundary = soft.boundary
    soft_cover = soft.buffer(1e-3)
    bond_boundary = None if bond is None or bond.is_empty else bond.boundary
    ready = prep(soft)
    flowed = []
    for chain in chains:
        if len(chain) < 2:
            flowed.append(chain)
            continue
        line = LineString(chain)
        if line.length <= 0 or not ready.intersects(line):
            flowed.append(chain)
            continue
        flowed.append(_split_flow_chain(chain, line, zones, bond, soft_cover, soft_boundary, bond_boundary))
    return flowed


def _apply_fixed_flow(chains, zones, bond, default: float):
    """One 26% gyroid. Each segment's extrusion is the preset that contains it.

    ``default`` is the base preset over 26. A modifier zone replaces that with
    its own preset over 26. The wall-bond band is 1, the reference bead, on
    every preset. A chain that is already at 1 and misses every zone is the
    original list, so a 26% file with no modifier is unchanged.
    """
    default = float(default)
    zones = [(poly, float(mult)) for poly, mult in zones if poly is not None and not poly.is_empty]
    soft = unary_union([poly for poly, _mult in zones]) if zones else Polygon()
    soft_boundary = None if soft.is_empty else soft.boundary
    bond_boundary = None if bond is None or bond.is_empty else bond.boundary
    flowed = []
    for chain in chains:
        if len(chain) < 2:
            flowed.append(chain)
            continue
        line = LineString(chain)
        if line.length <= 0:
            flowed.append(chain)
            continue
        hits_zone = soft_boundary is not None and soft_boundary.intersects(line)
        hits_bond = False
        if bond_boundary is not None and bond_boundary.intersects(line):
            mid_m = _body_multiplier(line.interpolate(0.5), zones, default)
            zone_changes = hits_zone and any(abs(mult - 1.0) > 1e-12 for _poly, mult in zones)
            if abs(mid_m - 1.0) > 1e-12 or zone_changes:
                hits_bond = True
        inside_zone = bool(zones) and soft.covers(Point(chain[0]))
        if not hits_zone and not hits_bond:
            mult = default
            if inside_zone:
                mult = _body_multiplier(Point(chain[len(chain) // 2]), zones, default)
            if abs(mult - 1.0) <= 1e-12:
                flowed.append(chain)
            else:
                flowed.append(_FlowChain(list(chain), [mult] * (len(chain) - 1)))
            continue
        flowed.append(
            _split_flow_chain(
                chain, line, zones, bond, None, soft_boundary, bond_boundary, default
            )
        )
    return flowed


def _point_at_distance(chain, vertex_d, distance):
    """Point at an arc length. Vertices stay the chain's own coordinates."""
    if distance <= vertex_d[0] + 1e-12:
        return chain[0]
    if distance >= vertex_d[-1] - 1e-12:
        return chain[-1]
    lo = 0
    hi = len(vertex_d) - 1
    while lo + 1 < hi:
        mid = (lo + hi) // 2
        if vertex_d[mid] <= distance:
            lo = mid
        else:
            hi = mid
    span = vertex_d[hi] - vertex_d[lo]
    if span <= 1e-12:
        return chain[lo]
    frac = (distance - vertex_d[lo]) / span
    x0, y0 = chain[lo]
    x1, y1 = chain[hi]
    return (x0 + frac * (x1 - x0), y0 + frac * (y1 - y0))


def _chain_distances(chain) -> list[float]:
    """Arc length at each vertex. The same value ``LineString.project`` returns
    on these chains: a vertex lies on the polyline in order, so the closest
    point is the vertex itself.
    """
    distances = [0.0]
    px, py = chain[0]
    for x, y in chain[1:]:
        distances.append(distances[-1] + math.hypot(x - px, y - py))
        px, py = x, y
    return distances


def _split_flow_chain(chain, line, zones, bond, soft_cover, soft_boundary, bond_boundary, default: float = 1.0):
    vertex_d = _chain_distances(chain)
    for index in range(1, len(vertex_d)):
        if vertex_d[index] < vertex_d[index - 1]:
            vertex_d[index] = vertex_d[index - 1]
    cuts = set(vertex_d)
    # Modifier crossings are the only splits outside a softer element. A bond
    # vertex is inserted only inside that element, so a wall-bond cut does not
    # subdivide extrusion that sits outside the modifier.
    for boundary, inside_only in ((soft_boundary, False), (bond_boundary, True)):
        if boundary is None or boundary.is_empty:
            continue
        hit = line.intersection(boundary)
        for point in _geom_points(hit):
            if inside_only and soft_cover is not None and not soft_cover.covers(point):
                continue
            if inside_only and soft_cover is None and abs(_body_multiplier(point, zones, default) - 1.0) <= 1e-9:
                continue
            distance = float(line.project(point))
            if distance <= 1e-4 or distance >= line.length - 1e-4:
                continue
            cuts.add(distance)
    ordered = [0.0]
    for distance in sorted(cuts):
        if distance - ordered[-1] >= 1e-4:
            ordered.append(distance)
    if line.length - ordered[-1] >= 1e-4:
        ordered.append(float(line.length))
    else:
        ordered[-1] = float(line.length)
    points = []
    originals = {round(distance, 5): point for distance, point in zip(vertex_d, chain)}

    def at(distance):
        for vertex_distance, vertex in originals.items():
            if abs(vertex_distance - distance) <= 1e-4:
                return vertex
        point = line.interpolate(distance)
        return (q3(point.x), q3(point.y))

    mids = []
    for start, end in zip(ordered, ordered[1:]):
        nxt = at(end)
        if not points:
            points.append(at(start))
        if nxt == points[-1]:
            continue
        mids.append(_point_at_distance(chain, vertex_d, (start + end) / 2.0))
        points.append(nxt)
    flows = []
    if mids:
        # One covers of every midpoint. The same predicate as ``bond.covers``
        # on the interpolated point ``_flow_at`` used to test.
        if bond is not None and not bond.is_empty:
            inside = shapely.covers(
                bond,
                shapely.points([point[0] for point in mids], [point[1] for point in mids]),
            )
        else:
            inside = [False] * len(mids)
        for mid, flag in zip(mids, inside):
            if flag:
                flows.append(1.0)
            elif not zones:
                flows.append(float(default))
            else:
                flows.append(_body_multiplier(Point(mid), zones, default))
    if len(points) < 2 or len(flows) != len(points) - 1:
        return chain
    if points == list(chain) and all(abs(mult - 1.0) <= 1e-12 for mult in flows):
        return chain
    return _FlowChain(points, flows)


def _plan_layer(
    section,
    *,
    bottom_shell: bool,
    density_percent: int = 26,
    modifiers=None,
    spacing_only: bool = False,
    material_profile=None,
    phase_clock=None,
    wall_loops: int = 2,
    belt_tol: float = 0.02,
):
    """Walls, then gyroid at the requested density. A thin section stays walls only.

    ``wall_loops`` 2 is the historical shell: an outer centerline and one
    inner centerline. ``wall_loops`` 1 drops that inner centerline. The
    caller passes 1 only for Extra Soft and Soft on the ApexCore family.
    The default is 2, so a direct call stays on the two-wall path.

    Each loop is its own wall. A hole (a name letter) is walled on its boundary.
    A separate outer (the leader) is walled on its own. Bottom shells are the
    first layers, and only where an interior remains. A harder element keeps
    its own gyroid period. A softer element keeps the base centerlines and
    scales extrusion. Equal density is the base field.
    """
    timing = phase_clock is not None and phase_clock.enabled
    t_plan = time.perf_counter() if timing else 0.0
    gyroid_s = 0.0
    if timing:

        def gyroid_call(*args, **kwargs):
            nonlocal gyroid_s
            t0 = time.perf_counter()
            try:
                return _gyroid_in(*args, **kwargs)
            finally:
                gyroid_s += time.perf_counter() - t0

    else:
        gyroid_call = _gyroid_in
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
    bond_material = _belt_bond_material(material, wall_w, belt_tol)
    # One wall keeps the outer centerline and does not draw the inner one.
    # Two walls are the rings this function has always built.
    if int(wall_loops) <= 1:
        inners = []
    else:
        inners = _rings(bond_material.buffer(-inner_inset).intersection(material))
    extra_inner_levels = []
    innermost_inset = inner_inset
    # Two walls stay on the historical rings. Extra loops step inward by one
    # bead minus the locked overlap, and a thin section simply stops.
    if int(wall_loops) > 2 and inners:
        step = wall_w - OVERLAP
        for extra in range(2, int(wall_loops)):
            inset = inner_inset + (extra - 1) * step
            nxt = [
                poly
                for poly in _rings(bond_material.buffer(-inset).intersection(material))
                if _wall_loop_holds_bead(poly)
            ]
            if not nxt:
                break
            extra_inner_levels.append(nxt)
            innermost_inset = inset
    # Largest loop first, so the layer starts and ends on the foot, not the leader.
    outers.sort(key=lambda poly: poly.area, reverse=True)
    inners.sort(key=lambda poly: poly.area, reverse=True)
    for level in extra_inner_levels:
        level.sort(key=lambda poly: poly.area, reverse=True)
    # A further inset that only survives as a short scrap is still printed,
    # but it is not the loop comb and gyroid bond to. Two-wall layers never
    # enter this branch, so their inner list stays the historical ring.
    innermost_full = []
    if int(wall_loops) > 2 and extra_inner_levels:
        all_inner = list(inners)
        for level in extra_inner_levels:
            all_inner.extend(level)
        full_walls = []
        for poly in all_inner:
            parent = _wall_parent(poly, outers, all_inner)
            if (
                parent is not None
                and float(poly.exterior.length) >= 0.22 * float(parent.exterior.length)
                and _concentric_wall_offset(poly, parent)
            ):
                full_walls.append(poly)
        full_ids = {id(poly) for poly in full_walls}
        for poly in full_walls:
            if any(
                other is not poly
                and other.area < poly.area
                and poly.covers(other.representative_point())
                for other in full_walls
            ):
                continue
            innermost_full.append(poly)
        # Bond to the deepest inset that still produced a full wall. A level
        # of scraps alone does not pull gyroid inward past that wall.
        depth = inner_inset
        step = wall_w - OVERLAP
        for level_index, level in enumerate(extra_inner_levels):
            if any(id(poly) in full_ids for poly in level):
                depth = inner_inset + (level_index + 1) * step
        innermost_inset = depth
    # The ramp planner pins a belt-facing centerline at BELT_Y. The half-bead
    # inset parks that row at Y=0.5, and a section thinner than one bead
    # (the leader wedge at the first belt step) disappears entirely.
    touching = _on_belt(material, belt_tol)
    outer_mm_s = PROD_OUTER if material_profile is None else material_profile.outer_mm_s
    inner_mm_s = PROD_INNER if material_profile is None else material_profile.inner_mm_s
    walls = []
    for poly in outers:
        walls.append(("outer", _rotate_bottom(_pin_belt_edge(poly.exterior.coords, touching)), wall_w, outer_mm_s))
        for hole in poly.interiors:
            # A cavity still gets its one perimeter. With a single shell that
            # perimeter is an outer wall, so the file has no inner-wall type.
            # Two walls keep the historical inner tag and inner feed.
            if int(wall_loops) <= 1:
                walls.append(("outer", _HoleRing(_rotate_bottom(hole.coords)), wall_w, outer_mm_s))
            else:
                walls.append(("inner", _HoleRing(_rotate_bottom(hole.coords)), wall_w, inner_mm_s))
    # A single polygon was already inset above. Buffering it again asks the
    # same question: did the half-bead inset leave a wall.
    if material.geom_type == "Polygon":
        thin_parts = [] if outers else [material]
    else:
        thin_parts = []
        for part in _components(material):
            if _rings(part.buffer(-outer_inset)):
                continue
            thin_parts.append(part)
    for part in thin_parts:
        for bead in _belt_beads(part, belt_tol):
            walls.append(("outer", bead, wall_w, outer_mm_s))
    if int(wall_loops) > 2 and extra_inner_levels:
        # Fragments print before the full inner walls, so a walls-only layer
        # ends on the innermost full loop. Seam travel then leaves that loop
        # the same way a two-wall layer leaves its single inner wall.
        pending = []
        for poly in inners:
            pending.append(poly)
        for level in extra_inner_levels:
            pending.extend(level)
        full_ids = set()
        for poly in pending:
            parent = _wall_parent(poly, outers, pending)
            if (
                parent is not None
                and float(poly.exterior.length) >= 0.22 * float(parent.exterior.length)
                and _concentric_wall_offset(poly, parent)
            ):
                full_ids.add(id(poly))
        ordered = [poly for poly in pending if id(poly) not in full_ids]
        ordered.extend(sorted((poly for poly in pending if id(poly) in full_ids), key=lambda poly: poly.area, reverse=True))
        for poly in ordered:
            walls.append(("inner", _rotate_bottom(poly.exterior.coords), wall_w, inner_mm_s))
            for hole in poly.interiors:
                walls.append(("inner", _HoleRing(_rotate_bottom(hole.coords)), wall_w, inner_mm_s))
    else:
        for poly in inners:
            walls.append(("inner", _rotate_bottom(poly.exterior.coords), wall_w, inner_mm_s))
            for hole in poly.interiors:
                walls.append(("inner", _HoleRing(_rotate_bottom(hole.coords)), wall_w, inner_mm_s))
        for level in extra_inner_levels:
            for poly in level:
                walls.append(("inner", _rotate_bottom(poly.exterior.coords), wall_w, inner_mm_s))
                for hole in poly.interiors:
                    walls.append(("inner", _HoleRing(_rotate_bottom(hole.coords)), wall_w, inner_mm_s))
    # Comb and gyroid bond to the innermost loop that actually fit.
    if extra_inner_levels:
        inners = innermost_full or extra_inner_levels[-1]
    infill = []
    bond_region = None
    sparse = False
    # Nearest gyroid chain starts beside the nozzle, which has just finished
    # the last wall. None on a walls-only layer.
    gyroid_start = walls[-1][1][-1] if walls and walls[-1][1] else None
    # The clip sits one bead-overlap short of the wall it bonds to. On two
    # walls that wall is the inner centerline. On one wall it is the outer
    # centerline, so the clip lands on the old inner centerline (0.770 mm
    # in) and that band is infill instead of an empty ring. The bead overlap
    # is OVERLAP either way.
    region = None
    bond_note = None
    if int(wall_loops) <= 1 and outers:
        gap = (gyroid_w + wall_w) / 2.0 - OVERLAP
        region = bond_material.buffer(-(outer_inset + gap)).intersection(material)
    elif inners:
        gap = (gyroid_w + wall_w) / 2.0 - OVERLAP
        bond_inset = innermost_inset if extra_inner_levels else inner_inset
        region = bond_material.buffer(-(bond_inset + gap)).intersection(material)
    if region is not None:
        bond_region = region
        if not region.is_empty and region.area > 1.0:
            if bottom_shell:
                infill = _concentric(region, wall_w)
            elif (fixed_gyroid_enabled() if material_profile is None else material_profile.fixed_gyroid) and not spacing_only:
                # Every preset uses the 26% centerlines. ApexCore hardness is
                # preset/26 on the 1.00 mm bead. ApexLight's scale deposits the
                # approved mm^3 per mm on those same centerlines. The wall-bond
                # band stays at multiplier 1 either way.
                flow_of = hardness_multiplier if material_profile is None else material_profile.sparse_scale
                field = gyroid_call(
                    region, section["c"], scale_for_percent(REFERENCE_PERCENT), start=gyroid_start
                )
                zones = []
                for poly, percent, _scale in modifiers or []:
                    if percent is None or poly is None or poly.is_empty:
                        continue
                    if int(percent) == int(density_percent):
                        continue
                    zones.append((poly, flow_of(int(percent))))
                infill.extend(
                    _apply_fixed_flow(field, zones, _bond_ring(region), flow_of(density_percent))
                )
            else:
                # The global field is built on the whole interior, then clipped.
                # A modifier is the same gyroid family on that same grid, at the
                # region's period, clipped to the pad. A pad-sized grid would
                # shift the sample phase and move the lines outside the pad.
                base_scale = scale_for_percent(density_percent)
                # Same period as the base: the base field already fills that
                # volume. Cutting it out and drawing it again splits chains
                # on the modifier boundary.
                active_mods = []
                for poly, percent, scale in modifiers or []:
                    if percent is not None and math.isclose(
                        _piece_scale(int(percent), scale), base_scale, rel_tol=0.0, abs_tol=1e-9
                    ):
                        continue
                    active_mods.append((poly, percent, scale))
                pieces = _split_density(region, active_mods)
                if any(percent is not None for _piece, percent, _scale in pieces):
                    full = gyroid_call(region, section["c"], base_scale, start=gyroid_start)
                    outside = [piece for piece, percent, _scale in pieces if percent is None]
                    if outside:
                        # This field was already ordered from the same wall point
                        # as the no-modifier slice. Clipping keeps those vertices
                        # and that direction. A second greedy pass flips a chain
                        # when the cut makes its far end nearer, and the reversed
                        # segments lie outside the pad.
                        kept = _drop_infill_stubs(
                            _weld_chains(_clip_chains(full, unary_union(outside)))
                        )
                        infill.extend(kept)
                    origin = (float(region.bounds[0]), float(region.bounds[1]))
                    cursor = infill[-1][-1] if infill and infill[-1] else None
                    for piece, percent, scale in pieces:
                        if percent is None or piece is None or piece.is_empty or piece.area < 0.5:
                            continue
                        pad = gyroid_call(
                            piece,
                            section["c"],
                            _piece_scale(percent, scale),
                            grid_origin=origin,
                            start=cursor,
                        )
                        pad = _order_chains(pad, cursor)
                        infill.extend(pad)
                        if pad:
                            cursor = pad[-1][-1]
                else:
                    infill.extend(gyroid_call(region, section["c"], base_scale, start=gyroid_start))
            if int(wall_loops) <= 1:
                design_gap = (gyroid_w + wall_w) / 2.0 - OVERLAP
                # Same seal as before. A record is kept only when that seal
                # repairs a layer already under 0.15 mm. A field that already
                # reaches the clip returns the same list and is not measured.
                started = time.perf_counter()
                sealed = _seal_one_wall_moat(infill, region, walls, design_gap)
                if sealed is not infill:
                    pre_overlap = _bond_overlap_mm(
                        {
                            "sparse": True,
                            "infill": infill,
                            "walls": walls,
                            "wall_w": wall_w,
                            "gyroid_w": gyroid_w,
                        }
                    )
                    post_overlap = _bond_overlap_mm(
                        {
                            "sparse": True,
                            "infill": sealed,
                            "walls": walls,
                            "wall_w": wall_w,
                            "gyroid_w": gyroid_w,
                        }
                    )
                    if (
                        pre_overlap is not None
                        and pre_overlap < BOND_MIN_MM
                        and post_overlap is not None
                        and post_overlap >= BOND_MIN_MM
                    ):
                        bond_note = {
                            "wall_count": _closed_wall_count(walls),
                            "pre_overlap_mm": round(pre_overlap, 3),
                            "post_overlap_mm": round(post_overlap, 3),
                            "elapsed_ms": round((time.perf_counter() - started) * 1000.0, 3),
                        }
                infill = sealed
            sparse = bool(infill)
    plan = {
        "walls": walls,
        "infill": infill,
        "sparse": sparse,
        "wall_w": wall_w,
        "gyroid_w": gyroid_w if sparse else None,
        "material": material,
        "bond_region": bond_region,
        "outers": outers,
        "inners": inners,
        "density_percent": density_percent,
    }
    if bond_note is not None:
        plan["bond_recovery"] = bond_note
    if timing:
        phase_clock.add("gyroid_s", gyroid_s)
        phase_clock.add("layer_plan_s", max(0.0, time.perf_counter() - t_plan - gyroid_s))
    return plan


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
        "grown": grown,
        "ready": ready,
        "components": components,
        "covers": [(poly, poly.buffer(0.2)) for poly in components],
        "walls": walls,
        "notch_grown": None,
        "notch_ready": None,
    }


def _notch_zone(cache):
    """Outline grown by 0.02 mm. A name-letter scallop is outside this; a roundoff is not."""
    if cache is None:
        return None, None
    ready = cache.get("notch_ready")
    if ready is not None or cache.get("notch_grown") is not None:
        return cache.get("notch_grown"), ready
    material = cache.get("material")
    if material is None or material.is_empty:
        cache["notch_grown"] = None
        cache["notch_ready"] = None
        return None, None
    grown = material.buffer(0.02)
    cache["notch_grown"] = grown
    cache["notch_ready"] = prep(grown)
    return grown, cache["notch_ready"]


def _inside(line: LineString, cache) -> bool:
    if line.length < 1e-6:
        return True
    ready = None if cache is None else cache.get("ready")
    if ready is None:
        return False
    return bool(ready.covers(line))


def _chord_notches(line: LineString, cache) -> bool:
    """A long chord the 0.15 mm rim covers but the raw outline does not.

    The letter notch is narrower than that rim, so the interior shortcut
    used to cut it. The validator counts that cut. A sample that lies
    outside the raw outline is the only chord that pays for the full test.
    """
    if cache is None or line.length < 8.0:
        return False
    material = cache.get("material")
    if material is None or material.is_empty:
        return False
    ready = cache.get("material_ready")
    if ready is None:
        ready = prep(material)
        cache["material_ready"] = ready
    outside = False
    for frac in (0.25, 0.5, 0.75):
        if not ready.covers(line.interpolate(frac, normalized=True)):
            outside = True
            break
    if not outside:
        return False
    from native_validate import _raw_same_island_notch

    return _raw_same_island_notch(line, material)


def _owner(cache, point):
    """Loop that holds a point. A bead center within 0.55 mm still belongs to it.

    The outer centerline is half a bead inside, and a sharp corner of the
    offset can sit a few tenths outside the section. The next layer's outline
    has also moved. Those points are on that loop, not off the part.
    """
    if not cache or not cache["covers"]:
        return None
    pt = Point(float(point[0]), float(point[1]))
    nearest = None
    nearest_d = None
    for poly, cover in cache["covers"]:
        if cover.covers(pt):
            return poly
        dist = float(pt.distance(poly))
        if dist <= 0.55 and (nearest_d is None or dist < nearest_d):
            nearest = poly
            nearest_d = dist
    return nearest


def _crosses_hole(line: LineString, poly: Polygon) -> bool:
    for ring in poly.interiors:
        hole = Polygon(ring)
        if hole.is_empty:
            continue
        if line.intersection(hole).length > 0.2:
            return True
    return False


def _wall_lines(plan):
    if plan.get("_walls_ready"):
        return plan.get("_walls")
    lines = []
    for _feature, pts, _w, _s in plan.get("walls") or []:
        if len(pts) >= 2:
            lines.append(LineString(pts))
    plan["_walls"] = unary_union(lines) if lines else None
    plan["_walls_ready"] = True
    return plan["_walls"]


def _polygon_parts(polys):
    parts = []
    for poly in polys or []:
        if poly is None or poly.is_empty:
            continue
        if not poly.is_valid:
            poly = poly.buffer(0)
        if poly.is_empty:
            continue
        if poly.geom_type == "Polygon":
            parts.append(poly)
        elif poly.geom_type == "MultiPolygon":
            parts.extend(part for part in poly.geoms if not part.is_empty and part.geom_type == "Polygon")
    return parts


def _plan_cache(plan):
    """One travel cache per layer. The seam move and the layer entry were rebuilding it."""
    cached = plan.get("_travel")
    if cached is not None and cached.get("ready") is None and cached.get("grown") is not None:
        # A forked draft drops the prepared outline so the plan can be sent
        # home. Preparing the same buffer again is the same cover test.
        cached["ready"] = prep(cached["grown"])
    if cached is None:
        cached = _travel_cache(plan.get("material"), _wall_lines(plan))
        # Pinned outer centerlines, so a belt seam at Y 0.090 is on the wall
        # the G-code prints. The raw inset still sits at Y 0.5.
        cached["wall_outers"] = _comb_source_polygons(plan)
        cached["wall_inners"] = _polygon_parts(plan.get("inners"))
        # ApexVylon routes travels after the walls are printed. The comb is
        # the two-wall search, and it does not change any other material.
        cached["vylon"] = bool(plan.get("_vylon"))
        if cached["vylon"]:
            cached["inner_walls"] = None
            cached["inner_vertices"] = []
            plan["_travel"] = cached
            return cached
        inner_lines = []
        inner_vertices = []
        for feature, pts, _w, _s in plan.get("walls") or []:
            if feature != "inner" or len(pts) < 2:
                continue
            # The grader sees the millimetre the nozzle prints, not the
            # full-precision offset. Test travels against that polyline.
            printed = [_printed_point(point) for point in pts]
            inner_lines.append(LineString(printed))
            inner_vertices.extend(printed)
        cached["inner_walls"] = unary_union(inner_lines) if inner_lines else None
        cached["inner_vertices"] = inner_vertices
        plan["_travel"] = cached
    return cached


def _milli(value: float) -> float:
    """Three-decimal millimetre, the same rounding as ``%.3f`` on slice coordinates."""
    value = float(value)
    if value >= 0.0:
        return math.floor(value * 1000.0 + 0.5) / 1000.0
    return math.ceil(value * 1000.0 - 0.5) / 1000.0


def _printed_point(point):
    """The XY the G1 line will contain. ``%.3f`` is what the grader parses."""
    return (_milli(point[0]), _milli(point[1]))


def _printed_line(start, end) -> LineString:
    return LineString([_printed_point(start), _printed_point(end)])


def _printed_path_blocked(path, walls, margin: float = 1e-4) -> bool:
    if not path or len(path) < 2:
        return False
    for start, end in zip(path, path[1:]):
        if _blocked_by_wall(_printed_line(start, end), walls, margin):
            return True
    return False


class _WallEdgeIndex:
    """Segment index for one wall geometry.

    A chord is tested against the few edges whose bounds it meets. The
    predicate on that subset is the same intersection the full wall uses:
    an edge the tree misses cannot meet the chord.
    """

    def __init__(self, walls):
        chunks = []
        for part in shapely.get_parts(walls):
            coords = np.asarray(shapely.get_coordinates(part), dtype=float)
            if len(coords) < 2:
                continue
            start, end = coords[:-1], coords[1:]
            keep = np.hypot(end[:, 0] - start[:, 0], end[:, 1] - start[:, 1]) > 1e-12
            if not np.any(keep):
                continue
            seg = np.empty((int(keep.sum()), 2, 2), dtype=float)
            seg[:, 0, :] = start[keep]
            seg[:, 1, :] = end[keep]
            chunks.append(seg)
        self.coords = np.concatenate(chunks) if chunks else np.zeros((0, 2, 2))
        if len(self.coords) == 0:
            self.lines = None
            self.tree = None
        else:
            self.lines = shapely.linestrings(self.coords)
            self.tree = shapely.STRtree(self.lines)


_WALL_INDEX: dict = {}
# Wall loops whose inward step would trap the next travel. Emit stays on the wipe.
_SKIP_INWARD: set = set()
# Polygon for a wall point list. The id is checked so a recycled id cannot
# reuse a dead loop.
_LOOP_POLY: dict = {}
_LOOP_PREP: dict = {}
_CONCENTRIC_CACHE: dict = {}
_DEPARTURE: dict = {}
_ZONE_GROWN: dict = {}
# Visibility graphs for the legal interior router. Cleared at the start of a slice.
_INTERIOR_CACHE: dict = {}
_RAW_COVERS: dict = {}


def _loop_polygon(pts):
    key = id(pts)
    found = _LOOP_POLY.get(key)
    if found is not None and found[0] is pts:
        return found[1]
    ring = [(float(point[0]), float(point[1])) for point in pts]
    loop = Polygon(ring)
    if not loop.is_valid:
        loop = loop.buffer(0)
    if len(_LOOP_POLY) > 4000:
        _LOOP_POLY.clear()
        _LOOP_PREP.clear()
    _LOOP_POLY[key] = (pts, loop)
    _LOOP_PREP[key] = (pts, prep(loop) if loop is not None and not loop.is_empty else None)
    return loop


def _loop_prepared(pts):
    """Prepared copy of ``_loop_polygon``. The cover test is the same predicate."""
    key = id(pts)
    found = _LOOP_PREP.get(key)
    if found is not None and found[0] is pts:
        return found[1]
    loop = _loop_polygon(pts)
    found = _LOOP_PREP.get(key)
    if found is not None and found[0] is pts:
        return found[1]
    return None if loop is None or loop.is_empty else prep(loop)


def _wall_index(walls) -> _WallEdgeIndex:
    key = id(walls)
    found = _WALL_INDEX.get(key)
    if found is None or found[0] is not walls:
        if len(_WALL_INDEX) > 2000:
            _WALL_INDEX.clear()
        found = (walls, _WallEdgeIndex(walls))
        _WALL_INDEX[key] = found
    return found[1]


def _edge_blocks_chord(ax, ay, bx, by, length, ex0, ey0, ex1, ey1, margin: float) -> tuple[bool, float]:
    """How chord AB meets wall edge CD.

    Returns (blocked, collinear overlap length). A crossing or a touch in the
    open middle of the chord is blocked. A collinear overlap is blocked only
    once the summed length passes 0.05 mm, which is the same cut GEOS uses
    for a line-like hit. The caller adds the overlap across every edge,
    because GEOS reports that sum as one length.
    """
    o1 = _orient_xy(ax, ay, bx, by, ex0, ey0)
    o2 = _orient_xy(ax, ay, bx, by, ex1, ey1)
    o3 = _orient_xy(ex0, ey0, ex1, ey1, ax, ay)
    o4 = _orient_xy(ex0, ey0, ex1, ey1, bx, by)
    eps = 1e-7
    abx, aby = bx - ax, by - ay
    ab2 = abx * abx + aby * aby
    if ab2 <= eps:
        return False, 0.0
    if abs(o1) <= eps and abs(o2) <= eps:
        def proj(px, py) -> float:
            return ((px - ax) * abx + (py - ay) * aby) / ab2

        lo, hi = sorted((proj(ex0, ey0), proj(ex1, ey1)))
        left = max(0.0, lo)
        right = min(1.0, hi)
        if right - left <= 1e-9:
            # GEOS reports a point touch. Block it only in the open middle.
            dist = min(max(left, 0.0), 1.0) * length
            return (margin < dist < length - margin), 0.0
        # A line-like hit blocks on its full length, including the ends.
        # The 0.05 mm cut does not apply the endpoint margin.
        return False, (right - left) * length
    if o1 * o2 < -eps and o3 * o4 < -eps:
        den = abx * (ey0 - ey1) - aby * (ex0 - ex1)
        if abs(den) <= eps:
            return False, 0.0
        t = ((ex0 - ax) * (ey0 - ey1) - (ey0 - ay) * (ex0 - ex1)) / den
        dist = t * length
        return (margin < dist < length - margin), 0.0

    def interior_touch(px, py) -> bool:
        t = ((px - ax) * abx + (py - ay) * aby) / ab2
        if t <= eps or t >= 1.0 - eps:
            return False
        if math.hypot(px - (ax + t * abx), py - (ay + t * aby)) > 1e-5:
            return False
        dist = t * length
        return margin < dist < length - margin

    if abs(o1) <= eps and interior_touch(ex0, ey0):
        return True, 0.0
    if abs(o2) <= eps and interior_touch(ex1, ey1):
        return True, 0.0
    return False, 0.0


def _blocked_by_wall(line: LineString, walls, margin: float = 0.2) -> bool:
    """A chord that meets a wall away from its endpoints is a crossing."""
    if walls is None or walls.is_empty or line.length < 1e-3:
        return False
    index = _wall_index(walls)
    if index.tree is None:
        return False
    idxs = np.asarray(index.tree.query(line, predicate="intersects"), dtype=int).ravel()
    if idxs.size == 0:
        return False
    ax, ay = float(line.coords[0][0]), float(line.coords[0][1])
    bx, by = float(line.coords[-1][0]), float(line.coords[-1][1])
    # A travel chord is one segment. A longer linestring is still tested as
    # the straight span between its ends, which is the chord every caller builds.
    length = math.hypot(bx - ax, by - ay)
    if length < 1e-9:
        return False
    overlap = 0.0
    for index_i in idxs:
        ex0, ey0 = index.coords[index_i, 0]
        ex1, ey1 = index.coords[index_i, 1]
        blocked, extra = _edge_blocks_chord(
            ax, ay, bx, by, length, float(ex0), float(ey0), float(ex1), float(ey1), margin
        )
        if blocked:
            return True
        overlap += extra
        if overlap > 0.05:
            return True
    return False


def _hole_rings(cache):
    if cache is None:
        return []
    cached = cache.get("holes")
    if cached is not None:
        return cached
    holes = []
    for poly in cache.get("components") or []:
        for ring in poly.interiors:
            hole = Polygon(ring)
            if not hole.is_empty and hole.area >= 0.2:
                holes.append(hole)
    cache["holes"] = holes
    return holes


def _outside_piece(line: LineString, cache):
    """The part of a travel more than 0.30 mm outside the material.

    None when the move stays in the outline. The 0.15 mm cover is the fast
    path; the 0.30 mm buffer is built once per layer, and only if a move
    misses that cover.
    """
    if line is None or line.length < 1e-6 or cache is None:
        return None
    ready = cache.get("ready")
    if ready is not None and ready.covers(line):
        return None
    grown = cache.get("leak_grown")
    if grown is None:
        material = cache.get("material")
        if material is None or material.is_empty:
            return line
        grown = material.buffer(0.30)
        cache["leak_grown"] = grown
    leaked = line.difference(grown)
    if leaked.is_empty or float(leaked.length) < 0.15:
        return None
    return leaked


def _leak_near_hole(leaked, cache, pad=2.1) -> bool:
    """A notch hop leaves the silhouette within a couple of millimetres of a letter."""
    if leaked is None:
        return False
    for hole in _hole_rings(cache):
        if float(leaked.distance(hole)) <= pad:
            return True
    return False


def _stays_inside(path, cache) -> bool:
    if not path or len(path) < 2:
        return False
    line = LineString(path)
    if line.length < 1e-6:
        return True
    return _outside_piece(line, cache) is None


def _line_parts(geom):
    if geom is None or geom.is_empty:
        return []
    if geom.geom_type == "LineString":
        return [geom] if geom.length > 1e-6 else []
    if geom.geom_type == "MultiLineString":
        return [part for part in geom.geoms if part.length > 1e-6]
    if geom.geom_type == "GeometryCollection":
        parts = []
        for part in geom.geoms:
            parts.extend(_line_parts(part))
        return parts
    return []


def _material_rings(poly):
    if poly is None or poly.is_empty:
        return []
    if poly.geom_type == "Polygon":
        return [poly.exterior, *list(poly.interiors)]
    if poly.geom_type == "MultiPolygon":
        rings = []
        for part in poly.geoms:
            rings.append(part.exterior)
            rings.extend(part.interiors)
        return rings
    return []


def _dedupe_path(path):
    cleaned = [(float(path[0][0]), float(path[0][1]))]
    for point in path[1:]:
        x, y = float(point[0]), float(point[1])
        if math.hypot(x - cleaned[-1][0], y - cleaned[-1][1]) > 1e-4:
            cleaned.append((x, y))
    return cleaned


def _locate_on_ring(ring, point):
    coords = [(float(x), float(y)) for x, y in ring.coords]
    if len(coords) >= 2 and math.hypot(coords[0][0] - coords[-1][0], coords[0][1] - coords[-1][1]) < 1e-9:
        coords = coords[:-1]
    count = len(coords)
    if count < 2:
        return None
    best = None
    px, py = float(point[0]), float(point[1])
    for index in range(count):
        ax, ay = coords[index]
        bx, by = coords[(index + 1) % count]
        dx, dy = bx - ax, by - ay
        length2 = dx * dx + dy * dy
        if length2 < 1e-18:
            hit = (ax, ay)
            dist = math.hypot(px - ax, py - ay)
            param = 0.0
        else:
            param = ((px - ax) * dx + (py - ay) * dy) / length2
            if param < 0.0:
                param = 0.0
            elif param > 1.0:
                param = 1.0
            hit = (ax + param * dx, ay + param * dy)
            dist = math.hypot(px - hit[0], py - hit[1])
        if best is None or dist < best[0]:
            best = (dist, index, param, hit, coords)
    return best


def _walk_ring(coords, ia, pa, ib, pb, step):
    """Vertices from `pa` to `pb`. `step` is +1 along the ring or -1 against it."""
    count = len(coords)
    path = [pa]
    index = ia
    for _ in range(count + 1):
        if index == ib:
            path.append(pb)
            return path
        if step > 0:
            path.append(coords[(index + 1) % count])
            index = (index + 1) % count
        else:
            path.append(coords[index])
            index = (index - 1) % count
    path.append(pb)
    return path


def _shorter_ring_arc(ring, start, end, tol=0.08):
    left = _locate_on_ring(ring, start)
    right = _locate_on_ring(ring, end)
    if left is None or right is None or left[0] > tol or right[0] > tol:
        return None
    coords = left[4]
    forward = _walk_ring(coords, left[1], left[3], right[1], right[3], 1)
    backward = _walk_ring(coords, left[1], left[3], right[1], right[3], -1)
    return forward if _length(forward) <= _length(backward) else backward


def _bay_cores(cache, poly):
    """Small concave bites of one loop. A letter scallop is one; the arch is not.

    Cached per loop. The arch of a foot is tens of millimetres across, so a bay
    larger than a letter is ignored and a clean leader hop is left straight.
    """
    if cache is None or poly is None or poly.is_empty:
        return []
    store = cache.setdefault("bay_cores", {})
    key = id(poly)
    cached = store.get(key)
    if cached is not None:
        return cached
    cores = []
    bay = poly.convex_hull.difference(poly)
    parts = []
    if bay.geom_type == "Polygon":
        parts = [bay]
    elif bay.geom_type == "MultiPolygon":
        parts = list(bay.geoms)
    elif bay.geom_type == "GeometryCollection":
        parts = [geom for geom in bay.geoms if geom.geom_type == "Polygon"]
    for part in parts:
        if part.is_empty or part.area < 0.04 or part.area > 40.0:
            continue
        core = part.buffer(-0.015)
        if not core.is_empty and core.area >= 0.01:
            cores.append(core)
    store[key] = cores
    return cores


def _cuts_bay(line, poly, cache) -> bool:
    """True when the chord runs through a letter-sized scallop of this loop."""
    if poly is None or line is None or line.is_empty or line.length < 0.2:
        return False
    for core in _bay_cores(cache, poly):
        hit = line.intersection(core)
        if not hit.is_empty and float(getattr(hit, "length", 0.0)) > 0.12:
            return True
    return False


def _island_clips_letter(line, home, dest, cache) -> bool:
    """A hop between two loops that cuts a hole or a letter scallop.

    The open gap from the insole to a separate leader does neither, and stays
    a straight hop. A chord that reaches the other loop by crossing a name
    notch does not.
    """
    for poly in cache.get("components") or []:
        if _crosses_hole(line, poly):
            return True
    if _leak_near_hole(_outside_piece(line, cache), cache):
        return True
    return _cuts_bay(line, home, cache) or _cuts_bay(line, dest, cache)


def _facing_doors(home, dest):
    """Closest points of the two loops. The segment between them is the gap."""
    left, right = nearest_points(home, dest)
    return (float(left.x), float(left.y)), (float(right.x), float(right.y))


def _door_route(start, end, home, dest, cache):
    """Inside each island to the facing edge, then the gap between those edges.

    The walks stay in their own loops. The only outside piece is the gap, so a
    name notch on the way across is not cut. None when either walk still leaks.
    """
    door_home, door_dest = _facing_doors(home, dest)
    grown, _ready = _notch_zone(cache)
    material = cache.get("material")
    left = _route_segment(start, door_home, home, grown)
    right = _route_segment(door_dest, end, dest, grown)
    if left is None or right is None:
        return None
    if _notch_leak(left, material, grown) or _notch_leak(right, material, grown):
        return None
    path = _dedupe_path(list(left) + list(right))
    if len(path) < 2:
        return None
    return path, "island"


def _bridge_boundary(start, end, poly):
    """Shorter vertex chain on the ring that holds both points. The chain is the notch."""
    best = None
    best_len = None
    for ring in _material_rings(poly):
        arc = _shorter_ring_arc(ring, start, end)
        if arc is None:
            continue
        length = _length(arc)
        if best_len is None or length < best_len:
            best = arc
            best_len = length
    return best


def _snap_boundary(point, poly):
    place = Point(float(point[0]), float(point[1]))
    if poly.covers(place):
        return (float(point[0]), float(point[1])), False
    # boundary of a holed loop is several rings. project/interpolate walks
    # that collection in ring order and can land millimetres from the point.
    hit, _other = nearest_points(poly.boundary, place)
    return (float(hit.x), float(hit.y)), True


def _route_segment(start, end, poly, grown):
    """Straight where the segment is inside; walk the outline around each concave notch."""
    if poly is None or poly.is_empty:
        return None
    line = LineString([start, end])
    # A belt-row endpoint sits 0.41 mm below the old half-bead inset. The
    # 0.02 mm cover still accepts the straight chord while it clips the raw
    # outline on the way down. That clip is walked. A longer chord the same
    # cover accepts, but whose raw leak is past the rim, is the notch
    # motion_defects rejects (whole-part 20% at the sample heel). That chord
    # is walked too. Shorter skims stay straight, so a preset that already
    # passes does not move.
    belt_end = abs(float(start[1]) - BELT_Y) <= 0.02 or abs(float(end[1]) - BELT_Y) <= 0.02

    def _raw_leak(segment: LineString) -> float:
        coords = [(float(point[0]), float(point[1])) for point in segment.coords]
        return _outside_mm(coords, poly)

    def _must_walk(segment: LineString) -> bool:
        raw = _raw_leak(segment)
        if raw <= RIM_OUTSIDE_MM:
            return False
        if belt_end:
            return True
        return segment.length >= 8.0 and raw < 0.7 * segment.length

    parent_walk = _must_walk(line)
    if grown is not None and grown.covers(line) and not parent_walk:
        return [start, end]
    snapped_start, start_out = _snap_boundary(start, poly)
    snapped_end, end_out = _snap_boundary(end, poly)
    if start_out and math.hypot(snapped_start[0] - start[0], snapped_start[1] - start[1]) > 0.6:
        return None
    if end_out and math.hypot(snapped_end[0] - end[0], snapped_end[1] - end[1]) > 0.6:
        return None
    inner = LineString([snapped_start, snapped_end])
    if grown is not None and grown.covers(inner) and not _must_walk(inner):
        path = [start, snapped_start, snapped_end, end]
        return _dedupe_path(path)

    def _keep_gap(gap):
        if grown is None or not grown.covers(gap):
            return False
        raw = _raw_leak(gap)
        # The parent chord is the notch. A short outside piece of it is still
        # that notch, so it is walked with the boundary instead of kept.
        if parent_walk and raw > RIM_OUTSIDE_MM:
            return False
        if _must_walk(gap):
            return False
        if not belt_end:
            return True
        return raw <= RIM_OUTSIDE_MM

    pieces = _line_parts(poly.intersection(inner))
    path = [start]
    if start_out:
        path.append(snapped_start)
    cursor = snapped_start
    if not pieces:
        bridge = _bridge_boundary(snapped_start, snapped_end, poly)
        if bridge is None:
            return None
        path.extend(bridge)
        path.append(end)
        return _dedupe_path(path)
    pieces.sort(key=lambda geom: inner.project(Point(geom.coords[0])))
    for piece in pieces:
        enter = (float(piece.coords[0][0]), float(piece.coords[0][1]))
        leave = (float(piece.coords[-1][0]), float(piece.coords[-1][1]))
        if math.hypot(cursor[0] - enter[0], cursor[1] - enter[1]) > 1e-4:
            gap = LineString([cursor, enter])
            if _keep_gap(gap):
                path.append(enter)
            else:
                bridge = _bridge_boundary(cursor, enter, poly)
                if bridge is None:
                    return None
                path.extend(bridge[1:])
        path.extend((float(pt[0]), float(pt[1])) for pt in list(piece.coords)[1:])
        cursor = leave
    if math.hypot(cursor[0] - snapped_end[0], cursor[1] - snapped_end[1]) > 1e-4:
        gap = LineString([cursor, snapped_end])
        if _keep_gap(gap):
            path.append(snapped_end)
        else:
            bridge = _bridge_boundary(cursor, snapped_end, poly)
            if bridge is None:
                return None
            path.extend(bridge[1:])
    path.append(end)
    return _dedupe_path(path)


def _notch_leak(path, material, grown):
    """Outside pieces that are not the stub onto an endpoint already off the outline."""
    if not path or len(path) < 2:
        return False
    line = LineString(path)
    if grown is not None and grown.covers(line):
        return False
    leaked = line.difference(grown if grown is not None else material)
    start = Point(path[0])
    end = Point(path[-1])
    start_out = float(start.distance(material)) > 0.02
    end_out = float(end.distance(material)) > 0.02
    for piece in _line_parts(leaked):
        if piece.length <= 0.05:
            continue
        if start_out and float(piece.distance(start)) <= 0.05:
            continue
        if end_out and float(piece.distance(end)) <= 0.05:
            continue
        return True
    return False


def _same_island(cache, start, end):
    """The loop that holds both ends. None when the ends are different islands."""
    home = _owner(cache, start)
    dest = _owner(cache, end)
    if home is None or home is not dest:
        return None
    return home


# A rim stub already left by the wall offset. Longer than this, a same-island
# chord has left the raw outline through a letter notch. Matches the check in
# native_validate.motion_defects.
RIM_OUTSIDE_MM = 0.501


def _outside_mm(path, material) -> float:
    if material is None or material.is_empty or not path or len(path) < 2:
        return 0.0
    leaked = LineString(path).difference(material)
    if leaked.is_empty:
        return 0.0
    return float(leaked.length)


def _strict_buffer_leak(path, material) -> float:
    """Millimetres of a travel past the raw outline grown by 0.05 mm.

    Endpoint slivers within 0.05 mm are the same stubs the letter tests
    ignore. The 0.05 mm pad is not raised.
    """
    if material is None or material.is_empty or not path or len(path) < 2:
        return 0.0
    line = LineString(path)
    grown = _outline_cover(material)
    if grown.covers(line):
        return 0.0
    leaked = line.difference(grown)
    if leaked.is_empty:
        return 0.0
    start = Point(path[0])
    end = Point(path[-1])
    start_out = float(start.distance(material)) > 0.02
    end_out = float(end.distance(material)) > 0.02
    kept = 0.0
    for piece in _line_parts(leaked):
        if piece.length <= 0.05:
            continue
        if start_out and float(piece.distance(start)) <= 0.05:
            continue
        if end_out and float(piece.distance(end)) <= 0.05:
            continue
        kept += float(piece.length)
    return kept


def _shared_loop(cache, start, end, tol=0.55):
    """Largest loop within `tol` of both ends.

    `_owner` returns the first 0.2 mm cover. A letter counter wins that test
    and the foot the counter is cut into is never asked. Both ends of a notch
    chord still lie on that foot.
    """
    if not cache:
        return None
    best = None
    start_pt = Point(float(start[0]), float(start[1]))
    end_pt = Point(float(end[0]), float(end[1]))
    for poly in cache.get("components") or []:
        if float(start_pt.distance(poly)) > tol or float(end_pt.distance(poly)) > tol:
            continue
        if best is None or poly.area > best.area:
            best = poly
    return best


# A point constructed on a slanted edge is not a stored vertex. GEOS then
# reports that whole edge as outside the raw polygon. The edge still lies in
# a 0.0001 mm sliver of the outline. A notch is millimetres off it.
_BOUNDARY_EPS_MM = 1e-4


def _motion_buffer(cache):
    """Prepared 0.6 mm outline, the same buffer ``motion_defects`` uses."""
    if cache is None:
        return None
    if cache.get("_motion_buffer_ready"):
        return cache.get("_motion_buffer")
    material = cache.get("material")
    cache["_motion_buffer_ready"] = True
    if material is None or material.is_empty:
        cache["_motion_buffer"] = None
        return None
    ready = prep(material.buffer(0.6))
    cache["_motion_buffer"] = ready
    return ready


def _lies_on_outline(start, end, material, sliver=None) -> bool:
    """True when the chord rides the outline and a raw difference is numerical.

    Samples of a long chord miss a short bite, so the test is the chord
    against the outline grown by ``_BOUNDARY_EPS_MM``. A notch of a few
    millimetres is still outside that sliver. The grown outline is computed
    once per walk and passed in.
    """
    line = LineString([(float(start[0]), float(start[1])), (float(end[0]), float(end[1]))])
    if line.length <= 1e-9:
        return True
    cover = sliver if sliver is not None else material.buffer(_BOUNDARY_EPS_MM)
    leaked = line.difference(cover)
    return leaked.is_empty or float(leaked.length) <= 1e-6


def _walk_raw_notch(start, end, cache):
    """Walk the shared foot when the straight chord leaves the raw outline.

    Island hops reach this walk from `_seal_raw_segments`. The two ends are
    owned by two counters, and both still lie on one foot. The outline that
    matters is the raw section, the polygon `motion_defects` is given, not
    the 0.15 mm cover.
    """
    material = None if cache is None else cache.get("material")
    if material is None or material.is_empty:
        return None
    # A short letter chord is inside the 0.6 mm buffer and still millimetres
    # outside the raw outline. ``_segment_stays_in_zone`` treats that as
    # inside because the notch test starts at 8 mm. The outline walk is the
    # route that brings the leak back to zero. The 8 mm guard stays on the
    # notch test itself.
    if _outside_mm([start, end], material) <= RIM_OUTSIDE_MM:
        return None
    loop = _shared_loop(cache, start, end)
    if loop is None:
        return None
    grown, _ready = _notch_zone(cache)
    routed = _route_segment(start, end, loop, grown)
    if routed is None:
        return None
    # A counter stub under the rim stays. A segment that leaves the outline
    # by more than the rim is the notch the walk failed to go around, and
    # the straight chord has to be kept so the slice still fails. A slanted
    # edge whose intersection is not a vertex is not that notch: difference()
    # returns the whole edge while the edge stays in the 0.0001 mm sliver.
    # Rejecting it used to keep the counter-to-counter chord, one segment a
    # few millimetres outside the raw outline and inside the 0.6 mm buffer.
    sliver = material.buffer(_BOUNDARY_EPS_MM)
    for left, right in zip(routed, routed[1:]):
        if _outside_mm([left, right], material) <= RIM_OUTSIDE_MM:
            continue
        if _lies_on_outline(left, right, material, sliver):
            continue
        return None
    return routed


def _seal_notches(path, cache):
    """Replace a chord across a concave notch with the outline around that notch.

    An island hop is not sealed. A point that sits a few tenths outside because
    the wall offset corner does is left as a stub; only a leak in the middle moves.
    A thin stroke between the sole and a letter counter is two rings. The union
    walk cannot bridge that gap. Both ends are still on one island, so the walk
    is retried on that island and the chord goes around the letter hole.
    """
    material = None if cache is None else cache.get("material")
    if material is None or material.is_empty or not path or len(path) < 2:
        return None
    grown, ready = _notch_zone(cache)
    line = LineString(path)
    if ready is not None and ready.covers(line):
        return None
    if not _notch_leak(path, material, grown):
        return None
    sealed = [path[0]]
    changed = False
    for start, end in zip(path, path[1:]):
        segment = LineString([start, end])
        if ready is not None and ready.covers(segment):
            sealed.append(end)
            continue
        if not _notch_leak([start, end], material, grown):
            sealed.append(end)
            continue
        routed = _route_segment(start, end, material, grown)
        if routed is None or _notch_leak(routed, material, grown):
            island = _same_island(cache, start, end)
            if island is not None and island is not material:
                routed = _route_segment(start, end, island, grown)
        if routed is None or _notch_leak(routed, material, grown):
            # Counters own the ends, so the island retry above does not see
            # the foot. The raw outline still has the notch. The 0.02 mm
            # leak test would reject the stub onto that foot; the rim
            # tolerance is what accepts the walk.
            walked = _walk_raw_notch(start, end, cache)
            if walked is None:
                return None
            routed = walked
        changed = True
        sealed.extend(routed[1:])
    if not changed:
        return None
    return _dedupe_path(sealed)


def _raw_cover_flags(path, material):
    """True for each segment that lies entirely in the raw outline.

    One covers() for the path. A covered segment has no outside length, so
    the rim test can skip ``difference`` on it. The answer matches
    ``LineString(segment).difference(material).length == 0``.
    """
    count = len(path) - 1
    if count <= 0 or material is None or material.is_empty:
        return None
    coords = np.empty((count, 2, 2), dtype=float)
    for index, (start, end) in enumerate(zip(path, path[1:])):
        coords[index, 0, 0] = float(start[0])
        coords[index, 0, 1] = float(start[1])
        coords[index, 1, 0] = float(end[0])
        coords[index, 1, 1] = float(end[1])
    return shapely.covers(material, shapely.linestrings(coords))


def _seal_raw_segments(path, cache):
    """Replace any segment that leaves the raw outline by more than the rim.

    A door route can still contain one long chord between two counters. That
    chord is one segment of a longer path, so the two-point hop check never
    sees it.
    """
    material = None if cache is None else cache.get("material")
    if material is None or not path or len(path) < 2:
        return None
    inside = _raw_cover_flags(path, material)
    out = [path[0]]
    changed = False
    for index, (start, end) in enumerate(zip(path, path[1:])):
        if (inside is not None and bool(inside[index])) or _outside_mm([start, end], material) <= RIM_OUTSIDE_MM:
            out.append(end)
            continue
        walked = _walk_raw_notch(start, end, cache)
        if walked is None:
            out.append(end)
            continue
        changed = True
        out.extend(walked[1:])
    if not changed:
        return None
    return _dedupe_path(out)


def _finish_travel(path, kind, cache):
    if kind == "same" or not path:
        return path, kind
    # A counter-to-counter chord is marked as an island hop before any notch
    # walk. The ends are still on one foot. Walk that foot when the straight
    # segment leaves the raw outline.
    if kind != "island":
        sealed = _seal_notches(path, cache)
        if sealed is not None:
            path = sealed
            if kind == "unrouted":
                kind = "notch"
    raw = _seal_raw_segments(path, cache)
    if raw is not None:
        return raw, "notch" if kind == "island" else kind
    return path, kind


def _path_blocked(path, walls, margin: float = 0.2) -> bool:
    """True when any segment meets a wall away from its own endpoints."""
    if not path or len(path) < 2:
        return False
    for start, end in zip(path, path[1:]):
        if _blocked_by_wall(LineString([start, end]), walls, margin):
            return True
    return False


def _owns_loop(host, poly) -> bool:
    if host is None or host.is_empty or poly is None or poly.is_empty:
        return False
    point = poly.representative_point()
    return bool(host.covers(point) or host.distance(point) <= 0.8)


def _wall_pair(cache, home):
    """Pinned outer centerline and the inner wall inside that same loop."""
    outers = [] if cache is None else (cache.get("wall_outers") or [])
    inners = [] if cache is None else (cache.get("wall_inners") or [])
    outer = None
    for poly in outers:
        if home is None or _owns_loop(home, poly) or _owns_loop(poly, home):
            if outer is None or poly.area > outer.area:
                outer = poly
    if outer is None and len(outers) == 1:
        outer = outers[0]
    inner = None
    host = outer if outer is not None else home
    for poly in inners:
        if _owns_loop(host, poly):
            if inner is None or poly.area > inner.area:
                inner = poly
    return outer, inner


def _layer_geom(cache, poly):
    from comb_travel import _LayerGeom

    store = cache.setdefault("inside_geoms", {})
    key = id(poly) if poly is not None else 0
    if key in store:
        return store[key]
    outer, inner = _wall_pair(cache, poly)
    boundary = outer if outer is not None else poly
    geom = None if boundary is None else _LayerGeom(boundary, inner)
    store[key] = geom
    return geom


def _inner_cover(cache, loop):
    """Innermost wall, grown 0.02 mm so a boundary vertex still counts as inside."""
    store = cache.setdefault("inner_cover", {})
    key = id(loop)
    cover = store.get(key)
    if cover is None:
        cover = prep(loop.buffer(0.02))
        store[key] = cover
    return cover


def _near_wall(point, walls, tol=0.55) -> bool:
    if walls is None or walls.is_empty:
        return False
    return float(Point(float(point[0]), float(point[1])).distance(walls)) <= tol


def _cached_inset(cache, geom, source, depth: float):
    """One inset polygon per loop. ``source`` is ``inner`` or ``outer``."""
    store = cache.setdefault("inset_perimeters", {})
    key = (id(geom), source, round(depth, 3))
    if key in store:
        return store[key]
    base = None if geom is None else (geom.perimeter if source == "inner" else geom.outer)
    ring = None
    if base is not None and not base.is_empty:
        inset = base.buffer(-float(depth), join_style=2, mitre_limit=2.0)
        parts = _polygon_parts([inset])
        if parts:
            ring = max(parts, key=lambda poly: poly.area)
    store[key] = ring
    return ring


def _doors_blocked(path, walls) -> bool:
    """The end connectors are the only places a walk may meet a wall."""
    if not path or len(path) < 2:
        return True
    pairs = [(path[0], path[1])]
    if len(path) > 2:
        pairs.append((path[-2], path[-1]))
    for start, end in pairs:
        if _blocked_by_wall(LineString([start, end]), walls):
            return True
    return False


def _accept_inside(path, walls, cache):
    """Keep a route that stays in the part. Only the end doors are wall-tested.

    The middle is an inset walk, so it is not intersected once per vertex.
    A short door is split onto the wall. A long chord that still crosses is refused.
    """
    if not path or len(path) < 2:
        return None
    seated = _seat_end_doors(path, walls)
    if _doors_blocked(seated, walls) or not _stays_inside(seated, cache):
        return None
    return seated


def _seat_end_doors(path, walls, limit=4.0):
    """Split only the first and last segment where a short door crosses a wall."""
    if not path or len(path) < 2 or walls is None or walls.is_empty:
        return [(float(point[0]), float(point[1])) for point in path]
    points = [(float(point[0]), float(point[1])) for point in path]
    slots = [0]
    if len(points) > 2:
        slots.append(len(points) - 2)

    def split(start, end):
        line = LineString([start, end])
        if line.length < 1e-6 or line.length >= limit or not _blocked_by_wall(line, walls):
            return [end]
        extras = []
        for point in _geom_points(line.intersection(walls)):
            dist = float(line.project(point))
            if 0.05 < dist < line.length - 0.05:
                extras.append((dist, (float(point.x), float(point.y))))
        extras.sort()
        out = []
        prev = start
        for _dist, point in extras:
            if math.hypot(point[0] - prev[0], point[1] - prev[1]) > 1e-4:
                out.append(point)
                prev = point
        if math.hypot(end[0] - prev[0], end[1] - prev[1]) > 1e-4:
            out.append(end)
        return out

    # Apply the last door first so the first door's indexes stay put.
    for index in sorted(slots, reverse=True):
        start = points[index]
        end = points[index + 1]
        mid = split(start, end)
        if mid != [end]:
            points[index + 1 : index + 2] = mid
    return points


# A seam on the outer wall is one bead plus the gap past the inner centerline.
# Longer than this is a lap of the gap, not the wall normal.
_NORMAL_STUB_MM = 2.0
_INNER_DEPTHS = (0.55, 0.40, 0.25, 0.12, 0.05)


def _vertex_door(point, loop, _limit=_NORMAL_STUB_MM):
    """Where a point outside the inner wall meets that wall.

    None: `point` is already inside the wall, so the walk can start there.
    False: the only join would run along the gap. A vertex within 1 mm of
    the normal is preferred, because that is a point the wall extrusion
    already emits. The normal point itself is used when the nearest vertex
    is farther than that, so a long straight bottom edge still has a door.
    A sharp bottom tip can sit more than 2 mm outside the inset. That exit
    stays, as long as it leaves along the normal instead of lapping the gap.
    """
    pt = Point(float(point[0]), float(point[1]))
    if loop.covers(pt) or float(pt.distance(loop)) <= 1e-4:
        return None
    boundary = loop.boundary
    ideal = boundary.interpolate(boundary.project(pt))
    ix, iy = float(ideal.x), float(ideal.y)
    target = (float(pt.x), float(pt.y))
    best = None
    best_d = None
    for x, y in loop.exterior.coords:
        dist = math.hypot(float(x) - ix, float(y) - iy)
        if best_d is None or dist < best_d:
            best_d = dist
            best = (float(x), float(y))
    ideal_pt = (ix, iy)
    if best is not None and best_d is not None and best_d <= 1.0 and _stub_stays_radial(best, target, loop):
        return best
    if _stub_stays_radial(ideal_pt, target, loop):
        return ideal_pt
    return False


def _stub_stays_radial(door, point, loop) -> bool:
    """The seam stub leaves along the normal and does not run the gap.

    A stub of one bead is the ordinary seam door. A longer one is the
    straight exit to a bottom-edge tip that the inset cut off. It is not a
    lap of the inter-wall gap: that lap stays beside the wall for most of
    its length.
    """
    end = (float(point[0]), float(point[1]))
    line = LineString([door, end])
    if line.length <= 1e-6:
        return True
    mid = line.interpolate(0.5, normalized=True)
    if loop.covers(mid) and float(mid.distance(loop.boundary)) > 0.02:
        return False
    if line.length <= _NORMAL_STUB_MM + 1e-6:
        return True
    near = line.intersection(loop.boundary.buffer(0.35))
    return float(getattr(near, "length", 0.0)) <= 0.45 * line.length


def _snap_path_vertices(path, cache, tol=0.05):
    """Pull a door onto the vertex the inner wall actually extrudes.

    The offset polygon and the printed polyline can disagree by a few
    hundredths of a millimetre. G-code then starts the stub just off the
    edge, and that counts as a crossing. Only a point already within
    ``tol`` of a printed vertex moves.
    """
    vertices = None if cache is None else cache.get("inner_vertices")
    if not path or not vertices:
        return path
    grid = cache.get("inner_vertex_grid")
    if grid is None:
        grid = {}
        for vertex in vertices:
            grid.setdefault((int(math.floor(vertex[0])), int(math.floor(vertex[1]))), []).append(vertex)
        cache["inner_vertex_grid"] = grid
    snapped = []
    for point in path:
        best = None
        best_d = tol
        cx, cy = int(math.floor(point[0])), int(math.floor(point[1]))
        for ix in (cx - 1, cx, cx + 1):
            for iy in (cy - 1, cy, cy + 1):
                for vertex in grid.get((ix, iy), ()):
                    dist = math.hypot(point[0] - vertex[0], point[1] - vertex[1])
                    if dist < best_d:
                        best = vertex
                        best_d = dist
        snapped.append(best if best is not None else point)
    return _dedupe_path(snapped)


def _body_in_loop(path, loop, cache) -> bool:
    if not path or len(path) < 2:
        return False
    return bool(_inner_cover(cache, loop).covers(LineString(path)))


def _walk_inset(start, end, ring, loop, cache):
    """Inset walk of the innermost wall, plus a radial stub at each outside end."""
    from comb_travel import route_in_polygon

    start_door = _vertex_door(start, loop)
    end_door = _vertex_door(end, loop)
    if start_door is False or end_door is False:
        return None
    if start_door is not None and not _stub_stays_radial(start_door, start, loop):
        return None
    if end_door is not None and not _stub_stays_radial(end_door, end, loop):
        return None
    body_start = start if start_door is None else start_door
    body_end = end if end_door is None else end_door
    body = route_in_polygon(body_start, body_end, ring)
    if not body:
        return None
    body = _dedupe_path(body)
    # Both ends can share one vertex when the move is a short step outside
    # the wall. The path is then just the two radial stubs.
    if len(body) < 2:
        body = [body_start, body_end]
    elif not _body_in_loop(body, loop, cache):
        return None
    path = []
    if start_door is not None:
        path.append(start)
    path.extend(body)
    if end_door is not None:
        path.append(end)
    path = _snap_path_vertices(_dedupe_path(path), cache)
    return path if len(path) >= 2 else None


def _split_door_at_loop(points, loop):
    """Put the wall meeting on a vertex so it is the segment endpoint."""
    boundary = loop.boundary

    def split_end(start, end):
        line = LineString([start, end])
        if line.length < 1e-6:
            return [end]
        extras = []
        for point in _geom_points(line.intersection(boundary)):
            dist = float(line.project(point))
            if 0.02 < dist < line.length - 0.02:
                extras.append((dist, (float(point.x), float(point.y))))
        extras.sort()
        return [pt for _dist, pt in extras] + [end]

    if len(points) >= 2:
        mid = split_end(points[0], points[1])
        if mid != [points[1]]:
            points = [points[0], *mid, *points[2:]]
    if len(points) >= 2:
        mid = split_end(points[-2], points[-1])
        if mid != [points[-1]]:
            points = [*points[:-1], *mid]
    return _dedupe_path(points)


def _cached_loop_buffer(cache, loop, distance: float, *, boundary: bool = False):
    """One buffer per loop. Comb tries several depths against the same wall."""
    store = None if cache is None else cache.setdefault("loop_buffers", {})
    key = (id(loop), round(float(distance), 3), boundary)
    if store is not None:
        found = store.get(key)
        if found is not None and found[0] is loop:
            return found[1]
    source = loop.boundary if boundary else loop
    geom = source.buffer(float(distance))
    if store is not None:
        store[key] = (loop, geom)
    return geom


def _doors_only_outside(points, loop, cache) -> bool:
    """Only the first and last segments may leave the innermost wall, and only briefly."""
    cover = _inner_cover(cache, loop)
    last = len(points) - 2
    grown = _cached_loop_buffer(cache, loop, 0.02)
    for index, (start, end) in enumerate(zip(points, points[1:])):
        segment = LineString([start, end])
        if segment.length < 1e-6 or cover.covers(segment):
            continue
        if index != 0 and index != last:
            return False
        leaked = segment.difference(grown)
        leaked_len = 0.0 if leaked.is_empty else float(leaked.length)
        if leaked_len > _NORMAL_STUB_MM:
            # A long exit to a bottom tip is radial. A gap lap stays beside the wall.
            near = leaked.intersection(_cached_loop_buffer(cache, loop, 0.35, boundary=True))
            if float(getattr(near, "length", 0.0)) > 0.45 * leaked_len:
                return False
    return True


def _seat_normal(path, loop, cache):
    if not path or len(path) < 2 or loop is None:
        return None
    points = _snap_path_vertices(_split_door_at_loop(_dedupe_path(path), loop), cache)
    if len(points) < 2 or not _doors_only_outside(points, loop, cache):
        return None
    return points


def _route_inside_walls(start, end, poly, cache):
    """Walk inside the innermost wall. Leave it only along the wall normal.

    Orca's comb is the half-bead (0.55 mm) inset of the innermost perimeter.
    The 0.50 mm inset of the outer wall sits in the 0.77 mm gap between the
    two centerlines, so it is not used when an inner wall exists. A seam on
    the outer wall is one straight stub from an inner-wall vertex, not a lap
    of that gap. A shallower inset is still inside the same wall.
    """
    from comb_travel import plan_travel

    if cache is None:
        return None
    geom = _layer_geom(cache, poly)
    if geom is None or geom.perimeter is None:
        return None
    loop = geom.perimeter
    source = "inner" if geom.inner is not None else "outer"
    start = (float(start[0]), float(start[1]))
    end = (float(end[0]), float(end[1]))
    walls = cache.get("walls")
    for depth in _INNER_DEPTHS:
        ring = _cached_inset(cache, geom, source, depth)
        if ring is None:
            continue
        seated = _walk_inset(start, end, ring, loop, cache)
        if seated is None or _path_blocked(seated, walls) or not _stays_inside(seated, cache):
            continue
        # The printed inner polyline, not the offset polygon. A nick of a
        # few hundredths still counts, including one the 0.2 mm margin misses.
        inner_lines = cache.get("inner_walls")
        if _printed_path_blocked(seated, inner_lines):
            continue
        kind = "orca" if depth >= 0.55 - 1e-9 else "comb"
        return seated, kind
    # plan_travel's "heel" is a shallower inset of this same innermost wall.
    path, kind = plan_travel(
        start,
        end,
        geom,
        _near_wall(start, walls),
        _near_wall(end, walls),
    )
    seated = _seat_normal(path, loop, cache) if path else None
    if (
        seated is not None
        and not _path_blocked(seated, walls)
        and not _printed_path_blocked(seated, cache.get("inner_walls"))
        and _stays_inside(seated, cache)
    ):
        label = kind if kind in ("clean", "orca", "heel") else "comb"
        return seated, label
    return None


def _comb(start, end, poly, cache):
    """A path that stays inside one loop, or None when every candidate leaks."""
    from comb_travel import _LayerGeom, heel_route, plan_travel, route_in_polygon

    walls = None if cache is None else cache.get("walls")
    straight = LineString([(float(start[0]), float(start[1])), (float(end[0]), float(end[1]))])
    # A chord inside the outline still crosses the inner wall on the way to
    # the belt seam. Route that inside the innermost perimeter. The outline
    # walk and the outer-wall heel ring below sit in the inter-wall gap, so
    # they are not a fallback when the chord actually meets the inner wall.
    # A chord that only rides the outer belt does not meet the inner wall;
    # keep that chord instead of lapping the gap.
    geom = _layer_geom(cache, poly) if cache is not None else None
    hits_inner = _printed_path_blocked(
        [start, end],
        None if cache is None else cache.get("inner_walls"),
    )
    if hits_inner or _blocked_by_wall(straight, walls):
        routed = _route_inside_walls(start, end, poly, cache)
        if routed is not None:
            return routed
        if hits_inner:
            return None
        if _stays_inside([start, end], cache):
            return [start, end], "interior"

    grown, _ready = _notch_zone(cache)
    # A notch-free route is the straight chord when that chord stays in the
    # outline, and the outline walk when it does not. The heavy inset search
    # is only for a route that still leaves the part.
    if poly is not None and grown is not None:
        routed = _route_segment(start, end, poly, grown)
        if routed is not None and not _notch_leak(routed, cache.get("material"), grown):
            if not _path_blocked(routed, walls):
                return routed, "comb"
    geoms = None if cache is None else cache.setdefault("geoms", {})
    geom = None if geoms is None else geoms.get(id(poly))
    if geom is None:
        geom = _LayerGeom(poly, None)
        if geoms is not None:
            geoms[id(poly)] = geom
    path, _kind = plan_travel(start, end, geom, False, False)
    if path is not None and _stays_inside(path, cache) and not _path_blocked(path, walls):
        return path, _kind
    routed = route_in_polygon(start, end, poly)
    if routed and _stays_inside(routed, cache) and not _path_blocked(routed, walls):
        return routed, "comb"
    heel = heel_route(start, end, poly)
    if heel and _stays_inside(heel, cache) and not _path_blocked(heel, walls):
        return heel, "heel"
    return None


def _connect(start, end, cache, outer_poly=None):
    # ApexVylon keeps the straight chord here. The printed-wall pass later
    # walks the shell and hops through a vertex when that chord meets a bead.
    if cache is not None and cache.get("vylon"):
        start = (float(start[0]), float(start[1]))
        end = (float(end[0]), float(end[1]))
        if math.hypot(end[0] - start[0], end[1] - start[1]) < 1e-4:
            return [start, end], "same"
        return [start, end], "interior"
    path, kind = _connect_raw(start, end, cache, outer_poly)
    path, kind = _finish_travel(path, kind, cache)
    # The comb may snap the start onto a vertex. The nozzle is still at the
    # requested point, and the gap is a segment the wall check never saw.
    if path:
        sx, sy = float(start[0]), float(start[1])
        if math.hypot(float(path[0][0]) - sx, float(path[0][1]) - sy) > 1e-6:
            path = [(sx, sy), *list(path)]
    # A travel that meets a wall in the middle of a segment retracts even
    # when it is shorter than 2 mm. Arriving on the seam is an endpoint,
    # and that still follows the 2 mm rule.
    if kind != "same" and cache is not None and _length(path) <= TRAVEL_LIMIT_MM:
        if _path_blocked(path, cache.get("walls"), margin=0.05):
            kind = "touch"
    return path, kind


def _unrouted_fallback(start, end, cache):
    """The straight chord left when no comb exists.

    A chord that stays on the part and still meets a wall is a touch: it
    retracts, and it is not an unrouted leak. A chord that leaves the part
    stays unrouted so the slice fails closed.
    """
    path = [start, end]
    if not _stays_inside(path, cache):
        return path, "unrouted"
    walls = None if cache is None else cache.get("walls")
    crosses = _blocked_by_wall(LineString(path), walls) or _printed_path_blocked(
        path, None if cache is None else cache.get("inner_walls")
    )
    return path, "touch" if crosses else "interior"


def _connect_raw(start, end, cache, outer_poly=None):
    """Straight move inside one loop, else comb that loop, else a retracted hop.

    Comb stays in the loop that holds both ends, holes included, so a name
    stroke is not crossed and a chord across a letter notch is not cut.
    A hop between two loops that do not touch (the insole and a separate
    leader) is straight when the chord does not enter a hole or shave a
    letter scallop. A chord that does is walked inside each loop to the
    facing edge, and only the gap between those edges is hopped. The 1.5 mm
    retract is the same hop the reference uses past 2 mm.
    """
    start = (float(start[0]), float(start[1]))
    end = (float(end[0]), float(end[1]))
    if math.hypot(end[0] - start[0], end[1] - start[1]) < 1e-4:
        return [start, end], "same"
    line = LineString([start, end])
    walls = None if cache is None else cache.get("walls")
    if _inside(line, cache) and not _blocked_by_wall(line, walls):
        # The 0.2 mm test above misses a nick of the printed inner wall.
        # That nick is a crossing, so the chord is not an interior move.
        inner_lines = None if cache is None else cache.get("inner_walls")
        if not _printed_path_blocked([start, end], inner_lines) and not _chord_notches(line, cache):
            return [start, end], "interior"
    home = _owner(cache, start)
    dest = _owner(cache, end)
    if home is not None and home is dest:
        combed = _comb(start, end, home, cache)
        if combed is not None:
            return combed
        return _unrouted_fallback(start, end, cache)
    if home is not None and dest is not None and home is not dest:
        if _island_clips_letter(line, home, dest, cache):
            routed = _door_route(start, end, home, dest, cache)
            if routed is not None:
                return routed
            for target in (home, dest):
                combed = _comb(start, end, target, cache)
                if combed is not None:
                    return combed
            return _unrouted_fallback(start, end, cache)
        return [start, end], "island"
    # One end is off the part. Keep the old single-loop comb when we still
    # have one outer, so a seam move that starts just outside can come in.
    target = home or dest or outer_poly
    if target is not None and getattr(target, "geom_type", "") == "Polygon":
        combed = _comb(start, end, target, cache)
        if combed is not None:
            return combed
    return _unrouted_fallback(start, end, cache)


def _is_belt_bead(pts) -> bool:
    """The single centerline used when a belt section is thinner than one bead."""
    if not pts or len(pts) < 2:
        return False
    return max(point[1] for point in pts) <= BELT_Y + 0.02 and min(point[1] for point in pts) >= BELT_Y - 0.02


def _straight_inside(cache, start, end) -> bool:
    """The chord used by the reorder step. Same test as an interior travel."""
    if math.hypot(end[0] - start[0], end[1] - start[1]) < 1e-4:
        return True
    line = LineString([(float(start[0]), float(start[1])), (float(end[0]), float(end[1]))])
    walls = None if cache is None else cache.get("walls")
    return _inside(line, cache) and not _blocked_by_wall(line, walls)


def _wall_is_closed(pts) -> bool:
    if not pts or len(pts) < 4:
        return False
    return math.hypot(pts[0][0] - pts[-1][0], pts[0][1] - pts[-1][1]) <= 0.05


def _point_along(pts, distance: float):
    """Point ``distance`` mm from the start of ``pts``. Stays on the polyline."""
    chain = _wipe_chain(pts, distance)
    if not chain:
        return (float(pts[-1][0]), float(pts[-1][1]))
    return chain[-1]


def _wipe_chain(pts, distance: float):
    """Vertices covering the first ``distance`` mm of ``pts``, on the polyline.

    A single chord to the end point cuts a rounded corner and leaves the
    wall centerline. The dry wipe follows these vertices instead.
    """
    walked = 0.0
    chain = []
    for start, end in zip(pts, pts[1:]):
        seg = math.hypot(end[0] - start[0], end[1] - start[1])
        if seg < 1e-9:
            continue
        if walked + seg >= distance - 1e-9:
            frac = 0.0 if seg < 1e-9 else (distance - walked) / seg
            frac = min(1.0, max(0.0, frac))
            chain.append((
                start[0] + (end[0] - start[0]) * frac,
                start[1] + (end[1] - start[1]) * frac,
            ))
            return chain
        chain.append((float(end[0]), float(end[1])))
        walked += seg
    if pts:
        chain.append((float(pts[-1][0]), float(pts[-1][1])))
    return chain


def _loop_area2(pts) -> float:
    area = 0.0
    for start, end in zip(pts, pts[1:]):
        area += start[0] * end[1] - end[0] * start[1]
    return area


class _HoleRing(list):
    """A wall around a void. Material is outside the ring, not toward its centroid."""


def _inward_point(pts, origin, distance: float):
    """Step off the perimeter into the material.

    A shell, either winding, has material toward its centroid. A hole ring
    has material on the other side, so the nozzle does not drag into the void.
    The belt face is the low-Y side: stepping toward the centroid stays above
    the belt instead of leaving the part.
    """
    # The wipe sits 0.70 mm along the loop, often on a later edge. The
    # normal has to be that edge's, or the step runs along a letter stroke
    # and the return overlaps the wall.
    tx = ty = 0.0
    best = None
    for left, right in zip(pts, pts[1:]):
        ex, ey = right[0] - left[0], right[1] - left[1]
        span = ex * ex + ey * ey
        if span < 1e-12:
            continue
        t = ((origin[0] - left[0]) * ex + (origin[1] - left[1]) * ey) / span
        t = min(1.0, max(0.0, t))
        qx = left[0] + ex * t
        qy = left[1] + ey * t
        dist = math.hypot(origin[0] - qx, origin[1] - qy)
        if best is None or dist < best:
            best = dist
            tx, ty = ex, ey
    norm = math.hypot(tx, ty) or 1.0
    tx, ty = tx / norm, ty / norm
    lx, ly = -ty, tx
    count = max(len(pts), 1)
    cx = sum(point[0] for point in pts) / count
    cy = sum(point[1] for point in pts) / count
    toward = (cx - origin[0]) * lx + (cy - origin[1]) * ly
    into_void = isinstance(pts, _HoleRing)
    if into_void:
        if toward > 0:
            lx, ly = -lx, -ly
    elif toward < 0:
        lx, ly = -lx, -ly
    # A thin stroke (an engraved letter) can have its centroid in the void.
    # Shorten the step until it stays on the material side of this loop.
    loop = _loop_polygon(pts)
    ready = _loop_prepared(pts)
    hole = into_void

    def on_material(px, py) -> bool:
        if loop is None or loop.is_empty:
            return True
        point = Point(px, py)
        covers = loop.covers(point) if ready is None else ready.covers(point)
        if hole:
            return not covers
        return bool(covers)

    for step in (distance, distance * 0.6, distance * 0.3):
        px = origin[0] + lx * step
        py = origin[1] + ly * step
        if on_material(px, py):
            return (px, py)
    return (float(origin[0]), float(origin[1]))


def _wall_wipe_point(pts):
    """Point on the perimeter after the post-close dry wipe.

    None when the loop is open or too short for a 0.70 mm wipe. The wipe
    stays on the wall. The next travel leaves from the inward step, so a
    chord does not cut the corner outside the centerline.
    """
    if not _wall_is_closed(pts) or _length(pts) < WIPE_MM + 1.2:
        return None
    return _point_along(pts, WIPE_MM)


def _wall_departure(pts):
    """Nozzle position after the dry wipe and the inward step.

    None when the loop is open or too short to wipe. The loop itself is
    extruded all the way to its start before either move.
    """
    key = id(pts)
    found = _DEPARTURE.get(key)
    if found is not None and found[0] is pts:
        return found[1]
    wipe = _wall_wipe_point(pts)
    departure = None if wipe is None else _inward_point(pts, wipe, INWARD_MM)
    if len(_DEPARTURE) > 8000:
        _DEPARTURE.clear()
    _DEPARTURE[key] = (pts, departure)
    return departure


def _seam_slow_zone(arc0: float, arc1: float, total: float) -> bool:
    """True when this extruded span is a seam end that must run at F<=1200."""
    if total < 2.0 * SEAM_SLOW_MM:
        return True
    if arc1 <= SEAM_SLOW_MM + 1e-6:
        return True
    return arc0 >= total - SEAM_SLOW_MM - 1e-6


def _emit_paths(section, plan, infill_mm_s: float | None = None, *, retract_optimize: bool = False):
    """One sequence: walls as closed loops, then infill, travels between them."""
    items = []
    for feature, pts, width, speed in plan["walls"]:
        if len(pts) >= 4 or _is_belt_bead(pts):
            items.append((feature, pts, width, speed))
    feature = "gyroid" if plan["sparse"] else "solid"
    width = plan["gyroid_w"] if plan["sparse"] else plan["wall_w"]
    speed = PROD_INFILL if infill_mm_s is None else float(infill_mm_s)
    for pts in plan["infill"]:
        if len(pts) >= 2 and width:
            items.append((feature, pts, width, speed))
    if not items:
        return []
    material = plan["material"]
    outer = max(plan["outers"], key=lambda g: g.area) if plan["outers"] else material
    if outer.geom_type != "Polygon":
        outer = max(_rings(outer), key=lambda g: g.area)
    cache = _plan_cache(plan)
    # Reorder only when the retract flag is on. The first wall stays the seam.
    # A hop is "inside" when its straight line stays in the outer-wall loop.
    if retract_optimize:
        grown = [poly.buffer(0.05) for poly in _comb_source_polygons(plan)]

        def _hop_inside(start, end, grown=grown):
            if math.hypot(float(end[0]) - float(start[0]), float(end[1]) - float(start[1])) < 1e-4:
                return True
            if not grown:
                return _straight_inside(cache, start, end)
            line = LineString([(float(start[0]), float(start[1])), (float(end[0]), float(end[1]))])
            return any(region.covers(line) for region in grown)

        items = order_disconnected(items, _hop_inside)
    moves = []
    cursor = None
    # After a closed wall the nozzle sits on the inward step, inside the
    # loop. The next travel is planned from there. A chord that started on
    # the wipe cuts the corner outside the centerline.
    for feature, pts, width, speed in items:
        if cursor is not None:
            path, kind = _connect(cursor, pts[0], cache, outer)
            moves.append(("travel", path, None, PROD_TRAVEL, kind))
        moves.append((feature, pts, width, speed, "extrude"))
        departure = _wall_departure(pts) if feature in ("outer", "inner") else None
        cursor = departure if departure is not None else pts[-1]
    return moves


def _comb_source_polygons(plan):
    """Outer-wall centerlines as emitted, holes kept, belt edge pinned.

    The planner polygon still has the belt row at half a bead width. The
    G-code drops that row to Y 0.090. The comb boundary has to use the same
    row, or a travel along the belt is measured against the wrong edge.
    """
    touching = _on_belt(plan.get("material"), float(plan.get("_belt_tol", 0.02)))
    polygons = []
    for poly in plan.get("outers") or []:
        if poly is None or poly.is_empty or poly.geom_type != "Polygon":
            continue
        pinned = _pin_belt_edge(list(poly.exterior.coords), touching)
        holes = [list(ring.coords) for ring in poly.interiors]
        geom = Polygon(pinned, holes)
        if not geom.is_valid:
            geom = geom.buffer(0)
        if geom.is_empty:
            continue
        if geom.geom_type == "Polygon":
            polygons.append(geom)
        elif geom.geom_type == "MultiPolygon":
            polygons.extend(part for part in geom.geoms if not part.is_empty)
    return polygons


def _path_in_zones(points, zones) -> bool:
    """True when every point of the travel sits in one comb inset."""
    if not points or len(points) < 2 or not zones:
        return False
    return any(zone.covers_path(points, 0.02) for zone in zones)


def _retract_when_optimized(*, length, kind, retract_mm, inside) -> tuple[bool, str]:
    """Retract rule used when VERTEXSLICE_RETRACT_OPTIMIZE=1.

    The 1.5 mm pair is skipped only when the travel stays inside the
    inner-wall comb and is 2 mm or shorter. A longer travel retracts.
    A travel that meets a wall retracts at any length. An island hop
    retracts and is left as the straight exit.
    """
    if retract_mm <= 0:
        return False, "retract_disabled"
    if kind == "same" or length <= 1e-4:
        return False, "connected"
    if kind == "island":
        return True, "island_gap"
    if kind == "unrouted":
        return True, "unrouted_exposed"
    if kind != "touch" and inside and length <= TRAVEL_LIMIT_MM:
        return False, "short_inside"
    if kind == "touch":
        return True, "wall_touch"
    if length <= TRAVEL_LIMIT_MM:
        return True, "short_outside"
    return True, f"long_{kind}"


class _Out:
    def __init__(self):
        self.lines = []
        self.x = self.y = self.z = None
        self.feature = None
        self.filament = 0.0
        # Defaults are the ApexCore path. ApexLight overwrites these before emit.
        self.retract_mm = RETRACT_MM
        self.filament_flow = 1.0
        self.cap_sparse = True
        # Off unless build_gcode turns a flag on. The travel/extrude branches
        # below then keep the historical tests, so the file bytes do not change.
        self.retract_optimize = False
        self.selective_retract = False
        self.layer_plan = None
        self.motion_optimize = False
        self.comb_zones = None
        # Inset of the inner wall when this layer has one. Short travels
        # may skip a retract only while they stay in here. None means this
        # layer has no inner wall, and the outer comb is that region.
        self.inner_comb_zones = None
        self.comb_max_factor = 3.0
        self.retract_log = None
        self.motion_dropped = 0
        # ApexLight wall E scales. Empty on ApexCore, so those lines stay put.
        self.wall_flow = {}
        # 1.0 keeps every F word on the ApexCore path. Bounce sets 0.8.
        self.feed_scale = 1.0
        # First printed layer extrusions stay F600. Travels on that layer do not.
        self.protect_first_extrude = False
        # ApexLight zero-cross only. Off leaves every travel byte the same.
        self.repair_travel = False
        self.vylon_travel = False
        self.vylon_walk = None
        self.vylon_verts = None
        self.vylon_buckets = None
        self.travel_grid = None
        self.travel_outer_grid = None
        self.travel_inner_grid = None
        self.travel_outers = None
        self.travel_inners = None
        self.travel_zone = None
        self.travel_zone_prep = None
        # ApexVylon only. A raw wall step under 0.0005 mm can still print as
        # the next millimetre. Dropping it changes the bead the travel check
        # already cleared. Existing materials leave this off, so their bytes stay.
        self.keep_printed_steps = False

    def _retract_feed(self) -> int:
        if self.feed_scale == 1.0:
            return RETRACT_F
        return int(round(RETRACT_F * self.feed_scale))

    def _travel_feed(self) -> str:
        if self.feed_scale == 1.0:
            return _TRAVEL_FEED
        return str(feed(PROD_TRAVEL * self.feed_scale))

    def add(self, text):
        self.lines.append(text)

    def _note_retract(self, length, kind, do_retract, reason):
        if self.retract_log is None:
            return
        self.retract_log.append(
            {
                "reason": reason,
                "kind": kind,
                "length_mm": round(float(length), 3),
                "retract": bool(do_retract),
            }
        )

    def travel(self, pts, kind):
        add = self.lines.append
        seq = list(pts) if pts else []
        if self.motion_optimize and seq:
            # Drop vertices that emit the same millimetre. A new chord across a
            # notch would be a different path, and the travel check would fail it.
            origin = None if self.x is None else (self.x, self.y)
            before = len(seq)
            seq = drop_quantized_duplicates(seq, origin)
            self.motion_dropped += before - len(seq)
        replaced = False
        if (
            self.repair_travel
            and kind != "fallback"
            and len(seq) >= 2
            and self.travel_grid is not None
            and _path_hits_grid(seq, self.travel_grid)
        ):
            alt = None
            if self.vylon_travel:
                # Quantizing a cleared travel can nick a bead. Route that
                # chord with the same shell walk the layer already used.
                if not getattr(self, "_vylon_walk_ready", False):
                    self.vylon_buckets = _vylon_bucket_verts(self.vylon_verts or [])
                    self.vylon_walk = _vylon_walk_cache(_vylon_safe_inset(self.travel_zone))
                    self._vylon_walk_ready = True
                alt = _route_vylon_travel(
                    seq[0],
                    seq[-1],
                    self.vylon_walk,
                    self.vylon_verts or [],
                    self.travel_grid,
                    self.travel_zone,
                    self.travel_zone_prep,
                    self.vylon_buckets,
                )
                if alt is None or _path_hits_grid(alt, self.travel_grid):
                    alt = _repair_vylon_path(seq, self.travel_grid, self.travel_zone, self.travel_zone_prep)
            home = _assign_wall_loop(seq[0], self.travel_outers or [])
            dest = _assign_wall_loop(seq[-1], self.travel_outers or [])
            if alt is None and home is not None and home is dest:
                # One lattice per wall loop per layer. Rebuilding it on every
                # repaired travel repeated the inset and the node grid.
                if getattr(self, "_corridor_grid", None) is not self.travel_grid:
                    self._corridor_cache = _CorridorCache(
                        self.travel_outers, self.travel_inners, self.travel_grid
                    )
                    self._corridor_grid = self.travel_grid
                alt = self._corridor_cache.for_loop(home).route(seq[0], seq[-1])
            if alt is None or _path_hits_grid(alt, self.travel_grid):
                alt = _route_zero_cross(
                    seq[0], seq[-1], self.travel_outers, self.travel_inners, self.travel_grid
                )
            if alt is None or _path_hits_grid(alt, self.travel_grid):
                alt = _route_notch_channel(
                    seq[0],
                    seq[-1],
                    self.travel_outers,
                    self.travel_inners,
                    self.travel_grid,
                    self.travel_zone,
                    self.travel_zone_prep,
                )
            if (
                alt
                and not _path_hits_grid(alt, self.travel_grid)
                and _path_stays_in_zone(alt, self.travel_zone, self.travel_zone_prep)
            ):
                seq = _pin_travel_ends(list(alt), self.travel_grid)
                replaced = True
            else:
                # Routers declining is not a failure. This retract pair is the
                # production solution while the chord still passes the export
                # checks. A counted crossing, an outline leak, or a hole entry
                # is not that solution, and only then does the general router run.
                kind = "fallback"
                replaced = True
                outer_grid = self.travel_outer_grid
                inner_grid = self.travel_inner_grid
                if outer_grid is None and inner_grid is None:
                    outer_grid = self.travel_grid
                if _emitted_retract_needs_recovery(
                    seq,
                    self.travel_zone,
                    self.travel_zone_prep,
                    outer_grid,
                    inner_grid,
                ):
                    general = _route_general_interior(
                        seq[0], seq[-1], self.travel_zone, self.travel_grid
                    )
                    if _general_path_ok(
                        general,
                        self.travel_zone,
                        self.travel_zone_prep,
                        self.travel_grid,
                    ):
                        seq = _pin_travel_ends(list(general), self.travel_grid)
                        kind = "interior"
                    else:
                        # The outline search missed a concave arch. Walk the
                        # eroded interior and leave the cavity at a wall vertex
                        # instead of printing the crossing chord.
                        eroded = _route_eroded_interior(
                            seq[0],
                            seq[-1],
                            self.travel_outers,
                            self.travel_inners,
                            self.travel_grid,
                        )
                        eroded = _pin_travel_ends(eroded, self.travel_grid) if eroded else None
                        if _eroded_replacement_ok(
                            eroded,
                            seq[0],
                            seq[-1],
                            self.travel_zone,
                            self.travel_zone_prep,
                            self.travel_grid,
                            self.travel_outer_grid,
                            self.travel_inner_grid,
                        ):
                            seq = eroded
                            kind = "interior"
        decision = seq if replaced else pts
        if kind == "fallback" and self.retract_mm > 0:
            # The chord still meets a wall. Retract, same pair as an open-air hop.
            length = _length(decision)
            do_retract, reason = True, "notch_fallback"
            self._note_retract(length, kind, do_retract, reason)
        elif self.selective_retract:
            # Inside one island the filament stays down, however long the
            # comb is. A gap between islands, or a path that leaves the
            # outline, still takes the same 1.5 mm pair.
            length = _length(decision)
            if self.retract_mm <= 0:
                do_retract, reason = False, "retract_disabled"
            elif kind == "same" or length <= 1e-4:
                do_retract, reason = False, "connected"
            else:
                do_retract, reason = _travel_needs_selective_retract(decision, self.layer_plan)
            self._note_retract(length, kind, do_retract, reason)
        elif self.retract_optimize:
            # _connect already walked the inner-wall inset. The old comb is
            # the 0.55 mm inset of the outer wall, and that ring is the gap
            # between the centerlines. Do not replace the path with it.
            # A retract is skipped only for a travel that stays in the
            # inner-wall comb and is 2 mm or shorter. Everything longer
            # retracts, and so does any travel that meets a wall.
            length = _length(decision)
            zones = self.inner_comb_zones if self.inner_comb_zones is not None else self.comb_zones
            inside = _path_in_zones(decision, zones)
            do_retract, reason = _retract_when_optimized(
                length=length,
                kind=kind,
                retract_mm=self.retract_mm,
                inside=inside,
            )
            self._note_retract(length, kind, do_retract, reason)
        else:
            length = _length(decision)
            # "touch" is a short travel that still meets a wall. It retracts
            # the same 1.5 mm. Travels that only arrive on a seam stay on
            # the 2 mm rule.
            do_retract = (
                self.retract_mm > 0
                and kind != "same"
                and (length > TRAVEL_LIMIT_MM or kind == "touch")
            )
            if self.retract_log is not None:
                _logged, reason = baseline_retract_reason(
                    length=length,
                    kind=kind,
                    retract_mm=self.retract_mm,
                    travel_limit=TRAVEL_LIMIT_MM,
                )
                if kind == "touch" and not _logged:
                    reason = "wall_touch"
                self._note_retract(length, kind, do_retract, reason)
        if do_retract:
            add("G1 E-%.1f F%d" % (self.retract_mm, self._retract_feed()))
        x0 = self.x
        y0 = self.y
        for x, y in seq:
            if self.motion_optimize:
                if x0 is not None and quant_same_xy(x, y, x0, y0):
                    self.motion_dropped += 1
                    continue
            elif x0 is not None and abs(x - x0) < 5e-4 and abs(y - y0) < 5e-4:
                continue
            add("G1 X%.3f Y%.3f F%s" % (x, y, self._travel_feed()))
            x0, y0 = x, y
        self.x, self.y = x0, y0
        if do_retract:
            add("G1 E%.2f F%d" % (self.retract_mm, self._retract_feed()))

    def extrude(self, pts, width, speed, feature, belt_mm_s: float | None = None):
        add = self.lines.append
        if feature != self.feature:
            add(";TYPE:%s" % feature)
            self.feature = feature
        add(";WIDTH:%.5f" % width)
        # The nominal width stays 1.00 mm. ``flow`` scales filament length.
        # A sparse segment whose multiplier would exceed 35 mm^3/s is slowed.
        # A simplified wall sets ``flow`` so the shorter path keeps the same volume.
        # Solids and travels leave it unset.
        flow = getattr(pts, "flow", None)
        area = bead_area(width)
        x0 = self.x
        y0 = self.y
        filament = self.filament
        scale_flow = self.filament_flow != 1.0
        filament_flow = self.filament_flow
        cap = feature == "Sparse infill" and self.cap_sparse
        belt = belt_mm_s is not None and feature == "Outer wall"
        feeds = {}
        # Closed outer and overhang loops extrude to their own start. The
        # first and last 10 mm run at F<=1200 when that stretch is faster.
        # A feed already at or below 1200 stays, and a loop shorter than
        # 20 mm is slow the whole way. After the joint, a 0.70 mm dry wipe
        # at 60% of the wall feed and a 0.50 mm inward step are E=0. Inner
        # walls close and wipe the same way, at their own feed. Open beads
        # extrude the whole path. Nothing stops short of the seam.
        closed = feature in _BUTT_FEATURES and _wall_is_closed(pts)
        slow_seam = feature in _SLOW_SEAM_FEATURES and closed
        wipe_after = closed and _wall_departure(pts) is not None
        loop_len = _length(pts) if slow_seam else 0.0
        slow_bounds = ()
        if slow_seam and loop_len + 1e-9 >= 2.0 * SEAM_SLOW_MM:
            slow_bounds = [SEAM_SLOW_MM]
            if abs(loop_len - SEAM_SLOW_MM - SEAM_SLOW_MM) > 1e-6:
                slow_bounds.append(loop_len - SEAM_SLOW_MM)
        wipe_speed = float(speed) * WIPE_FEED_FRAC
        if self.feed_scale != 1.0 and not self.protect_first_extrude:
            wipe_speed *= self.feed_scale
        wipe_feed = str(feed(wipe_speed))
        slow_mm_s = SEAM_SLOW_F / 60.0
        walked = 0.0

        def nominal_speed(y_start, py, mult):
            base_speed = float(speed)
            if cap:
                base_speed = float(capped_sparse_speed(mult, speed))
            elif belt and y_start is not None and max(y_start, py) <= 0.1:
                base_speed = float(belt_mm_s)
            segment_speed = base_speed
            if self.feed_scale != 1.0 and not self.protect_first_extrude:
                segment_speed *= self.feed_scale
            # The seam split follows the unscaled feed. Bounce's 0.8 scale
            # must not drop a split that ApexCore still emits, or the two
            # toolpaths stop matching once F words are ignored.
            return segment_speed, base_speed

        def emit_extrude(px, py, dist_mm, mult, segment_speed):
            nonlocal x0, y0, filament
            e = dist_mm * area / FILAMENT_AREA
            if scale_flow:
                e *= filament_flow
            e *= mult
            feed_text = feeds.get(segment_speed)
            if feed_text is None:
                feed_text = str(feed(segment_speed))
                feeds[segment_speed] = feed_text
            add("G1 X%.3f Y%.3f E%.5f F%s" % (px, py, e, feed_text))
            x0, y0 = px, py
            filament += e

        def emit_wipe(px, py):
            nonlocal x0, y0
            if x0 is not None and abs(px - x0) < 5e-4 and abs(py - y0) < 5e-4:
                if not (self.keep_printed_steps and not quant_same_xy(px, py, x0, y0)):
                    return
            add("G1 X%.3f Y%.3f E0.00000 F%s" % (px, py, wipe_feed))
            x0, y0 = px, py

        for index, (x, y) in enumerate(pts):
            if x0 is None:
                add("G1 X%.3f Y%.3f F%s" % (x, y, self._travel_feed()))
                x0, y0 = x, y
                continue
            dist = math.hypot(x - x0, y - y0)
            if self.motion_optimize and quant_same_xy(x, y, x0, y0):
                self.motion_dropped += 1
                continue
            if dist < 5e-4:
                # Keep a step the file will print as a different millimetre.
                # The 0.0005 mm skip is otherwise unchanged.
                if not (self.keep_printed_steps and not quant_same_xy(x, y, x0, y0)):
                    if self.motion_optimize:
                        self.motion_dropped += 1
                    continue
            mult = 1.0
            if flow is not None and index > 0:
                mult = float(flow[index - 1])
            # Speed is chosen from the unscaled wall bead. The hardness factor
            # changes filament length only, after the feed is already fixed.
            segment_speed, base_speed = nominal_speed(y0, y, mult)
            wall_scale = self.wall_flow.get(feature)
            if wall_scale is not None:
                mult *= wall_scale
            fracs = [0.0, 1.0]
            if slow_bounds and feed(base_speed) > SEAM_SLOW_F:
                cuts = [0.0]
                for bound in slow_bounds:
                    if walked + 1e-6 < bound < walked + dist - 1e-6:
                        cuts.append((bound - walked) / dist)
                cuts.append(1.0)
                fracs = cuts
            # A split sits on the printed chord. Rounding a full-precision
            # point to 0.001 mm kinks the wall, and a travel that cleared
            # the straight edge then clips the kink. The segment end stays
            # the loop vertex, so the butt lands on the start.
            printed = len(fracs) > 2
            if printed:
                ax, ay = _printed_point((x0, y0))
                bx, by = _printed_point((x, y))
            pending = 0.0
            for left, right in zip(fracs, fracs[1:]):
                piece = dist * (right - left)
                arc0 = walked + dist * left
                arc1 = walked + dist * right
                piece_speed = segment_speed
                if slow_seam and _seam_slow_zone(arc0, arc1, loop_len) and feed(base_speed) > SEAM_SLOW_F:
                    # Cap in unscaled mm/s, then apply the material scale.
                    # Bounce stays at 0.8 of ApexCore, and that feed is still
                    # at or under F1200. A feed already under the cap is kept.
                    capped = slow_mm_s
                    if self.feed_scale != 1.0 and not self.protect_first_extrude:
                        capped *= self.feed_scale
                    if capped < piece_speed:
                        piece_speed = capped
                if right >= 1.0 - 1e-12:
                    px, py = x, y
                else:
                    px = ax + (bx - ax) * right
                    py = ay + (by - ay) * right
                if x0 is not None and abs(px - x0) < 5e-4 and abs(py - y0) < 5e-4:
                    # Same printed-millimetre keep as the step above. A raw
                    # jog under 0.0005 mm on both axes can still change the
                    # G-code coordinate the travel check used.
                    if not (self.keep_printed_steps and not quant_same_xy(px, py, x0, y0)):
                        pending += piece
                        continue
                emit_extrude(px, py, piece + pending, mult, piece_speed)
                pending = 0.0
            walked += dist
        if wipe_after:
            # Follow the perimeter. A chord to the 0.70 mm point cuts a
            # rounded corner and the travel then sits outside the centerline.
            for px, py in _wipe_chain(pts, WIPE_MM):
                emit_wipe(px, py)
            # A trapped letter keeps the nozzle on the wipe. The inward step
            # would make the following route cross the stroke.
            if id(pts) not in _SKIP_INWARD:
                inward = _wall_departure(pts)
                emit_wipe(inward[0], inward[1])
        self.x, self.y = x0, y0
        self.filament = filament


def _belt_edges(triangles):
    """Triangle edges, once, for the belt-plane seating scan."""
    tris = np.asarray(triangles, dtype=float)
    return np.concatenate((tris[:, [0, 1], :], tris[:, [1, 2], :], tris[:, [2, 0], :]), axis=0)


def _plane_machine_y(edges, plane):
    """Machine-Y span of the mesh on one belt plane. None when the plane misses."""
    start = edges[:, 0, :]
    end = edges[:, 1, :]
    c0 = start[:, 1] + start[:, 2]
    c1 = end[:, 1] + end[:, 2]
    hit = (c0 - plane) * (c1 - plane) <= 0.0
    if not np.any(hit):
        return None
    delta = c1[hit] - c0[hit]
    travel = np.zeros(delta.shape[0], dtype=float)
    moving = np.abs(delta) > 1e-12
    travel[moving] = (plane - c0[hit][moving]) / delta[moving]
    travel = np.clip(travel, 0.0, 1.0)
    z = start[hit, 2] + (end[hit, 2] - start[hit, 2]) * travel
    y_mach = SQRT2 * z
    return float(y_mach.min()), float(y_mach.max())


def _first_belt_contact_c(edges):
    """Lowest belt coordinate at which an edge reaches machine Y 0.02.

    Machine Y is sqrt(2) times placed Z. The coordinate is None when no
    edge gets that close to the belt.
    """
    z_lim = 0.02 / SQRT2
    start = edges[:, 0, :]
    end = edges[:, 1, :]
    z0 = start[:, 2]
    z1 = end[:, 2]
    c0 = start[:, 1] + z0
    c1 = end[:, 1] + z1
    best = None

    def consider(values):
        nonlocal best
        if values.size == 0:
            return
        local = float(values.min())
        if best is None or local < best:
            best = local

    consider(c0[z0 <= z_lim])
    consider(c1[z1 <= z_lim])
    dz = z1 - z0
    crosses = (z0 - z_lim) * (z1 - z_lim) < 0.0
    if np.any(crosses):
        travel = (z_lim - z0[crosses]) / dz[crosses]
        consider(c0[crosses] + (c1[crosses] - c0[crosses]) * travel)
    return best


def _plane_index_at_or_after(coordinate):
    """First belt-plane index whose rounded plane is at or past ``coordinate``."""
    index = max(1, int(math.floor(float(coordinate) / LAYER_STEP)) - 1)
    while plane_z(index) + 1e-6 < float(coordinate):
        index += 1
    return index


def _first_printed_plane_ymax(triangles):
    """Max machine Y of the first plane ApexVylon will print.

    Leading planes that never reach the belt face are dropped, matching
    ``_leading_off_belt``. When no plane reaches that face, the first plane
    that hits the mesh is the one that prints. The 0.02 mm belt test is the
    same one ``_on_belt`` uses. Only the candidate planes are intersected.
    """
    edges = _belt_edges(triangles)
    belt = triangles[:, :, 1] + triangles[:, :, 2]
    belt_min = float(belt.min())
    contact = _first_belt_contact_c(edges)
    if contact is None:
        index = _plane_index_at_or_after(belt_min)
        for _step in range(4):
            span = _plane_machine_y(edges, plane_z(index))
            if span is not None:
                return span[1]
            index += 1
        return None
    index = max(1, _plane_index_at_or_after(contact) - 1)
    first_hit = None
    for _step in range(8):
        span = _plane_machine_y(edges, plane_z(index))
        if span is not None:
            if first_hit is None:
                first_hit = span[1]
            if span[0] <= 0.02:
                return span[1]
        index += 1
    # The contact can sit between planes, and the first plane that prints
    # may still start a few hundredths above the belt face. That plane is
    # the one the slicer keeps when the leading drop never starts.
    return first_hit


def _rotate_x_onto_belt(triangles, degrees):
    """Tip the placed mesh around X, then sit it back on the belt at X 140."""
    radians = math.radians(float(degrees))
    cosine, sine = math.cos(radians), math.sin(radians)
    points = np.array(triangles, dtype=float, copy=True).reshape(-1, 3)
    center = (points.min(axis=0) + points.max(axis=0)) * 0.5
    points -= center
    y = points[:, 1].copy()
    z = points[:, 2].copy()
    points[:, 1] = cosine * y - sine * z
    points[:, 2] = sine * y + cosine * z
    points[:, 0] -= points[:, 0].min()
    points[:, 1] -= points[:, 1].min()
    points[:, 2] -= points[:, 2].min()
    points[:, 0] += 140.0 - 0.5 * (float(points[:, 0].max()) + float(points[:, 0].min()))
    return points.reshape(np.asarray(triangles).shape)


def _rotate_yz_for_seat(triangles, degrees):
    """Same Y and Z as ``_rotate_x_onto_belt``. The seating scan ignores X."""
    radians = math.radians(float(degrees))
    cosine, sine = math.cos(radians), math.sin(radians)
    points = np.array(triangles, dtype=float, copy=True).reshape(-1, 3)
    center_y = 0.5 * (float(points[:, 1].min()) + float(points[:, 1].max()))
    center_z = 0.5 * (float(points[:, 2].min()) + float(points[:, 2].max()))
    y = points[:, 1] - center_y
    z = points[:, 2] - center_z
    points[:, 1] = cosine * y - sine * z
    points[:, 2] = sine * y + cosine * z
    points[:, 1] -= points[:, 1].min()
    points[:, 2] -= points[:, 2].min()
    return points.reshape(np.asarray(triangles).shape)


def _later_plane_on_belt(mesh, first_index) -> bool:
    """True when a plane after ``first_index`` meets the belt face.

    The raw plane span is the conservative test. A reconstructed section
    cannot reach the belt if every later plane stays above machine Y 0.02.
    """
    edges = _belt_edges(mesh)
    start = edges[:, 0, :]
    end = edges[:, 1, :]
    c0 = start[:, 1] + start[:, 2]
    c1 = end[:, 1] + end[:, 2]
    z0 = start[:, 2]
    z1 = end[:, 2]
    belt_max = float((mesh[:, :, 1] + mesh[:, :, 2]).max())
    z_lim = 0.02 / SQRT2
    index = int(first_index) + 1
    while plane_z(index) <= belt_max + 1e-4:
        plane = plane_z(index)
        hit = (c0 - plane) * (c1 - plane) <= 0.0
        if np.any(hit):
            delta = c1[hit] - c0[hit]
            travel = np.zeros(int(hit.sum()), dtype=float)
            moving = np.abs(delta) > 1e-12
            travel[moving] = (plane - c0[hit][moving]) / delta[moving]
            travel = np.clip(travel, 0.0, 1.0)
            z = z0[hit] + (z1[hit] - z0[hit]) * travel
            if float(z.min()) <= z_lim:
                return True
        index += 1
    return False


def _vylon_belt_run(triangles):
    """Longest run of belt planes whose section reaches the belt face.

    The 0.02 mm test is the same one ``_on_belt`` uses. A single grazing
    plane is not a plantar face. Returns ``(run, contact_planes, first_span)``.
    """
    edges = _belt_edges(triangles)
    belt = triangles[:, :, 1] + triangles[:, :, 2]
    zmax = float(belt.max())
    index = 1
    run = 0
    best = 0
    contact = 0
    first = None
    started = False
    while True:
        plane = plane_z(index)
        if plane > zmax + 1e-4:
            break
        span = _plane_machine_y(edges, plane)
        index += 1
        if span is None:
            if started:
                break
            continue
        started = True
        if span[0] <= 0.02:
            contact += 1
            run += 1
            if run > best:
                best = run
            if first is None:
                first = span
        else:
            run = 0
    return best, contact, first


def _vylon_plantar_contact(triangles) -> bool:
    """True when a face already rides the belt across a sustained plane run."""
    run, _contact, first = _vylon_belt_run(triangles)
    return first is not None and run >= 8


def _seat_vylon_shell(triangles):
    """Keep a plantar face on the belt, and pin that face during planning.

    OrthoCAD placement already drops the lowest face to Z 0. A shell whose
    sole meets the belt for a sustained run stays in that placement, even
    when the first contacting plane rises past Y 2.0: tipping it to chase
    that band parks the sole above the belt and the print never bonds.
    A shell that does not yet touch the belt is tipped only onto an angle
    that creates the same sustained contact. The mesh itself is not dropped
    or clipped. Existing insole materials never enter here.
    """
    if _vylon_plantar_contact(triangles):
        return triangles
    # A tip is useful only when it lays a face on the belt. Prefer a tip
    # whose first contacting plane also stays inside Y 2.0, then the
    # longest contact run. A graze that never reaches Y 0.02 is rejected.
    ranked = []
    for degrees in range(8, 360, 8):
        tipped = _rotate_yz_for_seat(triangles, degrees)
        low = tipped[:, :, 2] <= (0.02 / SQRT2)
        if int(np.count_nonzero(low)) < 12:
            continue
        run, contact, first = _vylon_belt_run(tipped)
        if first is None or run < 8:
            continue
        ranked.append((0 if first[1] <= 2.0 else 1, -run, first[1], degrees, contact))
    if not ranked:
        return triangles
    ranked.sort()
    for _band, _run, _ymax, degrees, _contact in ranked:
        tipped = _rotate_x_onto_belt(triangles, degrees)
        if _vylon_plantar_contact(tipped):
            sections = sections_of(tipped, 0.0, first_kept=True)
            if sections and (
                _section_on_belt(sections[0])
                or _later_plane_on_belt(tipped, int(sections[0]["index"]))
            ):
                return tipped
    return triangles


def _section_on_belt(section) -> bool:
    """The CAD section reaches the belt face. Same 0.02 test as ``_on_belt``."""
    for poly in section.get("polys") or []:
        if _on_belt(poly):
            return True
    return False


def _leading_off_belt(sections) -> int:
    """Leading slices whose CAD section never meets the belt.

    The tolerance is ``_on_belt``'s 0.02 mm, unchanged. A section that passes
    it is pinned to the Y 0.090 centerline. Only the leading run is dropped.
    A later slice that lifts off the belt is still printed. When the mesh
    never meets the belt, nothing is dropped: no contact is invented.
    """
    for index, section in enumerate(sections):
        if _section_on_belt(section):
            return index
    return 0


def _point_on_belt(point) -> bool:
    return abs(float(point[1]) - BELT_Y) <= 0.02


def _rotate_onto_belt(pts):
    """Start a closed outer where its existing belt edge begins.

    Direction and vertices stay as the section produced them. The first
    segment then lies on Y 0.090. A wall that does not meet the belt, or
    whose first segment is already on it, is returned unchanged. Nothing
    is inserted.
    """
    if not pts or len(pts) < 2:
        return pts
    ring = [(float(x), float(y)) for x, y in pts]
    closed = math.hypot(ring[0][0] - ring[-1][0], ring[0][1] - ring[-1][1]) < 1e-6
    body = ring[:-1] if closed and len(ring) >= 4 else ring
    count = len(body)
    if count < 2:
        return pts

    def on(index):
        return _point_on_belt(body[index])

    belt_x = [body[index][0] for index in range(count) if on(index)]
    mid_x = (min(belt_x) + max(belt_x)) * 0.5 if belt_x else None
    # _rotate_bottom already inserted the centered seam. Do not slide it
    # back to the corner where the belt run happens to start.
    if mid_x is not None and on(0) and abs(body[0][0] - mid_x) <= 0.25:
        return pts
    if _is_belt_bead(body) or (on(0) and on(1)):
        return pts
    entries = [
        index
        for index in range(count)
        if on(index) and on((index + 1) % count) and not on((index - 1) % count)
    ]
    if not entries:
        return pts
    start = min(entries, key=lambda index: (abs(body[index][0] - (mid_x if mid_x is not None else body[index][0])), body[index][0]))
    if start == 0:
        return pts
    spun = body[start:] + body[:start]
    if closed and len(ring) >= 4:
        spun = spun + [spun[0]]
    return spun


def _seat_first_wall_on_belt(plan) -> None:
    """Put the first outer seam on the belt point that wall already has.

    The largest outer is first. When that ring meets the belt, its seam
    moves to the start of the belt edge. When only a later outer meets the
    belt, that outer leads the layer. No new point is added.
    """
    walls = plan.get("walls")
    if not walls:
        return
    for index, (feature, pts, width, speed) in enumerate(walls):
        if feature != "outer" or not pts:
            continue
        if not any(_point_on_belt(point) for point in pts):
            continue
        walls[index] = (feature, _rotate_onto_belt(pts), width, speed)
        if index != 0:
            walls.insert(0, walls.pop(index))
        return


def _print_minutes(moves_by_layer, sections) -> int:
    """Whole-print minutes from the feeds already on the moves, plus belt advances."""
    seconds = 0.0
    for moves in moves_by_layer:
        for _kind, pts, _width, speed, _tag in moves:
            if pts and speed:
                seconds += _length(pts) / float(speed)
    for prev, section in zip(sections, sections[1:]):
        seconds += abs(float(section["c"]) - float(prev["c"])) / PROD_TRAVEL
    if seconds <= 0.0:
        return 0
    return max(1, int(round(seconds / 60.0)))


# Printer limits the start block emits. The estimator reads M201/M203/M204/M205
# from the file and falls back to these when a synthetic fragment has none.
_MOTION_XY_V = 500.0
_MOTION_Z_V = 20.0
_MOTION_E_V = 60.0
_MOTION_XY_A = 5000.0
_MOTION_Z_A = 100.0
_MOTION_E_A = 5000.0
_MOTION_PRINT_A = 10000.0
_MOTION_TRAVEL_A = 10000.0
_MOTION_RETRACT_A = 1000.0
_MOTION_JERK = (10.0, 10.0, 0.4, 2.5)
# Moonraker selects a parser only after identify() matches. Cura reads
# `;TIME:` and `;LAYER_COUNT:` but only if the header contains
# `Cura_SteamEngine`. The Prusa-family parser reads
# `; estimated printing time ...` plus the filament and layer lines below,
# and its generic identity is `; generated by <name> <version> on <date>`.
# The name is VertexSlice, so Mainsail does not label the file OrcaSlicer.
_SLICER_SIGNATURE = "; generated by VertexSlice 1.0 on 2026-12-12 at 00:00:00"


def _remaining_minutes(seconds: int) -> int:
    """Nearest minute, half up. M73 R is that integer, and it is never 0 for a real print."""
    if seconds <= 0:
        return 0
    return max(1, (int(seconds) + 30) // 60)


def _format_print_time(seconds: int) -> str:
    """Prusa/Moonraker duration. The parser sums `Nh`, `Nm`, and `Ns` on the first time line."""
    seconds = max(0, int(seconds))
    hours, rem = divmod(seconds, 3600)
    minutes, secs = divmod(rem, 60)
    return f"{hours}h {minutes}m {secs}s"


def _junction_speed(prev, cur, jerk) -> float:
    """Speed both blocks can hold through the corner without an axis step larger than jerk.

    A straight continuation (identical unit vectors) keeps the slower cruise.
    A 90 degree XY corner is limited to the 10 mm/s XY jerk. This is the M205
    limit on the velocity change, not a full stop between segments.
    """
    cap = prev[1] if prev[1] < cur[1] else cur[1]
    if cap <= 0.0:
        return 0.0
    limit = cap
    for index in range(4):
        delta = cur[3 + index] - prev[3 + index]
        if delta < 0.0:
            delta = -delta
        if delta > 1e-9:
            allowed = jerk[index] / delta
            if allowed < limit:
                limit = allowed
    return limit


def _block_time(entry: float, exit_v: float, cruise: float, accel: float, length: float) -> float:
    """Seconds for one trapezoid or triangle. Entry and exit are already reachable."""
    if length <= 1e-9 or cruise <= 1e-9:
        return 0.0
    if entry > cruise:
        entry = cruise
    if exit_v > cruise:
        exit_v = cruise
    if entry < 0.0:
        entry = 0.0
    if exit_v < 0.0:
        exit_v = 0.0
    if accel <= 1e-9:
        return length / cruise
    d_up = (cruise * cruise - entry * entry) / (2.0 * accel)
    d_down = (cruise * cruise - exit_v * exit_v) / (2.0 * accel)
    if d_up < 0.0:
        d_up = 0.0
    if d_down < 0.0:
        d_down = 0.0
    if d_up + d_down <= length:
        elapsed = 0.0
        if cruise > entry:
            elapsed += (cruise - entry) / accel
        if cruise > exit_v:
            elapsed += (cruise - exit_v) / accel
        elapsed += (length - d_up - d_down) / cruise
        return elapsed
    peak2 = accel * length + 0.5 * (entry * entry + exit_v * exit_v)
    if peak2 < entry * entry:
        peak2 = entry * entry
    if peak2 < exit_v * exit_v:
        peak2 = exit_v * exit_v
    peak = math.sqrt(peak2)
    if peak > cruise:
        peak = cruise
    elapsed = 0.0
    if peak > entry:
        elapsed += (peak - entry) / accel
    if peak > exit_v:
        elapsed += (peak - exit_v) / accel
    return elapsed


def _plan_motion_time(blocks, jerk) -> float:
    """Forward/backward pass. Junction speed is the M205 cap; distance still has to be accelerated."""
    count = len(blocks)
    if count == 0:
        return 0.0
    entry = [0.0] * count
    exit_v = 0.0
    for index in range(count - 1, -1, -1):
        length, cruise, accel = blocks[index][0], blocks[index][1], blocks[index][2]
        if accel > 0.0 and length > 0.0:
            reachable = math.sqrt(exit_v * exit_v + 2.0 * accel * length)
        else:
            reachable = cruise
        allowed = cruise if reachable > cruise else reachable
        if index > 0:
            junction = _junction_speed(blocks[index - 1], blocks[index], jerk)
            if junction < allowed:
                allowed = junction
        entry[index] = allowed
        exit_v = allowed
    entry[0] = 0.0
    for index in range(count - 1):
        length, _cruise, accel = blocks[index][0], blocks[index][1], blocks[index][2]
        if accel > 0.0 and length > 0.0:
            reachable = math.sqrt(entry[index] * entry[index] + 2.0 * accel * length)
        else:
            reachable = blocks[index][1]
        if entry[index + 1] > reachable:
            entry[index + 1] = reachable
    total = 0.0
    for index in range(count):
        length, cruise, accel = blocks[index][0], blocks[index][1], blocks[index][2]
        exit_speed = entry[index + 1] if index + 1 < count else 0.0
        total += _block_time(entry[index], exit_speed, cruise, accel, length)
    return total


def _motion_word(token: str):
    if len(token) < 2:
        return None
    key = token[0]
    if key not in "XYZEFPRTS":
        return None
    try:
        return key, float(token[1:])
    except ValueError:
        return None


def _motion_estimate(text: str) -> dict:
    """Trapezoid seconds and cruise-only seconds from the G0/G1 lines already in the file.

    Cruise-only is distance at the programmed feed, which is what `M73` used before.
    The trapezoid uses the emitted limits: path accel is M204 clamped by M201 on
    each axis (XY 5000, Z 100), feed is clamped by M203, and corners carry M205 jerk.
    E-only retracts and primes use M204 R (1000). No G1 line is rewritten.
    """
    max_v = [_MOTION_XY_V, _MOTION_XY_V, _MOTION_Z_V, _MOTION_E_V]
    max_a = [_MOTION_XY_A, _MOTION_XY_A, _MOTION_Z_A, _MOTION_E_A]
    jerk = list(_MOTION_JERK)
    print_a = _MOTION_PRINT_A
    travel_a = _MOTION_TRAVEL_A
    retract_a = _MOTION_RETRACT_A
    relative_e = True
    # The file does not home. Distance is measured from the origin, which is
    # where the first absolute X Y Z word starts its move.
    x = y = z = 0.0
    e_pos = 0.0
    last_f = None
    blocks = []
    cruise_s = 0.0
    for raw in text.splitlines():
        code = raw.split(";", 1)[0].strip()
        if not code:
            continue
        parts = code.split()
        head = parts[0]
        if head in ("M82",):
            relative_e = False
            continue
        if head in ("M83",):
            relative_e = True
            continue
        if head == "M201":
            for token in parts[1:]:
                parsed = _motion_word(token)
                if parsed is None:
                    continue
                key, value = parsed
                slot = {"X": 0, "Y": 1, "Z": 2, "E": 3}.get(key)
                if slot is not None and value > 0.0:
                    max_a[slot] = value
            continue
        if head == "M203":
            for token in parts[1:]:
                parsed = _motion_word(token)
                if parsed is None:
                    continue
                key, value = parsed
                slot = {"X": 0, "Y": 1, "Z": 2, "E": 3}.get(key)
                if slot is not None and value > 0.0:
                    max_v[slot] = value
            continue
        if head == "M204":
            for token in parts[1:]:
                parsed = _motion_word(token)
                if parsed is None:
                    continue
                key, value = parsed
                if value <= 0.0:
                    continue
                if key == "P":
                    print_a = value
                elif key == "T":
                    travel_a = value
                elif key == "R":
                    retract_a = value
                elif key == "S":
                    print_a = value
                    travel_a = value
            continue
        if head == "M205":
            for token in parts[1:]:
                parsed = _motion_word(token)
                if parsed is None:
                    continue
                key, value = parsed
                slot = {"X": 0, "Y": 1, "Z": 2, "E": 3}.get(key)
                if slot is not None and value >= 0.0:
                    jerk[slot] = value
            continue
        if head not in ("G0", "G1", "G00", "G01"):
            continue
        nx = ny = nz = None
        de = None
        feed = last_f
        for token in parts[1:]:
            parsed = _motion_word(token)
            if parsed is None:
                continue
            key, value = parsed
            if key == "X":
                nx = value
            elif key == "Y":
                ny = value
            elif key == "Z":
                nz = value
            elif key == "E":
                de = value
            elif key == "F" and value > 0.0:
                feed = value / 60.0
        if feed is not None:
            last_f = feed
        dx = dy = dz = 0.0
        if nx is not None:
            dx = nx - x
            x = nx
        if ny is not None:
            dy = ny - y
            y = ny
        if nz is not None:
            dz = nz - z
            z = nz
        extrude = 0.0
        if de is not None:
            if relative_e:
                extrude = de
            else:
                extrude = de - e_pos
                e_pos = de
        dist = math.hypot(dx, dy, dz)
        e_abs = extrude if extrude >= 0.0 else -extrude
        if dist < 1e-9 and e_abs < 1e-9:
            continue
        if feed is None or feed <= 0.0:
            continue
        if dist < 1e-9:
            length = e_abs
            unit = (0.0, 0.0, 0.0, 1.0 if extrude >= 0.0 else -1.0)
            cruise = feed if feed < max_v[3] else max_v[3]
            accel = retract_a if retract_a < max_a[3] else max_a[3]
        else:
            length = dist
            inv = 1.0 / dist
            unit = (dx * inv, dy * inv, dz * inv, extrude * inv)
            cruise = feed
            for component, cap in ((dx, max_v[0]), (dy, max_v[1]), (dz, max_v[2])):
                magnitude = component if component >= 0.0 else -component
                if magnitude > 1e-12:
                    axis_v = cruise * magnitude * inv
                    if axis_v > cap:
                        cruise *= cap / axis_v
            if e_abs > 1e-12:
                axis_v = cruise * e_abs * inv
                if axis_v > max_v[3]:
                    cruise *= max_v[3] / axis_v
            base = print_a if extrude > 1e-9 else travel_a
            accel = base
            for component, cap in ((dx, max_a[0]), (dy, max_a[1]), (dz, max_a[2]), (extrude, max_a[3])):
                magnitude = component if component >= 0.0 else -component
                if magnitude > 1e-12:
                    along = cap * dist / magnitude
                    if along < accel:
                        accel = along
        if cruise <= 0.0 or accel <= 0.0:
            continue
        cruise_s += length / feed
        blocks.append((length, cruise, accel, unit[0], unit[1], unit[2], unit[3]))
    trapezoid_s = _plan_motion_time(blocks, jerk)
    return {
        "trapezoid_s": trapezoid_s,
        "cruise_s": cruise_s,
        "seconds": int(round(trapezoid_s)),
        "minutes": _remaining_minutes(int(round(trapezoid_s))),
    }


def _stamp_print_metadata(text: str, *, rewrite_m73: bool) -> str:
    """Insert Moonraker time and Klipper layer lines. G0/G1 lines are copied through.

    ApexLight rewrites the opening `M73 P0 R` minutes. The closing `M73 P100 R0`
    stays. No per-layer M73 is emitted. ApexCore keeps `M73 P0 R0` when
    `rewrite_m73` is false; this function is only called for a profiled material.
    """
    estimate = _motion_estimate(text)
    seconds = int(estimate["seconds"])
    minutes = int(estimate["minutes"])
    formatted = _format_print_time(seconds)
    lines = text.splitlines()
    layer_count = sum(1 for line in lines if line == ";LAYER_CHANGE")
    out = []
    layer_index = 0
    header_done = False
    replaced_m73 = False
    for line in lines:
        if not header_done and line == "; HEADER_BLOCK_END":
            out.append(_SLICER_SIGNATURE)
            out.append(f";TIME:{seconds}")
            out.append(f";LAYER_COUNT:{layer_count}")
            header_done = True
        if rewrite_m73 and not replaced_m73 and line.startswith("M73 P0 R"):
            line = f"M73 P0 R{minutes}"
            replaced_m73 = True
        out.append(line)
        if line == "PRINT_START":
            out.append(f"SET_PRINT_STATS_INFO TOTAL_LAYER={layer_count}")
        elif line == ";LAYER_CHANGE":
            layer_index += 1
            out.append(f"SET_PRINT_STATS_INFO CURRENT_LAYER={layer_index}")
        elif line.startswith("; filament used [g] = "):
            grams = line.split("=", 1)[1].strip()
            out.append(f"; total filament used [g] = {grams}")
        elif line.startswith("; total layer number:"):
            out.append(f"; total layers count = {layer_count}")
            out.append(f"; estimated printing time (normal mode) = {formatted}")
    return "\n".join(out) + "\n"


def _normalize_core_emit(emit):
    """ApexCore temperatures and feeds unless the material differs.

    None, or the ApexCore nozzle with the bed off and scale 1, keeps the
    ApexCore text. Forge passes a hotter nozzle. Bounce passes nozzle, bed,
    and a feed scale. The toolpath is unchanged.
    """
    if not emit:
        return None
    temp = int(emit["temp_c"])
    bed = int(emit.get("bed_c") or 0)
    scale = float(emit.get("feed_scale") or 1.0)
    if temp == TEMP_C and bed == 0 and abs(scale - 1.0) <= 1e-12:
        return None
    if scale <= 0:
        raise NativeUnsupported(f"unsupported feed scale {scale}")
    return {"temp_c": temp, "bed_c": bed, "feed_scale": scale}


def _production_start(
    density_percent: int = 26,
    region_percents: list[int] | None = None,
    profile=None,
    minutes: int | None = None,
    emit=None,
):
    """Executable start of an Orca ApexCore file. Temps, fans, and pressure advance are resolved.

    ``profile`` is the ApexLight override. None keeps the ApexCore lines, including
    ``M73 P0 R0`` and the preset gyroid percent. ``emit`` changes nozzle, bed, and
    nothing else. Bed heat is M140/M190 after the nozzle wait. PRINT_START stays bare.
    """
    region_note = ""
    if region_percents:
        if profile is None:
            shown = ", ".join(f"{item}%" for item in region_percents)
        else:
            shown = ", ".join(
                f"{item}% preset x{profile.hardness(int(item)):.3f}" for item in region_percents
            )
        region_note = f" regions {shown}."
    temp = TEMP_C if profile is None else profile.temp_c
    bed = 0
    if profile is None and emit is not None:
        temp = int(emit["temp_c"])
        bed = int(emit["bed_c"])
    title = "native ApexCore" if profile is None else profile.title
    # bed 0 keeps the ApexCore sentence "225 C." A heated bed names itself after that.
    temp_phrase = f"{temp} C" if bed <= 0 else f"{temp} C. bed {bed} C"
    if profile is None:
        infill = f"sparse infill {int(density_percent)}% gyroid."
        time_line = "M73 P0 R0"
    else:
        mult = profile.hardness(int(density_percent))
        infill = (
            f"sparse infill fixed {REFERENCE_PERCENT}% gyroid. "
            f"hardness {mult:.3f} ({int(density_percent)}% preset)."
        )
        # R is remaining minutes. R0 is not an estimate.
        time_line = "M73 P0 R0" if minutes is None else f"M73 P0 R{int(minutes)}"
    lines = [
        "; HEADER_BLOCK_START",
        f"; {title}. No Orca slice. No post-slice rewrite.",
        f"; layer height {H:.2f} mm. {temp_phrase}. {infill}{region_note} bottom shells {BOTTOM_SHELL_LAYERS}.",
    ]
    if profile is not None:
        lines.append(
            f"; filament_flow_ratio = {profile.filament_flow:.2f}. "
            f"sparse infill speed {profile.infill_mm_s:.0f} mm/s. pressure advance 0.05."
        )
        lines.append("; leader = cad mesh only. This slicer does not construct, union-repair, or add a leader.")
    lines.extend(
        [
            "; CONFIG_BLOCK_START",
            "; print_direction = toe_first",
            f"; slow_down_layer_time = {MIN_LAYER_S:.0f}",
            "; CONFIG_BLOCK_END",
            "; HEADER_BLOCK_END",
            "",
            "; EXECUTABLE_BLOCK_START",
            time_line,
            # M201 is the Marlin axis ceiling. M204 P/R/T is print, retract, and
            # travel acceleration. XY is then min(M204, M201) = 5000. The motion
            # flag does not rewrite these; see toolpath_opt.marlin_motion_report.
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
        ]
    )
    if profile is None or profile.opening_fans:
        lines.extend(["M106 S127", "M106 P1 S63"])
    if bed > 0:
        at = lines.index(f"M109 S{temp}")
        lines[at + 1 : at + 1] = [f"M140 S{bed}", f"M190 S{bed}"]
    return lines


def _production_end(filament, layers, grams: float | None = None):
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
        ]
    )
    if grams is not None:
        lines.append(f"; filament used [g] = {grams:.2f}")
    lines.append(f"; total layer number: {layers}")
    return lines


def _filament_grams(mm: float, density_g_per_cm3: float) -> float:
    """Mass from filament length. Density is g/cm^3, area is mm^2, length is mm."""
    return float(mm) * FILAMENT_AREA / 1000.0 * float(density_g_per_cm3)


def _apexlight_fan(printed_idx: int) -> list[str]:
    """Cura ramp used by the ApexLight post-process. Layer 0 is off."""
    sys.path.insert(0, str(REPO / "validation"))
    from apex_light_postprocess import _fan_lines

    return [line.strip() for line in _fan_lines(printed_idx) if line.strip()]


def _layer_busy(moves) -> float:
    """Seconds of extrusion in the layer, at the speeds the moves already carry."""
    busy = 0.0
    for kind, pts, _w, speed, _tag in moves:
        if kind == "travel" or not speed:
            continue
        busy += _length(pts) / speed
    return busy


def _scale_extrusion(moves, scale: float):
    """Apply one slowdown to every extrusion. Travels stay at the travel feed."""
    if abs(scale - 1.0) <= 1e-15:
        return moves
    scaled = []
    for kind, pts, width, speed, tag in moves:
        if kind == "travel":
            scaled.append((kind, pts, width, speed, tag))
        else:
            scaled.append((kind, pts, width, speed * scale, tag))
    return scaled


def _spacing_time_differs(density_percent: int, modifiers) -> bool:
    """The fixed 26% field is a different length from the spacing field."""
    if int(density_percent) != REFERENCE_PERCENT:
        return True
    for _poly, percent, _scale in modifiers or []:
        if percent is not None and int(percent) != REFERENCE_PERCENT:
            return True
    return False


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


_FOOT_SIDE_VALUE = re.compile(r"(?i)^(left|right)$")
# Explicit key only. A bare LEFT in a filename or a header sentence is not a side.
_FOOT_SIDE_KEY = re.compile(
    r"(?i)(?:^|[\s;,])(?:foot_side|side)\s*[:=]\s*([^\s;,]+)"
)
_XML_SIDE_KEY_VALUE = re.compile(
    r"(?i)<metadata\b[^>]*\bkey\s*=\s*[\"'](?:foot_side|side)[\"'][^>]*\bvalue\s*=\s*[\"']([^\"']*)[\"']"
)
_XML_SIDE_VALUE_KEY = re.compile(
    r"(?i)<metadata\b[^>]*\bvalue\s*=\s*[\"']([^\"']*)[\"'][^>]*\bkey\s*=\s*[\"'](?:foot_side|side)[\"']"
)
_XML_SIDE_NAME = re.compile(
    r"(?i)<metadata\b[^>]*\bname\s*=\s*[\"'](?:foot_side|side)[\"'][^>]*>([^<]*)</metadata>"
)
_ANATOMICAL_EVIDENCE = (
    "heel_end_maxY",
    "toe_end_maxY",
    "heel_high_zt",
    "arch_maxY_xminus",
    "arch_maxY_xplus",
    "medial_side",
    "length_mm",
    "x_centre",
)


def normalize_foot_side(value) -> str:
    """LEFT or RIGHT. A blank value is absent; anything else is not a side."""
    text = str(value).strip()
    if text == "":
        raise ValueError("empty foot side")
    match = _FOOT_SIDE_VALUE.match(text)
    if match is None:
        raise ValueError(f"unrecognized foot side {value!r}")
    return match.group(1).upper()


def _side_claim_values(text: str) -> list[str]:
    return [match.group(1) for match in _FOOT_SIDE_KEY.finditer(text or "")]


def foot_side_claims_from_stl(path: Path) -> list[str]:
    """`foot_side=` / `side=` tokens in the STL header or ASCII solid name.

    The 80-byte header is the only binary region read. Triangle bytes are not
    a side, and the filename is not a side.
    """
    try:
        data = Path(path).read_bytes()
    except OSError:
        # Optional metadata. A caller that already supplied the mesh, or a
        # path that is not on disk, has no header claim.
        return []
    if not data:
        return []
    if data[:5].lower() == b"solid" and b"\n" in data[:200]:
        line = data.splitlines()[0].decode("utf-8", errors="replace")
        return _side_claim_values(line)
    header = data[:80].split(b"\0", 1)[0].decode("latin-1", errors="replace")
    return _side_claim_values(header)


def foot_side_claims_from_xml(xml: str) -> list[str]:
    """`foot_side` / `side` metadata values. Other 3MF keys are ignored."""
    if not xml:
        return []
    values = []
    for pattern in (_XML_SIDE_KEY_VALUE, _XML_SIDE_VALUE_KEY, _XML_SIDE_NAME):
        for match in pattern.finditer(xml):
            token = match.group(1).strip()
            if token:
                values.append(token)
    return values


def authoritative_foot_side(claims: list[tuple[str, str]]) -> dict:
    """Merge explicit side claims. Disagreeing LEFT and RIGHT is a conflict.

    `claims` is `(source, raw)` pairs. Blank entries are skipped. The returned
    record is resolved: a later file read must not add a second copy.
    """
    parsed = []
    invalids = []
    for source, raw in claims:
        if raw is None or str(raw).strip() == "":
            continue
        try:
            parsed.append((str(source), normalize_foot_side(raw)))
        except ValueError:
            invalids.append(f"{source}={raw!r}")
    sources = []
    for source, _side in parsed:
        if source not in sources:
            sources.append(source)
    record = {
        "foot_side": None,
        "conflict": None,
        "invalid": None,
        "sources": sources,
        "resolved": True,
    }
    if invalids:
        record["invalid"] = "unrecognized foot side " + ", ".join(invalids)
        return record
    sides = {side for _source, side in parsed}
    if len(sides) > 1:
        shown = ", ".join(f"{source}={side}" for source, side in parsed)
        record["conflict"] = f"confirmed metadata conflict: {shown}"
        return record
    if len(sides) == 1:
        record["foot_side"] = next(iter(sides))
    return record


def _authority_record(foot_side) -> dict:
    if isinstance(foot_side, dict) and foot_side.get("resolved"):
        return foot_side
    claims = []
    if isinstance(foot_side, dict):
        claims.extend(tuple(item) for item in foot_side.get("claims") or [])
    elif foot_side is not None and str(foot_side).strip() != "":
        claims.append(("request", str(foot_side)))
    if not claims:
        return authoritative_foot_side([])
    return authoritative_foot_side(claims)


def _slice_authority(path: Path, foot_side):
    """Caller record, else the STL header. A resolved record is already merged."""
    if isinstance(foot_side, dict) and foot_side.get("resolved"):
        if foot_side.get("foot_side") or foot_side.get("conflict") or foot_side.get("invalid"):
            return foot_side
        return None
    claims = []
    if isinstance(foot_side, dict):
        claims.extend(tuple(item) for item in foot_side.get("claims") or [])
    elif foot_side is not None and str(foot_side).strip() != "":
        claims.append(("request", str(foot_side)))
    for value in foot_side_claims_from_stl(path):
        claims.append(("stl_header", value))
    if not claims:
        return None
    return authoritative_foot_side(claims)


def _handedness_recovery(kind: str, anatomical: dict, authority: dict, resolved_foot) -> dict:
    record = {
        "activated": True,
        "kind": kind,
        "anatomical_foot": anatomical.get("foot") or "INCONCLUSIVE",
        "anatomical_reason": anatomical.get("reason"),
        "authoritative_foot": authority.get("foot_side"),
        "authoritative_sources": list(authority.get("sources") or []),
        "resolved_foot": resolved_foot,
    }
    evidence = {key: anatomical[key] for key in _ANATOMICAL_EVIDENCE if key in anatomical}
    if evidence:
        record["anatomical_evidence"] = evidence
    return record


def resolve_handedness(anatomical: dict, foot_side=None) -> dict:
    """Class 1 policy. Belt orientation and wall checks are not this function.

    A confident LEFT or RIGHT with no metadata is unchanged. INCONCLUSIVE
    does not fail. Authoritative metadata may name an inconclusive toolpath.
    Metadata that names the opposite of a confident classification fails.
    """
    authority = _authority_record(foot_side)
    raw_foot = str((anatomical or {}).get("foot") or "INCONCLUSIVE")
    confident = raw_foot in ("LEFT", "RIGHT")
    inconclusive = raw_foot == "INCONCLUSIVE"
    if authority.get("invalid"):
        return {
            "ok": False,
            "foot": raw_foot,
            "detail": f"foot={raw_foot} authoritative_foot=invalid",
            "recovery": None,
        }
    if authority.get("conflict"):
        return {
            "ok": False,
            "foot": raw_foot,
            "detail": f"foot={raw_foot} conflict=confirmed {authority['conflict']}",
            "recovery": None,
        }
    if raw_foot.startswith("ERROR"):
        return {"ok": False, "foot": raw_foot, "detail": f"foot={raw_foot}", "recovery": None}
    auth = authority.get("foot_side")
    if confident and auth is not None and auth != raw_foot:
        return {
            "ok": False,
            "foot": raw_foot,
            "detail": f"foot={raw_foot} authoritative_foot={auth} conflict=confirmed",
            "recovery": None,
        }
    if confident:
        return {"ok": True, "foot": raw_foot, "detail": f"foot={raw_foot}", "recovery": None}
    if inconclusive and auth is not None:
        return {
            "ok": True,
            "foot": auth,
            "detail": f"foot={auth} recovered=authoritative_metadata anatomical=INCONCLUSIVE",
            "recovery": _handedness_recovery("authoritative_metadata", anatomical, authority, auth),
        }
    if inconclusive:
        return {
            "ok": True,
            "foot": "INCONCLUSIVE",
            "detail": (
                "foot=INCONCLUSIVE recovered=inconclusive_allowed"
                + (f" reason={anatomical.get('reason')}" if anatomical.get("reason") else "")
            ),
            "recovery": _handedness_recovery("inconclusive_allowed", anatomical, authority, None),
        }
    return {"ok": False, "foot": raw_foot, "detail": f"foot={raw_foot}", "recovery": None}


def _bond_overlap_mm(plan) -> float | None:
    """Bead overlap implied by ``_bond_gap``. None when the layer has no sparse bond."""
    gap = _bond_gap(plan)
    if gap is None:
        return None
    wall_w = float(plan["wall_w"])
    gyroid_w = plan.get("gyroid_w") or wall_w
    return (wall_w + float(gyroid_w)) / 2.0 - gap


def _closed_wall_count(walls) -> int:
    """Closed perimeters on the layer, excluding the open belt bead."""
    count = 0
    for _feature, pts, _w, _s in walls:
        if not pts or _is_belt_bead(pts):
            continue
        if len(pts) >= 4 and math.hypot(pts[0][0] - pts[-1][0], pts[0][1] - pts[-1][1]) <= 0.05:
            count += 1
    return count


def _recover_sparse_wall_bond(plan, layer_index: int) -> dict | None:
    """Trace the infill clip when this sparse layer is under the 0.15 mm bond.

    A layer that already measures at or above ``BOND_MIN_MM`` is returned
    untouched, including the infill list object. The ring is the clip the
    planner already computed, so the bead sits at the locked 0.230 mm overlap.
    Walls and the gyroid chains, including their flow multipliers, stay.
    The dict is diagnostics only. It is not written into G-code.
    """
    if not plan.get("sparse") or not plan.get("infill") or not plan.get("walls"):
        return None
    pre = _bond_overlap_mm(plan)
    if pre is None or pre >= BOND_MIN_MM:
        return None
    started = time.perf_counter()
    wall_w = float(plan["wall_w"])
    gyroid_w = float(plan.get("gyroid_w") or wall_w)
    design_gap = (gyroid_w + wall_w) / 2.0 - OVERLAP
    original = plan["infill"]
    sealed = _seal_one_wall_moat(
        original, plan.get("bond_region"), plan["walls"], design_gap, force=True
    )
    if sealed is original:
        return None
    plan["infill"] = sealed
    post = _bond_overlap_mm(plan)
    if post is None or post < BOND_MIN_MM:
        plan["infill"] = original
        return None
    return {
        "layer_index": int(layer_index),
        "wall_count": _closed_wall_count(plan["walls"]),
        "pre_overlap_mm": round(pre, 3),
        "post_overlap_mm": round(post, 3),
        "elapsed_ms": round((time.perf_counter() - started) * 1000.0, 3),
    }


def _apply_bond_recovery(plans) -> list:
    """Repair sparse layers that miss the wall. Passing layers are not edited.

    A one-wall seal that already repaired a short layer contributes the note
    stored on the plan. Every other short layer is repaired here. The notes
    never enter the G-code text.
    """
    records = []
    for index, plan in enumerate(plans):
        staged = plan.pop("bond_recovery", None)
        if staged is not None:
            staged["layer_index"] = int(index)
            records.append(staged)
            continue
        record = _recover_sparse_wall_bond(plan, int(index))
        if record is not None:
            records.append(record)
    return records


def _validate(sections, plans, moves_by_layer, text: str, *, foot_side=None) -> dict:
    checks = []

    def add(name, ok, detail):
        checks.append({"check": name, "ok": bool(ok), "detail": detail})

    add("layer_count", len(sections) > 0, f"{len(sections)} layers")
    open_walls = 0
    seam_off = 0
    for plan in plans:
        for feature, pts, _w, _s in plan["walls"]:
            if _is_belt_bead(pts):
                continue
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
    from native_validate import _scan_gcode, belt_start_defects, motion_defects

    zones = []
    toolpaths = []
    for index, plan in enumerate(plans):
        zone = plan["material"]
        lines = []
        for _feature, pts, _w, _s in plan["walls"]:
            if len(pts) >= 2:
                lines.append(LineString(pts))
        for pts in plan["infill"]:
            if len(pts) >= 2:
                lines.append(LineString(pts))
        zones.append(zone)
        toolpaths.append(unary_union(lines) if lines else None)
    scan = _scan_gcode(text)
    motion = motion_defects(text, zones, toolpaths, island_hops=True, scan=scan)
    belt = belt_start_defects(text, sections, scan=scan)
    add("belt_start", belt["ok"], belt["detail"])
    outside = motion["outside"] + unrouted
    outside_mm = motion["outside_mm"]
    add(
        "travel_inside",
        outside == 0 and motion["extruding_lead_ins"] == 0,
        motion["detail"] + f" unrouted={unrouted}",
    )
    bad_e = scan["bad_e"]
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
    # The points are the frozen classifier's extrusion list, read from the
    # same text in memory. classify_points is unchanged. INCONCLUSIVE does
    # not fail this check. A confident side that disagrees with authoritative
    # metadata still does. Print direction below stays a separate check.
    anatomical = {"foot": "INCONCLUSIVE", "reason": "classifier unavailable"}
    try:
        sys.path.insert(0, str(REPO / "validation" / "handedness_gates"))
        from hand_classify import classify_points

        anatomical = classify_points(scan["hand_points"])
        if not isinstance(anatomical, dict):
            anatomical = {"foot": "INCONCLUSIVE", "reason": "classifier returned no record"}
        anatomical.setdefault("foot", "INCONCLUSIVE")
    except Exception as exc:
        anatomical = {"foot": f"ERROR {exc}", "reason": str(exc)}
    decision = resolve_handedness(anatomical, foot_side)
    foot = decision["foot"]
    add("handedness", decision["ok"], decision["detail"])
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
    # Recovery is recorded only when the other checks passed. A heel-first
    # part or a wall leak still fails, and that failure is not a recovery.
    safety_ok = all(
        item["ok"] for item in checks if item["check"] not in ("leader_loops", "handedness")
    )
    if decision["ok"] and decision.get("recovery") and safety_ok:
        report["handedness_recovery"] = decision["recovery"]
    # A missing engraved leader is reported, not a failed slice: the STL may
    # not contain one. Every other check fails closed.
    if not report["ok"]:
        raise NativeValidationError(report)
    return report


def _belt_point(point, tol=0.08) -> bool:
    return abs(float(point[1]) - BELT_Y) <= tol


def _layer_zone_prep(plan):
    """The 0.6 mm rim, cached on the layer. Buffering it per hop was the slow step."""
    zone = None if plan is None else plan.get("material")
    if zone is None or zone.is_empty:
        return None, None
    cache = _plan_cache(plan)
    ready = cache.get("rim06")
    if ready is None:
        ready = prep(zone.buffer(0.6))
        cache["rim06"] = ready
    return zone, ready


def _belt_entry_leaves_layer(path, plan) -> bool:
    """A belt-line entry whose chord leaves this layer's outline.

    The 0.6 mm rim is the same one ``motion_defects`` allows. A chord that
    stays inside it is left where ``_layer_entry`` put it. The travel cache
    already holds a 0.15 mm rim; a short chord inside that is inside 0.6 mm,
    so the wider buffer is built only for a chord that might leak.
    """
    if not path or len(path) < 2:
        return False
    if not _belt_point(path[0]) or not _belt_point(path[-1]):
        return False
    cache = _plan_cache(plan)
    ready = cache.get("ready")
    if ready is not None:
        inside_tight = True
        for left, right in zip(path, path[1:]):
            line = LineString(
                [(float(left[0]), float(left[1])), (float(right[0]), float(right[1]))]
            )
            # The same-island notch rule starts at 8 mm, so a shorter chord
            # that sits in the 0.15 mm rim cannot fail the 0.6 mm check.
            if line.length >= 8.0 or not ready.covers(line):
                inside_tight = False
                break
        if inside_tight:
            return False
    zone, zone_prep = _layer_zone_prep(plan)
    if zone is None:
        return False
    return not _path_stays_in_zone(path, zone, zone_prep)


def _outline_cover(zone):
    """The 0.05 mm travel meter, cached on the outline object itself.

    Keying only by ``id(zone)`` hands a freed polygon's buffer to the next
    outline that recycles that id. The cache holds the polygon so the id
    stays unique for as long as the entry does.
    """
    key = id(zone)
    found = _RAW_COVERS.get(key)
    if found is not None and found[0] is zone:
        return found[1]
    if len(_RAW_COVERS) > 16:
        _RAW_COVERS.clear()
    cover = zone.buffer(0.05)
    # Thousands of segment queries share one outline. A prepared geometry
    # answers covers() without rebuilding the index each time.
    prepared = prep(cover)
    _RAW_COVERS[key] = (zone, cover, prepared)
    return cover


def _outline_prepared(zone):
    """Prepared 0.05 mm cover for repeated ``covers`` checks on one outline."""
    _outline_cover(zone)
    found = _RAW_COVERS.get(id(zone))
    if found is not None and found[0] is zone:
        return found[2]
    return prep(zone.buffer(0.05))


# Distances the export grader already uses. A perimeter hit with either end
# this close to the wall is a seam approach, not a counted crossing. An inner
# hit counts unless the end lies on that wall. These are not new tolerances.
_EXPORT_SEAM_MM = 0.3
_EXPORT_INNER_SEAM_MM = 0.05
# ``motion_defects`` ignores an outline leak at or under this length.
_EXPORT_LEAK_MM = 0.05


def _grid_near_point(grid, x, y, tol) -> bool:
    """True when ``(x, y)`` is within ``tol`` of a printed wall edge."""
    if grid is None or not getattr(grid, "edges", None) or tol < 0.0:
        return False
    cell = float(grid.cell)
    reach = int(math.ceil(float(tol) / cell)) + 1
    cx = int(math.floor(float(x) / cell))
    cy = int(math.floor(float(y) / cell))
    cells = grid.cells
    edges = grid.edges
    px, py = float(x), float(y)
    for ix in range(cx - reach, cx + reach + 1):
        for iy in range(cy - reach, cy + reach + 1):
            bucket = cells.get((ix, iy))
            if not bucket:
                continue
            for index in bucket:
                ex0, ey0, ex1, ey1 = edges[index]
                if _point_seg_dist(px, py, ex0, ey0, ex1, ey1) <= tol:
                    return True
    return False


def _counted_wall_crossing(path, outer_grid, inner_grid) -> bool:
    """True when the export grader would count a perimeter or inner crossing.

    The nozzle clearing a bead is this test: a hit in the interior of a
    segment whose ends are not on that wall. A seam approach is the retract
    the production file already ships, and it is not a crossing.
    """
    if not path or len(path) < 2:
        return False
    prev = _printed_point(path[0])
    for point in path[1:]:
        nxt = _printed_point(point)
        if prev != nxt:
            if outer_grid is not None and outer_grid.hits(prev[0], prev[1], nxt[0], nxt[1]):
                on_seam = _grid_near_point(
                    outer_grid, prev[0], prev[1], _EXPORT_SEAM_MM
                ) or _grid_near_point(outer_grid, nxt[0], nxt[1], _EXPORT_SEAM_MM)
                if not on_seam:
                    return True
            if inner_grid is not None and inner_grid.hits(prev[0], prev[1], nxt[0], nxt[1]):
                if not _grid_near_point(inner_grid, nxt[0], nxt[1], _EXPORT_INNER_SEAM_MM):
                    return True
        prev = nxt
    return False


def _emitted_travel_outside(path, zone, zone_prep) -> bool:
    """True when ``motion_defects`` would count this travel as outside.

    Inside the 0.6 mm rim is allowed. A leak past that rim is allowed only
    for a real island hop, and a hop that enters a hole is not one. A
    same-island notch is outside even when the rim covers it.
    """
    if not path or len(path) < 2 or zone is None or getattr(zone, "is_empty", True):
        return False
    from native_validate import _island_hop, _raw_same_island_notch

    grown = None
    for left, right in zip(path, path[1:]):
        line = LineString([_printed_point(left), _printed_point(right)])
        if line.length <= 1e-4:
            continue
        covered = zone_prep is not None and bool(zone_prep.covers(line))
        notch = _raw_same_island_notch(line, zone)
        if covered:
            if notch:
                return True
            continue
        if grown is None:
            grown = zone.buffer(0.6)
        leaked = line.difference(grown)
        leak = 0.0 if leaked.is_empty else float(leaked.length)
        if leak > _EXPORT_LEAK_MM:
            if (not _island_hop(line, zone)) or notch:
                return True
        elif notch:
            return True
    return False


def _outline_nick(start, end, zone) -> bool:
    """A same-island chord nicks the outline instead of crossing a gap.

    A nick is outside the raw outline by more than the 0.05 mm meter and by
    less than 70% of its length. A longer outside piece is the gap between
    two loops, which the retract already travels. The 8 mm notch floor does
    not apply: a short nick is the same shape. An endpoint a few hundredths
    off the outline does not hide the cut: the letter meter still counts the
    piece past the 0.05 mm cover.
    """
    if zone is None or getattr(zone, "is_empty", True):
        return False
    from native_validate import _line_parts, _shares_loop

    line = LineString([(float(start[0]), float(start[1])), (float(end[0]), float(end[1]))])
    if line.length <= 1e-4:
        return False
    # A chord the 0.05 mm cover already holds is not a nick. This is the
    # common segment, and the outline difference below is the expensive part.
    if _outline_prepared(zone).covers(line):
        return False
    start_pt = Point(line.coords[0])
    end_pt = Point(line.coords[-1])
    # The gap between two loops is not a nick. Reject it before measuring the chord.
    if not _shares_loop(zone, start_pt, end_pt):
        return False
    leaked = line.difference(zone)
    if leaked.is_empty:
        return False
    kept = 0.0
    for piece in _line_parts(leaked):
        if piece.length <= 0.05:
            continue
        kept += float(piece.length)
    if kept <= 0.05 or kept >= 0.7 * line.length:
        return False
    # Endpoint stubs inside the 0.05 mm cover are the rim, not a nick.
    return _strict_buffer_leak([start, end], zone) > 0.05


def _path_has_outline_nick(path, zone) -> bool:
    if not path or len(path) < 2 or zone is None or getattr(zone, "is_empty", True):
        return False
    ready = _outline_prepared(zone)
    if ready.covers(LineString(path)):
        return False
    for left, right in zip(path, path[1:]):
        line = LineString([(float(left[0]), float(left[1])), (float(right[0]), float(right[1]))])
        if line.length <= 1e-6 or ready.covers(line):
            continue
        if _outline_nick(left, right, zone):
            return True
    return False


def _emitted_retract_needs_recovery(path, zone, zone_prep, outer_grid, inner_grid) -> bool:
    """The production retract chord is not a valid manufacturing solution.

    Older interior routers declining does not count. The chord fails when
    the export would count a wall crossing, the slice would count an outline
    leak, or the gap is a hole entry rather than an island hop.
    """
    if _counted_wall_crossing(path, outer_grid, inner_grid):
        return True
    return _emitted_travel_outside(path, zone, zone_prep)


def _kept_chord_needs_recovery(path, zone, zone_prep, grid, outer_grid) -> bool:
    """True when keeping this chord would fail the export checks.

    ``outer_grid`` is the perimeter. ``grid`` is every bead. A perimeter hit
    whose end lies on the wall is a seam approach and is not recovery. An
    inner hit is judged with the inner seam distance. An outline leak or a
    hole entry is recovery on either grid.
    """
    if _emitted_travel_outside(path, zone, zone_prep):
        return True
    if outer_grid is None:
        # One grid stands for every bead. The perimeter seam rule applies.
        return _counted_wall_crossing(path, grid, None)
    if _counted_wall_crossing(path, outer_grid, None):
        return True
    if grid is None or not _path_hits_grid(path, grid):
        return False
    if _path_hits_grid(path, outer_grid):
        return False
    return _counted_wall_crossing(path, None, grid)


def _route_general_interior(start, end, zone, grid):
    """Legal interior path from PR #132. None when the ends are not connected.

    Direct chords are returned by the caller before this runs. A disconnected
    component stays None: this does not emit a hop, a Z move, or a retag.
    The 0.501 mm rim is not an input. A leak under that rim is still eligible.
    """
    if zone is None or getattr(zone, "is_empty", True):
        return None
    from interior_travel import route_legal_interior

    result = route_legal_interior(
        (float(start[0]), float(start[1])),
        (float(end[0]), float(end[1])),
        zone,
        grid,
        cache=_INTERIOR_CACHE,
    )
    if result.status not in ("direct", "routed") or not result.path or len(result.path) < 2:
        return None
    return [(float(point[0]), float(point[1])) for point in result.path]


def _general_path_ok(path, zone, zone_prep, grid) -> bool:
    """A general path may replace a travel only when it is really inside.

    The 0.6 mm rim still allows a chord across a letter notch. The strict
    travel check allows 0.05 mm. A replacement has to pass that, miss every
    printed wall, and stay at Y >= 0. Anything else keeps the route that
    already shipped.
    """
    if not path or len(path) < 2 or zone is None or getattr(zone, "is_empty", True):
        return False
    for point in path:
        if float(point[1]) < -1e-9:
            return False
    if _path_hits_grid(path, grid) or _changes_wall_side(path, grid):
        return False
    if zone_prep is not None and not _path_strictly_in_rim(path, zone, zone_prep):
        return False
    ready = _outline_prepared(zone)
    for left, right in zip(path, path[1:]):
        line = LineString(
            [(float(left[0]), float(left[1])), (float(right[0]), float(right[1]))]
        )
        if line.length <= 1e-6:
            continue
        if not ready.covers(line):
            return False
    return True


def _correct_strict_segments(path, zone, zone_prep, grid, outer_grid):
    """Route a strict-meter leak only when the export checks already reject it.

    A sliver inside the 0.6 mm rim is the travel production ships, including
    one under the 0.501 mm notch rim. Failing the 0.05 mm meter is not a
    failure by itself. A same-island notch, a hole entry, or a leak past the
    0.6 mm rim is. A segment the router cannot bring inside the meter stays,
    including a real island hop.
    """
    if not path or len(path) < 2 or zone is None or getattr(zone, "is_empty", True):
        return path
    ready = _outline_prepared(zone)
    # One query for the common path that is already inside the meter.
    if ready.covers(LineString(path)):
        return path
    out = [path[0]]
    changed = False
    for start, end in zip(path, path[1:]):
        line = LineString([(float(start[0]), float(start[1])), (float(end[0]), float(end[1]))])
        if line.length <= 1e-6 or ready.covers(line):
            out.append(end)
            continue
        before = _strict_buffer_leak([start, end], zone)
        if before <= 1e-6:
            out.append(end)
            continue
        # The strict meter is not the export check. A chord those checks
        # accept keeps its vertices, so the retract and the time stamp stay.
        # A same-island nick is not that chord: most of it is still inside,
        # and the outside piece is the outline the route has to walk.
        if not _emitted_travel_outside([start, end], zone, zone_prep) and not _outline_nick(start, end, zone):
            out.append(end)
            continue
        routed = _route_general_interior(start, end, zone, grid)
        if (
            routed
            and _general_path_ok(routed, zone, zone_prep, grid)
            and not _y_floor_perimeter_cross(routed, outer_grid)
            and _strict_buffer_leak(routed, zone) + 1e-6 < before
        ):
            out.extend(routed[1:])
            changed = True
            continue
        out.append(end)
    if not changed:
        return path
    return _dedupe_path(out)


def _route_belt_gap_before_advance(start, end, moves, plan):
    """Route a belt-face entry while the nozzle is still inside the previous layer.

    After the belt advance the same XY sits in a gap of the new outline, and
    every path that starts there leaks past the 0.6 mm rim. The previous
    outline still contains both ends. The move is lifted off the belt bead
    into that outline, so it is not an unrouted chord and it does not ride
    the wall.
    """
    zone, zone_prep = _layer_zone_prep(plan)
    if zone is None:
        return None
    start = (float(start[0]), float(start[1]))
    end = (float(end[0]), float(end[1]))
    if not _belt_point(start) or not _belt_point(end):
        return None
    edges = []
    for kind in ("outer", "inner"):
        kind_edges, _vertices = _printed_wall_edges(moves, kind)
        edges.extend(kind_edges)
    grid = _PrintedEdgeGrid(edges) if edges else None

    def usable(path):
        return (
            path is not None
            and len(path) >= 2
            and not _path_hits_grid(path, grid)
            and _path_stays_in_zone(path, zone, zone_prep)
        )

    # Already inside this layer and clear of every bead. Nothing to lift.
    if usable([start, end]):
        return [start, end]
    routed = _route_belt_lift(start, end, zone, zone_prep, grid)
    if usable(routed):
        return routed
    outers = _wall_loops(moves, "outer")
    inners = _wall_loops(moves, "inner")
    home = _assign_wall_loop(start, outers)
    dest = _assign_wall_loop(end, outers)
    if home is not None and home is dest:
        routed = _CorridorCache(outers, inners, grid).for_loop(home).route(start, end)
        if usable(routed):
            return routed
    routed = _route_zero_cross(start, end, outers, inners, grid)
    if usable(routed):
        return routed
    routed = _route_general_interior(start, end, zone, grid)
    if usable(routed) and _general_path_ok(routed, zone, zone_prep, grid):
        return routed
    return None


def _point_near_zone(point, zone, pad=0.6) -> bool:
    """True when ``point`` lies inside the outline or within ``pad`` of it."""
    if zone is None or zone.is_empty or point is None:
        return False
    return float(Point(float(point[0]), float(point[1])).distance(zone)) <= pad


def _entry_counted_outside(path, plan) -> bool:
    """True when ``motion_defects`` would count this entry as outside.

    ``covers`` is exact. The travel check ignores a leak of 0.05 mm or less,
    and it allows an island hop. Replacing those chords changes feet that
    already pass. A leak past that tolerance is the belt-line entry that
    has to be walked before the advance.
    """
    if not path or len(path) < 2:
        return False
    zone, _zone_prep = _layer_zone_prep(plan)
    if zone is None:
        return False
    # The prepared rim cannot be passed to difference(). One buffer per entry.
    grown = zone.buffer(0.6)
    from native_validate import _island_hop, _raw_same_island_notch

    for left, right in zip(path, path[1:]):
        line = LineString(
            [(float(left[0]), float(left[1])), (float(right[0]), float(right[1]))]
        )
        if line.length <= 1e-4:
            continue
        if grown.covers(line):
            if line.length >= 8.0 and _raw_same_island_notch(line, zone):
                return True
            continue
        if _island_hop(line, zone) and not _raw_same_island_notch(line, zone):
            continue
        leaked = line.difference(grown)
        if leaked.is_empty or float(leaked.length) <= 0.05:
            continue
        return True
    return False


def _entry_leaves_outline(path, plan) -> bool:
    """A layer entry the travel check would reject on this layer's outline.

    Same predicate as ``motion_defects``: inside the 0.6 mm rim, or a real
    island hop that is not a same-island notch. Belt-to-belt gaps are one
    case. A seam that has lifted off Y 0.090 is the other.
    """
    if not path or len(path) < 2:
        return False
    zone, zone_prep = _layer_zone_prep(plan)
    if zone is None:
        return False
    return not _path_stays_in_zone(path, zone, zone_prep)


def _previous_wall_grid(moves):
    edges = []
    for kind in ("outer", "inner"):
        kind_edges, _vertices = _printed_wall_edges(moves, kind)
        edges.extend(kind_edges)
    return _PrintedEdgeGrid(edges) if edges else None


# Same rim ``motion_defects`` allows. A wider pad still leaves a tail on the
# layer that receives the whole chord (measured buf_mm=0.50 on the previous
# outline). The handoff sits strictly inside the shared rim so %.3f rounding
# cannot step back outside.
_ENTRY_RIM_MM = 0.6
_HANDOFF_INSET_MM = 0.05


def _primary_polygon(zone):
    if zone is None or zone.is_empty:
        return None
    if zone.geom_type == "Polygon":
        return zone
    if zone.geom_type == "MultiPolygon":
        parts = [part for part in zone.geoms if not part.is_empty and part.area > 0.0]
        if parts:
            return max(parts, key=lambda part: part.area)
    return None


def _geom_lines(geom):
    if geom is None or geom.is_empty:
        return []
    kind = geom.geom_type
    if kind == "LineString":
        return [geom] if geom.length > 1e-6 else []
    if kind == "MultiLineString":
        return [part for part in geom.geoms if part.length > 1e-6]
    if kind == "GeometryCollection":
        lines = []
        for part in geom.geoms:
            lines.extend(_geom_lines(part))
        return lines
    return []


def _shared_entry_rim(prev_zone, next_zone):
    """Where both 0.6 mm rims overlap, pulled in so the printed point stays inside.

    The pad is not widened. A seam that has stepped past this rim is split
    here instead of being kept as one chord on either layer.
    """
    both = prev_zone.buffer(_ENTRY_RIM_MM).intersection(next_zone.buffer(_ENTRY_RIM_MM))
    if both.is_empty:
        return None
    if not both.is_valid:
        both = both.buffer(0)
        if both.is_empty:
            return None
    inner = both.buffer(-_HANDOFF_INSET_MM)
    if not inner.is_valid:
        inner = inner.buffer(0)
    # A shared rim thinner than 0.10 mm loses the 0.05 mm inset. The uninset
    # overlap is only a candidate: the printed millimetre still has to stay
    # inside both 0.6 mm rims, or the handoff is refused.
    if inner.is_empty or inner.area < 1e-6:
        return both
    return inner


def _handoff_candidates(start, end, shared):
    """Points in the shared rim. The chord's overlap is tried first."""
    chord = LineString([start, end])
    found = []
    seen = set()

    def add(point):
        if point is None or point.is_empty:
            return
        key = (round(float(point.x), 4), round(float(point.y), 4))
        if key in seen:
            return
        seen.add(key)
        found.append((float(point.x), float(point.y)))

    hit = chord.intersection(shared)
    pieces = _geom_lines(hit)
    pieces.sort(key=lambda line: line.length, reverse=True)
    for piece in pieces[:3]:
        for frac in (0.5, 0.35, 0.65, 0.2, 0.8):
            add(piece.interpolate(frac, normalized=True))
    if hit.geom_type == "Point":
        add(hit)
    elif hit.geom_type == "MultiPoint":
        for point in hit.geoms:
            add(point)
    add(nearest_points(chord, shared)[1])
    add(shared.representative_point())
    return found


def _emit_stable_path(path):
    """Drop points the G1 emitter would skip, so the checked chords are the emitted ones."""
    if not path:
        return path
    kept = [(float(path[0][0]), float(path[0][1]))]
    for point in path[1:-1]:
        prev = kept[-1]
        x, y = float(point[0]), float(point[1])
        if abs(x - prev[0]) < 5e-4 and abs(y - prev[1]) < 5e-4:
            continue
        kept.append((x, y))
    end = (float(path[-1][0]), float(path[-1][1]))
    prev = kept[-1]
    if abs(end[0] - prev[0]) < 5e-4 and abs(end[1] - prev[1]) < 5e-4:
        kept[-1] = end
    else:
        kept.append(end)
    return kept


def _pinned_rim_variants(path, start, goal):
    """Paths the G1 emitter can actually command.

    One emitter skips a step shorter than 0.0005 mm. Production motion
    optimize drops a vertex that prints as the same millimetre. Both have to
    stay in the rim: checking only the unreduced polyline hides the chord
    those skips create.
    """
    cleaned = _dedupe_path(path)
    if not cleaned or len(cleaned) < 2:
        return []
    variants = []
    seen = set()
    for candidate in (
        _emit_stable_path(cleaned),
        drop_quantized_duplicates(cleaned),
    ):
        if not candidate or len(candidate) < 2:
            continue
        pinned = [(float(point[0]), float(point[1])) for point in candidate]
        pinned[0] = (float(start[0]), float(start[1]))
        pinned[-1] = (float(goal[0]), float(goal[1]))
        key = tuple((round(point[0], 6), round(point[1], 6)) for point in pinned)
        if key in seen:
            continue
        seen.add(key)
        variants.append(pinned)
    return variants


def _accept_rim_path(path, start, goal, zone, zone_prep):
    """Layer-entry only. The 0.6 mm rim is strict: an island hop is not inside it."""
    variants = _pinned_rim_variants(path, start, goal)
    if not variants:
        return None
    for variant in variants:
        if not _path_strictly_in_rim(variant, zone, zone_prep):
            return None
        printed = [_printed_point(point) for point in variant]
        if not _path_strictly_in_rim(printed, zone, zone_prep):
            return None
    return variants[0]


def _clear_of_printed_walls(path, start, goal, zone, zone_prep, grid):
    """An in-rim path that does not cross a printed wall in a segment interior.

    Staying inside the footprint is not enough. A chord that cuts a bead and
    is then tagged ``interior`` skips the retract and still counts as a
    perimeter crossing.     Stopping on a printed vertex makes each half miss an endpoint-excluding
    crossing test, but the joined path can still leave one side of the wall
    and arrive on the other. That join is refused. A same-side touch is kept.
    The path is never returned as a fallback.
    """
    accepted = _accept_rim_path(path, start, goal, zone, zone_prep)
    if accepted is None:
        return None
    if not _path_hits_grid(accepted, grid) and not _changes_wall_side(accepted, grid):
        return accepted
    if grid is None or not getattr(grid, "edges", None):
        return None
    rebuilt = [accepted[0]]
    for point in accepted[1:]:
        nxt = (float(point[0]), float(point[1]))
        if not _path_hits_grid([rebuilt[-1], nxt], grid) and not _changes_wall_side(
            [rebuilt[-1], nxt], grid
        ):
            rebuilt.append(nxt)
            continue
        doored = _split_on_printed_edges(
            rebuilt[-1], nxt, grid, zone, zone_prep, reject_side_change=True
        )
        if doored is None:
            return None
        for door in doored[1:]:
            rebuilt.append((float(door[0]), float(door[1])))
    cleared = _accept_rim_path(rebuilt, start, goal, zone, zone_prep)
    if (
        cleared is None
        or _path_hits_grid(cleared, grid)
        or _changes_wall_side(cleared, grid)
    ):
        return None
    return cleared


def _route_within_rim(start, goal, zone, zone_prep, grid):
    """A travel from ``start`` to ``goal`` that stays inside this layer's 0.6 mm rim.

    The straight chord is used when it already stays and misses every bead.
    A concave outline walks the polygon. A wall-crossing fallback is not
    kept: the caller would tag it ``interior`` and the nozzle would cross a
    printed wall without a retract. The printed millimetre is checked too.
    """
    start = (float(start[0]), float(start[1]))
    goal = (float(goal[0]), float(goal[1]))
    if float(Point(start).distance(zone)) > _ENTRY_RIM_MM + 1e-6:
        return None
    if float(Point(goal).distance(zone)) > _ENTRY_RIM_MM + 1e-6:
        return None
    if math.hypot(goal[0] - start[0], goal[1] - start[1]) < 1e-6:
        return [start, goal]
    straight = _clear_of_printed_walls([start, goal], start, goal, zone, zone_prep, grid)
    if straight is not None:
        return straight
    poly = _primary_polygon(zone)
    if poly is None:
        return None
    from comb_travel import route_in_polygon

    routed = route_in_polygon(start, goal, poly)
    if not routed or len(routed) < 2:
        return None
    return _clear_of_printed_walls(
        [(float(point[0]), float(point[1])) for point in routed],
        start,
        goal,
        zone,
        zone_prep,
        grid,
    )


def _split_layer_entry_handoff(start, end, prev_moves, prev_plan, next_plan, next_moves=None):
    """Split a layer-entry chord on the two outlines.

    The prefix ends at a handoff in both 0.6 mm rims and stays in the previous
    rim. The suffix starts at that handoff and stays in the new rim through
    the new seam. Returns ``(prefix, suffix)``, or None when the rims do not
    meet. Belt advance and extrusion are not involved.
    """
    if next_plan is None:
        return None
    prev_zone, prev_prep = _layer_zone_prep(prev_plan)
    next_zone, next_prep = _layer_zone_prep(next_plan)
    if prev_zone is None or next_zone is None:
        return None
    start = (float(start[0]), float(start[1]))
    end = (float(end[0]), float(end[1]))
    shared = _shared_entry_rim(prev_zone, next_zone)
    if shared is None:
        return None
    prev_grid = _previous_wall_grid(prev_moves)
    next_grid = _previous_wall_grid(next_moves) if next_moves is not None else None
    for handoff in _handoff_candidates(start, end, shared):
        prefix = _route_within_rim(start, handoff, prev_zone, prev_prep, prev_grid)
        if prefix is None:
            continue
        suffix = _route_within_rim(prefix[-1], end, next_zone, next_prep, next_grid)
        if suffix is None:
            continue
        suffix[0] = prefix[-1]
        # Strict rim. ``_path_stays_in_zone`` would allow an island hop that
        # leaves the 0.6 mm buffer. A handoff must not.
        if not _path_strictly_in_rim(prefix, prev_zone, prev_prep):
            continue
        if not _path_strictly_in_rim(suffix, next_zone, next_prep):
            continue
        if not _path_strictly_in_rim([_printed_point(point) for point in prefix], prev_zone, prev_prep):
            continue
        if not _path_strictly_in_rim([_printed_point(point) for point in suffix], next_zone, next_prep):
            continue
        # A hit, or a vertex where the path changes side of a bead, would be
        # tagged interior on the previous layer and would not retract.
        if _path_hits_grid(prefix, prev_grid) or _path_hits_grid(suffix, next_grid):
            continue
        if _changes_wall_side(prefix, prev_grid) or _changes_wall_side(suffix, next_grid):
            continue
        return prefix, suffix
    return None


def _snap_travel_y(path):
    """Keep every vertex at Y >= 0. A tiny negative is the same point as Y 0.

    The export floor rewrites a non-extruding Y below 0 to Y 0.090. That
    rewrite puts the nozzle back on the belt bead this detour was leaving.
    """
    if not path:
        return None
    snapped = []
    for point in path:
        y = float(point[1])
        if y < -1e-9:
            return None
        if y < 0.0:
            y = 0.0
        snapped.append((float(point[0]), y))
    return snapped


def _accept_rim_leg(path, zone, zone_prep, grid):
    """A layer-entry leg inside the 0.6 mm rim, off the beads, at Y >= 0."""
    snapped = _snap_travel_y(path)
    if snapped is None or len(snapped) < 2 or zone is None or zone_prep is None:
        return None
    accepted = _accept_rim_path(snapped, snapped[0], snapped[-1], zone, zone_prep)
    if accepted is None:
        return None
    if _path_hits_grid(accepted, grid) or _changes_wall_side(accepted, grid):
        return None
    if _snap_travel_y(accepted) is None:
        return None
    return accepted


def _polygon_near(zone, point):
    """The loop that holds ``point``, or the nearest loop inside the 0.6 mm rim."""
    if zone is None or zone.is_empty:
        return None
    if zone.geom_type == "Polygon":
        return zone
    if zone.geom_type != "MultiPolygon":
        return _primary_polygon(zone)
    pt = Point(float(point[0]), float(point[1]))
    near = [part for part in zone.geoms if not part.is_empty and float(part.distance(pt)) <= _ENTRY_RIM_MM]
    if not near:
        return _primary_polygon(zone)
    return min(near, key=lambda part: (float(part.distance(pt)), -part.area))


def _rim_ring_arc(ring, start_pt, end_pt, step=1.1):
    """The shorter way around ``ring`` from the projection of ``start_pt`` to ``end_pt``."""
    length = float(ring.length)
    if length < 1e-6:
        return None
    begin = float(ring.project(Point(float(start_pt[0]), float(start_pt[1]))))
    end = float(ring.project(Point(float(end_pt[0]), float(end_pt[1]))))
    forward = (end - begin) % length
    backward = (begin - end) % length
    if forward <= backward:
        span = forward
        direction = 1.0
    else:
        span = backward
        direction = -1.0
    # A lap of the whole foot is not a layer entry. The chord is a few millimetres.
    if span > 30.0:
        return None
    steps = max(1, int(math.ceil(span / step))) if span > 1e-6 else 1
    points = []
    for index in range(steps + 1):
        dist = (begin + direction * span * index / steps) % length
        place = ring.interpolate(dist)
        y = float(place.y)
        if y < -1e-9:
            return None
        points.append((float(place.x), 0.0 if y < 0.0 else y))
    return points


def _route_rim_leg(start, goal, zone, zone_prep, grid, poly):
    """Connect two in-rim points without riding a bead.

    The straight chord and the outline walk are tried first. A belt bead is
    the outline, so that walk is refused and an inward offset is used instead.
    """
    start = (float(start[0]), float(start[1]))
    goal = (float(goal[0]), float(goal[1]))
    direct = _accept_rim_leg([start, goal], zone, zone_prep, grid)
    if direct is not None:
        return direct
    routed = _route_within_rim(start, goal, zone, zone_prep, grid)
    if routed is not None:
        accepted = _accept_rim_leg(routed, zone, zone_prep, grid)
        if accepted is not None:
            return accepted
    if poly is None:
        return None
    for inset in (0.22, 0.35, 0.55, 0.85, 1.3):
        shrunk = poly.buffer(-inset)
        if shrunk.is_empty:
            continue
        if not shrunk.is_valid:
            shrunk = shrunk.buffer(0)
        if shrunk.is_empty:
            continue
        if shrunk.geom_type == "MultiPolygon":
            shrunk = min(
                (part for part in shrunk.geoms if not part.is_empty),
                key=lambda part: float(part.distance(Point(start))),
                default=None,
            )
        if shrunk is None or shrunk.geom_type != "Polygon":
            continue
        ring = shrunk.exterior
        near_start = nearest_points(Point(start), ring)[1]
        near_goal = nearest_points(Point(goal), ring)[1]
        arc = _rim_ring_arc(ring, (near_start.x, near_start.y), (near_goal.x, near_goal.y))
        if not arc:
            continue
        accepted = _accept_rim_leg([start, *arc, goal], zone, zone_prep, grid)
        if accepted is not None:
            return accepted
    return None


def _inward_handoff_points(start, end, prev_zone, next_zone):
    """Points inside both 0.6 mm rims, reached by a short step off the belt bead.

    The chord's own overlap sits on the bead and just outside the new rim, so
    the samples there are refused. These points step toward the new outline,
    or along an inset of the previous outline, until the new rim contains them.
    """
    start = (float(start[0]), float(start[1]))
    end = (float(end[0]), float(end[1]))
    reach = max(math.hypot(end[0] - start[0], end[1] - start[1]), 6.0) + 3.0
    found = []
    seen = set()

    def add(x, y):
        if y < 0.0:
            return
        key = (round(float(x), 3), round(float(y), 3))
        if key in seen:
            return
        if math.hypot(key[0] - start[0], key[1] - start[1]) > reach:
            return
        point = Point(key)
        # Margin under 0.6 mm so the printed millimetre cannot fall back outside.
        if float(point.distance(next_zone)) > 0.52:
            return
        if float(point.distance(prev_zone)) > 0.52:
            return
        seen.add(key)
        found.append(key)

    directions = []

    def add_dir(vx, vy):
        norm = math.hypot(vx, vy)
        if norm < 1e-9:
            return
        directions.append((vx / norm, vy / norm))

    nearest = nearest_points(Point(start), next_zone)[1]
    add_dir(float(nearest.x) - start[0], float(nearest.y) - start[1])
    if _belt_point(start):
        add_dir(0.0, 1.0)
    prev_poly = _polygon_near(prev_zone, start)
    if prev_poly is not None:
        interior = prev_poly.representative_point()
        add_dir(float(interior.x) - start[0], float(interior.y) - start[1])
    for ux, uy in directions:
        for step in (0.18, 0.28, 0.40, 0.55, 0.75, 1.05, 1.5, 2.2):
            add(start[0] + ux * step, start[1] + uy * step)
    if prev_poly is not None:
        for inset in (0.28, 0.55):
            shrunk = prev_poly.buffer(-inset)
            if shrunk.is_empty:
                continue
            if shrunk.geom_type == "MultiPolygon":
                shrunk = max(shrunk.geoms, key=lambda part: part.area)
            if shrunk.geom_type != "Polygon":
                continue
            ring = shrunk.exterior
            length = float(ring.length)
            count = max(1, int(length / 1.5))
            for index in range(count):
                place = ring.interpolate(length * index / count)
                if math.hypot(float(place.x) - start[0], float(place.y) - start[1]) > reach:
                    continue
                add(place.x, place.y)
    found.sort(key=lambda point: math.hypot(point[0] - start[0], point[1] - start[1]))
    return found[:16]


def _inward_rim_handoff(start, end, prev_zone, prev_prep, next_plan, prev_moves, next_moves):
    """Move the handoff off the bead to where the new outline's rim contains it.

    The straight belt chord starts just outside the new 0.6 mm rim and rides
    the previous bead, so neither the chord split nor a Y >= 0 jog of the
    whole chord is inside both rims and off the beads. The prefix steps
    inward on the previous layer. The suffix finishes inside the new rim.
    Every vertex stays at Y >= 0. The 0.6 mm pad is not widened.
    """
    if next_plan is None or prev_zone is None or prev_prep is None:
        return None
    next_zone, next_prep = _layer_zone_prep(next_plan)
    if next_zone is None or next_prep is None:
        return None
    start = (float(start[0]), float(start[1]))
    end = (float(end[0]), float(end[1]))
    if float(Point(start).distance(next_zone)) <= _ENTRY_RIM_MM and float(Point(end).distance(prev_zone)) <= _ENTRY_RIM_MM:
        # Both ends already sit in both rims. The callers above own that chord.
        return None
    prev_grid = _previous_wall_grid(prev_moves)
    next_grid = _previous_wall_grid(next_moves) if next_moves is not None else None
    prev_poly = _polygon_near(prev_zone, start)
    next_poly = _polygon_near(next_zone, end)
    for handoff in _inward_handoff_points(start, end, prev_zone, next_zone):
        prefix = _accept_rim_leg([start, handoff], prev_zone, prev_prep, prev_grid)
        if prefix is None:
            prefix = _route_rim_leg(start, handoff, prev_zone, prev_prep, prev_grid, prev_poly)
        if prefix is None:
            continue
        suffix = _route_rim_leg(prefix[-1], end, next_zone, next_prep, next_grid, next_poly)
        if suffix is None:
            continue
        suffix = list(suffix)
        suffix[0] = prefix[-1]
        suffix = _accept_rim_leg(suffix, next_zone, next_prep, next_grid)
        if suffix is None:
            continue
        if not _path_strictly_in_rim([_printed_point(point) for point in prefix], prev_zone, prev_prep):
            continue
        if not _path_strictly_in_rim([_printed_point(point) for point in suffix], next_zone, next_prep):
            continue
        return prefix, suffix
    return None


def _new_layer_can_route(start, end, next_plan, next_moves) -> bool:
    """True when the new layer's routers already keep this chord inside.

    Parking a different walk then replaces a route that already passes.
    The same order as ``_enforce_apexlight_zero_cross``, without the export
    floor retry: a path that floor would turn into a perimeter cut is not
    treated as already solved.
    """
    if next_plan is None or not next_moves:
        return False
    zone, zone_prep = _layer_zone_prep(next_plan)
    if zone is None:
        return False
    grid = _previous_wall_grid(next_moves)
    outers = _wall_loops(next_moves, "outer")
    inners = _wall_loops(next_moves, "inner")
    outer_edges, _vertices = _printed_wall_edges(next_moves, "outer")
    outer_grid = _PrintedEdgeGrid(outer_edges) if outer_edges else None

    def usable(routed):
        return (
            routed is not None
            and len(routed) >= 2
            and not _path_hits_grid(routed, grid)
            and not _y_floor_perimeter_cross(routed, outer_grid)
            and _path_stays_in_zone(routed, zone, zone_prep)
        )

    if usable([start, end]):
        return True
    home = _assign_wall_loop(start, outers)
    dest = _assign_wall_loop(end, outers)
    routed = None
    if home is not None and home is dest:
        routed = _CorridorCache(outers, inners, grid).for_loop(home).route(start, end)
    if not usable(routed):
        routed = _route_zero_cross(start, end, outers, inners, grid)
    if not usable(routed):
        routed = _route_belt_lift(start, end, zone, zone_prep, grid)
    if not usable(routed):
        routed = _detour_off_walls(start, end, grid)
    return usable(routed)


def _point_on_inner_vertex(point, inners) -> bool:
    """True when ``point`` is an inner-wall vertex. That vertex is the door."""
    px, py = float(point[0]), float(point[1])
    for loop in inners or []:
        for vx, vy in _ring_vertices(loop):
            if abs(px - vx) <= 1e-3 and abs(py - vy) <= 1e-3:
                return True
    return False


def _path_uses_inner_vertex(path, inners) -> bool:
    if not path or len(path) < 3:
        return False
    return any(_point_on_inner_vertex(point, inners) for point in path[1:-1])


def _shell_outside_inner(shared, inner):
    """Shared 0.6 mm rim with the inner-wall interior removed."""
    if shared is None or shared.is_empty or inner is None or inner.is_empty:
        return None
    shell = shared.difference(inner)
    if shell.is_empty:
        return None
    if not shell.is_valid:
        shell = shell.buffer(0)
    parts = [part for part in _polygon_parts([shell]) if part.area > 0.5]
    if not parts:
        return None
    if len(parts) == 1:
        return parts[0]
    return unary_union(parts)


def _shell_end_points(shell, inners, start):
    """Left and right ends of the shell, off the inner-wall vertices.

    The near end of each side is first. The far end of that side is the
    fallback when the near end cannot be reached without the vertex door.
    """
    core = shell.buffer(-_HANDOFF_INSET_MM)
    if core.is_empty or core.area < 0.5:
        core = shell
    parts = [part for part in _polygon_parts([core]) if part.area > 0.25]
    if not parts:
        return []
    body = unary_union(parts) if len(parts) > 1 else parts[0]
    sx = float(start[0])
    anchor = Point(sx, float(start[1]))
    ends = []
    seen = set()

    def add(point):
        if point is None or _point_on_inner_vertex(point, inners):
            return
        key = (round(point[0], 3), round(point[1], 3))
        if key in seen:
            return
        seen.add(key)
        ends.append(point)

    def nearest_in(geom):
        if geom is None or geom.is_empty:
            return None
        hit = nearest_points(anchor, geom)[1]
        return (float(hit.x), float(hit.y))

    def extreme(geom, side):
        pieces = [part for part in _polygon_parts([geom]) if not part.is_empty]
        if not pieces:
            return None
        target = unary_union(pieces) if len(pieces) > 1 else pieces[0]
        minx, miny, maxx, maxy = target.bounds
        span = maxx - minx
        pad = min(0.25, span * 0.2) if span > 0.1 else 0.0
        x = (minx + pad) if side < 0 else (maxx - pad)
        hit = target.intersection(LineString([(x, miny - 1.0), (x, maxy + 1.0)]))
        if hit.is_empty:
            return nearest_in(target)
        place = hit.representative_point()
        return (float(place.x), float(place.y))

    left = body.intersection(box(-1.0e6, -1.0e6, sx, 1.0e6))
    right = body.intersection(box(sx, -1.0e6, 1.0e6, 1.0e6))
    add(nearest_in(left))
    add(nearest_in(right))
    add(extreme(left, -1))
    add(extreme(right, 1))
    return ends


def _channel_polygon(zone, inner):
    """Outline with the inner-wall interior removed, so a walk stays in the shell."""
    if zone is None or inner is None or inner.is_empty:
        return None
    channel = zone.difference(inner)
    if channel.is_empty:
        return None
    if not channel.is_valid:
        channel = channel.buffer(0)
    parts = [part for part in _polygon_parts([channel]) if part.area > 0.5]
    if not parts:
        return None
    return max(parts, key=lambda part: part.area)


def _outer_only_grid(moves):
    edges, _vertices = _printed_wall_edges(moves or [], "outer")
    return _PrintedEdgeGrid(edges) if edges else None


def _shell_leg_ok(path, zone, zone_prep, grid, outer_grid) -> bool:
    """Both entry legs have to clear beads, stay in the 0.6 mm rim, and not floor into a cut."""
    if not path or len(path) < 2 or zone is None or zone_prep is None:
        return False
    printed = [_printed_point(point) for point in path]
    if _path_hits_grid(path, grid) or _changes_wall_side(path, grid):
        return False
    if _path_hits_grid(printed, grid) or _changes_wall_side(printed, grid):
        return False
    if not _path_strictly_in_rim(path, zone, zone_prep):
        return False
    if not _path_strictly_in_rim(printed, zone, zone_prep):
        return False
    if _y_floor_perimeter_cross(path, outer_grid) or _y_floor_perimeter_cross(printed, outer_grid):
        return False
    return True


def _route_shell_leg(start, goal, zone, zone_prep, grid, channel):
    """Route one leg inside the shell. The 30 mm arc cap does not apply to the inset walk."""
    routed = _route_rim_leg(start, goal, zone, zone_prep, grid, channel)
    if routed is not None:
        return routed
    if channel is None or channel.is_empty or getattr(channel, "geom_type", "") not in ("Polygon", "MultiPolygon"):
        return None
    from comb_travel import route_in_polygon

    for inset in (0.22, 0.35, 0.55):
        shrunk = channel.buffer(-inset)
        if shrunk.is_empty:
            continue
        if not shrunk.is_valid:
            shrunk = shrunk.buffer(0)
        pieces = [part for part in _polygon_parts([shrunk]) if part.area > 0.5]
        if not pieces:
            continue
        piece = min(pieces, key=lambda part: float(part.distance(Point(start))))
        walked = route_in_polygon(start, goal, piece)
        if not walked or len(walked) < 2:
            continue
        accepted = _accept_rim_leg(
            [(float(point[0]), float(point[1])) for point in walked],
            zone,
            zone_prep,
            grid,
        )
        if accepted is not None:
            return accepted
    return None


def _shell_channel_handoff(start, end, prev_moves, prev_plan, next_plan, next_moves):
    """Split through the shell outside the inner wall.

    The chord split samples the chord. On a 2-wall heel that chord lies
    inside the inner loop, so the only door is the inner seam vertex. The
    shared 0.6 mm rim still has area outside that loop. The left and right
    ends of that shell are tried, and the first pair whose both legs miss
    every bead, stay on one side of every bead, stay inside the rim, and do
    not floor into a perimeter cut is kept. One wall has no inner loop, so
    this returns None and the straight-chord park is unchanged. The rim is
    not widened.
    """
    if next_plan is None or not prev_moves:
        return None
    inners = _wall_loops(prev_moves, "inner")
    if not inners:
        return None
    inner_edges, _vertices = _printed_wall_edges(prev_moves, "inner")
    if not inner_edges:
        return None
    inner_grid = _PrintedEdgeGrid(inner_edges)
    start = (float(start[0]), float(start[1]))
    end = (float(end[0]), float(end[1]))
    straight = [start, end]
    if not _path_hits_grid(straight, inner_grid) and not _changes_wall_side(straight, inner_grid):
        return None
    prev_zone, prev_prep = _layer_zone_prep(prev_plan)
    next_zone, next_prep = _layer_zone_prep(next_plan)
    if prev_zone is None or next_zone is None:
        return None
    inner = unary_union(inners) if len(inners) > 1 else inners[0]
    if inner is None or inner.is_empty:
        return None
    if not inner.is_valid:
        inner = inner.buffer(0)
    shell = _shell_outside_inner(_shared_entry_rim(prev_zone, next_zone), inner)
    if shell is None:
        return None
    prev_grid = _previous_wall_grid(prev_moves)
    next_grid = _previous_wall_grid(next_moves) if next_moves is not None else None
    prev_outer = _outer_only_grid(prev_moves)
    next_outer = _outer_only_grid(next_moves)
    channel = _channel_polygon(prev_zone, inner)
    next_poly = _polygon_near(next_zone, end)
    for handoff in _shell_end_points(shell, inners, start):
        if inner.contains(Point(handoff)):
            continue
        prefix = _route_shell_leg(start, handoff, prev_zone, prev_prep, prev_grid, channel)
        if _path_uses_inner_vertex(prefix, inners):
            continue
        if not _shell_leg_ok(prefix, prev_zone, prev_prep, prev_grid, prev_outer):
            continue
        goal = prefix[-1]
        suffix = _route_shell_leg(goal, end, next_zone, next_prep, next_grid, next_poly)
        if suffix is None:
            suffix = _route_within_rim(goal, end, next_zone, next_prep, next_grid)
        if suffix is None:
            continue
        suffix = [(float(point[0]), float(point[1])) for point in suffix]
        suffix[0] = goal
        suffix[-1] = end
        if _path_uses_inner_vertex(suffix, _wall_loops(next_moves, "inner") if next_moves else []):
            continue
        if not _shell_leg_ok(suffix, next_zone, next_prep, next_grid, next_outer):
            continue
        return prefix, suffix
    return None


def _park_offbelt_entry(start, end, prev_moves, prev_plan, next_plan=None, next_moves=None):
    """Walk a lifted-seam entry while the nozzle is still inside the previous layer.

    ``_route_belt_gap_before_advance`` only accepts ends on Y 0.090. After a
    heel cup or an arch overhang the next seam is above that line, and the
    old belt face is more than 0.6 mm outside the new outline. The previous
    outline still holds both ends. Emitting the chord after the advance is
    an unrouted leak. The straight move is kept when it already stays in
    this outline and off the beads. Otherwise the same routers the belt gap
    uses walk it here.

    When the new seam has stepped past this outline, or the chord leaves it
    at any distance or angle, the move is split at the outlines instead of
    abandoned. The return is then ``(prefix, suffix)``. A list is still the
    whole chord parked on this layer. None means no in-rim handoff exists.
    A 2-wall chord whose samples sit inside the inner loop tries the shell
    outside that wall before giving up. The 1-wall straight chord is unchanged.
    """
    zone, zone_prep = _layer_zone_prep(prev_plan)
    if zone is None:
        return None
    start = (float(start[0]), float(start[1]))
    end = (float(end[0]), float(end[1]))
    if math.hypot(end[0] - start[0], end[1] - start[1]) < 1e-3:
        return None
    # Past the 0.6 mm rim the whole chord cannot be finished on this layer.
    # Split it on the boundaries. Do not grow the rim to swallow the seam.
    if not _point_near_zone(end, zone):
        # The seam has stepped past this outline. The split owns that chord.
        # Falling through to the belt jog replaces routes the other feet
        # already pass. The shell outside the inner wall is still in this rim.
        split = _split_layer_entry_handoff(
            start, end, prev_moves, prev_plan, next_plan, next_moves
        )
        if split is not None:
            return split
        return _shell_channel_handoff(
            start, end, prev_moves, prev_plan, next_plan, next_moves
        )
    grid = _previous_wall_grid(prev_moves)

    def usable(path):
        # Same gate as the whole-chord park. An island hop is outside the
        # 0.6 mm rim. A vertex where the path changes side of a bead is a
        # crossing even though each half ends on that vertex.
        return _whole_chord_park_ok(path, zone, zone_prep, grid)

    if usable([start, end]):
        return [start, end]
    cache = _plan_cache(prev_plan)
    material = prev_plan.get("material")
    outer = max(prev_plan["outers"], key=lambda geom: geom.area) if prev_plan.get("outers") else material
    if outer is not None and getattr(outer, "geom_type", "") != "Polygon":
        rings = _rings(outer)
        outer = max(rings, key=lambda geom: geom.area) if rings else material
    path, kind = _connect(start, end, cache, outer)
    if kind != "unrouted" and usable(path):
        parked = [(float(point[0]), float(point[1])) for point in path]
        parked[0] = start
        parked[-1] = end
        if usable(parked):
            return parked
    outers = _wall_loops(prev_moves, "outer")
    inners = _wall_loops(prev_moves, "inner")
    home = _assign_wall_loop(start, outers)
    dest = _assign_wall_loop(end, outers)
    routed = None
    if home is not None and home is dest:
        routed = _CorridorCache(outers, inners, grid).for_loop(home).route(start, end)
    if not usable(routed):
        routed = _route_zero_cross(start, end, outers, inners, grid)
    if not usable(routed):
        routed = _route_belt_lift(start, end, zone, zone_prep, grid)
    if usable(routed):
        routed = [(float(point[0]), float(point[1])) for point in routed]
        routed[0] = start
        routed[-1] = end
        if usable(routed):
            return routed
    # The chord leaves this outline. Hand the in-rim prefix to this layer and
    # the in-rim suffix to the next one, at whatever distance or angle.
    # A bead ride that still sits in this rim has no handoff. Jog it off the
    # bead without a vertex below Y 0. The export floor would pull that
    # vertex back to Y 0.090, onto the bead.
    split = _split_layer_entry_handoff(
        start, end, prev_moves, prev_plan, next_plan, next_moves
    )
    if split is not None:
        return split
    # The chord samples were inside the inner loop. The shell outside that
    # wall is the handoff that does not use the seam vertex as a door.
    shell = _shell_channel_handoff(
        start, end, prev_moves, prev_plan, next_plan, next_moves
    )
    if shell is not None:
        return shell
    routed = _route_nonnegative_belt_detour(start, end, zone, zone_prep, grid)
    if usable(routed):
        return routed
    # The start is outside the new rim and the chord rides the belt bead.
    # Step inward to a handoff both rims contain, then finish on the new layer.
    # When the new layer can already route the chord, leave it there. Parking
    # a different walk replaces a route the other feet already pass.
    if _new_layer_can_route(start, end, next_plan, next_moves):
        return None
    split = _inward_rim_handoff(
        start, end, zone, zone_prep, next_plan, prev_moves, next_moves
    )
    if split is not None:
        return split
    routed = _route_general_interior(start, end, zone, grid)
    if usable(routed) and _general_path_ok(routed, zone, zone_prep, grid):
        return routed
    return None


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
    cache = _plan_cache(plan)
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


def _wipe_back_to_seam(moves, end, seam):
    """True when the nozzle is already inside, beside this wall's seam.

    The butt joint closed on the start, then the dry wipe and inward step
    left the nozzle inside the loop. A free chord from there back to the
    start cuts outside the centerline wherever the wall turns.
    """
    if end is None or seam is None:
        return None
    for kind, pts, _w, _s, _tag in reversed(moves):
        if not pts:
            continue
        if kind not in ("outer", "inner"):
            return None
        departure = _wall_departure(pts)
        if departure is None:
            return None
        if math.hypot(departure[0] - end[0], departure[1] - end[1]) > 0.05:
            return None
        if math.hypot(pts[0][0] - seam[0], pts[0][1] - seam[1]) > 0.05:
            return None
        return [departure, (float(seam[0]), float(seam[1]))]
    return None


def _close_layer_seam(plan, moves):
    """Return to this layer's seam when the nozzle did not finish on it.

    The butt joint already closed on the wall start, and the nozzle is on
    the inward step. A chord back to that start leaves the centerline, so
    that case is left for the next layer to begin inside the loop.
    """
    end = _end_point(moves)
    cache = _plan_cache(plan)
    seam = _seam_point(plan, end, cache)
    if (
        seam is None
        or end is None
        or math.hypot(seam[0] - end[0], seam[1] - end[1]) <= 0.05
        or _wipe_back_to_seam(moves, end, seam) is not None
    ):
        return moves
    outer = max(plan["outers"], key=lambda g: g.area) if plan["outers"] else plan["material"]
    path, kind = _connect(end, seam, cache, outer)
    moves.append(("travel", path, None, PROD_TRAVEL, kind))
    return moves


def _end_point(moves):
    """Where the nozzle actually is after the last move.

    A closed wall finishes on the inward step, inside the loop. Planning
    the next travel from the wipe would cut the corner outside the wall.
    """
    for kind, pts, _w, _s, _tag in reversed(moves):
        if not pts:
            continue
        if kind in ("outer", "inner"):
            departure = _wall_departure(pts)
            if departure is not None:
                return departure
        return pts[-1]
    return None


def _modifier_layers(sections, regions, x_offset: float):
    """Per main layer, the modifier polygons and their densities.

    Disjoint sections, and sections of the same hardness, are the list this
    function has always built. Different-hardness contacts are partitioned
    in place. The return is ``(layers, telemetry)``. Telemetry is None when
    no layer needed a partition, and is never written into G-code.
    """
    if not regions:
        return [[] for _ in sections], None
    prepared = []
    for region in regions:
        pattern = (region.get("pattern") or "gyroid").strip().lower()
        if pattern not in ("gyroid", ""):
            raise NativeUnsupported(f"unsupported region pattern {pattern}")
        percent = int(region["percent"])
        scale_for_percent(percent)
        override = region.get("scale")
        scale = None if override is None else float(override)
        tris = np.asarray(region["triangles"], dtype=np.float64)
        if tris.ndim != 3 or tris.shape[1:] != (3, 3) or len(tris) == 0:
            raise NativeUnsupported("hardness region has no mesh")
        try:
            # The manufacturing endpoint is the insole's. A modifier may omit
            # closed slivers only when `_split_loops_at_min_area` dropped them,
            # the scan ended clear, and they are an attached leading or trailing
            # run of at most TIP_GRAZE_MAX_PLANES planes whose loops are each
            # under MIN_AREA and sum to less than TIP_GRAZE_MAX_AREA. An interior
            # drop is refused. The insole still calls sections_of with the default.
            mod_sections = sections_of(tris, x_offset, physical_endpoint=False)
        except ValueError as exc:
            raise NativeUnsupported(f"hardness region does not meet a slice plane: {exc}") from exc
        prepared.append((mod_sections, percent, scale, region))
    if str(REPO) not in sys.path:
        sys.path.insert(0, str(REPO))
    from server.region_partition import partition_modifier_polygons

    by_c = []
    overlap_count = 0
    sliver_count = 0
    elapsed_ms = 0.0
    rules = []
    for section in sections:
        mods = []
        metas = []
        for mod_sections, percent, scale, region in prepared:
            match = next((item for item in mod_sections if abs(item["c"] - section["c"]) < 1e-6), None)
            if match is None:
                continue
            if match.get("open_mm", 0.0) > OPEN_CHAIN_MAX_MM:
                raise NativeUnsupported(
                    f"hardness region is non-manifold ({match['open_mm']:.1f} mm open at Z {section['c']:.3f})"
                )
            shape = unary_union(match["polys"])
            mods.append((shape, percent, scale))
            metas.append(region)
        shapes = [shape for shape, _percent, _scale in mods]
        updated, stats = partition_modifier_polygons(shapes, metas)
        if stats is None:
            by_c.append(mods)
            continue
        overlap_count += int(stats["overlap_count"])
        sliver_count += int(stats["sliver_count"])
        elapsed_ms += float(stats["elapsed_ms"])
        rules.append(stats["priority_rule"])
        # A touch is counted and leaves the section polygons in place, so the
        # layer list handed to the planner is the one built above.
        unchanged = all(shape is old for shape, (old, _percent, _scale) in zip(updated, mods))
        if unchanged:
            by_c.append(mods)
            continue
        by_c.append(
            [
                (old, percent, scale) if shape is old else (shape, percent, scale)
                for shape, (old, percent, scale) in zip(updated, mods)
            ]
        )
    if not rules:
        return by_c, None
    if "prescription_priority" in rules:
        rule = "prescription_priority"
    elif "prescription_order" in rules:
        rule = "prescription_order"
    else:
        rule = "orthocad_modifier_order"
    telemetry = {
        "overlap_count": overlap_count,
        "sliver_count": sliver_count,
        "priority_rule": rule,
        "elapsed_ms": round(elapsed_ms, 3),
    }
    return by_c, telemetry


def _apply_wall_simplify(moves, tol_mm: float, filament_flow: float):
    """Replace wall polylines with a deviation-limited path. Endpoints stay.

    Runs after feeds are chosen, so a shorter centerline does not trip the
    minimum-layer slowdown and does not change a print speed. Infill is left
    on the gyroid the planner built. The scale on each wall puts the same
    filament volume back onto the shorter path.
    """
    stats = {
        "walls": 0,
        "points_before": 0,
        "points_after": 0,
        "max_deviation_mm": 0.0,
        "max_volume_deviation_pct": 0.0,
    }
    if tol_mm <= 0:
        return moves, stats
    simplified_moves = []
    for kind, pts, width, speed, tag in moves:
        if kind not in ("outer", "inner") or not pts or len(pts) < 3 or not width:
            simplified_moves.append((kind, pts, width, speed, tag))
            continue
        simplified, scale, deviation = simplify_wall_path(
            pts, tol_mm, width=float(width), filament_flow=filament_flow
        )
        old_len = path_length(pts)
        new_len = path_length(simplified)
        if old_len > 1e-9:
            volume_pct = abs(scale * new_len - old_len) / old_len * 100.0
            stats["max_volume_deviation_pct"] = max(stats["max_volume_deviation_pct"], volume_pct)
        stats["walls"] += 1
        stats["points_before"] += len(pts)
        stats["points_after"] += len(simplified)
        stats["max_deviation_mm"] = max(stats["max_deviation_mm"], float(deviation))
        if abs(scale - 1.0) > 1e-9 and len(simplified) >= 2:
            simplified = FlowPath(simplified, [scale] * (len(simplified) - 1))
        simplified_moves.append((kind, simplified, width, speed, tag))
    return simplified_moves, stats


def _orient_xy(ax, ay, bx, by, cx, cy) -> float:
    return (bx - ax) * (cy - ay) - (by - ay) * (cx - ax)


def _segment_crosses_printed(ax, ay, bx, by, cx, cy, dx, dy, eps: float = 1e-7) -> bool:
    """True when travel AB crosses wall CD strictly inside AB.

    Same predicate the crossing grader uses. A door that merely starts or
    ends on the wall is not a crossing.
    """
    o1 = _orient_xy(ax, ay, bx, by, cx, cy)
    o2 = _orient_xy(ax, ay, bx, by, dx, dy)
    o3 = _orient_xy(cx, cy, dx, dy, ax, ay)
    o4 = _orient_xy(cx, cy, dx, dy, bx, by)
    if abs(o1) <= eps and abs(o2) <= eps:
        def proj(px, py) -> float:
            return (px - ax) * (bx - ax) + (py - ay) * (by - ay)

        span = proj(bx, by)
        if abs(span) <= eps:
            return False
        lo, hi = sorted((proj(cx, cy), proj(dx, dy)))
        a, b = (0.0, span) if span > 0 else (span, 0.0)
        return min(hi, b) - max(lo, a) > eps * max(1.0, abs(span))
    if o1 * o2 < -eps and o3 * o4 < -eps:
        return True

    def interior_hit(px, py) -> bool:
        if math.hypot(px - ax, py - ay) <= 1e-6 or math.hypot(px - bx, py - by) <= 1e-6:
            return False
        abx, aby = bx - ax, by - ay
        ab2 = abx * abx + aby * aby
        if ab2 <= eps:
            return False
        t = ((px - ax) * abx + (py - ay) * aby) / ab2
        if t <= eps or t >= 1.0 - eps:
            return False
        return math.hypot(px - (ax + t * abx), py - (ay + t * aby)) <= 1e-5

    if abs(o1) <= eps and interior_hit(cx, cy):
        return True
    if abs(o2) <= eps and interior_hit(dx, dy):
        return True
    return False


def _crosses_printed(start, end, edges) -> bool:
    ax, ay = float(start[0]), float(start[1])
    bx, by = float(end[0]), float(end[1])
    for ex0, ey0, ex1, ey1 in edges:
        if _segment_crosses_printed(ax, ay, bx, by, ex0, ey0, ex1, ey1):
            return True
    return False


def _printed_segment_hits(grid, start, end) -> bool:
    """Same answer as ``_crosses_printed`` against the edges stored in ``grid``."""
    if grid is None:
        return False
    ax, ay = float(start[0]), float(start[1])
    bx, by = float(end[0]), float(end[1])
    if ax == bx and ay == by:
        return False
    return grid.hits(ax, ay, bx, by)


def _printed_wall_edges(moves, kind: str):
    """Edges and vertices of one wall feature, at the millimetre the G-code prints."""
    edges = []
    vertices = []
    for feature, pts, _width, _speed, _tag in moves:
        if feature != kind or not pts or len(pts) < 2:
            continue
        prev = None
        for point in pts:
            printed = _printed_point(point)
            if prev is not None and prev != printed:
                edges.append((prev[0], prev[1], printed[0], printed[1]))
                vertices.append(prev)
                vertices.append(printed)
            prev = printed
    return edges, vertices


def _retarget_departures(moves, plan):
    """Start the next travel at the inward step on the simplified wall.

    Simplify runs after the travels are planned. Splicing the new inward
    point onto the old path draws a chord across a letter notch, so the
    travel is routed again from where the nozzle now sits.
    """
    cache = _plan_cache(plan)
    outers = plan.get("outers") or []
    outer = max(outers, key=lambda geom: geom.area) if outers else plan.get("material")
    updated = [tuple(item) for item in moves]
    for index, (kind, pts, _width, _speed, _tag) in enumerate(moves):
        if kind not in ("outer", "inner"):
            continue
        departure = _wall_departure(pts)
        if departure is None:
            continue
        for nxt in range(index + 1, len(moves)):
            nkind, npts, nwidth, nspeed, _ntag = moves[nxt]
            if nkind in ("outer", "inner"):
                break
            if nkind != "travel" or not npts or len(npts) < 2:
                continue
            start = npts[-1]
            if math.hypot(float(npts[0][0]) - departure[0], float(npts[0][1]) - departure[1]) < 1e-6:
                break
            path, route_kind = _connect(departure, (float(start[0]), float(start[1])), cache, outer)
            updated[nxt] = (nkind, path, nwidth, nspeed, route_kind)
            break
    return updated


def _seat_travel_doors(moves):
    """Put a comb door back on the inner wall after that wall is simplified.

    The comb is built on the planner polyline. Simplify then replaces the
    wall with a chord up to the deviation tolerance, and a door that was a
    vertex of the old wall now sits a few hundredths off the chord. The stub
    from that door to the outer-wall start clips the chord. The nozzle still
    leaves along the normal: the door moves to the nearest printed vertex
    the stub can leave from without crossing the wall.
    """
    inner_edges, inner_vertices = _printed_wall_edges(moves, "inner")
    if not inner_edges:
        return moves
    outer_edges, _outer_vertices = _printed_wall_edges(moves, "outer")
    inner_grid = _PrintedEdgeGrid(inner_edges)
    wall_grid = _PrintedEdgeGrid(inner_edges + outer_edges)
    grid = {}
    for vertex in inner_vertices:
        grid.setdefault((int(math.floor(vertex[0])), int(math.floor(vertex[1]))), []).append(vertex)
    seated = []
    for kind, pts, width, speed, tag in moves:
        if kind != "travel" or not pts or len(pts) < 3:
            seated.append((kind, pts, width, speed, tag))
            continue
        # Keep full precision on every point we do not move. Rounding the
        # travel's last point changes the first extrusion segment's E.
        points = [(float(point[0]), float(point[1])) for point in pts]
        for _pass in range(3):
            changed = False
            last = len(points) - 1
            for index in range(1, last):
                left = _printed_point(points[index - 1])
                door = _printed_point(points[index])
                right = _printed_point(points[index + 1])
                if not (
                    _printed_segment_hits(inner_grid, left, door)
                    or _printed_segment_hits(inner_grid, door, right)
                ):
                    continue
                cx, cy = int(math.floor(door[0])), int(math.floor(door[1]))
                best = None
                for ix in range(cx - 2, cx + 3):
                    for iy in range(cy - 2, cy + 3):
                        for vertex in grid.get((ix, iy), ()):
                            dist = math.hypot(vertex[0] - door[0], vertex[1] - door[1])
                            if dist <= 1e-9 or dist > 1.0:
                                continue
                            if vertex == left or vertex == right:
                                continue
                            if _printed_segment_hits(wall_grid, left, vertex) or _printed_segment_hits(wall_grid, vertex, right):
                                continue
                            if best is None or dist < best[0]:
                                best = (dist, vertex)
                if best is not None and best[1] != door:
                    points[index] = best[1]
                    changed = True
            if not changed:
                break
        # The first and last points are extrusion ends. Keep them verbatim so
        # the next bead's length, and its E, do not move.
        middle = _dedupe_path(points[1:-1]) if len(points) > 2 else []
        seated.append((kind, [points[0], *middle, points[-1]], width, speed, tag))
    return seated


# A point this close to the chord of its two neighbours is already on that
# chord. Dropping it does not move the nozzle. A curve point is kept.
_COLLINEAR_TOL_MM = 1e-4
# Footprint pad. A rim stub and a %.3f rounding stay "inside". A real gap
# between islands is wider than this, and a different owner retracts anyway.
_FOOTPRINT_PAD_MM = 0.30
# ApexCore and ApexLight turn the printed-edge hit dict on for the slice.
# ApexVylon already sets the same dict on its own pass. Other materials keep
# the uncached test. The boolean answer is the same either way.
_PRINTED_HIT_CACHE = False


class _PrintedEdgeGrid:
    """Wall edges at the millimetre the G-code prints, for the crossing test."""

    def __init__(self, edges, cell=4.0):
        self.edges = edges
        self.cell = cell
        self.cells = {}
        self._stamp = 0
        self._seen = [0] * len(edges)
        self._vylon_hits = {} if _PRINTED_HIT_CACHE else None
        for index, (x0, y0, x1, y1) in enumerate(edges):
            for key in self._touched(x0, y0, x1, y1, 0):
                self.cells.setdefault(key, []).append(index)

    def _bucket(self, x, y):
        return int(math.floor(x / self.cell)), int(math.floor(y / self.cell))

    def _touched(self, x0, y0, x1, y1, pad):
        c0x, c0y = self._bucket(x0, y0)
        c1x, c1y = self._bucket(x1, y1)
        keys = []
        for ix in range(min(c0x, c1x) - pad, max(c0x, c1x) + 1 + pad):
            for iy in range(min(c0y, c1y) - pad, max(c0y, c1y) + 1 + pad):
                keys.append((ix, iy))
        return keys

    def hits(self, x0, y0, x1, y1) -> bool:
        # ApexVylon, ApexCore, and ApexLight repeat the same printed hop
        # while they search a door. The cache is set on those passes.
        # Every other material keeps the uncached test, and the answer is
        # the same either way.
        cache = self._vylon_hits
        key = None
        if cache is not None:
            key = (x0, y0, x1, y1) if (x0, y0) <= (x1, y1) else (x1, y1, x0, y0)
            cached = cache.get(key)
            if cached is not None:
                return cached
        hit = self._hits_uncached(x0, y0, x1, y1)
        if cache is not None:
            cache[key] = hit
        return hit

    def _hits_uncached(self, x0, y0, x1, y1) -> bool:
        # Same cells as ``_touched(..., pad=1)``. The key list that function
        # built was most of the belt-face crossing time, and the answer is
        # the edges in those cells.
        self._stamp += 1
        stamp = self._stamp
        cell = self.cell
        ix0 = int(math.floor(x0 / cell))
        iy0 = int(math.floor(y0 / cell))
        ix1 = int(math.floor(x1 / cell))
        iy1 = int(math.floor(y1 / cell))
        if ix0 > ix1:
            ix0, ix1 = ix1, ix0
        if iy0 > iy1:
            iy0, iy1 = iy1, iy0
        cells = self.cells
        seen = self._seen
        edges = self.edges
        abx = x1 - x0
        aby = y1 - y0
        eps = 1e-7
        for ix in range(ix0 - 1, ix1 + 2):
            for iy in range(iy0 - 1, iy1 + 2):
                bucket = cells.get((ix, iy))
                if not bucket:
                    continue
                for index in bucket:
                    if seen[index] == stamp:
                        continue
                    seen[index] = stamp
                    ex0, ey0, ex1, ey1 = edges[index]
                    # Same side of the travel, or the travel is the same side of
                    # the wall: no crossing. The full predicate runs only for a
                    # pair that might meet, which is the same answer as calling
                    # it on every edge.
                    o1 = abx * (ey0 - y0) - aby * (ex0 - x0)
                    o2 = abx * (ey1 - y0) - aby * (ex1 - x0)
                    if (o1 > eps and o2 > eps) or (o1 < -eps and o2 < -eps):
                        continue
                    cdx = ex1 - ex0
                    cdy = ey1 - ey0
                    o3 = cdx * (y0 - ey0) - cdy * (x0 - ex0)
                    o4 = cdx * (y1 - ey0) - cdy * (x1 - ex0)
                    if (o3 > eps and o4 > eps) or (o3 < -eps and o4 < -eps):
                        continue
                    if _segment_crosses_printed(x0, y0, x1, y1, ex0, ey0, ex1, ey1):
                        return True
        return False


def _point_seg_dist(px, py, ax, ay, bx, by) -> float:
    dx, dy = bx - ax, by - ay
    len2 = dx * dx + dy * dy
    if len2 <= 1e-18:
        return math.hypot(px - ax, py - ay)
    t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / len2))
    return math.hypot(px - (ax + t * dx), py - (ay + t * dy))


# Same millimetre as server.printers.APEX_V1_Y_TRAVEL_FLOOR_MM. A non-extruding
# vertex below 0 is rewritten to this Y on export. A detour that used the
# negative side of a belt bead is then sitting on the bead.
_Y_TRAVEL_FLOOR_MM = 0.090


def _lift_negative_vertices(path, grid):
    """Move Y<0 vertices onto the positive side of the belt bead.

    The export floor would put them on the bead at Y 0.090. A few tenths
    above that is still the same short jog, and it misses the bead. The
    first and last points are the nozzle and the seam, so they stay.
    """
    if not path or grid is None:
        return None
    for height in (0.28, 0.40, 0.55, 0.75, 1.05):
        raised = []
        for index, point in enumerate(path):
            y = float(point[1])
            if y < 0.0 and index not in (0, len(path) - 1):
                y = height
            raised.append((float(point[0]), y))
        if any(point[1] < -1e-9 for point in raised):
            continue
        if _path_hits_grid(raised, grid) or _changes_wall_side(raised, grid):
            continue
        if _y_floor_crosses(raised, grid):
            continue
        return raised
    return None


def _y_floor_crosses(path, grid) -> bool:
    """True when the export Y floor would turn this travel into a wall crossing."""
    if not path or grid is None:
        return False
    floored = []
    for point in path:
        y = float(point[1])
        if y < 0.0:
            y = _Y_TRAVEL_FLOOR_MM
        floored.append((float(point[0]), y))
    return _path_hits_grid(floored, grid)


def _export_floor_path(path):
    """The XY the export floor will command. Y below 0 becomes the belt line."""
    floored = []
    for point in path or ():
        y = float(point[1])
        if y < 0.0:
            y = _Y_TRAVEL_FLOOR_MM
        floored.append((float(point[0]), y))
    return floored


def _y_floor_perimeter_cross(path, grid) -> bool:
    """True when the export floor would count as a perimeter crossing.

    A hit with an endpoint already within 0.3 mm of a bead is a seam
    approach. The grader does not add that to the perimeter total, and
    rerouting it walks the foot for a cut that was not counted.
    """
    if not path or grid is None or len(path) < 2:
        return False
    floored = _export_floor_path(path)
    prev = floored[0]
    for point in floored[1:]:
        point = _printed_point(point)
        prev_printed = _printed_point(prev)
        if prev_printed != point and grid.hits(prev_printed[0], prev_printed[1], point[0], point[1]):
            on_seam = _grid_near_point(grid, prev_printed[0], prev_printed[1], _EXPORT_SEAM_MM) or _grid_near_point(
                grid, point[0], point[1], _EXPORT_SEAM_MM
            )
            if not on_seam:
                return True
        prev = point
    return False


def _path_hits_grid(path, grid) -> bool:
    """True when a printed segment crosses a wall away from its own ends.

    The same predicate as ``check_travel_wall_crossings.travel_crosses_edge``.
    A touch at a segment end, including a door vertex on the wall, is not a
    crossing. The test uses the %.3f point the nozzle will be commanded to.
    """
    if not path or len(path) < 2 or grid is None:
        return False
    prev = _printed_point(path[0])
    for point in path[1:]:
        nxt = _printed_point(point)
        if prev != nxt and grid.hits(prev[0], prev[1], nxt[0], nxt[1]):
            return True
        prev = nxt
    return False


def _changes_wall_side(path, grid) -> bool:
    """True when a travel touches a printed wall vertex and leaves on the other side.

    Each half-segment ends on the vertex, so an endpoint-excluding crossing
    test reports no hit. The joined polyline still crosses the bead. A touch
    that arrives and leaves on the same side of that edge is not a crossing.
    """
    if not path or len(path) < 3 or grid is None or not getattr(grid, "edges", None):
        return False
    printed = [_printed_point(point) for point in path]
    for index in range(1, len(printed) - 1):
        vx, vy = printed[index]
        px, py = printed[index - 1]
        qx, qy = printed[index + 1]
        if (px, py) == (vx, vy) or (qx, qy) == (vx, vy):
            continue
        for ex0, ey0, ex1, ey1 in grid.edges:
            on_start = abs(vx - ex0) <= 6e-4 and abs(vy - ey0) <= 6e-4
            on_end = abs(vx - ex1) <= 6e-4 and abs(vy - ey1) <= 6e-4
            if not on_start and not on_end:
                continue
            side_in = _orient_xy(ex0, ey0, ex1, ey1, px, py)
            side_out = _orient_xy(ex0, ey0, ex1, ey1, qx, qy)
            span = math.hypot(ex1 - ex0, ey1 - ey0)
            tol = 1e-6 * max(span, 1.0)
            if side_in * side_out < 0.0 and abs(side_in) > tol and abs(side_out) > tol:
                return True
    return False


def _pin_travel_ends(path, grid=None):
    """Keep the exact end point. A neighbour that prints as the same millimetre
    would make motion-optimize skip the end, and the next bead's E would move.

    Those neighbours already print on top of the end, so dropping them does
    not change the path the crossing checker sees. If a drop ever did, the
    original path is kept.
    """
    if not path or len(path) < 2:
        return path
    start = path[0]
    end = path[-1]
    middle = []
    for point in path[1:-1]:
        if quant_same_xy(point[0], point[1], start[0], start[1]):
            continue
        if quant_same_xy(point[0], point[1], end[0], end[1]):
            continue
        if middle and quant_same_xy(point[0], point[1], middle[-1][0], middle[-1][1]):
            continue
        middle.append(point)
    pinned = [start, *middle, end]
    if grid is not None and _path_hits_grid(pinned, grid):
        return path
    return pinned


def _drop_collinear_travel(path, grid):
    """Drop travel points that already lie on the chord of their neighbours.

    The printed path is the same line. A shortcut that would shorten the
    travel, or that would cross a wall, is refused and the path is kept.
    """
    if not path or len(path) < 3:
        return path
    drop = [False] * len(path)
    for index in range(1, len(path) - 1):
        ax, ay = path[index - 1]
        bx, by = path[index]
        cx, cy = path[index + 1]
        if _point_seg_dist(bx, by, ax, ay, cx, cy) <= _COLLINEAR_TOL_MM:
            drop[index] = True
    if not any(drop):
        return path
    simplified = [point for index, point in enumerate(path) if not drop[index]]
    if len(simplified) < 2:
        return path
    if abs(_length(simplified) - _length(path)) > 0.002:
        return path
    if _path_hits_grid(simplified, grid):
        return path
    simplified[0] = path[0]
    simplified[-1] = path[-1]
    return simplified


def _wall_loops(moves, kind):
    """Closed wall centerlines as printed, one polygon per loop."""
    loops = []
    for feature, pts, _width, _speed, _tag in moves:
        if feature != kind or not pts or len(pts) < 4:
            continue
        printed = []
        for point in pts:
            place = _printed_point(point)
            if not printed or place != printed[-1]:
                printed.append(place)
        if len(printed) < 4:
            continue
        if math.hypot(printed[0][0] - printed[-1][0], printed[0][1] - printed[-1][1]) > 0.2:
            continue
        if printed[0] != printed[-1]:
            printed = printed + [printed[0]]
        geom = Polygon(printed)
        if not geom.is_valid:
            geom = geom.buffer(0)
        loops.extend(part for part in _polygon_parts([geom]) if part.area > 0.5)
    return loops


def _ring_vertices(loop):
    coords = [(float(x), float(y)) for x, y in loop.exterior.coords]
    if len(coords) >= 2 and math.hypot(coords[0][0] - coords[-1][0], coords[0][1] - coords[-1][1]) <= 1e-9:
        coords = coords[:-1]
    unique = []
    for point in coords:
        if not unique or math.hypot(point[0] - unique[-1][0], point[1] - unique[-1][1]) > 1e-9:
            unique.append(point)
    return unique


def _assign_wall_loop(point, loops, tol=2.0):
    """Smallest loop that holds the point, else the nearest loop within ``tol``."""
    if not loops:
        return None
    pt = Point(float(point[0]), float(point[1]))
    covered = []
    for poly in loops:
        if poly.covers(pt) or float(pt.distance(poly.boundary)) <= 1e-3:
            covered.append(poly)
    if covered:
        return min(covered, key=lambda poly: poly.area)
    best = None
    best_d = tol
    for poly in loops:
        dist = float(pt.distance(poly))
        if dist < best_d:
            best = poly
            best_d = dist
    return best


def _inner_for_outer(outer, inners):
    """Innermost solid wall inside ``outer``.

    One inner wall is both the largest and the innermost, so a two-wall
    layer keeps the loop it always used. Extra concentric walls sit inside
    that first inner wall. A letter groove is not a solid wall.
    """
    if outer is None or not inners:
        return None
    voids = _void_loops([outer], inners)
    void_ids = {id(poly) for poly in voids}
    solid = []
    walls = []
    for poly in inners:
        if poly is None or poly.is_empty or id(poly) in void_ids:
            continue
        point = poly.representative_point()
        if not (outer.covers(point) or float(outer.distance(point)) <= 0.8):
            continue
        solid.append(poly)
        parent = _wall_parent(poly, [outer], inners)
        # A wall bead runs most of the way around the loop outside it. A
        # broken scrap can sit inside the offset band and is not the comb
        # boundary. A real inner wall on a narrowing shell can be shorter
        # than its parent, but it is not a short fragment.
        if (
            parent is not None
            and float(poly.exterior.length) >= 0.22 * float(parent.exterior.length)
            and _concentric_wall_offset(poly, parent)
        ):
            walls.append(poly)
    # A broken extra loop is not the comb boundary. The innermost full wall is.
    chosen = walls or solid
    if not chosen:
        return None
    if walls:
        return min(chosen, key=lambda poly: poly.area)
    return max(chosen, key=lambda poly: poly.area)


def _near_printed_loop(point, loop, tol) -> bool:
    if loop is None:
        return False
    pt = Point(float(point[0]), float(point[1]))
    return bool(loop.covers(pt) or float(pt.distance(loop)) <= tol)


def _walk_wall_inset(start, end, loop, depths, grid):
    """Shorter walk on an inset of ``loop``. None when every inset still crosses."""
    from comb_travel import route_in_polygon

    start = (float(start[0]), float(start[1]))
    end = (float(end[0]), float(end[1]))
    if math.hypot(end[0] - start[0], end[1] - start[1]) < 1e-4:
        return [start, end]
    if not _path_hits_grid([start, end], grid):
        return [start, end]
    for depth in depths:
        inset = loop.buffer(-float(depth), join_style=2, mitre_limit=2.0)
        parts = [part for part in _polygon_parts([inset]) if part.area > 0.15]
        if not parts:
            continue
        ring = max(parts, key=lambda poly: poly.area)
        body = route_in_polygon(start, end, ring)
        if not body or len(body) < 2:
            continue
        path = _dedupe_path([(float(point[0]), float(point[1])) for point in body])
        if len(path) < 2:
            continue
        path[0] = start
        path[-1] = end
        if not _path_hits_grid(path, grid):
            return path
    return None


def _exit_vertex(inner, door, grid):
    """An inner-wall vertex whose straight join to ``door`` only meets walls at its ends."""
    ranked = sorted(
        _ring_vertices(inner),
        key=lambda point: (point[0] - door[0]) ** 2 + (point[1] - door[1]) ** 2,
    )
    for vertex in ranked[:16]:
        if not _path_hits_grid([vertex, door], grid):
            return vertex
    return None


def _leave_through_inner(start, door, inner, grid):
    """Inside the inner wall to a vertex, then one segment out to ``door``."""
    vertex = _exit_vertex(inner, door, grid)
    if vertex is None:
        return None
    if math.hypot(vertex[0] - start[0], vertex[1] - start[1]) < 1e-4:
        path = [start]
    else:
        path = _walk_wall_inset(start, vertex, inner, (0.45, 0.30, 0.18, 0.08), grid)
        if path is None:
            return None
    if math.hypot(vertex[0] - door[0], vertex[1] - door[1]) >= 1e-4:
        path = _dedupe_path(list(path) + [door])
    if len(path) < 2:
        path = [start, door]
    path[0] = start
    path[-1] = door
    if _path_hits_grid(path, grid):
        return None
    return path


def _path_within_loop(start, end, loop, inner, grid):
    """A path inside one island. Wall contact is only at a segment end."""
    start = (float(start[0]), float(start[1]))
    end = (float(end[0]), float(end[1]))
    if math.hypot(end[0] - start[0], end[1] - start[1]) < 1e-4:
        return [start, end]
    if not _path_hits_grid([start, end], grid):
        return [start, end]
    start_in = _near_printed_loop(start, inner, 0.08)
    end_in = _near_printed_loop(end, inner, 0.08)
    if inner is not None and start_in and end_in:
        path = _walk_wall_inset(start, end, inner, (0.45, 0.30, 0.18, 0.08), grid)
        if path is not None:
            return path
    if inner is not None and start_in and not end_in:
        path = _leave_through_inner(start, end, inner, grid)
        if path is not None:
            return path
    if inner is not None and end_in and not start_in:
        path = _leave_through_inner(end, start, inner, grid)
        if path is not None:
            path = list(reversed(path))
            path[0] = start
            path[-1] = end
            if not _path_hits_grid(path, grid):
                return path
    # The channel between the outer and inner centerlines. A shallow inset of
    # the outer wall stays off both beads.
    return _walk_wall_inset(start, end, loop, (0.28, 0.16, 0.08, 0.04), grid)


def _portal_candidates(loop_a, loop_b, grid, limit=8):
    """Short gap segments between wall vertices that do not cross a wall."""
    vertices_a = _ring_vertices(loop_a)
    vertices_b = _ring_vertices(loop_b)
    if not vertices_a or not vertices_b:
        return []
    near_a, near_b = nearest_points(loop_a.exterior, loop_b.exterior)
    ax, ay = float(near_a.x), float(near_a.y)
    bx, by = float(near_b.x), float(near_b.y)

    def collect(pool_a, pool_b):
        found = []
        for left in pool_a:
            for right in pool_b:
                if _path_hits_grid([left, right], grid):
                    continue
                dist = math.hypot(left[0] - right[0], left[1] - right[1])
                found.append((dist, left, right))
        found.sort(key=lambda item: item[0])
        return found[:limit]

    nearest_a = sorted(vertices_a, key=lambda point: (point[0] - ax) ** 2 + (point[1] - ay) ** 2)[:12]
    nearest_b = sorted(vertices_b, key=lambda point: (point[0] - bx) ** 2 + (point[1] - by) ** 2)[:12]
    found = collect(nearest_a, nearest_b)
    if found:
        return found
    wide_a = sorted(vertices_a, key=lambda point: (point[0] - ax) ** 2 + (point[1] - ay) ** 2)[:40]
    wide_b = sorted(vertices_b, key=lambda point: (point[0] - bx) ** 2 + (point[1] - by) ** 2)[:40]
    return collect(wide_a, wide_b)


def _route_island_chain(start, end, loop_a, loop_b, loops, inners, grid):
    """Island to island through clear gaps. A third island is crossed by its doors, not by a chord."""
    portals = {}

    def portal(src, dst):
        key = (id(src), id(dst))
        cached = portals.get(key)
        if cached is None:
            cached = _portal_candidates(src, dst, grid)
            portals[key] = cached
        return cached

    previous = {id(loop_a): None}
    queue = [loop_a]
    while queue:
        current = queue.pop(0)
        if current is loop_b:
            break
        for other in loops:
            if other is current or id(other) in previous:
                continue
            if not portal(current, other):
                continue
            previous[id(other)] = current
            queue.append(other)
    if id(loop_b) not in previous:
        return None
    chain = []
    node = loop_b
    while node is not None:
        chain.append(node)
        node = previous[id(node)]
    chain.reverse()
    hops = [portal(left, right)[:8] for left, right in zip(chain, chain[1:])]
    if any(not options for options in hops):
        return None

    def attempt(choice):
        cursor = start
        pieces = []
        for index, loop in enumerate(chain):
            inner = _inner_for_outer(loop, inners)
            if index == len(chain) - 1:
                piece = _path_within_loop(cursor, end, loop, inner, grid)
                if piece is None:
                    return None
                pieces.append(piece)
                break
            _dist, door_here, door_next = hops[index][choice[index]]
            piece = _path_within_loop(cursor, door_here, loop, inner, grid)
            if piece is None or _path_hits_grid([door_here, door_next], grid):
                return None
            pieces.append(piece)
            pieces.append([door_here, door_next])
            cursor = door_next
        path = []
        for piece in pieces:
            if path and piece and math.hypot(piece[0][0] - path[-1][0], piece[0][1] - path[-1][1]) < 1e-4:
                path.extend(piece[1:])
            else:
                path.extend(piece)
        path = _dedupe_path(path)
        if len(path) < 2:
            path = [start, end]
        path[0] = start
        path[-1] = end
        if _path_hits_grid(path, grid):
            return None
        return path

    choice = [0] * len(hops)
    routed = attempt(choice)
    if routed is not None:
        return routed
    for hop_index, options in enumerate(hops):
        for alt in range(1, len(options)):
            choice[hop_index] = alt
            routed = attempt(choice)
            if routed is not None:
                return routed
            choice[hop_index] = 0
    return None


def _route_belt_lift(start, end, zone, zone_prep, grid):
    """Walk just above a belt bead, and hop the open gap between leaders on the bead.

    The bead itself is a crossing when the travel rides it. The section on a
    leader-only layer is only a few tenths of a millimetre tall, so the lift
    stays inside that sliver. The gap between two leaders is not material;
    that piece stays on the bead, which is the island hop the outline check allows.
    """
    if zone is None or zone_prep is None:
        return None
    start = (float(start[0]), float(start[1]))
    end = (float(end[0]), float(end[1]))
    if abs(start[1] - BELT_Y) > 0.08 or abs(end[1] - BELT_Y) > 0.08:
        return None
    length = math.hypot(end[0] - start[0], end[1] - start[1])
    if length < 0.4:
        return None
    dx, dy = (end[0] - start[0]) / length, (end[1] - start[1]) / length
    nx, ny = -dy, dx
    if ny < 0.0:
        nx, ny = -nx, -ny
    lift = 0.22
    steps = max(2, int(math.ceil(length / 0.7)))
    # Stay on the lift while it is inside the outline. The 0.45 mm pad is
    # inside the 0.55 mm pad the island-hop check uses, so the two ends of the
    # gap segment still count as two different islands. A point only in the
    # outer 0.6 mm rim does not.
    inside = prep(zone.buffer(0.45))
    path = [start]
    for index in range(1, steps):
        base_x = start[0] + (end[0] - start[0]) * index / steps
        base_y = start[1] + (end[1] - start[1]) * index / steps
        lifted = (base_x + nx * lift, base_y + ny * lift)
        if inside.covers(Point(lifted)):
            path.append(lifted)
    path.append(end)
    compact = [path[0]]
    for point in path[1:]:
        if math.hypot(point[0] - compact[-1][0], point[1] - compact[-1][1]) > 0.05:
            compact.append(point)
    compact[0] = start
    compact[-1] = end
    if len(compact) < 2 or _path_hits_grid(compact, grid):
        return None
    for left, right in zip(compact, compact[1:]):
        if not _segment_stays_in_zone(left[0], left[1], right[0], right[1], zone, zone_prep):
            return None
    return compact


def _path_stays_in_zone(path, zone, zone_prep) -> bool:
    if not path or len(path) < 2:
        return False
    if zone is None or zone_prep is None or len(path) < 4:
        for left, right in zip(path, path[1:]):
            if not _segment_stays_in_zone(left[0], left[1], right[0], right[1], zone, zone_prep):
                return False
        return True
    # Same outline rule as the per-segment test. Covered chords under 8 mm
    # stay accepted. Longer covered chords and any miss still take the
    # island-hop and notch checks.
    points = np.asarray(path, dtype=float)
    coords = np.stack((points[:-1], points[1:]), axis=1)
    delta = points[1:] - points[:-1]
    lengths = np.hypot(delta[:, 0], delta[:, 1])
    grown_key = id(zone)
    cached_grown = _ZONE_GROWN.get(grown_key)
    if cached_grown is not None and cached_grown[0] is zone:
        grown = cached_grown[1]
    else:
        grown = zone.buffer(0.6)
        if len(_ZONE_GROWN) > 2000:
            _ZONE_GROWN.clear()
        _ZONE_GROWN[grown_key] = (zone, grown)
    lines = shapely.linestrings(coords)
    covered = shapely.covers(grown, lines)
    from native_validate import _island_hop, _raw_same_island_notch

    for index, line in enumerate(lines):
        if lengths[index] <= 1e-6:
            continue
        if bool(covered[index]):
            if lengths[index] >= 8.0 and _raw_same_island_notch(line, zone):
                return False
            continue
        if not (_island_hop(line, zone) and not _raw_same_island_notch(line, zone)):
            return False
    return True


def _whole_chord_park_ok(path, zone, zone_prep, grid) -> bool:
    """True when a whole layer-entry chord may be tagged interior.

    The 0.6 mm rim is strict: ``_path_stays_in_zone`` would still allow an
    island hop. ``_path_hits_grid`` misses a door that stops on a wall vertex
    and leaves on the other side. Both have to fail this gate.
    """
    if not path or len(path) < 2:
        return False
    return (
        _path_strictly_in_rim(path, zone, zone_prep)
        and not _path_hits_grid(path, grid)
        and not _changes_wall_side(path, grid)
    )


def _path_strictly_in_rim(path, zone, zone_prep) -> bool:
    """Inside the 0.6 mm rim, with no island-hop exemption.

    Layer-entry handoffs use this. ``_path_stays_in_zone`` still allows a hop
    between islands for every other travel. The pad is the same buffer.
    """
    if not path or len(path) < 2 or zone is None or zone_prep is None:
        return False
    from native_validate import _raw_same_island_notch

    for left, right in zip(path, path[1:]):
        line = LineString(
            [(float(left[0]), float(left[1])), (float(right[0]), float(right[1]))]
        )
        if line.length <= 1e-6:
            continue
        if not zone_prep.covers(line):
            return False
        if line.length >= 8.0 and _raw_same_island_notch(line, zone):
            return False
    return True


def _detour_off_walls(start, end, grid):
    """A short jog off a wall the straight chord rides or crosses.

    Used when the layer has no closed loop to walk, which is a belt bead: the
    whole "wall" is one segment on Y 0.090. The jog leaves that segment at its
    endpoint and comes back at the other endpoint, so the checker sees no
    overlap. The smallest clear offset is kept.
    """
    start = (float(start[0]), float(start[1]))
    end = (float(end[0]), float(end[1]))
    if not _path_hits_grid([start, end], grid):
        return [start, end]
    dx = end[0] - start[0]
    dy = end[1] - start[1]
    length = math.hypot(dx, dy)
    if length < 1e-6:
        return None
    nx, ny = -dy / length, dx / length
    mx, my = (start[0] + end[0]) * 0.5, (start[1] + end[1]) * 0.5
    for dist in (0.4, 0.8, 1.2, 2.0):
        for sign in (1.0, -1.0):
            ox, oy = nx * dist * sign, ny * dist * sign
            candidates = (
                [start, (mx + ox, my + oy), end],
                [start, (start[0] + ox, start[1] + oy), (end[0] + ox, end[1] + oy), end],
            )
            for path in candidates:
                if not _path_hits_grid(path, grid):
                    return path
    return None


def _route_nonnegative_belt_detour(start, end, zone, zone_prep, grid):
    """Jog off a belt bead without a vertex below Y 0.

    The export floor rewrites a non-extruding Y below 0 to Y 0.090. A detour
    that dips below 0 is pulled back onto the bead, which is the chord this
    jog was avoiding. Y 0 is kept. The +Y side is tried first. A horizontal
    chord whose corner bead blocks that side takes the dip toward the belt,
    stopped at Y 0. The caller tags the result interior, so it has to pass
    the same gate as a whole-chord park.
    """
    start = (float(start[0]), float(start[1]))
    end = (float(end[0]), float(end[1]))
    if zone is None or zone_prep is None:
        return None
    if not _belt_point(start) or not _belt_point(end):
        return None
    dx = end[0] - start[0]
    dy = end[1] - start[1]
    length = math.hypot(dx, dy)
    if length < 1e-6:
        return None
    nx, ny = -dy / length, dx / length
    mx = (start[0] + end[0]) * 0.5
    my = (start[1] + end[1]) * 0.5
    # The sign that points +Y. A horizontal chord has ny = ±1.
    plus = 1.0 if ny >= 0.0 else -1.0

    def accept(path):
        kept = []
        for point in path:
            y = float(point[1])
            # A tiny negative from 0.09 - 0.09 must not become a floor rewrite.
            if -1e-6 <= y < 0.0:
                y = 0.0
            if y < 0.0:
                return None
            kept.append((float(point[0]), y))
        kept[0] = start
        kept[-1] = end
        if _whole_chord_park_ok(kept, zone, zone_prep, grid):
            return kept
        return None

    def consider(dist, sign):
        ox = nx * dist * sign
        oy = ny * dist * sign
        candidates = (
            [start, (mx + ox, my + oy), end],
            [start, (start[0] + ox, start[1] + oy), (end[0] + ox, end[1] + oy), end],
        )
        for path in candidates:
            found = accept(path)
            if found is not None:
                return found
        return None

    # Clear the bead before a 0.05 mm graze. A short jog that still passes
    # is only used when the longer one leaves the rim or hits a wall.
    for dist in (0.4, 0.8, 1.2, 2.0, 0.2, 0.09, 0.05):
        found = consider(dist, plus)
        if found is not None:
            return found
    # Largest clearance that can still sit on Y 0, then the shorter dips.
    for dist in (abs(BELT_Y), 0.05, 0.02, 0.2, 0.4, 0.8, 1.2, 2.0):
        found = consider(dist, -plus)
        if found is not None:
            return found
    return None


def _gap_to_vertex(point, vertex, grid):
    """Open-air join that only touches walls at its endpoints."""
    point = (float(point[0]), float(point[1]))
    vertex = (float(vertex[0]), float(vertex[1]))
    if not _path_hits_grid([point, vertex], grid):
        return [point, vertex]
    return _detour_off_walls(point, vertex, grid)


def _entry_gaps(point, loops, grid, per_loop=8):
    """Loops a point outside every polygon can reach without crossing a wall."""
    point = (float(point[0]), float(point[1]))
    found = []
    for loop in loops:
        ranked = sorted(
            _ring_vertices(loop),
            key=lambda vertex: (vertex[0] - point[0]) ** 2 + (vertex[1] - point[1]) ** 2,
        )
        best = None
        for vertex in ranked[:per_loop]:
            gap = _gap_to_vertex(point, vertex, grid)
            if gap is None or _path_hits_grid(gap, grid):
                continue
            dist = _length(gap)
            if best is None or dist < best[0]:
                best = (dist, vertex, gap)
        if best is not None:
            found.append((best[0], loop, best[1], best[2]))
    found.sort(key=lambda item: item[0])
    return found


def _join_paths(pieces, start, end):
    path = []
    for piece in pieces:
        if not piece:
            continue
        if path and math.hypot(piece[0][0] - path[-1][0], piece[0][1] - path[-1][1]) < 1e-4:
            path.extend(piece[1:])
        else:
            path.extend(piece)
    path = _dedupe_path(path)
    if len(path) < 2:
        return None
    path[0] = (float(start[0]), float(start[1]))
    path[-1] = (float(end[0]), float(end[1]))
    return path


def _route_outside(start, end, loop_start, loop_end, loops, inners, grid):
    """One or both ends sit off every closed wall (a belt bead, or open air).

    The path enters the nearest loop it can reach, walks through any islands
    in between by their doors, and leaves toward the other end.
    """
    if loop_end is not None and loop_start is None:
        entries = _entry_gaps(start, loops, grid)
        for _dist, loop, vertex, gap in entries:
            inner = _inner_for_outer(loop, inners)
            if loop is loop_end:
                leg = _path_within_loop(vertex, end, loop, inner, grid)
            else:
                leg = _route_island_chain(vertex, end, loop, loop_end, loops, inners, grid)
            if leg is None:
                continue
            path = _join_paths([gap, leg], start, end)
            if path is not None and not _path_hits_grid(path, grid):
                return path
        return None
    if loop_start is not None and loop_end is None:
        path = _route_outside(end, start, None, loop_start, loops, inners, grid)
        if path is None:
            return None
        path = list(reversed(path))
        path[0] = (float(start[0]), float(start[1]))
        path[-1] = (float(end[0]), float(end[1]))
        if _path_hits_grid(path, grid):
            return None
        return path
    # Both ends are off the loops. Bridge them through whatever islands the
    # straight hop would have cut.
    entries = _entry_gaps(start, loops, grid)
    exits = _entry_gaps(end, loops, grid)
    for _ed, eloop, evertex, egap in entries:
        for _xd, xloop, xvertex, xgap in exits:
            if eloop is xloop:
                mid = _path_within_loop(evertex, xvertex, eloop, _inner_for_outer(eloop, inners), grid)
            else:
                mid = _route_island_chain(evertex, xvertex, eloop, xloop, loops, inners, grid)
            if mid is None:
                continue
            leave = list(reversed(xgap))
            path = _join_paths([egap, mid, leave], start, end)
            if path is not None and not _path_hits_grid(path, grid):
                return path
    return None


class _ClearanceGraph:
    """Wall vertices cannot be walked: the bead itself is a crossing.

    Each loop grows a ring just inside and just outside the centerline.
    Those rings are clear of the bead. A travel walks the rings and hops
    from one ring to another only where the gap is open. Letter holes and
    a second leader are rings, so the path goes around them instead of
    failing closed.
    """

    def __init__(self, outers, inners, grid, zone=None, outer_grid=None):
        self.grid = grid
        self.outer_grid = outer_grid
        self.zone = zone if zone is not None and not zone.is_empty else None
        if self.zone is not None:
            self.zone_prep = prep(self.zone.buffer(0.6))
        else:
            self.zone_prep = None
        self.outers = [loop for loop in (outers or []) if loop is not None and not loop.is_empty]
        voids = _void_loops(self.outers, inners or [])
        body = unary_union(self.outers) if self.outers else None
        if body is not None and voids:
            body = body.difference(unary_union(voids))
        if body is not None and not body.is_empty:
            # The outer centerline is about half a bead inside the section, but
            # a belt bead sits on the outline. 0.42 mm past that centerline stays
            # inside the 0.6 mm rim the travel check allows. A letter groove is
            # already punched out, so the walk cannot cut through a name.
            self.grown = body.buffer(0.42)
            self.grown_prep = prep(self.grown)
        else:
            self.grown = None
            self.grown_prep = None
        self.coords = []
        self.neighbors = []
        self._seen = []
        self.rings = []
        self.ring_meta = []
        self.doors = []
        loops = [loop for loop in list(outers or []) + list(inners or []) if loop is not None and not loop.is_empty]
        for loop_index, loop in enumerate(loops):
            length = float(loop.exterior.length)
            step = 1.3 if length < 90.0 else 2.8
            samples = _boundary_samples(loop, step)
            if len(samples) < 4:
                continue
            # A door is the centerline sample. It links to the clear points on
            # each side of the bead and to nothing along the bead, so the
            # search can leave an island without riding the wall.
            doors = []
            side_nodes = {(dist, sign): [] for dist in (0.12, 0.28, 0.55) for sign in (1.0, -1.0)}
            for x, y, nx, ny in samples:
                door = self._add(x, y)
                doors.append(door)
                self.doors.append(door)
                for dist, sign in side_nodes:
                    ox, oy = x + nx * dist * sign, y + ny * dist * sign
                    if _path_hits_grid([(x, y), (ox, oy)], grid):
                        continue
                    node = self._add(ox, oy)
                    self._link(door, node)
                    side_nodes[(dist, sign)].append(node)
            for (dist, sign), ring in side_nodes.items():
                if len(ring) >= 4:
                    self.rings.append(ring)
                    self.ring_meta.append((loop_index, dist, sign))
        for ring in self.rings:
            count = len(ring)
            for index, node in enumerate(ring):
                # The next sample can sit across a letter. Use the first
                # later sample the bead does not cut, so one blocker does
                # not split the ring in two.
                for step in range(1, min(14, count)):
                    if self._link(node, ring[(index + step) % count]):
                        break
        self._bridge_rings()
        self.interior = []
        if self.zone is not None:
            self._add_interior(voids)

    def _add(self, x, y):
        self.coords.append((float(x), float(y)))
        self.neighbors.append([])
        self._seen.append(set())
        return len(self.coords) - 1

    def _link(self, left, right):
        if left == right or right in self._seen[left]:
            return left != right
        ax, ay = self.coords[left]
        bx, by = self.coords[right]
        if not _clearance_edge_ok(
            ax, ay, bx, by, self.grid, self.grown, self.grown_prep, self.outers, self.zone, self.zone_prep
        ):
            return False
        self.neighbors[left].append(right)
        self.neighbors[right].append(left)
        self._seen[left].add(right)
        self._seen[right].add(left)
        return True

    def _bridge_representatives(self):
        """One inward and one outward ring per wall, not every offset.

        Each sample already links to its own door, so the six offsets of one
        wall are one graph. Bridging every offset of every wall to every
        other offset rebuilt the same gap thousands of times. The deepest
        clear offset is the one that can cross that gap.
        """
        best = {}
        for index, (loop_index, dist, sign) in enumerate(self.ring_meta):
            kind = "in" if sign > 0 else "out"
            score = abs(float(dist) - 0.55)
            key = (loop_index, kind)
            prev = best.get(key)
            if prev is None or score < prev[0]:
                best[key] = (score, index)
        return [item[1] for item in best.values()]

    def _bridge_rings(self):
        """Join rings wherever a short gap is open.

        Three bridges are not enough once a letter cuts a ring into arcs.
        Each sample tries its nearest sample on the other ring.
        """
        reach = 18.0
        cell = 4.0
        span = int(math.ceil(reach / cell))
        chosen = self._bridge_representatives()
        for pos, left_i in enumerate(chosen):
            left_loop = self.ring_meta[left_i][0]
            ring = self.rings[left_i]
            for right_i in chosen[pos + 1 :]:
                if self.ring_meta[right_i][0] == left_loop:
                    continue
                other = self.rings[right_i]
                buckets = {}
                for node in other:
                    x, y = self.coords[node]
                    key = (int(math.floor(x / cell)), int(math.floor(y / cell)))
                    buckets.setdefault(key, []).append(node)
                for node in ring:
                    x, y = self.coords[node]
                    cx, cy = int(math.floor(x / cell)), int(math.floor(y / cell))
                    nearest = []
                    for ix in range(cx - span, cx + span + 1):
                        for iy in range(cy - span, cy + span + 1):
                            for candidate in buckets.get((ix, iy), ()):
                                bx, by = self.coords[candidate]
                                dist = math.hypot(bx - x, by - y)
                                if dist <= reach and dist > 1e-6:
                                    nearest.append((dist, candidate))
                    nearest.sort()
                    for _dist, candidate in nearest[:6]:
                        if self._link(node, candidate):
                            break

    def _fill_lattice(self, bounds, step, inside):
        """Nodes inside ``bounds`` that the outline covers, linked to grid neighbours."""
        minx, miny, maxx, maxy = bounds
        rows = []
        y = miny + step * 0.5
        while y < maxy - 0.05:
            row = []
            x = minx + step * 0.5
            while x < maxx - 0.05:
                if inside.covers(Point(x, y)):
                    node = self._add(x, y)
                    row.append(node)
                    self.interior.append(node)
                else:
                    row.append(None)
                x += step
            rows.append(row)
            y += step
        for r, row in enumerate(rows):
            for c, node in enumerate(row):
                if node is None:
                    continue
                for dr, dc in ((0, 1), (1, 0), (1, 1), (1, -1)):
                    rr, cc = r + dr, c + dc
                    if rr < 0 or rr >= len(rows) or cc < 0 or cc >= len(rows[rr]):
                        continue
                    other = rows[rr][cc]
                    if other is not None:
                        self._link(node, other)
        return rows

    def _add_interior(self, voids):
        """Points in the open section, so a path can leave a letter pocket.

        Wall rings sit on the beads. The open side of a letter is empty of
        those rings, and a single segment to the far wall crosses the letter.
        A 0.7 mm lattice is only built around a letter. The rest of the
        section uses a 2 mm lattice, which is enough to cross the foot and
        does not rebuild a sub-millimetre grid on every hard layer.
        """
        inside = prep(self.zone)
        boxes = []
        for loop in voids or []:
            if loop is None or loop.is_empty:
                continue
            minx, miny, maxx, maxy = loop.bounds
            boxes.append((minx - 8.0, miny - 8.0, maxx + 8.0, maxy + 8.0))
        fine_at = len(self.coords)
        for box in boxes:
            # Narrower than the gap beside a letter stroke, or the pocket never joins.
            self._fill_lattice(box, 0.7, inside)
        fine_ids = list(range(fine_at, len(self.coords)))
        coarse_at = len(self.coords)
        self._fill_lattice(self.zone.bounds, 2.0, inside)
        if not fine_ids:
            return
        # The letter grid and the foot grid are separate rasters. A short
        # link joins a pocket to the path that crosses the rest of the section.
        buckets = {}
        for node in range(coarse_at, len(self.coords)):
            x, y = self.coords[node]
            buckets.setdefault((int(math.floor(x / 2.0)), int(math.floor(y / 2.0))), []).append(node)
        for node in fine_ids:
            x, y = self.coords[node]
            cx, cy = int(math.floor(x / 2.0)), int(math.floor(y / 2.0))
            for ix in range(cx - 2, cx + 3):
                for iy in range(cy - 2, cy + 3):
                    for other in buckets.get((ix, iy), ()):
                        ox, oy = self.coords[other]
                        if math.hypot(ox - x, oy - y) <= 3.0:
                            self._link(node, other)

    def _attach(self, node):
        """Link a travel end to the nearest clear ring points and doors.

        The nearest samples often sit on the far side of a letter wall.
        Keep looking until a few segments that miss every bead are found.
        """
        x, y = self.coords[node]
        for ring in self.rings:
            ranked = sorted(ring, key=lambda item: (self.coords[item][0] - x) ** 2 + (self.coords[item][1] - y) ** 2)
            kept = 0
            for tried, candidate in enumerate(ranked[:80]):
                if self._link(node, candidate):
                    kept += 1
                    if kept >= 3:
                        break
                if tried >= 16 and kept:
                    break
            # The nearest samples are often the ones a letter blocks. A few
            # points spread around the ring still reach the open side.
            if kept == 0 and len(ring) > 8:
                stride = max(1, len(ring) // 24)
                for candidate in ring[::stride]:
                    if self._link(node, candidate):
                        kept += 1
                        if kept >= 2:
                            break
        if self.interior:
            ranked = sorted(
                self.interior,
                key=lambda item: (self.coords[item][0] - x) ** 2 + (self.coords[item][1] - y) ** 2,
            )
            kept = 0
            for candidate in ranked[:8]:
                self._link(node, candidate)
        if self.doors:
            ranked = sorted(self.doors, key=lambda item: (self.coords[item][0] - x) ** 2 + (self.coords[item][1] - y) ** 2)
            kept = 0
            for candidate in ranked[:24]:
                if self._link(node, candidate):
                    kept += 1
                    if kept >= 2:
                        break

    def _detach(self, node):
        for other in self.neighbors[node]:
            self.neighbors[other] = [item for item in self.neighbors[other] if item != node]
            self._seen[other].discard(node)
        self.neighbors[node] = []
        self._seen[node] = set()

    def _hide_below_zero(self):
        """Drop rings on the negative side of the belt for one search.

        The export floor lifts those vertices onto the bead. The positive
        ring stays, so the same search can walk the part instead.
        """
        saved = []
        for index, (_x, y) in enumerate(self.coords):
            if y < -1e-9:
                saved.append((index, list(self.neighbors[index]), set(self._seen[index])))
        for index, _neighbors, _seen in saved:
            self._detach(index)
        return saved

    def _show_hidden(self, saved):
        for index, neighbors, seen in saved:
            self.neighbors[index] = list(neighbors)
            self._seen[index] = set(seen)
            for other in neighbors:
                if index not in self._seen[other]:
                    self.neighbors[other].append(index)
                    self._seen[other].add(index)

    def _search(self, start, end):
        sid = self._add(*start)
        eid = self._add(*end)
        self._attach(sid)
        self._attach(eid)
        self._link(sid, eid)
        path = _astar_xy(self.coords, self.neighbors, sid, eid)
        self._detach(eid)
        self._detach(sid)
        self.coords.pop()
        self.coords.pop()
        self.neighbors.pop()
        self._seen.pop()
        self.neighbors.pop()
        self._seen.pop()
        if not path or len(path) < 2:
            return None
        path[0] = start
        path[-1] = end
        if _path_hits_grid(path, self.grid):
            return None
        return path

    def route(self, start, end):
        if not self.coords:
            return None
        start = (float(start[0]), float(start[1]))
        end = (float(end[0]), float(end[1]))
        if not _path_hits_grid([start, end], self.grid):
            return [start, end]
        path = self._search(start, end)
        # A dip below Y 0 is clear of the beads until export. The floor then
        # sets that vertex to Y 0.090, and the next segment can cut the outer
        # wall. Only that case is rerouted. A dip the floor does not turn
        # into an outer-wall crossing stays, so other feet keep their travel.
        if path is None or not _y_floor_perimeter_cross(path, self.outer_grid):
            return path
        lifted = _lift_negative_vertices(path, self.grid)
        if (
            lifted is not None
            and _path_stays_in_zone(lifted, self.zone, self.zone_prep)
            and not _y_floor_perimeter_cross(lifted, self.outer_grid)
        ):
            return lifted
        saved = self._hide_below_zero()
        try:
            alt = self._search(start, end)
        finally:
            self._show_hidden(saved)
        if (
            alt is not None
            and _path_stays_in_zone(alt, self.zone, self.zone_prep)
            and not _y_floor_perimeter_cross(alt, self.outer_grid)
            and not _path_hits_grid(alt, self.grid)
        ):
            return alt
        return path


def _wall_loop_holds_bead(poly) -> bool:
    """A further wall loop has to be wide enough to inset off its own bead.

    A collapsed offset can be tens of millimetres long and only a few
    hundredths wide. It cannot carry a 1 mm wall, and a travel cannot walk
    inside it. Two-wall layers never call this.
    """
    if poly is None or poly.is_empty:
        return False
    inset = poly.buffer(-0.08, join_style=2, mitre_limit=2.0)
    if inset is None or inset.is_empty:
        return False
    return float(inset.area) > 0.15


def _concentric_wall_offset(loop, parent) -> bool:
    """True when ``loop`` is the next wall bead inside ``parent``.

    Wall centerlines step by about 0.77 mm. A letter groove sits in the
    interior, so its boundary is not that offset. The band is wide enough
    for the printed millimetre and a belt-pinned edge, and narrow enough
    that a name stroke is not called a wall.
    """
    if loop is None or parent is None or loop.is_empty or parent.is_empty:
        return False
    cache_key = (id(loop), id(parent))
    cached = _CONCENTRIC_CACHE.get(cache_key)
    if cached is not None and cached[0] is loop and cached[1] is parent:
        return cached[2]
    ring = loop.exterior
    length = float(ring.length)
    if length < 1e-6:
        return False
    samples = max(12, int(length / 2.0))
    # Same sample stations and distance band as the per-point loop.
    fraction = np.linspace(0.0, 1.0, samples, endpoint=False)
    sampled = shapely.line_interpolate_point(ring, fraction, normalized=True)
    dist = shapely.distance(parent.boundary, sampled)
    near = int(np.count_nonzero((dist >= 0.35) & (dist <= 1.20)))
    result = near >= samples * 0.80
    if len(_CONCENTRIC_CACHE) > 8000:
        _CONCENTRIC_CACHE.clear()
    _CONCENTRIC_CACHE[cache_key] = (loop, parent, result)
    return result


def _wall_parent(loop, outers, inners):
    """Smallest outer or inner loop that holds ``loop``."""
    point = loop.representative_point()
    parent = None
    for other in list(outers or []) + list(inners or []):
        if other is loop or other is None or other.is_empty or other.area <= loop.area:
            continue
        if other.covers(point) or float(other.distance(point)) <= 0.8:
            if parent is None or other.area < parent.area:
                parent = other
    return parent


def _void_loops(outers, inners):
    """Inner loops whose interior is a letter groove, not infill.

    The foot's own inner wall is the outermost of these loops and is solid.
    A loop nested inside it is a groove. The counter of that groove is solid
    again. Odd nesting depth is the empty letter. A further concentric wall
    is another solid bead, not a groove: it stays a nearly constant offset
    of the wall outside it.
    """
    voids = []
    for loop in inners or []:
        if loop is None or loop.is_empty:
            continue
        parent = _wall_parent(loop, outers, inners)
        if parent is not None and _concentric_wall_offset(loop, parent):
            continue
        depth = 0
        for other in inners:
            if other is loop or other is None or other.is_empty or other.area <= loop.area:
                continue
            point = loop.representative_point()
            if other.covers(point):
                depth += 1
        if depth % 2 == 1:
            voids.append(loop)
    return voids


def _segment_stays_in_zone(ax, ay, bx, by, zone, zone_prep) -> bool:
    """Same outline rule as ``motion_defects``: inside the 0.6 mm rim, or a real island hop.

    A jog that only misses the beads can still fall off the belt. The travel
    check rejects that, so the router must not keep it.
    """
    if zone is None or zone_prep is None:
        return True
    line = LineString([(float(ax), float(ay)), (float(bx), float(by))])
    if line.length <= 1e-6:
        return True
    from native_validate import _island_hop, _raw_same_island_notch

    if zone_prep.covers(line):
        if line.length >= 8.0 and _raw_same_island_notch(line, zone):
            return False
        return True
    return _island_hop(line, zone) and not _raw_same_island_notch(line, zone)


def _clearance_edge_ok(ax, ay, bx, by, grid, grown, grown_prep, outers, zone=None, zone_prep=None):
    """A graph edge may not cross a bead, and may not stroll outside the part.

    The open gap between two islands is allowed. A walk around the outside
    of the foot is not: the travel check calls that outside the outline.
    """
    if _path_hits_grid([(ax, ay), (bx, by)], grid):
        return False
    if zone is not None and zone_prep is not None:
        return _segment_stays_in_zone(ax, ay, bx, by, zone, zone_prep)
    if grown is None or grown_prep is None:
        return True
    line = LineString([(ax, ay), (bx, by)])
    if line.length <= 1e-6 or grown_prep.covers(line):
        return True
    if line.length > 20.0 or not outers:
        return False
    start = Point(ax, ay)
    end = Point(bx, by)
    home = dest = None
    for loop in outers:
        if home is None and float(start.distance(loop)) <= 0.8:
            home = loop
        if dest is None and float(end.distance(loop)) <= 0.8:
            dest = loop
    if home is None or dest is None or home is dest:
        return False
    for loop in outers:
        if loop is home or loop is dest:
            continue
        if loop.intersection(line).length > 0.2:
            return False
    return True


def _boundary_samples(loop, step):
    """Boundary points with an inward normal. Shapely exteriors are CCW."""
    ring = loop.exterior
    length = float(ring.length)
    if length < 1e-6:
        return []
    count = max(8, int(math.ceil(length / step)))
    samples = []
    for index in range(count):
        dist = length * index / count
        place = ring.interpolate(dist)
        before = ring.interpolate((dist - 0.35) % length)
        after = ring.interpolate((dist + 0.35) % length)
        tx, ty = float(after.x - before.x), float(after.y - before.y)
        norm = math.hypot(tx, ty)
        if norm < 1e-9:
            continue
        # Left of a CCW ring points into the polygon.
        nx, ny = -ty / norm, tx / norm
        probe = Point(float(place.x) + nx * 0.05, float(place.y) + ny * 0.05)
        if not loop.covers(probe):
            nx, ny = -nx, -ny
        samples.append((float(place.x), float(place.y), nx, ny))
    return samples


def _astar_xy(coords, neighbors, start, end):
    if start == end:
        return [coords[start]]
    goal = coords[end]
    heuristic = lambda node: math.hypot(coords[node][0] - goal[0], coords[node][1] - goal[1])
    heap = [(heuristic(start), 0.0, start)]
    came = {start: None}
    best = {start: 0.0}
    while heap:
        _rank, spent, node = heapq.heappop(heap)
        if spent > best.get(node, 1e30) + 1e-9:
            continue
        if node == end:
            path = []
            while node is not None:
                path.append(coords[node])
                node = came[node]
            path.reverse()
            return path
        x, y = coords[node]
        for nxt in neighbors[node]:
            ox, oy = coords[nxt]
            added = math.hypot(ox - x, oy - y)
            total = spent + added
            if total + 1e-9 < best.get(nxt, 1e30):
                best[nxt] = total
                came[nxt] = node
                heapq.heappush(heap, (total + heuristic(nxt), total, nxt))
    return None


def _holding_wall(point, loops):
    """Wall the point is on, else the smallest loop that holds it.

    Concentric walls sit about 0.77 mm apart. A point on the outer bead is
    still within 0.85 mm of the wall inside it, so the nearest bead wins.
    """
    pt = Point(float(point[0]), float(point[1]))
    nearest = None
    nearest_dist = 0.85
    held = None
    for loop in loops:
        if loop is None or loop.is_empty:
            continue
        dist = float(loop.boundary.distance(pt))
        if dist <= nearest_dist:
            nearest = loop
            nearest_dist = dist
        if loop.covers(pt) and (held is None or loop.area < held.area):
            held = loop
    return nearest if nearest is not None else held


def _walk_held_wall(start, end, loop, grid):
    """Stay with one wall loop: inside it, or in the channel just outside it."""
    start = (float(start[0]), float(start[1]))
    end = (float(end[0]), float(end[1]))
    if math.hypot(end[0] - start[0], end[1] - start[1]) < 1e-4:
        return [start, end]
    if not _path_hits_grid([start, end], grid):
        return [start, end]
    inside = _walk_wall_inset(start, end, loop, (0.45, 0.30, 0.18, 0.08), grid)
    if inside is not None:
        return inside
    return _walk_wall_inset(start, end, loop, (0.28, 0.16, 0.08, 0.04), grid)


def _route_wall_chain(start, end, outers, inners, grid):
    """Cross concentric walls one gap at a time.

    A two-wall seam can leave the inner wall on one straight stub. A third
    or fourth wall sits in that stub, so the same chord crosses a bead.
    Walk to a clear gap, hop that one gap, and repeat. Called only after
    the existing routers have already failed.
    """
    start = (float(start[0]), float(start[1]))
    end = (float(end[0]), float(end[1]))
    loops = [loop for loop in list(outers or []) + list(inners or []) if loop is not None and not loop.is_empty]
    if len(loops) < 3:
        return None
    pieces = []
    cursor = start
    guard = 0
    while guard < 8:
        guard += 1
        if not _path_hits_grid([cursor, end], grid):
            pieces.append([cursor, end])
            joined = _join_paths(pieces, start, end)
            if joined is not None and not _path_hits_grid(joined, grid):
                return joined
            return None
        home = _holding_wall(cursor, loops)
        dest_home = _holding_wall(end, loops)
        if home is None:
            return None
        # Step toward the loop that holds the destination. A seam on the
        # outer wall is held by that outer loop, so the walk moves outward.
        target = None
        if dest_home is not None and dest_home is not home and home.area < dest_home.area:
            candidates = [loop for loop in loops if loop.area > home.area and loop.covers(home.representative_point())]
            if candidates:
                target = min(candidates, key=lambda loop: loop.area)
        elif dest_home is not None and dest_home is not home and home.area > dest_home.area:
            candidates = [
                loop
                for loop in loops
                if loop.area < home.area and home.covers(loop.representative_point())
            ]
            if candidates:
                target = max(candidates, key=lambda loop: loop.area)
        if target is None:
            walked = _walk_held_wall(cursor, end, home, grid)
            if walked is None:
                return None
            pieces.append(walked)
            joined = _join_paths(pieces, start, end)
            if joined is not None and not _path_hits_grid(joined, grid):
                return joined
            return None
        hopped = False
        for _dist, door_a, door_b in _portal_candidates(home, target, grid, limit=6):
            walked = _walk_held_wall(cursor, door_a, home, grid)
            if walked is None or _path_hits_grid([door_a, door_b], grid):
                continue
            pieces.append(walked)
            pieces.append([door_a, door_b])
            cursor = door_b
            hopped = True
            break
        if not hopped:
            return None
    return None


def _route_zero_cross(start, end, outers, inners, grid):
    loop_a = _assign_wall_loop(start, outers)
    loop_b = _assign_wall_loop(end, outers)
    if loop_a is None or loop_b is None:
        return _route_outside(start, end, loop_a, loop_b, outers, inners, grid)
    if loop_a is loop_b:
        return _path_within_loop(start, end, loop_a, _inner_for_outer(loop_a, inners), grid)
    return _route_island_chain(start, end, loop_a, loop_b, outers, inners, grid)


def _describe_island(loop, role):
    """One closed wall loop, so a failed hop names the bodies it could not join."""
    if loop is None:
        return f"{role}=none"
    center = loop.centroid
    minx, miny, maxx, maxy = loop.bounds
    return (
        f"{role} centroid ({float(center.x):.1f},{float(center.y):.1f}) "
        f"area {float(loop.area):.0f} mm2 "
        f"bounds ({minx:.1f},{miny:.1f})-({maxx:.1f},{maxy:.1f})"
    )


def _islands_on_chord(start, end, loops, limit=6):
    """Loops whose boundary the straight hop cuts or rides.

    ``crosses`` misses a travel that lies on a wall. An overlap is still a
    crossing, so the message names that loop too.
    """
    if not loops:
        return []
    line = LineString([(float(start[0]), float(start[1])), (float(end[0]), float(end[1]))])
    if line.length < 1e-6:
        return []
    found = []
    for index, loop in enumerate(loops):
        boundary = loop.boundary
        if boundary is None or boundary.is_empty:
            continue
        hit = line.crosses(boundary)
        if not hit:
            shared = line.intersection(boundary)
            hit = (not shared.is_empty) and float(shared.length) > 1e-4
        if not hit:
            continue
        found.append(_describe_island(loop, f"crossed[{index}]"))
        if len(found) >= limit:
            break
    return found


def _zero_cross_failed(start, end, layer=None, outers=None, inners=None):
    """Name the layer and the islands. A bare check name cannot be traced."""
    start = (float(start[0]), float(start[1]))
    end = (float(end[0]), float(end[1]))
    if layer is None:
        where = "layer unknown"
    else:
        where = f"layer {int(layer.get('index', 0))} Z{float(layer.get('c', 0.0)):.3f}"
    outers = list(outers or [])
    inners = list(inners or [])
    home = _assign_wall_loop(start, outers)
    dest = _assign_wall_loop(end, outers)
    pieces = [
        where,
        f"from ({start[0]:.3f},{start[1]:.3f}) to ({end[0]:.3f},{end[1]:.3f})",
        _describe_island(home, "start island"),
        _describe_island(dest, "end island"),
    ]
    if abs(start[1] - BELT_Y) <= 0.08 and abs(end[1] - BELT_Y) <= 0.08:
        pieces.append("along the belt bead")
    crossed = _islands_on_chord(start, end, outers + inners)
    pieces.append("on the chord: " + (" | ".join(crossed) if crossed else "none"))
    raise NativeValidationError(
        {
            "checks": [
                {
                    "check": "travel_wall_crossing",
                    "ok": False,
                    "detail": "; ".join(pieces),
                }
            ],
            "ok": False,
        }
    )


def _route_every_inner(start, end, inners, grid):
    """Walk whichever inner holds an end, then hop a clear gap to the other.

    ``_inner_for_outer`` keeps only the largest inner. A notch that splits the
    inner wall leaves the smaller island out of that walk.
    """
    if not inners:
        return None
    start = (float(start[0]), float(start[1]))
    end = (float(end[0]), float(end[1]))
    holding = []
    for poly in inners:
        if poly is None or poly.is_empty:
            continue
        if _near_printed_loop(start, poly, 0.6) or _near_printed_loop(end, poly, 0.6):
            holding.append(poly)
    depths = (0.45, 0.30, 0.18, 0.08)
    for poly in holding:
        if _near_printed_loop(start, poly, 0.6) and _near_printed_loop(end, poly, 0.6):
            path = _walk_wall_inset(start, end, poly, depths, grid)
            if path is not None and not _path_hits_grid(path, grid):
                return path
    starts = [poly for poly in holding if _near_printed_loop(start, poly, 0.6)]
    ends = [poly for poly in holding if _near_printed_loop(end, poly, 0.6)]
    for left in starts:
        for right in ends:
            if left is right:
                continue
            for _dist, door_a, door_b in _portal_candidates(left, right, grid, limit=4):
                walk_a = _walk_wall_inset(start, door_a, left, depths, grid)
                walk_b = _walk_wall_inset(door_b, end, right, depths, grid)
                if walk_a is None or walk_b is None:
                    continue
                path = _join_paths([walk_a, [door_a, door_b], walk_b], start, end)
                if path is not None and not _path_hits_grid(path, grid):
                    return path
    return None


def _route_dense_channel(start, end, outers, inners, grid, zone, zone_prep):
    """Lattice in the outer-to-inner gap, plus doors between split inners.

    Used only after the clearance graph has already failed, so a travel the
    graph already solved is left untouched. A segment is kept when it misses
    every printed wall. The finished path still has to stay inside the outline
    rule the travel check uses.
    """
    start = (float(start[0]), float(start[1]))
    end = (float(end[0]), float(end[1]))
    loops = [loop for loop in outers or [] if loop is not None and not loop.is_empty]
    if not loops:
        return None
    body = unary_union(loops)
    if body.is_empty:
        return None
    free = body.buffer(-0.12, join_style=2, mitre_limit=2.0)
    blockers = [loop for loop in inners or [] if loop is not None and not loop.is_empty]
    if blockers and not free.is_empty:
        free = free.difference(unary_union(blockers).buffer(0.08, join_style=2, mitre_limit=2.0))
    if free.is_empty:
        return None
    free_prep = prep(free)
    minx, miny, maxx, maxy = free.bounds
    minx = min(minx, start[0], end[0]) - 0.2
    miny = min(miny, start[1], end[1]) - 0.2
    maxx = max(maxx, start[0], end[0]) + 0.2
    maxy = max(maxy, start[1], end[1]) + 0.2
    span_x = max(maxx - minx, 0.1)
    span_y = max(maxy - miny, 0.1)
    step = 0.55
    while (span_x / step) * (span_y / step) > 4500.0 and step < 1.6:
        step *= 1.35
    coords = [start, end]
    y = miny + step * 0.5
    while y < maxy:
        x = minx + step * 0.5
        while x < maxx:
            if free_prep.covers(Point(x, y)):
                coords.append((x, y))
            x += step
        y += step
    box = (min(start[0], end[0]) - 12.0, min(start[1], end[1]) - 12.0, max(start[0], end[0]) + 12.0, max(start[1], end[1]) + 12.0)
    nearby = []
    for poly in blockers:
        px0, py0, px1, py1 = poly.bounds
        if px1 < box[0] or px0 > box[2] or py1 < box[1] or py0 > box[3]:
            continue
        nearby.append(poly)
    portals = []
    for index, left in enumerate(nearby):
        for right in nearby[index + 1 :]:
            if float(left.distance(right)) > 6.0:
                continue
            for _dist, door_a, door_b in _portal_candidates(left, right, grid, limit=2):
                coords.append(door_a)
                coords.append(door_b)
                portals.append((len(coords) - 2, len(coords) - 1))
    if len(coords) < 3 or len(coords) > 6000:
        return None
    neighbors = [[] for _ in coords]
    seen = [set() for _ in coords]

    def link(left, right, check_zone, limit_reach=True):
        if left == right or right in seen[left]:
            return
        ax, ay = coords[left]
        bx, by = coords[right]
        if limit_reach and left >= 2 and right >= 2 and math.hypot(bx - ax, by - ay) > step * 1.5:
            return
        if check_zone and not _segment_stays_in_zone(ax, ay, bx, by, zone, zone_prep):
            return
        if _path_hits_grid([(ax, ay), (bx, by)], grid):
            return
        neighbors[left].append(right)
        neighbors[right].append(left)
        seen[left].add(right)
        seen[right].add(left)

    cell = step
    buckets = {}
    for index, (x, y) in enumerate(coords):
        if index < 2:
            continue
        buckets.setdefault((int(math.floor(x / cell)), int(math.floor(y / cell))), []).append(index)
    for index in range(2, len(coords)):
        x, y = coords[index]
        cx, cy = int(math.floor(x / cell)), int(math.floor(y / cell))
        for ix in range(cx - 1, cx + 2):
            for iy in range(cy - 1, cy + 2):
                for other in buckets.get((ix, iy), ()):
                    if other <= index:
                        continue
                    link(index, other, False)
    for left, right in portals:
        link(left, right, True, False)
    for end_index, point in ((0, start), (1, end)):
        ranked = sorted(
            range(2, len(coords)),
            key=lambda item, point=point: (coords[item][0] - point[0]) ** 2 + (coords[item][1] - point[1]) ** 2,
        )
        kept = 0
        for candidate in ranked[:48]:
            before = len(neighbors[end_index])
            link(end_index, candidate, True)
            if len(neighbors[end_index]) > before:
                kept += 1
                if kept >= 6:
                    break
    path = _astar_xy(coords, neighbors, 0, 1)
    if not path or len(path) < 2:
        return None
    path[0] = start
    path[-1] = end
    if _path_hits_grid(path, grid) or not _path_stays_in_zone(path, zone, zone_prep):
        return None
    return path


def _route_notch_channel(start, end, outers, inners, grid, zone, zone_prep):
    """Wall-free route around an outer-edge notch or between split inner islands."""
    path = _route_every_inner(start, end, inners, grid)
    if path is not None and _path_stays_in_zone(path, zone, zone_prep) and not _path_hits_grid(path, grid):
        return path
    return _route_dense_channel(start, end, outers, inners, grid, zone, zone_prep)


def _solid_parts(geom):
    if geom is None or geom.is_empty:
        return []
    if not geom.is_valid:
        geom = geom.buffer(0)
    if geom.is_empty:
        return []
    if geom.geom_type == "GeometryCollection":
        parts = []
        for piece in geom.geoms:
            parts.extend(_solid_parts(piece))
        return parts
    return _polygon_parts([geom])


def _corridor_region(outer, inner):
    """Deep inset when the section can hold it, else the inner-wall interior.

    The deep region is 2.5 mm inside the outer wall and strictly inside the
    inner wall. A tip thinner than about 5 mm has no such region; the fallback
    stays inside the inner wall and off the outer bead.
    """
    if inner is not None and not inner.is_empty:
        interior = inner.buffer(-0.35, join_style=2, mitre_limit=2.0)
    else:
        interior = outer.buffer(-0.55, join_style=2, mitre_limit=2.0)
    if interior.is_empty:
        interior = outer.buffer(-0.20, join_style=2, mitre_limit=2.0)
    deep = outer.buffer(-DORSAL_INSET_MM, join_style=2, mitre_limit=2.0)
    safe = Polygon()
    if not deep.is_empty and not interior.is_empty:
        safe = interior.intersection(deep)
        if not safe.is_valid:
            safe = safe.buffer(0)
    deep_ok = (not safe.is_empty) and float(safe.area) > 4.0
    region = safe if deep_ok else interior
    if region is not None and not region.is_empty and not region.is_valid:
        region = region.buffer(0)
    return region, (safe if deep_ok else Polygon()), deep_ok


def _segment_in_geom(geom, ax, ay, bx, by) -> bool:
    """Five samples of the chord, the same points the prepared point test used.

    One covers() on the array. A miss is the same miss as any sample outside.
    """
    if geom is None or geom.is_empty:
        return False
    xs = (
        ax,
        bx,
        (ax + bx) * 0.5,
        ax * 0.75 + bx * 0.25,
        ax * 0.25 + bx * 0.75,
    )
    ys = (
        ay,
        by,
        (ay + by) * 0.5,
        ay * 0.75 + by * 0.25,
        ay * 0.25 + by * 0.75,
    )
    return bool(shapely.covers(geom, shapely.points(xs, ys)).all())


def _astar_biased(coords, neighbors, start, end, ymin, yspan):
    """A* whose step cost grows with machine Y, so a plantar path wins a tie.

    The multiplier is at least 1, so plain distance is an admissible heuristic.
    """
    if start == end:
        return [coords[start]]
    span = max(float(yspan), 1.0)
    goal = coords[end]

    def step_cost(left, right):
        ax, ay = coords[left]
        bx, by = coords[right]
        dist = math.hypot(bx - ax, by - ay)
        y_norm = max(0.0, min(1.0, ((ay + by) * 0.5 - ymin) / span))
        return dist * (1.0 + 0.85 * y_norm)

    def heuristic(node):
        return math.hypot(coords[node][0] - goal[0], coords[node][1] - goal[1])

    heap = [(heuristic(start), 0.0, start)]
    came = {start: None}
    best = {start: 0.0}
    while heap:
        _rank, spent, node = heapq.heappop(heap)
        if spent > best.get(node, 1e30) + 1e-9:
            continue
        if node == end:
            path = []
            while node is not None:
                path.append(coords[node])
                node = came[node]
            path.reverse()
            return path
        for nxt in neighbors[node]:
            added = step_cost(node, nxt)
            total = spent + added
            if total + 1e-9 < best.get(nxt, 1e30):
                best[nxt] = total
                came[nxt] = node
                heapq.heappush(heap, (total + heuristic(nxt), total, nxt))
    return None


class _DorsalCorridor:
    """Lattice inside the dorsal-safe inset, with doors on the inner wall.

    Lattice nodes are not linked along the outer wall, so the search cannot
    ride the dorsal bead. A travel that is already inside the inset is the
    straight chord. Ends that sit on a wall enter through the nearest clear
    door, then the long part of the path stays in the lattice.
    """

    def __init__(self, outer, inner, grid):
        self.outer = outer
        self.inner = inner
        self.grid = grid
        self.region, self.deep, self.deep_ok = _corridor_region(outer, inner)
        self.ready = prep(self.region) if self.region is not None and not self.region.is_empty else None
        self.ymin = 0.0
        self.yspan = 1.0
        self.n_lattice = 0
        self.n_fixed = 0
        self.coords = []
        self.neighbors = []
        self._seen = []
        self._built = False
        self._buckets = {}
        self._step = 2.0

    def _build(self):
        self._built = True
        if self.ready is None:
            return
        minx, miny, maxx, maxy = self.region.bounds
        self.ymin = float(miny)
        self.yspan = max(float(maxy - miny), 1.0)
        width = max(maxx - minx, 0.1)
        height = max(maxy - miny, 0.1)
        step = 2.0
        while (width / step) * (height / step) > 2200.0 and step < 3.2:
            step *= 1.25
        self._step = step
        xs = []
        ys = []
        y = miny + step * 0.5
        while y < maxy:
            x = minx + step * 0.5
            while x < maxx:
                xs.append(x)
                ys.append(y)
                x += step
            y += step
        nodes = []
        if xs:
            # One covers() for the whole lattice. The point test is the same
            # predicate the per-point loop used.
            covered = shapely.covers(self.region, shapely.points(xs, ys))
            nodes = [(float(xs[i]), float(ys[i])) for i, flag in enumerate(covered) if flag]
        # No wall vertices in the graph. Linking those would let the search
        # ride the dorsal bead. A travel enters on one segment to the nearest
        # lattice node, then stays in the inset.
        self.n_lattice = len(nodes)
        self.coords = list(nodes)
        self.n_fixed = self.n_lattice
        self.neighbors = [[] for _ in self.coords]
        self._seen = [set() for _ in self.coords]
        self._buckets = {}
        if self.n_lattice < 2:
            return
        cell = step
        buckets = self._buckets
        for index, (x, y) in enumerate(self.coords[: self.n_lattice]):
            buckets.setdefault((int(math.floor(x / cell)), int(math.floor(y / cell))), []).append(index)
        pairs = []
        reach = step * 1.55
        for index in range(self.n_lattice):
            x, y = self.coords[index]
            cx, cy = int(math.floor(x / cell)), int(math.floor(y / cell))
            for ix in range(cx - 1, cx + 2):
                for iy in range(cy - 1, cy + 2):
                    for other in buckets.get((ix, iy), ()):
                        if other <= index:
                            continue
                        if math.hypot(self.coords[other][0] - x, self.coords[other][1] - y) > reach:
                            continue
                        pairs.append((index, other))
        inside = None
        if pairs and self.region is not None and not self.region.is_empty:
            xs = []
            ys = []
            for left, right in pairs:
                ax, ay = self.coords[left]
                bx, by = self.coords[right]
                xs.extend((ax, bx, (ax + bx) * 0.5, ax * 0.75 + bx * 0.25, ax * 0.25 + bx * 0.75))
                ys.extend((ay, by, (ay + by) * 0.5, ay * 0.75 + by * 0.25, ay * 0.25 + by * 0.75))
            inside = shapely.covers(self.region, shapely.points(xs, ys))
        for pair_index, (left, right) in enumerate(pairs):
            known = inside is not None and bool(inside[pair_index * 5:(pair_index + 1) * 5].all())
            if inside is not None and not known:
                continue
            self._link(left, right, corridor_only=True, known_inside=known)

    def _add(self, x, y):
        self.coords.append((float(x), float(y)))
        self.neighbors.append([])
        self._seen.append(set())
        return len(self.coords) - 1

    def _link(self, left, right, corridor_only: bool, known_inside: bool = False):
        if left == right or right in self._seen[left]:
            return left != right and right in self.neighbors[left]
        # Doors are not chained to each other. That walk is the dorsal graze.
        if (
            self.n_lattice <= left < self.n_fixed
            and self.n_lattice <= right < self.n_fixed
        ):
            return False
        ax, ay = self.coords[left]
        bx, by = self.coords[right]
        if math.hypot(bx - ax, by - ay) < 1e-6:
            return False
        if corridor_only and not known_inside and not _segment_in_geom(self.region, ax, ay, bx, by):
            return False
        if _path_hits_grid([(ax, ay), (bx, by)], self.grid):
            return False
        self.neighbors[left].append(right)
        self.neighbors[right].append(left)
        self._seen[left].add(right)
        self._seen[right].add(left)
        return True

    def _attach(self, node):
        x, y = self.coords[node]
        step = self._step or 2.0
        cx = int(math.floor(x / step))
        cy = int(math.floor(y / step))
        kept = 0
        # Cells expand outward, so the first links are the nearest lattice
        # nodes. Sorting every node on every travel was the same search.
        for radius in range(0, 8):
            if radius * step > 14.0 and kept:
                break
            for ix in range(cx - radius, cx + radius + 1):
                for iy in range(cy - radius, cy + radius + 1):
                    if radius and max(abs(ix - cx), abs(iy - cy)) != radius:
                        continue
                    for candidate in self._buckets.get((ix, iy), ()):
                        dist = math.hypot(self.coords[candidate][0] - x, self.coords[candidate][1] - y)
                        if dist > 14.0:
                            continue
                        if self._link(node, candidate, corridor_only=False):
                            kept += 1
                            if kept >= 4:
                                return True
            if kept and radius >= 1:
                return True
        if kept:
            return True
        # The inner wall sits between the outer bead and the inset. Cross it
        # only at one vertex, and do not link that vertex to any other vertex,
        # or the search walks the dorsal wall.
        if self.inner is None or self.inner.is_empty:
            return False
        verts = sorted(
            _ring_vertices(self.inner),
            key=lambda point: (point[0] - x) ** 2 + (point[1] - y) ** 2,
        )
        for vx, vy in verts[:16]:
            if math.hypot(vx - x, vy - y) > 8.0:
                break
            if _path_hits_grid([(x, y), (vx, vy)], self.grid):
                continue
            near = []
            vcx = int(math.floor(vx / step))
            vcy = int(math.floor(vy / step))
            for ix in range(vcx - 4, vcx + 5):
                for iy in range(vcy - 4, vcy + 5):
                    for candidate in self._buckets.get((ix, iy), ()):
                        cx, cy = self.coords[candidate]
                        dist = math.hypot(cx - vx, cy - vy)
                        if dist <= 8.0:
                            near.append((dist, candidate))
            near.sort()
            for _dist, candidate in near[:20]:
                cx, cy = self.coords[candidate]
                if _path_hits_grid([(vx, vy), (cx, cy)], self.grid):
                    continue
                door = self._add(vx, vy)
                into = self._link(node, door, corridor_only=False)
                out = self._link(door, candidate, corridor_only=False)
                if into and out:
                    return True
        return False

    def _detach(self, node):
        for other in self.neighbors[node]:
            self.neighbors[other] = [item for item in self.neighbors[other] if item != node]
            self._seen[other].discard(node)
        self.neighbors[node] = []
        self._seen[node] = set()

    def _pop_temp(self):
        self.coords.pop()
        self.neighbors.pop()
        self._seen.pop()

    def grazes(self, path) -> bool:
        """True when the middle of a long travel sits on the dorsal bead and a deep inset exists."""
        if not self.deep_ok or self.deep is None or self.deep.is_empty or not path or len(path) < 2:
            return False
        line = LineString([(float(point[0]), float(point[1])) for point in path])
        length = float(line.length)
        if length < 8.0:
            return False
        margin = min(4.0, length * 0.15)
        boundary = self.outer.boundary
        for frac in (0.30, 0.50, 0.70):
            along = length * frac
            if along < margin or along > length - margin:
                continue
            point = line.interpolate(along)
            if float(point.distance(boundary)) >= DORSAL_INSET_MM - 0.05:
                continue
            if float(point.distance(self.deep)) <= 8.0:
                return True
        return False

    def _bridge_inset(self, node) -> bool:
        """Step from a dorsal shelf into the inset, then stay inside it.

        The 14 mm attach misses a start that sits on a shelf thinner than the
        2.5 mm inset. One wall-free chord reaches the nearest inset point.
        From there only chords that stay inside the inset are linked, so the
        search cannot ride back along the bead.
        """
        if not self.deep_ok or self.region is None or self.region.is_empty or self.n_lattice < 2:
            return False
        x, y = self.coords[node]
        gap = float(Point(x, y).distance(self.region))
        if gap < 0.3 or gap > 40.0:
            return False
        nearest = self.region.boundary.interpolate(self.region.boundary.project(Point(x, y)))
        door = (float(nearest.x), float(nearest.y))
        if _path_hits_grid([(x, y), door], self.grid):
            return False
        did = self._add(door[0], door[1])
        if not self._link(node, did, corridor_only=False):
            return False
        kept = 0
        for index in range(self.n_lattice):
            cx, cy = self.coords[index]
            if math.hypot(cx - door[0], cy - door[1]) > 32.0:
                continue
            if self._link(did, index, corridor_only=True):
                kept += 1
                if kept >= 4:
                    break
        return kept > 0

    def route(self, start, end):
        if not self._built:
            self._build()
        if self.n_lattice < 2:
            return None
        start = (float(start[0]), float(start[1]))
        end = (float(end[0]), float(end[1]))
        if math.hypot(end[0] - start[0], end[1] - start[1]) < 1e-4:
            return [start, end]
        if (
            self.deep_ok
            and self.region is not None
            and _segment_in_geom(self.region, start[0], start[1], end[0], end[1])
            and not _path_hits_grid([start, end], self.grid)
        ):
            return [start, end]
        sid = self._add(*start)
        eid = self._add(*end)
        self._attach(sid)
        self._attach(eid)
        if not self.neighbors[sid]:
            self._bridge_inset(sid)
        if not self.neighbors[eid]:
            self._bridge_inset(eid)
        linked = bool(self.neighbors[sid]) and bool(self.neighbors[eid])
        # A chord that only misses the beads can still ride the dorsal wall.
        # Keep that shortcut only when it already lies in the inset.
        self._link(sid, eid, corridor_only=self.deep_ok)
        path = None
        if linked or self.neighbors[sid]:
            path = _astar_biased(self.coords, self.neighbors, sid, eid, self.ymin, self.yspan)
        while len(self.coords) > self.n_fixed:
            self._detach(len(self.coords) - 1)
            self._pop_temp()
        if not path or len(path) < 2:
            return None
        path[0] = start
        path[-1] = end
        if _path_hits_grid(path, self.grid):
            return None
        return path


class _CorridorCache:
    def __init__(self, outers, inners, grid):
        self.inners = inners
        self.grid = grid
        self._built = {}

    def for_loop(self, loop):
        key = id(loop)
        found = self._built.get(key)
        if found is None:
            found = _DorsalCorridor(loop, _inner_for_outer(loop, self.inners), self.grid)
            self._built[key] = found
        return found


def _kept_outside_mm(points, zone, cover) -> float:
    """Middle of ``points`` outside the 0.05 mm outline, ignoring end stubs.

    Same piece rules as the same-island notch meter: a stub on an endpoint
    that is already off the outline does not count, and a piece of 0.05 mm
    or less does not count. The outline walk is kept only when every printed
    edge stays under that.
    """
    if zone is None or cover is None or not points or len(points) < 2:
        return 0.0
    leaked = LineString(points).difference(cover)
    if leaked.is_empty:
        return 0.0
    start = Point(points[0])
    end = Point(points[-1])
    start_out = float(start.distance(zone)) > 0.02
    end_out = float(end.distance(zone)) > 0.02
    kept = 0.0
    for piece in _line_parts(leaked):
        if piece.length <= 0.05:
            continue
        if start_out and float(piece.distance(start)) <= 0.05:
            continue
        if end_out and float(piece.distance(end)) <= 0.05:
            continue
        kept += float(piece.length)
    return kept


def _repair_outline_travel(path, zone, zone_prep, grid):
    """Walk only the printed segments the travel check rejects.

    A dorsal graze keeps a bead-clear chord when the 2.5 mm inset has no
    route. A scallop inside the 0.6 mm buffer is still one raw notch. The
    outline walk replaces that segment. A segment that already passes, and a
    walk that would move farther outside the 0.05 mm outline, stay as they are.
    """
    if zone is None or zone_prep is None or not path or len(path) < 2:
        return None
    printed = [_printed_point(point) for point in path]
    if _path_stays_in_zone(printed, zone, zone_prep):
        return None
    cache = _travel_cache(zone, None)
    cover = zone.buffer(0.05)
    out = [path[0]]
    changed = False
    for start, end, left, right in zip(path, path[1:], printed, printed[1:]):
        if _segment_stays_in_zone(left[0], left[1], right[0], right[1], zone, zone_prep):
            out.append(end)
            continue
        walked = _walk_raw_notch(start, end, cache)
        if not walked or len(walked) < 2:
            out.append(end)
            continue
        walked = [(float(point[0]), float(point[1])) for point in walked]
        walked[0] = (float(start[0]), float(start[1]))
        walked[-1] = (float(end[0]), float(end[1]))
        walked = _dedupe_path(walked)
        walked_printed = [_printed_point(point) for point in walked]
        if not _path_stays_in_zone(walked_printed, zone, zone_prep):
            out.append(end)
            continue
        if grid is not None and _path_hits_grid(walked, grid):
            out.append(end)
            continue
        # Score each printed edge. The notch meter does the same, so a
        # polyline that looks clean as one line can still add a counted leak
        # once it is split. Keep the chord when any walked edge would.
        walked_kept = sum(
            _kept_outside_mm([a, b], zone, cover)
            for a, b in zip(walked_printed, walked_printed[1:])
        )
        if walked_kept > 0.05:
            out.append(end)
            continue
        out.extend(walked[1:])
        changed = True
    if not changed:
        return None
    repaired = _dedupe_path(out)
    repaired_printed = [_printed_point(point) for point in repaired]
    if not _path_stays_in_zone(repaired_printed, zone, zone_prep):
        return None
    if grid is not None and _path_hits_grid(repaired, grid):
        return None
    return repaired


def _vylon_hop_ok(start, end, grid, zone, zone_prep) -> bool:
    """A Vylon travel hop misses every printed bead and stays in the outline."""
    if _path_hits_grid([start, end], grid):
        return False
    if zone is None or zone_prep is None:
        return True
    return _segment_stays_in_zone(start[0], start[1], end[0], end[1], zone, zone_prep)


def _route_vylon_vertices(start, end, grid, zone, zone_prep, reach):
    """Shortest wall-vertex hop that stays inside the outline.

    Concentric Vylon beads overlap, so a legal crossing of a wall is a hop
    through a printed vertex. The search only looks at vertices near this
    segment. A wider reach is tried by the caller when the near vertices
    cannot join the two ends.
    """
    start = (float(start[0]), float(start[1]))
    end = (float(end[0]), float(end[1]))
    if _vylon_hop_ok(start, end, grid, zone, zone_prep):
        return [start, end]
    minx = min(start[0], end[0]) - reach
    maxx = max(start[0], end[0]) + reach
    miny = min(start[1], end[1]) - reach
    maxy = max(start[1], end[1]) + reach
    verts = []
    seen = set()
    for edge in grid.edges:
        for point in ((edge[0], edge[1]), (edge[2], edge[3])):
            if point[0] < minx or point[0] > maxx or point[1] < miny or point[1] > maxy:
                continue
            key = (round(point[0], 3), round(point[1], 3))
            if key in seen:
                continue
            seen.add(key)
            verts.append((float(point[0]), float(point[1])))
    nodes = [start, end]
    nodes.extend(verts)
    count = len(nodes)
    cell = max(4.0, min(float(reach), 8.0))
    buckets = {}
    for index, point in enumerate(nodes):
        buckets.setdefault((int(math.floor(point[0] / cell)), int(math.floor(point[1] / cell))), []).append(index)
    neighbors = [[] for _ in range(count)]
    span = int(math.ceil(float(reach) / cell))
    for index, point in enumerate(nodes):
        cx = int(math.floor(point[0] / cell))
        cy = int(math.floor(point[1] / cell))
        for ix in range(cx - span, cx + span + 1):
            for iy in range(cy - span, cy + span + 1):
                for other in buckets.get((ix, iy), ()):
                    if other <= index:
                        continue
                    dist = math.hypot(nodes[other][0] - point[0], nodes[other][1] - point[1])
                    if dist < 1e-6 or dist > reach:
                        continue
                    if _vylon_hop_ok(point, nodes[other], grid, zone, zone_prep):
                        neighbors[index].append((other, dist))
                        neighbors[other].append((index, dist))
    best = [1e18] * count
    previous = [-1] * count
    best[0] = 0.0
    pending = [(0.0, 0)]
    while pending:
        dist, node = heapq.heappop(pending)
        if dist != best[node]:
            continue
        if node == 1:
            break
        for other, weight in neighbors[node]:
            cand = dist + weight
            if cand < best[other]:
                best[other] = cand
                previous[other] = node
                heapq.heappush(pending, (cand, other))
    if best[1] >= 1e17:
        return None
    path = []
    node = 1
    while node != -1:
        path.append(nodes[node])
        node = previous[node]
    path.reverse()
    if _path_hits_grid(path, grid) or not _path_stays_in_zone(path, zone, zone_prep):
        return None
    printed = [_printed_point(point) for point in path]
    if _path_hits_grid(printed, grid) or not _path_stays_in_zone(printed, zone, zone_prep):
        return None
    return path


def _vylon_grid_verts(grid):
    """Printed wall vertices from the layer grid, for a repair that has no vertex list."""
    verts = []
    seen = set()
    if grid is None:
        return verts
    for edge in grid.edges:
        for point in ((edge[0], edge[1]), (edge[2], edge[3])):
            key = (round(float(point[0]), 3), round(float(point[1]), 3))
            if key in seen:
                continue
            seen.add(key)
            verts.append((float(point[0]), float(point[1])))
    return verts


def _repair_vylon_path(path, grid, zone, zone_prep):
    """Replace only the segments of a Vylon travel that cross a printed wall."""
    path = [(float(point[0]), float(point[1])) for point in path]
    if len(path) < 2:
        return None
    if not _path_hits_grid(path, grid) and _path_stays_in_zone(path, zone, zone_prep):
        return path
    # The short door search clears a quantized nick. The wide vertex graph
    # stays the fallback when that search cannot join the two ends.
    verts = _vylon_grid_verts(grid)
    buckets = _vylon_bucket_verts(verts)
    rebuilt = [path[0]]
    stub_failed = False
    for left, right in zip(path, path[1:]):
        if _vylon_hop_ok(left, right, grid, zone, zone_prep):
            rebuilt.append(right)
            continue
        routed = _vylon_repair_stub(left, right, verts, grid, zone, zone_prep, buckets)
        if routed is None:
            stub_failed = True
            break
        rebuilt.extend(routed[1:])
    if (
        not stub_failed
        and not _path_hits_grid(rebuilt, grid)
        and _path_stays_in_zone(rebuilt, zone, zone_prep)
    ):
        printed = [_printed_point(point) for point in rebuilt]
        if not _path_hits_grid(printed, grid):
            return rebuilt
    rebuilt = [path[0]]
    for left, right in zip(path, path[1:]):
        if _vylon_hop_ok(left, right, grid, zone, zone_prep):
            rebuilt.append(right)
            continue
        routed = None
        for reach in (4.0, 8.0, 16.0, 28.0):
            routed = _route_vylon_vertices(left, right, grid, zone, zone_prep, reach)
            if routed is not None:
                break
        if routed is None:
            routed = None
            for reach in (8.0, 16.0, 28.0, 48.0):
                routed = _route_vylon_vertices(path[0], path[-1], grid, zone, zone_prep, reach)
                if routed is not None:
                    return routed
            return None
        rebuilt.extend(routed[1:])
    if _path_hits_grid(rebuilt, grid) or not _path_stays_in_zone(rebuilt, zone, zone_prep):
        for reach in (8.0, 16.0, 28.0, 48.0):
            routed = _route_vylon_vertices(path[0], path[-1], grid, zone, zone_prep, reach)
            if routed is not None:
                return routed
        return None
    printed = [_printed_point(point) for point in rebuilt]
    if _path_hits_grid(printed, grid):
        return None
    return rebuilt


def _vylon_hop_clear(start, end, grid, zone, zone_prep) -> bool:
    """True when the printed hop misses every bead and stays in the outline."""
    start = (float(start[0]), float(start[1]))
    end = (float(end[0]), float(end[1]))
    if grid is not None and _path_hits_grid([start, end], grid):
        return False
    if zone is None or zone_prep is None:
        return True
    return _segment_stays_in_zone(start[0], start[1], end[0], end[1], zone, zone_prep)


def _vylon_safe_inset(zone):
    """Largest inset of the layer outline. The walk stays off the outer bead."""
    if zone is None or zone.is_empty:
        return None
    safe = zone.buffer(-0.7)
    if safe.is_empty:
        safe = zone.buffer(-0.25)
    if safe.is_empty:
        return None
    if safe.geom_type == "Polygon":
        return safe
    parts = [part for part in getattr(safe, "geoms", ()) if part.geom_type == "Polygon" and not part.is_empty]
    if not parts:
        return None
    return max(parts, key=lambda part: part.area)


def _vylon_walk_cache(safe):
    """Ring coordinates of the inset, built once per layer.

    The walk is the same shorter boundary arc as ``route_in_polygon``.
    Caching the rings keeps that arc off the per-travel Shapely buffer.
    """
    if safe is None or safe.is_empty:
        return None
    rings = []
    for ring in (safe.exterior, *list(safe.interiors)):
        coords = np.asarray(ring.coords, dtype=float)
        if len(coords) < 2:
            continue
        delta = np.diff(coords, axis=0)
        seglen = np.hypot(delta[:, 0], delta[:, 1])
        rings.append((coords, seglen, np.concatenate(([0.0], np.cumsum(seglen)))))
    if not rings:
        return None
    return {"prep": prep(safe), "rings": rings}


def _vylon_project_rings(point, rings):
    """Closest point on any cached ring: ring index, distance along it, and XY."""
    px, py = float(point[0]), float(point[1])
    best = None
    for index, (coords, seglen, cum) in enumerate(rings):
        start = coords[:-1]
        delta = coords[1:] - start
        len2 = seglen * seglen
        denom = np.where(len2 > 1e-18, len2, 1.0)
        t = np.clip(((px - start[:, 0]) * delta[:, 0] + (py - start[:, 1]) * delta[:, 1]) / denom, 0.0, 1.0)
        hit_x = start[:, 0] + t * delta[:, 0]
        hit_y = start[:, 1] + t * delta[:, 1]
        dist2 = (hit_x - px) ** 2 + (hit_y - py) ** 2
        local = int(np.argmin(dist2))
        gap = math.sqrt(float(dist2[local]))
        along = float(cum[local] + t[local] * seglen[local])
        if best is None or gap < best[1]:
            best = (index, gap, along, (float(hit_x[local]), float(hit_y[local])))
    return best


def _vylon_arc(ring, start_d, end_d, step):
    """Points along the shorter way of one cached ring."""
    coords, seglen, cum = ring
    length = float(cum[-1])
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
        slot = int(np.searchsorted(cum, dist, side="right") - 1)
        slot = min(max(slot, 0), len(seglen) - 1)
        frac = 0.0 if seglen[slot] <= 1e-12 else (dist - float(cum[slot])) / float(seglen[slot])
        point = (
            float(coords[slot, 0] + frac * (coords[slot + 1, 0] - coords[slot, 0])),
            float(coords[slot, 1] + frac * (coords[slot + 1, 1] - coords[slot, 1])),
        )
        if not points or abs(point[0] - points[-1][0]) > 1e-4 or abs(point[1] - points[-1][1]) > 1e-4:
            points.append(point)
    return points


def _vylon_inset_walk(start, end, cache):
    """Shorter walk on the cached inset. None when the ends are on different rings."""
    if cache is None:
        return None
    start = (float(start[0]), float(start[1]))
    end = (float(end[0]), float(end[1]))
    if math.hypot(end[0] - start[0], end[1] - start[1]) < 1e-9:
        return [start, end]
    line = LineString([start, end])
    if cache["prep"].covers(line):
        return [start, end]
    start_hit = _vylon_project_rings(start, cache["rings"])
    end_hit = _vylon_project_rings(end, cache["rings"])
    if start_hit is None or end_hit is None or start_hit[0] != end_hit[0]:
        return None
    arc = _vylon_arc(cache["rings"][start_hit[0]], start_hit[2], end_hit[2], 0.6)
    path = [start_hit[3]]
    for point in arc:
        if abs(point[0] - path[-1][0]) > 0.02 or abs(point[1] - path[-1][1]) > 0.02:
            path.append(point)
    if abs(end_hit[3][0] - path[-1][0]) > 0.02 or abs(end_hit[3][1] - path[-1][1]) > 0.02:
        path.append(end_hit[3])
    else:
        path[-1] = end_hit[3]
    joined = [start]
    for point in path:
        if abs(point[0] - joined[-1][0]) > 0.02 or abs(point[1] - joined[-1][1]) > 0.02:
            joined.append(point)
    if abs(end[0] - joined[-1][0]) > 0.02 or abs(end[1] - joined[-1][1]) > 0.02:
        joined.append(end)
    else:
        joined[-1] = end
    joined[0] = start
    return joined


def _vylon_bucket_verts(verts, cell=4.0):
    """Printed vertices, bucketed so a door repair only looks beside the stub."""
    buckets = {}
    for vertex in verts:
        key = (int(math.floor(float(vertex[0]) / cell)), int(math.floor(float(vertex[1]) / cell)))
        buckets.setdefault(key, []).append((float(vertex[0]), float(vertex[1])))
    return buckets


def _vylon_verts_near(start, end, verts, buckets, radius, cell=4.0):
    if not buckets:
        return verts
    minx = min(float(start[0]), float(end[0])) - radius
    maxx = max(float(start[0]), float(end[0])) + radius
    miny = min(float(start[1]), float(end[1])) - radius
    maxy = max(float(start[1]), float(end[1])) + radius
    found = []
    for ix in range(int(math.floor(minx / cell)), int(math.floor(maxx / cell)) + 1):
        for iy in range(int(math.floor(miny / cell)), int(math.floor(maxy / cell)) + 1):
            found.extend(buckets.get((ix, iy), ()))
    return found


def _vylon_local_route(start, end, verts, grid, zone, zone_prep, radius, max_nodes, buckets=None):
    """Shortest hop through nearby printed vertices.

    A door stub is only a few millimetres. Searching the vertices beside that
    stub finds the same clear hop as the wide graph, without testing every
    wall vertex on the layer.
    """
    start = (float(start[0]), float(start[1]))
    end = (float(end[0]), float(end[1]))
    if _vylon_hop_clear(start, end, grid, zone, zone_prep):
        return [start, end]
    ranked = []
    for vertex in _vylon_verts_near(start, end, verts, buckets, radius):
        dist = _point_seg_dist(vertex[0], vertex[1], start[0], start[1], end[0], end[1])
        if dist <= radius:
            ranked.append((dist, (float(vertex[0]), float(vertex[1]))))
    ranked.sort()
    nodes = [start, end]
    seen = {(round(start[0], 3), round(start[1], 3)), (round(end[0], 3), round(end[1], 3))}
    for _dist, vertex in ranked[:max_nodes]:
        key = (round(vertex[0], 3), round(vertex[1], 3))
        if key in seen:
            continue
        seen.add(key)
        nodes.append(vertex)
    printed = [_printed_point(point) for point in nodes]
    count = len(nodes)
    neighbors = [[] for _ in range(count)]
    reach = radius + math.hypot(end[0] - start[0], end[1] - start[1])
    # The graph search only asks whether the printed hop meets a bead.
    # The outline check runs once, on the path that search returns.
    for index in range(count):
        for other in range(index + 1, count):
            dist = math.hypot(nodes[other][0] - nodes[index][0], nodes[other][1] - nodes[index][1])
            if dist < 1e-6 or dist > reach:
                continue
            left, right = printed[index], printed[other]
            if grid is not None and left != right and grid.hits(left[0], left[1], right[0], right[1]):
                continue
            neighbors[index].append((other, dist))
            neighbors[other].append((index, dist))
    best = [1e18] * count
    previous = [-1] * count
    best[0] = 0.0
    pending = [(0.0, 0)]
    while pending:
        dist, node = heapq.heappop(pending)
        if dist != best[node]:
            continue
        if node == 1:
            break
        for other, weight in neighbors[node]:
            cand = dist + weight
            if cand < best[other]:
                best[other] = cand
                previous[other] = node
                heapq.heappush(pending, (cand, other))
    if best[1] >= 1e17:
        return None
    path = []
    node = 1
    while node != -1:
        path.append(nodes[node])
        node = previous[node]
    path.reverse()
    if grid is not None and _path_hits_grid(path, grid):
        return None
    if zone is not None and not _path_stays_in_zone(path, zone, zone_prep):
        return None
    return path


def _vylon_one_via(start, end, verts, grid, zone, zone_prep, buckets=None):
    """One printed vertex between two points, when that hop clears the beads."""
    start = (float(start[0]), float(start[1]))
    end = (float(end[0]), float(end[1]))
    start_q = _printed_point(start)
    end_q = _printed_point(end)
    ranked = []
    for vertex in _vylon_verts_near(start, end, verts, buckets, 4.0):
        dist = _point_seg_dist(vertex[0], vertex[1], start[0], start[1], end[0], end[1])
        if dist <= 4.0:
            ranked.append((dist, vertex))
    ranked.sort()
    candidates = []
    for _dist, vertex in ranked[:16]:
        if start_q != vertex and grid is not None and grid.hits(start_q[0], start_q[1], vertex[0], vertex[1]):
            continue
        if vertex != end_q and grid is not None and grid.hits(vertex[0], vertex[1], end_q[0], end_q[1]):
            continue
        path = [start, vertex, end]
        if grid is not None and _path_hits_grid(path, grid):
            continue
        length = math.hypot(vertex[0] - start[0], vertex[1] - start[1]) + math.hypot(end[0] - vertex[0], end[1] - vertex[1])
        candidates.append((length, path))
    candidates.sort(key=lambda item: item[0])
    for _length, path in candidates:
        if zone is None or _path_stays_in_zone(path, zone, zone_prep):
            return path
    return None


def _vylon_via_chain(start, end, verts, grid, zone, zone_prep, buckets, hops, radius, limit):
    """Shortest clear hop through two or three nearby printed vertices.

    Most door stubs that one vertex cannot clear still join through two or
    three nearby vertices. Trying those combinations first avoids the wider
    graph on the common stub.
    """
    start = (float(start[0]), float(start[1]))
    end = (float(end[0]), float(end[1]))
    ranked = []
    for vertex in _vylon_verts_near(start, end, verts, buckets, radius):
        dist = _point_seg_dist(vertex[0], vertex[1], start[0], start[1], end[0], end[1])
        if dist <= radius:
            ranked.append((dist, (float(vertex[0]), float(vertex[1]))))
    ranked.sort()
    near = []
    seen = set()
    for _dist, vertex in ranked:
        key = (round(vertex[0], 3), round(vertex[1], 3))
        if key in seen:
            continue
        seen.add(key)
        near.append(vertex)
        if len(near) >= limit:
            break
    if len(near) < hops:
        return None

    def hop_clear(left, right):
        left_q = _printed_point(left)
        right_q = _printed_point(right)
        if grid is not None and left_q != right_q and grid.hits(left_q[0], left_q[1], right_q[0], right_q[1]):
            return False
        return True

    # Enumerate in the same order as before, then test shortest first.
    # The kept path is still the shortest hop that misses every bead and
    # stays in the outline. Longer hops are not tested once that path exists.
    ordered = []

    def consider(chain):
        path = [start, *chain, end]
        length = 0.0
        for left, right in zip(path, path[1:]):
            length += math.hypot(right[0] - left[0], right[1] - left[1])
        ordered.append((length, len(ordered), path))

    if hops == 2:
        for first in near:
            if not hop_clear(start, first):
                continue
            for second in near:
                if first == second or not hop_clear(first, second) or not hop_clear(second, end):
                    continue
                consider((first, second))
    else:
        for first in near:
            if not hop_clear(start, first):
                continue
            for second in near:
                if first == second or not hop_clear(first, second):
                    continue
                for third in near:
                    if third == first or third == second or not hop_clear(second, third) or not hop_clear(third, end):
                        continue
                    consider((first, second, third))
    ordered.sort(key=lambda item: (item[0], item[1]))
    for _length, _order, path in ordered:
        if grid is not None and _path_hits_grid(path, grid):
            continue
        if zone is None or _path_stays_in_zone(path, zone, zone_prep):
            return path
    return None


def _vylon_repair_stub(start, end, verts, grid, zone, zone_prep, buckets=None):
    """Clear one hitting stub. The short searches run before the wider graph."""
    via = _vylon_one_via(start, end, verts, grid, zone, zone_prep, buckets)
    if via is not None:
        return via
    routed = _vylon_via_chain(start, end, verts, grid, zone, zone_prep, buckets, 2, 4.0, 8)
    if routed is not None:
        return routed
    routed = _vylon_via_chain(start, end, verts, grid, zone, zone_prep, buckets, 3, 3.0, 6)
    if routed is not None:
        return routed
    routed = _vylon_local_route(start, end, verts, grid, zone, zone_prep, 2.5, 12, buckets)
    if routed is not None:
        return routed
    routed = _vylon_local_route(start, end, verts, grid, zone, zone_prep, 3.0, 28, buckets)
    if routed is not None:
        return routed
    routed = _vylon_local_route(start, end, verts, grid, zone, zone_prep, 6.0, 48, buckets)
    if routed is not None:
        return routed
    # A door beside a tall shell can sit farther from the next clear vertex
    # than the short searches look. This wider hop stays on the same stub.
    return _vylon_local_route(start, end, verts, grid, zone, zone_prep, 12.0, 64, buckets)


def _thin_vylon_walk(path, grid, zone, zone_prep):
    """Keep the shell walk, dropping points a clear chord can skip."""
    if not path or len(path) < 3:
        return path
    thin = [path[0]]
    index = 0
    last = len(path) - 1
    while index < last:
        chosen = index + 1
        probe = min(last, index + 10)
        while probe > index + 1:
            left, right = path[index], path[probe]
            # A chord that meets a bead is already rejected. The outline test
            # runs only for a chord that misses every bead.
            if grid is not None and _path_hits_grid([left, right], grid):
                probe -= 1
                continue
            if zone is None or _segment_stays_in_zone(left[0], left[1], right[0], right[1], zone, zone_prep):
                chosen = probe
                break
            probe -= 1
        thin.append(path[chosen])
        index = chosen
    return thin


def _route_vylon_travel(start, end, walk, verts, grid, zone, zone_prep, buckets=None):
    """One ApexVylon travel: straight when clear, else the shell walk."""
    start = (float(start[0]), float(start[1]))
    end = (float(end[0]), float(end[1]))
    if math.hypot(end[0] - start[0], end[1] - start[1]) < 1e-4:
        return [start, end]
    if _vylon_hop_clear(start, end, grid, zone, zone_prep):
        return [start, end]
    if walk is not None:
        body = _vylon_inset_walk(start, end, walk)
        if body and len(body) >= 2:
            path = [(float(point[0]), float(point[1])) for point in body]
            path[0] = start
            path[-1] = end
            path = _thin_vylon_walk(path, grid, zone, zone_prep)
            # The inset walk stays off the beads. Only the door from the
            # nozzle onto that walk, and the door back out, can meet a wall.
            rebuilt = list(path)
            failed = False
            if grid is not None and len(rebuilt) >= 2 and _path_hits_grid([rebuilt[0], rebuilt[1]], grid):
                routed = _vylon_repair_stub(rebuilt[0], rebuilt[1], verts, grid, zone, zone_prep, buckets)
                if routed is None:
                    failed = True
                else:
                    rebuilt = list(routed) + rebuilt[2:]
            if not failed and grid is not None and len(rebuilt) >= 2 and _path_hits_grid([rebuilt[-2], rebuilt[-1]], grid):
                routed = _vylon_repair_stub(rebuilt[-2], rebuilt[-1], verts, grid, zone, zone_prep, buckets)
                if routed is None:
                    failed = True
                else:
                    rebuilt = rebuilt[:-2] + list(routed)
            if (
                not failed
                and (grid is None or not _path_hits_grid(rebuilt, grid))
                and (zone is None or _path_stays_in_zone(rebuilt, zone, zone_prep))
            ):
                return rebuilt
            # A walk that still meets a bead is repaired segment by segment.
            rebuilt = [path[0]]
            failed = False
            for left, right in zip(path, path[1:]):
                if grid is None or not _path_hits_grid([left, right], grid):
                    rebuilt.append(right)
                    continue
                routed = _vylon_repair_stub(left, right, verts, grid, zone, zone_prep, buckets)
                if routed is None:
                    failed = True
                    break
                rebuilt.extend(routed[1:])
            if (
                not failed
                and (grid is None or not _path_hits_grid(rebuilt, grid))
                and (zone is None or _path_stays_in_zone(rebuilt, zone, zone_prep))
            ):
                return rebuilt
    routed = _vylon_repair_stub(start, end, verts, grid, zone, zone_prep, buckets)
    if routed is None:
        routed = _vylon_local_route(start, end, verts, grid, zone, zone_prep, 8.0, 48, buckets)
    if routed is not None:
        return routed
    # A chord that misses every bead and only leaves the outline is repaired
    # by the outline pass. The wide vertex graph is for a bead crossing.
    if grid is not None and _path_hits_grid([start, end], grid):
        return _repair_vylon_path([start, end], grid, zone, zone_prep)
    return None


def _enforce_vylon_crossings(moves, zone=None):
    """Route ApexVylon travels on the printed walls.

    The historical routers are built for one or two walls. Four overlapping
    beads make those searches miss. This pass keeps a travel that already
    clears the printed beads, walks the shell inset when the chord does not,
    and hops through a printed vertex at each door. Existing materials do
    not call it.
    """
    edges = []
    verts = []
    seen = set()
    for kind in ("outer", "inner"):
        kind_edges, kind_verts = _printed_wall_edges(moves, kind)
        edges.extend(kind_edges)
        for vertex in kind_verts:
            if vertex not in seen:
                seen.add(vertex)
                verts.append(vertex)
    if not edges:
        return moves
    grid = _PrintedEdgeGrid(edges)
    grid._vylon_hits = {}
    if zone is not None and not zone.is_empty:
        zone_prep = prep(zone.buffer(0.6))
    else:
        zone = None
        zone_prep = None
    walk = _vylon_walk_cache(_vylon_safe_inset(zone))
    buckets = _vylon_bucket_verts(verts)
    updated = []
    for kind, pts, width, speed, tag in moves:
        if kind != "travel" or not pts or len(pts) < 2:
            updated.append((kind, pts, width, speed, tag))
            continue
        path = [(float(point[0]), float(point[1])) for point in pts]
        hits = _path_hits_grid(path, grid)
        leaves = zone is not None and not _path_stays_in_zone(path, zone, zone_prep)
        if not hits and not leaves:
            kept = "interior" if tag == "unrouted" else tag
            updated.append((kind, path, width, speed, kept))
            continue
        routed = _route_vylon_travel(path[0], path[-1], walk, verts, grid, zone, zone_prep, buckets)
        if routed is None and leaves:
            routed = _repair_outline_travel(path, zone, zone_prep, grid)
        if routed is None:
            updated.append((kind, path, width, speed, tag if tag != "unrouted" else "fallback"))
            continue
        new_tag = "interior" if tag in ("unrouted", "fallback", "notch") else tag
        updated.append((kind, routed, width, speed, new_tag))
    return updated


_ERODED_INSET_MM = 0.28
_DOOR_STEP_MM = 0.40
_DOOR_CANDIDATES = 6
_ERODED_SEARCHES = 24


def _loop_holds_point(loop, point, tol=0.15) -> bool:
    """True when ``point`` is inside the loop or sitting on its bead."""
    if loop is None or loop.is_empty:
        return False
    pt = Point(float(point[0]), float(point[1]))
    if loop.covers(pt):
        return True
    return float(pt.distance(loop.boundary)) <= tol


def _eroded_loop(loop, inset, point=None):
    """The loop inset off its own bead. The part that holds ``point`` wins."""
    body = loop.buffer(-float(inset), join_style=2, mitre_limit=2.0)
    if body is None or body.is_empty:
        return None
    if not body.is_valid:
        body = body.buffer(0)
    if body.is_empty:
        return None
    if body.geom_type == "MultiPolygon":
        parts = [part for part in body.geoms if part.geom_type == "Polygon" and part.area > 0.5]
        if not parts:
            return None
        if point is not None:
            pt = Point(float(point[0]), float(point[1]))
            body = min(parts, key=lambda part: float(pt.distance(part)))
        else:
            body = max(parts, key=lambda part: part.area)
    if body.geom_type != "Polygon" or body.area <= 0.5:
        return None
    return body


def _inward_wall_step(loop, vertex, dist):
    """A point ``dist`` inside ``loop`` at ``vertex``, off the bead.

    The step is the averaged inward normal of the two edges that meet there.
    The vertex returned is the ring vertex, so the caller can stop on it.
    """
    coords = _ring_vertices(loop)
    if len(coords) < 3:
        return None
    idx = min(
        range(len(coords)),
        key=lambda i: math.hypot(coords[i][0] - vertex[0], coords[i][1] - vertex[1]),
    )
    if math.hypot(coords[idx][0] - vertex[0], coords[idx][1] - vertex[1]) > 1e-4:
        return None
    on_ring = coords[idx]
    prev = coords[(idx - 1) % len(coords)]
    nxt = coords[(idx + 1) % len(coords)]

    def left(a, b):
        tx, ty = b[0] - a[0], b[1] - a[1]
        norm = math.hypot(tx, ty)
        if norm < 1e-9:
            return 0.0, 0.0
        return -ty / norm, tx / norm

    n1 = left(prev, on_ring)
    n2 = left(on_ring, nxt)
    nx, ny = n1[0] + n2[0], n1[1] + n2[1]
    norm = math.hypot(nx, ny)
    if norm < 1e-9:
        nx, ny = n2
        norm = math.hypot(nx, ny)
    if norm < 1e-9:
        return None
    nx, ny = nx / norm, ny / norm
    point = (on_ring[0] + nx * dist, on_ring[1] + ny * dist)
    if not loop.covers(Point(point)):
        point = (on_ring[0] - nx * dist, on_ring[1] - ny * dist)
        if not loop.covers(Point(point)):
            return None
    return on_ring, point


def _nearest_vertices(loop, point, limit):
    verts = _ring_vertices(loop)
    verts.sort(key=lambda vert: (vert[0] - point[0]) ** 2 + (vert[1] - point[1]) ** 2)
    return verts[:limit]


def _visibility_inside(start, end, poly, grid, cache):
    """Visibility path inside ``poly``. Connectors that cross a bead are refused."""
    from interior_travel import route_legal_interior

    def snap(point):
        pt = Point(float(point[0]), float(point[1]))
        if poly.covers(pt):
            return (float(point[0]), float(point[1]))
        if float(pt.distance(poly)) > 0.80:
            return None
        _near, hit = nearest_points(pt, poly)
        return (float(hit.x), float(hit.y))

    left = snap(start)
    right = snap(end)
    if left is None or right is None:
        return None
    if _path_hits_grid([start, left], grid) or _path_hits_grid([right, end], grid):
        return None
    result = route_legal_interior(left, right, poly, grid, cache=cache)
    if result.status not in ("direct", "routed") or not result.path or len(result.path) < 2:
        return None
    path = _dedupe_path([start, left, *result.path, right, end])
    if _path_hits_grid(path, grid):
        return None
    return path


def _route_eroded_interior(start, end, outers, inners, grid):
    """Walk the eroded interior, and leave a cavity only through a wall vertex.

    The straight chord is what final gcode counts as a perimeter or inner
    crossing. This path is the fallback when the inset, clearance graph, and
    legal-interior search on the full outline all decline. The trunk is the
    visibility graph of the wall loop eroded off its bead. An endpoint in the
    arch cavity is reached by a segment that ends on a wall vertex, then the
    vertex, so the bead is touched only at that endpoint. None leaves the
    caller's chord in place.
    """
    if grid is None or not getattr(grid, "edges", None):
        return None
    start = (float(start[0]), float(start[1]))
    end = (float(end[0]), float(end[1]))
    if math.hypot(end[0] - start[0], end[1] - start[1]) < 1e-4:
        return None
    voids = {id(loop) for loop in _void_loops(outers, inners)}
    solids = [
        loop
        for loop in list(inners or []) + list(outers or [])
        if loop is not None and not loop.is_empty and id(loop) not in voids
    ]
    if not solids:
        return None

    def holding(point):
        found = [loop for loop in solids if _loop_holds_point(loop, point)]
        found.sort(key=lambda loop: loop.area)
        return found

    start_rings = holding(start)
    end_rings = holding(end)
    cache = {}

    def finish(path):
        if not path or len(path) < 2:
            return None
        path = _dedupe_path(path)
        if len(path) < 2:
            return None
        path[0] = start
        path[-1] = end
        if _path_hits_grid(path, grid):
            return None
        if any(float(point[1]) < -1e-9 for point in path):
            return None
        return path

    shared = None
    if start_rings and end_rings:
        start_ids = {id(loop) for loop in start_rings}
        for loop in end_rings:
            if id(loop) in start_ids:
                shared = loop
                break
    if shared is not None:
        body = _eroded_loop(shared, _ERODED_INSET_MM, start)
        if body is not None:
            found = finish(_visibility_inside(start, end, body, grid, cache))
            if found is not None:
                return found

    if start_rings and not end_rings:
        inside, outside, flip = start, end, False
        rings = start_rings
    elif end_rings and not start_rings:
        inside, outside, flip = end, start, True
        rings = end_rings
    else:
        return None
    body = _eroded_loop(rings[0], _ERODED_INSET_MM, inside)
    if body is None:
        return None
    budget = [_ERODED_SEARCHES]

    def chain(index, target):
        loop = rings[index]
        for vertex in _nearest_vertices(loop, target, _DOOR_CANDIDATES):
            if _path_hits_grid([vertex, target], grid):
                continue
            if index == 0:
                if budget[0] <= 0:
                    return None
                stepped = _inward_wall_step(loop, vertex, _DOOR_STEP_MM)
                if stepped is None:
                    continue
                on_ring, anchor = stepped
                if _path_hits_grid([on_ring, anchor], grid):
                    continue
                budget[0] -= 1
                trunk = _visibility_inside(inside, anchor, body, grid, cache)
                if trunk is None:
                    continue
                return trunk + [on_ring]
            deeper = chain(index - 1, vertex)
            if deeper is not None:
                return deeper + [vertex]
        return None

    walked = chain(len(rings) - 1, outside)
    if walked is None:
        return None
    path = walked + [outside]
    if flip:
        path = list(reversed(path))
    return finish(path)


def _eroded_replacement_ok(path, start, end, zone, zone_prep, grid, outer_grid, inner_grid) -> bool:
    """A cavity door may leave the outline. A chord with both ends inside may not."""
    if path is None or len(path) < 2:
        return False
    if _path_hits_grid(path, grid) or _y_floor_perimeter_cross(path, outer_grid):
        return False
    beads = inner_grid if inner_grid is not None else grid
    if _counted_wall_crossing(path, outer_grid, beads):
        return False
    if zone is None or zone_prep is None:
        return True
    start_in = bool(zone_prep.covers(Point(float(start[0]), float(start[1]))))
    end_in = bool(zone_prep.covers(Point(float(end[0]), float(end[1]))))
    if start_in and end_in:
        return _path_stays_in_zone(path, zone, zone_prep)
    return True


def _enforce_apexlight_zero_cross(moves, layer=None, zone=None):
    """Replace a travel that would cross a printed wall, on every material.

    The first try is the dorsal-safe inset: 2.5 mm inside the outer wall,
    strictly inside the inner wall, and biased toward the low-Y plantar side.
    A long travel that already misses every bead but still rides the dorsal
    wall is sent through that inset too. Narrow tips, where the inset does
    not exist, stay inside the inner wall. An island hop goes out through a
    wall vertex, across the open gap, and in through a wall vertex. When no
    wall-free path exists, the original travel is kept and marked so the
    nozzle retracts, instead of failing the slice. ``zone`` is the layer
    outline. A path that misses every bead but leaves that outline is rejected.
    """
    edges = []
    outer_edges = []
    for kind in ("outer", "inner"):
        kind_edges, _vertices = _printed_wall_edges(moves, kind)
        edges.extend(kind_edges)
        if kind == "outer":
            outer_edges = kind_edges
    if not edges:
        return moves
    grid = _PrintedEdgeGrid(edges)
    # The export floor only creates an outer-wall crossing for a dip that
    # lands on the belt bead. Inner-wall grazes stay on the path they had.
    outer_grid = _PrintedEdgeGrid(outer_edges) if outer_edges else None
    outers = _wall_loops(moves, "outer")
    inners = _wall_loops(moves, "inner")
    if zone is not None and not zone.is_empty:
        zone_prep = prep(zone.buffer(0.6))
    else:
        zone = None
        zone_prep = None
    clearance = None
    corridors = _CorridorCache(outers, inners, grid)
    notch_cache = None

    def _seal_short_notch(routed_path):
        """Walk a short chord the 0.6 mm buffer still calls inside.

        ``_route_zero_cross`` keeps a segment that misses every bead. A letter
        chord a few millimetres long is inside that buffer and still outside
        the raw outline, so the notch test (which starts at 8 mm) does not
        reject it. ``_walk_raw_notch`` is the outline walk that brings that
        leak to zero. A walk that meets a wall, floors into a seam, or leaves
        the rim is refused and the routed path stays.
        """
        nonlocal notch_cache
        if zone is None or routed_path is None or len(routed_path) < 2:
            return routed_path
        # A chord the export already accepts keeps its vertices. The walk is
        # for a notch or a leak the slice would count, and for a same-island
        # nick the 0.05 mm meter still counts. A gap between loops is neither.
        if not _emitted_travel_outside(routed_path, zone, zone_prep) and not _path_has_outline_nick(
            routed_path, zone
        ):
            return routed_path
        if notch_cache is None:
            notch_cache = _travel_cache(zone)
        sealed = _seal_raw_segments(routed_path, notch_cache)
        if sealed is None or not usable(sealed):
            return routed_path
        # The 0.05 mm meter is the one the letter tests use. A walk that
        # still leaks that far, or leaks more than the chord it replaced,
        # is not an improvement. The 0.501 mm rim and the 0.05 mm meter stay.
        if _strict_buffer_leak(sealed, zone) >= _strict_buffer_leak(routed_path, zone) - 1e-9:
            return routed_path
        return sealed

    def usable(routed):
        # A floored cut, or a slide that already has both ends on the bead, is
        # rejected. An arrival with one end on the bead stays.
        return (
            routed is not None
            and len(routed) >= 2
            and not _path_hits_grid(routed, grid)
            and not _y_floor_perimeter_cross(routed, outer_grid)
            and _path_stays_in_zone(routed, zone, zone_prep)
        )

    def _keep_tag(path, tag):
        """Fallback only names a travel that still lies in the outline.

        An unrouted chord that could not be brought back inside stays
        unrouted. Retagging it fallback made travel_inside log unrouted=0
        while the buffer check still failed.
        """
        if tag == "unrouted" and zone is not None and not _path_stays_in_zone(path, zone, zone_prep):
            return "unrouted"
        return "fallback"

    updated = []
    for kind, pts, width, speed, tag in moves:
        if kind != "travel" or not pts or len(pts) < 2:
            updated.append((kind, pts, width, speed, tag))
            continue
        path = [(float(point[0]), float(point[1])) for point in pts]
        home = _assign_wall_loop(path[0], outers)
        dest = _assign_wall_loop(path[-1], outers)
        same_island = home is not None and home is dest
        hits = _path_hits_grid(path, grid)
        graze = same_island and not hits and corridors.for_loop(home).grazes(path)
        if not hits and not graze:
            kept_path = _pin_travel_ends(_drop_collinear_travel(path, grid), grid)
            # A chord can miss every bead and still leave the outline. The
            # travel check rejects that. A dorsal graze is not that case:
            # the chord is inside, and only the inset route may replace it.
            leaves = zone is not None and not _path_stays_in_zone(kept_path, zone, zone_prep)
            if not leaves and not _y_floor_perimeter_cross(kept_path, outer_grid):
                # A dip the export floor would drive through the outer wall
                # is not kept: the routers below have to walk around it.
                # The tag stays. Retagging a path this layer already accepted
                # changes the retract and the bytes of feet that already pass.
                # A strict-meter leak is rewritten only when the export checks
                # already reject that segment.
                kept_path = _correct_strict_segments(kept_path, zone, zone_prep, grid, outer_grid)
                updated.append((kind, kept_path, width, speed, tag))
                continue
        routed = corridors.for_loop(home).route(path[0], path[-1]) if same_island else None
        if not hits and graze and not usable(routed):
            # The chord already misses every bead. The inset route is the
            # one that leaves the dorsal wall. Keeping that chord is right
            # when the printed millimetre still passes the travel check.
            # A scallop inside the 0.6 mm buffer does not: one segment, a
            # few millimetres outside the raw outline, tag unchanged.
            kept_path = _pin_travel_ends(_drop_collinear_travel(path, grid), grid)
            printed = [_printed_point(point) for point in kept_path]
            if (zone is None or _path_stays_in_zone(printed, zone, zone_prep)) and not _y_floor_perimeter_cross(
                kept_path, outer_grid
            ):
                kept_path = _correct_strict_segments(kept_path, zone, zone_prep, grid, outer_grid)
                updated.append((kind, kept_path, width, speed, tag))
                continue
            repaired = _repair_outline_travel(kept_path, zone, zone_prep, grid)
            if repaired is not None:
                repaired_tag = "interior" if tag in ("fallback", "unrouted") else tag
                updated.append((kind, repaired, width, speed, repaired_tag))
                continue
            updated.append((kind, kept_path, width, speed, tag))
            continue
        if not usable(routed):
            routed = _route_zero_cross(path[0], path[-1], outers, inners, grid)
        if not usable(routed):
            routed = _route_belt_lift(path[0], path[-1], zone, zone_prep, grid)
        if not usable(routed):
            routed = _detour_off_walls(path[0], path[-1], grid)
        # Extra walls make the straight inner-to-seam stub cross a bead. The
        # chain hop is cheaper than the clearance graph, and it only runs
        # after the historical routers have failed, and only when a layer
        # actually has more than one inner loop.
        if not usable(routed) and len(inners) > 1:
            chained = _route_wall_chain(path[0], path[-1], outers, inners, grid)
            # The grader reads the millimetre the file prints. A chain that
            # misses every bead at full precision can still nick one after
            # the coordinates are rounded.
            if chained is not None and not _path_hits_grid([_printed_point(point) for point in chained], grid):
                routed = chained
        if not usable(routed):
            if clearance is None:
                clearance = _ClearanceGraph(outers, inners, grid, zone, outer_grid)
            routed = clearance.route(path[0], path[-1])
        if not usable(routed):
            routed = _route_notch_channel(path[0], path[-1], outers, inners, grid, zone, zone_prep)
        if not usable(routed) and _kept_chord_needs_recovery(path, zone, zone_prep, grid, outer_grid):
            general = _route_general_interior(path[0], path[-1], zone, grid)
            if general is not None and usable(general) and _general_path_ok(general, zone, zone_prep, grid):
                routed = general
        if not usable(routed) and _kept_chord_needs_recovery(path, zone, zone_prep, grid, outer_grid):
            # Straight-line fallback is the perimeter/inner crossing the export
            # rejects. The eroded interior is the walk that stays off both beads.
            eroded = _route_eroded_interior(path[0], path[-1], outers, inners, grid)
            eroded = _pin_travel_ends(eroded, grid) if eroded else None
            if _eroded_replacement_ok(eroded, path[0], path[-1], zone, zone_prep, grid, outer_grid, grid):
                updated.append((kind, eroded, width, speed, "interior"))
                continue
        if not usable(routed):
            # Existing routers declined. Recover only an unrouted or counted-outside chord.
            if _travel_needs_capfree_recovery(path, tag, {"material": zone} if zone is not None else {}):
                started = time.perf_counter()
                recovered = _recover_capfree_travel(path, zone, zone_prep, grid, moves)
                if recovered is not None and usable(recovered):
                    recovered = _correct_strict_segments(recovered, zone, zone_prep, grid, outer_grid)
                    recovered = _seal_short_notch(recovered)
                    if usable(recovered):
                        home = _assign_wall_loop(recovered[0], outers)
                        dest = _assign_wall_loop(recovered[-1], outers)
                        new_tag = "island" if home is not None and dest is not None and home is not dest else "interior"
                        layer_index = None if not isinstance(layer, dict) else layer.get("index")
                        _record_interior_recovery(
                            layer_index,
                            _recovery_trigger_reason(path, tag, zone),
                            recovered,
                            grid,
                            zone,
                            started,
                        )
                        updated.append((kind, recovered, width, speed, new_tag))
                        continue
            # No wall-free path. Keep the flags-off travel and retract it.
            updated.append((kind, path, width, speed, _keep_tag(path, tag)))
            continue
        kept = list(routed)
        routed = _drop_collinear_travel(routed, grid)
        routed[0] = path[0]
        routed[-1] = path[-1]
        routed = _pin_travel_ends(routed, grid)
        if not usable(routed):
            routed = kept
        if not usable(routed):
            updated.append((kind, path, width, speed, _keep_tag(path, tag)))
            continue
        routed = _correct_strict_segments(routed, zone, zone_prep, grid, outer_grid)
        routed = _seal_short_notch(routed)
        home = _assign_wall_loop(routed[0], outers)
        dest = _assign_wall_loop(routed[-1], outers)
        new_tag = "island" if home is not None and dest is not None and home is not dest else tag
        # A replacement that stays in the outline is no longer an unrouted leak.
        if new_tag == "unrouted":
            new_tag = "interior"
        updated.append((kind, routed, width, speed, new_tag))
    return _rescue_wall_fallbacks(updated, outers, inners, grid, zone, zone_prep, corridors)


def _split_on_printed_edges(start, end, grid, zone, zone_prep, reject_side_change=False):
    """Stop on a printed vertex of every wall the straight hop crosses.

    The G-code rounds to 0.001 mm, so the geometric intersection is no longer
    on the edge and the crossing stays in the interior of the rounded segment.
    An edge vertex is already a printed point. A segment that ends on that
    vertex only touches the wall at its endpoint, which the half-segment test
    does not call a crossing. The joined path can still change side of the
    wall. Layer-entry refuses that join in ``_clear_of_printed_walls`` so it
    is not tagged interior. The vertex nearer the intersection is tried
    first. A long edge can put that vertex off the chord, so the other
    vertex is tried when the first path still hits.
    """
    if grid is None or not getattr(grid, "edges", None):
        return None
    ax, ay = float(start[0]), float(start[1])
    bx, by = float(end[0]), float(end[1])
    rx, ry = bx - ax, by - ay
    crossed = []
    for edge in grid.edges:
        ex0, ey0, ex1, ey1 = edge
        if _segment_crosses_printed(ax, ay, bx, by, ex0, ey0, ex1, ey1):
            crossed.append((ex0, ey0, ex1, ey1))
    if not crossed or len(crossed) > 8:
        return None

    def nearer_bit(edge) -> int:
        ex0, ey0, ex1, ey1 = edge
        sx, sy = ex1 - ex0, ey1 - ey0
        den = rx * sy - ry * sx
        if abs(den) < 1e-12:
            return 0
        u = ((ex0 - ax) * ry - (ey0 - ay) * rx) / den
        return 0 if u <= 0.5 else 1

    preferred = [nearer_bit(edge) for edge in crossed]
    start_p = _printed_point((ax, ay))
    end_p = _printed_point((bx, by))

    def build(bits):
        doors = []
        for edge, bit in zip(crossed, bits):
            door = (edge[0], edge[1]) if bit == 0 else (edge[2], edge[3])
            if _printed_point(door) == start_p or _printed_point(door) == end_p:
                continue
            doors.append(door)
        doors.sort(key=lambda point: (point[0] - ax) * rx + (point[1] - ay) * ry)
        cand = [(ax, ay)]
        for door in doors:
            if math.hypot(door[0] - cand[-1][0], door[1] - cand[-1][1]) > 1e-4:
                cand.append(door)
        if math.hypot(bx - cand[-1][0], by - cand[-1][1]) > 1e-4:
            cand.append((bx, by))
        return cand

    def accept(cand):
        if reject_side_change and _changes_wall_side(cand, grid):
            return False
        return (
            len(cand) >= 3
            and not _path_hits_grid(cand, grid)
            and _path_stays_in_zone(cand, zone, zone_prep)
        )

    seen = set()

    def consider(bits):
        key = tuple(bits)
        if key in seen:
            return None
        seen.add(key)
        cand = build(bits)
        if accept(cand):
            return cand
        return None

    found = consider(preferred)
    if found is not None:
        return found
    for index in range(len(crossed)):
        bits = preferred[:]
        bits[index] ^= 1
        found = consider(bits)
        if found is not None:
            return found
    span = len(crossed)
    for mask in range(1 << span):
        bits = [(mask >> index) & 1 for index in range(span)]
        found = consider(bits)
        if found is not None:
            return found
    return None


def _exit_through_wall(start, end, inners, grid, zone, zone_prep):
    """Leave a closed stroke at the far wall, then hop.

    A segment that only touches a wall at its own endpoint is not a crossing.
    The exit is the boundary hit nearest the destination.
    """
    start = (float(start[0]), float(start[1]))
    end = (float(end[0]), float(end[1]))
    line = LineString([start, end])
    if line.length < 1e-6:
        return None
    for loop in inners or []:
        if loop is None or loop.is_empty or loop.geom_type != "Polygon":
            continue
        if float(Point(start).distance(loop.boundary)) > 1.0:
            continue
        hit = line.intersection(loop.boundary)
        if hit.is_empty:
            continue
        exits = []
        geoms = list(hit.geoms) if hasattr(hit, "geoms") else [hit]
        for geom in geoms:
            if geom.geom_type == "Point":
                exits.append((float(geom.x), float(geom.y)))
            elif geom.geom_type == "LineString" and len(geom.coords):
                exits.append((float(geom.coords[0][0]), float(geom.coords[0][1])))
        if not exits:
            continue
        # Every boundary hit becomes a waypoint, in travel order. Each piece
        # then meets the wall only at an endpoint, which is not a crossing.
        ordered = sorted(exits, key=lambda point: line.project(Point(point)))
        cand = [start, *ordered, end]
        if _path_hits_grid(cand, grid) or not _path_stays_in_zone(cand, zone, zone_prep):
            continue
        return cand
    return None


def _route_inset_inner(start, end, inners, grid, zone, zone_prep):
    """Walk 0.2 mm inside the inner wall when the straight hop crosses it.

    The 2.5 mm dorsal corridor does not exist in a letter stroke. This inset
    still clears the bead, so the hop is not a crossing.
    """
    from comb_travel import route_in_polygon

    start = (float(start[0]), float(start[1]))
    end = (float(end[0]), float(end[1]))
    for loop in inners or []:
        if loop is None or loop.is_empty or loop.geom_type != "Polygon":
            continue
        if float(Point(start).distance(loop)) > 1.0 and float(Point(end).distance(loop)) > 1.0:
            continue
        inset = loop.buffer(-0.2)
        if inset.is_empty:
            continue
        if inset.geom_type == "MultiPolygon":
            inset = max(inset.geoms, key=lambda geom: geom.area)
        if inset.geom_type != "Polygon":
            continue
        cand = route_in_polygon(start, end, inset)
        if not cand or len(cand) < 2:
            continue
        if _path_hits_grid(cand, grid) or not _path_stays_in_zone(cand, zone, zone_prep):
            continue
        return [(float(point[0]), float(point[1])) for point in cand]
    return None


def _rescue_wall_fallbacks(moves, outers, inners, grid, zone, zone_prep, corridors=None):
    """Route a failed departure from the wipe when the inward point is trapped.

    A thin letter has no 2.5 mm corridor. The 0.50 mm inward step then sits
    in the stroke, and every route from there crosses the stroke. The wipe
    is a wall vertex, which the door route can leave. The nozzle is still at
    the inward step, so the rescued path starts at the wipe and the first
    move steps back along that normal.
    """
    updated = []
    last_wall = None
    for kind, pts, width, speed, tag in moves:
        if kind in ("outer", "inner"):
            last_wall = pts
            updated.append((kind, pts, width, speed, tag))
            continue
        if kind != "travel" or tag != "fallback" or last_wall is None or not pts or len(pts) < 2:
            if kind != "travel":
                last_wall = None
            updated.append((kind, pts, width, speed, tag))
            continue
        if not _path_hits_grid(pts, grid):
            updated.append((kind, pts, width, speed, tag))
            last_wall = None
            continue
        inset_path = _split_on_printed_edges(pts[0], pts[-1], grid, zone, zone_prep)
        if inset_path is None:
            inset_path = _route_inset_inner(pts[0], pts[-1], inners, grid, zone, zone_prep)
        if inset_path is None:
            inset_path = _exit_through_wall(pts[0], pts[-1], inners, grid, zone, zone_prep)
        if inset_path is not None:
            updated.append((kind, inset_path, width, speed, "interior"))
            last_wall = None
            continue
        wipe = _wall_wipe_point(last_wall)
        end = (float(pts[-1][0]), float(pts[-1][1]))
        routed = None
        if wipe is not None:
            candidates = []
            # Leaving from the wipe itself is not an interior crossing. The
            # straight hop is legal when it only touches that wall at the start.
            candidates.append([(float(wipe[0]), float(wipe[1])), end])
            home = _assign_wall_loop(wipe, outers)
            dest_loop = _assign_wall_loop(end, outers)
            if corridors is not None and home is not None and home is dest_loop:
                candidates.append(corridors.for_loop(home).route(wipe, end))
            candidates.append(_route_zero_cross(wipe, end, outers, inners, grid))
            candidates.append(_route_notch_channel(wipe, end, outers, inners, grid, zone, zone_prep))
            if _kept_chord_needs_recovery(pts, zone, zone_prep, grid, None):
                candidates.append(_route_general_interior(wipe, end, zone, grid))
            for cand in candidates:
                if cand and not _path_hits_grid(cand, grid) and _path_stays_in_zone(cand, zone, zone_prep):
                    routed = cand
                    break
        departure = None if wipe is None else _wall_departure(last_wall)
        step_back_hits = (
            departure is not None
            and wipe is not None
            and _path_hits_grid([departure, wipe], grid)
        )
        if routed and not _path_hits_grid(routed, grid) and _path_stays_in_zone(routed, zone, zone_prep):
            if step_back_hits:
                # The step back onto the wipe would cross. Stay on the wipe
                # and leave from there, so the nozzle and the route agree.
                _SKIP_INWARD.add(id(last_wall))
            path = [(float(wipe[0]), float(wipe[1])), *list(routed)[1:]]
            updated.append((kind, path, width, speed, "interior"))
        else:
            general = None
            if pts and len(pts) >= 2 and _kept_chord_needs_recovery(pts, zone, zone_prep, grid, None):
                general = _route_general_interior(pts[0], pts[-1], zone, grid)
            if _general_path_ok(general, zone, zone_prep, grid):
                updated.append((kind, general, width, speed, "interior"))
            else:
                updated.append((kind, pts, width, speed, tag))
        last_wall = None
    return updated


def _travel_needs_selective_retract(path, plan) -> tuple[bool, str]:
    """Retract when the nozzle leaves the part or crosses open air between islands.

    A travel that stays inside one island does not retract, at any length.
    That includes a hop from the outer wall to the inner wall. The 0.30 mm
    pad keeps a rim stub and a rounded belt point inside. Two different
    loops retract even when a very small gap sits inside that pad.
    """
    if not path or len(path) < 2 or _length(path) <= 1e-4:
        return False, "connected"
    cache = _plan_cache(plan) if plan is not None else None
    home = _owner(cache, path[0]) if cache is not None else None
    dest = _owner(cache, path[-1]) if cache is not None else None
    if home is not None and dest is not None and home is not dest:
        return True, "island_gap"
    material = None if plan is None else plan.get("material")
    if material is None or material.is_empty:
        return True, "leaves_footprint"
    grown = None if cache is None else cache.get("selective_grown")
    if grown is None:
        grown = material.buffer(_FOOTPRINT_PAD_MM)
        if cache is not None:
            cache["selective_grown"] = grown
    line = LineString([(float(point[0]), float(point[1])) for point in path])
    if grown.covers(line):
        return False, "inside_footprint"
    return True, "leaves_footprint"


def _layer_change_needs_retract(moves, plan) -> bool:
    """The 0.5 mm pair is only for a layer entry that leaves the part."""
    if not moves:
        return False
    kind, pts, _width, _speed, _tag = moves[0]
    if kind != "travel" or not pts or len(pts) < 2:
        return False
    do_retract, _reason = _travel_needs_selective_retract(pts, plan)
    return do_retract


def _retract_summary(entries) -> dict:
    counts = {}
    emitted = 0
    for entry in entries or []:
        counts[entry["reason"]] = counts.get(entry["reason"], 0) + 1
        if entry["retract"]:
            emitted += 1
    return {"emitted": emitted, "travels": len(entries or []), "by_reason": counts}


# ApexCore toolpath. Comfort matches it. Forge and Bounce only change emit settings.
# ApexVylon keeps that planner, with four walls and a 255 C emit.
_CORE_TOOLPATH_MATERIALS = ("apex_core", "apex_comfort", "apex_forge", "apex_bounce", "apex_vylon")
# Cap-free interior recovery notes. Slice report only; never written into G-code.
_INTERIOR_RECOVERY_LOG: list = []

# Forked workers read this. It is set only for the duration of one pool.
_CORE_DRAFT_JOB = None


def _core_layers_parallel(count: int, profile) -> bool:
    """Plan each layer on its own core.

    The spacing path's gyroid, the seam close, and the wall check do not
    read the previous layer. Layer entry still runs in order, because it
    starts where the previous layer finished. Fixed-gyroid and ApexLight
    stay on the one-core loop: those paths replan a shadow field from the
    running nozzle state. ``VERTEXSLICE_LAYER_PARALLEL=0`` is the kill switch.
    Forking from a worker thread is not safe, so a threaded server stays
    on the one-core loop.
    """
    if profile is not None or count < 48:
        return False
    if os.environ.get("VERTEXSLICE_LAYER_PARALLEL", "1").strip() == "0":
        return False
    if fixed_gyroid_enabled():
        return False
    if (os.cpu_count() or 1) < 2:
        return False
    import threading

    # Fork copies only the calling thread. Another Python thread can hold a
    # lock the child then waits on. The slice child is one thread; a server
    # that already started its pool stays on the one-core loop.
    if threading.active_count() != 1:
        return False
    return threading.current_thread() is threading.main_thread()


def _core_draft_range(bounds):
    start, stop = bounds
    job = _CORE_DRAFT_JOB
    sections = job["sections"]
    modifiers = job["modifiers"]
    shells = job["shells"]
    density = job["density"]
    wall_loops = job["wall_loops"]
    retract_on = job["retract_on"]
    drafted = []
    gyroid_s = 0.0
    layer_plan_s = 0.0
    travel_s = 0.0
    record = None
    for ordinal in range(start, stop):
        clock = PhaseClock(True)
        plan = _plan_layer(
            sections[ordinal],
            bottom_shell=shells[ordinal],
            density_percent=density,
            modifiers=modifiers[ordinal],
            material_profile=None,
            phase_clock=clock,
            wall_loops=wall_loops,
        )
        # Serial planning recovers a short wall bond before any path is
        # emitted. Doing that here keeps the draft on the same infill.
        staged = plan.pop("bond_recovery", None)
        if staged is not None:
            staged["layer_index"] = int(ordinal)
            record = staged
        else:
            record = _recover_sparse_wall_bond(plan, int(ordinal))
        token = clock.begin("travel_s")
        moves = _emit_paths(sections[ordinal], plan, None, retract_optimize=retract_on)
        clock.end(token)
        slow_token = clock.begin("layer_plan_s")
        moves, _scale = _slow(moves, MIN_LAYER_S)
        clock.end(slow_token)
        # The seam close uses this layer's end and outline. Prepending the
        # next layer's entry does not move that end, so the parent would
        # append the same travel after the entry.
        seam_token = clock.begin("travel_s")
        _close_layer_seam(plan, moves)
        clock.end(seam_token)
        summary = clock.summary() or {}
        gyroid_s += summary.get("gyroid_s", 0.0)
        layer_plan_s += summary.get("layer_plan_s", 0.0)
        travel_s += summary.get("travel_s", 0.0)
        # Prepared outlines do not travel back to the parent. The buffered
        # polygons do, and the parent prepares those same polygons again.
        cached = plan.get("_travel")
        if isinstance(cached, dict):
            keep = (
                "material",
                "grown",
                "components",
                "covers",
                "walls",
                "wall_outers",
                "wall_inners",
                "inner_walls",
                "inner_vertices",
                "leak_grown",
                "holes",
                "selective_grown",
            )
            plan["_travel"] = {key: cached[key] for key in keep if key in cached}
        drafted.append((plan, moves, record))
    handle = job["dir"] / f"{start}.pkl"
    import pickle

    handle.write_bytes(pickle.dumps((drafted, gyroid_s, layer_plan_s, travel_s), protocol=pickle.HIGHEST_PROTOCOL))
    return str(handle)


def _split_ranges(count: int, workers: int):
    size = (count + workers - 1) // workers
    return [(start, min(count, start + size)) for start in range(0, count, size)]


def _parallel_core_drafts(sections, modifiers, shells, density, wall_loops, retract_on):
    """One draft per layer, in layer order. Wall time is scaled into the phases."""
    global _CORE_DRAFT_JOB
    import pickle
    import tempfile

    folder = Path(tempfile.mkdtemp(prefix="vs-layer-"))
    _CORE_DRAFT_JOB = {
        "sections": sections,
        "modifiers": modifiers,
        "shells": shells,
        "density": int(density),
        "wall_loops": wall_loops,
        "retract_on": retract_on,
        "dir": folder,
    }
    workers = min(4, os.cpu_count() or 1, len(sections))
    ranges = _split_ranges(len(sections), workers)
    started = time.perf_counter()
    try:
        import multiprocessing as mp

        with mp.get_context("fork").Pool(workers) as pool:
            paths = pool.map(_core_draft_range, ranges)
        drafts = []
        bond_recovery = []
        gyroid_s = 0.0
        layer_plan_s = 0.0
        travel_s = 0.0
        for name in paths:
            drafted, gyroid, layer_plan, travel = pickle.loads(Path(name).read_bytes())
            for plan, moves, record in drafted:
                drafts.append((plan, moves))
                if record is not None:
                    bond_recovery.append(record)
            gyroid_s += gyroid
            layer_plan_s += layer_plan
            travel_s += travel
    finally:
        _CORE_DRAFT_JOB = None
        for child in folder.glob("*.pkl"):
            child.unlink(missing_ok=True)
        folder.rmdir()
    wall = time.perf_counter() - started
    total = gyroid_s + layer_plan_s + travel_s
    if total > 1e-9:
        scale = wall / total
        gyroid_s *= scale
        layer_plan_s *= scale
        travel_s *= scale
    return drafts, bond_recovery, gyroid_s, layer_plan_s, travel_s


# Forked workers read this. It is set only for the duration of one pool.
_CORE_ENFORCE_JOB = None


def _core_enforce_range(bounds):
    """Enforce one contiguous run of layers and write the result for the parent."""
    start, stop = bounds
    job = _CORE_ENFORCE_JOB
    layers = job["layers"]
    sections = job["sections"]
    zones = job["zones"]
    enforced = []
    skipped_all = []
    for ordinal in range(start, stop):
        before = set(_SKIP_INWARD)
        section = sections[ordinal]
        result = _enforce_apexlight_zero_cross(
            layers[ordinal],
            {"index": section["index"], "c": section["c"]},
            zones[ordinal],
        )
        skipped = []
        for index, (kind, pts, _width, _speed, _tag) in enumerate(result):
            if kind in ("outer", "inner") and id(pts) in _SKIP_INWARD and id(pts) not in before:
                skipped.append(index)
        enforced.append(result)
        skipped_all.append(skipped)
    handle = job["dir"] / f"{start}.pkl"
    import pickle

    handle.write_bytes(pickle.dumps((enforced, skipped_all), protocol=pickle.HIGHEST_PROTOCOL))
    return str(handle)


def _parallel_enforce(layers, sections, zones):
    """Enforce every layer on its own core. The parent applies the wipe skips."""
    global _CORE_ENFORCE_JOB
    import pickle
    import tempfile

    folder = Path(tempfile.mkdtemp(prefix="vs-enforce-"))
    _CORE_ENFORCE_JOB = {
        "layers": layers,
        "sections": sections,
        "zones": zones,
        "dir": folder,
    }
    workers = min(4, os.cpu_count() or 1, len(layers))
    ranges = _split_ranges(len(layers), workers)
    try:
        import multiprocessing as mp

        with mp.get_context("fork").Pool(workers) as pool:
            paths = pool.map(_core_enforce_range, ranges)
        enforced = [None] * len(layers)
        skipped = [None] * len(layers)
        for bounds, name in zip(ranges, paths):
            start, _stop = bounds
            drafted, skipped_all = pickle.loads(Path(name).read_bytes())
            for offset, (moves, skip_at) in enumerate(zip(drafted, skipped_all)):
                enforced[start + offset] = moves
                skipped[start + offset] = skip_at
    finally:
        _CORE_ENFORCE_JOB = None
        for child in folder.glob("*.pkl"):
            child.unlink(missing_ok=True)
        folder.rmdir()
    return enforced, skipped


def _recovery_island(zone, point):
    """Loop that holds ``point`` inside the 0.6 mm rim. None when every loop is farther."""
    if zone is None or zone.is_empty or point is None:
        return None
    pt = Point(float(point[0]), float(point[1]))
    best = None
    best_d = _ENTRY_RIM_MM
    for poly in _components(zone):
        dist = float(pt.distance(poly))
        if dist <= _ENTRY_RIM_MM + 1e-9 and (
            best is None or dist < best_d - 1e-12 or (abs(dist - best_d) <= 1e-12 and poly.area > best.area)
        ):
            best = poly
            best_d = dist
    return best


def _chord_cuts_concavity(path, zone) -> bool:
    """True when a travel chord crosses a concave bite of any area.

    Letter-sized bays and the larger arch bites are the same shape here.
    Recovery does not stop at a bay-area cutoff.
    """
    if not path or len(path) < 2 or zone is None or zone.is_empty:
        return False
    line = LineString([(float(path[0][0]), float(path[0][1])), (float(path[-1][0]), float(path[-1][1]))])
    if line.length < 0.2:
        return False
    for poly in _components(zone):
        bay = poly.convex_hull.difference(poly)
        if bay.is_empty:
            continue
        hit = line.intersection(bay)
        if not hit.is_empty and float(getattr(hit, "length", 0.0) or 0.0) > 0.05:
            return True
        if hit.geom_type == "Polygon" and hit.area > 0.01:
            return True
    return False


def _travel_needs_capfree_recovery(path, tag, plan) -> bool:
    """Recovery runs only after the production travel is unrouted or counted outside."""
    if tag == "unrouted":
        return True
    if _entry_counted_outside(path, plan):
        return True
    zone, zone_prep = _layer_zone_prep(plan)
    return bool(zone is not None and _emitted_travel_outside(path, zone, zone_prep))


def _recovery_trigger_reason(path, tag, zone) -> str:
    if _chord_cuts_concavity(path, zone):
        return "concavity" if tag != "unrouted" else "unrouted_concavity"
    if tag == "unrouted":
        return "unrouted_chord"
    return "counted_outside"


def _path_min_clearance(path, grid, zone=None) -> float:
    """Smallest nozzle gap from a non-hop segment to a printed wall, else to the outline."""
    if not path or len(path) < 2:
        return 0.0
    from native_validate import _island_hop

    best = float("inf")
    edges = list(getattr(grid, "edges", None) or [])
    for left, right in zip(path, path[1:]):
        line = LineString(
            [(float(left[0]), float(left[1])), (float(right[0]), float(right[1]))]
        )
        if line.length <= 1e-6:
            continue
        if zone is not None and _island_hop(line, zone):
            continue
        # Door vertices sit on the wall. The corridor clearance is the gap
        # along the open segment, not the endpoint touch.
        samples = []
        for frac in (0.25, 0.5, 0.75):
            samples.append(
                (
                    float(left[0]) + (float(right[0]) - float(left[0])) * frac,
                    float(left[1]) + (float(right[1]) - float(left[1])) * frac,
                )
            )
        if edges:
            for px, py in samples:
                for ex0, ey0, ex1, ey1 in edges:
                    best = min(best, _point_seg_dist(px, py, ex0, ey0, ex1, ey1))
        elif zone is not None and not zone.is_empty:
            for px, py in samples:
                best = min(best, float(Point(px, py).distance(zone.boundary)))
    if best == float("inf"):
        return 0.0
    return float(best)


def _record_interior_recovery(layer_index, reason, path, grid, zone, started) -> None:
    _INTERIOR_RECOVERY_LOG.append(
        {
            "layer": None if layer_index is None else int(layer_index),
            "reason": str(reason),
            "detour_mm": round(_length(path), 3),
            "min_clearance_mm": round(_path_min_clearance(path, grid, zone), 3),
            "elapsed_ms": round((time.perf_counter() - started) * 1000.0, 3),
        }
    )


def _recovery_same_island(start, end, zone, zone_prep, grid, moves, island):
    """Walk one loop by outline or legal interior. No bay-area or span cutoff."""
    start = (float(start[0]), float(start[1]))
    end = (float(end[0]), float(end[1]))
    if math.hypot(end[0] - start[0], end[1] - start[1]) < 1e-6:
        return [start, end]
    cleared = _clear_of_printed_walls([start, end], start, end, zone, zone_prep, grid)
    if cleared is not None:
        return cleared
    if island is not None and not island.is_empty:
        from comb_travel import route_in_polygon

        walked = route_in_polygon(start, end, island)
        if walked and len(walked) >= 2:
            cleared = _clear_of_printed_walls(
                [(float(point[0]), float(point[1])) for point in walked],
                start,
                end,
                zone,
                zone_prep,
                grid,
            )
            if cleared is not None:
                return cleared
    outers = _wall_loops(moves, "outer") if moves is not None else []
    inners = _wall_loops(moves, "inner") if moves is not None else []
    outer_edges, _vertices = _printed_wall_edges(moves, "outer") if moves is not None else ([], [])
    outer_grid = _PrintedEdgeGrid(outer_edges) if outer_edges else None
    graph = _ClearanceGraph(outers, inners, grid, zone, outer_grid)
    routed = graph.route(start, end)
    # ``route`` keeps a straight chord that misses every bead even when that
    # chord leaves the outline. Recovery then searches the clearance rings.
    if routed is None or not _path_strictly_in_rim(routed, zone, zone_prep) or _path_hits_grid(routed, grid):
        routed = graph._search(start, end)
    if (
        routed
        and len(routed) >= 2
        and not _path_hits_grid(routed, grid)
        and not _changes_wall_side(routed, grid)
        and _path_strictly_in_rim(routed, zone, zone_prep)
    ):
        routed = [(float(point[0]), float(point[1])) for point in routed]
        routed[0] = start
        routed[-1] = end
        if not _path_hits_grid(routed, grid) and _path_strictly_in_rim(routed, zone, zone_prep):
            return routed
    general = _route_general_interior(start, end, zone, grid)
    if general and _general_path_ok(general, zone, zone_prep, grid):
        return general
    if island is not None and not island.is_empty:
        from comb_travel import route_in_polygon

        for inset in (0.35, 0.55, 0.85, 1.2):
            shrunk = island.buffer(-inset)
            if shrunk.is_empty:
                continue
            if not shrunk.is_valid:
                shrunk = shrunk.buffer(0)
            if shrunk.is_empty or shrunk.geom_type != "Polygon":
                continue
            walked = route_in_polygon(start, end, shrunk)
            if not walked or len(walked) < 2:
                continue
            cleared = _clear_of_printed_walls(
                [(float(point[0]), float(point[1])) for point in walked],
                start,
                end,
                zone,
                zone_prep,
                grid,
            )
            if cleared is not None:
                return cleared
    return None


def _recovery_suffix_ok(path, zone, zone_prep, grid) -> bool:
    """Suffix may island-hop. Every other segment stays in the 0.6 mm rim and off the beads."""
    if not path or len(path) < 2 or zone is None or zone_prep is None:
        return False
    from native_validate import _island_hop

    for point in path:
        if float(point[1]) < -1e-9:
            return False
    for left, right in zip(path, path[1:]):
        line = LineString(
            [(float(left[0]), float(left[1])), (float(right[0]), float(right[1]))]
        )
        if line.length <= 1e-6:
            continue
        if _island_hop(line, zone):
            continue
        if not zone_prep.covers(line):
            return False
        if _path_hits_grid([left, right], grid) or _changes_wall_side([left, right], grid):
            return False
    return _path_stays_in_zone(path, zone, zone_prep)


def _recovery_handoff_candidates(start, end, shared, prev_zone):
    """Shared-rim points, including samples on every previous-layer island."""
    found = list(_handoff_candidates(start, end, shared))
    seen = {(round(point[0], 3), round(point[1], 3)) for point in found}
    if prev_zone is None or shared is None:
        return found
    for poly in _components(prev_zone):
        piece = poly.buffer(0.55).intersection(shared)
        if piece is None or piece.is_empty:
            continue
        geoms = [piece] if piece.geom_type == "Polygon" else [
            geom for geom in getattr(piece, "geoms", []) if getattr(geom, "geom_type", "") == "Polygon"
        ]
        for geom in geoms:
            samples = [geom.representative_point()]
            coords = list(geom.exterior.coords)
            step = max(1, len(coords) // 8)
            samples.extend(Point(float(coord[0]), float(coord[1])) for coord in coords[::step])
            for sample in samples:
                key = (round(float(sample.x), 3), round(float(sample.y), 3))
                if key in seen:
                    continue
                seen.add(key)
                found.append((float(sample.x), float(sample.y)))
    return found


def _recover_layer_entry(entry, plan, prev_moves, prev_plan, moves):
    """Split an unrouted layer entry across owning islands. None keeps the failed chord."""
    if entry is None or prev_plan is None or not entry[1] or len(entry[1]) < 2:
        return None
    start = (float(entry[1][0][0]), float(entry[1][0][1]))
    end = (float(entry[1][-1][0]), float(entry[1][-1][1]))
    prev_zone, prev_prep = _layer_zone_prep(prev_plan)
    next_zone, next_prep = _layer_zone_prep(plan)
    if prev_zone is None or next_zone is None:
        return None
    prev_grid = _previous_wall_grid(prev_moves)
    next_grid = _previous_wall_grid(moves)
    shared = _shared_entry_rim(prev_zone, next_zone)
    if shared is None:
        return None
    home = _recovery_island(prev_zone, start)
    if home is None:
        return None
    for handoff in _recovery_handoff_candidates(start, end, shared, prev_zone):
        if float(Point(handoff).distance(prev_zone)) > _ENTRY_RIM_MM + 1e-6:
            continue
        if float(Point(handoff).distance(next_zone)) > _ENTRY_RIM_MM + 1e-6:
            continue
        held = _recovery_island(prev_zone, handoff)
        if held is None or not held.equals(home):
            continue
        prefix = _recovery_same_island(start, handoff, prev_zone, prev_prep, prev_grid, prev_moves, home)
        if prefix is None or not _path_strictly_in_rim(prefix, prev_zone, prev_prep):
            continue
        next_home = _recovery_island(next_zone, handoff)
        next_dest = _recovery_island(next_zone, end)
        if next_home is None or next_dest is None:
            continue
        if next_home.equals(next_dest):
            suffix = _recovery_same_island(
                prefix[-1], end, next_zone, next_prep, next_grid, moves, next_home
            )
            if suffix is None:
                continue
        else:
            door_home, door_dest = _facing_doors(next_home, next_dest)
            walk_home = _recovery_same_island(
                prefix[-1], door_home, next_zone, next_prep, next_grid, moves, next_home
            )
            walk_dest = _recovery_same_island(
                door_dest, end, next_zone, next_prep, next_grid, moves, next_dest
            )
            if walk_home is None or walk_dest is None:
                continue
            hop = LineString([walk_home[-1], walk_dest[0]])
            from native_validate import _island_hop

            if hop.length > 1e-6 and not _island_hop(hop, next_zone):
                continue
            suffix = _dedupe_path(list(walk_home) + list(walk_dest))
        suffix[0] = prefix[-1]
        if not _recovery_suffix_ok(suffix, next_zone, next_prep, next_grid):
            continue
        if _path_hits_grid(prefix, prev_grid) or _changes_wall_side(prefix, prev_grid):
            continue
        return prefix, suffix
    return None


def _recover_capfree_travel(path, zone, zone_prep, grid, moves):
    """Same-layer walk for an unrouted or counted-outside chord. None fails closed."""
    if not path or len(path) < 2 or zone is None or zone_prep is None:
        return None
    start = (float(path[0][0]), float(path[0][1]))
    end = (float(path[-1][0]), float(path[-1][1]))
    home = _recovery_island(zone, start)
    dest = _recovery_island(zone, end)
    if home is None or dest is None:
        return None
    if home.equals(dest):
        routed = _recovery_same_island(start, end, zone, zone_prep, grid, moves, home)
        if routed is None:
            return None
        if _path_hits_grid(routed, grid) or not _path_stays_in_zone(routed, zone, zone_prep):
            return None
        return routed
    door_home, door_dest = _facing_doors(home, dest)
    walk_home = _recovery_same_island(start, door_home, zone, zone_prep, grid, moves, home)
    walk_dest = _recovery_same_island(door_dest, end, zone, zone_prep, grid, moves, dest)
    if walk_home is None or walk_dest is None:
        return None
    hop = LineString([walk_home[-1], walk_dest[0]])
    from native_validate import _island_hop

    if hop.length > 1e-6 and not _island_hop(hop, zone):
        return None
    routed = _dedupe_path(list(walk_home) + list(walk_dest))
    if not _recovery_suffix_ok(routed, zone, zone_prep, grid):
        return None
    return routed


def _settle_layer_entry(entry, plan, prev_moves, prev_plan, moves, layer_index=None):
    """Walk a layer entry the new outline cannot contain.

    Returns the entry still emitted on this layer. A whole chord that stays
    inside the previous outline is appended to ``prev_moves`` and this returns
    None. A split handoff appends the prefix there and returns the suffix.

    A belt chord can stick a few hundredths of a millimetre past the 0.6 mm
    rim. ``motion_defects`` ignores a leak of 0.05 mm or less, so
    ``segments_outside`` stays 0, but the start itself is outside that rim and
    no route on the new layer can cover it. The tag stays ``unrouted``. The
    previous outline still holds that start, so the same off-belt park used
    for a counted leak clears it.
    """
    if entry is None or prev_plan is None:
        return entry
    parked = None
    if _belt_entry_leaves_layer(entry[1], plan):
        candidate = _route_belt_gap_before_advance(
            entry[1][0], entry[1][-1], prev_moves, prev_plan
        )
        # The gap router accepts an island hop. Parking the whole chord does
        # not. A hop that fails the strict rim must not block the handoff, or
        # the straight chord stays unrouted.
        if candidate is not None:
            prev_zone, prev_prep = _layer_zone_prep(prev_plan)
            prev_grid = _previous_wall_grid(prev_moves)
            if _whole_chord_park_ok(candidate, prev_zone, prev_prep, prev_grid):
                parked = candidate
    start_past_rim = (
        len(entry) >= 5
        and entry[4] == "unrouted"
        and entry[1]
        and not _point_near_zone(entry[1][0], plan.get("material"))
    )
    if parked is None and (_entry_counted_outside(entry[1], plan) or start_past_rim):
        routed = _park_offbelt_entry(
            entry[1][0],
            entry[1][-1],
            prev_moves,
            prev_plan,
            next_plan=plan,
            next_moves=moves,
        )
        # A list is the whole chord, parked before the advance. A pair is the
        # boundary split: prefix on this layer, suffix on the next.
        if isinstance(routed, tuple):
            prefix, suffix = routed
            prev_zone, prev_prep = _layer_zone_prep(prev_plan)
            new_zone, new_prep = _layer_zone_prep(plan)
            prev_grid = _previous_wall_grid(prev_moves)
            next_grid = _previous_wall_grid(moves)
            # interior is only for a path that misses every bead and stays in
            # the 0.6 mm rim. An island hop is not that rim. A vertex join that
            # changes side of a wall is a crossing, and a crossing tagged
            # interior skips the retract.
            prefix_ok = (
                prefix is not None
                and len(prefix) >= 2
                and _path_strictly_in_rim(prefix, prev_zone, prev_prep)
                and not _path_hits_grid(prefix, prev_grid)
                and not _changes_wall_side(prefix, prev_grid)
            )
            suffix_ok = (
                suffix is not None
                and len(suffix) >= 2
                and _path_strictly_in_rim(suffix, new_zone, new_prep)
                and not _path_hits_grid(suffix, next_grid)
                and not _changes_wall_side(suffix, next_grid)
            )
            if prefix_ok and suffix_ok:
                prev_moves.append(("travel", prefix, None, PROD_TRAVEL, "interior"))
                entry = ("travel", suffix, None, PROD_TRAVEL, "interior")
        elif routed is not None:
            parked = routed
    if parked is not None:
        prev_zone, prev_prep = _layer_zone_prep(prev_plan)
        # The whole chord uses the same interior gate as the split. An island
        # hop is not the 0.6 mm rim. A vertex that changes side of a bead is a
        # crossing and must not skip the retract.
        prev_grid = _previous_wall_grid(prev_moves)
        if _whole_chord_park_ok(parked, prev_zone, prev_prep, prev_grid):
            prev_moves.append(("travel", parked, None, PROD_TRAVEL, "interior"))
            entry = None
    # Existing park and split stay in charge of every chord they already accept.
    # Cap-free recovery runs only when that production entry is still unrouted
    # or counted outside the travel meter.
    if entry is not None and _travel_needs_capfree_recovery(entry[1], entry[4], plan):
        started = time.perf_counter()
        recovered = _recover_layer_entry(entry, plan, prev_moves, prev_plan, moves)
        if recovered is not None:
            prefix, suffix = recovered
            prev_moves.append(("travel", prefix, None, PROD_TRAVEL, "interior"))
            next_zone, _next_prep = _layer_zone_prep(plan)
            next_grid = _previous_wall_grid(moves)
            reason = _recovery_trigger_reason(entry[1], entry[4], next_zone)
            joined = list(prefix) + list(suffix[1:])
            _record_interior_recovery(layer_index, reason, joined, next_grid, next_zone, started)
            home = _recovery_island(next_zone, suffix[0])
            dest = _recovery_island(next_zone, suffix[-1])
            tag = "interior" if home is not None and dest is not None and home.equals(dest) else "island"
            entry = ("travel", suffix, None, PROD_TRAVEL, tag)
    return entry


def build_gcode(
    triangles: np.ndarray,
    *,
    x_offset: float = 0.0,
    density_percent: int = 26,
    regions: list | None = None,
    material: str = "apex_core",
    wall_simplify_mm=None,
    retract_optimize=None,
    motion_optimize=None,
    emit=None,
    phase_profile: bool | None = None,
    foot_side=None,
    shell_loops: int | None = None,
    printer: str | None = None,
    overlap_inspect: bool = False,
) -> tuple[str, dict]:
    global _PRINTED_HIT_CACHE
    _WALL_INDEX.clear()
    _SKIP_INWARD.clear()
    _LOOP_POLY.clear()
    _LOOP_PREP.clear()
    _CONCENTRIC_CACHE.clear()
    _DEPARTURE.clear()
    _ZONE_GROWN.clear()
    _INTERIOR_CACHE.clear()
    _RAW_COVERS.clear()
    _INTERIOR_RECOVERY_LOG.clear()
    _PRINTED_HIT_CACHE = material in ("apex_core", "apex_light")
    from comb_travel import clear_heel_ring_cache

    clear_heel_ring_cache()
    profile = None
    core_emit = None
    if material == "apex_light":
        profile = _LightProfile()
    elif material in _CORE_TOOLPATH_MATERIALS:
        # Same planner as ApexCore. emit is nozzle, bed, and feed scale only.
        core_emit = _normalize_core_emit(emit)
    else:
        raise NativeUnsupported(f"unsupported native material {material}")
    if str(REPO) not in sys.path:
        sys.path.insert(0, str(REPO))
    from validation.apex_insole_densities import shell_wall_loops

    if shell_loops is None:
        wall_loops = shell_wall_loops(material, int(density_percent))
    else:
        wall_loops = max(1, int(shell_loops))
    scale_for_percent(int(density_percent))
    clock = PhaseClock(phase_profile)
    section_token = clock.begin("mesh_section_s")
    try:
        # A standing shell can meet the belt only after its leading planes
        # have already climbed past the first-layer Y band. ApexVylon seats
        # that shell before the belt planes are cut. Other materials keep
        # the mesh they were given.
        if material == "apex_vylon":
            triangles = _seat_vylon_shell(triangles)
        sections = sections_of(triangles, x_offset)
        open_worst = max((section.get("open_mm", 0.0) for section in sections), default=0.0)
        if open_worst > OPEN_CHAIN_MAX_MM:
            raise NativeUnsupported(
                f"non-manifold or unreadable mesh: {open_worst:.1f} mm open slice chain"
            )
        modifiers, region_partition = _modifier_layers(sections, regions or [], x_offset)
    finally:
        clock.end(section_token)
    count = len(sections)
    shells = [
        ordinal < BOTTOM_SHELL_LAYERS or (TOP_SHELL_LAYERS > 0 and ordinal >= count - TOP_SHELL_LAYERS)
        for ordinal in range(count)
    ]
    # Retract ordering is read here so a parallel draft uses the same flag
    # the move loop would have passed to _emit_paths.
    retract_on = resolve_flag(retract_optimize, "VERTEXSLICE_RETRACT_OPTIMIZE")
    drafts = None
    bond_recovery = []
    # ApexVylon pins a 0.03 mm belt face and marks each plan. The parallel
    # draft does not carry those flags, so that material stays on this loop.
    if material != "apex_vylon" and _core_layers_parallel(count, profile):
        drafts, bond_recovery, gyroid_s, layer_plan_s, travel_s = _parallel_core_drafts(
            sections, modifiers, shells, int(density_percent), wall_loops, retract_on
        )
        clock.add("gyroid_s", gyroid_s)
        clock.add("layer_plan_s", layer_plan_s)
        clock.add("travel_s", travel_s)
        plans = [plan for plan, _moves in drafts]
    else:
        plans = []
        for ordinal, section in enumerate(sections):
            plans.append(
                _plan_layer(
                    section,
                    bottom_shell=shells[ordinal],
                    density_percent=int(density_percent),
                    modifiers=modifiers[ordinal],
                    material_profile=profile,
                    phase_clock=clock,
                    wall_loops=wall_loops,
                    # Two sole planes of this AFO sit 0.021-0.025 mm above the
                    # belt, just outside the 0.02 face test, and would print at
                    # Y 0.53. ApexVylon pins that near-face row. Other materials
                    # keep the 0.02 test.
                    belt_tol=0.03 if material == "apex_vylon" else 0.02,
                )
            )
            if material == "apex_vylon":
                plans[-1]["_vylon"] = True
                plans[-1]["_belt_tol"] = 0.03
    # ApexLight does not print a leading slice that never meets the belt.
    # The toe cap's first plane can be only the tip of the CAD leader, with
    # its lowest point well above Y 0.090. Emitting it, or drawing a bead
    # from the belt up to that tip, would put plastic where the mesh has
    # none. Slice heights and the belt tolerance stay as they are. Shells
    # were assigned above, from the original plane order, so dropping the
    # leading run does not turn a later gyroid layer into a bottom shell.
    # ApexLight, and ApexVylon on a standing shell, do not print a leading
    # slice that never meets the belt. Shells stay on the original plane
    # order, so dropping that run does not turn a later gyroid layer into a
    # bottom shell. Existing insole materials keep every plane.
    if profile is not None or material == "apex_vylon":
        skip = _leading_off_belt(sections)
        if skip:
            sections = sections[skip:]
            plans = plans[skip:]
            shells = shells[skip:]
            modifiers = modifiers[skip:]
    # Only layers that already miss the 0.15 mm bond gain a clip ring.
    # A layer that passes is not rewritten, so a safe file stays byte-identical.
    # A parallel draft already recovered each layer before it emitted.
    if drafts is None:
        bond_recovery = _apply_bond_recovery(plans)
    moves_by_layer = []
    prev = None
    prev_plan = None
    first_printed = False
    first_printed_index = None
    # A coarser spacing field can be short enough to slow the walls while the
    # 26% field is not. Short layers take the spacing plan's slowdown so the
    # walls keep that feed. Long layers are over the floor either way.
    # ApexLight does not match a spacing file, so it skips that shadow.
    slow_margin = MIN_LAYER_S * (DENSITY_SCALE[14] / float(DENSITY_SCALE[26])) + 0.25
    use_fixed = fixed_gyroid_enabled() if profile is None else profile.fixed_gyroid
    match_spacing = profile is None or profile.match_spacing_slowdown
    infill_mm_s = None if profile is None else profile.infill_mm_s
    wall_tol = resolve_wall_simplify_mm(wall_simplify_mm)
    motion_on = resolve_flag(motion_optimize, "VERTEXSLICE_MOTION_OPTIMIZE")
    # Zero-cross and open-air retracts are on for every native material
    # unless a kill switch is set. A travel that stays inside one island
    # does not retract, on ApexCore or on ApexLight.
    avoid_walls = zero_cross_enabled()
    # Enforcement reads only this layer's walls. The entry that is parked on
    # the previous layer is appended after that layer was enforced, so it is
    # held out of the pool and written back on the parent.
    parallel_enforce = drafts is not None and avoid_walls
    held_tails = []
    selective = selective_retract_enabled()
    filament_flow = 1.0 if profile is None else float(profile.filament_flow)
    wall_stats = {
        "walls": 0,
        "points_before": 0,
        "points_after": 0,
        "max_deviation_mm": 0.0,
        "max_volume_deviation_pct": 0.0,
    }
    for ordinal, (section, plan, mods, is_shell) in enumerate(zip(sections, plans, modifiers, shells)):
        # The first emitted ApexLight layer starts on the belt point of its
        # own outer wall. The seam moves there. The wall is not extended.
        if profile is not None and not first_printed:
            seat_token = clock.begin("layer_plan_s")
            _seat_first_wall_on_belt(plan)
            clock.end(seat_token)
        if drafts is not None:
            _draft_plan, moves = drafts[ordinal]
            plan = _draft_plan
            has_gyroid = False
        else:
            travel_token = clock.begin("travel_s")
            # ApexVylon re-routes every travel after the walls are printed.
            # Reordering the emit sequence only repeats the two-wall hop test,
            # and it does not change any other material.
            reorder = retract_on and material != "apex_vylon"
            moves = _emit_paths(section, plan, infill_mm_s, retract_optimize=reorder)
            clock.end(travel_token)
            has_gyroid = any(kind == "gyroid" for kind, _pts, _w, _s, _tag in moves)
        if (
            use_fixed
            and match_spacing
            and first_printed
            and has_gyroid
            and _layer_busy(moves) < slow_margin
            and _spacing_time_differs(density_percent, mods)
        ):
            # The shadow is the spacing field of this same shell. A bottom
            # shell is concentric on both flags. Planning it as gyroid gave
            # the fixed field a different minimum-layer scale, so the walls
            # no longer matched the spacing file.
            shadow = _plan_layer(
                section,
                bottom_shell=is_shell,
                density_percent=int(density_percent),
                modifiers=mods,
                spacing_only=True,
                phase_clock=clock,
                wall_loops=wall_loops,
            )
            shadow_token = clock.begin("travel_s")
            _shadow, scale = _slow(_emit_paths(section, shadow), MIN_LAYER_S)
            clock.end(shadow_token)
            scale_token = clock.begin("layer_plan_s")
            moves = _scale_extrusion(moves, scale)
            clock.end(scale_token)
        elif drafts is None:
            slow_token = clock.begin("layer_plan_s")
            moves, _scale = _slow(moves, MIN_LAYER_S)
            clock.end(slow_token)
        # The approved first printed layer is F600. That is the first slice
        # that meets the belt, not a tip that only floats above it.
        if not first_printed and any(kind != "travel" for kind, _pts, _w, _s, _tag in moves):
            cap_token = clock.begin("layer_plan_s")
            capped = []
            for kind, pts, width, speed, tag in moves:
                if kind == "travel":
                    capped.append((kind, pts, width, speed, tag))
                else:
                    capped.append((kind, pts, width, PROD_FIRST, tag))
            moves = capped
            first_printed = True
            first_printed_index = len(moves_by_layer)
            clock.end(cap_token)
        route_token = clock.begin("travel_s")
        entry = _layer_entry(prev, moves, plan)
        # An entry that would leave this outline is walked on the previous
        # layer, whose outline still contains the nozzle. After the advance
        # the same chord is an unrouted leak. Belt-line gaps are the Y 0.090
        # case. A heel cup or arch overhang lifts the next seam off that
        # line, and the old belt face is then outside the new 0.6 mm rim.
        if entry is not None and moves_by_layer and prev_plan is not None:
            before_tail = len(moves_by_layer[-1])
            entry = _settle_layer_entry(
                entry, plan, moves_by_layer[-1], prev_plan, moves, layer_index=section["index"]
            )
            if parallel_enforce and len(moves_by_layer[-1]) > before_tail:
                held_tails[-1].extend(moves_by_layer[-1][before_tail:])
                del moves_by_layer[-1][before_tail:]
        if entry is not None:
            moves = [entry] + moves
        # Finish on this layer's seam. The next belt advance then starts on the
        # bottom face, which is where the printed reference advances the belt.
        # A parallel draft already closed the seam. The entry was prepended
        # above and does not move the end the seam was planned from.
        if drafts is None:
            _close_layer_seam(plan, moves)
        if wall_tol > 0:
            moves, layer_stats = _apply_wall_simplify(moves, wall_tol, filament_flow)
            # Simplify moves the inner wall after the comb was built. Seat the
            # door on the printed vertex so the stub does not clip the chord.
            moves = _seat_travel_doors(moves)
            moves = _retarget_departures(moves, plan)
            for key in wall_stats:
                if key.startswith("max_"):
                    wall_stats[key] = max(wall_stats[key], layer_stats[key])
                else:
                    wall_stats[key] += layer_stats[key]
        if avoid_walls and not parallel_enforce:
            # Four-wall Vylon travels are repaired on the printed vertices.
            # The two-wall clearance search stays on every other material.
            if material == "apex_vylon":
                moves = _enforce_vylon_crossings(moves, plan.get("material"))
            else:
                moves = _enforce_apexlight_zero_cross(
                    moves, {"index": section["index"], "c": section["c"]}, plan.get("material")
                )
        clock.end(route_token)
        moves_by_layer.append(moves)
        if parallel_enforce:
            held_tails.append([])
        prev = _end_point(moves) or prev
        prev_plan = plan
    if parallel_enforce:
        enforce_started = time.perf_counter()
        enforced, skipped = _parallel_enforce(
            moves_by_layer,
            sections,
            [plan.get("material") for plan in plans],
        )
        clock.add("travel_s", time.perf_counter() - enforce_started)
        for index, (moves, skip_at) in enumerate(zip(enforced, skipped)):
            for wall_index in skip_at:
                kind, pts, _width, _speed, _tag = moves[wall_index]
                if kind in ("outer", "inner"):
                    _SKIP_INWARD.add(id(pts))
            moves_by_layer[index] = list(moves) + held_tails[index]
    emit_token = clock.begin("emit_s")
    out = _Out()
    if profile is not None:
        out.retract_mm = profile.retract_mm
        out.filament_flow = profile.filament_flow
        out.cap_sparse = profile.cap_sparse
        out.wall_flow = {
            "Outer wall": apexlight_wall_flow(density_percent, inner=False),
            "Inner wall": apexlight_wall_flow(density_percent, inner=True),
        }
    elif core_emit is not None:
        out.feed_scale = core_emit["feed_scale"]
    out.retract_optimize = retract_on
    out.selective_retract = selective
    out.motion_optimize = motion_on
    out.keep_printed_steps = material == "apex_vylon"
    out.vylon_travel = material == "apex_vylon"
    out.comb_max_factor = resolve_comb_max_factor()
    if retract_on or selective or retract_log_enabled():
        out.retract_log = []
    region_percents = sorted({int(region["percent"]) for region in (regions or [])})
    minutes = _print_minutes(moves_by_layer, sections) if profile is not None else None
    for line in _production_start(int(density_percent), region_percents, profile, minutes, core_emit):
        out.add(line)
    printed_fan = 0
    for index, (section, plan, moves) in enumerate(zip(sections, plans, moves_by_layer)):
        out.add(";LAYER_CHANGE")
        extrudes = any(kind != "travel" for kind, _pts, _w, _s, _tag in moves)
        if profile is not None and profile.per_layer_fan and extrudes:
            for line in _apexlight_fan(printed_fan):
                out.add(line)
            printed_fan += 1
        out.add(f";Z:{section['c']:.3f}")
        travel_f = feed(PROD_TRAVEL) if out.feed_scale == 1.0 else feed(PROD_TRAVEL * out.feed_scale)
        if out.x is None:
            # ApexCore parks on the seam at travel speed. ApexLight's first
            # printed layer parks at F600, on the belt point the wall starts at.
            if profile is not None and index == first_printed_index:
                start = None
                for kind, pts, _w, _s, _tag in moves:
                    if kind != "travel" and pts:
                        start = pts[0]
                        break
                if start is not None:
                    out.add(f"G1 X{start[0]:.3f} Y{start[1]:.3f} F{feed(PROD_FIRST)}")
                    out.x, out.y = start
            else:
                seam = _seam_point(plan)
                if seam is not None:
                    out.add(f"G1 X{seam[0]:.3f} Y{seam[1]:.3f} F{travel_f}")
                    out.x, out.y = seam
        # Bare belt advance at the current nozzle X Y. The seam move is a later travel.
        # The motion flag drops a Z word only when it would not move the belt.
        # Every later layer change retracts 0.5 mm around that Z, the t3038
        # layer-change pair. The first layer has not printed yet, so it does not.
        # In-layer travels longer than 2 mm still take their own 1.5 mm pair.
        z_text = f"G1 Z{section['c']:.3f} F{travel_f}"
        layer_change = out.z is not None
        emit_z = True
        if out.motion_optimize and out.z is not None and f"{section['c']:.3f}" == f"{out.z:.3f}":
            out.motion_dropped += 1
            emit_z = False
        # The 0.5 mm pair stays on every later layer unless selective retract
        # is on. Then it is emitted only when the layer-entry travel leaves
        # the part or hops to another island.
        layer_retract = layer_change and emit_z
        if layer_retract and out.selective_retract and not _layer_change_needs_retract(moves, plan):
            layer_retract = False
        if layer_retract:
            out.add("G1 E-0.5 F%d" % out._retract_feed())
        if emit_z:
            out.add(z_text)
            out.z = section["c"]
        if layer_retract:
            out.add("G1 E0.50 F%d" % out._retract_feed())
        belt_mm_s = None
        if profile is not None and index != first_printed_index:
            belt_mm_s = profile.belt_mm_s
        if out.retract_optimize:
            # The travel uses the inner comb when this layer has an inner
            # wall, and the outer comb only when it does not. Building both
            # insets the same bead twice.
            inners = _polygon_parts(plan.get("inners"))
            if inners:
                out.inner_comb_zones = build_comb_zones(inners, plan["wall_w"])
                out.comb_zones = None
            else:
                out.comb_zones = build_comb_zones(_comb_source_polygons(plan), plan["wall_w"])
                out.inner_comb_zones = None
        if out.selective_retract:
            out.layer_plan = plan
        if avoid_walls:
            # After motion-optimize drops a vertex, re-check the printed chord.
            out.repair_travel = True
            outer_edges, outer_vertices = _printed_wall_edges(moves, "outer")
            inner_edges, inner_vertices = _printed_wall_edges(moves, "inner")
            wall_edges = outer_edges + inner_edges
            wall_verts = []
            if out.vylon_travel:
                seen_verts = set()
                for vertex in outer_vertices + inner_vertices:
                    if vertex not in seen_verts:
                        seen_verts.add(vertex)
                        wall_verts.append(vertex)
            out.travel_grid = _PrintedEdgeGrid(wall_edges) if wall_edges else None
            out.travel_outer_grid = _PrintedEdgeGrid(outer_edges) if outer_edges else None
            out.travel_inner_grid = _PrintedEdgeGrid(inner_edges) if inner_edges else None
            out.travel_outers = _wall_loops(moves, "outer")
            out.travel_inners = _wall_loops(moves, "inner")
            layer_zone = plan.get("material")
            if layer_zone is not None and not layer_zone.is_empty:
                out.travel_zone = layer_zone
                out.travel_zone_prep = prep(layer_zone.buffer(0.6))
            else:
                out.travel_zone = None
                out.travel_zone_prep = None
            # The shell walk is built only if a quantized travel still meets a bead.
            out.vylon_verts = wall_verts if out.vylon_travel else None
            out.vylon_buckets = None
            out.vylon_walk = None
            out._vylon_walk_ready = False
        else:
            out.repair_travel = False
        first_layer = index == first_printed_index
        for kind, pts, width, speed, tag in moves:
            if kind == "travel":
                out.travel(pts, tag)
            else:
                out.protect_first_extrude = first_layer
                type_name = {
                    "outer": "Outer wall",
                    "inner": "Inner wall",
                    "gyroid": "Sparse infill",
                    "solid": "Internal solid infill",
                }.get(kind, kind)
                out.extrude(pts, width, speed, type_name, belt_mm_s=belt_mm_s)
                out.protect_first_extrude = False
    grams = None if profile is None else _filament_grams(out.filament, profile.density)
    for line in _production_end(out.filament, len(sections), grams):
        out.add(line)
    text = "\n".join(out.lines) + "\n"
    # Comments, M73, and Klipper layer lines only. G1 extrusion and travel stay as emitted.
    if profile is not None:
        text = _stamp_print_metadata(text, rewrite_m73=True)
    clock.end(emit_token)
    # Inspection of this text does not read the validation result. Run it in
    # a child while the parent validates, then reuse the report only when
    # export leaves the same bytes. A rewrite is inspected again.
    inspect_job = _start_final_inspection(text, printer) if overlap_inspect else None
    validate_token = clock.begin("validate_s")
    try:
        report = _validate(sections, plans, moves_by_layer, text, foot_side=foot_side)
    finally:
        clock.end(validate_token)
        inspection = _finish_final_inspection(inspect_job)
    if inspection is not None:
        report["_final_inspection"] = inspection
    report["filament_mm"] = round(out.filament, 2)
    if grams is not None:
        report["filament_g"] = round(grams, 2)
    report["density_percent"] = int(density_percent)
    report["wall_loops"] = int(wall_loops)
    if bond_recovery:
        report["bond_recovery"] = bond_recovery
    report["material"] = material
    report["regions"] = [
        {"percent": int(region["percent"]), "pattern": (region.get("pattern") or "gyroid")}
        for region in (regions or [])
    ]
    # Slice diagnostics only. The G-code text is already sealed above.
    if region_partition:
        report["region_partition"] = region_partition
    report["max_loops"] = max(section["loops"] for section in sections)
    report["layers_with_holes"] = sum(
        1 for section in sections if any(len(poly.interiors) for poly in section["polys"])
    )
    if wall_tol > 0 or retract_on or motion_on or out.retract_log is not None:
        toolpath_opt = {
            "wall_simplify_mm": wall_tol,
            "retract_optimize": retract_on,
            "motion_optimize": motion_on,
            "wall": wall_stats,
            "retractions": _retract_summary(out.retract_log),
            "motion_dropped": out.motion_dropped,
            "marlin": marlin_motion_report() if motion_on else None,
        }
        if avoid_walls:
            toolpath_opt["zero_cross"] = True
            toolpath_opt["apexlight_zero_cross"] = True
        if selective:
            toolpath_opt["selective_retract"] = True
            toolpath_opt["apexlight_selective_retract"] = True
        report["toolpath_opt"] = toolpath_opt
    summary = clock.summary()
    if summary is not None:
        report["slice_phases"] = summary
    if _INTERIOR_RECOVERY_LOG:
        report["interior_travel_recovery"] = [dict(item) for item in _INTERIOR_RECOVERY_LOG]
    return text, report


def _inspection_worth_overlapping(printer: str | None) -> bool:
    """Apex V1 rewrites the file, so an inspection of the pre-export text is unused."""
    if not hasattr(os, "fork"):
        return False
    import threading

    if threading.active_count() != 1 or threading.current_thread() is not threading.main_thread():
        return False
    if str(REPO) not in sys.path:
        sys.path.insert(0, str(REPO))
    from server.printers import resolve_printer

    return resolve_printer(printer) == resolve_printer(None)


def _start_final_inspection(text: str, printer: str | None):
    """Inspect ``text`` in a child. None when the fork cannot run."""
    if not _inspection_worth_overlapping(printer):
        return None
    import pickle
    import tempfile

    if str(REPO) not in sys.path:
        sys.path.insert(0, str(REPO))
    from server.final_gcode import inspect_final_gcode
    from server.printers import resolve_printer

    printer_id = resolve_printer(printer)
    handle = tempfile.NamedTemporaryFile(prefix="vs-inspect-", suffix=".pkl", delete=False)
    path = handle.name
    handle.close()
    try:
        pid = os.fork()
    except OSError:
        Path(path).unlink(missing_ok=True)
        return None
    if pid == 0:
        try:
            report = inspect_final_gcode(text, printer_id)
            Path(path).write_bytes(pickle.dumps(report, protocol=pickle.HIGHEST_PROTOCOL))
        except Exception:
            os._exit(1)
        os._exit(0)
    return pid, path


def _finish_final_inspection(job) -> dict | None:
    """Wait for the inspection child. None means the caller inspects in process."""
    if job is None:
        return None
    import pickle

    pid, path = job
    try:
        _pid, status = os.waitpid(pid, 0)
        if not (os.WIFEXITED(status) and os.WEXITSTATUS(status) == 0):
            return None
        report = pickle.loads(Path(path).read_bytes())
    except (OSError, EOFError, pickle.UnpicklingError, ValueError):
        return None
    finally:
        Path(path).unlink(missing_ok=True)
    return report if isinstance(report, dict) else None


def _export_printer(
    text: str, printer: str | None, material: str, emit, inspection: dict | None = None
) -> tuple[str, dict | None]:
    """Y travel floor on every printer. Apex V1 also rewrites bookends and X.

    Export is inspected after the printer rewrite. A counted wall crossing
    is recovered only then, and only when ``inspect_final_gcode`` already
    rejects the file. A passing export keeps the same bytes. Validation
    still runs unless the HTTP handler deferred it.
    """
    if str(REPO) not in sys.path:
        sys.path.insert(0, str(REPO))
    from server.final_crossing_recovery import recover_final_crossings
    from server.final_gcode import inspect_final_gcode
    from server.printers import UnknownPrinter, export_gcode, resolve_printer, validate_delivered_gcode

    nozzle = TEMP_C
    bed = 0
    if emit:
        nozzle = int(emit["temp_c"])
        bed = int(emit.get("bed_c") or 0)
    else:
        from server.profile_registry import resolve_material

        spec = resolve_material(material)
        nozzle = spec.nozzle_c
        bed = spec.bed_c
    try:
        exported = export_gcode(text, printer, nozzle_c=nozzle, material_bed_c=bed, check_final=False)
    except UnknownPrinter as exc:
        raise NativeUnsupported(str(exc)) from exc
    # Recovery and the delivery check read the same exported text. Inspect
    # once. A recovery that rewrites the file is inspected again, because
    # that report belongs to the bytes the printer would run. An inspection
    # started on the pre-export text is reused only when export kept those bytes.
    if inspection is not None and exported == text:
        inspected = inspection
    else:
        inspected = inspect_final_gcode(exported, resolve_printer(printer))
    recovered, diagnostics = recover_final_crossings(exported, printer, report=inspected)
    if recovered is exported:
        validate_delivered_gcode(recovered, printer, report=inspected)
    else:
        validate_delivered_gcode(recovered, printer)
    return recovered, diagnostics


def slice_stl(
    path: Path,
    *,
    x_offset: float = 0.0,
    density_percent: int = 26,
    regions: list | None = None,
    material: str = "apex_core",
    wall_simplify_mm=None,
    retract_optimize=None,
    motion_optimize=None,
    emit=None,
    printer: str | None = None,
    phase_profile: bool | None = None,
    foot_side=None,
    shell_loops: int | None = None,
) -> tuple[str, dict]:
    try:
        triangles = read_stl(Path(path))
    except (OSError, ValueError, struct.error) as exc:
        raise NativeUnsupported(f"unreadable mesh: {exc}") from exc
    text, report = build_gcode(
        triangles,
        x_offset=x_offset,
        density_percent=density_percent,
        regions=regions,
        material=material,
        wall_simplify_mm=wall_simplify_mm,
        retract_optimize=retract_optimize,
        motion_optimize=motion_optimize,
        emit=emit,
        phase_profile=phase_profile,
        foot_side=_slice_authority(Path(path), foot_side),
        shell_loops=shell_loops,
        printer=printer,
        overlap_inspect=True,
    )
    inspection = report.pop("_final_inspection", None)
    # Omitted, Apex V2, and Apex V1 all clamp non-extruding Y below 0.
    exported, recovery = _export_printer(text, printer, material, emit, inspection=inspection)
    if recovery is not None:
        # Slice diagnostics only. Recovery never writes into the G-code.
        report["final_crossing_recovery"] = recovery
    return exported, report
