#!/usr/bin/env python3
"""Phase 0 measurements for continuous forefoot hollow repair.

Reads a reference ApexCore G-code and the OrthoCAD STL. Writes a JSON report.
Does not modify the G-code, the mesh, production code, or graders.

The production band insertion is stripped only in memory, so the hollow census
sees the same toolpaths ``_band_hollow_map`` saw. The file on disk is not written.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import struct
import sys
from collections import defaultdict
from pathlib import Path

import numpy as np
from shapely import make_valid, set_precision
from shapely.geometry import LineString, Point
from shapely.ops import polygonize, unary_union

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "scripts" / "g2b_heelmod"))

from postprocess_g2b import (  # noqa: E402
    FOREFOOT_LAYER_H,
    _band_capsule,
    _band_hollow_map,
    _band_y_at,
    _parse_moves,
)

SQRT2 = 1.41421356  # locked BELT_I_YY
X_CENTER = 140.0
FOREFOOT_FRACTION = 0.40
THICK_MM = 3.0
AIR_MM = 1.0
COVER_MM = 0.02
BIN_MM = 0.25
FLOW_CAP = 17.1
BAND_E_PER_MM = 0.18
BAND_FEED = 1560.0
# Frozen G7 on the seam-fuse artifact for this same candidate (run 45938047218).
G7 = {
    "result": "FAIL",
    "candidate_minutes": 91.29,
    "candidate_filament_mm": 28686.5,
    "pre29_minutes": 86.46,
    "pre29_filament_mm": 27008.2,
    "live_minutes": 98.2,
    "live_filament_mm": 26440.4,
    "time_vs_pre29_pct": 5.589,
    "filament_vs_pre29_pct": 6.214,
}


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def read_stl(path: Path) -> np.ndarray:
    data = path.read_bytes()
    if data[:5].lower() == b"solid" and b"\0" not in data[:80]:
        raise SystemExit(f"{path} looks like ASCII STL; this measurement expects binary")
    count = struct.unpack_from("<I", data, 80)[0]
    tris = np.empty((count, 3, 3), dtype=np.float64)
    for i in range(count):
        vals = struct.unpack_from("<12f", data, 84 + i * 50)
        tris[i, 0] = vals[3:6]
        tris[i, 1] = vals[6:9]
        tris[i, 2] = vals[9:12]
    return tris


def rotate_z(tris: np.ndarray, degrees: float) -> np.ndarray:
    rad = math.radians(degrees)
    c, s = math.cos(rad), math.sin(rad)
    out = tris.copy()
    x = tris[:, :, 0]
    y = tris[:, :, 1]
    out[:, :, 0] = x * c - y * s
    out[:, :, 1] = x * s + y * c
    return out


def place_rotation_only(tris: np.ndarray, degrees: float = 270.0, x_center: float = X_CENTER) -> np.ndarray:
    """Toe-first Z rotation, Y/Z min at 0, X centered. No pre-rotation Y negation.

    ``prepare_belt_stl`` negates Y before this rotation. That negation is an X
    mirror of this mesh about ``x_center`` (the preprocessor's own comment).
    Emitted ApexCore walls match this un-negated mesh, which is that mirror of
    the mesh the preprocessor writes.
    """
    out = rotate_z(tris, degrees)
    min_x = float(out[:, :, 0].min())
    min_y = float(out[:, :, 1].min())
    min_z = float(out[:, :, 2].min())
    width = float(out[:, :, 0].max()) - min_x
    out[:, :, 0] += x_center - width / 2.0 - min_x
    out[:, :, 1] -= min_y
    out[:, :, 2] -= min_z
    return out


def section_polygon(tris: np.ndarray, plane: float):
    """Section of the placed mesh on Y_model + Z_model = plane, in G-code XY.

    G-code X is model X. G-code Y is √2 * model Z, the locked inverse.
    """
    sval = tris[:, :, 1] + tris[:, :, 2] - plane
    lines = []
    for i in range(len(tris)):
        pts = []
        for a, b in ((0, 1), (1, 2), (2, 0)):
            sa = float(sval[i, a])
            sb = float(sval[i, b])
            if abs(sa) <= 1e-6 and abs(sb) <= 1e-6:
                continue
            if abs(sa) <= 1e-6:
                pts.append(tris[i, a])
            elif sa * sb < 0.0:
                t = sa / (sa - sb)
                pts.append(tris[i, a] + t * (tris[i, b] - tris[i, a]))
        uniq = []
        for p in pts:
            if not any(float(np.linalg.norm(p - q)) < 1e-4 for q in uniq):
                uniq.append(p)
        if len(uniq) != 2 or float(np.linalg.norm(uniq[0] - uniq[1])) <= 1e-8:
            continue
        a = (round(float(uniq[0][0]), 3), round(float(SQRT2 * uniq[0][2]), 3))
        b = (round(float(uniq[1][0]), 3), round(float(SQRT2 * uniq[1][2]), 3))
        if a != b:
            lines.append(LineString([a, b]))
    if not lines:
        return None
    polys = [p for p in polygonize(set_precision(unary_union(lines), 1e-4)) if p.area > 1.0]
    if not polys:
        return None
    poly = max(polys, key=lambda p: p.area)
    if not poly.is_valid:
        poly = make_valid(poly)
    return poly


def plantar_axis(tris: np.ndarray, z_max: float = 0.50) -> dict:
    """Long axis from the plantar contact, length from the whole foot.

    The direction is the first principal axis of vertices with model Z <= 0.50,
    pointed so it increases toward +Y (heel, after the toe-first placement).
    Station 0 is the toe extremity of the whole mesh on that axis, and the
    length is the heel extremity minus that toe. The raised heel and the toe
    tip are not in the Z <= 0.50 set, so the contact patch alone is shorter
    than the anatomical toe-to-heel length.
    """
    mask = tris[:, :, 2] <= z_max
    planted = tris[mask]
    if len(planted) < 10:
        raise SystemExit("too few plantar vertices for an axis")
    planted_xy = planted.reshape(-1, 3)[:, :2]
    center = planted_xy.mean(axis=0)
    centered = planted_xy - center
    _vals, vecs = np.linalg.eigh(centered.T @ centered)
    axis = vecs[:, -1]
    if axis[1] < 0.0:
        axis = -axis
    all_xy = tris.reshape(-1, 3)[:, :2]
    proj = (all_xy - center) @ axis
    toe = float(proj.min())
    heel = float(proj.max())
    length = heel - toe
    i_toe = int(np.argmin(proj))
    i_heel = int(np.argmax(proj))
    contact = (planted_xy - center) @ axis
    return {
        "center_xy": [float(center[0]), float(center[1])],
        "axis_xy": [float(axis[0]), float(axis[1])],
        "angle_from_plus_y_deg": float(math.degrees(math.atan2(axis[0], axis[1]))),
        "length_mm": length,
        "limit_mm": FOREFOOT_FRACTION * length,
        "contact_span_mm": float(contact.max() - contact.min()),
        "toe_xy": [float(all_xy[i_toe, 0]), float(all_xy[i_toe, 1])],
        "heel_xy": [float(all_xy[i_heel, 0]), float(all_xy[i_heel, 1])],
        "n_plantar_vertices": int(len(planted_xy)),
        "length_definition": (
            "whole-mesh projection onto the PCA axis of vertices with Z<=0.50; "
            "station 0 is the toe extremity"
        ),
        "_center": center,
        "_axis": axis,
        "_toe": toe,
    }


def station_of(axis: dict, x_m: float, y_m: float) -> float:
    d = np.array([x_m, y_m]) - axis["_center"]
    return float(d @ axis["_axis"] - axis["_toe"])


def model_yz(z_layer: float, y_gcode: float) -> tuple[float, float]:
    z_m = y_gcode / SQRT2
    y_m = z_layer - z_m
    return y_m, z_m


def strip_band_insertions(lines: list[str]) -> tuple[list[str], list[int]]:
    """Drop the in-memory band blocks. They are the layer suffix that restores state.

    ``_band_block`` ends every insertion with ``G1 F``, ``;TYPE:``, ``;WIDTH:``
    and starts it with ``;TYPE:Sparse infill`` / ``;WIDTH:1``. Original layers
    do not end that way.
    """
    starts = [i for i, line in enumerate(lines) if line.startswith(";LAYER_CHANGE")]
    bounds = starts + [len(lines)]
    drop: set[int] = set()
    stripped: list[int] = []
    for lay in range(len(starts)):
        a, b = bounds[lay] + 1, bounds[lay + 1]
        chunk = lines[a:b]
        rel = _band_suffix_start(chunk)
        if rel is None:
            continue
        for k in range(a + rel, b):
            drop.add(k)
        stripped.append(lay)
    kept = [line for i, line in enumerate(lines) if i not in drop]
    return kept, stripped


def _band_suffix_start(chunk: list[str]) -> int | None:
    idx = [i for i, line in enumerate(chunk) if line.strip()]
    if len(idx) < 4:
        return None
    last = [chunk[i].strip() for i in idx[-3:]]
    if not (last[0].startswith("G1 F") and "X" not in last[0] and "Y" not in last[0]):
        return None
    if not last[1].startswith(";TYPE:"):
        return None
    if not last[2].startswith(";WIDTH:"):
        return None
    start = None
    for i in range(len(chunk) - 1, -1, -1):
        if chunk[i].strip() != ";TYPE:Sparse infill":
            continue
        j = i + 1
        while j < len(chunk) and not chunk[j].strip():
            j += 1
        if j < len(chunk) and chunk[j].strip() == ";WIDTH:1":
            start = i
            break
    if start is None:
        return None
    ratios = []
    x = y = None
    # Position is not known at the block start; ratios use each move's own XY pair
    # only when both endpoints were seen inside the block. The first extrude of a
    # path still has a previous travel target inside the block.
    for line in chunk[start:]:
        body = line.strip().split(";", 1)[0]
        if not body.startswith("G1") and not body.startswith("G0"):
            continue
        words = dict(_words(body))
        nx = float(words["X"]) if "X" in words else x
        ny = float(words["Y"]) if "Y" in words else y
        de = float(words["E"]) if "E" in words else 0.0
        if x is not None and y is not None and nx is not None and ny is not None and de > 1e-9:
            length = math.hypot(nx - x, ny - y)
            if length > 0.05:
                ratios.append(de / length)
        if nx is not None and ny is not None:
            x, y = nx, ny
    if len(ratios) < 3:
        return None
    med = float(np.median(ratios))
    if abs(med - BAND_E_PER_MM) > 0.01:
        return None
    return start


def _words(body: str):
    import re

    return re.findall(r"([XYZEF])([+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?)", body)


def layer_z_map(lines: list[str]) -> dict[int, float]:
    layer = -1
    out: dict[int, float] = {}
    for line in lines:
        raw = line.strip()
        if raw.startswith(";LAYER_CHANGE"):
            layer += 1
            continue
        if raw.startswith(";Z:") and layer not in out:
            try:
                out[layer] = float(raw[3:])
            except ValueError:
                pass
    return out


def classify_columns(group: list[dict], bin_mm: float = BIN_MM) -> tuple[list[dict], list[dict]]:
    """Hollow columns, and thick columns whose air is crossed by non-skin extrusion.

    The second list is the intentional sparse-infill case: the section meets the
    same thickness and air tests, and a non-skin bead overlaps the air by more
    than 0.02 mm. Polygon area of the complement does not separate the two.
    """
    skin = [s for s in group if s["kind"] == "skin"]
    other = [s for s in group if s["kind"] != "skin"]
    if len(skin) < 2:
        return [], []
    xs = [v for s in skin for v in (s["x0"], s["x1"])]
    b0 = int(math.floor((min(xs) - 2.0) / bin_mm))
    b1 = int(math.floor((max(xs) + 2.0) / bin_mm))
    hollow, covered_rows = [], []
    for binn in range(b0, b1 + 1):
        x = (binn + 0.5) * bin_mm
        hits = []
        for seg in skin:
            y = _band_y_at(seg["x0"], seg["y0"], seg["x1"], seg["y1"], x)
            if y is None:
                continue
            radius = seg["w"] * 0.5
            hits.append((y - radius, y + radius, y))
        if len(hits) < 2:
            continue
        lo_y = min(h[2] for h in hits)
        hi_y = max(h[2] for h in hits)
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
        if thickness < THICK_MM or air <= AIR_MM:
            continue
        is_covered = False
        for seg in other:
            for lo, hi in _band_capsule(seg["x0"], seg["y0"], seg["x1"], seg["y1"], seg["w"] * 0.5, x):
                if min(hi, dlow) - max(lo, phigh) > COVER_MM:
                    is_covered = True
                    break
            if is_covered:
                break
        row = {
            "bin": binn,
            "x": x,
            "plow": plow,
            "phigh": phigh,
            "dlow": dlow,
            "dhigh": dhigh,
            "thickness": thickness,
            "air": air,
        }
        if is_covered:
            covered_rows.append(row)
        else:
            hollow.append(row)
    return hollow, covered_rows


def hollow_columns(group: list[dict], bin_mm: float = BIN_MM) -> list[dict]:
    hollow, _covered = classify_columns(group, bin_mm)
    return hollow


def y_at_station(axis: dict, z_layer: float, x: float, station: float) -> float:
    """G-code Y whose model point (x, Y) lies on the given station."""
    cx, cy = axis["_center"]
    ax, ay = float(axis["_axis"][0]), float(axis["_axis"][1])
    numer = (x - cx) * ax + (z_layer - cy) * ay - axis["_toe"] - station
    return numer / (ay / SQRT2)


def authorized_open_air(col: dict, axis: dict, z_layer: float) -> float:
    """Height of the hollow air that lies on the toe side of the 40% station.

    Higher gcode Y is more toe-ward, because model Y = layer Z - Y_gcode/√2.
    """
    y_cut = y_at_station(axis, z_layer, col["x"], axis["limit_mm"])
    y0 = max(col["phigh"], y_cut)
    air = col["dlow"] - y0
    outer = col["dhigh"] - max(col["plow"], y_cut)
    if air <= AIR_MM or outer < THICK_MM:
        return 0.0
    return air


def authorize(cols: list[dict], axis: dict, z_layer: float) -> tuple[list[dict], list[dict]]:
    """A column is inside the forefoot only when the whole outer chord is."""
    inside, straddling = [], []
    limit = axis["limit_mm"]
    for col in cols:
        stations = []
        for y_g in (col["plow"], col["phigh"], col["dlow"], col["dhigh"]):
            y_m, _z_m = model_yz(z_layer, y_g)
            stations.append(station_of(axis, col["x"], y_m))
        col = dict(col)
        col["station_min"] = min(stations)
        col["station_max"] = max(stations)
        if col["station_max"] <= limit:
            inside.append(col)
        elif col["station_min"] <= limit:
            straddling.append(col)
    return inside, straddling


def registration(tris: np.ndarray, segs: list[dict], z_of: dict[int, float], layers: list[int]) -> list[dict]:
    by = defaultdict(list)
    for seg in segs:
        if seg["kind"] == "skin" and seg["layer"] in layers:
            by[seg["layer"]].append((seg["x1"], seg["y1"], seg["w"]))
    rows = []
    for lay in layers:
        if lay not in z_of or lay not in by:
            continue
        poly = section_polygon(tris, z_of[lay])
        if poly is None:
            rows.append({"layer": lay, "z": z_of[lay], "polygon": False})
            continue
        samples = by[lay]
        if len(samples) > 80:
            step = max(1, len(samples) // 80)
            samples = samples[::step]
        dist = []
        inside = 0
        for x, y, _w in samples:
            p = Point(x, y)
            d = poly.boundary.distance(p)
            dist.append(d)
            if poly.covers(p):
                inside += 1
        arr = np.array(dist)
        rows.append(
            {
                "layer": lay,
                "z": z_of[lay],
                "n": len(samples),
                "median_mm": float(np.median(arr)),
                "p95_mm": float(np.quantile(arr, 0.95)),
                "max_mm": float(arr.max()),
                "inside": inside,
                "area_mm2": float(poly.area),
            }
        )
    return rows


def bead_width(e_per_mm: float, area: float) -> float:
    corner = FOREFOOT_LAYER_H * (1.0 - math.pi / 4.0)
    return e_per_mm * area / FOREFOOT_LAYER_H + corner


def volumetric_flow(width: float, feed: float) -> float:
    corner = FOREFOOT_LAYER_H * (1.0 - math.pi / 4.0)
    return (width - corner) * FOREFOOT_LAYER_H * (feed / 60.0)


def repair_runs(cols: list[dict]) -> list[list[dict]]:
    if not cols:
        return []
    ordered = sorted(cols, key=lambda c: c["bin"])
    runs = [[ordered[0]]]
    for col in ordered[1:]:
        if col["bin"] == runs[-1][-1]["bin"] + 1:
            runs[-1].append(col)
        else:
            runs.append([col])
    return runs


def footprint_union(segs: list[dict]):
    parts = []
    for seg in segs:
        length = math.hypot(seg["x1"] - seg["x0"], seg["y1"] - seg["y0"])
        if length < 1e-6:
            parts.append(Point(seg["x0"], seg["y0"]).buffer(seg["w"] * 0.5, quad_segs=2))
        else:
            parts.append(
                LineString([(seg["x0"], seg["y0"]), (seg["x1"], seg["y1"])]).buffer(
                    seg["w"] * 0.5, cap_style="round", join_style="round", quad_segs=2
                )
            )
    if not parts:
        return None
    return unary_union(parts)


def analyze_layer_polygons(tris, z_layer, group, axis, band_width: float) -> dict:
    poly = section_polygon(tris, z_layer)
    if poly is None:
        return {"polygon": False}
    skin = [s for s in group if s["kind"] == "skin"]
    other = [s for s in group if s["kind"] != "skin"]
    all_segs = skin + other
    solid = footprint_union(all_segs)
    infill = footprint_union(other)
    voids = poly.difference(solid) if solid is not None else poly
    if not voids.is_valid:
        voids = make_valid(voids)
    voids = voids.buffer(0)
    r_infill = poly.difference(infill) if infill is not None else poly
    if not r_infill.is_valid:
        r_infill = make_valid(r_infill)

    cols, covered_cols = classify_columns(group, BIN_MM)
    inside, straddling = authorize(cols, axis, z_layer)

    # Points are taken inside the open air interval, not anywhere in P.
    # A gyroid cell center can be millimetres from the nearest bead while the
    # vertical chord through that cell still intersects a bead.
    def farthest_in_gap(columns: list[dict], limit_n: int = 40) -> dict | None:
        if infill is None or not columns:
            return None
        step = max(1, len(columns) // limit_n)
        best = None
        for col in columns[::step]:
            y = col["phigh"] + 0.15
            while y < col["dlow"] - 0.05:
                dist = float(infill.distance(Point(col["x"], y)))
                if best is None or dist > best["dist_to_nonskin_mm"]:
                    best = {
                        "x": col["x"],
                        "y": y,
                        "dist_to_nonskin_mm": dist,
                        "air_mm": col["air"],
                        "thickness_mm": col["thickness"],
                    }
                y += 0.25
        return best

    far_covered = farthest_in_gap(covered_cols)
    far_hollow = farthest_in_gap(cols)

    runs = repair_runs(inside)
    paths = []
    for run in runs:
        pts = [(c["x"], 0.5 * (c["phigh"] + c["dlow"])) for c in run]
        if len(pts) == 1:
            x, y = pts[0]
            pts = [(x - 0.1, y), (x + 0.1, y)]
        line = LineString(pts)
        center_clear = float(line.distance(poly.boundary)) if poly.covers(line) else -float(line.distance(poly))
        length = float(line.length)
        airs = [c["air"] for c in run]
        paths.append(
            {
                "n_columns": len(run),
                "length_mm": length,
                "covers": bool(poly.covers(line)),
                "centerline_clearance_mm": center_clear,
                "bead_clearance_mm": center_clear - band_width * 0.5,
                "min_air_mm": min(airs),
                "press_into_skin_mm": max(0.0, band_width * 0.5 - 0.5 * min(airs)),
            }
        )
    return {
        "polygon": True,
        "area_mm2": float(poly.area),
        "void_area_mm2": float(voids.area),
        "p_minus_nonskin_area_mm2": float(r_infill.area),
        "n_hollow_columns": len(cols),
        "hollow_mm": len(cols) * BIN_MM,
        "covered_thick_mm": len(covered_cols) * BIN_MM,
        "forefoot_hollow_mm": len(inside) * BIN_MM,
        "straddling_mm": len(straddling) * BIN_MM,
        "farthest_covered_void_point": far_covered,
        "farthest_hollow_point": far_hollow,
        "repair_paths": paths,
    }


def summarize_columns(cols_by_layer: dict[int, list[dict]]) -> dict:
    n = sum(len(v) for v in cols_by_layer.values())
    return {
        "layers": len(cols_by_layer),
        "columns": n,
        "mm": n * BIN_MM,
        "per_layer_mm": {str(k): len(v) * BIN_MM for k, v in sorted(cols_by_layer.items())},
    }


def insole_axis(path: Path) -> dict:
    tris = place_rotation_only(read_stl(path))
    axis = plantar_axis(tris, z_max=0.50)
    spans = {
        "x_mm": float(tris[:, :, 0].max() - tris[:, :, 0].min()),
        "y_mm": float(tris[:, :, 1].max() - tris[:, :, 1].min()),
        "z_mm": float(tris[:, :, 2].max() - tris[:, :, 2].min()),
        "triangles": int(len(tris)),
    }
    public = {k: v for k, v in axis.items() if not k.startswith("_")}
    public["placed_spans"] = spans
    public["anatomical"] = False
    public["reason"] = (
        "insole_sample.stl is a rectangular box (12 triangles in the source file). "
        "PCA on its plantar face is the long side of that box, not a toe-to-heel axis. "
        "No anatomical forefoot is defined, so the 40% rule is not applied to it."
    )
    return public


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--gcode", type=Path, required=True)
    parser.add_argument("--stl", type=Path, required=True)
    parser.add_argument("--insole", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()

    raw_lines = args.gcode.read_text(errors="replace").splitlines()
    z_of = layer_z_map(raw_lines)
    stripped, stripped_layers = strip_band_insertions(raw_lines)
    parsed = _parse_moves(stripped, reset_type=False)
    segs = parsed["segs"]
    by_layer: dict[int, list[dict]] = defaultdict(list)
    for seg in segs:
        by_layer[seg["layer"]].append(seg)

    # The production function only looks at 156-165. It must agree with the copy.
    production = _band_hollow_map(segs)
    prod_counts = {lay: len(cols) for lay, cols in sorted(production.items())}
    mine_band = {lay: hollow_columns(by_layer[lay]) for lay in range(156, 166) if lay in by_layer}
    mine_counts = {lay: len(cols) for lay, cols in mine_band.items() if cols}
    if prod_counts != mine_counts:
        raise SystemExit(f"column replica disagrees with _band_hollow_map:\n{prod_counts}\n{mine_counts}")

    tris = place_rotation_only(read_stl(args.stl))
    axis = plantar_axis(tris)
    limit = axis["limit_mm"]

    all_hollow: dict[int, list[dict]] = {}
    covered_thick: dict[int, list[dict]] = {}
    forefoot: dict[int, list[dict]] = {}
    straddling: dict[int, list[dict]] = {}
    partial_outside: dict[int, list[dict]] = {}
    partial_inside: dict[int, list[dict]] = {}
    for lay, group in by_layer.items():
        cols, covered = classify_columns(group)
        if cols:
            all_hollow[lay] = cols
        if covered:
            covered_thick[lay] = covered
        z = z_of.get(lay)
        if z is None or not cols:
            continue
        inside, boundary = authorize(cols, axis, z)
        if inside:
            forefoot[lay] = inside
        if boundary:
            straddling[lay] = boundary
            kept = []
            for col in boundary:
                if authorized_open_air(col, axis, z) > AIR_MM:
                    kept.append(col)
            if not kept:
                continue
            if 156 <= lay <= 165:
                partial_inside[lay] = kept
            else:
                partial_outside[lay] = kept

    # Thickness census on a 2 mm X grid, skin centerlines only, for the record
    # of where the section is thick but already covered. Sampled, not the hollow test.
    thick_covered_layers = []
    for lay, group in by_layer.items():
        skin = [s for s in group if s["kind"] == "skin"]
        if len(skin) < 2:
            continue
        xs = [v for s in skin for v in (s["x0"], s["x1"])]
        peak = 0.0
        x = min(xs)
        while x <= max(xs):
            hits = []
            for seg in skin:
                y = _band_y_at(seg["x0"], seg["y0"], seg["x1"], seg["y1"], x)
                if y is not None:
                    hits.append(y)
            if len(hits) >= 2:
                peak = max(peak, max(hits) - min(hits))
            x += 2.0
        if peak >= THICK_MM and lay not in all_hollow:
            thick_covered_layers.append(lay)

    band_only = {lay: cols for lay, cols in all_hollow.items() if 156 <= lay <= 165}
    outside_band = {lay: cols for lay, cols in all_hollow.items() if lay < 156 or lay > 165}
    forefoot_outside = {lay: cols for lay, cols in forefoot.items() if lay < 156 or lay > 165}
    forefoot_in_band = {lay: cols for lay, cols in forefoot.items() if 156 <= lay <= 165}

    # Finer bins where the forefoot decision is made, to measure grid aliasing.
    fine = {}
    fine_layers = sorted(set(band_only) | set(forefoot) | set(straddling))
    for lay in fine_layers:
        fine_cols = hollow_columns(by_layer[lay], 0.05)
        fine[str(lay)] = {
            "mm_at_0.05": len(fine_cols) * 0.05,
            "mm_at_0.25": len(all_hollow[lay]) * BIN_MM,
        }

    vertical_skin = sum(1 for s in segs if s["kind"] == "skin" and abs(s["x1"] - s["x0"]) < 1e-9)
    steep_skin = sum(1 for s in segs if s["kind"] == "skin" and s["L"] > 1e-6 and abs(s["x1"] - s["x0"]) / s["L"] < 0.25)

    area = parsed["area"]
    width = bead_width(BAND_E_PER_MM, area)
    flow = volumetric_flow(width, BAND_FEED)

    # Polygon evidence: registration, one band hollow layer, one thick covered layer.
    reg_layers = [20, 40, 80, 120, 160, 200, 300, 400]
    reg = registration(tris, segs, z_of, [lay for lay in reg_layers if lay in z_of])
    hollow_example = max(forefoot, key=lambda lay: len(forefoot[lay])) if forefoot else None
    gyroid_layer = max(covered_thick, key=lambda lay: len(covered_thick[lay])) if covered_thick else None

    polygon_reports = {}
    for label, lay in (("hollow_layer", hollow_example), ("gyroid_layer", gyroid_layer)):
        if lay is None or lay not in z_of:
            continue
        polygon_reports[label] = {"layer": lay, "z": z_of[lay], **analyze_layer_polygons(tris, z_of[lay], by_layer[lay], axis, width)}

    forefoot_mm = sum(len(v) for v in forefoot.values()) * BIN_MM
    forefoot_outside_mm = sum(len(v) for v in forefoot_outside.values()) * BIN_MM
    repair_mm = forefoot_mm  # continuous method would fill the authorized hollow columns
    added_filament = BAND_E_PER_MM * repair_mm
    added_minutes = (repair_mm / (BAND_FEED / 60.0)) / 60.0
    pre29_cap_filament = G7["pre29_filament_mm"] * 1.02
    pre29_cap_minutes = G7["pre29_minutes"] * 1.02

    # Where the 40% station falls on the belt, using the plantar Y of the axis.
    # Station is nearly model Y. The belt plane at the sole is Zg ≈ Y_model when Z_model ≈ 0.
    center = axis["_center"]
    direction = axis["_axis"]
    toe = axis["_toe"]
    # Point at station = limit along the axis, X free. Use the axis point itself.
    point = center + direction * (toe + limit)
    sole_zg = float(point[1])  # Y_model, sole Z≈0, plane Y+Z
    forefoot_layers = sorted(lay for lay, z in z_of.items() if z <= sole_zg + 1e-6)
    last_forefoot_layer = forefoot_layers[-1] if forefoot_layers else None

    public_axis = {k: v for k, v in axis.items() if not k.startswith("_")}
    public_axis["sole_plane_at_40pct_mm"] = sole_zg
    public_axis["last_layer_whose_z_is_at_or_under_40pct"] = last_forefoot_layer
    public_axis["z_of_that_layer"] = z_of.get(last_forefoot_layer) if last_forefoot_layer is not None else None

    report = {
        "baseline_sha": "97f117af1c48e94cf9403e0ee113abe0391ceed0",
        "gcode": {
            "path": str(args.gcode),
            "sha256": sha256(args.gcode),
            "bytes": args.gcode.stat().st_size,
            "layers": len(z_of),
            "provenance": {
                "workflow_run": 45938047218,
                "head": "97f117af1c48e94cf9403e0ee113abe0391ceed0",
                "artifact": "cand-apex-core-gcode",
                "note": "CI response headers on this file: apex_core, wall_loops 1, infill 26%, toe_first. The locked profile records wall_loops 2.",
            },
        },
        "stl_sha256": sha256(args.stl),
        "band_blocks_stripped_in_memory": stripped_layers,
        "production_band_columns_match": True,
        "anatomy": public_axis,
        "registration_outer_wall_to_section": reg,
        "hollow_predicate": {
            "thickness_outer_edge_mm": THICK_MM,
            "air_between_inner_faces_mm": AIR_MM,
            "cover_overlap_mm": COVER_MM,
            "bin_mm": BIN_MM,
            "vertical_skin_segments_missed_by_y_at": vertical_skin,
            "steep_skin_segments_cos_under_0.25": steep_skin,
        },
        "all_layers_hollow": summarize_columns(all_hollow),
        "band_window_156_165": summarize_columns(band_only),
        "outside_band_window": summarize_columns(outside_band),
        "anatomical_forefoot_hollow": summarize_columns(forefoot),
        "anatomical_forefoot_inside_band": summarize_columns(forefoot_in_band),
        "anatomical_forefoot_outside_band": summarize_columns(forefoot_outside),
        "boundary_straddling_not_authorized": summarize_columns(straddling),
        "straddle_subgap_still_meeting_tests_inside_band": summarize_columns(partial_inside),
        "straddle_subgap_still_meeting_tests_outside_band": summarize_columns(partial_outside),
        "covered_thick_columns": summarize_columns(covered_thick),
        "fine_bin_vs_quarter_mm": fine,
        "thick_but_covered_layer_count": len(thick_covered_layers),
        "polygon_layers": polygon_reports,
        "repair_constants": {
            "filament_area_mm2": area,
            "band_width_mm": width,
            "band_flow_mm3_s": flow,
            "flow_cap_mm3_s": FLOW_CAP,
            "under_cap": flow <= FLOW_CAP,
            "authorized_hollow_mm": forefoot_mm,
            "added_filament_mm_if_e_per_mm_0.18": added_filament,
            "added_minutes_at_f1560": added_minutes,
        },
        "g7_already_failed": {
            **G7,
            "pre29_filament_cap_mm": pre29_cap_filament,
            "pre29_time_cap_min": pre29_cap_minutes,
            "candidate_filament_over_cap_mm": G7["candidate_filament_mm"] - pre29_cap_filament,
            "candidate_time_over_cap_min": G7["candidate_minutes"] - pre29_cap_minutes,
        },
        "insole_sample": insole_axis(args.insole),
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, indent=2) + "\n")
    print(f"wrote {args.out}")
    print("stripped layers", stripped_layers)
    print("band mm", report["band_window_156_165"]["mm"], "columns", report["band_window_156_165"]["columns"])
    print("outside band mm", report["outside_band_window"]["mm"], "layers", report["outside_band_window"]["layers"])
    print("forefoot mm", forefoot_mm, "of which outside band", forefoot_outside_mm)
    print("straddling mm", report["boundary_straddling_not_authorized"]["mm"])
    print("partial outside band mm", report["straddle_subgap_still_meeting_tests_outside_band"]["mm"])
    print("partial inside band mm", report["straddle_subgap_still_meeting_tests_inside_band"]["mm"])
    print("covered thick mm", report["covered_thick_columns"]["mm"], "gyroid layer", gyroid_layer, "hollow example", hollow_example)
    print("40% length", public_axis["length_mm"], "limit", limit, "sole Z", sole_zg, "layer", last_forefoot_layer)
    print("flow", flow, "width", width)
    print("vertical skin", vertical_skin, "steep", steep_skin)


if __name__ == "__main__":
    main()
