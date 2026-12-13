"""Compare patched G-code to a live-image slice.

Usage: python pr110_gcode_check.py LIVE.gcode PATCHED.gcode

Byte-identical files pass. Otherwise every changed line must be a layer-entry
travel (a G0/G1 XY move with no E word) or a print-time comment derived from
that motion (;TIME:, estimated printing time, or the header M73). Extrusion
lines changed, positive-E total delta, all-E total delta, and newly introduced
Y-decreasing travels must all be 0.

The checker does not import the slicer.
"""
from __future__ import annotations

import hashlib
import re
import sys
from decimal import Decimal

_WORD = re.compile(r"([A-Za-z])([+-]?(?:\d+(?:\.\d*)?|\.\d+))")
_MOTION = {"G0", "G00", "G1", "G01"}
_TIME_LINE = re.compile(
    r"^(?:;TIME:\d+"
    r"|; estimated printing time \(normal mode\) = .+"
    r"|M73 P0 R\d+)\Z"
)


def _code(line: str) -> str:
    return line.split(";", 1)[0].strip()


def _head(code: str) -> str:
    if not code:
        return ""
    return code.split()[0].upper()


def _words(code: str) -> dict[str, Decimal]:
    return {match.group(1).upper(): Decimal(match.group(2)) for match in _WORD.finditer(code)}


def _is_xy_travel(line: str) -> bool:
    """G0/G1 that moves X or Y and has no E word."""
    code = _code(line)
    if _head(code) not in _MOTION:
        return False
    words = _words(code)
    if "X" not in words and "Y" not in words:
        return False
    return "E" not in words


def _is_time_line(line: str) -> bool:
    return _TIME_LINE.match(line.strip()) is not None


def _extrusion_lines(text: str) -> list[str]:
    """XY moves with a positive E word, in file order. Comments are stripped."""
    kept = []
    for raw in text.splitlines():
        code = _code(raw)
        if _head(code) not in _MOTION:
            continue
        words = _words(code)
        if "X" not in words and "Y" not in words:
            continue
        if "E" not in words or words["E"] <= 0:
            continue
        kept.append(code)
    return kept


def _e_totals(text: str) -> tuple[Decimal, Decimal]:
    """Positive E on XY moves, and every E word on a G0/G1."""
    positive = Decimal(0)
    everything = Decimal(0)
    for raw in text.splitlines():
        code = _code(raw)
        if _head(code) not in _MOTION:
            continue
        words = _words(code)
        if "E" not in words:
            continue
        everything += words["E"]
        if ("X" in words or "Y" in words) and words["E"] > 0:
            positive += words["E"]
    return positive, everything


def _y_negative_travels(text: str) -> int:
    """XY travels (no E word) whose Y decreases. Absolute XY unless G91."""
    absolute = True
    x = Decimal(0)
    y = Decimal(0)
    seen = False
    count = 0
    for raw in text.splitlines():
        code = _code(raw)
        if not code:
            continue
        head = _head(code)
        if head == "G90":
            absolute = True
            continue
        if head == "G91":
            absolute = False
            continue
        if head == "G92":
            words = _words(code)
            if "X" in words:
                x = words["X"]
            if "Y" in words:
                y = words["Y"]
            continue
        if head not in _MOTION:
            continue
        words = _words(code)
        if "X" not in words and "Y" not in words:
            continue
        if "E" in words:
            if absolute:
                if "X" in words:
                    x = words["X"]
                if "Y" in words:
                    y = words["Y"]
            else:
                x += words.get("X", Decimal(0))
                y += words.get("Y", Decimal(0))
            seen = True
            continue
        if absolute:
            nx = words.get("X", x)
            ny = words.get("Y", y)
        else:
            nx = x + words.get("X", Decimal(0))
            ny = y + words.get("Y", Decimal(0))
        if seen and ny < y:
            count += 1
        x, y = nx, ny
        seen = True
    return count


def _print_time(text: str) -> dict[str, str]:
    found = {"time_s": "", "estimated": "", "m73": ""}
    for line in text.splitlines():
        if not found["time_s"] and line.startswith(";TIME:"):
            found["time_s"] = line.split(":", 1)[1].strip()
        elif not found["estimated"] and line.startswith("; estimated printing time (normal mode) = "):
            found["estimated"] = line.split("=", 1)[1].strip()
        elif not found["m73"] and line.startswith("M73 P0 R"):
            found["m73"] = line.split()[-1][1:]
        if found["time_s"] and found["estimated"] and found["m73"]:
            break
    return found


def _changed_lines(live: list[str], patched: list[str]) -> list[tuple[str, str]]:
    """Pairs of (live line or '', patched line or '') for the symmetric diff."""
    import difflib

    changes = []
    matcher = difflib.SequenceMatcher(a=live, b=patched, autojunk=False)
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            continue
        left = live[i1:i2]
        right = patched[j1:j2]
        width = max(len(left), len(right))
        for index in range(width):
            changes.append(
                (
                    left[index] if index < len(left) else "",
                    right[index] if index < len(right) else "",
                )
            )
    return changes


def compare(live_text: str, patched_text: str) -> dict:
    live_lines = live_text.splitlines()
    patched_lines = patched_text.splitlines()
    identical = live_text == patched_text
    live_ext = _extrusion_lines(live_text)
    patched_ext = _extrusion_lines(patched_text)
    extrusion_changed = 0
    if live_ext != patched_ext:
        width = max(len(live_ext), len(patched_ext))
        extrusion_changed = sum(
            1
            for index in range(width)
            if (live_ext[index] if index < len(live_ext) else None)
            != (patched_ext[index] if index < len(patched_ext) else None)
        )
    live_pos, live_all = _e_totals(live_text)
    patched_pos, patched_all = _e_totals(patched_text)
    live_neg = _y_negative_travels(live_text)
    patched_neg = _y_negative_travels(patched_text)
    changes = [] if identical else _changed_lines(live_lines, patched_lines)
    other = []
    travel_changes = 0
    time_changes = 0

    def _kind(line: str) -> str:
        if not line:
            return "empty"
        if _is_xy_travel(line):
            return "travel"
        if _is_time_line(line):
            return "time"
        return "other"

    for left, right in changes:
        kinds = {_kind(left), _kind(right)} - {"empty"}
        if kinds == {"travel"}:
            travel_changes += 1
        elif kinds == {"time"}:
            time_changes += 1
        else:
            for line in (left, right):
                if line and _kind(line) == "other":
                    other.append(line)
    return {
        "identical": identical,
        "live_bytes": len(live_text.encode()),
        "patched_bytes": len(patched_text.encode()),
        "live_sha256": hashlib.sha256(live_text.encode()).hexdigest(),
        "patched_sha256": hashlib.sha256(patched_text.encode()).hexdigest(),
        "extrusion_lines_changed": extrusion_changed,
        "positive_e_live": format(live_pos, "f"),
        "positive_e_patched": format(patched_pos, "f"),
        "positive_e_delta": format(patched_pos - live_pos, "f"),
        "all_e_live": format(live_all, "f"),
        "all_e_patched": format(patched_all, "f"),
        "all_e_delta": format(patched_all - live_all, "f"),
        "y_negative_travel_live": live_neg,
        "y_negative_travel_patched": patched_neg,
        "y_negative_travel_introduced": max(0, patched_neg - live_neg),
        "changed_line_pairs": len(changes),
        "travel_line_pairs": travel_changes,
        "time_line_pairs": time_changes,
        "other_changed_lines": other[:12],
        "other_changed_count": len(other),
        "live_print_time": _print_time(live_text),
        "patched_print_time": _print_time(patched_text),
    }


def _ok(report: dict) -> bool:
    if report["identical"]:
        return True
    return (
        report["extrusion_lines_changed"] == 0
        and Decimal(report["positive_e_delta"]) == 0
        and Decimal(report["all_e_delta"]) == 0
        and report["y_negative_travel_introduced"] == 0
        and report["other_changed_count"] == 0
    )


def main(argv: list[str]) -> int:
    if len(argv) != 3:
        print("usage: python pr110_gcode_check.py LIVE.gcode PATCHED.gcode", file=sys.stderr)
        return 2
    live_text = open(argv[1], encoding="utf-8", errors="replace").read()
    patched_text = open(argv[2], encoding="utf-8", errors="replace").read()
    report = compare(live_text, patched_text)
    print(f"identical={report['identical']}")
    print(f"bytes live={report['live_bytes']} patched={report['patched_bytes']}")
    print(f"sha256 live={report['live_sha256']} patched={report['patched_sha256']}")
    print(f"extrusion_lines_changed={report['extrusion_lines_changed']}")
    print(f"positive_e_delta={report['positive_e_delta']}")
    print(f"all_e_delta={report['all_e_delta']}")
    print(
        "y_negative_travel "
        f"live={report['y_negative_travel_live']} "
        f"patched={report['y_negative_travel_patched']} "
        f"introduced={report['y_negative_travel_introduced']}"
    )
    print(
        "changed_line_pairs="
        f"{report['changed_line_pairs']} travel={report['travel_line_pairs']} "
        f"time={report['time_line_pairs']} other={report['other_changed_count']}"
    )
    print(f"print_time live={report['live_print_time']} patched={report['patched_print_time']}")
    for line in report["other_changed_lines"]:
        print(f"OTHER {line}")
    if _ok(report):
        print("GCODE CHECK PASS")
        return 0
    print("GCODE CHECK FAIL")
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
