"""Walls, variable-width solid infill, and substitute-gyroid toolpaths.

Rectangle sections that sit on the belt use the measured V3 schedule:
bottom centerline pinned at Y = 0.090, shared bead width
w = (S + (n-1)*0.230) / n, gyroid once the section is 3.02 mm thick.
"""

from dataclasses import dataclass, field

from constants import (
    BELT_Y,
    GAP_W_MAX,
    GYROID_SWITCH_T,
    GYROID_W_EARLY,
    GYROID_W_FROM_LAYER,
    GYROID_W_LATE,
    OVERLAP,
    PLAIN_LOOP_W_MAX,
    SPARSE_WALL_W,
    SPEED_BELT,
    SPEED_INFILL,
    SPEED_TOE,
    SPEED_TRAVEL,
    SPEED_WALL,
    q3,
    q5,
)
from extrusion import FlowCeiling, NarrowBead, check_flow
from gyroid import clip_rect, gyroid_chains


@dataclass
class Move:
    x: float
    y: float
    z: float | None
    e: float | None
    speed: float
    feature: str
    width: float | None = None
    comment: str = ""


@dataclass
class LayerPlan:
    index: int
    c: float
    station: float
    thickness: float
    kind: str
    n_beads: int
    width: float
    belt_width: float
    top_y: float | None
    seam_x: float
    seam_y: float
    moves: list = field(default_factory=list)
    gyroid_polylines: list = field(default_factory=list)
    inner_rect: tuple | None = None
    gyroid_width: float | None = None
    horizontal_beads: list = field(default_factory=list)
    outer_xmin: float | None = None
    outer_xmax: float | None = None
    outer_top_y: float | None = None


def _width_for(n: int, span: float) -> float:
    return (span + (n - 1) * OVERLAP) / n


def choose_fill(index: int, span: float, thickness: float, *, ramp_flow: bool):
    """Return (kind, n, width, gyroid_width).

    `span` is the outer-face span S in the machine metric. Widths that would
    extrude below h, or above the ramp flow ceiling, are not selected.
    """
    if thickness >= GYROID_SWITCH_T - 0.005:
        gyroid_w = GYROID_W_LATE if index >= GYROID_W_FROM_LAYER else GYROID_W_EARLY
        check_flow(SPARSE_WALL_W, SPEED_WALL, ramp=ramp_flow)
        check_flow(SPARSE_WALL_W, SPEED_BELT, ramp=ramp_flow)
        check_flow(gyroid_w, SPEED_INFILL, ramp=ramp_flow)
        return "sparse", 2, SPARSE_WALL_W, gyroid_w

    if span <= 1.05:
        width = span
        check_flow(width, SPEED_TOE, ramp=ramp_flow)
        return "solid", 1, width, None

    for n in (2, 4, 6, 8):
        width = _width_for(n, span)
        if n == 2 and width > PLAIN_LOOP_W_MAX:
            continue
        if n >= 4 and width > GAP_W_MAX:
            continue
        speed = SPEED_INFILL if n >= 4 else SPEED_WALL
        width = q5(width)
        try:
            check_flow(width, speed, ramp=ramp_flow)
            check_flow(width, SPEED_BELT, ramp=ramp_flow)
        except (FlowCeiling, NarrowBead):
            continue
        return "solid", n, width, None
    raise RuntimeError(
        f"layer {index} span {span:.4f} mm has no legal bead width "
        "(w < h or flow above the ramp ceiling)"
    )


def _travel(moves, x, y, comment):
    moves.append(Move(x, y, None, None, SPEED_TRAVEL, "travel", comment=comment))


def _extrude(moves, x, y, width, speed, feature, comment=""):
    moves.append(Move(x, y, None, None, speed, feature, width=width, comment=comment))


def _rect_loop(moves, x_left, x_right, y_bottom, y_top, seam_x, width, speed, feature, belt):
    """Closed rectangle starting and ending at (seam_x, y_bottom). Right, up, left, down."""
    def speed_of(along_bottom):
        if belt and along_bottom:
            return SPEED_BELT
        return speed

    _extrude(moves, x_right, y_bottom, width, speed_of(True), feature)
    _extrude(moves, x_right, y_top, width, speed_of(False), feature)
    _extrude(moves, x_left, y_top, width, speed_of(False), feature)
    _extrude(moves, x_left, y_bottom, width, speed_of(False), feature)
    _extrude(moves, seam_x, y_bottom, width, speed_of(True), feature)


def _enter_loop(moves, seam_x, seam_y, y_bottom):
    if abs(y_bottom - seam_y) > 1e-6:
        _travel(moves, seam_x, y_bottom, "low-edge entry")


def _leave_loop(moves, seam_x, seam_y, y_bottom):
    if abs(y_bottom - seam_y) > 1e-6:
        _travel(moves, seam_x, seam_y, "low-edge return")


def _add_gyroid(moves, polylines, seam_x, seam_y, width, xmin, xmax, ymax, inner=None, outline=None, wall_width=None):
    if not polylines:
        return
    from travel_route import order_chains

    planned = order_chains(
        polylines,
        seam_x,
        seam_y,
        width,
        xmin,
        xmax,
        ymax,
        inner,
        outline=outline,
        wall_width=wall_width if wall_width is not None else width,
    )
    for path, chain in planned:
        cursor = None
        for x, y in path:
            if cursor is not None and (abs(x - cursor[0]) > 1e-6 or abs(y - cursor[1]) > 1e-6):
                comment = "gyroid return to belt center" if chain is None else "gyroid interior approach"
                _travel(moves, x, y, comment)
            cursor = (x, y)
        if chain is None:
            continue
        for x, y in chain[1:]:
            _extrude(moves, x, y, width, SPEED_INFILL, "gyroid", "gyroid")


def plan_rectangle(section, *, ramp_flow: bool) -> LayerPlan:
    span = section.face_span
    kind, n, width, gyroid_w = choose_fill(
        section.index, span, section.thickness, ramp_flow=ramp_flow
    )
    width = q5(width)
    on_belt = section.machine_ymin <= 0.02
    seam_x = q3(0.5 * (section.machine_xmin + section.machine_xmax))
    if on_belt:
        seam_y = q3(BELT_Y)
        y0 = BELT_Y
    else:
        # The section has left the belt. Do not invent a Y=0.090 edge.
        y0 = section.machine_ymin + width / 2.0
        seam_y = q3(y0)
    x_left = q3(section.machine_xmin + width / 2.0)
    x_right = q3(section.machine_xmax - width / 2.0)
    spacing = width - OVERLAP
    moves = []
    gyroid_polylines = []
    inner_rect = None
    horizontal = []

    if kind == "solid" and n == 1:
        _extrude(moves, x_right, seam_y, width, SPEED_TOE, "toe", "toe cap right")
        _travel(moves, x_left, seam_y, "belt-only return")
        _extrude(moves, seam_x, seam_y, width, SPEED_TOE, "toe", "toe cap left")
        top_y = None
        ox_min, ox_max, otop = x_left, x_right, None
        horizontal.append((seam_y, width))
    elif kind == "solid":
        ys = [q3(y0 + i * spacing) for i in range(n)]
        # Inside-out gap rectangles. Each added pair is one loop.
        gap_levels = []
        pair = 1
        while n - 1 - pair > pair:
            gap_levels.append(pair)
            pair += 1
        for pair in reversed(gap_levels):
            inset = pair * spacing
            yb = ys[pair]
            yt = ys[n - 1 - pair]
            xl = q3(x_left + inset)
            xr = q3(x_right - inset)
            _enter_loop(moves, seam_x, seam_y, yb)
            _rect_loop(
                moves, xl, xr, yb, yt, seam_x, width, SPEED_INFILL, "gap", belt=False
            )
            _leave_loop(moves, seam_x, seam_y, yb)
            horizontal.append((yb, width))
            horizontal.append((yt, width))
        _rect_loop(
            moves, x_left, x_right, ys[0], ys[-1], seam_x, width, SPEED_WALL, "outer", belt=True
        )
        top_y = None if n == 1 else ys[-1]
        ox_min, ox_max, otop = x_left, x_right, top_y
        horizontal.append((ys[0], width))
        if n > 1:
            horizontal.append((ys[-1], width))
    else:
        y_top = q3(y0 + span - width)
        y_bottom = q3(y0)
        inset = q3(width - OVERLAP)
        inner = (
            q3(x_left + inset),
            q3(y_bottom + inset),
            q3(x_right - inset),
            q3(y_top - inset),
        )
        inner_rect = inner
        gap = (gyroid_w + width) / 2.0 - OVERLAP
        rect = clip_rect(inner, gap)
        if rect[2] - rect[0] > 0.3 and rect[3] - rect[1] > 0.05:
            gyroid_polylines = gyroid_chains(rect, section.c)
            _add_gyroid(
                moves,
                gyroid_polylines,
                seam_x,
                seam_y,
                q5(gyroid_w),
                x_left,
                x_right,
                y_top,
                inner,
                outline=section.machine_loops[0],
                wall_width=width,
            )
        _enter_loop(moves, seam_x, seam_y, inner[1])
        _rect_loop(
            moves, inner[0], inner[2], inner[1], inner[3], seam_x, width, SPEED_WALL, "inner", belt=False
        )
        _leave_loop(moves, seam_x, seam_y, inner[1])
        _rect_loop(
            moves, x_left, x_right, y_bottom, y_top, seam_x, width, SPEED_WALL, "outer", belt=True
        )
        top_y = y_top
        ox_min, ox_max, otop = x_left, x_right, y_top
        horizontal.append((y_bottom, width))
        horizontal.append((y_top, width))
        horizontal.append((inner[1], width))
        horizontal.append((inner[3], width))

    return LayerPlan(
        index=section.index,
        c=section.c,
        station=section.station,
        thickness=section.thickness,
        kind=kind,
        n_beads=n,
        width=width,
        belt_width=width,
        top_y=top_y,
        seam_x=seam_x,
        seam_y=seam_y,
        moves=moves,
        gyroid_polylines=gyroid_polylines,
        inner_rect=inner_rect,
        gyroid_width=None if gyroid_w is None else q5(gyroid_w),
        horizontal_beads=horizontal,
        outer_xmin=ox_min,
        outer_xmax=ox_max,
        outer_top_y=otop,
    )


def plan_section(section, *, ramp_flow: bool) -> LayerPlan:
    if not section.rectangular:
        raise ValueError(
            f"layer {section.index} is not an axis-aligned rectangle; "
            "Phase 1 slices the analytic ramp and other belt-aligned prisms"
        )
    if len(section.machine_loops) != 1:
        raise ValueError(f"layer {section.index} has more than one island")
    return plan_rectangle(section, ramp_flow=ramp_flow)
