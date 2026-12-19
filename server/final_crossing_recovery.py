"""Bounded recovery for exported travels that ``inspect_final_gcode`` would count.

The native planner grades wall hits on the millimetre the file will print, but
several repair helpers still test the unrounded chord. A 0.001 mm round can
turn a miss into an inner-wall crossing. Tiny inner loops (area under 0.5 mm²)
are also dropped by ``_wall_loops``, so inset recovery never sees them. Native
``_validate`` checks the 0.05 mm outline meter and does not re-count wall
crossings, so the slice can return ``ok`` and ``validate_final_gcode`` then
rejects the exported text.

This module runs only after export, and only when that inspection already
counts a perimeter or inner crossing. A file that already passes is returned
as the same string. Recovery rewrites the offending travel through printed
wall vertices. It does not change ``validate_final_gcode`` or its seam
tolerances. If no bounded detour clears the counted crossings, the original
text is returned and the existing validator still rejects it.
"""
from __future__ import annotations

import math
import time
from typing import Any

from server.final_gcode import (
    INNER_SEAM_MM,
    OUTER,
    OVERHANG,
    SEAM_MM,
    _INNER,
    _MOTION,
    _near,
    _num,
    _segment_hits,
    _words,
    inspect_final_gcode,
    travel_crosses_edge,
)
from server.printers import get_printer, resolve_printer

_MAX_PASSES = 3
_MAX_TRAVELS = 32
_MAX_CANDIDATES = 24
_MAX_WAYPOINTS = 6
_MAX_CROSSED_EDGES = 8


def recover_final_crossings(
    gcode: str, printer: str | None, report: dict[str, Any] | None = None
) -> tuple[str, dict[str, Any] | None]:
    """Re-route counted crossings. Unchanged text when inspection already passes.

    Returns ``(text, diagnostics)``. ``diagnostics`` is None when recovery did
    not activate. The G-code never receives a comment or a telemetry line.
    ``report`` is the inspection of ``gcode`` when the caller already ran it.
    """
    printer_id = resolve_printer(printer)
    before = report if report is not None else inspect_final_gcode(gcode, printer_id)
    if before["perimeter_crossings"] == 0 and before["inner_crossings"] == 0:
        return gcode, None

    started = time.perf_counter()
    spec = get_printer(printer_id)
    x_low = float(spec.x_min_mm)
    x_high = float(spec.x_max_mm)
    text = gcode
    attempts = 0
    events: list[dict[str, Any]] = []
    crossings_before = {
        "perimeter": int(before["perimeter_crossings"]),
        "inner": int(before["inner_crossings"]),
    }

    for _pass in range(_MAX_PASSES):
        layers = _collect_layers(text)
        offending = _counted_travels(layers)
        if not offending:
            break
        lines = text.splitlines()
        changed = False
        for item in offending[:_MAX_TRAVELS]:
            layer = layers[item["layer"]]
            candidates = _candidate_paths(
                item,
                layer,
                x_low,
                x_high,
            )
            recovered = False
            used = 0
            for path in candidates:
                used += 1
                attempts += 1
                if not _path_clears(path, item, layer):
                    continue
                rewritten = _rewrite_travel(lines, item, path)
                if rewritten is None:
                    continue
                trial = "\n".join(rewritten)
                if text.endswith("\n"):
                    trial += "\n"
                trial_report = inspect_final_gcode(trial, printer_id)
                if (
                    trial_report["perimeter_crossings"] + trial_report["inner_crossings"]
                    < item["file_crossings"]
                    and trial_report["negative_travel_y"] == 0
                    and trial_report["x_limit"] == 0
                ):
                    lines = rewritten
                    text = trial
                    recovered = True
                    changed = True
                    item["file_crossings"] = (
                        trial_report["perimeter_crossings"] + trial_report["inner_crossings"]
                    )
                    break
            events.append(
                {
                    "layer": item["layer"],
                    "crossing_type": item["crossing_type"],
                    "attempts": used,
                    "recovered": recovered,
                }
            )
            if item["file_crossings"] == 0:
                break
        if not changed:
            break
        after_pass = inspect_final_gcode(text, printer_id)
        if after_pass["perimeter_crossings"] == 0 and after_pass["inner_crossings"] == 0:
            break

    after = inspect_final_gcode(text, printer_id)
    diagnostics = {
        "activated": True,
        "crossings_before": crossings_before,
        "crossings_after": {
            "perimeter": int(after["perimeter_crossings"]),
            "inner": int(after["inner_crossings"]),
        },
        "recovery_attempts": attempts,
        "elapsed_ms": round((time.perf_counter() - started) * 1000.0, 3),
        "events": events,
    }
    if after["perimeter_crossings"] or after["inner_crossings"]:
        return gcode, diagnostics
    return text, diagnostics


def _collect_layers(gcode: str) -> list[dict[str, Any]]:
    """Layer walls and travels, with the G-code line that emitted each travel."""
    layers: list[dict[str, Any]] = []
    layer: dict[str, Any] | None = None
    typ = ""
    x = y = None
    absolute = True
    relative_e = True
    abs_e = 0.0
    open_travel: int | None = None
    layer_index = -1

    def close_layer() -> None:
        nonlocal layer, open_travel
        if layer is not None:
            layers.append(layer)
        layer = None
        open_travel = None

    for line_no, raw in enumerate(gcode.splitlines()):
        if raw.startswith(";LAYER_CHANGE"):
            close_layer()
            layer_index += 1
            layer = {"index": layer_index, "peri": [], "inner": [], "travels": []}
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
            if y_token is not None:
                y = y_token
            if "E" in words:
                e_token = _num(words.get("E"))
                if e_token is not None:
                    abs_e = e_token
            continue
        if token not in _MOTION:
            continue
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
                approach["final"] = True
                approach["next_type"] = typ
                approach["next_x"] = px
                approach["next_y"] = py
                open_travel = None
            edge = (px, py, x, y)
            if typ == OUTER or typ == OVERHANG:
                layer["peri"].append(edge)
            elif typ == _INNER:
                layer["inner"].append(edge)
            continue
        layer["travels"].append(
            {
                "x0": px,
                "y0": py,
                "x1": x,
                "y1": y,
                "final": False,
                "next_type": "",
                "next_x": None,
                "next_y": None,
                "line": line_no,
                "raw": raw,
            }
        )
        open_travel = len(layer["travels"]) - 1
    close_layer()
    return layers


def _counted_travels(layers: list[dict[str, Any]]) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    file_crossings = 0
    graded: list[tuple[dict[str, Any], dict[str, Any], str]] = []
    for layer in layers:
        travels = layer["travels"]
        if not travels:
            continue
        coords = [(move["x0"], move["y0"], move["x1"], move["y1"]) for move in travels]
        peri = layer["peri"]
        inner = layer["inner"]
        peri_hits = _segment_hits(coords, peri) if peri else [False] * len(travels)
        inner_hits = _segment_hits(coords, inner) if inner else [False] * len(travels)
        for move, peri_hit, inner_hit in zip(travels, peri_hits, inner_hits):
            kinds = []
            if peri_hit and not (
                _near(move["x0"], move["y0"], peri, SEAM_MM) or _near(move["x1"], move["y1"], peri, SEAM_MM)
            ):
                kinds.append("perimeter")
            if inner_hit and not _inner_seam(move, inner):
                kinds.append("inner")
            if not kinds:
                continue
            file_crossings += 1
            graded.append((layer, move, "+".join(kinds)))
    for layer, move, crossing_type in graded:
        found.append(
            {
                "layer": layer["index"],
                "crossing_type": crossing_type,
                "x0": move["x0"],
                "y0": move["y0"],
                "x1": move["x1"],
                "y1": move["y1"],
                "final": move["final"],
                "next_type": move["next_type"],
                "next_x": move["next_x"],
                "next_y": move["next_y"],
                "line": move["line"],
                "raw": move["raw"],
                "file_crossings": file_crossings,
            }
        )
    return found


def _inner_seam(move: dict[str, Any], inner: list[tuple[float, float, float, float]]) -> bool:
    return bool(
        move["final"]
        and move["next_type"] == _INNER
        and move["next_x"] is not None
        and move["next_y"] is not None
        and math.hypot(move["x1"] - move["next_x"], move["y1"] - move["next_y"]) <= INNER_SEAM_MM
        and _near(move["x1"], move["y1"], inner, INNER_SEAM_MM)
    )


def _candidate_paths(
    item: dict[str, Any],
    layer: dict[str, Any],
    x_low: float,
    x_high: float,
) -> list[list[tuple[float, float]]]:
    start = (float(item["x0"]), float(item["y0"]))
    end = (float(item["x1"]), float(item["y1"]))
    peri = layer["peri"]
    inner = layer["inner"]
    edges = list(peri) + list(inner)
    crossed = [
        edge
        for edge in edges
        if travel_crosses_edge(start[0], start[1], end[0], end[1], edge[0], edge[1], edge[2], edge[3])
    ]
    if not crossed or len(crossed) > _MAX_CROSSED_EDGES:
        crossed = crossed[:_MAX_CROSSED_EDGES]
    doors: list[tuple[float, float]] = []
    for edge in crossed:
        for door in ((edge[0], edge[1]), (edge[2], edge[3])):
            printed = (round(door[0], 3), round(door[1], 3))
            if printed == (round(start[0], 3), round(start[1], 3)):
                continue
            if printed == (round(end[0], 3), round(end[1], 3)):
                continue
            if printed not in doors:
                doors.append(printed)

    candidates: list[list[tuple[float, float]]] = []
    seen: set[tuple[tuple[float, float], ...]] = set()

    def add(path: list[tuple[float, float]]) -> None:
        if len(path) < 3 or len(path) - 2 > _MAX_WAYPOINTS:
            return
        if any(point[1] < -1e-9 or point[0] < x_low - 1e-9 or point[0] > x_high + 1e-9 for point in path):
            return
        key = tuple((round(p[0], 3), round(p[1], 3)) for p in path)
        if key in seen:
            return
        seen.add(key)
        candidates.append([(float(p[0]), float(p[1])) for p in key])

    for door in doors:
        add([start, door, end])
        if len(candidates) >= _MAX_CANDIDATES:
            return candidates
    # Two-door walks, nearest doors first. Bounded so a dense wall cannot
    # explode the search.
    ordered = sorted(doors, key=lambda door: math.hypot(door[0] - start[0], door[1] - start[1]))
    limit = min(len(ordered), 8)
    for i in range(limit):
        for j in range(limit):
            if i == j:
                continue
            add([start, ordered[i], ordered[j], end])
            if len(candidates) >= _MAX_CANDIDATES:
                return candidates
    return candidates


def _path_clears(path: list[tuple[float, float]], item: dict[str, Any], layer: dict[str, Any]) -> bool:
    peri = layer["peri"]
    inner = layer["inner"]
    last = len(path) - 2
    for index, (left, right) in enumerate(zip(path, path[1:])):
        x0, y0 = left
        x1, y1 = right
        if peri and _hits(x0, y0, x1, y1, peri):
            if not (_near(x0, y0, peri, SEAM_MM) or _near(x1, y1, peri, SEAM_MM)):
                return False
        if inner and _hits(x0, y0, x1, y1, inner):
            seam_move = {
                "x1": x1,
                "y1": y1,
                "final": bool(item["final"]) and index == last,
                "next_type": item["next_type"],
                "next_x": item["next_x"],
                "next_y": item["next_y"],
            }
            if not _inner_seam(seam_move, inner):
                return False
    return True


def _hits(x0: float, y0: float, x1: float, y1: float, edges: list[tuple[float, float, float, float]]) -> bool:
    for edge in edges:
        if travel_crosses_edge(x0, y0, x1, y1, edge[0], edge[1], edge[2], edge[3]):
            return True
    return False


def _rewrite_travel(
    lines: list[str],
    item: dict[str, Any],
    path: list[tuple[float, float]],
) -> list[str] | None:
    line_no = int(item["line"])
    if line_no < 0 or line_no >= len(lines):
        return None
    raw = lines[line_no]
    semi = raw.find(";")
    body = raw if semi < 0 else raw[:semi]
    comment = "" if semi < 0 else raw[semi:]
    words = body.split()
    if not words:
        return None
    feed = ""
    for word in words:
        if word[:1].upper() == "F":
            feed = " " + word
            break
    command = words[0]
    replacement = []
    for point in path[1:]:
        replacement.append(f"{command} X{point[0]:.3f} Y{point[1]:.3f}{feed}")
    if comment:
        replacement[-1] = replacement[-1] + " " + comment
    return lines[:line_no] + replacement + lines[line_no + 1 :]
