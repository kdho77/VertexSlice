#!/usr/bin/env python3
"""Read-only hollow census of an already sliced ApexCore G-code file.

The scan uses the production column predicate on every layer. It does not
write G-code and it does not call a slicer. Band insertions are removed only
in memory so the pre-repair hollows can be compared with the file as emitted.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections import defaultdict
from pathlib import Path

import numpy as np

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "scripts" / "g2b_heelmod"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from postprocess_g2b import _BAND_FIRST, _BAND_LAST, _band_y_at, _parse_moves  # noqa: E402
from measure_feasibility import (  # noqa: E402
    BIN_MM,
    classify_columns,
    layer_z_map,
    place_rotation_only,
    plantar_axis,
    read_stl,
    station_of,
    strip_band_insertions,
)

THIN_AIR = 0.20


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def group_segments(segs: list[dict]) -> dict[int, list[dict]]:
    grouped: dict[int, list[dict]] = defaultdict(list)
    for seg in segs:
        grouped[seg["layer"]].append(seg)
    return grouped


def profile_layer(group: list[dict]) -> dict:
    """Thickness and air at 0.25 mm, including sections the hollow gate rejects."""
    skin = [seg for seg in group if seg["kind"] == "skin"]
    if len(skin) < 2:
        return {"max_thickness_mm": 0.0, "max_air_mm": 0.0, "thin_residual_mm": 0.0, "skin_x": None}
    xs = [value for seg in skin for value in (seg["x0"], seg["x1"])]
    b0 = int(np.floor((min(xs) - 2.0) / BIN_MM))
    b1 = int(np.floor((max(xs) + 2.0) / BIN_MM))
    max_thickness = 0.0
    max_air = 0.0
    thin = 0
    for binn in range(b0, b1 + 1):
        x = (binn + 0.5) * BIN_MM
        hits = []
        for seg in skin:
            y = _band_y_at(seg["x0"], seg["y0"], seg["x1"], seg["y1"], x)
            if y is None:
                continue
            radius = seg["w"] * 0.5
            hits.append((y - radius, y + radius, y))
        if len(hits) < 2:
            continue
        lo_y = min(hit[2] for hit in hits)
        hi_y = max(hit[2] for hit in hits)
        if hi_y - lo_y < 0.20:
            continue
        mid = 0.5 * (lo_y + hi_y)
        plow = phigh = dlow = dhigh = None
        for lo, hi, yc in hits:
            if yc <= mid:
                plow = lo if plow is None else min(plow, lo)
                phigh = hi if phigh is None else max(phigh, hi)
            if yc >= mid:
                dlow = lo if dlow is None else min(dlow, lo)
                dhigh = hi if dhigh is None else max(dhigh, hi)
        if None in (plow, phigh, dlow, dhigh):
            continue
        thickness = dhigh - plow
        air = dlow - phigh
        max_thickness = max(max_thickness, thickness)
        max_air = max(max_air, air)
        if THIN_AIR < air <= 1.0 and thickness < 3.0:
            thin += 1
    return {
        "max_thickness_mm": max_thickness,
        "max_air_mm": max_air,
        "thin_residual_mm": thin * BIN_MM,
        "skin_x": [min(xs), max(xs)],
    }


def scan(grouped: dict[int, list[dict]], layers: list[int]) -> dict:
    hollow = {}
    covered = {}
    profile = {}
    for layer in layers:
        group = grouped.get(layer, [])
        found, filled = classify_columns(group)
        if found:
            hollow[layer] = found
        if filled:
            covered[layer] = filled
        profile[layer] = profile_layer(group)
    return {"hollow": hollow, "covered": covered, "profile": profile}


def column_mm(cols_by_layer: dict, layers: set[int] | None = None) -> float:
    total = 0
    for layer, cols in cols_by_layer.items():
        if layers is not None and layer not in layers:
            continue
        total += len(cols)
    return total * BIN_MM


def first_hollow_run(hollow_mm: dict[int, float], layers: list[int]) -> tuple[int, int] | None:
    run = None
    for layer in layers:
        if hollow_mm.get(layer, 0.0) > 0.0:
            if run is None:
                run = [layer, layer]
            elif layer == run[1] + 1:
                run[1] = layer
            else:
                break
        elif run is not None:
            break
    if run is None:
        return None
    return run[0], run[1]


def median(values: list[float]) -> float:
    if not values:
        return 0.0
    return float(np.median(np.array(values)))


def verify_transition(hollow_mm: dict[int, float], covered_mm: dict[int, float], layers: list[int], run: tuple[int, int]) -> dict:
    """A transition is real only when infill, not a cutoff, ends the first gap.

    Immediately after the run, covered columns and no hollow columns must
    continue for more layers than the run itself, and the covered width must
    be at least half the hollow width. Anything else is unsupported.
    """
    start, end = run
    run_layers = end - start + 1
    run_widths = [hollow_mm[layer] for layer in range(start, end + 1)]
    span = 0
    widths = []
    layer = end + 1
    last = layers[-1]
    while layer <= last and hollow_mm.get(layer, 0.0) == 0.0 and covered_mm.get(layer, 0.0) > 0.0:
        span += 1
        widths.append(covered_mm[layer])
        layer += 1
    verified = span > run_layers and median(widths) >= 0.5 * median(run_widths)
    later = [lay for lay in layers if lay > end and hollow_mm.get(lay, 0.0) > 0.0]
    return {
        "verified": verified,
        "run_layers": run_layers,
        "covered_span_layers": span,
        "run_median_hollow_mm": median(run_widths),
        "span_median_covered_mm": median(widths),
        "later_hollow_layers": len(later),
        "reason": "verified" if verified else "no sustained infill boundary after the first gap",
    }


def runs(layers_with: list[int]) -> list[list[int]]:
    if not layers_with:
        return []
    out = [[layers_with[0]]]
    for layer in layers_with[1:]:
        if layer == out[-1][-1] + 1:
            out[-1].append(layer)
        else:
            out.append([layer])
    return out


def component_transition(component: dict, covered: dict[int, list[dict]], hollow: dict[int, list[dict]], last_layer: int) -> dict:
    """The cavity ended in infill only if its own last-layer columns stay filled.

    A hollow that never touches those columns does not extend this region.
    """
    last = component["layers"][1]
    owned = set(component["bins_on_last"])
    if not owned:
        return {"verified": False, "reason": "empty region"}
    span = 0
    widths = []
    invaded = None
    layer = last + 1
    while layer <= last_layer:
        hollow_bins = {col["bin"] for col in hollow.get(layer, [])}
        hit = owned & hollow_bins
        if hit:
            invaded = {"layer": layer, "columns": len(hit), "width_mm": len(hit) * BIN_MM}
            break
        covered_bins = {col["bin"] for col in covered.get(layer, [])}
        filled = owned & covered_bins
        if not filled:
            break
        span += 1
        widths.append(len(filled) * BIN_MM)
        layer += 1
    run_layers = component["layer_count"]
    verified = invaded is None and span > run_layers and median(widths) >= 0.5 * component["max_layer_width_mm"]
    if verified:
        reason = "the region's own columns are sparse infill for longer than the region"
    elif invaded is not None:
        reason = "hollow columns return inside the region's last-layer span"
    else:
        reason = "sparse infill does not hold the region's span"
    return {
        "verified": verified,
        "covered_span_layers": span,
        "span_median_covered_mm": median(widths),
        "invaded_at_layer": invaded,
        "reason": reason,
    }


def hollow_components(hollow_by_layer: dict[int, list[dict]]) -> list[dict]:
    """Join hollow columns that touch in X or on the next layer.

    A column 0.25 mm away is a different region. This keeps a wide cavity
    from being glued to a distant one-bin gap that happens to share a layer.
    """
    parent: dict[tuple[int, int], tuple[int, int]] = {}

    def find(node: tuple[int, int]) -> tuple[int, int]:
        while parent[node] != node:
            parent[node] = parent[parent[node]]
            node = parent[node]
        return node

    def union(left: tuple[int, int], right: tuple[int, int]) -> None:
        root_l, root_r = find(left), find(right)
        if root_l != root_r:
            parent[root_r] = root_l

    bins_by: dict[int, list[int]] = {}
    lookup: dict[tuple[int, int], dict] = {}
    for layer, cols in hollow_by_layer.items():
        bins = sorted({col["bin"] for col in cols})
        bins_by[layer] = bins
        for col in cols:
            lookup[(layer, col["bin"])] = col
        for binn in bins:
            parent[(layer, binn)] = (layer, binn)
    for layer, bins in bins_by.items():
        for index, binn in enumerate(bins):
            if index and bins[index - 1] == binn - 1:
                union((layer, bins[index - 1]), (layer, binn))
            for delta in (-1, 0, 1):
                other = (layer + 1, binn + delta)
                if other in parent:
                    union((layer, binn), other)
    grouped: dict[tuple[int, int], list[tuple[int, int]]] = defaultdict(list)
    for node in parent:
        grouped[find(node)].append(node)
    components = []
    for nodes in grouped.values():
        by_layer: dict[int, list[int]] = defaultdict(list)
        for layer, binn in nodes:
            by_layer[layer].append(binn)
        widths = []
        airs = []
        segments = []
        for layer, bins in sorted(by_layer.items()):
            bins = sorted(bins)
            width = len(bins) * BIN_MM
            widths.append(width)
            airs.append(max(lookup[(layer, binn)]["air"] for binn in bins))
            start = bins[0]
            prev = bins[0]
            for binn in bins[1:]:
                if binn != prev + 1:
                    segments.append([layer, start * BIN_MM, (prev + 1) * BIN_MM])
                    start = binn
                prev = binn
            segments.append([layer, start * BIN_MM, (prev + 1) * BIN_MM])
        layers_present = sorted(by_layer)
        cols = [lookup[(layer, binn)] for layer, binn in nodes]
        components.append(
            {
                "layers": [layers_present[0], layers_present[-1]],
                "layer_count": len(layers_present),
                "columns": len(nodes),
                "width_mm": len(nodes) * BIN_MM,
                "max_layer_width_mm": max(widths),
                "x_mm": [min(node[1] for node in nodes) * BIN_MM, (max(node[1] for node in nodes) + 1) * BIN_MM],
                "contiguous_segments": len(segments),
                "max_air_mm": max(col["air"] for col in cols),
                "max_thickness_mm": max(col["thickness"] for col in cols),
                "bins_on_last": sorted(by_layer[layers_present[-1]]),
                "width_percentiles_mm": [float(np.percentile(widths, p)) for p in (10, 50, 90)],
                "air_percentiles_mm": [float(np.percentile(airs, p)) for p in (10, 50, 90)],
                "per_layer": [
                    {
                        "layer": layer,
                        "width_mm": len(bins) * BIN_MM,
                        "x_mm": [min(bins) * BIN_MM, (max(bins) + 1) * BIN_MM],
                        "max_air_mm": max(lookup[(layer, binn)]["air"] for binn in bins),
                        "max_thickness_mm": max(lookup[(layer, binn)]["thickness"] for binn in bins),
                        "y_mid_mm": float(
                            np.median([0.5 * (lookup[(layer, binn)]["phigh"] + lookup[(layer, binn)]["dlow"]) for binn in bins])
                        ),
                    }
                    for layer, bins in sorted(by_layer.items())
                ],
            }
        )
    components.sort(key=lambda item: (-item["width_mm"], item["layers"][0]))
    return components


def summarize_cols(cols: list[dict], z: float, axis: dict | None) -> dict:
    airs = [col["air"] for col in cols]
    thick = [col["thickness"] for col in cols]
    xs = [col["x"] for col in cols]
    stations = []
    if axis is not None:
        for col in cols:
            y_m = z - 0.5 * (col["phigh"] + col["dlow"]) / 1.41421356
            stations.append(station_of(axis, col["x"], y_m))
    return {
        "columns": len(cols),
        "width_mm": len(cols) * BIN_MM,
        "x_mm": [min(xs), max(xs)],
        "max_air_mm": max(airs),
        "max_thickness_mm": max(thick),
        "station_mm": [min(stations), max(stations)] if stations else None,
    }


def svg_chart(series: list[dict], path: Path) -> None:
    width, height = 960, 420
    pad = 48
    layers = [row["layer"] for row in series]
    lo, hi = min(layers), max(layers)
    peak = max(max(row["hollow_pre_mm"], row["covered_mm"]) for row in series) or 1.0
    def x_of(layer: int) -> float:
        return pad + (layer - lo) / max(1, hi - lo) * (width - 2 * pad)
    def y_of(value: float) -> float:
        return height - pad - value / peak * (height - 2 * pad)
    hollow_pts = " ".join(f"{x_of(row['layer']):.1f},{y_of(row['hollow_pre_mm']):.1f}" for row in series)
    covered_pts = " ".join(f"{x_of(row['layer']):.1f},{y_of(row['covered_mm']):.1f}" for row in series)
    remain_pts = " ".join(f"{x_of(row['layer']):.1f},{y_of(row['hollow_final_mm']):.1f}" for row in series)
    path.write_text(
        f"""<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">
<rect width="100%" height="100%" fill="#ffffff"/>
<text x="{pad}" y="28" font-family="sans-serif" font-size="16">OrthoCAD sample — hollow and infill by layer</text>
<polyline fill="none" stroke="#c2410c" stroke-width="1.4" points="{hollow_pts}"/>
<polyline fill="none" stroke="#1d4ed8" stroke-width="1.2" points="{covered_pts}"/>
<polyline fill="none" stroke="#15803d" stroke-width="1.2" points="{remain_pts}"/>
<text x="{pad}" y="{height - 16}" font-family="sans-serif" font-size="12">layer {lo}</text>
<text x="{width - 140}" y="{height - 16}" font-family="sans-serif" font-size="12">layer {hi}</text>
<text x="{pad}" y="48" font-family="sans-serif" font-size="12" fill="#c2410c">pre-repair hollow column-mm</text>
<text x="{pad}" y="64" font-family="sans-serif" font-size="12" fill="#1d4ed8">sparse-infill covered column-mm</text>
<text x="{pad}" y="80" font-family="sans-serif" font-size="12" fill="#15803d">hollow still present in emitted G-code</text>
</svg>
"""
    )


def svg_regions(components: list[dict], path: Path) -> None:
    width, height = 960, 480
    pad_x, pad_top, pad_bottom = 48, 110, 36
    kept = [item for item in components if item["width_mm"] >= 2.0]
    xs = [value for item in kept for value in item["x_mm"]]
    layers = [value for item in kept for value in item["layers"]]
    if not xs:
        return
    x0, x1 = min(xs) - 5, max(xs) + 5
    y0, y1 = min(layers) - 2, max(layers) + 2
    colors = ("#c2410c", "#1d4ed8", "#7c3aed", "#0f766e")

    def px(x_mm: float) -> float:
        return pad_x + (x_mm - x0) / (x1 - x0) * (width - 2 * pad_x)

    def py(layer: int) -> float:
        return pad_top + (layer - y0) / (y1 - y0) * (height - pad_top - pad_bottom)

    rects = []
    for index, item in enumerate(kept):
        color = colors[index % len(colors)]
        for row in item["per_layer"]:
            rects.append(
                f'<rect x="{px(row["x_mm"][0]):.1f}" y="{py(row["layer"]):.1f}" '
                f'width="{max(1.0, px(row["x_mm"][1]) - px(row["x_mm"][0])):.1f}" height="1.2" fill="{color}" opacity="0.85"/>'
            )
    labels = []
    for index, item in enumerate(kept):
        labels.append(
            f'<text x="{pad_x}" y="{36 + 16 * index}" font-family="sans-serif" font-size="13" fill="{colors[index % len(colors)]}">'
            f'layers {item["layers"][0]}-{item["layers"][1]}, {item["width_mm"]:.1f} column-mm, max width {item["max_layer_width_mm"]:.2f} mm</text>'
        )
    path.write_text(
        f"""<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">
<rect width="100%" height="100%" fill="#ffffff"/>
<text x="{pad_x}" y="20" font-family="sans-serif" font-size="16">Connected hollow regions, X against layer</text>
{''.join(labels)}
{''.join(rects)}
<text x="{pad_x}" y="{height - 14}" font-family="sans-serif" font-size="12">X {x0:.0f} mm</text>
<text x="{width - 120}" y="{height - 14}" font-family="sans-serif" font-size="12">X {x1:.0f} mm</text>
</svg>
"""
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--gcode", type=Path, required=True)
    parser.add_argument("--stl", type=Path, required=True)
    parser.add_argument("--out-dir", type=Path, required=True)
    args = parser.parse_args()
    args.out_dir.mkdir(parents=True, exist_ok=True)

    lines = args.gcode.read_text(errors="replace").splitlines()
    z_of = layer_z_map(lines)
    layers = sorted(z_of)
    stripped, stripped_layers = strip_band_insertions(lines)
    pre = scan(group_segments(_parse_moves(stripped, reset_type=False)["segs"]), layers)
    post = scan(group_segments(_parse_moves(lines, reset_type=False)["segs"]), layers)

    components = hollow_components(pre["hollow"])
    print("components", len(components))
    for item in components[:12]:
        print(
            "comp",
            item["layers"],
            "layers",
            item["layer_count"],
            "mm",
            round(item["width_mm"], 2),
            "maxw",
            item["max_layer_width_mm"],
            "x",
            [round(v, 2) for v in item["x_mm"]],
            "segs",
            item["contiguous_segments"],
        )

    hollow_pre = {layer: column_mm({layer: cols}) for layer, cols in pre["hollow"].items()}
    hollow_post = {layer: column_mm({layer: cols}) for layer, cols in post["hollow"].items()}
    covered = {layer: column_mm({layer: cols}) for layer, cols in pre["covered"].items()}
    run = first_hollow_run(hollow_pre, layers)
    naive = verify_transition(hollow_pre, covered, layers, run) if run else {
        "verified": False,
        "reason": "no thick unfilled region",
    }
    toe = min(components, key=lambda item: (item["layers"][0], -item["width_mm"])) if components else None
    transition = (
        component_transition(toe, pre["covered"], pre["hollow"], layers[-1])
        if toe
        else {"verified": False, "reason": "no thick unfilled region"}
    )
    dynamic_layers = set(range(toe["layers"][0], toe["layers"][1] + 1)) if toe and transition["verified"] else set()
    production_layers = set(range(_BAND_FIRST, _BAND_LAST + 1))

    def bins(scan_map: dict, layer: int) -> set[int]:
        return {col["bin"] for col in scan_map.get(layer, [])}

    repaired = 0
    missed_in_window = 0
    for layer in production_layers:
        before = bins(pre["hollow"], layer)
        after = bins(post["hollow"], layer)
        repaired += len(before - after)
        missed_in_window += len(before & after)
    dynamic_false = 0
    if dynamic_layers:
        for layer in dynamic_layers:
            dynamic_false += len(bins(pre["hollow"], layer) & bins(pre["covered"], layer))

    tris = place_rotation_only(read_stl(args.stl))
    axis = plantar_axis(tris)
    public_axis = {key: value for key, value in axis.items() if not key.startswith("_")}

    def region(layer: int, cols: list[dict]) -> dict:
        row = summarize_cols(cols, z_of[layer], axis)
        row["layer"] = layer
        row["z_mm"] = z_of[layer]
        return row

    pre_regions = [region(layer, cols) for layer, cols in sorted(pre["hollow"].items())]
    post_regions = [region(layer, cols) for layer, cols in sorted(post["hollow"].items())]
    thin_mm = sum(pre["profile"][layer]["thin_residual_mm"] for layer in layers)
    thin_in_bond = sum(pre["profile"][layer]["thin_residual_mm"] for layer in layers if layer <= _BAND_LAST)
    thin_after = thin_mm - thin_in_bond
    thin_layers = [layer for layer in layers if pre["profile"][layer]["thin_residual_mm"] > 0.0]
    for item in components:
        stations = []
        for row in item["per_layer"]:
            y_m = z_of[row["layer"]] - row["y_mid_mm"] / 1.414213562
            x_m = 0.5 * (row["x_mm"][0] + row["x_mm"][1])
            stations.append(station_of(axis, x_m, y_m))
        item["station_mm"] = [min(stations), max(stations)] if stations else None

    series = []
    for layer in layers:
        series.append(
            {
                "layer": layer,
                "z_mm": z_of[layer],
                "hollow_pre_mm": hollow_pre.get(layer, 0.0),
                "hollow_final_mm": hollow_post.get(layer, 0.0),
                "covered_mm": covered.get(layer, 0.0),
                "max_thickness_mm": pre["profile"][layer]["max_thickness_mm"],
                "max_air_mm": pre["profile"][layer]["max_air_mm"],
            }
        )

    pre_hollow_layers = sorted(pre["hollow"])
    post_hollow_layers = sorted(post["hollow"])
    model = {
        "id": "orthocad_sample_top_insole",
        "eligible": True,
        "reason": "Repo fixture documented as an OrthoCAD sample top. One left foot. Not a patient scan.",
        "stl_sha256": sha256(args.stl),
        "gcode_sha256": sha256(args.gcode),
        "layers": len(layers),
        "dimensions": {
            "length_mm": public_axis["length_mm"],
            "contact_span_mm": public_axis["contact_span_mm"],
            "angle_from_plus_y_deg": public_axis["angle_from_plus_y_deg"],
            "x_span_mm": float(tris[:, :, 0].max() - tris[:, :, 0].min()),
            "z_span_mm": float(tris[:, :, 2].max() - tris[:, :, 2].min()),
        },
        "band_layers_stripped_in_memory": stripped_layers,
        "production_window": [_BAND_FIRST, _BAND_LAST],
        "pre_repair_hollow_mm": column_mm(pre["hollow"]),
        "emitted_hollow_mm": column_mm(post["hollow"]),
        "production_repaired_column_mm": repaired * BIN_MM,
        "production_window_still_hollow_mm": missed_in_window * BIN_MM,
        "covered_infill_mm": column_mm(pre["covered"]),
        "infill_layers": len(pre["covered"]),
        "infill_runs": [[item[0], item[-1]] for item in runs(sorted(pre["covered"]))],
        "naive_any_column_run": {"layers": list(run) if run else None, "transition": naive},
        "toe_region_layers": toe["layers"] if toe else None,
        "transition": transition,
        "dynamic_supported": bool(transition["verified"]),
        "dynamic_window_layers": [min(dynamic_layers), max(dynamic_layers)] if dynamic_layers else None,
        "dynamic_false_positive_columns": dynamic_false,
        "thin_skin_residual_mm": thin_mm,
        "thin_skin_residual_in_bond_window_mm": thin_in_bond,
        "thin_skin_residual_after_bond_window_mm": thin_after,
        "thin_skin_residual_layers": [thin_layers[0], thin_layers[-1], len(thin_layers)] if thin_layers else None,
        "components": [
            {key: value for key, value in item.items() if key not in {"per_layer", "bins_on_last"}}
            for item in components
        ],
        "pre_repair_regions": pre_regions,
        "emitted_regions": post_regions,
        "pre_hollow_layer_runs": [[item[0], item[-1], len(item)] for item in runs(pre_hollow_layers)],
        "emitted_hollow_layer_runs": [[item[0], item[-1], len(item)] for item in runs(post_hollow_layers)],
    }
    # Drop the bulky per-column lists from the regions already summarized.
    (args.out_dir / "orthocad_sample_top_insole.json").write_text(json.dumps(model, indent=2) + "\n")
    (args.out_dir / "orthocad_sample_top_insole_layers.json").write_text(json.dumps(series) + "\n")
    svg_chart(series, args.out_dir / "orthocad_sample_top_insole.svg")
    svg_regions(components, args.out_dir / "orthocad_sample_top_insole_regions.svg")
    print("layers", len(layers), "naive", run, naive.get("verified"), "region", transition.get("verified"), transition.get("reason"))
    if toe:
        print("toe", toe["layers"], "station", [round(v, 1) for v in toe["station_mm"]], "air", round(toe["max_air_mm"], 2))
    for item in components:
        if item["width_mm"] < 2:
            continue
        print(
            "region",
            item["layers"],
            "station",
            [round(v, 1) for v in item["station_mm"]],
            "air",
            round(item["max_air_mm"], 2),
            "th",
            round(item["max_thickness_mm"], 2),
            "maxw",
            item["max_layer_width_mm"],
        )
    print("pre", model["pre_repair_hollow_mm"], "emitted", model["emitted_hollow_mm"], "repaired", model["production_repaired_column_mm"])
    print("thin", thin_mm, "infill layers", model["infill_layers"])
    print("runs pre", model["pre_hollow_layer_runs"][:12], "count", len(model["pre_hollow_layer_runs"]))
    print("runs emitted", model["emitted_hollow_layer_runs"][:12], "count", len(model["emitted_hollow_layer_runs"]))


if __name__ == "__main__":
    main()
