"""Disjoint hardness sections for overlapping OrthoCAD modifiers.

A belt layer can cut two modifier meshes into polygons that overlap, nest,
share an edge, or meet in a sliver. The native slicer used to refuse a
different-hardness overlap. This module assigns the shared area and returns
valid polygons whose interiors do not meet.

The winner is the prescription already on the modifier, never the smaller
pad. An explicit ``priority`` (or ``prescription_priority``) wins when the
number is higher. An explicit ``order`` (or ``prescription_order`` /
``modifier_order``) wins when the number is lower. With neither field, the
earlier OrthoCAD modifier wins, which is the order ``placed_modifiers`` and
``_split_density`` already walk. Same-hardness sections are not a conflict:
the historical path already allows them.

A layer whose sections are disjoint, including a same-hardness overlap, is
returned as the same list. Callers that see ``None`` telemetry must keep
that list so a successful slice stays byte-identical.
"""

from __future__ import annotations

import time

import shapely
from shapely.geometry import Polygon
from shapely.ops import unary_union

# The historical refusal was ``shared.area > 1.0``. Area above that is an
# overlap. A smaller positive area, or a non-empty zero-area contact, is a
# sliver (a touch, a nest that collapsed, or a hairline intersection).
_OVERLAP_AREA_MM2 = 1.0
# Below this, a reported area is a degenerate contact, not a region to own.
_AREA_EPS_MM2 = 1e-8
# Boolean remnants thinner than this are numerical hairs, not a pad.
_HAIR_AREA_MM2 = 1e-4

RULE_PRIORITY = "prescription_priority"
RULE_ORDER = "prescription_order"
RULE_ORTHOCAD = "orthocad_modifier_order"

_PRIORITY_KEYS = ("priority", "prescription_priority")
_ORDER_KEYS = ("order", "prescription_order", "modifier_order")


def _optional_number(region: dict, keys: tuple[str, ...]) -> float | None:
    for key in keys:
        if key not in region or region[key] is None or region[key] == "":
            continue
        raw = region[key]
        if isinstance(raw, str):
            raw = raw.strip()
            if not raw:
                continue
        try:
            return float(raw)
        except (TypeError, ValueError):
            continue
    return None


def hardness_percent(region: dict) -> int | None:
    """Preset percent on a native region or a placed modifier."""
    raw = region.get("percent", region.get("density"))
    if raw is None or raw == "":
        return None
    if isinstance(raw, str):
        raw = raw.strip().rstrip("%").strip()
        if not raw:
            return None
    try:
        return int(round(float(raw)))
    except (TypeError, ValueError):
        return None


def priority_rank(region: dict, index: int) -> tuple:
    """Lower tuple wins the shared area. Area is not part of the rank.

    Explicit priority outranks an order field, and either outranks the
    fallback list index. The index is the last component so equal numbers
    stay on OrthoCAD order.
    """
    priority = _optional_number(region, _PRIORITY_KEYS)
    if priority is not None:
        return (0, -float(priority), int(index))
    order = _optional_number(region, _ORDER_KEYS)
    if order is not None:
        return (1, float(order), int(index))
    return (2, int(index), 0)


def _empty(geom) -> bool:
    if geom is None:
        return True
    try:
        return bool(geom.is_empty)
    except Exception:
        return True


def _shared(a, b):
    """Intersection, repaired once when the operands are invalid."""
    try:
        return a.intersection(b)
    except Exception:
        return shapely.make_valid(a).intersection(shapely.make_valid(b))


def _pair_contact(a, b) -> tuple[str, float] | None:
    """``(kind, area)`` when the sections meet, else None.

    ``overlap`` is a shared area above the historical 1 mm² refusal.
    ``sliver`` is any smaller contact, including a shared edge whose area is 0.
    """
    if _empty(a) or _empty(b):
        return None
    try:
        shared = _shared(a, b)
    except Exception:
        return ("sliver", 0.0)
    if shared is None or shared.is_empty:
        return None
    try:
        area = float(shared.area)
    except Exception:
        area = 0.0
    if area != area or area < 0.0:
        area = 0.0
    if area > _OVERLAP_AREA_MM2:
        return ("overlap", area)
    return ("sliver", area)


def _rule_name(regions: list[dict], indices: set[int]) -> str:
    for index in sorted(indices):
        if _optional_number(regions[index], _PRIORITY_KEYS) is not None:
            return RULE_PRIORITY
    for index in sorted(indices):
        if _optional_number(regions[index], _ORDER_KEYS) is not None:
            return RULE_ORDER
    return RULE_ORTHOCAD


def _pieces(geom) -> list:
    if geom is None or geom.is_empty:
        return []
    kind = geom.geom_type
    if kind == "Polygon":
        return [] if geom.area < _HAIR_AREA_MM2 else [geom]
    if kind == "MultiPolygon":
        return [part for part in geom.geoms if part.area >= _HAIR_AREA_MM2]
    if kind == "GeometryCollection":
        parts = []
        for piece in geom.geoms:
            parts.extend(_pieces(piece))
        return parts
    return []


def _part_key(poly) -> tuple:
    minx, miny, maxx, maxy = poly.bounds
    return (
        round(float(minx), 6),
        round(float(miny), 6),
        round(float(maxx), 6),
        round(float(maxy), 6),
        round(float(poly.area), 6),
    )


def _exclusive_polygon(shape, blockers: list):
    """``shape`` minus every higher-priority pad that actually covers area."""
    blocker = blockers[0] if len(blockers) == 1 else unary_union(blockers)
    try:
        diff = shape.difference(blocker)
    except Exception:
        diff = shapely.make_valid(shape).difference(shapely.make_valid(blocker))
    if diff is None or diff.is_empty:
        return Polygon()
    if not diff.is_valid:
        diff = shapely.make_valid(diff)
    parts = _pieces(diff)
    if not parts:
        return Polygon()
    if len(parts) == 1:
        return parts[0]
    parts.sort(key=_part_key)
    return unary_union(parts)


def partition_modifier_polygons(polygons: list, regions: list[dict]):
    """Split different-hardness contacts into disjoint polygons.

    Returns ``(polygons, None)`` when nothing meets. ``polygons`` is the
    same list object. Otherwise returns a new list in the same order and a
    telemetry dict. A polygon that did not lose area is the original object.
    A touch or other zero-area contact is counted and does not move vertices.
    """
    started = time.perf_counter()
    count = min(len(polygons), len(regions))
    if count < 2:
        return polygons, None
    percents = [hardness_percent(regions[index]) for index in range(count)]
    pairs = []
    involved: set[int] = set()
    overlap_count = 0
    sliver_count = 0
    for i in range(count):
        if _empty(polygons[i]) or percents[i] is None:
            continue
        for j in range(i + 1, count):
            if _empty(polygons[j]) or percents[j] is None:
                continue
            if percents[i] == percents[j]:
                continue
            contact = _pair_contact(polygons[i], polygons[j])
            if contact is None:
                continue
            kind, area = contact
            if kind == "overlap":
                overlap_count += 1
            else:
                sliver_count += 1
            pairs.append((i, j, area))
            involved.add(i)
            involved.add(j)
    if not pairs:
        return polygons, None

    ranks = [priority_rank(regions[index], index) for index in range(count)]
    result = list(polygons[:count])
    if len(polygons) > count:
        result.extend(polygons[count:])
    for index in range(count):
        shape = polygons[index]
        if _empty(shape):
            continue
        blockers = []
        for left, right, area in pairs:
            other = right if left == index else left if right == index else None
            if other is None or not (ranks[other] < ranks[index]):
                continue
            # A pure touch is already two areas. Only a positive shared area
            # is cut, so a shared edge keeps the polygons the section built.
            if area > _AREA_EPS_MM2:
                blockers.append(polygons[other])
        if not blockers:
            continue
        result[index] = _exclusive_polygon(shape, blockers)

    elapsed_ms = round((time.perf_counter() - started) * 1000.0, 3)
    stats = {
        "overlap_count": overlap_count,
        "sliver_count": sliver_count,
        "priority_rule": _rule_name(regions, involved),
        "elapsed_ms": elapsed_ms,
    }
    return result, stats
