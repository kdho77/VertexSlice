"""Check the G-code text a printer will actually run.

``build_gcode`` validates the native toolpath, then ``export_gcode`` still
rewrites it. Apex V2 clamps non-extruding Y below 0 to 0.090 and writes that
Y with three decimals. Apex V1 does that after shifting model X by -5 mm,
offsetting Z by the priming advance, and replacing the bookends. E and F on
an existing move are not rewritten. A clamp or a rounded coordinate can turn
a route that already passed into a wall crossing or a move outside the bed.
This parser reads the exported text and rejects that file. It does not change
the text, and it does not clamp a bad coordinate into a pass.

Perimeter and inner-wall counts use the production grader's segment test and
its seam exclusions (0.3 mm outer, 0.05 mm inner). Those tolerances are not
loosened here. Clear crossings are the same orientation test, evaluated in
bulk. Pairs that sit on the tolerance boundary use ``travel_crosses_edge``.
"""
from __future__ import annotations

import math
import os
import sys
import time
from decimal import Decimal
from pathlib import Path

import numpy as np

from server import printers as _printers
from server.printers import PrinterLimitError, _MOTION, _g28_axes

_G2B = Path(__file__).resolve().parents[1] / "scripts" / "g2b_heelmod"
if str(_G2B) not in sys.path:
    sys.path.insert(0, str(_G2B))

from check_travel_wall_crossings import (  # noqa: E402
    INNER_SEAM_MM,
    OUTER,
    OVERHANG,
    SEAM_MM,
    point_seg_dist,
    travel_crosses_edge,
)

# Same cut the native scan uses on an XY extrusion word. E=0 is a dry wipe.
_BAD_E_MM = 20.0
# 1.5 and 1.50 are one retract length. A pair that disagrees by a gcode
# micron was not the pair the emitter wrote.
_REPRIME_MATCH_MM = 0.001
# Same eps as travel_crosses_edge. A wider band is handed to that function
# so a near-collinear pair is not decided by the bulk test.
_CROSS_EPS = 1e-7
_AMBIGUOUS = 1e-5
_CHUNK = 256
_AXIS = frozenset("XYZEF")
_INNER = "Inner wall"


def _words(body: str) -> dict[str, str]:
    found: dict[str, str] = {}
    for part in body.split():
        if len(part) < 2:
            continue
        key = part[0].upper()
        if key in _AXIS:
            found[key] = part[1:]
    return found


def _num(token: str | None) -> float | None:
    if token is None:
        return None
    try:
        return float(token)
    except ValueError:
        return None


def _outside(value: float, low: float, high: float) -> bool:
    return value < low - 1e-9 or value > high + 1e-9


def _near(x: float, y: float, edges: list[tuple[float, float, float, float]], tol: float) -> bool:
    for ex0, ey0, ex1, ey1 in edges:
        if point_seg_dist(x, y, ex0, ey0, ex1, ey1) <= tol:
            return True
    return False


def _segment_hits(
    travels: list[tuple[float, float, float, float]],
    edges: list[tuple[float, float, float, float]],
) -> np.ndarray:
    """True when a travel crosses an edge in its interior.

    The bulk test is the proper-intersection branch of
    ``travel_crosses_edge``. Anything within ``_AMBIGUOUS`` of collinear or
    of an endpoint is decided by that function, so the seam numbers stay
    the ones the production grader already uses.
    """
    mask = np.zeros(len(travels), dtype=bool)
    if not travels or not edges:
        return mask
    edge_arr = np.asarray(edges, dtype=np.float64)
    cx = edge_arr[:, 0][None, :]
    cy = edge_arr[:, 1][None, :]
    dx = edge_arr[:, 2][None, :]
    dy = edge_arr[:, 3][None, :]
    for start in range(0, len(travels), _CHUNK):
        block = travels[start : start + _CHUNK]
        arr = np.asarray(block, dtype=np.float64)
        ax = arr[:, 0][:, None]
        ay = arr[:, 1][:, None]
        bx = arr[:, 2][:, None]
        by = arr[:, 3][:, None]
        abx = bx - ax
        aby = by - ay
        o1 = abx * (cy - ay) - aby * (cx - ax)
        o2 = abx * (dy - ay) - aby * (dx - ax)
        cdx = dx - cx
        cdy = dy - cy
        o3 = cdx * (ay - cy) - cdy * (ax - cx)
        o4 = cdx * (by - cy) - cdy * (bx - cx)
        proper = (o1 * o2 < -_CROSS_EPS) & (o3 * o4 < -_CROSS_EPS)
        near = (
            (np.abs(o1) <= _AMBIGUOUS)
            | (np.abs(o2) <= _AMBIGUOUS)
            | (np.abs(o3) <= _AMBIGUOUS)
            | (np.abs(o4) <= _AMBIGUOUS)
        )
        hit = (proper & ~near).any(axis=1)
        ambiguous = np.nonzero(near)
        for row, col in zip(ambiguous[0].tolist(), ambiguous[1].tolist()):
            if hit[row]:
                continue
            travel = block[row]
            edge = edges[col]
            if travel_crosses_edge(
                travel[0], travel[1], travel[2], travel[3],
                edge[0], edge[1], edge[2], edge[3],
            ):
                hit[row] = True
        mask[start : start + len(block)] = hit
    return mask


def _grade_layer(layer: dict, report: dict) -> None:
    travels = layer["travels"]
    if not travels:
        return
    coords = [tuple(move[:4]) for move in travels]
    peri = layer["peri"]
    if peri:
        hits = _segment_hits(coords, peri)
        for flag, move in zip(hits, travels):
            if not flag:
                continue
            x0, y0, x1, y1 = move[0], move[1], move[2], move[3]
            if _near(x0, y0, peri, SEAM_MM) or _near(x1, y1, peri, SEAM_MM):
                continue
            report["perimeter_crossings"] += 1
            _example(report, f"perimeter X{x0:.3f} Y{y0:.3f} -> X{x1:.3f} Y{y1:.3f}")
    inner = layer["inner"]
    if not inner:
        return
    hits = _segment_hits(coords, inner)
    for flag, move in zip(hits, travels):
        if not flag:
            continue
        x0, y0, x1, y1, final, next_type, next_x, next_y = move
        on_seam = False
        if (
            final
            and next_type == _INNER
            and next_x is not None
            and next_y is not None
            and math.hypot(x1 - next_x, y1 - next_y) <= INNER_SEAM_MM
            and _near(x1, y1, inner, INNER_SEAM_MM)
        ):
            on_seam = True
        if on_seam:
            continue
        report["inner_crossings"] += 1
        _example(report, f"inner X{x0:.3f} Y{y0:.3f} -> X{x1:.3f} Y{y1:.3f}")


def _example(report: dict, text: str) -> None:
    if len(report["examples"]) < 4:
        report["examples"].append(text)


def _empty_report(printer_id: str) -> dict:
    return {
        "printer": printer_id,
        "ok": False,
        "perimeter_crossings": 0,
        "inner_crossings": 0,
        "negative_travel_y": 0,
        "extrusion_below_y": 0,
        "x_limit": 0,
        "bad_e": 0,
        "retract_pairs": 0,
        "belt_backward": 0,
        "belt_z_home": 0,
        "belt_revolution_ok": True,
        "belt_travel_mm": "0",
        "examples": [],
        "elapsed_s": 0.0,
    }


def inspect_final_gcode(gcode: str, printer: str) -> dict:
    """Parse ``gcode`` and report broken final-text invariants.

    The string is not modified. ``ok`` is false when the printer must not
    run it. Apex V1 also requires the belt travel already required by export:
    one revolution, and no backward move.
    """
    started = time.perf_counter()
    # Look up through the printers module so a configured revolution, not a
    # copy captured at import, is the limit this file is judged against.
    spec = _printers.get_printer(printer)
    report = _empty_report(spec.printer_id)
    x_low = float(spec.x_min_mm)
    x_high = float(spec.x_max_mm)
    x = y = None
    absolute = True
    relative_e = True
    abs_e = 0.0
    logical_z = Decimal(0)
    belt = Decimal(0)
    open_retract: float | None = None
    typ = ""
    layer = None
    open_travel = None

    def close_layer() -> None:
        nonlocal layer, open_travel
        if layer is not None:
            _grade_layer(layer, report)
        layer = None
        open_travel = None

    for raw in gcode.splitlines():
        if raw.startswith(";LAYER_CHANGE"):
            close_layer()
            layer = {"peri": [], "inner": [], "travels": []}
            open_travel = None
            continue
        if raw.startswith(";TYPE:"):
            typ = raw[6:].strip()
            continue
        semi = raw.find(";")
        body = raw if semi < 0 else raw[:semi]
        body = body.strip()
        if not body:
            continue
        token = body.split(None, 1)[0].upper()
        if token == "M83":
            relative_e = True
            continue
        if token == "M82":
            relative_e = False
            continue
        if token == "G90":
            absolute = True
            continue
        if token == "G91":
            absolute = False
            continue
        words = _words(body) if token in _MOTION or token in {"G92", "G28"} else {}
        if token == "G92":
            x_token = _num(words.get("X"))
            y_token = _num(words.get("Y"))
            if x_token is not None:
                x = x_token
                if _outside(x, x_low, x_high):
                    report["x_limit"] += 1
                    _example(report, f"x_limit G92 X{x:.3f}")
            if y_token is not None:
                y = y_token
                if y < -1e-9:
                    report["negative_travel_y"] += 1
                    _example(report, f"negative_travel_y G92 Y{y:.3f}")
            if "Z" in words:
                logical_z = Decimal(words["Z"])
            if "E" in words:
                e_token = _num(words.get("E"))
                if e_token is not None:
                    abs_e = e_token
            continue
        if token == "G28":
            axes = _g28_axes(raw)
            if not axes or "Z" in axes:
                report["belt_z_home"] += 1
                _example(report, "belt_z_home " + body)
            continue
        if token not in _MOTION:
            continue
        z_token = words.get("Z")
        if z_token is not None:
            try:
                z_value = Decimal(z_token)
            except Exception:
                z_value = None
            if z_value is not None:
                if absolute:
                    delta = z_value - logical_z
                    logical_z = z_value
                else:
                    delta = z_value
                    logical_z += z_value
                if delta < 0:
                    report["belt_backward"] += 1
                    _example(report, f"belt_backward Z{z_token}")
                belt += delta
        px, py = x, y
        x_token = _num(words.get("X"))
        y_token = _num(words.get("Y"))
        if x_token is not None:
            x = x_token if absolute or x is None else x + x_token
        if y_token is not None:
            y = y_token if absolute or y is None else y + y_token
        de = 0.0
        has_e = "E" in words
        if has_e:
            e_token = _num(words.get("E"))
            if e_token is None:
                has_e = False
            elif relative_e:
                de = e_token
            else:
                de = e_token - abs_e
                abs_e = e_token
        moved_xy = x_token is not None or y_token is not None
        extruding = moved_xy and has_e and de > 1e-9
        # Either end below 0 is the move the nozzle runs. A line whose own
        # Y word is positive can still start from a G92 that left Y negative.
        y_below = (y is not None and y < -1e-9) or (py is not None and py < -1e-9)
        if moved_xy and y_below:
            shown = y if y is not None and y < -1e-9 else py
            if extruding:
                report["extrusion_below_y"] += 1
                _example(report, f"extrusion_below_y Y{shown:.3f}")
            else:
                report["negative_travel_y"] += 1
                _example(report, f"negative_travel_y Y{shown:.3f}")
        if moved_xy and (
            (x is not None and _outside(x, x_low, x_high))
            or (px is not None and _outside(px, x_low, x_high))
        ):
            report["x_limit"] += 1
            shown = x if x is not None else px
            _example(report, f"x_limit X{shown:.3f}")
        e_only = has_e and not moved_xy and z_token is None
        if e_only and de < -1e-9:
            if open_retract is not None:
                report["retract_pairs"] += 1
                _example(report, f"retract_pairs double {de:.3f}")
            open_retract = -de
        elif e_only and de > 1e-9:
            if open_retract is None:
                pass
            elif abs(de - open_retract) > _REPRIME_MATCH_MM:
                report["retract_pairs"] += 1
                _example(report, f"retract_pairs reprime {de:.3f} != {open_retract:.3f}")
                open_retract = None
            else:
                open_retract = None
        elif de > 1e-9 and open_retract is not None:
            report["retract_pairs"] += 1
            _example(report, f"retract_pairs missing_reprime before E{de:.3f}")
            open_retract = None
        if moved_xy and has_e and (de < -1e-9 or de > _BAD_E_MM):
            report["bad_e"] += 1
            _example(report, f"bad_e E{de:.5f}")
        if px is None or py is None or x is None or y is None or not moved_xy:
            continue
        if math.hypot(x - px, y - py) <= 1e-6:
            continue
        if layer is None:
            continue
        if has_e and abs(de) <= 1e-9 and typ in (OUTER, _INNER, OVERHANG):
            continue
        if de > 1e-9:
            if open_travel is not None and open_travel < len(layer["travels"]):
                approach = layer["travels"][open_travel]
                approach[4] = True
                approach[5] = typ
                approach[6] = px
                approach[7] = py
                open_travel = None
            edge = (px, py, x, y)
            if typ == OUTER or typ == OVERHANG:
                layer["peri"].append(edge)
            elif typ == _INNER:
                layer["inner"].append(edge)
            continue
        layer["travels"].append([px, py, x, y, False, "", None, None])
        open_travel = len(layer["travels"]) - 1

    close_layer()
    report["belt_travel_mm"] = format(belt, "f")
    if spec.belt_revolution_mm is not None and belt != spec.belt_revolution_mm:
        report["belt_revolution_ok"] = False
        _example(
            report,
            f"belt_revolution {format(belt, 'f')} != {format(spec.belt_revolution_mm, 'f')}",
        )
    report["elapsed_s"] = time.perf_counter() - started
    report["ok"] = not any(
        (
            report["perimeter_crossings"],
            report["inner_crossings"],
            report["negative_travel_y"],
            report["extrusion_below_y"],
            report["x_limit"],
            report["bad_e"],
            report["retract_pairs"],
            report["belt_backward"],
            report["belt_z_home"],
            not report["belt_revolution_ok"],
        )
    )
    return report


def _reason(report: dict) -> str:
    keys = (
        "perimeter_crossings",
        "inner_crossings",
        "negative_travel_y",
        "extrusion_below_y",
        "x_limit",
        "bad_e",
        "retract_pairs",
        "belt_backward",
        "belt_z_home",
    )
    parts = [f"{key}={report[key]}" for key in keys if report[key]]
    if not report["belt_revolution_ok"]:
        parts.append("belt_revolution")
    example = ""
    if report["examples"]:
        example = " example " + report["examples"][0]
    return (
        "final gcode rejected: "
        + ", ".join(parts)
        + example
        + "; the export invalidated this route and the file was not delivered"
    )


def validate_final_gcode(gcode: str, printer: str, report: dict | None = None) -> dict:
    """Raise ``PrinterLimitError`` when the exported text is not safe to run.

    A passing file is returned only as this report. The G-code string is
    left untouched, so a route that still satisfies the invariants keeps
    the bytes export already produced. ``report`` is the inspection of this
    same text, when the caller already has it. The decision is the one a
    fresh inspection would make.
    """
    if report is None:
        report = inspect_final_gcode(gcode, printer)
    _trace_validation(report, printer)
    if report["ok"]:
        return report
    raise PrinterLimitError(_reason(report))


def _trace_validation(report: dict, printer: str) -> None:
    """Append one timing line when ``VS_FINAL_GCODE_TRACE`` is set.

    Unset, the export path does not open a file and does not change the
    report. The line is the seconds ``inspect_final_gcode`` already measured.
    """
    path = os.environ.get("VS_FINAL_GCODE_TRACE", "").strip()
    if not path:
        return
    line = f"{os.getpid()} {printer} {report['elapsed_s']:.6f} {int(bool(report['ok']))}\n".encode()
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o644)
    try:
        os.write(fd, line)
    finally:
        os.close(fd)
