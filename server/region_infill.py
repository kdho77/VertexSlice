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
layer's deposited amount is extruded path length divided by the area of the
sparse infill itself. A gap between patches, including the pad and the air
under a curved top, is not counted. Two baselines are used. When the pad is a
horizontal band through a taller part, the gyroid does not span the band, so
the path footprint under-counts it; the baseline is the same model-Z band on
the rest of the foot, and the area is the part's width times the band height.
When the pad covers a thin cross-section, the baseline is the outside infill
on layers that miss the pad, and the area is the path footprint. Same-layer
outside is the fallback only when neither reference exists. Layers where
either patch is only a sliver are ignored. A region is verified only when
that estimate lands on the requested preset.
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


# A patch smaller than this is a wall sliver or a clipped corner. Its
# length/area jumps around and is not a density sample.
_MIN_PATCH_AREA = 20.0
_MIN_PATCH_LEN = 2.0


def _split_around(segments: list[dict], box: dict, gz: float) -> list[list[dict]]:
    """Split outside infill so its bounding box cannot swallow the pad.

    On a belt layer the pad is a rectangle. Infill below it, above it, and on
    either side are separate patches. One box around all of them counts the
    pad, and the empty corners under a curved top, as if they were infill.
    """
    z_lo = max(box["zmin"], gz - box["ymax"])
    z_hi = min(box["zmax"], gz - box["ymin"])
    below: list[dict] = []
    above: list[dict] = []
    left: list[dict] = []
    right: list[dict] = []
    other: list[dict] = []
    for seg in segments:
        z0 = min(seg["mz0"], seg["mz1"])
        z1 = max(seg["mz0"], seg["mz1"])
        x0 = min(seg["mx0"], seg["mx1"])
        x1 = max(seg["mx0"], seg["mx1"])
        if z_hi > z_lo and z1 < z_lo - 0.4:
            below.append(seg)
        elif z_hi > z_lo and z0 > z_hi + 0.4:
            above.append(seg)
        elif x1 < box["xmin"] - 0.4:
            left.append(seg)
        elif x0 > box["xmax"] + 0.4:
            right.append(seg)
        else:
            other.append(seg)
    return [patch for patch in (below, above, left, right, other) if patch]


def _layer_rates(segments: list[dict], box: dict | None = None) -> dict[float, float]:
    """Extruded path length per unit of sparse-infill area, one value per layer.

    With a modifier box, the outside infill is split around that box so the
    empty slab is not part of the area. Without one, the lines are one patch.
    """
    by_layer: dict[float, list[dict]] = {}
    for seg in segments:
        by_layer.setdefault(round(seg["gz"], 2), []).append(seg)
    rates: dict[float, float] = {}
    for key, layer in by_layer.items():
        length = sum(seg["length"] for seg in layer)
        if box is None:
            area = _cloud_area(layer)
        else:
            area = sum(_cloud_area(patch) for patch in _split_around(layer, box, key))
        if length >= _MIN_PATCH_LEN and area >= _MIN_PATCH_AREA:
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
    """Length per sparse-infill area inside the modifier.

    The area is the clipped infill's own footprint, not the modifier box. A box
    that sticks into air or across a wall still only counts the plastic that
    was laid down. A band cut through a taller part is handled separately:
    the footprint does not span that band.
    """
    clipped = [piece for seg in segments if (piece := _clip_segment(seg, box, inset)) is not None]
    by_layer: dict[float, list[dict]] = {}
    for seg in clipped:
        by_layer.setdefault(round(seg["gz"], 2), []).append(seg)
    rates: dict[float, float] = {}
    for gz, layer in by_layer.items():
        length = sum(seg["length"] for seg in layer)
        area = _cloud_area(layer)
        if length >= _MIN_PATCH_LEN and area >= _MIN_PATCH_AREA:
            rates[gz] = length / area
    return rates, clipped


def _z_portion(seg: dict, z0: float, z1: float) -> float:
    """Length of the part of ``seg`` whose model Z lies in ``[z0, z1]``."""
    start, end = seg["mz0"], seg["mz1"]
    span = end - start
    if abs(span) < 1e-9:
        return seg["length"] if z0 <= start <= z1 else 0.0
    ta = (z0 - start) / span
    tb = (z1 - start) / span
    if ta > tb:
        ta, tb = tb, ta
    ta = max(0.0, ta)
    tb = min(1.0, tb)
    if tb <= ta:
        return 0.0
    return seg["length"] * (tb - ta)


def _section_height(box: dict, gz: float, inset: float) -> float:
    shrunk = _shrunk_box(box, inset)
    if shrunk is None:
        return 0.0
    z_lo = max(shrunk["zmin"], gz - shrunk["ymax"])
    z_hi = min(shrunk["zmax"], gz - shrunk["ymin"])
    return max(0.0, z_hi - z_lo)


def _band_slice_ratio(
    inside: list[dict],
    all_segments: list[dict],
    box: dict,
    inset: float,
) -> float | None:
    """Density ratio for a pad that is a horizontal band through a taller part.

    The gyroid waves do not cross that band, so the path footprint is smaller
    than the band and a whole-layer baseline reads high. Compare the band with
    the same model-Z band elsewhere on the foot, where the infill is still the
    global field. Area on both sides is the part's width times the band height.
    """
    by_layer: dict[float, list[dict]] = {}
    for seg in all_segments:
        by_layer.setdefault(round(seg["gz"], 2), []).append(seg)
    inside_by_layer: dict[float, list[dict]] = {}
    for seg in inside:
        piece = _clip_segment(seg, box, inset)
        if piece is not None:
            inside_by_layer.setdefault(round(piece["gz"], 2), []).append(piece)
    if len(inside_by_layer) < 4:
        return None
    excesses: list[float] = []
    inside_rates: dict[float, float] = {}
    shrunk = _shrunk_box(box, inset) or box
    for gz, pieces in inside_by_layer.items():
        layer = by_layer.get(gz, [])
        if not layer:
            continue
        zs = [value for seg in layer for value in (seg["mz0"], seg["mz1"])]
        height = _section_height(box, gz, inset)
        if height <= 0.3:
            continue
        excesses.append((max(zs) - min(zs)) - height)
        xs = [seg["mx"] for seg in layer]
        width = min(max(xs), shrunk["xmax"]) - max(min(xs), shrunk["xmin"])
        length = sum(seg["length"] for seg in pieces)
        area = width * height
        if length >= _MIN_PATCH_LEN and area >= _MIN_PATCH_AREA and width > 1.0:
            inside_rates[gz] = length / area
    # A thin forefoot is about as tall as the pad, so this baseline does not
    # apply. A band through the sample leaves several millimetres of foot
    # above it on the same belt layer.
    if len(excesses) < 4 or float(statistics.median(excesses)) < 2.0:
        return None
    if len(inside_rates) < 4:
        return None
    lo = min(inside_rates)
    hi = max(inside_rates)
    ref_rates: list[float] = []
    for gz, layer in by_layer.items():
        if lo - 1.0 <= gz <= hi + 1.0:
            continue
        xs = [seg["mx"] for seg in layer]
        zs = [value for seg in layer for value in (seg["mz0"], seg["mz1"])]
        if max(xs) - min(xs) < 2.0:
            continue
        band_lo = max(box["zmin"], min(zs))
        band_hi = min(box["zmax"], max(zs))
        if band_hi - band_lo < 0.4:
            continue
        length = sum(_z_portion(seg, box["zmin"], box["zmax"]) for seg in layer)
        area = (max(xs) - min(xs)) * (band_hi - band_lo)
        if length >= _MIN_PATCH_LEN and area >= _MIN_PATCH_AREA:
            ref_rates.append(length / area)
    if len(ref_rates) < 4:
        return None
    return float(statistics.median(inside_rates.values()) / statistics.median(ref_rates))


def _deposit_ratio(
    inside: list[dict],
    base: list[dict],
    box: dict,
    inset: float,
    all_segments: list[dict] | None = None,
) -> tuple[float | None, int, list[dict]]:
    """Inside deposit over the global-density deposit.

    A band cut through a taller part is compared with that same model-Z band
    on the rest of the foot. Everywhere else, including a pad that covers a
    thin forefoot, the baseline is the outside infill on layers that miss the
    pad. Same-layer outside is the fallback when no such layer exists.
    """
    inside_rates, clipped = _inside_rates(inside, box, inset)
    band = _band_slice_ratio(inside, all_segments or inside, box, inset)
    if band is not None:
        return band, len(inside_rates) or len(clipped), clipped
    base_rates = _layer_rates(base, box)
    # Layers that miss the pad are a global-density field with a full cross-section.
    # On a thin forefoot the pad covers the layer, so the outside remnant is a
    # sliver and is not the baseline.
    reference = base_rates
    if inside_rates:
        lo = min(inside_rates)
        hi = max(inside_rates)
        away = {key: rate for key, rate in base_rates.items() if key < lo - 1.0 or key > hi + 1.0}
        if len(away) >= 4:
            reference = away
    ratios: list[float] = []
    for key, rate_in in inside_rates.items():
        rate_out = base_rates.get(key)
        if rate_out is None or rate_out <= 0:
            continue
        ratios.append(rate_in / rate_out)
    if reference and inside_rates and reference is not base_rates:
        return (
            float(statistics.median(inside_rates.values()) / statistics.median(reference.values())),
            len(inside_rates),
            clipped,
        )
    if len(ratios) >= 3:
        return float(statistics.median(ratios)), len(ratios), clipped
    if inside_rates and reference:
        return (
            float(statistics.median(inside_rates.values()) / statistics.median(reference.values())),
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
        ratio, _layers_used, clipped = _deposit_ratio(
            inside, base_segments, region, used_inset, segments
        )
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
