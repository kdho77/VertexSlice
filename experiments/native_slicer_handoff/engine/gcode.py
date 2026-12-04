"""Emit candidate G-code. The file is experimental and is not for a printer."""

import math

from advance import advance_path, describe, legacy_lift_path, measure_path, pure_z_contact
from constants import (
    FLOW_ABS_MAX,
    FLOW_RAMP_MAX,
    PRESSURE_ADVANCE,
    RETRACT_MM,
    RETRACT_SPEED,
    SPEED_ADVANCE,
    SPEED_TRAVEL,
    TEMP_C,
    feed,
    q5,
)
from extrusion import NarrowBead, check_flow, extrusion_length
from toolpath import plan_section


def _fmt_move(x=None, y=None, z=None, e=None, f=None, comment=""):
    parts = ["G1"]
    if x is not None:
        parts.append(f"X{x:.3f}")
    if y is not None:
        parts.append(f"Y{y:.3f}")
    if z is not None:
        parts.append(f"Z{z:.3f}")
    if e is not None:
        parts.append(f"E{e:.5f}")
    if f is not None:
        parts.append(f"F{int(f)}")
    text = " ".join(parts)
    if comment:
        text += f" ;{comment}"
    return text


class Emitter:
    def __init__(self):
        self.lines = []
        self.x = None
        self.y = None
        self.z = None
        self.feature = None
        self.filament = 0.0
        self.extrusions = 0
        self.peak_flow = 0.0
        self.narrow = []
        self.over_flow = []

    def add(self, text):
        self.lines.append(text)

    def goto(self, x=None, y=None, z=None, e=None, speed=None, comment=""):
        f = None if speed is None else feed(speed)
        # Omit an axis whose commanded value does not change, except E and F.
        cx = None if x is None or (self.x is not None and abs(x - self.x) < 5e-4) else x
        cy = None if y is None or (self.y is not None and abs(y - self.y) < 5e-4) else y
        cz = None if z is None or (self.z is not None and abs(z - self.z) < 5e-4) else z
        if cx is None and cy is None and cz is None and e is None:
            return
        self.add(_fmt_move(cx, cy, cz, e, f, comment))
        if x is not None:
            self.x = x
        if y is not None:
            self.y = y
        if z is not None:
            self.z = z
        if e is not None and e > 0:
            self.filament += e
            self.extrusions += 1

    def extrude_to(self, x, y, width, speed, feature, comment, *, ramp_flow):
        if self.x is None or self.y is None:
            raise RuntimeError("extrusion before the nozzle position is known")
        length = math.hypot(x - self.x, y - self.y)
        if length < 5e-4:
            self.x, self.y = x, y
            return
        try:
            q = check_flow(width, speed, ramp=ramp_flow)
        except Exception as exc:
            self.over_flow.append(str(exc))
            raise
        self.peak_flow = max(self.peak_flow, q)
        e = float(f"{extrusion_length(width, length):.5f}")
        if feature != self.feature:
            self.add(f";TYPE:{_type_name(feature)}")
            self.feature = feature
        self.add(f";WIDTH:{width:.5f}")
        note = comment or feature
        self.goto(x, y, e=e, speed=speed, comment=note)


def _type_name(feature):
    return {
        "outer": "Outer wall",
        "inner": "Inner wall",
        "gap": "Gap infill",
        "gyroid": "Sparse infill",
        "toe": "Outer wall",
        "travel": "Travel",
    }.get(feature, feature)


def _header() -> list:
    from gyroid import PERIOD_SCALE

    period = 4.2 * PERIOD_SCALE
    return [
        "; EXPERIMENTAL CANDIDATE — UNAUTHORIZED FOR PRINTER EXECUTION",
        "; Phase 1 native slicer. Do not print. Do not upload. Not production.",
        "; ApexCore 95A, 1.00 mm nozzle, 1.75 mm filament, 225 C, pressure advance 0.05",
        "; physical layer height 0.46 mm. Belt map applied once: X=x+140, Y=sqrt(2)*z, Z=y+z",
        "; in-plane length is sqrt(dX^2+dY^2). Wide-bead area is not used below 0.46 mm.",
        f"; substitute gyroid sin(kx)cos(ky)+sin(ky)cos(kz)+sin(kz)cos(kx), k=2*pi/{period:.4f}",
        f"; The substitute is not the original gyroid. Period {period:.4f} mm is not a 26% claim.",
        "; A ramp slice is not an insole.",
        "; Layer change matches the physically printed V3 belt advance: G1 Z at the belt-center seam.",
        "; Disk clearance is risk information versus V3 only. It is not an acceptance criterion.",
        "; HEADER_BLOCK_END",
        "",
        "; EXECUTABLE_BLOCK_START",
        "M201 X5000 Y5000 Z100 E5000",
        "M203 X500 Y500 Z20 E60",
        "M204 P10000 R1000 T10000",
        "M205 X10.00 Y10.00 Z0.40 E2.50",
        "PRINT_START",
        f"M104 S{TEMP_C}",
        "M105",
        f"M109 S{TEMP_C}",
        f"SET_PRESSURE_ADVANCE ADVANCE={PRESSURE_ADVANCE:.2f}",
        "M82",
        "M83",
        "M106 S127",
        "M106 P1 S63",
        "G90",
        "M83",
        "M204 S4000",
    ]


def _footer(filament_mm: float) -> list:
    return [
        "M106 S0",
        "M106 P1 S0",
        ";TYPE:Custom",
        "; filament end gcode",
        "M107",
        "G92 E0",
        f"G1 E-{1.0:.5f} F{feed(RETRACT_SPEED)}",
        "G90",
        "G91",
        "G92 Z0",
        "G28 Y",
        "G28 X",
        "M104 S0",
        "M140 S0",
        "G92 Z0",
        "M82",
        "M104 S0",
        "PRINT_END",
        "; EXECUTABLE_BLOCK_END",
        f"; filament used [mm] = {filament_mm:.2f}",
        "; experimental candidate. Unauthorized for printer execution.",
        f"; ramp flow ceiling {FLOW_RAMP_MAX:.2f} mm^3/s. Absolute ceiling {FLOW_ABS_MAX:.2f} mm^3/s.",
    ]


def _anchor_overlaps(plan):
    if not plan.gyroid_polylines or plan.inner_rect is None or plan.gyroid_width is None:
        return []
    xmin, ymin, xmax, ymax = plan.inner_rect
    gap_target = (plan.gyroid_width + plan.width) / 2.0 - 0.230
    overlaps = []
    for chain in plan.gyroid_polylines:
        closest = min(
            min(x - xmin, xmax - x, y - ymin, ymax - y) for x, y in chain
        )
        overlaps.append((plan.gyroid_width + plan.width) / 2.0 - closest)
    return overlaps


def _adjacent_gyroid(plans) -> dict:
    """Envelope overlap of substitute-gyroid segments with the next sparse layer."""
    from statistics import median

    from shapely.geometry import LineString
    from shapely.strtree import STRtree

    sparse = [p for p in plans if p.gyroid_polylines and p.gyroid_width]
    values = []
    for left, right in zip(sparse, sparse[1:]):
        if right.index != left.index + 1:
            continue
        geoms = []
        for chain in right.gyroid_polylines:
            for a, b in zip(chain, chain[1:]):
                if a != b:
                    geoms.append(LineString([a, b]))
        if not geoms:
            continue
        tree = STRtree(geoms)
        reach = (left.gyroid_width + right.gyroid_width) / 2.0 + 0.5
        for chain in left.gyroid_polylines:
            for a, b in zip(chain, chain[1:]):
                if a == b:
                    continue
                seg = LineString([a, b])
                hits = tree.query(seg.buffer(reach))
                if len(hits) == 0:
                    dist = reach
                else:
                    dist = min(float(seg.distance(geoms[int(i)])) for i in hits)
                values.append((left.gyroid_width + right.gyroid_width) / 2.0 - dist)
    if not values:
        return {"samples": 0}
    positive = sum(1 for v in values if v > 0)
    return {
        "samples": len(values),
        "median_mm": float(median(values)),
        "positive_fraction": positive / len(values),
        "min_mm": min(values),
        "max_mm": max(values),
    }


def build_gcode(sections, *, ramp_flow: bool = True) -> tuple[str, dict]:
    plans = []
    rejected_narrow = []
    for section in sections:
        try:
            plans.append(plan_section(section, ramp_flow=ramp_flow))
        except NarrowBead as exc:
            # w < h. Report the layer and do not invent a narrow-bead formula.
            rejected_narrow.append(
                {"layer": section.index, "z": section.c, "reason": str(exc)}
            )
    if not plans:
        raise RuntimeError("no layer had a bead at least as wide as the layer height")
    return emit_plans(plans, ramp_flow=ramp_flow, rejected_narrow=rejected_narrow)


def emit_plans(plans, *, ramp_flow, rejected_narrow):
    out = Emitter()
    advances = []
    prev = None
    for plan in plans:
        path, _, _ = advance_path(
            plan.seam_x, plan.seam_y, 0.0 if prev is None else prev.c, plan.c, None
        )
        if prev is None:
            record = {
                "index": plan.index,
                "prior_bead": False,
                "path": describe(plan.c),
                "y_seam_after": plan.seam_y,
                "z_after": plan.c,
                "note": "no deposited bead before the first layer",
            }
        else:
            extra = []
            for y, width in prev.horizontal_beads:
                if abs(y - prev.seam_y) < 1e-6 and abs(width - prev.belt_width) < 1e-9:
                    continue
                extra.append((y, prev.c, width))
            measured = measure_path(
                path, prev.seam_y, prev.c, prev.belt_width, extra_beads=extra
            )
            legacy_path, y_lift, capped = legacy_lift_path(
                prev.seam_x, prev.seam_y, prev.c, plan.c, prev.top_y
            )
            legacy = measure_path(
                legacy_path, prev.seam_y, prev.c, prev.belt_width, extra_beads=extra
            )
            measured.update(
                {
                    "index": plan.index,
                    "prior_bead": True,
                    "path": describe(plan.c),
                    "y_seam_after": plan.seam_y,
                    "z_after": plan.c,
                    "top_y": prev.top_y,
                    "legacy_lift_y": y_lift,
                    "legacy_lift_capped": capped,
                    "legacy_lift_contact_mm": legacy["path_ellipse_contact_mm"],
                    "v3_style_pure_z_contact_mm": pure_z_contact(
                        prev.belt_width, plan.c - prev.c
                    ),
                }
            )
            record = measured
        advances.append(record)

        kind = "SPARSE" if plan.kind == "sparse" else "SOLID"
        out.add(";LAYER_CHANGE")
        out.add(f";Z:{plan.c:.3f}")
        out.add(f";HEIGHT:{math.sqrt(2) * 0.46:.6f}")
        out.add(
            f"; STATION={plan.station:.3f} THICKNESS={plan.thickness:.3f} {kind} "
            f"N={plan.n_beads} W={plan.width:.5f}"
        )
        out.add(";PHYSICAL_LAYER_HEIGHT:0.460")
        out.add(";C_SEAM_CENTERED_BELT_ADVANCE")
        out.add(f"; {record['path']}")
        if record.get("prior_bead") and record.get("return_nozzle_gap_mm") is not None:
            out.add(
                "; risk vs V3 disk model: nozzle gap at the seam after this Z advance "
                f"is {record['return_nozzle_gap_mm']:.3f} mm (not an acceptance test)"
            )
        out.add("G92 E0")
        out.feature = None
        if prev is not None:
            out.goto(e=-q5(RETRACT_MM), speed=RETRACT_SPEED)
        elif out.x is None:
            out.goto(x=plan.seam_x, y=plan.seam_y, speed=SPEED_TRAVEL, comment="approach seam")
        out.goto(z=plan.c, speed=SPEED_ADVANCE, comment="V3 belt advance")
        if prev is not None:
            if (prev.seam_x, prev.seam_y) != (plan.seam_x, plan.seam_y):
                out.goto(x=plan.seam_x, y=plan.seam_y, speed=SPEED_TRAVEL, comment="underside seam adjustment")
            out.goto(e=q5(RETRACT_MM), speed=RETRACT_SPEED)
        if plan.kind == "sparse" and plan.gyroid_polylines:
            from gyroid import PERIOD_SCALE

            period = 4.2 * PERIOD_SCALE
            out.add(f"; CUSTOM_GYROID substitute zero isosurface; period {period:.4f} mm; not a 26% claim")
            out.add(f"; gyroid phase is the point height k*z, k=2*pi/{period:.4f}, not a fixed-height layer index")
        for move in plan.moves:
            if move.feature == "travel":
                # Gyroid travels are interior motion, not the belt advance. Mark
                # the feature before the first one so a direct XY hop is not
                # folded into the bare-Z layer change.
                if move.comment.startswith("gyroid") and out.feature != "gyroid":
                    out.add(";TYPE:Sparse infill")
                    out.feature = "gyroid"
                elif move.comment and out.feature != "travel" and out.feature != "gyroid":
                    out.feature = "travel"
                out.goto(x=move.x, y=move.y, speed=move.speed, comment=move.comment)
            else:
                out.extrude_to(
                    move.x,
                    move.y,
                    move.width,
                    move.speed,
                    move.feature,
                    move.comment,
                    ramp_flow=ramp_flow,
                )
        prev = plan

    body = out.lines
    lines = _header() + body + _footer(out.filament)
    text = "\n".join(lines) + "\n"
    overlaps = []
    for plan in plans:
        overlaps.extend(_anchor_overlaps(plan))
    adjacent = _adjacent_gyroid(plans)
    report = {
        "layers": len(plans),
        "extrusions": out.extrusions,
        "filament_mm": out.filament,
        "peak_flow_mm3_s": out.peak_flow,
        "narrow_beads": out.narrow,
        "rejected_narrow": rejected_narrow,
        "advances": advances,
        "anchor_overlaps": overlaps,
        "adjacent_gyroid": adjacent,
        "plans": plans,
    }
    return text, report
