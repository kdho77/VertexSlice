#!/usr/bin/env python3
"""Read-only cause check for the two residual channels on the ApexCore reference.

Compares the emitted file with the same geometry after undoing the belt E
correction in memory, and with the PRE-29 and live slices from the same
Actions run. Does not write G-code and does not call a slicer.
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from collections import defaultdict
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "scripts" / "g2b_heelmod"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from postprocess_g2b import (  # noqa: E402
    _BAND_LAST,
    _ff_width,
    _parse_moves,
    forefoot_last_layer,
)
from measure_feasibility import BIN_MM, classify_columns, strip_band_insertions  # noqa: E402
from measure_real_world import hollow_components  # noqa: E402

LINE_MM = 1.00  # locked infill / wall width in the Orca header
AIR_FIT = 1.00


def group(segs):
    out = defaultdict(list)
    for seg in segs:
        out[seg["layer"]].append(seg)
    return out


def undo_efix(segs, area):
    """Inverse of efix: E *= sqrt(dx^2+2 dy^2) / hypot(dx,dy). XY stays."""
    restored = []
    for seg in segs:
        dx = seg["x1"] - seg["x0"]
        dy = seg["y1"] - seg["y0"]
        hyp = math.hypot(dx, dy)
        den = math.sqrt(dx * dx + 2.0 * dy * dy)
        copy = dict(seg)
        if hyp > 1e-9 and den > 0:
            copy["e"] = seg["e"] * den / hyp
            copy["w"] = _ff_width(copy["e"], seg["L"], area)
        restored.append(copy)
    return restored


def scan_layers(grouped, layers):
    hollow, covered = {}, {}
    for layer in layers:
        found, filled = classify_columns(grouped.get(layer, []))
        if found:
            hollow[layer] = found
        if filled:
            covered[layer] = filled
    return hollow, covered


def column_mm(hollow):
    return sum(len(cols) for cols in hollow.values()) * BIN_MM


def point_seg(px, py, seg):
    dx = seg["x1"] - seg["x0"]
    dy = seg["y1"] - seg["y0"]
    length = math.hypot(dx, dy)
    if length < 1e-9:
        return math.hypot(px - seg["x0"], py - seg["y0"])
    t = ((px - seg["x0"]) * dx + (py - seg["y0"]) * dy) / (length * length)
    t = min(1.0, max(0.0, t))
    return math.hypot(px - (seg["x0"] + t * dx), py - (seg["y0"] + t * dy))


def nearest(group_segs, x, y0, y1, type_name):
    my = 0.5 * (y0 + y1)
    best = None
    for seg in group_segs:
        if seg["type"] != type_name:
            continue
        gap = point_seg(x, my, seg) - 0.5 * seg["w"]
        if best is None or gap < best:
            best = gap
    return best


def percentiles(values):
    if not values:
        return None
    ordered = sorted(values)
    def at(p):
        index = min(len(ordered) - 1, max(0, int(round((len(ordered) - 1) * p))))
        return ordered[index]
    return [at(0.1), at(0.5), at(0.9)]


def continuity(component):
    rows = component["per_layer"]
    overlaps = []
    for left, right in zip(rows, rows[1:]):
        a0, a1 = left["x_mm"]
        b0, b1 = right["x_mm"]
        overlap = min(a1, b1) - max(a0, b0)
        narrow = min(left["width_mm"], right["width_mm"])
        overlaps.append(0.0 if narrow <= 0 else max(0.0, overlap) / narrow)
    gaps = sum(1 for row, nxt in zip(rows, rows[1:]) if nxt["layer"] != row["layer"] + 1)
    return {
        "consecutive_layers": len(rows),
        "layer_breaks": gaps,
        "overlap_ratio_p10_p50_p90": percentiles(overlaps),
        "pairs_overlapping": sum(1 for value in overlaps if value > 0),
        "pairs": len(overlaps),
    }


def channel_geometry(component, grouped, covered):
    airs = []
    fits_air = 0
    fits_outer = 0
    infill_d = []
    inner_d = []
    beside_infill = 0
    columns = 0
    for row in component["per_layer"]:
        layer = row["layer"]
        segs = grouped.get(layer, [])
        hollow_bins = set()
        # Recover columns by X span is not enough; reclassify this layer.
        found, _filled = classify_columns(segs)
        # Keep columns whose bin center lies in this component's per-layer span
        # and that belong to the component width. The span can include only
        # this component because components do not overlap in (layer, bin).
        x0, x1 = row["x_mm"]
        chosen = [col for col in found if x0 - 1e-6 <= col["x"] <= x1 + 1e-6]
        # A layer can hold two channels. Restrict to columns inside this
        # component's own bins by matching the recorded width.
        if abs(len(chosen) * BIN_MM - row["width_mm"]) > 0.2:
            chosen = [col for col in found if x0 - 1e-6 <= col["x"] <= x1 + 1e-6]
        for col in chosen:
            columns += 1
            airs.append(col["air"])
            if col["air"] + 1e-9 >= LINE_MM:
                fits_air += 1
            if col["thickness"] + 1e-9 >= LINE_MM:
                fits_outer += 1
            d_infill = nearest(segs, col["x"], col["phigh"], col["dlow"], "Sparse infill")
            d_inner = nearest(segs, col["x"], col["phigh"], col["dlow"], "Inner wall")
            if d_infill is not None:
                infill_d.append(d_infill)
                if d_infill <= 1.5:
                    beside_infill += 1
            if d_inner is not None:
                inner_d.append(d_inner)
            hollow_bins.add(col["bin"])
        covered_bins = {col["bin"] for col in covered.get(layer, [])}
        # neighbor distance is recorded via infill distance above
        del hollow_bins, covered_bins
    return {
        "columns": columns,
        "air_p10_p50_p90": percentiles(airs),
        "columns_air_fits_1mm_bead": fits_air,
        "columns_inside_outer_surface": fits_outer,
        "infill_clearance_p10_p50_p90": percentiles(infill_d),
        "inner_wall_clearance_p10_p50_p90": percentiles(inner_d),
        "columns_with_infill_within_1_5mm": beside_infill,
    }


def public_component(component, extra):
    keep = {key: value for key, value in component.items() if key not in {"per_layer", "bins_on_last"}}
    keep.update(extra)
    return keep


def census(path: Path, undo: bool):
    lines = path.read_text(errors="replace").splitlines()
    stripped, band_layers = strip_band_insertions(lines)
    parsed = _parse_moves(stripped, reset_type=False)
    segs = parsed["segs"]
    layers = sorted({seg["layer"] for seg in segs})
    past = [layer for layer in layers if layer > _BAND_LAST]
    grouped = group(segs)
    hollow, covered = scan_layers(grouped, past)
    raw_hollow_mm = None
    raw_same = None
    if undo:
        raw_grouped = group(undo_efix(segs, parsed["area"]))
        raw_hollow, _raw_covered = scan_layers(raw_grouped, past)
        raw_hollow_mm = column_mm(raw_hollow)
        same = 0
        total = 0
        for layer in past:
            a = {col["bin"] for col in hollow.get(layer, [])}
            b = {col["bin"] for col in raw_hollow.get(layer, [])}
            same += len(a & b)
            total += len(a | b)
        raw_same = {"shared_columns": same, "union_columns": total}
    components = [item for item in hollow_components(hollow) if item["width_mm"] >= 2.0]
    described = []
    for component in components:
        described.append(
            public_component(
                component,
                {
                    "continuity": continuity(component),
                    "geometry": channel_geometry(component, grouped, covered),
                },
            )
        )
    types = defaultdict(int)
    for seg in segs:
        if seg["layer"] > _BAND_LAST:
            types[seg["type"]] += 1
    return {
        "file": path.name,
        "layers": len(layers),
        "forefoot_last_layer": forefoot_last_layer(len([line for line in lines if line.startswith(";LAYER_CHANGE")])),
        "band_layers_stripped": band_layers,
        "hollow_after_layer_165_mm": column_mm(hollow),
        "hollow_before_efix_mm": raw_hollow_mm,
        "efix_column_agreement": raw_same,
        "segment_types_after_165": dict(types),
        "channels": described,
    }


def svg_cross(path_gcode: Path, out: Path, layer: int) -> None:
    lines = path_gcode.read_text(errors="replace").splitlines()
    stripped, _band = strip_band_insertions(lines)
    parsed = _parse_moves(stripped, reset_type=False)
    segs = [seg for seg in parsed["segs"] if seg["layer"] == layer]
    hollow, _covered = classify_columns(segs)
    xs = [value for seg in segs for value in (seg["x0"], seg["x1"])]
    ys = [value for seg in segs for value in (seg["y0"], seg["y1"])]
    if not xs:
        return
    x0, x1 = min(xs) - 2, max(xs) + 2
    y0, y1 = min(ys) - 2, max(ys) + 2
    width, height = 960, 420
    pad = 36

    def px(x):
        return pad + (x - x0) / (x1 - x0) * (width - 2 * pad)

    def py(y):
        return height - pad - (y - y0) / (y1 - y0) * (height - 2 * pad)

    colors = {
        "Outer wall": "#111827",
        "Overhang wall": "#111827",
        "Inner wall": "#6b7280",
        "Sparse infill": "#93c5fd",
        "Gap infill": "#f59e0b",
    }
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">',
        '<rect width="100%" height="100%" fill="#ffffff"/>',
        f'<text x="{pad}" y="22" font-family="sans-serif" font-size="15">Layer {layer} cross-section, emitted ApexCore, band removed in memory</text>',
    ]
    for seg in segs:
        color = colors.get(seg["type"], "#d1d5db")
        parts.append(
            f'<line x1="{px(seg["x0"]):.1f}" y1="{py(seg["y0"]):.1f}" x2="{px(seg["x1"]):.1f}" y2="{py(seg["y1"]):.1f}" '
            f'stroke="{color}" stroke-width="1.2"/>'
        )
    for col in hollow:
        parts.append(
            f'<line x1="{px(col["x"]):.1f}" y1="{py(col["phigh"]):.1f}" x2="{px(col["x"]):.1f}" y2="{py(col["dlow"]):.1f}" '
            f'stroke="#dc2626" stroke-width="1.4"/>'
        )
    parts.append("</svg>")
    out.write_text("\n".join(parts))


def svg_continuity(channels, out: Path) -> None:
    width, height = 960, 460
    pad_x, pad_top, pad_bottom = 48, 78, 36
    xs, layers = [], []
    for channel in channels:
        for row in channel["per_layer"]:
            xs.extend(row["x_mm"])
            layers.append(row["layer"])
    if not xs:
        return
    x0, x1 = min(xs) - 4, max(xs) + 4
    y0, y1 = min(layers) - 2, max(layers) + 2
    colors = ("#c2410c", "#1d4ed8", "#7c3aed")

    def px(x):
        return pad_x + (x - x0) / (x1 - x0) * (width - 2 * pad_x)

    def py(layer):
        return pad_top + (layer - y0) / (y1 - y0) * (height - pad_top - pad_bottom)

    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">',
        '<rect width="100%" height="100%" fill="#ffffff"/>',
        f'<text x="{pad_x}" y="22" font-family="sans-serif" font-size="15">Channel continuity, X against layer</text>',
    ]
    for index, channel in enumerate(channels):
        color = colors[index % len(colors)]
        parts.append(
            f'<text x="{pad_x}" y="{42 + 16 * index}" font-family="sans-serif" font-size="13" fill="{color}">'
            f'layers {channel["layers"][0]}-{channel["layers"][1]}, {channel["width_mm"]:.1f} column-mm</text>'
        )
        for row in channel["per_layer"]:
            parts.append(
                f'<rect x="{px(row["x_mm"][0]):.1f}" y="{py(row["layer"]):.1f}" '
                f'width="{max(1.2, px(row["x_mm"][1]) - px(row["x_mm"][0])):.1f}" height="1.3" fill="{color}"/>'
            )
    parts.append("</svg>")
    out.write_text("\n".join(parts))


def gap_count(path: Path) -> int:
    return sum(1 for line in path.read_text(errors="replace").splitlines() if line.startswith(";TYPE:Gap infill"))


def cura_bbox(path: Path) -> dict:
    layer = -1
    layers = set()
    xs, ys = [], []
    types = defaultdict(int)
    x = y = None
    for raw in path.read_text(errors="replace").splitlines():
        line = raw.strip()
        if line.startswith(";LAYER:"):
            layer = int(line.split(":", 1)[1])
            layers.add(layer)
            continue
        if line.startswith(";TYPE:"):
            types[line[6:].strip()] += 1
            continue
        if not line.startswith("G1") and not line.startswith("G0"):
            continue
        words = {}
        for token in line.split(";")[0].split():
            if token[:1] in "XYZEF" and len(token) > 1:
                try:
                    words[token[0]] = float(token[1:])
                except ValueError:
                    pass
        if "X" in words:
            x = words["X"]
            xs.append(x)
        if "Y" in words:
            y = words["Y"]
            ys.append(y)
    return {
        "layers": len(layers),
        "x_mm": [min(xs), max(xs)] if xs else None,
        "y_mm": [min(ys), max(ys)] if ys else None,
        "types": dict(types),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cand", type=Path, required=True)
    parser.add_argument("--pre29", type=Path, required=True)
    parser.add_argument("--live", type=Path, required=True)
    parser.add_argument("--cura", type=Path, required=True)
    parser.add_argument("--out-dir", type=Path, required=True)
    args = parser.parse_args()
    args.out_dir.mkdir(parents=True, exist_ok=True)
    cand = census(args.cand, undo=True)
    others = {
        "pre29": census(args.pre29, undo=False),
        "live": census(args.live, undo=False),
    }
    # Representative cross-section: the layer where the two longest channels both exist.
    long = sorted(cand["channels"], key=lambda item: -item["width_mm"])[:2]
    if len(long) >= 2:
        shared = set(range(long[0]["layers"][0], long[0]["layers"][1] + 1)) & set(
            range(long[1]["layers"][0], long[1]["layers"][1] + 1)
        )
        layer = sorted(shared)[len(shared) // 2] if shared else long[0]["layers"][0]
    else:
        layer = 200
    svg_cross(args.cand, args.out_dir / "channel_cross_section.svg", layer)
    # Rebuild per_layer for the figure from a second lightweight pass is already
    # inside census, but public components dropped per_layer. Draw from a
    # dedicated call.
    lines = args.cand.read_text(errors="replace").splitlines()
    stripped, _band = strip_band_insertions(lines)
    parsed = _parse_moves(stripped, reset_type=False)
    past = sorted({seg["layer"] for seg in parsed["segs"] if seg["layer"] > _BAND_LAST})
    hollow, _covered = scan_layers(group(parsed["segs"]), past)
    big = [item for item in hollow_components(hollow) if item["width_mm"] >= 20.0]
    svg_continuity(big, args.out_dir / "channel_continuity.svg")
    payload = {
        "candidate": cand,
        "pre29": {key: value for key, value in others["pre29"].items() if key != "channels"},
        "pre29_channels": others["pre29"]["channels"],
        "live": {key: value for key, value in others["live"].items() if key != "channels"},
        "live_channels": others["live"]["channels"],
        "gap_infill_lines": {
            "candidate": gap_count(args.cand),
            "pre29": gap_count(args.pre29),
            "live": gap_count(args.live),
        },
        "cura_reference": cura_bbox(args.cura),
        "cross_section_layer": layer,
        "locked_line_width_mm": LINE_MM,
    }
    (args.out_dir / "channel_cause.json").write_text(json.dumps(payload, indent=2) + "\n")
    print("cand hollow after 165", cand["hollow_after_layer_165_mm"], "before efix", cand["hollow_before_efix_mm"])
    print("agreement", cand["efix_column_agreement"])
    print("gap", payload["gap_infill_lines"])
    print("cura", payload["cura_reference"]["layers"], payload["cura_reference"]["x_mm"], payload["cura_reference"]["y_mm"])
    for label, block in (("cand", cand), ("pre29", others["pre29"]), ("live", others["live"])):
        print("==", label, "hollow", block["hollow_after_layer_165_mm"])
        for channel in block["channels"]:
            if channel["width_mm"] < 20:
                continue
            geo = channel["geometry"]
            print(
                channel["layers"],
                "mm",
                round(channel["width_mm"], 2),
                "air",
                [round(v, 2) for v in geo["air_p10_p50_p90"]],
                "fit",
                geo["columns_air_fits_1mm_bead"],
                "/",
                geo["columns"],
                "infill_d",
                None if not geo["infill_clearance_p10_p50_p90"] else [round(v, 2) for v in geo["infill_clearance_p10_p50_p90"]],
                "inner_d",
                None if not geo["inner_wall_clearance_p10_p50_p90"] else [round(v, 2) for v in geo["inner_wall_clearance_p10_p50_p90"]],
                "beside",
                geo["columns_with_infill_within_1_5mm"],
                "overlap",
                channel["continuity"]["overlap_ratio_p10_p50_p90"],
                "breaks",
                channel["continuity"]["layer_breaks"],
            )


if __name__ == "__main__":
    main()
