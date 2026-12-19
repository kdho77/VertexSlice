"""Reproducible fixtures for historical native production failures.

Each mode calls the native engine or its validator. A pass means the current
engine still refuses the historical defect and still emits an inside path
where the repair is the contract. Nothing here shells out to another slicer.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Callable

from reliability.invariants import legal_problems
from reliability.native import REPO, orthotic

FIXTURE = REPO / "tests" / "data" / "belt_notch_unrouted_202_203.json"
PREV_NOZZLE = (135.52592, 0.09)

MODES = (
    "travel_inside_segments_outside",
    "unrouted",
    "belt_notch",
    "belt_gap",
    "heel_lift",
    "mirrored_name_band",
    "engraved_hole_crossings",
    "regional_pad_extra_segments",
    "modifier_region_infill",
)


def _result(mode: str, ok: bool, detail: str, **extra: Any) -> dict[str, Any]:
    row = {"mode": mode, "outcome": "pass" if ok else "fail", "detail": detail}
    row.update(extra)
    return row


def _gcode(points: list[tuple[float, float]], z: float = 1.0) -> str:
    lines = [";LAYER_CHANGE", f";Z:{z:.3f}"]
    for x, y in points:
        lines.append(f"G1 X{x:.5f} Y{y:.5f} F12720")
    return "\n".join(lines) + "\n"


def _ring(raw: dict) -> list:
    ext = raw["ext"]
    return ext[:-1] if ext[0] == ext[-1] else ext


def _notch_context():
    """Layers 202 and 203 from the production belt-notch capture."""
    from shapely.geometry import Polygon

    native = orthotic()
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    prev_poly = Polygon(_ring(data["202"])).buffer(0)
    new_poly = Polygon(_ring(data["203"])).buffer(0)

    def plan(poly, index):
        section = {
            "index": index,
            "c": 130.0,
            "polys": [poly],
            "thickness": 8,
            "open_chains": 0,
            "open_mm": 0,
            "loops": 1,
        }
        return native._plan_layer(section, bottom_shell=False, density_percent=26, wall_loops=2)

    def walls(layer):
        return [(feature, pts, width, speed, "extrude") for feature, pts, width, speed in layer["walls"]]

    prev_plan = plan(prev_poly, 202)
    new_plan = plan(new_poly, 203)
    return {
        "native": native,
        "prev_poly": prev_poly,
        "new_poly": new_poly,
        "prev_plan": prev_plan,
        "new_plan": new_plan,
        "prev_moves": walls(prev_plan),
        "new_moves": walls(new_plan),
    }


def travel_inside_segments_outside() -> dict[str, Any]:
    """A chord outside the 0.6 mm rim is segments_outside. An inside chord is not."""
    from shapely.geometry import box

    from native_validate import motion_defects

    orthotic()
    zone = box(100.0, 0.0, 160.0, 12.0)
    outside = motion_defects(_gcode([(90.0, 6.0), (170.0, 6.0)]), [zone], [None], island_hops=True)
    inside = motion_defects(_gcode([(110.0, 4.0), (150.0, 4.0)]), [zone], [None], island_hops=True)
    ok = outside["outside"] >= 1 and inside["outside"] == 0 and "segments_outside=" in outside["detail"]
    return _result(
        "travel_inside_segments_outside",
        ok,
        f"outside={outside['detail']} inside={inside['detail']}",
    )


def unrouted() -> dict[str, Any]:
    """The notch chord is tagged unrouted until the previous layer parks it."""
    ctx = _notch_context()
    native = ctx["native"]
    entry = native._layer_entry(PREV_NOZZLE, ctx["new_moves"], ctx["new_plan"])
    if entry is None or entry[4] != "unrouted":
        return _result("unrouted", False, f"entry={entry}")
    before = [
        item for item in ctx["prev_moves"] if item[0] == "travel" and item[4] == "unrouted"
    ]
    settled = native._settle_layer_entry(
        entry, ctx["new_plan"], ctx["prev_moves"], ctx["prev_plan"], ctx["new_moves"]
    )
    unrouted_left = [
        item for item in ctx["prev_moves"] if item[0] == "travel" and item[4] == "unrouted"
    ]
    parked = ctx["prev_moves"][-1]
    ok = settled is None and not before and not unrouted_left and parked[4] == "interior"
    return _result(
        "unrouted",
        ok,
        f"straight_tag={entry[4]} parked_tag={parked[4]} unrouted_after={len(unrouted_left)}",
    )


def belt_notch() -> dict[str, Any]:
    """Sub-buffer notch leak stays uncounted. The park stays inside the previous rim."""
    from shapely.geometry import LineString, Point

    from native_validate import motion_defects

    ctx = _notch_context()
    native = ctx["native"]
    entry = native._layer_entry(PREV_NOZZLE, ctx["new_moves"], ctx["new_plan"])
    start, end = entry[1]
    chord = LineString([(float(start[0]), float(start[1])), (float(end[0]), float(end[1]))])
    leak = float(chord.difference(ctx["new_poly"].buffer(0.6)).length)
    start_dist = float(Point(start).distance(ctx["new_poly"]))
    straight = motion_defects(
        _gcode([(float(start[0]), float(start[1])), (float(end[0]), float(end[1]))], z=132.059),
        [ctx["new_poly"]],
        [None],
        island_hops=True,
    )
    native._settle_layer_entry(
        entry, ctx["new_plan"], ctx["prev_moves"], ctx["prev_plan"], ctx["new_moves"]
    )
    path = ctx["prev_moves"][-1][1]
    parked = motion_defects(
        _gcode([(float(x), float(y)) for x, y in path], z=131.409),
        [ctx["prev_poly"]],
        [None],
        island_hops=True,
    )
    ok = (
        0.0 < leak < 0.05
        and start_dist > 0.6
        and straight["outside"] == 0
        and parked["outside"] == 0
        and min(point[1] for point in path) >= 0.0
    )
    return _result(
        "belt_notch",
        ok,
        f"leak_mm={leak:.5f} start_dist={start_dist:.3f} straight={straight['detail']} parked={parked['detail']}",
    )


def belt_gap() -> dict[str, Any]:
    """The belt-gap lift on this notch changes wall side and is rejected.

    The off-belt park is what clears the entry. That split is the historical
    belt-gap failure: accepting the gap route walked the nozzle across a bead.
    """
    ctx = _notch_context()
    native = ctx["native"]
    entry = native._layer_entry(PREV_NOZZLE, ctx["new_moves"], ctx["new_plan"])
    start, end = entry[1]
    candidate = native._route_belt_gap_before_advance(start, end, ctx["prev_moves"], ctx["prev_plan"])
    prev_zone, prev_prep = native._layer_zone_prep(ctx["prev_plan"])
    prev_grid = native._previous_wall_grid(ctx["prev_moves"])
    rejected = candidate is not None and native._changes_wall_side(candidate, prev_grid)
    rejected = rejected and not native._whole_chord_park_ok(candidate, prev_zone, prev_prep, prev_grid)
    native._settle_layer_entry(
        entry, ctx["new_plan"], ctx["prev_moves"], ctx["prev_plan"], ctx["new_moves"]
    )
    parked = ctx["prev_moves"][-1][1]
    kept = native._whole_chord_park_ok(parked, prev_zone, prev_prep, prev_grid)
    ok = bool(rejected and kept and parked != candidate)
    return _result(
        "belt_gap",
        ok,
        f"gap_route_rejected={bool(rejected)} park_inside={bool(kept)}",
    )


def heel_lift() -> dict[str, Any]:
    """Synthetic heel cup, ApexCore, density 20. The lifted seam stays inside."""
    from tests.test_native_heel_lift_entry import _heel_lift_tris

    native = orthotic()
    triangles = _heel_lift_tris(False)
    text, report = native.build_gcode(triangles, density_percent=20, material="apex_core")
    problems = legal_problems(text, report)
    ok = not problems and report.get("foot") == "LEFT" and report.get("outside_segments") == 0
    return _result(
        "heel_lift",
        ok,
        f"foot={report.get('foot')} outside={report.get('outside_segments')} problems={problems}",
        layers=report.get("layers"),
    )


def _letter_band(mirror: bool):
    from shapely.geometry import box
    from shapely.affinity import scale

    foot = box(100.0, 0.0, 180.0, 14.0)
    # Three counters on one band. Each is wide enough that a 0.6 mm rim
    # cannot hide a chord through the letter.
    letters = [
        box(120.0, 3.0, 128.0, 11.0),
        box(136.0, 3.0, 144.0, 11.0),
        box(152.0, 3.0, 160.0, 11.0),
    ]
    band = foot
    for letter in letters:
        band = band.difference(letter)
    if mirror:
        band = scale(band, xfact=-1.0, origin=(140.0, 0.0))
    return band


def mirrored_name_band() -> dict[str, Any]:
    """A chord through a mirrored name-band counter is segments_outside."""
    from native_validate import motion_defects

    orthotic()
    left = _letter_band(False)
    right = _letter_band(True)
    through_left = motion_defects(_gcode([(124.0, 2.0), (124.0, 12.0)]), [left], [None], island_hops=True)
    through_right = motion_defects(_gcode([(156.0, 2.0), (156.0, 12.0)]), [right], [None], island_hops=True)
    along = motion_defects(_gcode([(104.0, 1.0), (112.0, 1.0)]), [left], [None], island_hops=True)
    ok = through_left["outside"] >= 1 and through_right["outside"] >= 1 and along["outside"] == 0
    return _result(
        "mirrored_name_band",
        ok,
        f"left={through_left['detail']} mirrored={through_right['detail']} along={along['detail']}",
    )


def engraved_hole_crossings() -> dict[str, Any]:
    """A hop that enters a hole by more than 0.15 mm is not a hop."""
    from shapely.geometry import LineString, MultiPolygon, Point, box

    from native_validate import _island_hop, motion_defects

    orthotic()
    left = box(0.0, 0.0, 20.0, 12.0)
    right = box(28.0, 0.0, 52.0, 12.0).difference(box(36.0, 2.0, 44.0, 10.0))
    raw = MultiPolygon([left, right])
    crossing = LineString([(10.0, 6.0), (48.0, 6.0)])
    hole = box(36.0, 2.0, 44.0, 10.0)
    entered = float(crossing.intersection(hole).length)
    hop = _island_hop(crossing, raw)
    report = motion_defects(_gcode([(10.0, 6.0), (48.0, 6.0)]), [raw], [None], island_hops=True)
    # A graze that only nicks the hole boundary by a hair is still recorded.
    graze = LineString([(10.0, 6.0), (36.05, 6.0)])
    graze_len = float(graze.intersection(hole).length)
    ok = entered > 0.15 and hop is False and report["outside"] >= 1 and graze_len < 0.15
    return _result(
        "engraved_hole_crossings",
        ok,
        f"entered_mm={entered:.3f} hop={hop} outside={report['detail']} graze_mm={graze_len:.3f}",
    )


def regional_pad_extra_segments() -> dict[str, Any]:
    """A sub-1 mm² pad fragment stays in the base field. It is not an extra segment.

    A fragment in [0.5, 1.0) mm² used to be cut out of the base gyroid and
    then skipped, which left a missing run and a later extra chain on the
    pad boundary. A real pad at or above 1 mm² is its own piece.
    """
    from shapely.geometry import box

    native = orthotic()
    region = box(0.0, 0.0, 40.0, 20.0)
    speck = box(1.0, 1.0, 1.8, 1.8)  # 0.64 mm²
    pad = box(10.0, 2.0, 18.0, 8.0)  # 48 mm²
    pieces = native._split_density(region, [(speck, 14, None), (pad, 32, None)])
    pad_pieces = [piece for piece in pieces if piece[1] is not None]
    base_pieces = [piece for piece in pieces if piece[1] is None]
    speck_area = float(speck.area)
    base_geom = base_pieces[0][0] if base_pieces else None
    speck_in_base = base_geom is not None and float(base_geom.intersection(speck).area) > 0.5
    pad_only = len(pad_pieces) == 1 and int(pad_pieces[0][1]) == 32
    ok = 0.5 <= speck_area < 1.0 and speck_in_base and pad_only and not any(
        piece[1] == 14 for piece in pieces
    )
    return _result(
        "regional_pad_extra_segments",
        ok,
        f"speck_mm2={speck_area:.3f} in_base={speck_in_base} pad_pieces={len(pad_pieces)}",
    )


def modifier_region_infill() -> dict[str, Any]:
    """Modifier gyroid stays inside the section. The pad owns part of the infill."""
    from shapely.geometry import LineString, Point, box

    from constants import plane_z

    native = orthotic()
    material = box(100.0, 0.0, 180.0, 14.0)
    pad = box(130.0, 1.5, 155.0, 10.0)
    section = {
        "index": 40,
        "c": plane_z(40),
        "polys": [material],
        "thickness": 10.0,
        "open_chains": 0,
        "open_mm": 0.0,
        "loops": 1,
    }
    plan = native._plan_layer(
        section,
        bottom_shell=False,
        density_percent=26,
        modifiers=[(pad, 14, None)],
        wall_loops=2,
    )
    chains = [pts for pts in plan["infill"] if len(pts) >= 2]
    outside = 0
    in_pad = 0
    grown = material.buffer(0.05)
    for pts in chains:
        line = LineString(pts)
        leaked = line.difference(grown)
        if not leaked.is_empty and float(leaked.length) > 0.05:
            outside += 1
        for point in pts:
            if pad.covers(Point(float(point[0]), float(point[1]))):
                in_pad += 1
                break
    ok = bool(chains) and outside == 0 and in_pad >= 1 and plan.get("sparse")
    return _result(
        "modifier_region_infill",
        ok,
        f"chains={len(chains)} outside={outside} in_pad={in_pad} sparse={plan.get('sparse')}",
    )


_RUNNERS: dict[str, Callable[[], dict[str, Any]]] = {
    "travel_inside_segments_outside": travel_inside_segments_outside,
    "unrouted": unrouted,
    "belt_notch": belt_notch,
    "belt_gap": belt_gap,
    "heel_lift": heel_lift,
    "mirrored_name_band": mirrored_name_band,
    "engraved_hole_crossings": engraved_hole_crossings,
    "regional_pad_extra_segments": regional_pad_extra_segments,
    "modifier_region_infill": modifier_region_infill,
}


def run_mode(mode: str) -> dict[str, Any]:
    if mode not in _RUNNERS:
        raise KeyError(mode)
    # The engine path has to exist before a mode imports native_validate.
    orthotic()
    try:
        return _RUNNERS[mode]()
    except Exception as exc:
        return _result(mode, False, f"{type(exc).__name__}: {exc}")


def run_all(modes: tuple[str, ...] = MODES) -> list[dict[str, Any]]:
    return [run_mode(mode) for mode in modes]
