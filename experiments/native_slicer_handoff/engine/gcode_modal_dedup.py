"""Drop redundant modal words from already-emitted G-code.

The emitter writes a feedrate on every travel, extrusion, retraction, and Z hop,
repeats both fan lines after the ApexLight ramp has flattened, and writes
``E0.00000`` on the dry wipe. Those words do not change what the machine does
when the modal state is already there. This pass removes only the ones a
state machine can prove are no-ops. Coordinates, extrusion lengths, acceleration
(``M201``, ``M203``, ``M204``, ``M205``), and geometry are not rewritten.

Feedrate is one modal value shared by every motion command. Fan speed is tracked
per channel: a bare ``M106`` and ``M106 P0`` are channel 0, and ``P1``, ``P2``,
and any other ``P`` index are their own channels. ``M107`` is never deleted.
A bare ``M107`` is channel 0 off; ``M107 Pn`` is channel ``n`` off. Because a
bare ``M107`` can also clear other fans on some firmwares, every other channel
is marked unknown so the next explicit ``M106`` for that channel is kept.

``E0`` is removed only in relative extrusion (``M83``) and only when the word
parses as an exact zero. That is a zero delta: the extruder position does not
change, which is the same state as omitting ``E``. Absolute ``E0`` (``M82``)
moves the extruder to coordinate 0 and is kept. ``G92 E0`` is not a move and
is left untouched. Before ``M82`` or ``M83`` has been seen, and after any
command that might change the mode, the mode is unknown and ``E0`` is kept.

Cached feed, fan, and extrusion-mode state is cleared when a command could
change them. ``PRINT_START`` and ``PRINT_END`` are opaque macros. ``G28`` and
``G20`` / ``G21`` clear the feed cache. ``SET_PRINT_STATS_INFO`` and
``SET_PRESSURE_ADVANCE`` do not move axes or set fans, so they do not clear
the cache. Anything else that is not a fully interpreted ``G`` or ``M`` word
clears feed, fans, and extrusion mode, and the next explicit word is kept.
"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import NamedTuple

_MOTION = {"G0", "G00", "G1", "G01", "G2", "G02", "G3", "G03"}
_RESET_FEED = {"G20", "G21", "G28"}
_E_MODE = {"M82": False, "M83": True}
# These do not change modal feed, fan speed, or M82/M83.
_SAFE = {
    "G4",
    "G90",
    "G91",
    "G92",
    "M73",
    "M104",
    "M105",
    "M109",
    "M114",
    "M140",
    "M190",
    "M201",
    "M203",
    "M204",
    "M205",
    "M220",
    "M221",
    "M400",
}
# Klipper commands that set stats or pressure advance and do not move or cool.
_SAFE_MACROS = {"SET_PRINT_STATS_INFO", "SET_PRESSURE_ADVANCE"}
_AXIS = set("XYZIJKR")


class Motion(NamedTuple):
    """Machine state after one G0/G1/G2/G3, in the active coordinate system."""

    x: Decimal | None
    y: Decimal | None
    z: Decimal | None
    e: Decimal | None
    f: Decimal | None
    fans: tuple[tuple[int, Decimal], ...]
    e_delta: Decimal | None


def _decimal(token: str) -> Decimal | None:
    try:
        return Decimal(token)
    except InvalidOperation:
        return None


def _head(parts: list[str]) -> str:
    return parts[0].upper() if parts else ""


def ensure_modal_feed(command: str, modal_f: str | None) -> tuple[str, str | None]:
    """Spell the active feed on ``command`` using the last explicit ``F`` token.

    Identity hashes compare this text. A feed that was omitted because it was
    already modal is written back with the same token the previous move used,
    so the digest stays the motion and the feed, not the redundant word.
    """
    parts = command.split()
    if not parts or _head(parts) not in _MOTION:
        return command, modal_f
    f_word = None
    for part in parts[1:]:
        if len(part) > 1 and part[0] in "Ff":
            f_word = part if part[0] == "F" else "F" + part[1:]
    if f_word is not None:
        return command, f_word
    if modal_f:
        return command + " " + modal_f, modal_f
    return command, modal_f


def _rebuild(line: str, parts: list[str], drop: set[int]) -> str:
    code, sep, comment = line.partition(";")
    kept = [part for index, part in enumerate(parts) if index not in drop]
    new_code = " ".join(kept)
    if not sep:
        return new_code
    if code.endswith((" ", "\t")):
        return new_code + " " + sep + comment
    return new_code + sep + comment


def _parse_fan(parts: list[str]) -> tuple[int, Decimal | None] | None:
    """``(channel, speed)`` for a pure ``M106``/``M107`` speed word.

    ``None`` means the line has a parameter this pass does not model, so the
    caller must keep the line and forget the fan cache.
    """
    channel = 0
    speed: Decimal | None = None
    saw_s = False
    for part in parts[1:]:
        if len(part) < 2:
            return None
        letter = part[0].upper()
        if letter == "P":
            value = _decimal(part[1:])
            if value is None or value != value.to_integral_value():
                return None
            channel = int(value)
        elif letter == "S":
            value = _decimal(part[1:])
            if value is None:
                return None
            speed = value
            saw_s = True
        else:
            return None
    if parts[0].upper() == "M107":
        return channel, Decimal(0)
    if not saw_s:
        return channel, None
    return channel, speed


class _Modal:
    def __init__(self) -> None:
        self.feed: Decimal | None = None
        self.fans: dict[int, Decimal] = {}
        self.e_relative: bool | None = None
        self.abs_xyz = True
        self.x: Decimal | None = None
        self.y: Decimal | None = None
        self.z: Decimal | None = None
        self.e = Decimal(0)
        self.motions: list[Motion] = []

    def reset_all(self) -> None:
        self.feed = None
        self.fans.clear()
        self.e_relative = None

    def reset_feed(self) -> None:
        self.feed = None

    def fan_snapshot(self) -> tuple[tuple[int, Decimal], ...]:
        return tuple(sorted(self.fans.items()))

    def _apply_axis(self, axis: str, value: Decimal) -> None:
        if axis == "X":
            self.x = value if self.abs_xyz or self.x is None else self.x + value
        elif axis == "Y":
            self.y = value if self.abs_xyz or self.y is None else self.y + value
        elif axis == "Z":
            self.z = value if self.abs_xyz or self.z is None else self.z + value

    def _set_g92(self, parts: list[str]) -> None:
        for part in parts[1:]:
            if len(part) < 2:
                continue
            letter = part[0].upper()
            value = _decimal(part[1:])
            if value is None:
                continue
            if letter == "X":
                self.x = value
            elif letter == "Y":
                self.y = value
            elif letter == "Z":
                self.z = value
            elif letter == "E":
                self.e = value

    def consume(self, line: str, *, record: bool) -> str | None:
        code = line.split(";", 1)[0].strip()
        if not code:
            return line
        if "*" in code:
            self.reset_all()
            return line
        parts = code.split()
        head = _head(parts)
        if head in _E_MODE:
            self.e_relative = _E_MODE[head]
            return line
        if head == "G90":
            self.abs_xyz = True
            return line
        if head == "G91":
            self.abs_xyz = False
            return line
        if head == "G92":
            if record:
                self._set_g92(parts)
            return line
        if head in _RESET_FEED:
            self.reset_feed()
            return line
        if head in _SAFE or head in _SAFE_MACROS:
            return line
        if head in ("M106", "M107"):
            return self._fan(line, parts)
        if head in _MOTION:
            return self._motion(line, parts, record=record)
        self.reset_all()
        return line

    def _fan(self, line: str, parts: list[str]) -> str | None:
        parsed = _parse_fan(parts)
        if parsed is None:
            self.fans.clear()
            return line
        channel, speed = parsed
        if parts[0].upper() == "M107":
            # Keep the line. A bare M107 is channel 0; other channels become
            # unknown so a later M106 that restores them is not dropped.
            self.fans.clear()
            self.fans[channel] = Decimal(0)
            return line
        if speed is None:
            self.fans.pop(channel, None)
            return line
        if self.fans.get(channel) == speed:
            return None
        self.fans[channel] = speed
        return line

    def _motion(self, line: str, parts: list[str], *, record: bool) -> str | None:
        drop: set[int] = set()
        e_indexes: list[int] = []
        f_indexes: list[int] = []
        has_axis = False
        e_value: Decimal | None = None
        f_value: Decimal | None = None
        axis_words: list[tuple[str, Decimal]] = []
        for index, part in enumerate(parts):
            if index == 0 or len(part) < 2:
                continue
            letter = part[0].upper()
            if letter in _AXIS:
                value = _decimal(part[1:])
                if value is None:
                    return line
                has_axis = True
                if letter in "XYZ":
                    axis_words.append((letter, value))
            elif letter == "E":
                value = _decimal(part[1:])
                if value is None:
                    return line
                e_indexes.append(index)
                e_value = value
            elif letter == "F":
                value = _decimal(part[1:])
                if value is None:
                    return line
                f_indexes.append(index)
                f_value = value
        if len(e_indexes) > 1 or len(f_indexes) > 1:
            if f_value is not None and f_value > 0:
                self.feed = f_value
            if record:
                self._record(axis_words, e_value, bool(e_indexes))
            return line
        if (
            len(e_indexes) == 1
            and e_value is not None
            and e_value == 0
            and self.e_relative is True
        ):
            drop.add(e_indexes[0])
        if len(f_indexes) == 1 and f_value is not None:
            if f_value > 0 and self.feed is not None and self.feed == f_value:
                drop.add(f_indexes[0])
            elif f_value > 0:
                self.feed = f_value
            else:
                self.feed = None
        remaining_e = len(e_indexes) == 1 and e_indexes[0] not in drop
        remaining_f = len(f_indexes) == 1 and f_indexes[0] not in drop
        # A bare G1 is not a legal no-op. Keep the original line instead.
        if drop and not has_axis and not remaining_e and not remaining_f:
            drop.clear()
        if record:
            # Record the words on this line, not the words the deduper keeps.
            # A relative E0 and a missing E are both a zero delta; absolute E0 is not.
            self._record(axis_words, e_value if e_indexes else None, bool(e_indexes))
        if not drop:
            return line
        return _rebuild(line, parts, drop)

    def _record(self, axis_words: list[tuple[str, Decimal]], e_word: Decimal | None, has_e: bool) -> None:
        for letter, value in axis_words:
            self._apply_axis(letter, value)
        if not has_e or e_word is None:
            e_delta = Decimal(0) if self.e_relative is True else None
        elif self.e_relative is True:
            e_delta = e_word
            self.e += e_word
        elif self.e_relative is False:
            e_delta = e_word - self.e
            self.e = e_word
        else:
            e_delta = None
        e_pos = None
        if has_e or self.e_relative is not None:
            e_pos = self.e
        self.motions.append(Motion(self.x, self.y, self.z, e_pos, self.feed, self.fan_snapshot(), e_delta))


def dedupe_modal_commands(text: str) -> str:
    """Return ``text`` with proven-redundant ``M106``, ``F``, and relative ``E0`` removed."""
    state = _Modal()
    kept: list[str] = []
    for line in text.splitlines():
        rewritten = state.consume(line, record=False)
        if rewritten is not None:
            kept.append(rewritten)
    newline = "\r\n" if "\r\n" in text else "\n"
    body = newline.join(kept)
    if text.endswith(("\n", "\r\n")):
        body += newline
    return body


def decode_motions(text: str) -> list[Motion]:
    """Interpret motion the same way the deduper decides what is redundant.

    Opaque macros clear feed, fans, and extrusion mode. A motion whose feed
    was only implied across that boundary records ``f is None``. Comparing
    this list before and after dedupe fails if a required word was removed.
    """
    state = _Modal()
    for line in text.splitlines():
        state.consume(line, record=True)
    return state.motions


def measure_gcode(text: str) -> dict[str, int]:
    """Counts the report compares: fan lines, feed words, zero-E moves, size."""
    m106 = 0
    f_tokens = 0
    e0_moves = 0
    for raw in text.splitlines():
        code = raw.split(";", 1)[0].strip()
        if not code:
            continue
        parts = code.split()
        head = _head(parts)
        if head == "M106":
            m106 += 1
        if head not in _MOTION:
            continue
        for part in parts[1:]:
            if len(part) < 2:
                continue
            letter = part[0].upper()
            if letter == "F":
                f_tokens += 1
            elif letter == "E":
                value = _decimal(part[1:])
                if value is not None and value == 0:
                    e0_moves += 1
    return {
        "m106": m106,
        "f_tokens": f_tokens,
        "e0_moves": e0_moves,
        "lines": len(text.splitlines()),
        "bytes": len(text.encode("utf-8")),
    }
