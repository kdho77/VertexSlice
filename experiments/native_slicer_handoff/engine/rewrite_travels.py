"""Replace non-extruding XY travels using the STL inset router.

Extrusion, temperatures, speeds, layer height, the belt-advance retract,
bare Z, unretract, and the underside seam move are copied unchanged.
No travel retract and no Z hop is inserted.
"""

from __future__ import annotations

import math
import re

import numpy as np

from interior_route import machine_from_plane, make_region, plane_from_machine, slice_belt_loops

_AXIS = re.compile(r"([XYZEF])(-?(?:\d+\.?\d*|\.\d+))")
_WIDTH = re.compile(r";WIDTH:(-?\d+\.?\d*)")
PHYSICAL = (1.0, math.sqrt(2.0))
HEADER = (
    "; EXPERIMENTAL interior-travel correction. Not approved for production or print.",
    "; Not a print authorization. Non-extruding travels use the STL section inset by 1.5 outer-wall widths.",
)


def _axes(cmd: str) -> dict:
    return {m.group(1): float(m.group(2)) for m in _AXIS.finditer(cmd)}


def wall_width(text: str) -> float:
    feature = ""
    widths = []
    for raw in text.splitlines():
        if raw.startswith(";TYPE:"):
            feature = raw.split(":", 1)[1].strip()
            continue
        if feature == "Outer wall":
            match = _WIDTH.match(raw.strip())
            if match:
                widths.append(float(match.group(1)))
    if not widths:
        raise ValueError("printed file has no outer-wall ;WIDTH:")
    return float(np.median(widths))


def _fmt(x: float, y: float, feed) -> str:
    return f"G1 X{x:.3f} Y{y:.3f} F{int(round(float(feed)))} ;interior"


def _machine_path(path, end_xy):
    """Drop the start point. Force the last point onto the original endpoint."""
    if len(path) < 2:
        return []
    points = []
    prev = None
    for px, py in path[1:]:
        mx, my = machine_from_plane(px, py)
        point = (round(mx, 3), round(my, 3))
        if prev is None or abs(point[0] - prev[0]) > 1e-6 or abs(point[1] - prev[1]) > 1e-6:
            points.append(point)
            prev = point
    if not points:
        return []
    points[-1] = (round(float(end_xy[0]), 3), round(float(end_xy[1]), 3))
    deduped = [points[0]]
    for point in points[1:]:
        if abs(point[0] - deduped[-1][0]) > 1e-6 or abs(point[1] - deduped[-1][1]) > 1e-6:
            deduped.append(point)
    return deduped


def rewrite_text(text: str, triangles: np.ndarray, width: float | None = None):
    """Return corrected G-code, unresolved travels, and a small count report."""
    if width is None:
        width = wall_width(text)
    xmz_max = float((triangles[:, :, 0] - triangles[:, :, 2]).max())
    lines = text.splitlines()
    x = y = z = None
    feed_modal = 12000.0
    layer_z = None
    layer_index = 0
    feature = ""
    between = False
    travels = []
    for lineno, raw in enumerate(lines, 1):
        if raw.startswith(";LAYER_CHANGE"):
            layer_index += 1
            continue
        if raw.startswith(";TYPE:"):
            feature = raw.split(":", 1)[1].strip()
            continue
        if raw.startswith(";Z:"):
            try:
                layer_z = float(raw.split(":", 1)[1])
            except ValueError:
                pass
            continue
        cmd = raw.split(";", 1)[0].strip()
        if not cmd.startswith("G0") and not cmd.startswith("G1"):
            continue
        axes = _axes(cmd)
        nx, ny, nz = x, y, z
        if "X" in axes:
            nx = axes["X"]
        if "Y" in axes:
            ny = axes["Y"]
        if "Z" in axes:
            nz = axes["Z"]
        if "F" in axes:
            feed_modal = axes["F"]
        e = axes.get("E")
        has_xy = "X" in axes or "Y" in axes
        has_z = "Z" in axes
        kind = None
        if e is not None and e > 1e-9 and has_xy:
            kind = "extrude"
        elif e is not None and e < -1e-9 and not has_xy and not has_z:
            kind = "retract"
            if abs(e + 0.5) <= 0.02:
                between = True
        elif e is not None and e > 1e-9 and not has_xy and not has_z:
            kind = "unretract"
            between = False
        elif has_z and not has_xy and e is None:
            kind = "z"
        elif has_xy and (e is None or abs(e) <= 1e-9) and not has_z:
            kind = "travel"
        seam = False
        if kind == "travel" and x is not None and y is not None and ny is not None:
            if "underside seam adjustment" in raw:
                seam = True
            elif between and max(y, ny) <= 0.60:
                seam = True
        if kind == "travel" and not seam and x is not None and y is not None and layer_z is not None:
            travels.append(
                {
                    "line": lineno,
                    "layer": layer_index,
                    "z": layer_z,
                    "x0": x,
                    "y0": y,
                    "x1": nx,
                    "y1": ny,
                    "feed": axes.get("F", feed_modal),
                    "feature": feature,
                }
            )
        x, y, z = nx, ny, nz

    def _gap_is_comments(a_line: int, b_line: int) -> bool:
        for raw in lines[a_line : b_line - 1]:
            stripped = raw.strip()
            if stripped and not stripped.startswith(";"):
                return False
        return True

    chains = []
    current = []
    for rec in travels:
        if current:
            prev = current[-1]
            connected = (
                abs(prev["x1"] - rec["x0"]) <= 1e-3
                and abs(prev["y1"] - rec["y0"]) <= 1e-3
                and abs(prev["z"] - rec["z"]) <= 1e-3
                and rec["line"] > prev["line"]
                and _gap_is_comments(prev["line"], rec["line"])
            )
            if not connected:
                chains.append(current)
                current = []
        current.append(rec)
    if current:
        chains.append(current)

    # Position-link above can join travels that have an extrusion between
    # them only if the extrusion did not move. Split on line gaps that are
    # not pure comment/width lines by requiring successive travels to be
    # adjacent in the travel list AND the original file had no extruding
    # move between their line numbers. The parser only recorded travels, so
    # two travels with an extrusion between them are not position-connected
    # unless the extrusion was zero length. The position test is sufficient.
    regions = {}
    replace = {}
    unresolved = []
    routed = 0
    kept_straight = 0
    for chain in chains:
        z_key = round(chain[0]["z"], 3)
        if z_key not in regions:
            loops = slice_belt_loops(triangles, z_key, xmz_max)
            regions[z_key] = make_region(loops, width, physical=PHYSICAL)
        region = regions[z_key]
        start = plane_from_machine(chain[0]["x0"], chain[0]["y0"])
        end = plane_from_machine(chain[-1]["x1"], chain[-1]["y1"])
        path = region.route(start, end)
        if not path or len(path) < 2:
            unresolved.append(
                {
                    "layer": chain[0]["layer"],
                    "layer_z": z_key,
                    "line": chain[0]["line"],
                    "end_line": chain[-1]["line"],
                    "x0": chain[0]["x0"],
                    "y0": chain[0]["y0"],
                    "x1": chain[-1]["x1"],
                    "y1": chain[-1]["y1"],
                    "moves": len(chain),
                }
            )
            continue
        if len(chain) == 1 and len(path) == 2:
            kept_straight += 1
            continue
        machine = _machine_path(path, (chain[-1]["x1"], chain[-1]["y1"]))
        if not machine:
            unresolved.append(
                {
                    "layer": chain[0]["layer"],
                    "layer_z": z_key,
                    "line": chain[0]["line"],
                    "end_line": chain[-1]["line"],
                    "x0": chain[0]["x0"],
                    "y0": chain[0]["y0"],
                    "x1": chain[-1]["x1"],
                    "y1": chain[-1]["y1"],
                    "moves": len(chain),
                }
            )
            continue
        feed = chain[0]["feed"]
        replace[chain[0]["line"]] = [_fmt(px, py, feed) for px, py in machine]
        for rec in chain[1:]:
            replace[rec["line"]] = []
        routed += 1

    out = []
    inserted = False
    for lineno, raw in enumerate(lines, 1):
        if not inserted:
            out.extend(HEADER)
            inserted = True
        if lineno in replace:
            out.extend(replace[lineno])
        else:
            out.append(raw)
    new_text = "\n".join(out) + ("\n" if text.endswith("\n") else "")
    report = {
        "wall_width_mm": width,
        "offset_mm": 1.5 * width,
        "chains": len(chains),
        "routed": routed,
        "kept_straight": kept_straight,
        "unresolved": unresolved,
        "layers": len(regions),
    }
    return new_text, report
