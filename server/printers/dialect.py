"""RepRapFirmware dialect for PodoPrinter SOLE.

Extension point: this module runs only after an unchanged Apex material chain
returns, and only when the selected printer is PodoPrinter SOLE. Vertex Apex V2
gets the engine text back unchanged, so ApexCore, ApexLight, every hardness
profile, and a flag-off request stay byte-identical.

The dialect replaces start and end, drops Klipper commands, keeps a single
relative extruder, and shifts X so this slice's extrusion bounds center on the
printer's X center. The shift is computed from those bounds. Stored Apex files
are not rewritten. X is independent of belt angle in the shared engine, so the
shift matches placing the mesh on X75. The printer's belt angle is unverified
and is not substituted for the engine's angle.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass
from pathlib import Path

from server.printers.registry import APEX_V2_ID, PrinterLimitError, PrinterProfile

# RRF 3.4.5 semantics used by the audit. Motion-limit commands are not emitted.
RRF_AUDIT: tuple[dict, ...] = (
    {
        "command": "M201",
        "units": "mm/s^2 per axis (RRF uses seconds, not mm/min^2)",
        "emitted": False,
        "note": "Factory acceleration in config.g stays in force.",
    },
    {
        "command": "M203",
        "units": "mm/min unless S1 selects mm/s",
        "emitted": False,
        "note": "Factory feedrate caps stay in force. Klipper SET_VELOCITY_LIMIT is mm/s and is removed.",
    },
    {
        "command": "M204",
        "units": "mm/s^2 (P print, T travel, deprecated S for both)",
        "emitted": False,
        "note": "Engine M204 lines are removed so the job does not override factory acceleration.",
    },
    {
        "command": "M205",
        "units": "jerk in mm/s (Marlin-compatible). RRF 3.4 shares the M566 limit set.",
        "emitted": False,
        "note": "Not emitted. M566 remains the factory jerk command and is also not emitted.",
    },
    {
        "command": "M566",
        "units": "jerk in mm/min",
        "emitted": False,
        "note": "Factory jerk stays in config.g.",
    },
    {
        "command": "M572",
        "units": "pressure advance in seconds; D selects the extruder (D0)",
        "emitted": False,
        "note": "Factory pressure advance 0.02 s stays in force. Material PA is not written over it.",
    },
    {
        "command": "M106",
        "units": "P fan index (default 0), S 0-255 or 0-1",
        "emitted": True,
        "note": "Part cooling is Fan 0. P1 and a bare M106 are rewritten to M106 P0.",
    },
    {
        "command": "M107",
        "units": "fan off. RRF applies this to the part fan, and it is easy to confuse with Fan 3.",
        "emitted": False,
        "note": "Part fan off is M106 P0 S0. Fan 3 is the factory light and is never commanded.",
    },
    {
        "command": "M73",
        "units": "R is remaining time in minutes on RRF 3.4. P is ignored by RRF.",
        "emitted": True,
        "note": "Passed through. Orca's R is already minutes, so the unit is not converted.",
    },
    {
        "command": "M562",
        "units": "clear a heater fault",
        "emitted": False,
        "note": "Heater fault reset stays with the operator.",
    },
    {
        "command": "M567",
        "units": "tool mix ratios",
        "emitted": False,
        "note": "Plain single-E moves. The factory mix is left alone.",
    },
)

_WORD = re.compile(r"([A-Za-z])([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)")
_OBJECT = re.compile(r"; printing object (\S+)")
_FORBIDDEN_BASES = {
    "M562",
    "M567",
    "M563",
    "M584",
    "M201",
    "M203",
    "M204",
    "M205",
    "M566",
    "M572",
    "M92",
}
_KLIPPER_WORDS = {
    "PRINT_START",
    "PRINT_END",
    "SET_PRESSURE_ADVANCE",
    "SET_GCODE_OFFSET",
    "SET_VELOCITY_LIMIT",
    "BED_MESH_CLEAR",
    "FMS_ON",
    "FMS_OFF",
}


@dataclass
class _Axis:
    abs_xyz: bool = True
    abs_e: bool = False
    x: float | None = None
    y: float | None = None
    z: float | None = None
    e: float = 0.0
    f: float | None = None

    def copy(self) -> _Axis:
        return _Axis(self.abs_xyz, self.abs_e, self.x, self.y, self.z, self.e, self.f)


def _code(line: str) -> str:
    return line.split(";", 1)[0].strip()


def _split_comment(line: str) -> tuple[str, str]:
    if ";" not in line:
        return line, ""
    code, comment = line.split(";", 1)
    return code, ";" + comment


def _command(code: str) -> str:
    if not code:
        return ""
    return code.split()[0]


def _norm(cmd: str) -> str:
    match = re.match(r"^([GMT])0*(\d+)(\.\d+)?$", cmd, re.I)
    if not match:
        return cmd.upper()
    minor = match.group(3) or ""
    return f"{match.group(1).upper()}{int(match.group(2))}{minor}"


def _words(code: str) -> dict[str, str]:
    return {letter.upper(): number for letter, number in _WORD.findall(code)}


def _fmt(value: float, places: int = 4) -> str:
    text = f"{value:.{places}f}"
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    if text in {"", "-0"}:
        return "0"
    return text


def _temp(value: float) -> str:
    if abs(value - round(value)) < 1e-9:
        return str(int(round(value)))
    return f"{value:.1f}"


def _forbidden(cmd: str) -> bool:
    norm = _norm(cmd)
    if norm in _KLIPPER_WORDS or norm.startswith("SET_"):
        return True
    base = norm.split(".", 1)[0]
    if base in _FORBIDDEN_BASES:
        return True
    if norm.startswith(("G", "M", "T")) and norm[1:2].isdigit():
        return False
    if norm.startswith("T") and norm[1:].isdigit():
        return False
    return True


def _limit(value: float, low: float, high: float, tolerance: float, axis: str, printer: PrinterProfile) -> None:
    if value < low - tolerance or value > high + tolerance:
        raise PrinterLimitError(
            f"{printer.display_name}: {axis} {value:.2f} mm is outside [{low:g}, {high:g}]. "
            "Geometry is not scaled."
        )


def render_start(printer: PrinterProfile, nozzle_c: float, belt_c: float) -> str:
    """Heat, run the factory G32, then set the print origin on the pose bed.g leaves.

    bed.g calls homeall.g, so this file does not emit G28. bed.g finishes in
    absolute mode at G92 Y{axis min}, G1 Y10, G1 Z10. G92 Z0 names that belt
    position as Z0. There is no G1 before the toolpath, so the belt is not
    rewound and Y is not moved until the first printed coordinate.
    """
    nozzle = _temp(nozzle_c)
    belt = _temp(belt_c)
    macros = ", ".join(printer.must_inspect_macros)
    lines = [
        "; PodoPrinter SOLE start (RepRapFirmware 3.4.5, internal dogfood)",
        "; G32 runs bed.g, and bed.g runs homeall.g. This file does not emit G28.",
        "; After G32: absolute XYZ, Y at 10, Z at 10, X still at the X150 probe.",
        "; G92 Z0 sets that belt position as the print origin. The next G1 is the toolpath.",
        f"; Material nozzle {nozzle} C and belt {belt} C are sent again after G32.",
        "; Fan 3 is the factory light. This file commands Fan 0 only.",
        "; Heater fault reset stays with the operator.",
        f"; MUST-INSPECT macros: {macros}",
        f"T{printer.tool}",
        f"M106 P{printer.part_fan} S0",
        "G90",
        "M83",
        f"M190 S{belt}",
        f"M109 S{nozzle}",
        "G32",
        f"M190 S{belt}",
        f"M109 S{nozzle}",
        "G90",
        "M83",
        "G92 Z0",
        "M220 S100",
    ]
    return "\n".join(lines) + "\n"


def render_end(printer: PrinterProfile, park_y: float, belt_advance_mm: float) -> str:
    """Park, retract, then advance the belt by the model length plus the margin.

    The belt move is relative (G91) and the distance is not the factory 100 mm.
    """
    _limit(park_y, printer.y_min, printer.y_max, printer.position_tolerance_mm, "park Y", printer)
    if belt_advance_mm <= 0:
        raise PrinterLimitError(
            f"{printer.display_name}: belt advance {belt_advance_mm:.2f} mm is not positive. "
            "Geometry is not scaled."
        )
    retract_f = printer.max_extrusion_mm_s * 60.0
    lines = [
        "; PodoPrinter SOLE end",
        "M83",
    ]
    if printer.retract_mm > 0:
        lines.append(f"G1 E-{_fmt(printer.retract_mm)} F{_fmt(retract_f, 0)}")
    lines.extend(
        [
            "G90",
            f"G1 Y{_fmt(park_y)} F{_fmt(printer.park_feed_mm_min, 0)}",
            "G91",
            f"G1 Z{_fmt(belt_advance_mm)} F{_fmt(printer.belt_feed_mm_min, 0)}",
            "G90",
            "G92 Z0",
            "G10 P0 S-273.15 R-273.15",
            "M140 S-273.15",
            f"M106 P{printer.part_fan} S0",
            "M84",
        ]
    )
    return "\n".join(lines) + "\n"


def _banner(printer: PrinterProfile, material_name: str, nozzle_c: float, belt_c: float, stats: dict) -> str:
    return "\n".join(
        [
            "; --- PodoPrinter SOLE (internal dogfood) ---",
            f"; board: {printer.board}",
            f"; firmware: RepRapFirmware {printer.firmware_version}  DSF {printer.dsf_version}",
            f"; material: {material_name}  nozzle {_temp(nozzle_c)} C  belt {_temp(belt_c)} C",
            "; belt angle 45 deg confirmed. The engine transform is the 45 deg transform, with no second shear.",
            f"; nozzle { _fmt(printer.nozzle_diameter_mm or 0) } mm, filament { _fmt(printer.filament_diameter_mm or 0) } mm",
            "; Fan 3 is the factory light and is not commanded",
            "; motion limits and pressure advance: factory (M201 M203 M204 M205 M566 M572 are not emitted)",
            f"; X center { _fmt(printer.x_center) } mm from this model's extrusion bounds",
            *(
                [
                    f"; extrusion multiplier {stats['extrusion_multiplier']:.2f} from the PodoPrinter profile, "
                    "applied to the chain's E. Not M221. Not M567.",
                    "; outer wall, inner wall, and infill speeds are 18 mm/s",
                ]
                if stats.get("extrusion_multiplier", 1.0) != 1.0
                else []
            ),
            f"; belt advance { _fmt(stats['belt_advance_mm']) } mm = model belt length { _fmt(stats['belt_length_mm']) } + margin { _fmt(printer.belt_margin_mm) }",
            "; one insole, plain single-E moves, no M567",
            "",
        ]
    )


def _split(text: str) -> tuple[list[str], list[str], list[str]]:
    lines = text.splitlines()
    starts = [i for i, line in enumerate(lines) if line.strip() == "; EXECUTABLE_BLOCK_START"]
    if len(starts) > 1:
        raise PrinterLimitError(
            "PodoPrinter SOLE: more than one executable block. One insole per file. Geometry is not scaled."
        )
    layers = [i for i, line in enumerate(lines) if line.strip().startswith(";LAYER_CHANGE")]
    if not layers:
        raise PrinterLimitError(
            "PodoPrinter SOLE: no layer block in the engine G-code. Geometry is not scaled."
        )
    objects = []
    for line in lines:
        match = _OBJECT.search(line)
        if match and match.group(1) not in objects:
            objects.append(match.group(1))
    if len(objects) != 1:
        raise PrinterLimitError(
            "PodoPrinter SOLE: one insole per file "
            f"(found {len(objects)}). L and R are separate files. Geometry is not scaled."
        )
    print_starts = sum(1 for line in lines if _command(_code(line)).upper() == "PRINT_START")
    if print_starts > 1:
        raise PrinterLimitError(
            "PodoPrinter SOLE: concatenated prints are not emitted. Geometry is not scaled."
        )
    first_layer = layers[0]
    stops = [i for i, line in enumerate(lines) if "; stop printing object" in line]
    if not stops:
        raise PrinterLimitError(
            "PodoPrinter SOLE: engine G-code has no object end. One insole per file. Geometry is not scaled."
        )
    body_end = stops[-1] + 1
    exec_end = next((i for i, line in enumerate(lines) if line.strip() == "; EXECUTABLE_BLOCK_END"), None)
    if exec_end is not None and exec_end < body_end:
        body_end = exec_end
    header = [
        line
        for line in lines[:first_layer]
        if (not line.strip() or line.strip().startswith(";"))
        and line.strip() not in {"; EXECUTABLE_BLOCK_START", "; EXECUTABLE_BLOCK_END"}
    ]
    body = lines[first_layer:body_end]
    if exec_end is not None:
        trailer = lines[exec_end + 1 :]
    else:
        trailer_at = next(
            (
                i
                for i, line in enumerate(lines)
                if i >= body_end and (line.startswith("; filament used") or line.strip() == "; CONFIG_BLOCK_START")
            ),
            len(lines),
        )
        trailer = lines[trailer_at:]
    return header, body, trailer


def _replace_word(code: str, axis: str, rendered: str) -> str:
    pattern = re.compile(rf"({axis})([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)", re.I)

    def _sub(match: re.Match[str]) -> str:
        return match.group(1) + rendered

    replaced, count = pattern.subn(_sub, code, count=1)
    if count != 1:
        raise PrinterLimitError(f"PodoPrinter SOLE: could not rewrite {axis} in {code!r}")
    return replaced


def _fan_line(code: str, fan: int) -> str:
    words = _words(code)
    speed = words.get("S", "0")
    return f"M106 P{fan} S{speed}"


def preamble_part_fan(text: str) -> list[str]:
    """Part-fan commands the engine emitted before the first layer.

    Those lines sit in the dropped start block. Without them the file stays
    at the start's ``M106 P0 S0`` and the material fan never comes on. Aux
    fan (P1) is used only when the preamble has no part-fan command. Fan 3
    stays with the factory light macro.
    """
    lines = text.splitlines()
    first_layer = next((i for i, line in enumerate(lines) if line.strip().startswith(";LAYER_CHANGE")), None)
    if first_layer is None:
        return []
    part: list[str] = []
    aux: list[str] = []
    for line in lines[:first_layer]:
        code = _code(line).strip()
        if not code:
            continue
        cmd = _norm(_command(code))
        if cmd == "M107":
            part.append("M106 P0 S0")
            continue
        if cmd != "M106":
            continue
        words = _words(code)
        index = int(float(words["P"])) if "P" in words else 0
        if index == 3:
            continue
        rendered = _fan_line(code, 0)
        if index == 0:
            part.append(rendered)
        elif index == 1:
            aux.append(rendered)
    return part or aux


# Nominal outer-wall volumetric rate of the 1.2 mm files, in mm^3/s.
# The 1.15 multiplier raises that rate unless feed is held down with the speed cut.
FLOW115_VOLUMETRIC_CAP_MM3_S = 14.0


def _feed_for_volume(path_mm: float | None, de: float, feed: float | None, diameter_mm: float) -> float | None:
    """Lower F so extrusion stays at or under the 14 mm^3/s cap. E is unchanged."""
    if feed is None or path_mm is None or path_mm <= 1e-9 or de <= 1e-12 or diameter_mm <= 0:
        return feed
    area = math.pi * (diameter_mm / 2.0) ** 2
    rate = (de / path_mm) * area * (feed / 60.0)
    if rate <= FLOW115_VOLUMETRIC_CAP_MM3_S + 1e-6:
        return feed
    return FLOW115_VOLUMETRIC_CAP_MM3_S * 60.0 * path_mm / (de * area)


def _feed_for_extrusion(
    path_mm: float | None,
    de: float,
    feed: float | None,
    has_xyz: bool,
    max_mm_s: float,
) -> float | None:
    """Cap filament speed at the extruder limit. Path feed stays when the rate is under it."""
    cap = max_mm_s * 60.0
    if not has_xyz or path_mm is None:
        if not has_xyz:
            if feed is None or feed > cap:
                return cap
        return feed
    if abs(de) < 1e-12:
        return feed
    if feed is None:
        return feed
    rate = abs(de) * feed / (60.0 * path_mm) if path_mm > 1e-9 else max_mm_s + 1
    if rate <= max_mm_s + 1e-9:
        return feed
    if path_mm <= 1e-9:
        return cap
    return max_mm_s * 60.0 * path_mm / abs(de)


def _apply_move(state: _Axis, words: dict[str, str]) -> tuple[_Axis, float | None]:
    nxt = state.copy()
    start = (state.x, state.y, state.z)
    for axis, attr in (("X", "x"), ("Y", "y"), ("Z", "z")):
        if axis not in words:
            continue
        value = float(words[axis])
        current = getattr(nxt, attr)
        if nxt.abs_xyz:
            setattr(nxt, attr, value)
        else:
            setattr(nxt, attr, (current or 0.0) + value)
    de = None
    if "E" in words:
        raw = float(words["E"])
        if nxt.abs_e:
            de = raw - nxt.e
            nxt.e = raw
        else:
            de = raw
            nxt.e += raw
    if "F" in words:
        nxt.f = float(words["F"])
    end = (nxt.x, nxt.y, nxt.z)
    path = None
    if all(a is not None and b is not None for a, b in zip(start, end)):
        path = math.dist(start, end)  # type: ignore[arg-type]
    return nxt, path if de is None else path


def _preamble_abs_e(text: str) -> bool:
    """Extruder mode in force at the first layer. Unset stays absolute (RS-274)."""
    absolute = True
    for line in text.splitlines():
        if line.strip().startswith(";LAYER_CHANGE"):
            break
        cmd = _norm(_command(_code(line)))
        if cmd == "M82":
            absolute = True
        elif cmd == "M83":
            absolute = False
    return absolute


def adapt_body(
    lines: list[str],
    printer: PrinterProfile,
    absolute_e: bool,
    extrusion_multiplier: float = 1.0,
) -> tuple[list[str], dict]:
    xs: list[float] = []
    ys: list[float] = []
    state = _Axis(abs_e=absolute_e)
    for line in lines:
        code = _code(line)
        cmd = _norm(_command(code)) if code else ""
        words = _words(code) if code else {}
        if cmd in {"G90"}:
            state.abs_xyz = True
        elif cmd in {"G91"}:
            state.abs_xyz = False
        elif cmd in {"M82"}:
            state.abs_e = True
        elif cmd in {"M83"}:
            state.abs_e = False
        elif cmd == "G92":
            if "X" in words or "Y" in words:
                raise PrinterLimitError(
                    f"{printer.display_name}: G92 X/Y would move the origin. Geometry is not scaled."
                )
            if "E" in words:
                state.e = float(words["E"])
            if "Z" in words:
                state.z = float(words["Z"])
        elif cmd in {"G0", "G1", "G2", "G3"}:
            de = None
            if "E" in words:
                raw = float(words["E"])
                de = raw - state.e if state.abs_e else raw
            nxt, _path = _apply_move(state, words)
            if de is not None and de > 0 and nxt.x is not None and nxt.y is not None:
                if state.x is not None:
                    xs.append(state.x)
                xs.append(nxt.x)
                if state.y is not None:
                    ys.append(state.y)
                ys.append(nxt.y)
            state = nxt
    if len(xs) < 2:
        raise PrinterLimitError(
            f"{printer.display_name}: no extrusion bounds to center. Geometry is not scaled."
        )
    span = max(xs) - min(xs)
    limit = printer.x_max - printer.x_min
    if span > limit + printer.position_tolerance_mm:
        raise PrinterLimitError(
            f"{printer.display_name}: extrusion X span {span:.2f} mm exceeds {limit:.0f} mm. "
            "Geometry is not scaled."
        )
    center = (min(xs) + max(xs)) / 2.0
    delta = printer.x_center - center
    emitted, summary = _emit_body(lines, printer, delta, absolute_e, extrusion_multiplier)
    summary["x_shift_mm"] = delta
    summary["source_x_center_mm"] = center
    summary["source_x_span_mm"] = span
    return emitted, summary


def _emit_body(
    lines: list[str],
    printer: PrinterProfile,
    delta_x: float,
    absolute_e: bool,
    extrusion_multiplier: float = 1.0,
) -> tuple[list[str], dict]:
    state = _Axis(abs_e=absolute_e)
    out: list[str] = []
    xs: list[float] = []
    ys: list[float] = []
    filament = 0.0
    # Programmed feed stays on state.f. machine_f is the last F the file actually sent,
    # which can be lower for one fat move and is restored on the next move.
    machine_f: float | None = None
    for line in lines:
        code, comment = _split_comment(line)
        code_stripped = code.strip()
        if not code_stripped:
            out.append(line.rstrip("\n"))
            continue
        cmd = _norm(_command(code_stripped))
        if cmd in {"T0", "T1", "T2", "T3"} or (cmd.startswith("T") and cmd[1:].isdigit()):
            continue
        if cmd == "M82":
            state.abs_e = True
            continue
        # bed.g already homes. A second G28 or G32 in the body would redo it.
        if cmd in {"G28", "G32"}:
            continue
        if _forbidden(cmd):
            continue
        words = _words(code_stripped)
        if cmd == "M107":
            out.append(f"M106 P{printer.part_fan} S0" + ((" " + comment) if comment else ""))
            continue
        if cmd == "M106":
            fan_index = int(float(words["P"])) if "P" in words else printer.part_fan
            if fan_index == printer.lights_fan or fan_index not in {0, 1}:
                raise PrinterLimitError(
                    f"{printer.display_name}: Fan {fan_index} is not the part fan. "
                    "Fan 3 is the factory light."
                )
            out.append(_fan_line(code_stripped, printer.part_fan) + ((" " + comment) if comment else ""))
            continue
        if cmd == "G92":
            if "X" in words or "Y" in words:
                raise PrinterLimitError(
                    f"{printer.display_name}: G92 X/Y would move the origin. Geometry is not scaled."
                )
            if "E" in words:
                state.e = float(words["E"])
            if "Z" in words:
                state.z = float(words["Z"])
            out.append(line.rstrip("\n"))
            continue
        if cmd in {"G90"}:
            state.abs_xyz = True
            out.append(line.rstrip("\n"))
            continue
        if cmd in {"G91"}:
            state.abs_xyz = False
            out.append(line.rstrip("\n"))
            continue
        if cmd in {"M83"}:
            state.abs_e = False
            out.append(line.rstrip("\n"))
            continue
        if cmd not in {"G0", "G1", "G2", "G3"}:
            out.append(line.rstrip("\n"))
            continue
        start = _Axis(state.abs_xyz, state.abs_e, state.x, state.y, state.z, state.e, state.f)
        rewritten = code_stripped
        if "X" in words and state.abs_xyz:
            shifted = float(words["X"]) + delta_x
            rewritten = _replace_word(rewritten, "X", _fmt(shifted))
            words = _words(rewritten)
        de = None
        if "E" in words:
            raw = float(words["E"])
            if state.abs_e:
                de = raw - state.e
                rewritten = _replace_word(rewritten, "E", _fmt(de, 5))
            else:
                de = raw
            # Positive extrusion only. Retracts stay a length, not a flow.
            if de is not None and de > 0 and extrusion_multiplier != 1.0:
                de *= extrusion_multiplier
                rewritten = _replace_word(rewritten, "E", _fmt(de, 5))
        has_xyz = any(axis in words for axis in ("X", "Y", "Z"))
        nxt = state.copy()
        for axis, attr in (("X", "x"), ("Y", "y"), ("Z", "z")):
            if axis not in words:
                continue
            value = float(words[axis])
            current = getattr(nxt, attr)
            if nxt.abs_xyz:
                setattr(nxt, attr, value)
            else:
                setattr(nxt, attr, (current or 0.0) + value)
        if de is not None:
            nxt.e = state.e + de
        if "F" in words:
            nxt.f = float(words["F"])
        else:
            nxt.f = state.f
        path = None
        if all(getattr(start, attr) is not None and getattr(nxt, attr) is not None for attr in ("x", "y", "z")):
            path = math.dist(
                (start.x or 0.0, start.y or 0.0, start.z or 0.0),
                (nxt.x or 0.0, nxt.y or 0.0, nxt.z or 0.0),
            )
        emit_f = nxt.f
        if de is not None and abs(de) > 0:
            limited = _feed_for_extrusion(path, de, nxt.f, has_xyz, printer.max_extrusion_mm_s)
            if limited is not None:
                emit_f = limited
            if de > 0 and extrusion_multiplier != 1.0 and printer.filament_diameter_mm:
                vol_f = _feed_for_volume(path, de, emit_f, printer.filament_diameter_mm)
                if vol_f is not None:
                    emit_f = vol_f
            if de > 0:
                filament += de
                if nxt.x is not None:
                    xs.append(start.x if start.x is not None else nxt.x)
                    xs.append(nxt.x)
                if nxt.y is not None:
                    ys.append(start.y if start.y is not None else nxt.y)
                    ys.append(nxt.y)
        if emit_f is not None and (machine_f is None or abs(emit_f - machine_f) > 1e-6):
            rendered_f = _fmt(emit_f, 3)
            if "F" in _words(rewritten):
                rewritten = _replace_word(rewritten, "F", rendered_f)
            else:
                rewritten = f"{rewritten} F{rendered_f}"
            machine_f = emit_f
        if nxt.x is not None:
            _limit(nxt.x, printer.x_min, printer.x_max, printer.position_tolerance_mm, "X", printer)
        if nxt.y is not None:
            _limit(nxt.y, printer.y_min, printer.y_max, printer.position_tolerance_mm, "Y", printer)
        state = nxt
        suffix = f" {comment}" if comment else ""
        # Preserve a single space before an existing comment when the code kept its own spacing.
        if comment and code.endswith(" ") and not rewritten.endswith(" "):
            suffix = " " + comment
        out.append(rewritten + suffix)
    if len(xs) < 2:
        raise PrinterLimitError(
            f"{printer.display_name}: centered toolpath has no extrusion. Geometry is not scaled."
        )
    x_min, x_max = min(xs), max(xs)
    y_min, y_max = min(ys), max(ys)
    x_center = (x_min + x_max) / 2.0
    if abs(x_center - printer.x_center) > 0.02:
        raise PrinterLimitError(
            f"{printer.display_name}: X center {x_center:.3f} mm did not land on {printer.x_center:.3f} mm. "
            "Geometry is not scaled."
        )
    return out, {
        "x_min": x_min,
        "x_max": x_max,
        "y_min": y_min,
        "y_max": y_max,
        "x_center": x_center,
        "x_span": x_max - x_min,
        "filament_mm": filament,
        "layers": sum(1 for line in out if line.strip().startswith(";LAYER_CHANGE")),
    }


def _park_y(printer: PrinterProfile, y_max: float) -> float:
    park = max(printer.park_y_mm, y_max + printer.park_clearance_mm)
    _limit(park, printer.y_min, printer.y_max, printer.position_tolerance_mm, "park Y", printer)
    return park


def adapt_podoprinter_gcode(
    text: str,
    printer: PrinterProfile,
    *,
    nozzle_c: float,
    belt_c: float,
    belt_length_mm: float,
    material_name: str,
    extrusion_multiplier: float = 1.0,
) -> str:
    if printer.emit_motion_overrides or printer.emit_pressure_advance or printer.emit_mixing:
        raise PrinterLimitError(f"{printer.display_name}: profile asked to override factory motion or mixing")
    if (
        not printer.belt_angle_verified
        or printer.belt_angle_deg is None
        or abs(printer.belt_angle_deg - 45.0) > 1e-6
    ):
        raise PrinterLimitError(
            f"{printer.display_name}: belt angle must be the confirmed 45 deg. Geometry is not scaled."
        )
    if not printer.nozzle_diameter_verified or printer.nozzle_diameter_mm is None:
        raise PrinterLimitError(f"{printer.display_name}: nozzle diameter is not confirmed")
    if not printer.filament_diameter_verified or printer.filament_diameter_mm is None:
        raise PrinterLimitError(f"{printer.display_name}: filament diameter is not confirmed")
    header, body, trailer = _split(text)
    body_lines, summary = adapt_body(body, printer, _preamble_abs_e(text), extrusion_multiplier)
    summary["extrusion_multiplier"] = extrusion_multiplier
    advance = belt_length_mm + printer.belt_margin_mm
    park = _park_y(printer, summary["y_max"])
    summary["belt_length_mm"] = belt_length_mm
    summary["belt_advance_mm"] = advance
    summary["park_y_mm"] = park
    chunks = []
    if header:
        chunks.append("\n".join(header).rstrip() + "\n")
    chunks.append(_banner(printer, material_name, nozzle_c, belt_c, summary))
    chunks.append("; EXECUTABLE_BLOCK_START\n")
    chunks.append(render_start(printer, nozzle_c, belt_c))
    fans = preamble_part_fan(text)
    if fans:
        chunks.append("\n".join(fans) + "\n")
    chunks.append("\n".join(body_lines).rstrip() + "\n")
    chunks.append(render_end(printer, park, advance))
    chunks.append("; EXECUTABLE_BLOCK_END\n")
    if trailer:
        trailer_lines = trailer
        if extrusion_multiplier != 1.0:
            rendered = f"{extrusion_multiplier:.2f}"
            trailer_lines = [
                f"; print_flow_ratio = {rendered}" if line.startswith("; print_flow_ratio =") else line
                for line in trailer
            ]
        chunks.append("\n".join(trailer_lines).rstrip() + "\n")
    rendered = "".join(chunks)
    _assert_clean(rendered, printer)
    return rendered


def _assert_clean(text: str, printer: PrinterProfile) -> None:
    for line in text.splitlines():
        cmd = _norm(_command(_code(line)))
        if not cmd:
            continue
        if cmd in _KLIPPER_WORDS or cmd.startswith("SET_") or _norm(cmd).split(".", 1)[0] in _FORBIDDEN_BASES:
            raise PrinterLimitError(f"{printer.display_name}: refused to emit {cmd}")
        if cmd in {"M567", "G28", "M107", "M562"}:
            raise PrinterLimitError(f"{printer.display_name}: refused to emit {cmd}")
        if cmd == "M106":
            fan_index = _words(_code(line)).get("P")
            if fan_index is not None and int(float(fan_index)) != printer.part_fan:
                raise PrinterLimitError(f"{printer.display_name}: refused to command fan {fan_index}")


def maybe_adapt(
    text: str,
    printer: PrinterProfile,
    *,
    nozzle_c: float = 0,
    belt_c: float = 0,
    belt_length_mm: float = 0,
    material_name: str = "",
) -> str:
    """Apex V2 returns the same string. PodoPrinter SOLE returns RRF G-code."""
    if printer.printer_id == APEX_V2_ID:
        return text
    return adapt_podoprinter_gcode(
        text,
        printer,
        nozzle_c=nozzle_c,
        belt_c=belt_c,
        belt_length_mm=belt_length_mm,
        material_name=material_name,
    )


def measure_belt_length_mm(stl: Path, print_direction: str, printer: PrinterProfile) -> float:
    """Belt-direction length of this mesh after the shared orient step.

    The width check uses this printer's X travel. An oversize mesh raises
    PrinterLimitError and is not scaled.
    """
    import sys

    validation_dir = Path(__file__).resolve().parents[2] / "validation"
    if str(validation_dir) not in sys.path:
        sys.path.insert(0, str(validation_dir))
    from validation.stl_preprocess import prepare_orthocad_insole_stl

    bed = printer.x_max - printer.x_min
    try:
        _path, meta = prepare_orthocad_insole_stl(
            Path(stl),
            bed_width_x_mm=bed,
            x_center_mm=printer.x_center,
            print_direction=print_direction,
        )
    except ValueError as exc:
        raise PrinterLimitError(f"{printer.display_name}: {exc} Geometry is not scaled.") from exc
    return float(meta["oriented_y_along_belt_mm"])


def summarize_gcode(text: str) -> dict:
    """Layer count, emitted filament, extents, and the belt advance this file will run."""
    layers = sum(1 for line in text.splitlines() if line.strip().startswith(";LAYER_CHANGE"))
    time_est = ""
    for line in text.splitlines():
        if line.startswith("; estimated printing time"):
            time_est = line.split("=", 1)[-1].strip()
            break
    advance = None
    relative = False
    for line in text.splitlines():
        code = _code(line)
        cmd = _norm(_command(code))
        if cmd == "G91":
            relative = True
        elif cmd == "G90":
            relative = False
        elif cmd in {"G0", "G1"} and relative and "Z" in _words(code) and "E" not in _words(code):
            advance = float(_words(code)["Z"])
    xs: list[float] = []
    ys: list[float] = []
    filament = 0.0
    state = _Axis()
    # Summarize the executable region only so the end retract is visible and the
    # start's relative belt prep is not counted as the part.
    in_exec = False
    for line in text.splitlines():
        if line.strip() == "; EXECUTABLE_BLOCK_START":
            in_exec = True
            continue
        if line.strip() == "; EXECUTABLE_BLOCK_END":
            break
        if not in_exec:
            continue
        code = _code(line)
        cmd = _norm(_command(code))
        words = _words(code)
        if cmd == "G90":
            state.abs_xyz = True
        elif cmd == "G91":
            state.abs_xyz = False
        elif cmd == "M83":
            state.abs_e = False
        elif cmd == "G92" and "E" in words:
            state.e = float(words["E"])
        elif cmd in {"G0", "G1", "G2", "G3"}:
            if "E" in words and not state.abs_e and float(words["E"]) > 0 and state.abs_xyz:
                if state.x is not None:
                    xs.append(state.x)
                if "X" in words:
                    xs.append(float(words["X"]))
                if state.y is not None:
                    ys.append(state.y)
                if "Y" in words:
                    ys.append(float(words["Y"]))
                filament += float(words["E"])
            for axis, attr in (("X", "x"), ("Y", "y"), ("Z", "z")):
                if axis not in words:
                    continue
                value = float(words[axis])
                current = getattr(state, attr)
                if state.abs_xyz:
                    setattr(state, attr, value)
                else:
                    setattr(state, attr, (current or 0.0) + value)
    return {
        "layers": layers,
        "engine_time_estimate": time_est,
        "filament_mm": filament,
        "x_min": min(xs) if xs else None,
        "x_max": max(xs) if xs else None,
        "y_min": min(ys) if ys else None,
        "y_max": max(ys) if ys else None,
        "x_center": ((min(xs) + max(xs)) / 2.0) if xs else None,
        "belt_advance_mm": advance,
    }
