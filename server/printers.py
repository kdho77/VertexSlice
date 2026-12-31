"""Machine profiles for Vertex Apex V2 and Apex V1.

Both printers share the existing slicing profiles, material profiles, and
one Y rule. A non-extruding move below Y 0 is clamped to 0.090. An
extruding move below Y 0 is rejected. Native ApexCore and ApexForge share faster
wall feeds on both printers. Apex V1 also replaces the machine bookends, the
firmware commands, and the build-volume check, applies a constant X
shift onto the 270 mm belt, and adds a forward belt index at the end of
the job. Geometry and E values are preserved.

No iFactory / RepRapFirmware config and no Apex V1 sample G-code were found
in this repo. ``M140`` / ``M190`` are emitted as specified. On a physical
Apex V1, confirm the heated belt is the heater those commands address. If
the belt stays cold, check the firmware heater index (``M140 H0`` versus
``P0``) and the Repetier Server heater map before changing this file.
"""
from __future__ import annotations

import contextvars
import math
import re
import sys
from contextlib import contextmanager
from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

_REPO = Path(__file__).resolve().parents[1]
if str(_REPO) not in sys.path:
    sys.path.insert(0, str(_REPO))

from validation.apex_bed_placement import APEX_INSOLE_X_CENTER_MM  # noqa: E402

DEFAULT_PRINTER_ID = "apex_v2"

# Set only around the slice inside an HTTP request. The chain's own export
# would otherwise check the pre-printer text, and the handler checks the
# delivered file again. Direct slice_stl and CLI callers leave this unset.
_DEFER_FINAL_GCODE_CHECK: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "vertexslice_defer_final_gcode_check",
    default=False,
)


@contextmanager
def deferred_final_gcode_check():
    """Skip export validation until the caller checks the delivered file."""
    token = _DEFER_FINAL_GCODE_CHECK.set(True)
    try:
        yield
    finally:
        _DEFER_FINAL_GCODE_CHECK.reset(token)


def validate_delivered_gcode(text: str, printer: str | None) -> None:
    """Run ``validate_final_gcode`` unless the HTTP handler deferred it."""
    if _DEFER_FINAL_GCODE_CHECK.get():
        return
    from server.final_gcode import validate_final_gcode

    validate_final_gcode(text, resolve_printer(printer))

# Apex V1 configured width. Nothing in the repo narrows the usable X range
# inside 0..270, so the travel check uses that full width. Nominal center is
# the middle of that width. The slicer still places the part on the Apex V2
# reference (140 mm). V1 applies one translation so the same part sits on 135.
APEX_V1_X_MIN_MM = 0.0
APEX_V1_X_MAX_MM = 270.0
APEX_V1_X_CENTER_MM = 135.0
APEX_V1_X_TRANSLATION_MM = APEX_V1_X_CENTER_MM - APEX_INSOLE_X_CENTER_MM
APEX_V1_Y_TRAVEL_FLOOR_MM = 0.090
APEX_V1_DEFAULT_BED_C = 60
APEX_V2_BED_X_MM = 250.0

# Apex V1 end belt rotation. Absolute Z780 parks the belt past the seam.
# Legacy iFactory travel was 30.18 mm priming, G92 Z0, then absolute Z740,
# which is 770.18 mm in this single Z reference. Do not add the priming
# advance again.
APEX_V1_BELT_REVOLUTION_MM = Decimal("780")
# Explicit index feed from the Apex V1 end sequence. 600 mm/min is 10 mm/s.
APEX_V1_BELT_INDEX_FEED_MM_MIN = Decimal("600")

# Commands the Apex V1 RepRapFirmware / Repetier path must not execute.
# PRINT_START / PRINT_END are Klipper macros on the Apex V2 machine profile.
KLIPPER_COMMANDS = frozenset(
    {
        "SET_PRINT_STATS_INFO",
        "SET_PRESSURE_ADVANCE",
        "SET_GCODE_OFFSET",
        "SET_VELOCITY_LIMIT",
        "SET_HEATER_TEMPERATURE",
        "SET_FAN_SPEED",
        "SET_GCODE_VARIABLE",
        "PRINT_START",
        "PRINT_END",
        "START_PRINT",
        "END_PRINT",
        "TURN_OFF_HEATERS",
        "BED_MESH_CALIBRATE",
        "BED_MESH_PROFILE",
        "QUAD_GANTRY_LEVEL",
        "EXCLUDE_OBJECT",
        "EXCLUDE_OBJECT_DEFINE",
        "RESPOND",
    }
)

_MOTION = frozenset({"G0", "G00", "G1", "G01", "G2", "G02", "G3", "G03"})
_WORD_RE = re.compile(r"([A-Za-z])([+-]?(?:\d+(?:\.\d*)?|\.\d+))")
_G92_Y_OFFSET_RE = re.compile(r"(?m)^(?!\s*;).*G92\s+Y0\.25\b")

# Reference start. {bed_temp} and {nozzle_temp} come from the printer default
# and the shared material profile. No G92 Y0.25 and no extra Y offset.
APEX_V1_START_GCODE = """\
M140 S{bed_temp}
M104 S{nozzle_temp}
M190 S{bed_temp}
M109 S{nozzle_temp}

T0
G90
M82
G21
M107

G92 X0 Y0 Z0 E0
G28 Y F1000
G28 X F1000

G0 X20 F1000
G0 Y10 F2000
G0 Y0 F200

G1 E10
G1 Z30 E40 F200

G91
G0 Z0.18
G90

G92 E0
G1 E-1 F3900
G1 E0

M117 Apex V1 Printing
M83\
"""

# G-code axis letters on ``G28``. A bare ``G28 Y`` has no numeric word, so the
# motion parser will not see Y. Homing Z (or every axis) would drop the belt
# position this index math has to follow.
_G28_AXIS_RE = re.compile(r"\b([XYZ])\b", re.IGNORECASE)


class UnknownPrinter(ValueError):
    """The request named a printer this server does not export."""


class PrinterLimitError(ValueError):
    """An extruding move falls outside the selected machine after placement."""

    def __init__(self, detail: str):
        super().__init__(f"printer limit: {detail}")


@dataclass(frozen=True)
class PrinterSpec:
    printer_id: str
    display_name: str
    firmware: str
    bed_x_mm: float
    x_min_mm: float
    x_max_mm: float
    x_center_mm: float
    x_translation_mm: float
    default_bed_c: int
    heated_belt: bool
    extrusion_mode: str
    belt_angle_deg: float
    y_travel_floor_mm: float | None
    # None on Apex V2: that machine must not gain belt-index moves.
    belt_revolution_mm: Decimal | None = None
    belt_index_feed_mm_min: Decimal | None = None


_PRINTERS: dict[str, PrinterSpec] = {
    "apex_v2": PrinterSpec(
        printer_id="apex_v2",
        display_name="Apex V2",
        firmware="klipper",
        bed_x_mm=APEX_V2_BED_X_MM,
        x_min_mm=0.0,
        x_max_mm=APEX_V2_BED_X_MM,
        x_center_mm=APEX_INSOLE_X_CENTER_MM,
        x_translation_mm=0.0,
        default_bed_c=0,
        heated_belt=False,
        extrusion_mode="relative",
        belt_angle_deg=45.0,
        # Same floor Apex V1 already applies. None would leave travels below Y 0.
        y_travel_floor_mm=APEX_V1_Y_TRAVEL_FLOOR_MM,
    ),
    "apex_v1": PrinterSpec(
        printer_id="apex_v1",
        display_name="Apex V1",
        firmware="reprapfirmware",
        bed_x_mm=APEX_V1_X_MAX_MM,
        x_min_mm=APEX_V1_X_MIN_MM,
        x_max_mm=APEX_V1_X_MAX_MM,
        x_center_mm=APEX_V1_X_CENTER_MM,
        x_translation_mm=APEX_V1_X_TRANSLATION_MM,
        default_bed_c=APEX_V1_DEFAULT_BED_C,
        heated_belt=True,
        extrusion_mode="relative",
        belt_angle_deg=45.0,
        y_travel_floor_mm=APEX_V1_Y_TRAVEL_FLOOR_MM,
        belt_revolution_mm=APEX_V1_BELT_REVOLUTION_MM,
        belt_index_feed_mm_min=APEX_V1_BELT_INDEX_FEED_MM_MIN,
    ),
}


def resolve_printer(printer: str | None) -> str:
    """Return a known printer id. Omitted or blank stays on Apex V2."""
    if printer is None or str(printer).strip() == "":
        return DEFAULT_PRINTER_ID
    key = str(printer).strip().lower()
    if key not in _PRINTERS:
        allowed = ", ".join(_PRINTERS)
        raise UnknownPrinter(f"Unknown printer: {printer}. Expected one of: {allowed}")
    return key


def get_printer(printer_id: str) -> PrinterSpec:
    return _PRINTERS[resolve_printer(printer_id)]


def bed_temperature_c(printer_id: str, material_bed_c: int) -> int:
    """Material bed wins when the material heats. Otherwise the machine default.

    ApexCore stores bed 0 because Apex V2 does not heat the belt. Apex V1's
    heated belt still defaults to 60 C for that material. ApexBounce's 70 C
    is the material setting and is kept.
    """
    spec = get_printer(printer_id)
    bed = int(material_bed_c)
    if bed > 0:
        return bed
    return int(spec.default_bed_c)


def list_printers() -> dict:
    """Supported machines. Materials and slicing profiles are not per-printer."""
    from server.profile_registry import DEFAULT_MATERIAL_ID, list_materials

    printers = []
    for spec in _PRINTERS.values():
        row = {
            "id": spec.printer_id,
            "display_name": spec.display_name,
            "firmware": spec.firmware,
            "bed_x_mm": spec.bed_x_mm,
            "x_min_mm": spec.x_min_mm,
            "x_max_mm": spec.x_max_mm,
            "x_center_mm": spec.x_center_mm,
            "x_translation_mm": spec.x_translation_mm,
            "default_bed_c": spec.default_bed_c,
            "heated_belt": spec.heated_belt,
            "extrusion_mode": spec.extrusion_mode,
            "belt_angle_deg": spec.belt_angle_deg,
            "y_axis": "nozzle-to-belt clearance",
            "z_axis": "belt advancement",
        }
        if spec.y_travel_floor_mm is not None:
            row["y_travel_floor_mm"] = spec.y_travel_floor_mm
        if spec.belt_revolution_mm is not None and spec.belt_index_feed_mm_min is not None:
            row["belt_revolution_mm"] = float(spec.belt_revolution_mm)
            row["belt_index_feed_mm_min"] = float(spec.belt_index_feed_mm_min)
        printers.append(row)
    return {
        "default": DEFAULT_PRINTER_ID,
        "materials_shared": True,
        "slicing_profiles_shared": True,
        "default_material": DEFAULT_MATERIAL_ID,
        "materials": list_materials(),
        "printers": printers,
    }


def export_gcode(
    gcode: str,
    printer: str | None,
    *,
    nozzle_c: int,
    material_bed_c: int = 0,
    native_material: str | None = None,
    check_final: bool | None = None,
) -> str:
    """Return export text for ``printer``.

    Native Core and Forge share faster wall speeds and +5 C nozzle offsets.
    Every printer clamps non-extruding Y below 0. Apex V1 also
    rewrites bookends and X before that clamp runs on the whole file,
    including start, end, leaders, and belt-index moves.

    The clamp and the Apex V1 shift are not treated as proof that the
    route is still legal. The exported text is parsed again, and a
    crossing, a negative travel, a broken retract pair, a belt reversal,
    or a move outside that printer's bed raises ``PrinterLimitError``
    instead of being returned.

    ``check_final=None`` checks unless this task is inside
    ``deferred_final_gcode_check``, which the HTTP handler sets only
    while the chain is slicing. The handler then checks the delivered
    file. A direct ``slice_stl`` or CLI export leaves the flag unset.
    """
    printer_id = resolve_printer(printer)
    export_nozzle_c = int(nozzle_c)
    if native_material in _NATIVE_CORE_FORGE_MATERIALS:
        gcode = _apply_native_core_forge_export(gcode, native_material)
        export_nozzle_c = _accelerated_nozzle_c(nozzle_c, native_material)
    if printer_id == DEFAULT_PRINTER_ID:
        text = gcode
    else:
        bed = bed_temperature_c(printer_id, material_bed_c)
        text = _adapt_apex_v1(gcode, nozzle_c=export_nozzle_c, bed_c=bed)
    text = apply_y_travel_floor(text)
    # None follows the HTTP defer flag. True always checks, including a
    # library or CLI call that happens to run while a request is in flight
    # on this task. False is the explicit skip.
    if check_final is None:
        check_final = not _DEFER_FINAL_GCODE_CHECK.get()
    if check_final:
        from server.final_gcode import validate_final_gcode

        validate_final_gcode(text, printer_id)
    return text


def _command_token(line: str) -> str:
    code = line.split(";", 1)[0].strip()
    if not code:
        return ""
    return code.split()[0].upper()


def _words(line: str) -> dict[str, float]:
    code = line.split(";", 1)[0]
    found: dict[str, float] = {}
    for match in _WORD_RE.finditer(code):
        found[match.group(1).upper()] = float(match.group(2))
    return found


def _decimal_words(line: str) -> dict[str, Decimal]:
    code = line.split(";", 1)[0]
    found: dict[str, Decimal] = {}
    for match in _WORD_RE.finditer(code):
        found[match.group(1).upper()] = Decimal(match.group(2))
    return found


def _g28_axes(line: str) -> set[str]:
    code = line.split(";", 1)[0]
    return {match.group(1).upper() for match in _G28_AXIS_RE.finditer(code)}


@dataclass(frozen=True)
class BeltFrame:
    """Belt coordinate frame. ``travel_mm`` is net Z since this frame started."""

    logical_mm: Decimal
    travel_mm: Decimal
    peak_mm: Decimal
    absolute: bool


def _fresh_belt_frame() -> BeltFrame:
    return BeltFrame(
        logical_mm=Decimal(0),
        travel_mm=Decimal(0),
        peak_mm=Decimal(0),
        absolute=True,
    )


def apply_belt_line(frame: BeltFrame, line: str) -> BeltFrame:
    """Advance ``frame`` by one line. ``G92 Z`` changes the logical Z only."""
    token = _command_token(line)
    if not token:
        return frame
    words = _decimal_words(line)
    logical = frame.logical_mm
    travel = frame.travel_mm
    peak = frame.peak_mm
    absolute = frame.absolute
    if token == "G90":
        absolute = True
    elif token == "G91":
        absolute = False
    elif token == "G92" and "Z" in words:
        logical = words["Z"]
    elif token == "G28":
        axes = _g28_axes(line)
        if not axes or "Z" in axes:
            raise PrinterLimitError("Apex V1 belt index cannot follow a Z home")
    elif token in _MOTION and "Z" in words:
        if absolute:
            new_logical = words["Z"]
            travel += new_logical - logical
            logical = new_logical
        else:
            travel += words["Z"]
            logical += words["Z"]
        if travel > peak:
            peak = travel
    return BeltFrame(
        logical_mm=logical,
        travel_mm=travel,
        peak_mm=peak,
        absolute=absolute,
    )


def measure_priming_advance(lines: list[str]) -> tuple[Decimal, BeltFrame]:
    """Belt advance of the Apex V1 start block, and the frame at its end.

    Z zero is the ``G92 ... Z0`` before priming. The start block must not
    reset Z after the belt has moved, because that reference is kept for the
    whole job. The advance is the physical belt travel of the priming moves
    (30.18 mm for the current start block), measured, not stored.
    """
    frame = _fresh_belt_frame()
    for line in lines:
        if _command_token(line) == "G92" and "Z" in _decimal_words(line) and frame.travel_mm != 0:
            raise PrinterLimitError("Apex V1 start gcode must not reset Z after priming")
        frame = apply_belt_line(frame, line)
    if frame.travel_mm <= 0 or frame.logical_mm != frame.travel_mm:
        raise PrinterLimitError("Apex V1 start gcode does not advance the belt from Z zero")
    return frame.travel_mm, frame


_Z_WORD_RE = re.compile(r"([Zz])([+-]?(?:\d+(?:\.\d*)?|\.\d+))")


def _offset_model_z(lines: list[str], offset_mm: Decimal) -> list[str]:
    """Add ``offset_mm`` to every absolute Z in the print toolpath.

    The priming advance is no longer reset away, so absolute print Z moves by
    the same amount and the toolpath stays where it physically printed before.
    Relative Z moves are already physical and are left alone. A ``G92 Z``
    inside the print would break the single belt reference, so it is refused.
    """
    absolute = True
    out: list[str] = []

    def _shift(match: re.Match) -> str:
        value = Decimal(match.group(2)) + offset_mm
        rendered = format(value, "f")
        if "." in rendered:
            rendered = rendered.rstrip("0").rstrip(".")
        return match.group(1) + rendered

    for line in lines:
        token = _command_token(line)
        if token == "G90":
            absolute = True
        elif token == "G91":
            absolute = False
        elif token == "G92" and "Z" in _decimal_words(line):
            raise PrinterLimitError(
                "Apex V1 cannot keep one belt reference across a G92 Z reset inside the print"
            )
        elif token in _MOTION and absolute and "Z" in _decimal_words(line):
            code, sep, comment = line.partition(";")
            code, count = _Z_WORD_RE.subn(_shift, code, count=1)
            if count != 1:
                raise PrinterLimitError(f"could not offset Z on move {line.strip()!r}")
            line = code + (sep + comment if sep else "")
        out.append(line)
    return out


def assert_belt_forward(lines: list[str]) -> None:
    """Refuse any backward belt move (negative Z delta) anywhere in the file."""
    frame = _fresh_belt_frame()
    for number, line in enumerate(lines, start=1):
        before = frame.travel_mm
        frame = apply_belt_line(frame, line)
        if frame.travel_mm < before:
            raise PrinterLimitError(
                f"Apex V1 belt would move backward by {before - frame.travel_mm} mm "
                f"at line {number}: {line.strip()!r}"
            )


def format_gcode_number(value: Decimal) -> str:
    """Emit a millimeter value that round-trips on a 0.001 mm grid."""
    quantized = value.quantize(Decimal("0.001"), rounding=ROUND_HALF_UP)
    if quantized != value:
        raise PrinterLimitError(f"belt index {value} mm is not on a 0.001 mm grid")
    rendered = format(quantized, "f")
    if "." in rendered:
        rendered = rendered.rstrip("0").rstrip(".")
    return rendered


def render_apex_v1_end_gcode(index_z: Decimal, *, feed_mm_min: Decimal) -> str:
    """Apex V1 shutdown. Heaters stay on until the belt index has finished.

    ``G28 Y`` then ``G28 X`` runs before any belt motion. The start block homes
    Y and only afterwards drives Y10 and Y0, so Y home is clear of the belt
    and the following X home does not drag the nozzle across the insole.
    ``M400`` waits until that motion is physically done before ``G92`` rewrites
    the logical origin. ``M104`` / ``M140`` are the last commands before the
    print-complete message, so neither heater idles off while the belt turns
    and neither stays on after the job.
    """
    z_text = format_gcode_number(index_z)
    feed_text = format_gcode_number(feed_mm_min)
    return (
        "M83\n"
        "G1 E-1 F1800\n"
        "\n"
        "M107\n"
        "M106 P1 S0\n"
        "\n"
        "G90\n"
        "G28 Y\n"
        "G28 X\n"
        "\n"
        f"G1 Z{z_text} F{feed_text}\n"
        "M400\n"
        "\n"
        "G92 Z0\n"
        "G92 E0\n"
        "M82\n"
        "\n"
        "M104 S0\n"
        "M140 S0\n"
        "M117 Print Complete"
    )


def commanded_belt_mm(lines: list[str]) -> Decimal:
    """Net belt travel of ``lines``, including priming and the index move.

    ``G92`` does not add travel. This is the physical check that the index
    landed on a whole number of revolutions.
    """
    frame = _fresh_belt_frame()
    for line in lines:
        frame = apply_belt_line(frame, line)
    return frame.travel_mm


def _replace_axis(code: str, letter: str, value: float) -> str:
    pattern = re.compile(rf"({letter})([+-]?(?:\d+(?:\.\d*)?|\.\d+))", re.IGNORECASE)
    replaced, count = pattern.subn(lambda match: f"{match.group(1)}{value:.3f}", code, count=1)
    if count != 1:
        raise PrinterLimitError(f"could not rewrite {letter} on move {code.strip()!r}")
    return replaced


def _find_line(lines: list[str], predicate, *, last: bool = False) -> int | None:
    found = None
    for index, line in enumerate(lines):
        if predicate(line):
            found = index
            if not last:
                return found
    return found


def _shutdown_index(lines: list[str]) -> int | None:
    """First line of the machine shutdown, so it can be replaced once."""
    filament = _find_line(
        lines,
        lambda line: line.strip().startswith("; filament end gcode"),
        last=True,
    )
    if filament is not None:
        index = filament
        while index > 0:
            prev = lines[index - 1]
            token = _command_token(prev)
            if prev.strip() == "" or prev.strip().startswith(";") or token in {"M106", "M107"}:
                index -= 1
                continue
            break
        return index
    end = _find_line(lines, lambda line: _command_token(line) == "PRINT_END", last=True)
    if end is None:
        return None
    index = end
    while index > 0:
        prev = lines[index - 1]
        token = _command_token(prev)
        words = _words(prev)
        pure_e = token in _MOTION and "X" not in words and "Y" not in words and "Z" not in words
        if (
            prev.strip() == ""
            or prev.strip().startswith(";")
            or token
            in {
                "M104",
                "M106",
                "M107",
                "M109",
                "M140",
                "M141",
                "M73",
                "M82",
                "M83",
                "M84",
                "G28",
                "G90",
                "G91",
                "G92",
                "PRINT_END",
                "PRINT_START",
            }
            or pure_e
        ):
            index -= 1
            continue
        break
    return index


def _model_start(lines: list[str], header_end: int) -> int | None:
    for index in range(header_end, len(lines)):
        if lines[index].strip() == ";LAYER_CHANGE":
            return index
    for index in range(header_end, len(lines)):
        if _command_token(lines[index]) in _MOTION and ({"X", "Y"} & set(_words(lines[index]))):
            return index
    return None


def _apply_y_travel_floor_line(
    line: str,
    x: float | None,
    y: float | None,
) -> tuple[str, float | None, float | None]:
    """Clamp one non-extruding Y below 0. An extruding Y below 0 is refused.

    This is the only Y-floor rewrite. Apex V1's X shift calls it, and so does
    the whole-file pass used for every printer. G92 updates the tracked
    position and is not rewritten. Unchanged lines are returned as the same
    string.
    """
    token = _command_token(line)
    if token == "G92":
        words = _words(line)
        if "X" in words:
            x = words["X"]
        if "Y" in words:
            y = words["Y"]
        return line, x, y
    if token not in _MOTION:
        return line, x, y

    words = _words(line)
    code, sep, comment = line.partition(";")
    extruding = "E" in words and words["E"] > 1e-9 and ("X" in words or "Y" in words)
    if "X" in words:
        x = words["X"]
    changed = False
    if "Y" in words:
        y_value = words["Y"]
        if not extruding and y_value < 0.0:
            y_value = APEX_V1_Y_TRAVEL_FLOOR_MM
            code = _replace_axis(code, "Y", y_value)
            changed = True
        y = y_value
    if extruding and y is not None and y < -1e-9:
        where = f"Y{y:.3f}" if x is None else f"X{x:.3f} Y{y:.3f}"
        raise PrinterLimitError(f"extrusion at {where} is below Y 0")
    if not changed:
        return line, x, y
    return code + (sep + comment if sep else ""), x, y


def apply_y_travel_floor(gcode: str) -> str:
    """Clamp every non-extruding Y below 0, including start, end, and leaders.

    Belt-index moves are ordinary motion lines and are covered here. An
    extruding move below Y 0 raises ``PrinterLimitError``. A file with no
    such travel is returned as the same string.
    """
    newline = "\r\n" if "\r\n" in gcode else "\n"
    lines = gcode.splitlines()
    out: list[str] = []
    changed = False
    position_x: float | None = None
    position_y: float | None = None
    for line in lines:
        rewritten, position_x, position_y = _apply_y_travel_floor_line(line, position_x, position_y)
        if rewritten != line:
            changed = True
        out.append(rewritten)
    if not changed:
        return gcode
    text = newline.join(out)
    if gcode.endswith(("\n", "\r")):
        text += newline
    return text


def _shift_model_line(line: str, x: float | None, y: float | None) -> tuple[str | None, float | None, float | None]:
    """Shift one model line. ``None`` drops a firmware command that V1 must not keep."""
    token = _command_token(line)
    if token in KLIPPER_COMMANDS:
        return None, x, y
    if token == "G92" and "Y" in _words(line):
        # A Y origin reset would override the printer's stored lastY calibration.
        return None, x, y
    if token not in _MOTION:
        return line, x, y

    words = _words(line)
    code, sep, comment = line.partition(";")
    if "X" in words:
        x = round(words["X"] + APEX_V1_X_TRANSLATION_MM, 3)
        code = _replace_axis(code, "X", x)
    shifted = code + (sep + comment if sep else "")
    # The Y floor is the shared rule. X limits below are Apex V1 only.
    clamped, x, y = _apply_y_travel_floor_line(shifted, x, y)
    words = _words(clamped)
    extruding = "E" in words and words["E"] > 1e-9 and ("X" in words or "Y" in words)
    if extruding:
        if x is None or y is None:
            raise PrinterLimitError("extrusion move has no X/Y position to check against Apex V1")
        if x < APEX_V1_X_MIN_MM - 1e-9 or x > APEX_V1_X_MAX_MM + 1e-9:
            raise PrinterLimitError(
                f"translated extrusion at X{x:.3f} Y{y:.3f} exceeds Apex V1 build volume "
                f"(X [{APEX_V1_X_MIN_MM:.0f}, {APEX_V1_X_MAX_MM:.0f}], Y >= 0)"
            )
    return clamped, x, y


# Native ApexCore and ApexForge use absolute XY, relative E and explicit feeds in mm/min.
# Preserve the tested 50/60 fallback on layers too short for 70/80.
_FILAMENT_AREA_MM2 = math.pi * (1.75 / 2) ** 2
_MAX_FLOW_MM3_S = 35.0
_WALL_FEEDS = {
    ("Outer wall", 2100): (3000, 4200),
    ("Inner wall", 2520): (3600, 4800),
}


_WALL_SPEED_NOTE = "Wall speeds up to 70/80 mm/s."
_NATIVE_CORE_FORGE_MATERIALS = frozenset({"apex_core", "apex_forge"})
_NATIVE_NOZZLE_BUMP_C = 5
_STOCK_NOZZLE_C = {"apex_core": 225, "apex_forge": 245}


def _accelerated_nozzle_c(nozzle_c: int, native_material: str | None) -> int:
    if native_material in _NATIVE_CORE_FORGE_MATERIALS:
        return int(nozzle_c) + _NATIVE_NOZZLE_BUMP_C
    return int(nozzle_c)


def _apply_native_core_forge_export(gcode: str, native_material: str) -> str:
    """Wall-speed promotion and matching +5 C nozzle offsets ship together."""
    gcode = _apply_wall_speeds(gcode)
    return _bump_nozzle_temperatures(gcode, native_material)


def _bump_nozzle_temperatures(gcode: str, native_material: str) -> str:
    stock = _STOCK_NOZZLE_C.get(native_material)
    if stock is None:
        return gcode
    target = stock + _NATIVE_NOZZLE_BUMP_C
    newline = "\r\n" if "\r\n" in gcode else "\n"
    lines: list[str] = []
    for line in gcode.splitlines():
        token = _command_token(line)
        if token in ("M104", "M109"):
            words = _words(line)
            if "S" in words and int(words["S"]) == stock:
                suffix = ""
                if ";" in line:
                    suffix = ";" + line.split(";", 1)[1]
                lines.append(f"{token} S{target}{suffix}")
                continue
        lines.append(line)
    text = newline.join(lines)
    if gcode.endswith("\n") or gcode.endswith("\r\n"):
        text += newline
    return text


def _apply_wall_speeds(gcode: str) -> str:
    # Native slice_stl exports before the server applies the requested printer.
    # Avoid a second scan and never promote a layer twice.
    if _WALL_SPEED_NOTE in gcode[:512]:
        return gcode
    newline = "\r\n" if "\r\n" in gcode else "\n"
    lines = gcode.splitlines()
    if not _speed_up_walls(lines):
        return gcode
    text = newline.join(lines).replace("No post-slice rewrite.", _WALL_SPEED_NOTE, 1)
    return text + newline if gcode.endswith("\n") else text


def _speed_up_walls(model: list[str]) -> bool:
    """Edit only stock positive wall feeds. Keep the four-second cooling floor."""
    feature = ""
    layer = 0
    position = None
    edits = []
    changed = False
    medium_s = fast_s = 0.0

    def finish_layer() -> None:
        nonlocal changed
        if not edits or medium_s < 4.0:
            return
        changed = True
        level = 1 if fast_s >= 4.0 else 0
        for index, feeds in edits:
            model[index] = model[index].rsplit(" F", 1)[0] + f" F{feeds[level]}"

    for index, line in enumerate(model):
        if line.startswith("; filament end gcode") or line == "PRINT_END":
            break
        if line == ";LAYER_CHANGE":
            finish_layer()
            layer += 1
            edits.clear()
            medium_s = fast_s = 0.0
        elif line.startswith(";TYPE:"):
            feature = line[6:].strip()
        elif line.startswith("G1 X"):
            words = _words(line)
            previous = position
            position = (words["X"], words["Y"]) if "Y" in words else None
            e = words.get("E", 0.0)
            feed = words.get("F", 0.0)
            if layer <= 5 or previous is None or position is None or e <= 0 or feed <= 0:
                continue
            distance = math.dist(previous, position)
            feeds = _WALL_FEEDS.get((feature, feed))
            # Stay below 35 mm³/s even when wall simplification concentrates E.
            if (
                feeds
                and line.endswith(f" F{int(feed)}")
                and e * _FILAMENT_AREA_MM2 * (feeds[1] / 60) <= distance * _MAX_FLOW_MM3_S
            ):
                edits.append((index, feeds))
                medium_s += distance * 60 / feeds[0]
                fast_s += distance * 60 / feeds[1]
            else:
                medium_s += distance * 60 / feed
                fast_s += distance * 60 / feed
    finish_layer()
    return changed


def _adapt_apex_v1(gcode: str, *, nozzle_c: int, bed_c: int) -> str:
    newline = "\r\n" if "\r\n" in gcode else "\n"
    lines = gcode.splitlines()
    exec_at = _find_line(lines, lambda line: line.strip() == "; EXECUTABLE_BLOCK_START")
    if exec_at is None:
        header_end = _find_line(lines, lambda line: _command_token(line) == "PRINT_START")
        if header_end is None:
            header_end = 0
    else:
        header_end = exec_at
    model_at = _model_start(lines, header_end)
    shut_at = _shutdown_index(lines)
    if model_at is None or shut_at is None or model_at >= shut_at:
        raise PrinterLimitError("could not separate the model toolpath from start and end gcode")

    fans = [
        lines[index]
        for index in range(header_end, model_at)
        if _command_token(lines[index]) == "M106"
    ]
    model: list[str] = []
    position_x: float | None = None
    position_y: float | None = None
    for line in lines[model_at:shut_at]:
        rewritten, position_x, position_y = _shift_model_line(line, position_x, position_y)
        if rewritten is not None:
            model.append(rewritten)

    trailer_at = _find_line(lines, lambda line: line.strip() == "; EXECUTABLE_BLOCK_END")
    if trailer_at is None:
        trailer: list[str] = []
    else:
        trailer = [line for line in lines[trailer_at:] if _command_token(line) not in KLIPPER_COMMANDS]

    start = APEX_V1_START_GCODE.format(bed_temp=int(bed_c), nozzle_temp=int(nozzle_c)).splitlines()
    spec = get_printer("apex_v1")
    if spec.belt_revolution_mm is None or spec.belt_index_feed_mm_min is None:
        raise PrinterLimitError("Apex V1 has no belt revolution configured")
    advance, frame = measure_priming_advance(start)
    model = _offset_model_z(model, advance)
    for line in fans:
        frame = apply_belt_line(frame, line)
    for line in model:
        frame = apply_belt_line(frame, line)
    revolution = spec.belt_revolution_mm
    final_z = max(frame.logical_mm, frame.peak_mm)
    if final_z > revolution:
        raise PrinterLimitError(
            f"Apex V1 print ends at belt Z {format(final_z, 'f')} mm "
            f"({format(advance, 'f')} mm priming advance included), past the "
            f"{format(revolution, 'f')} mm belt revolution. The print would cross the "
            "belt seam, so it is not exported for Apex V1"
        )
    # Absolute end destination in the job's single Z reference. Priming,
    # printing and this move add up to Z780, past the belt seam.
    index_z = revolution
    end = render_apex_v1_end_gcode(index_z, feed_mm_min=spec.belt_index_feed_mm_min).splitlines()
    out: list[str] = []
    out.extend(lines[:header_end])
    out.append("; printer_id = apex_v1")
    out.append(f"; machine_x_translation_mm = {APEX_V1_X_TRANSLATION_MM:.3f}")
    out.append(f"; machine_x_center_mm = {APEX_V1_X_CENTER_MM:.3f}")
    out.append("; EXECUTABLE_BLOCK_START")
    out.extend(start)
    out.extend(fans)
    out.extend(model)
    out.extend(end)
    if not trailer or trailer[0].strip() != "; EXECUTABLE_BLOCK_END":
        out.append("; EXECUTABLE_BLOCK_END")
    out.extend(trailer)
    text = newline.join(out) + newline
    leaked = sorted({_command_token(line) for line in text.splitlines()} & KLIPPER_COMMANDS)
    if leaked:
        raise PrinterLimitError("Apex V1 export still contains " + ", ".join(leaked))
    if _G92_Y_OFFSET_RE.search(text):
        raise PrinterLimitError("refusing to emit G92 Y0.25")
    out_lines = text.splitlines()
    assert_belt_forward(out_lines)
    total_belt = commanded_belt_mm(out_lines)
    if total_belt != revolution:
        raise PrinterLimitError(
            f"Apex V1 belt advance is {format(total_belt, 'f')} mm, not one "
            f"{format(revolution, 'f')} mm revolution"
        )
    return text


def motion_summary(gcode: str) -> dict:
    """Bounds and totals used to compare an Apex V1 export with Apex V2."""
    x = y = None
    extrude_x: list[float] = []
    extrude_y: list[float] = []
    travel_y: list[float] = []
    e_total = 0.0
    negative_y_travels = 0
    klipper = 0
    layers = 0
    first_extrude_y = None
    for line in gcode.splitlines():
        if line.strip() == ";LAYER_CHANGE":
            layers += 1
        token = _command_token(line)
        if token in KLIPPER_COMMANDS:
            klipper += 1
        if token not in _MOTION:
            continue
        words = _words(line)
        if "X" in words:
            x = words["X"]
        if "Y" in words:
            y = words["Y"]
        extruding = "E" in words and words["E"] > 1e-9 and ("X" in words or "Y" in words)
        if extruding and y is not None and x is not None:
            extrude_x.append(x)
            extrude_y.append(y)
            e_total += words["E"]
            if first_extrude_y is None:
                first_extrude_y = y
        elif y is not None and ("X" in words or "Y" in words):
            travel_y.append(y)
            if y < 0.0:
                negative_y_travels += 1
    return {
        "layers": layers,
        "extrusion_e": e_total,
        "extrusion_count": len(extrude_x),
        "x_min": min(extrude_x) if extrude_x else None,
        "x_max": max(extrude_x) if extrude_x else None,
        "y_min": min(extrude_y) if extrude_y else None,
        "y_max": max(extrude_y) if extrude_y else None,
        "first_extrusion_y": first_extrude_y,
        "klipper_commands": klipper,
        "negative_y_travels": negative_y_travels,
        "travel_y_min": min(travel_y) if travel_y else None,
    }
