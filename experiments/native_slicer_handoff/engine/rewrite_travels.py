"""Replace non-extruding XY travels using the STL inset router.

Extrusion, temperatures, speeds, layer height, the belt-advance retract,
bare Z, unretract, and the underside seam move are copied unchanged.
No travel retract and no Z hop is inserted.
"""

from __future__ import annotations

import re
from math import dist

import numpy as np

from shapely.geometry import LineString, Point, Polygon
from shapely.ops import nearest_points

from inset import InsetRouter
from interior_route import machine_from_plane, slice_belt_loops

_AXIS = re.compile(r"([XYZEF])(-?(?:\d+\.?\d*|\.\d+))")
_WIDTH = re.compile(r";WIDTH:(-?\d+\.?\d*)")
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


class UnreachableTravels(ValueError):
    def __init__(self, report):
        self.report = report
        unresolved = report["unresolved"]
        first = unresolved[0]
        super().__init__(
            f"{len(unresolved)} unreachable travel chains; first at layer "
            f"{first['layer']} source line {first['line']}. No G-code generated."
        )


def rewrite_text(text: str, triangles: np.ndarray, width: float | None = None):
    """Return corrected G-code, unresolved travels, and a small count report."""
    if width is None:
        width = wall_width(text)
    levels = triangles[:, :, 0] - triangles[:, :, 2]
    plane_min, plane_max = levels.min(axis=1), levels.max(axis=1)
    xmz_max = float(plane_max.max())
    lines = text.splitlines()
    x = y = z = None
    feed_modal = 12000.0
    layer_z = None
    layer_index = 0
    feature = ""
    between = False
    travels = []
    seams = {}
    extrusions = {}
    last_motion = None
    relative_e = False
    absolute_xy = True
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
        if cmd in ("M82", "M83"):
            relative_e = cmd == "M83"
        if cmd in ("G90", "G91"):
            absolute_xy = cmd == "G90"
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
        if (
            kind == "travel"
            and not seam
            and x is not None
            and y is not None
            and layer_z is not None
        ):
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
        if kind == "z" and layer_z is not None and x is not None:
            seams[layer_index] = (x, y)
        if seam:
            seams[layer_index] = (nx, ny)
        if kind == "extrude" and x is not None:
            extrusions[lineno] = (
                (x, y),
                (nx, ny),
                e,
                feature,
                relative_e and absolute_xy,
            )
            if travels and last_motion == travels[-1]["line"]:
                travels[-1]["next_extrusion"] = lineno
        if travels and lineno == travels[-1]["line"]:
            travels[-1]["prev_extrusion"] = last_motion
        if has_xy or has_z:
            last_motion = lineno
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
    repairs = {}
    for chain in chains:
        z_key = round(chain[0]["z"], 3)
        if z_key not in regions:
            level = xmz_max - 0.55 - (z_key - 0.651)
            active = triangles[(plane_min <= level) & (plane_max >= level)]
            loops = slice_belt_loops(active, z_key, xmz_max)
            if len(loops) != 1:
                raise ValueError(
                    f"Z={z_key}: expected one closed insole section, found {len(loops)}"
                )
            polygon = Polygon([machine_from_plane(*p) for p in loops[0]])
            regions[z_key] = InsetRouter(polygon, width)
        region = regions[z_key]
        start = (chain[0]["x0"], chain[0]["y0"])
        end = (chain[-1]["x1"], chain[-1]["y1"])
        original_end = end
        ends = [start, end]
        for side, (rec, adjacent, vertex) in enumerate(
            ((chain[0], "prev_extrusion", 1), (chain[-1], "next_extrusion", 0))
        ):
            point = Point(ends[side])
            if region.polygon.covers(point):
                continue
            line = rec.get(adjacent)
            if line not in extrusions:
                continue
            a, b, e, feature, relative = extrusions[line]
            if feature != "Gap infill" or not relative:
                continue
            target = region.polygon.buffer(-0.251)
            if target.is_empty:
                continue
            if all(not region.polygon.covers(Point(v)) for v in (a, b)):
                # Translate an isolated bead as a unit. Both outside endpoints
                # can project to the same corner and collapse the extrusion.
                middle = LineString([a, b]).centroid
                safe = region.polygon.buffer(-(0.251 + dist(a, b) / 2))
                if safe.is_empty:
                    continue
                q = nearest_points(middle, safe)[1]
                ends[side] = (
                    round(point.x + q.x - middle.x, 3),
                    round(point.y + q.y - middle.y, 3),
                )
            else:
                q = nearest_points(point, target)[1]
                ends[side] = (round(q.x, 3), round(q.y, 3))
            repairs.setdefault(line, [a, b])[vertex] = ends[side]
        start, end = ends
        path = region.route(start, end, seam=seams.get(chain[0]["layer"]))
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
        if len(chain) == 1 and len(path) == 2 and end == original_end:
            kept_straight += 1
            continue
        machine = path[1:]
        feed = chain[0]["feed"]
        replace[chain[0]["line"]] = [_fmt(px, py, feed) for px, py in machine]
        for rec in chain[1:]:
            replace[rec["line"]] = []
        routed += 1

    repaired_lines = []
    for line, (a, b) in repairs.items():
        old_a, old_b, e, _, _ = extrusions[line]
        if dist(a, b) < 0.001 or dist(old_a, old_b) < 0.001:
            raise ValueError(
                f"endpoint repair collapsed extrusion at source line {line}"
            )
        axes = _axes(lines[line - 1].split(";", 1)[0])
        if not {"X", "Y", "E"} <= axes.keys():
            raise ValueError(
                f"endpoint repair requires explicit XY and E at source line {line}"
            )
        new_e = e * dist(a, b) / dist(old_a, old_b)
        words = {"X": f"X{b[0]:.3f}", "Y": f"Y{b[1]:.3f}", "E": f"E{new_e:.5f}"}
        cmd, sep, comment = lines[line - 1].partition(";")
        replace[line] = [
            _AXIS.sub(lambda m: words.get(m[1], m[0]), cmd) + sep + comment
        ]
        repaired_lines.append({"line": line, "before": [old_a, old_b], "after": [a, b]})
    report = {
        "repaired_gap_extrusions": repaired_lines,
        "wall_width_mm": width,
        "offset_mm": 1.5 * width,
        "chains": len(chains),
        "routed": routed,
        "kept_straight": kept_straight,
        "unresolved": unresolved,
        "layers": len(regions),
    }
    if unresolved:
        raise UnreachableTravels(report)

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
    return new_text, report
