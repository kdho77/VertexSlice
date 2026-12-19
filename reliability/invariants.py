"""Validation invariants shared by the corpus and stress runners.

A returned toolpath is legal only when the native report passed and the text
has no executable M562/M567 and no extruding move below Y 0. A refusal that
raises before any text exists is fail-closed: the caller must not write a file.
"""

from __future__ import annotations


def _extrusion_below_belt(text: str) -> int:
    y = 0.0
    count = 0
    for line in text.splitlines():
        head = line.split(";", 1)[0].strip()
        if not (head.startswith("G0") or head.startswith("G1")):
            continue
        words = head.split()
        if not words:
            continue
        e_value = None
        for word in words[1:]:
            if len(word) < 2:
                continue
            axis = word[0]
            if axis not in "XYZE":
                continue
            try:
                value = float(word[1:])
            except ValueError:
                continue
            if axis == "Y":
                y = value
            elif axis == "E":
                e_value = value
        if e_value is not None and e_value > 0.0 and y < 0.0:
            count += 1
    return count


def _executable_marker(text: str) -> list[str]:
    found = []
    for line in text.splitlines():
        head = line.split(";", 1)[0].strip()
        if head.startswith("M562") or head.startswith("M567"):
            found.append(head.split()[0])
    return found


def legal_problems(text: str, report: dict) -> list[str]:
    """Empty when the native slice may be kept. Otherwise the broken checks."""
    problems: list[str] = []
    if not isinstance(report, dict) or not report.get("ok"):
        problems.append("report_not_ok")
    outside = report.get("outside_segments") if isinstance(report, dict) else None
    if outside not in (0, None):
        problems.append(f"outside_segments={outside}")
    checks = {item.get("check"): item for item in (report or {}).get("checks") or []}
    travel = checks.get("travel_inside") or {}
    detail = str(travel.get("detail") or "")
    if travel and not travel.get("ok"):
        problems.append("travel_inside")
    if "unrouted=" in detail and "unrouted=0" not in detail:
        problems.append("unrouted")
    markers = _executable_marker(text or "")
    if markers:
        problems.append("executable_" + "_".join(sorted(set(markers))))
    below = _extrusion_below_belt(text or "")
    if below:
        problems.append(f"extrusion_below_y0={below}")
    if not (text or "").lstrip().startswith(";"):
        # Native files start with a comment header. A bare move stream is not one.
        if text and not any(line.startswith(";") for line in text.splitlines()[:8]):
            problems.append("missing_native_header")
    return problems


def section_problems(sections) -> list[str]:
    """Geometry preprocessing: a contiguous run of positive-area sections."""
    if not sections:
        return ["no_sections"]
    problems = []
    indexes = [int(section["index"]) for section in sections]
    if indexes != list(range(indexes[0], indexes[0] + len(indexes))):
        problems.append("section_index_gap")
    for section in sections:
        area = 0.0
        for poly in section.get("polys") or []:
            area += float(poly.area)
        if area <= 0.0:
            problems.append(f"empty_section_{section.get('index')}")
            break
    return problems
