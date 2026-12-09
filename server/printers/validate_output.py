"""Checks for a PodoPrinter SOLE file. Hardware is not contacted."""
from __future__ import annotations

import math
import re
from pathlib import Path

from server.printers.dialect import _code, _command, _norm, _words
from server.printers.registry import PODOPRINTER_SOLE, PrinterProfile

_KLIPPER = (
    "PRINT_START",
    "PRINT_END",
    "SET_PRESSURE_ADVANCE",
    "SET_GCODE_OFFSET",
    "SET_VELOCITY_LIMIT",
    "BED_MESH_CLEAR",
)
_MOTION = ("M201", "M203", "M204", "M205", "M566", "M572", "M562", "M567", "M107", "G28")
_COMMENT_VALUE = re.compile(r"^; podo-([a-z0-9-]+): (.+)$")


class PodoValidationError(ValueError):
    pass


def _fail(message: str) -> None:
    raise PodoValidationError(message)


def validate_podoprinter_gcode(text: str, printer: PrinterProfile = PODOPRINTER_SOLE) -> dict:
    """Items 9 and 10, plus the pose left by G32.

    Returns the measured extents, filament, and belt advance.
    """
    commands = []
    for line in text.splitlines():
        code = _code(line)
        if not code:
            continue
        cmd = _norm(_command(code))
        commands.append((cmd, code, _words(code)))
        base = cmd.split(".", 1)[0]
        if cmd in _KLIPPER or cmd.startswith("SET_") or base in _MOTION:
            _fail(f"refused command {cmd}")
        if cmd == "M106":
            fan = int(float(_words(code).get("P", "0")))
            if fan != printer.part_fan:
                _fail(f"fan {fan} is not the part fan")

    g32 = [i for i, (cmd, _, _) in enumerate(commands) if cmd == "G32"]
    if len(g32) != 1:
        _fail(f"expected one G32, found {len(g32)}")
    first_g1 = next(i for i, (cmd, _, _) in enumerate(commands) if cmd in {"G0", "G1"})
    if first_g1 < g32[0]:
        _fail("a move is commanded before G32")
    between = commands[g32[0] + 1 : first_g1]
    names = [cmd for cmd, _, _ in between]
    if "G91" in names:
        _fail("relative XYZ is set between G32 and the first move")
    if "G90" not in names or "M83" not in names or "G92" not in names:
        _fail("G90, M83, and G92 Z0 must follow G32 before any move")
    if not any(cmd == "G92" and "Z" in words and "X" not in words and "Y" not in words for cmd, _, words in between):
        _fail("G92 Z0 must set the belt origin after G32")
    if not any(cmd == "M109" for cmd, _, _ in between):
        _fail("nozzle temperature must be sent again after G32")
    if not any(cmd == "M190" for cmd, _, _ in between):
        _fail("belt temperature must be sent again after G32")

    meta = {}
    for line in text.splitlines():
        match = _COMMENT_VALUE.match(line.strip())
        if match:
            meta[match.group(1)] = match.group(2).strip()
    layer_mm = float(meta["layer-mm"])
    step_mm = float(meta["belt-step-mm"])
    e_per_mm = float(meta["e-per-mm"])
    expected_step = layer_mm / math.sin(math.radians(printer.belt_angle_deg or 45.0))
    if abs(step_mm - expected_step) > 1e-3:
        _fail(f"belt step {step_mm} does not match layer {layer_mm} at 45 deg")

    abs_xyz = True
    x = y = z = None
    z_floor = None
    xs: list[float] = []
    ys: list[float] = []
    zs: list[float] = []
    filament = 0.0
    positive_e_seen = False
    heated = False
    objects: list[str] = []
    for line in text.splitlines():
        if line.startswith("; printing object "):
            name = line.split()[3]
            if name not in objects:
                objects.append(name)
        code = _code(line)
        if not code:
            continue
        cmd = _norm(_command(code))
        words = _words(code)
        if cmd == "G90":
            abs_xyz = True
        elif cmd == "G91":
            abs_xyz = False
        elif cmd == "G92" and "Z" in words:
            z = float(words["Z"])
            z_floor = z
        elif cmd == "M109":
            temp = float(words["S"])
            if temp > printer.max_nozzle_c:
                _fail(f"nozzle {temp} C exceeds {printer.max_nozzle_c:g}")
            heated = True
        elif cmd == "M190":
            temp = float(words["S"])
            if temp > printer.max_belt_c:
                _fail(f"belt {temp} C exceeds {printer.max_belt_c:g}")
        elif cmd in {"G0", "G1"}:
            start = (x, y, z)
            for axis, attr in (("X", "x"), ("Y", "y"), ("Z", "z")):
                if axis not in words:
                    continue
                value = float(words[axis])
                current = {"x": x, "y": y, "z": z}[attr]
                if abs_xyz:
                    updated = value
                else:
                    updated = (current or 0.0) + value
                if attr == "x":
                    x = updated
                elif attr == "y":
                    y = updated
                else:
                    z = updated
            if z is not None and z_floor is not None and z < z_floor - 1e-4:
                _fail(f"belt moved backward to Z{z:.3f}")
            if z is not None:
                z_floor = z
            if x is not None:
                if x < printer.x_min - printer.position_tolerance_mm or x > printer.x_max + printer.position_tolerance_mm:
                    _fail(f"X {x:.3f} is outside {printer.x_min:g}..{printer.x_max:g}")
            if y is not None:
                if y < printer.y_min - printer.position_tolerance_mm or y > printer.y_max + printer.position_tolerance_mm:
                    _fail(f"Y {y:.3f} is outside {printer.y_min:g}..{printer.y_max:g}")
            if "E" in words and float(words["E"]) > 0:
                if not heated:
                    _fail("extrusion before the nozzle wait")
                if not positive_e_seen:
                    positive_e_seen = True
                de = float(words["E"])
                filament += de
                if all(v is not None for v in start) and None not in (x, y, z):
                    path = math.dist(start, (x, y, z))  # type: ignore[arg-type]
                    if path > 0.05:
                        actual = de / path
                        if abs(actual - e_per_mm) / e_per_mm > 0.08:
                            _fail(f"E/mm {actual:.4f} is off the material value {e_per_mm:.4f}")
                if x is not None:
                    xs.append(x)
                if y is not None:
                    ys.append(y)
                if z is not None:
                    zs.append(z)
    if len(objects) != 1:
        _fail(f"one insole per file, found {len(objects)}")
    if not positive_e_seen:
        _fail("file has no extrusion")
    if not zs:
        _fail("file has no belt position")
    # Distinct belt stations advance by the 45 deg step.
    stations = []
    for value in zs:
        if not stations or abs(value - stations[-1]) > 1e-3:
            stations.append(value)
    deltas = [b - a for a, b in zip(stations, stations[1:])]
    if any(delta < -1e-4 for delta in deltas):
        _fail("belt stations are not monotonic")
    forward = [delta for delta in deltas if delta > 1e-3]
    if not forward or abs(sorted(forward)[len(forward) // 2] - step_mm) > 0.05:
        _fail("belt station spacing does not match the 45 deg step")
    # Ejection is the relative Z after the last absolute move.
    if "G1 Z" not in text.split("; PodoPrinter SOLE end", 1)[-1]:
        _fail("end does not advance the belt")
    end = text.split("; PodoPrinter SOLE end", 1)[-1]
    if "M84" not in end or "M106 P0 S0" not in end:
        _fail("end does not turn the part fan and the motors off")
    if "M106 P3" in end:
        _fail("end commands the light fan")
    center = (min(xs) + max(xs)) / 2.0
    if abs(center - printer.x_center) > 0.05:
        _fail(f"X center {center:.3f} is not {printer.x_center:g}")
    return {
        "filament_mm": filament,
        "x_min": min(xs),
        "x_max": max(xs),
        "y_min": min(ys),
        "y_max": max(ys),
        "z_max": max(zs),
        "stations": len(stations),
        "objects": objects,
    }
