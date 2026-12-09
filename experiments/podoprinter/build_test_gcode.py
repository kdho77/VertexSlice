#!/usr/bin/env python3
"""Outline-only geometry for the dialect. Not a production test print.

The production Apex V2 slice is a 1.0 mm nozzle and 1.0 mm line widths.
PodoPrinter SOLE is a 1.2 mm nozzle. Those production moves cannot be reused,
and this script must not be used to invent a replacement toolpath.

The source mesh is validation/test_models/orthocad_sample_top_insole.stl.
Placement uses the shared orient step (toe-first, X centered on 75, no scale).
Each belt station is the mesh cross-section at that Y. Machine coordinates:

    X = model X
    Y = model Z / sin(45°)
    Z = model Y

The wall is one outer loop. ApexLight's second wall, gyroid infill, and the
factory 2.0 mm infill width are not in these files. Orca is not required.
"""
from __future__ import annotations

import hashlib
import json
import math
import sys
from collections import defaultdict
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "validation"))

from server.printers.dialect import adapt_podoprinter_gcode, measure_belt_length_mm  # noqa: E402
from server.printers.nozzle_math import (  # noqa: E402
    APEXCORE_BELT_C,
    APEXCORE_LAYER_HEIGHT_MM,
    APEXCORE_NOZZLE_C,
    APEXCORE_OUTER_E_PER_MM,
    APEXCORE_OUTER_MM_S,
    APEXLIGHT_BELT_C,
    APEXLIGHT_FLOW_RATIO,
    APEXLIGHT_LAYER_HEIGHT_MM,
    APEXLIGHT_NOZZLE_C,
    APEXLIGHT_OUTER_E_PER_MM,
    APEXLIGHT_OUTER_MM_S,
    belt_step_mm,
    gantry_y_mm,
    scaled_e_per_mm,
    scaled_line_width_mm,
)
from server.printers.registry import PODOPRINTER_SOLE  # noqa: E402
from validation.stl_preprocess import _read_triangles, prepare_orthocad_insole_stl  # noqa: E402

FIXTURE = REPO / "validation/test_models/orthocad_sample_top_insole.stl"
OUT_DIR = REPO / "experiments/podoprinter"
OBJECT_NAME = "orthocad_sample_top_insole.stl"


def _fmt(value: float, places: int = 3) -> str:
    text = f"{value:.{places}f}"
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    if text in {"", "-0"}:
        return "0"
    return text


def _sections(tris: list, y0: float, y1: float, step: float) -> list[tuple[float, list[tuple[float, float]]]]:
    buckets: dict[int, list] = defaultdict(list)
    for tri in tris:
        ys = [p[1] for p in tri]
        lo, hi = min(ys), max(ys)
        if hi - lo < 1e-9:
            continue
        for bucket in range(math.floor(lo), math.floor(hi) + 1):
            buckets[bucket].append(tri)
    stations: list[tuple[float, list[tuple[float, float]]]] = []
    y = y0
    while y <= y1 + 1e-9:
        loop = _loop_at(buckets, y)
        if loop is not None:
            stations.append((y, loop))
        y += step
    return stations


def _loop_at(buckets: dict[int, list], y: float) -> list[tuple[float, float]] | None:
    segments: list[tuple[tuple[float, float], tuple[float, float]]] = []
    seen: set[int] = set()
    for bucket in (math.floor(y) - 1, math.floor(y), math.floor(y) + 1):
        for tri in buckets.get(bucket, []):
            ident = id(tri)
            if ident in seen:
                continue
            seen.add(ident)
            hits: list[tuple[float, float]] = []
            for i in range(3):
                a = tri[i]
                b = tri[(i + 1) % 3]
                ya, yb = a[1], b[1]
                if (ya - y) * (yb - y) > 0:
                    continue
                span = yb - ya
                if abs(span) < 1e-12:
                    continue
                t = (y - ya) / span
                if t < -1e-6 or t > 1 + 1e-6:
                    continue
                t = min(1.0, max(0.0, t))
                hits.append((a[0] + (b[0] - a[0]) * t, a[2] + (b[2] - a[2]) * t))
            if len(hits) >= 2:
                segments.append((hits[0], hits[1]))
    return _chain(segments)


def _chain(segments: list[tuple[tuple[float, float], tuple[float, float]]]) -> list[tuple[float, float]] | None:
    def key(point: tuple[float, float]) -> tuple[int, int]:
        return (round(point[0] * 20), round(point[1] * 20))

    adj: dict[tuple[int, int], list[tuple[int, int]]] = defaultdict(list)
    for a, b in segments:
        ka, kb = key(a), key(b)
        if ka == kb:
            continue
        if kb not in adj[ka]:
            adj[ka].append(kb)
        if ka not in adj[kb]:
            adj[kb].append(ka)
    if not adj:
        return None
    start = min(adj)
    loop = [start]
    prev = None
    current = start
    guard = 0
    while guard < 100000:
        guard += 1
        nxt = None
        for candidate in adj[current]:
            if candidate != prev:
                nxt = candidate
                break
        if nxt is None:
            break
        if nxt == start and len(loop) > 2:
            break
        loop.append(nxt)
        prev, current = current, nxt
    if len(loop) < 8:
        return None
    points = [(p[0] / 20.0, p[1] / 20.0) for p in loop]
    kept = [points[0]]
    for point in points[1:]:
        if math.dist(kept[-1], point) >= 0.4:
            kept.append(point)
    if math.dist(kept[-1], kept[0]) > 1e-6:
        kept.append(kept[0])
    return kept if len(kept) >= 4 else None


def _engine_text(material: str, stations, e_per_mm: float, speed_mm_s: float, layer_mm: float, step: float, width: float) -> tuple[str, float]:
    lines = [
        f"; podo-material: {material}",
        f"; podo-layer-mm: {layer_mm:.5f}",
        f"; podo-belt-step-mm: {step:.5f}",
        f"; podo-width-mm: {width:.5f}",
        f"; podo-e-per-mm: {e_per_mm:.5f}",
        "; podo-review: one outer wall of the placed left insole. No second wall, no gyroid.",
        "M83",
        ";LAYER_CHANGE",
        f"; printing object {OBJECT_NAME} id:1 copy 0",
    ]
    filament = 0.0
    seconds = 0.0
    travel_mm_s = 50.0
    last = None
    for index, (belt_y, loop) in enumerate(stations):
        if index:
            lines.append(";LAYER_CHANGE")
        lines.append(f";TYPE:Outer wall")
        machine = [(x, gantry_y_mm(z), belt_y) for x, z in loop]
        for point in machine:
            if last is None:
                lines.append(f"G1 X{_fmt(point[0])} Y{_fmt(point[1])} Z{_fmt(point[2])} F{_fmt(travel_mm_s * 60, 0)}")
                last = point
                continue
            path = math.dist(last, point)
            extruding = abs(point[2] - last[2]) < 1e-6
            if extruding and path > 0:
                de = e_per_mm * path
                rate = e_per_mm * speed_mm_s
                feed = speed_mm_s
                if rate > PODOPRINTER_SOLE.max_extrusion_mm_s:
                    feed = PODOPRINTER_SOLE.max_extrusion_mm_s / e_per_mm
                lines.append(
                    f"G1 X{_fmt(point[0])} Y{_fmt(point[1])} Z{_fmt(point[2])} E{_fmt(de, 5)} F{_fmt(feed * 60, 0)}"
                )
                filament += de
                seconds += path / feed
            else:
                lines.append(
                    f"G1 X{_fmt(point[0])} Y{_fmt(point[1])} Z{_fmt(point[2])} F{_fmt(travel_mm_s * 60, 0)}"
                )
                seconds += path / travel_mm_s if path else 0.0
            last = point
    lines.append(f"; stop printing object {OBJECT_NAME} id:1 copy 0")
    lines.append(f"; estimated printing time (normal mode) = {_clock(seconds)}")
    lines.append(f"; filament used [mm] = {filament:.2f}")
    return "\n".join(lines) + "\n", seconds


def _clock(seconds: float) -> str:
    total = int(round(seconds))
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours:
        return f"{hours}h {minutes}m {secs}s"
    if minutes:
        return f"{minutes}m {secs}s"
    return f"{secs}s"


def build(material: str) -> dict:
    if material == "apex_core":
        layer = APEXCORE_LAYER_HEIGHT_MM
        e_mm = scaled_e_per_mm(APEXCORE_OUTER_E_PER_MM)
        speed = APEXCORE_OUTER_MM_S
        nozzle = APEXCORE_NOZZLE_C
        belt = APEXCORE_BELT_C
        name = "ApexCore"
        filename = "ApexCore_PodoPrinter_Test_L.gcode"
    elif material == "apex_light":
        layer = APEXLIGHT_LAYER_HEIGHT_MM
        e_mm = scaled_e_per_mm(APEXLIGHT_OUTER_E_PER_MM)
        speed = APEXLIGHT_OUTER_MM_S
        nozzle = APEXLIGHT_NOZZLE_C
        belt = APEXLIGHT_BELT_C
        name = "ApexLight"
        filename = "ApexLight_PodoPrinter_Test_L.gcode"
    else:
        raise SystemExit(material)
    width = scaled_line_width_mm(1.0)
    step = belt_step_mm(layer)
    placed, meta = prepare_orthocad_insole_stl(
        FIXTURE,
        bed_width_x_mm=PODOPRINTER_SOLE.x_max - PODOPRINTER_SOLE.x_min,
        x_center_mm=PODOPRINTER_SOLE.x_center,
        print_direction="toe_first",
    )
    tris = _read_triangles(placed)
    length = measure_belt_length_mm(FIXTURE, "toe_first", PODOPRINTER_SOLE)
    # Stay one step inside the tips so the section is a loop, not a point.
    stations = _sections(tris, step, max(step, length - step), step)
    if len(stations) < 2:
        raise SystemExit(f"{material}: no cross-sections")
    engine, seconds = _engine_text(material, stations, e_mm, speed, layer, step, width)
    gcode = adapt_podoprinter_gcode(
        engine,
        PODOPRINTER_SOLE,
        nozzle_c=nozzle,
        belt_c=belt,
        belt_length_mm=length,
        material_name=name,
    )
    dest = OUT_DIR / filename
    dest.write_text(gcode, encoding="utf-8")
    digest = hashlib.sha256(dest.read_bytes()).hexdigest()
    summary = {
        "file": filename,
        "sha256": digest,
        "material": material,
        "nozzle_c": nozzle,
        "belt_c": belt,
        "layer_height_mm": layer,
        "belt_step_mm": step,
        "line_width_mm": width,
        "e_per_mm": e_mm,
        "flow_ratio_apexlight": APEXLIGHT_FLOW_RATIO if material == "apex_light" else None,
        "layers": len(stations),
        "slice_seconds_estimate": round(seconds, 1),
        "slice_time": _clock(seconds),
        "belt_length_mm": length,
        "belt_advance_mm": length + PODOPRINTER_SOLE.belt_margin_mm,
        "oriented": {key: meta[key] for key in ("oriented_x_across_belt_mm", "oriented_y_along_belt_mm", "oriented_z_mm", "x_center_mm")},
    }
    print(json.dumps(summary))
    return summary


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    rows = [build("apex_core"), build("apex_light")]
    (OUT_DIR / "review.json").write_text(json.dumps(rows, indent=2) + "\n", encoding="utf-8")
    lines = [f"{row['sha256']}  {row['file']}" for row in rows]
    (OUT_DIR / "SHA256SUMS").write_text("\n".join(lines) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
