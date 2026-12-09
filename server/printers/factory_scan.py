"""Read the committed factory macros. The slicer does not emit or edit them."""
from __future__ import annotations

import re
from pathlib import Path

_HEATER = re.compile(r"^(?:M104|M109|M140|M190|G10)\b", re.I)
_M106 = re.compile(r"^M106\b", re.I)
_M107 = re.compile(r"^M107\b", re.I)


def scan_factory_macros(directory: Path) -> list[dict]:
    """Every temperature-related line in the verbatim factory files.

    Heater setpoints (M104/M109/M140/M190/G10) and fan thermostatic lines are
    both reported. A literal 270 is reported wherever it appears.
    """
    rows: list[dict] = []
    for path in sorted(directory.glob("*")):
        if not path.is_file():
            continue
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
            code = line.split(";", 1)[0].strip()
            kind = None
            if _HEATER.match(code):
                kind = "heater"
            elif _M106.match(code) or _M107.match(code):
                kind = "fan"
            elif "270" in line:
                kind = "literal-270"
            if kind is None:
                continue
            rows.append(
                {
                    "file": path.name,
                    "line": number,
                    "kind": kind,
                    "text": line,
                }
            )
    return rows
