"""Measure sparse-infill density inside modifier volumes from finished G-code.

Belt G-code is machine space. With the locked transform, a point maps back to the
placed model frame (the frame ``prepare_belt_3mf`` writes) as::

    model X = gcode X
    model Z = (gcode Y - y_mach_offset) / √2
    model Y = gcode Z - model Z

``y_mach_offset`` is the locked chain value: -1.146 ApexCore, -1.151 ApexLight.
Hardness follows how much sparse infill is deposited, not the gap between
neighboring gyroid lines. A thin slab can make that gap read about half or
double the requested density while the extruded length is unchanged. Each
layer's deposited amount is extruded path length divided by that layer's
footprint area. The region's density is the global density times the median
ratio of that rate inside the modifier to the rate outside it on the same
layer. A region is verified only when that estimate lands on the requested
preset.
"""
from __future__ import annotations

import math
import statistics
import tempfile
from pathlib import Path

_SQRT2 = math.sqrt(2.0)
# Locked in slice_apexcore_g2b.CORE_Y_OFFSET and apex_light VS_FORCE_OFFSET.
CORE_Y_MACH_OFFSET_MM = -1.146
LIGHT_Y_MACH_OFFSET_MM = -1.151
_MATCH_ABS_PCT = 3.5
_MIN_INSIDE = 8


def y_mach_offset_mm(material: str | None, fallback: float | None = None) -> float:
    if material == "apex_core":
        return CORE_Y_MACH_OFFSET_MM
    if material == "apex_light":
        return LIGHT_Y_MACH_OFFSET_MM
    if fallback is not None:
        return float(fallback)
    return 0.0


def model_to_gcode(mx: float, my: float, mz: float, y_off: float) -> tuple[float, float, float]:
    """Inverse of the belt map, for tests that build G-code in model space."""
    return mx, mz * _SQRT2 + y_off, my + mz


def gcode_to_model(gx: float, gy: float, gz: float, y_off: float) -> tuple[float, float, float]:
    mz = (gy - y_off) / _SQRT2
    return gx, gz - mz, mz


def parse_sparse_segments(gcode: str, y_off: float) -> list[dict]:
    """Sparse-infill extrusions in the placed model frame."""
    feature = ""
    x = y = z = e_abs = None
    absolute_xyz = True
    absolute_e = False
    segments: list[dict] = []
    for raw in gcode.splitlines():
        if raw.startswith(";TYPE:"):
            feature = raw.split(":", 1)[1].strip()
            continue
        line = raw.split(";", 1)[0].strip()
        if not line:
            continue
        head = line.split()[0]
        if head == "G90":
            absolute_xyz = True
            continue
        if head == "G91":
            absolute_xyz = False
            continue
        if head == "M82":
            absolute_e = True
            continue
        if head == "M83":
            absolute_e = False
            continue
        if head not in ("G0", "G1", "G2", "G3"):
            continue
        words: dict[str, float] = {}
        for part in line.split()[1:]:
            if len(part) > 1 and part[0] in "XYZEF":
                try:
                    words[part[0]] = float(part[1:])
                except ValueError:
                    pass
        px, py = x, y
        if absolute_xyz:
            x = words.get("X", x)
            y = words.get("Y", y)
            z = words.get("Z", z)
        else:
            if "X" in words and x is not None:
                x += words["X"]
            if "Y" in words and y is not None:
                y += words["Y"]
            if "Z" in words and z is not None:
                z += words["Z"]
        extruded = None
        if "E" in words:
            if absolute_e:
                if e_abs is None:
                    e_abs = words["E"]
                else:
                    extruded = words["E"] - e_abs
                    e_abs = words["E"]
            else:
                extruded = words["E"]
        if (
            feature != "Sparse infill"
            or extruded is None
            or extruded <= 1e-6
            or None in (px, py, x, y, z)
        ):
            continue
        mx0, my0, mz0 = gcode_to_model(px, py, z, y_off)
        mx1, my1, mz1 = gcode_to_model(x, y, z, y_off)
        length = math.hypot(mx1 - mx0, mz1 - mz0)
        if length <= 0.15:
            continue
        segments.append(
            {
                "mx0": mx0,
                "my0": my0,
                "mz0": mz0,
                "mx1": mx1,
                "my1": my1,
                "mz1": mz1,
                "mx": (mx0 + mx1) / 2,
                "my": (my0 + my1) / 2,
                "mz": (mz0 + mz1) / 2,
                "gz": z,
                "length": length,
                "e": extruded,
            }
        )
    return segments


def _inside(pt: tuple[float, float, float], box: dict, inset: float) -> bool:
    x, y, z = pt
    return (
        box["xmin"] + inset <= x <= box["xmax"] - inset
        and box["ymin"] + inset <= y <= box["ymax"] - inset
        and box["zmin"] + inset <= z <= box["zmax"] - inset
    )


def _box_volume(box: dict) -> float:
    return max(0.0, box["xmax"] - box["xmin"]) * max(0.0, box["ymax"] - box["ymin"]) * max(0.0, box["zmax"] - box["zmin"])


def _intersection_volume(a: dict, b: dict) -> float:
    dx = min(a["xmax"], b["xmax"]) - max(a["xmin"], b["xmin"])
    dy = min(a["ymax"], b["ymax"]) - max(a["ymin"], b["ymin"])
    dz = min(a["zmax"], b["zmax"]) - max(a["zmin"], b["zmin"])
    if dx <= 0 or dy <= 0 or dz <= 0:
        return 0.0
    return dx * dy * dz


def _pitch(values: list[float]) -> float:
    """Median gap between distinct coordinates, ignoring sub-nozzle jitter."""
    uniq = sorted(set(round(value, 2) for value in values))
    gaps = [b - a for a, b in zip(uniq, uniq[1:]) if b - a > 0.2]
    if not gaps:
        return 0.0
    return float(statistics.median(gaps))


def _cloud_area(segments: list[dict]) -> float:
    """Footprint of one layer's sparse infill in the model XZ plane.

    A row of N lines spaced S apart spans (N-1)*S from first center to last.
    The cells those lines deposit into span N*S, so a repeat axis grows by one
    pitch. An axis the lines already travel along spans its own cell and is
    left alone. Gyroid lines travel on both axes, so a filled pad keeps the
    box of its own path.
    """
    if not segments:
        return 0.0
    xs = [seg["mx"] for seg in segments]
    zs = [v for seg in segments for v in (seg["mz0"], seg["mz1"])]
    span_x = max(xs) - min(xs)
    span_z = max(zs) - min(zs)
    travel_x = statistics.median(abs(seg["mx1"] - seg["mx0"]) for seg in segments)
    travel_z = statistics.median(abs(seg["mz1"] - seg["mz0"]) for seg in segments)
    if span_x > 0.2 and travel_x < 0.3 * span_x:
        span_x += _pitch(xs)
    if span_z > 0.2 and travel_z < 0.3 * span_z:
        span_z += _pitch(seg["mz"] for seg in segments)
    return max(0.0, span_x) * max(0.0, span_z)


def _polylines(segments: list[dict]) -> list[list[dict]]:
    lines: list[list[dict]] = []
    current: list[dict] = []
    for seg in segments:
        if current:
            prev = current[-1]
            if math.hypot(seg["mx0"] - prev["mx1"], seg["mz0"] - prev["mz1"]) > 0.05:
                lines.append(current)
                current = []
        current.append(seg)
    if current:
        lines.append(current)
    return lines


def _layer_spacings(segments: list[dict]) -> list[float]:
    by_layer: dict[float, list[dict]] = {}
    for seg in segments:
        by_layer.setdefault(round(seg["gz"], 2), []).append(seg)
    samples: list[float] = []
    for layer in by_layer.values():
        clouds = []
        for line in _polylines(layer):
            if sum(seg["length"] for seg in line) < 0.8:
                continue
            pts = [(seg["mx"], seg["mz"]) for seg in line]
            step = max(1, len(pts) // 6)
            clouds.append(pts[::step])
        if len(clouds) < 2:
            continue
        for i, cloud in enumerate(clouds):
            for x, z in cloud:
                best = None
                for j, other in enumerate(clouds):
                    if i == j:
                        continue
                    for ox, oz in other:
                        dist = math.hypot(x - ox, z - oz)
                        if dist < 0.45:
                            continue
                        if best is None or dist < best:
                            best = dist
                if best is not None and best < 20:
                    samples.append(best)
    return samples


def _median(values: list[float]) -> float | None:
    if not values:
        return None
    return float(statistics.median(values))


def _layer_rates(segments: list[dict]) -> dict[float, float]:
    """Extruded path length per unit footprint area, one value per belt layer.

    The footprint is that layer's own point cloud in the model XZ plane, so a
    thin pad is not divided by the whole insole's box and a tall foot is not
    divided by the pad's.
    """
    by_layer: dict[float, list[dict]] = {}
    for seg in segments:
        by_layer.setdefault(round(seg["gz"], 2), []).append(seg)
    rates: dict[float, float] = {}
    for key, layer in by_layer.items():
        length = sum(seg["length"] for seg in layer)
        area = _cloud_area(layer)
        if length > 0.5 and area > 1.0:
            rates[key] = length / area
    return rates


def _axis_inset(lo: float, hi: float, inset: float) -> float:
    """Inset one axis, but never eat a thin pad down to a sliver.

    A 4 mm slab with 1.5 mm off each side has almost no interior left, and the
    gyroid lines that happen to sit in the remainder jump around as the period
    changes. Each side gives up at most 15% of that axis.
    """
    span = hi - lo
    if span <= 0:
        return 0.0
    return min(inset, span * 0.15)


def _shrunk_box(box: dict, inset: float) -> dict | None:
    if inset <= 0:
        return box
    ix = _axis_inset(box["xmin"], box["xmax"], inset)
    iy = _axis_inset(box["ymin"], box["ymax"], inset)
    iz = _axis_inset(box["zmin"], box["zmax"], inset)
    shrunk = {
        "xmin": box["xmin"] + ix,
        "xmax": box["xmax"] - ix,
        "ymin": box["ymin"] + iy,
        "ymax": box["ymax"] - iy,
        "zmin": box["zmin"] + iz,
        "zmax": box["zmax"] - iz,
    }
    if shrunk["xmin"] >= shrunk["xmax"] or shrunk["ymin"] >= shrunk["ymax"] or shrunk["zmin"] >= shrunk["zmax"]:
        return None
    return shrunk


def _section_area(box: dict, gz: float, inset: float) -> float:
    """Area of the modifier's belt-plane cross-section, in the model XZ plane.

    A belt layer is the plane model Y + model Z = ``gz``. The box cuts that
    plane in a rectangle.
    """
    box = _shrunk_box(box, inset)
    if box is None:
        return 0.0
    z_lo = max(box["zmin"], gz - box["ymax"])
    z_hi = min(box["zmax"], gz - box["ymin"])
    if z_hi <= z_lo:
        return 0.0
    return (box["xmax"] - box["xmin"]) * (z_hi - z_lo)


def _clip_segment(seg: dict, box: dict, inset: float) -> dict | None:
    """The part of ``seg`` that lies inside ``box``. Length is the clipped path."""
    box = _shrunk_box(box, inset)
    if box is None:
        return None
    t0, t1 = 0.0, 1.0
    for axis, lo, hi in (
        ("x", box["xmin"], box["xmax"]),
        ("y", box["ymin"], box["ymax"]),
        ("z", box["zmin"], box["zmax"]),
    ):
        a = seg[f"m{axis}0"]
        b = seg[f"m{axis}1"]
        delta = b - a
        if abs(delta) < 1e-15:
            if a < lo or a > hi:
                return None
            continue
        ta = (lo - a) / delta
        tb = (hi - a) / delta
        if ta > tb:
            ta, tb = tb, ta
        t0 = max(t0, ta)
        t1 = min(t1, tb)
        if t0 > t1:
            return None
    if t1 - t0 < 1e-6:
        return None

    def _at(key: str, t: float) -> float:
        return seg[f"{key}0"] + t * (seg[f"{key}1"] - seg[f"{key}0"])

    mx0, my0, mz0 = _at("mx", t0), _at("my", t0), _at("mz", t0)
    mx1, my1, mz1 = _at("mx", t1), _at("my", t1), _at("mz", t1)
    length = math.hypot(mx1 - mx0, mz1 - mz0)
    if length <= 0.05:
        return None
    return {
        **seg,
        "mx0": mx0,
        "my0": my0,
        "mz0": mz0,
        "mx1": mx1,
        "my1": my1,
        "mz1": mz1,
        "mx": (mx0 + mx1) / 2,
        "my": (my0 + my1) / 2,
        "mz": (mz0 + mz1) / 2,
        "length": length,
    }


def _inside_rates(segments: list[dict], box: dict, inset: float) -> tuple[dict[float, float], list[dict]]:
    """Length per area inside the modifier.

    When the infill spans the modifier's cross-section, the area is that
    cross-section: a sparser gyroid must not shrink the footprint and look
    denser. When the lines only occupy a band inside a taller box, the area
    is the band they actually cover.
    """
    clipped = [piece for seg in segments if (piece := _clip_segment(seg, box, inset)) is not None]
    by_layer: dict[float, list[dict]] = {}
    for seg in clipped:
        by_layer.setdefault(round(seg["gz"], 2), []).append(seg)
    rates: dict[float, float] = {}
    for gz, layer in by_layer.items():
        length = sum(seg["length"] for seg in layer)
        cloud = _cloud_area(layer)
        geo = _section_area(box, gz, inset)
        if geo > 1.0 and cloud > 0.55 * geo:
            area = geo
        else:
            area = cloud
        if length > 0.5 and area > 1.0:
            rates[gz] = length / area
    return rates, clipped


def _deposit_ratio(inside: list[dict], base: list[dict], box: dict, inset: float) -> tuple[float | None, int, list[dict]]:
    """Median of (inside rate / outside rate) on layers that have both.

    Outside infill on the same layer is the global-density baseline. The
    inside rate is extruded length per unit of the modifier footprint.
    """
    inside_rates, clipped = _inside_rates(inside, box, inset)
    base_rates = _layer_rates(base)
    ratios: list[float] = []
    for key, rate_in in inside_rates.items():
        rate_out = base_rates.get(key)
        if rate_out is None or rate_out <= 0:
            continue
        ratios.append(rate_in / rate_out)
    if len(ratios) >= 3:
        return float(statistics.median(ratios)), len(ratios), clipped
    if inside_rates and base_rates:
        return (
            float(statistics.median(inside_rates.values()) / statistics.median(base_rates.values())),
            len(inside_rates),
            clipped,
        )
    return None, 0, clipped


def analyze_regions(
    gcode: str,
    *,
    regions: list[dict],
    part_bounds: dict,
    global_density_pct: float,
    y_off: float,
) -> dict:
    """Compare each modifier's sparse infill with the surrounding base."""
    segments = parse_sparse_segments(gcode, y_off)
    inset = 1.5
    base_box = part_bounds
    base_segments = []
    for seg in segments:
        pt = (seg["mx"], seg["my"], seg["mz"])
        if not _inside(pt, base_box, 2.0):
            continue
        if any(_inside(pt, region, -1.0) for region in regions):
            continue
        base_segments.append(seg)
    base_spacing = _median(_layer_spacings(base_segments))
    base_length = sum(seg["length"] for seg in base_segments)
    reports = []
    for region in regions:
        used_inset = inset
        inside = [seg for seg in segments if _clip_segment(seg, region, inset) is not None]
        if len(inside) < _MIN_INSIDE:
            used_inset = 0.0
            inside = [seg for seg in segments if _clip_segment(seg, region, 0.0) is not None]
        spacing_samples = _layer_spacings(inside)
        spacing = _median(spacing_samples)
        ratio, _layers_used, clipped = _deposit_ratio(inside, base_segments, region, used_inset)
        length = sum(seg["length"] for seg in clipped)
        measured = None if ratio is None else global_density_pct * ratio
        method = "deposit" if measured is not None else "none"
        inside = clipped or inside
        overlap = _intersection_volume(region, part_bounds)
        volume = _box_volume(region)
        layers = sorted({round(seg["gz"], 2) for seg in inside})
        z_vals = [v for seg in inside for v in (seg["mz0"], seg["mz1"])]
        verified, reason = _verdict(
            measured,
            float(region["density"]),
            global_density_pct,
            len(inside),
        )
        reports.append(
            {
                "id": region.get("id"),
                "requested_pct": region["density"],
                "measured_pct": None if measured is None else round(measured, 2),
                "method": method,
                "spacing_mm": None if spacing is None else round(spacing, 3),
                "base_spacing_mm": None if base_spacing is None else round(base_spacing, 3),
                "length_mm": round(length, 2),
                "base_length_mm": round(base_length, 2),
                "length_pct": None if measured is None else round(measured, 2),
                "overlap_mm3": round(overlap, 1),
                "overlap_fraction": round(overlap / volume, 3) if volume else 0.0,
                "layers": len(layers),
                "z_min_mm": None if not z_vals else round(min(z_vals), 2),
                "z_max_mm": None if not z_vals else round(max(z_vals), 2),
                "segments": len(inside),
                "verified": verified,
                "reason": reason,
            }
        )
    verified_n = sum(1 for item in reports if item["verified"])
    return {
        "prepared": len(regions),
        "verified": verified_n,
        "global_density_pct": global_density_pct,
        "base_segments": len(base_segments),
        "regions": reports,
    }


def _verdict(measured: float | None, requested: float, global_pct: float, inside_count: int) -> tuple[bool, str]:
    if inside_count < _MIN_INSIDE:
        return False, f"only {inside_count} sparse-infill segments inside the region"
    if measured is None:
        return False, "no base sparse infill to compare against"
    tol = max(_MATCH_ABS_PCT, 0.15 * requested)
    err = abs(measured - requested)
    gap = abs(requested - global_pct)
    if err > tol:
        return False, f"measured {measured:.1f}% vs requested {requested:.0f}% (limit {tol:.1f} points)"
    if gap >= 2 and abs(measured - global_pct) < 0.45 * gap:
        return False, f"measured {measured:.1f}% stayed near the global {global_pct:.0f}% instead of {requested:.0f}%"
    return True, "measured density matches the requested preset"


def format_region_failure(report: dict) -> str:
    lines = [
        f"{report['verified']} of {report['prepared']} modifier regions changed the sparse infill to the requested preset.",
    ]
    for region in report["regions"]:
        if region["verified"]:
            continue
        depth = ""
        if region["z_min_mm"] is not None:
            depth = f", model Z {region['z_min_mm']}–{region['z_max_mm']} mm across {region['layers']} layers"
        lines.append(
            f"region {region['id']}: requested {region['requested_pct']}% "
            f"measured {region['measured_pct']}% ({region['reason']}); "
            f"overlap {region['overlap_fraction']:.0%} of the modifier box{depth}"
        )
    lines.append("Refusing to return G-code that does not show those modifiers.")
    return " ".join(lines)


def verify_sliced_regions(
    model_path: Path,
    gcode: str,
    *,
    material: str | None,
    global_density_pct: float,
    print_direction: str = "toe_first",
    belt_insole_place: bool = True,
    y_offset_fallback: float | None = None,
) -> dict:
    """Place the 3MF the same way the slice did, then measure each modifier."""
    from server.threemf_modifiers import prepare_belt_3mf

    direction = "toe_first" if material == "apex_core" else print_direction
    with tempfile.TemporaryDirectory(prefix="region_infill_") as tmp:
        _dest, meta = prepare_belt_3mf(
            Path(model_path),
            dest_dir=Path(tmp),
            print_direction=direction,
            place=belt_insole_place,
        )
    regions = list(meta.get("placed_modifiers") or [])
    if not regions:
        return {
            "prepared": 0,
            "verified": 0,
            "global_density_pct": global_density_pct,
            "base_segments": 0,
            "regions": [],
        }
    return analyze_regions(
        gcode,
        regions=regions,
        part_bounds=meta["placed_main_bounds"],
        global_density_pct=global_density_pct,
        y_off=y_mach_offset_mm(material, y_offset_fallback),
    )
