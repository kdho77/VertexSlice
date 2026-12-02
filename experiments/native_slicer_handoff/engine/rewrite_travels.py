"""Replace non-extruding XY travels using the STL inset router.

Two authorized gap beads are the only extrusion edits. Every other
extrusion, temperature, speed, layer height, belt-advance retract,
bare Z, unretract, and underside seam move is copied unchanged.
No travel retract and no Z hop is inserted.
"""

from __future__ import annotations

import re
from math import hypot

import numpy as np

from shapely.geometry import LineString, Point, Polygon

from inset import InsetRouter
from interior_route import machine_from_plane, slice_belt_loops

_AXIS = re.compile(r"([XYZEF])(-?(?:\d+\.?\d*|\.\d+))")
_WIDTH = re.compile(r";WIDTH:(-?\d+\.?\d*)")


def _header(beads) -> tuple:
    names = []
    for bead in beads:
        names.append(
            f"line {bead['line']} ({bead['actual_start'][0]:.3f},{bead['actual_start'][1]:.3f})"
            f"-({bead['actual_end'][0]:.3f},{bead['actual_end'][1]:.3f})"
        )
    return (
        "; EXPERIMENTAL interior-travel correction. Not approved for production or print.",
        "; Not a print authorization.",
        "; Authorized gap-bead corrections only: " + "; ".join(names) + ".",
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


def _section_polygon(triangles, plane_min, plane_max, xmz_max, z):
    level = xmz_max - 0.55 - (z - 0.651)
    active = triangles[(plane_min <= level) & (plane_max >= level)]
    loops = slice_belt_loops(active, z, xmz_max)
    if len(loops) != 1:
        raise ValueError(f"Z={z}: expected one closed insole section, found {len(loops)}")
    return Polygon([machine_from_plane(*p) for p in loops[0]])


def _inward_grid(origin, proposed, limit=0.05):
    """0.001 mm points on the inward ray, nearest first.

    The 0.0001 mm probe only chooses which rounded point to test.
    Acceptance is polygon.covers with no added buffer.
    """
    dx, dy = proposed[0] - origin[0], proposed[1] - origin[1]
    norm = hypot(dx, dy)
    if norm < 1e-12:
        raise ValueError("authorized endpoint did not move inward")
    ux, uy = dx / norm, dy / norm
    found = {}
    steps = int(round(limit / 0.0001))
    for i in range(steps + 1):
        extra = i * 0.0001
        point = (round(proposed[0] + ux * extra, 3), round(proposed[1] + uy * extra, 3))
        found.setdefault(point, extra)
    return [(extra, point) for point, extra in found.items()]


def _seat_end(polygon, origin, proposed, other):
    """Smallest extra inward step whose rounded point keeps the whole bead covered."""
    for extra, point in _inward_grid(origin, proposed):
        if polygon.covers(Point(point)) and polygon.covers(LineString([other, point])):
            return extra, point
    raise ValueError(f"bead end {proposed} cannot be seated inside the section")


def _seat_pair(polygon, start_origin, start_proposed, end_origin, end_proposed):
    starts = _inward_grid(start_origin, start_proposed)
    ends = _inward_grid(end_origin, end_proposed)
    best = None
    for extra_s, start in starts:
        if not polygon.covers(Point(start)):
            continue
        for extra_e, end in ends:
            if not polygon.covers(Point(end)):
                continue
            if not polygon.covers(LineString([start, end])):
                continue
            key = (extra_s + extra_e, max(extra_s, extra_e), extra_s, extra_e, start, end)
            if best is None or key < best:
                best = key
    if best is None:
        raise ValueError("gap bead cannot be seated inside the section")
    return best[2], best[4], best[3], best[5]


def _scaled_e(original: str, old_length: float, new_length: float) -> str:
    decimals = len(original.split(".")[1]) if "." in original else 0
    return f"{float(original) * new_length / old_length:.{decimals}f}"


def _apply_authorized_beads(lines, triangles, plane_min, plane_max, xmz_max, *, strict: bool = True):
    """Move only the two authorized gap beads. Returns the record of each."""
    if not strict:
        return []
    layer = _section_polygon(triangles, plane_min, plane_max, xmz_max, 0.651)
    top = _section_polygon(triangles, plane_min, plane_max, xmz_max, 225.737)
    extra_s, start, extra_e, end = _seat_pair(
        layer,
        (124.726, 1.615),
        (124.994, 1.943),
        (125.046, 1.580),
        (125.175, 1.859),
    )
    fixed = (144.142, 18.168)
    extra_c, end_c = _seat_end(top, (144.462, 18.224), (144.456, 18.243), fixed)
    jobs = (
        {
            "line": 46,
            "travel_line": 43,
            "original_line": "G1 X125.046 Y1.580 E0.01322 F600",
            "travel_original": "G1 X124.726 Y1.615 F12000",
            "origin_start": (124.726, 1.615),
            "origin_end": (125.046, 1.580),
            "proposed_start": (124.994, 1.943),
            "proposed_end": (125.175, 1.859),
            "actual_start": start,
            "actual_end": end,
            "extra_start_mm": extra_s,
            "extra_end_mm": extra_e,
            "original_e": "0.01322",
            "feed": 600,
        },
        {
            "line": 520277,
            "travel_line": None,
            "original_line": "G1 X144.462 Y18.224 E0.01778 F3600",
            "travel_original": None,
            "origin_start": fixed,
            "origin_end": (144.462, 18.224),
            "proposed_start": fixed,
            "proposed_end": (144.456, 18.243),
            "actual_start": fixed,
            "actual_end": end_c,
            "extra_start_mm": 0.0,
            "extra_end_mm": extra_c,
            "original_e": "0.01778",
            "feed": 3600,
        },
    )
    seated = []
    for job in jobs:
        lineno = job["line"]
        if lineno < 1 or lineno > len(lines) or lines[lineno - 1] != job["original_line"]:
            if not strict:
                continue
            raise ValueError(f"printed line {lineno} is not the authorized gap bead")
        old_length = hypot(
            job["origin_end"][0] - job["origin_start"][0],
            job["origin_end"][1] - job["origin_start"][1],
        )
        new_length = hypot(
            job["actual_end"][0] - job["actual_start"][0],
            job["actual_end"][1] - job["actual_start"][1],
        )
        e_text = _scaled_e(job["original_e"], old_length, new_length)
        lines[lineno - 1] = (
            f"G1 X{job['actual_end'][0]:.3f} Y{job['actual_end'][1]:.3f} "
            f"E{e_text} F{job['feed']}"
        )
        if job["travel_line"] is not None:
            travel_at = job["travel_line"]
            if lines[travel_at - 1] != job["travel_original"]:
                raise ValueError(f"printed line {travel_at} is not the travel into the gap bead")
            lines[travel_at - 1] = (
                f"G1 X{job['actual_start'][0]:.3f} Y{job['actual_start'][1]:.3f} F12000"
            )
        job["original_length_mm"] = old_length
        job["new_length_mm"] = new_length
        job["new_e"] = e_text
        seated.append(job)
    return seated


def rewrite_text(
    text: str,
    triangles: np.ndarray,
    width: float | None = None,
    *,
    strict_gap_beads: bool = True,
    strict_sections: bool | None = None,
    allow_unresolved: bool = False,
):
    """Return corrected G-code, unresolved travels, and a small count report."""
    if width is None:
        width = wall_width(text)
    levels = triangles[:, :, 0] - triangles[:, :, 2]
    plane_min, plane_max = levels.min(axis=1), levels.max(axis=1)
    xmz_max = float(plane_max.max())
    lines = text.splitlines()
    if strict_sections is None:
        strict_sections = strict_gap_beads
    beads = _apply_authorized_beads(lines, triangles, plane_min, plane_max, xmz_max, strict=strict_gap_beads)
    x = y = z = None
    feed_modal = 12000.0
    layer_z = None
    layer_index = 0
    feature = ""
    between = False
    travels = []
    seams = {}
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
            level = xmz_max - 0.55 - (z_key - 0.651)
            active = triangles[(plane_min <= level) & (plane_max >= level)]
            loops = slice_belt_loops(active, z_key, xmz_max)
            if len(loops) != 1:
                if not strict_sections and loops:
                    loops = [max(loops, key=lambda loop: Polygon(loop).length)]
                elif not strict_sections and not loops:
                    for rec in chain:
                        unresolved.append(
                            {
                                "layer": rec["layer"],
                                "layer_z": z_key,
                                "x0": rec["x0"],
                                "y0": rec["y0"],
                                "x1": rec["x1"],
                                "y1": rec["y1"],
                                "why": "no STL section for this Z",
                            }
                        )
                    continue
                else:
                    raise ValueError(
                        f"Z={z_key}: expected one closed insole section, found {len(loops)}"
                    )
            polygon = Polygon([machine_from_plane(*p) for p in loops[0]])
            regions[z_key] = InsetRouter(polygon, width)
        region = regions[z_key]
        start = (chain[0]["x0"], chain[0]["y0"])
        end = (chain[-1]["x1"], chain[-1]["y1"])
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
                    "why": region.last_fail or "no_route",
                }
            )
            continue
        if len(chain) == 1 and len(path) == 2:
            kept_straight += 1
            continue
        machine = path[1:]
        feed = chain[0]["feed"]
        replace[chain[0]["line"]] = [_fmt(px, py, feed) for px, py in machine]
        for rec in chain[1:]:
            replace[rec["line"]] = []
        routed += 1

    report = {
        "wall_width_mm": width,
        "routing": "adaptive_clearance",
        "chains": len(chains),
        "routed": routed,
        "kept_straight": kept_straight,
        "unresolved": unresolved,
        "layers": len(regions),
        "beads": [
            {
                "line": bead["line"],
                "proposed_start": bead["proposed_start"],
                "proposed_end": bead["proposed_end"],
                "actual_start": bead["actual_start"],
                "actual_end": bead["actual_end"],
                "extra_start_mm": bead["extra_start_mm"],
                "extra_end_mm": bead["extra_end_mm"],
                "original_length_mm": bead["original_length_mm"],
                "new_length_mm": bead["new_length_mm"],
                "original_e": bead["original_e"],
                "new_e": bead["new_e"],
                "feed": bead["feed"],
            }
            for bead in beads
        ],
    }
    if unresolved and not allow_unresolved:
        raise UnreachableTravels(report)
    if unresolved and allow_unresolved:
        report["allowed_unresolved"] = len(unresolved)

    out = []
    inserted = False
    for lineno, raw in enumerate(lines, 1):
        if not inserted:
            out.extend(_header(beads))
            inserted = True
        if lineno in replace:
            out.extend(replace[lineno])
        else:
            out.append(raw)
    new_text = "\n".join(out) + ("\n" if text.endswith("\n") else "")
    return new_text, report
