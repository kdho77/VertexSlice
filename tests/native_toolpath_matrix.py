"""Flag matrix on synthetic and public meshes. Not collected by unittest discovery.

Run: python3 tests/native_toolpath_matrix.py
Prints one row per case and mode. Estimated minutes come from feed words only.
"""

from __future__ import annotations

import json
import math
import os
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "validation"))
sys.path.insert(0, str(REPO / "experiments" / "native_slicer_handoff" / "engine"))
sys.path.insert(0, str(REPO / "tests"))

import numpy as np  # noqa: E402

import test_apexcore_native as helpers  # noqa: E402
import native_orthotic  # noqa: E402
from meshio import read_stl  # noqa: E402
from server.chains.apex_core import prepare_belt_stl  # noqa: E402

SAMPLE = REPO / "validation" / "test_models" / "orthocad_sample_top_insole.stl"
OUT = Path("/tmp/native_toolpath_matrix.json")

MODES = [
    ("off", {"wall_simplify_mm": 0, "retract_optimize": False, "motion_optimize": False}),
    ("wall", {"wall_simplify_mm": 0.025, "retract_optimize": False, "motion_optimize": False}),
    ("retract", {"wall_simplify_mm": 0, "retract_optimize": True, "motion_optimize": False}),
    ("motion", {"wall_simplify_mm": 0, "retract_optimize": False, "motion_optimize": True}),
    ("all", {"wall_simplify_mm": 0.025, "retract_optimize": True, "motion_optimize": True}),
]


def _clear_env() -> None:
    for name in (
        "VERTEXSLICE_WALL_SIMPLIFY",
        "VERTEXSLICE_WALL_SIMPLIFY_MM",
        "VERTEXSLICE_RETRACT_OPTIMIZE",
        "VERTEXSLICE_MOTION_OPTIMIZE",
        "VERTEXSLICE_RETRACT_LOG",
    ):
        os.environ.pop(name, None)


def _scale_x(tris: np.ndarray, factor: float) -> np.ndarray:
    out = np.array(tris, dtype=np.float64, copy=True)
    xs = out[:, :, 0]
    center = (float(xs.min()) + float(xs.max())) / 2.0
    out[:, :, 0] = center + (xs - center) * factor
    return out


def _box(x0, y0, z0, x1, y1, z1) -> np.ndarray:
    return np.asarray(helpers._box_tris(x0, y0, z0, x1, y1, z1), dtype=np.float64)


def _engraved_stl(src: Path) -> Path:
    tris = read_stl(SAMPLE)
    pts = tris.reshape(-1, 3)
    low = pts.min(axis=0)
    high = pts.max(axis=0)
    center = float((low[0] + high[0]) / 2.0)
    # Synthetic cavity plus a separate CAD leader block. The slicer does not build either.
    cavity = helpers._l_cavity(center, 1.0, 3.4)
    leader = helpers._box_tris(float(low[0]) + 30, float(high[1]) + 3, 0.4, float(low[0]) + 48, float(high[1]) + 16, 2.4)
    # Stroke boxes spelling TEST NAME, sitting in the raw frame as their own shells.
    letters = []
    cursor = float(low[0]) + 8.0
    for word in ("TEST", "NAME"):
        for _ch in word:
            letters.extend(helpers._stroke_boxes(cursor, float(low[1]) + 6.0, cursor + 7.0, float(low[1]) + 16.0, 1.4, 1.2, 2.6))
            cursor += 8.2
        cursor += 4.0
    dest = src
    helpers._write_stl(
        dest,
        [tuple(map(tuple, tri)) for tri in tris] + cavity + leader + letters,
    )
    return dest


def _regions(tris: np.ndarray, kind: str) -> list:
    pts = tris.reshape(-1, 3)
    low = pts.min(axis=0)
    high = pts.max(axis=0)
    span_y = float(high[1] - low[1])
    y0 = float(low[1]) + 0.35 * span_y
    y1 = float(low[1]) + 0.55 * span_y
    x0 = float(low[0]) + 0.25 * float(high[0] - low[0])
    x1 = float(low[0]) + 0.55 * float(high[0] - low[0])
    z0 = float(low[2]) + 0.2
    z1 = float(high[2]) - 0.2 if high[2] > low[2] + 1 else float(high[2])
    pad = _box(x0, y0, z0, x1, y1, z1)
    if kind == "pad":
        return [{"triangles": pad, "percent": 20, "pattern": "gyroid"}]
    # Met bar behind the pad, Morton extension ahead of it. They do not overlap.
    bar_y0 = float(low[1]) + 0.58 * span_y
    bar_y1 = float(low[1]) + 0.70 * span_y
    mort_y0 = float(low[1]) + 0.18 * span_y
    mort_y1 = float(low[1]) + 0.32 * span_y
    bar = _box(x0, bar_y0, z0, x1, bar_y1, z1)
    morton = _box(x0, mort_y0, z0, x1, mort_y1, z1)
    return [
        {"triangles": bar, "percent": 32, "pattern": "gyroid"},
        {"triangles": morton, "percent": 20, "pattern": "gyroid"},
    ]


def _words(line: str) -> dict:
    out = {}
    for word in line.split(";", 1)[0].split():
        if len(word) > 1 and word[0] in "XYZEF":
            try:
                out[word[0]] = float(word[1:])
            except ValueError:
                continue
    return out


def _metrics(text: str, report: dict) -> dict:
    cmds = wall = infill = retr = 0
    segs = []
    wall_e = 0.0
    feature = None
    px = py = None
    first_move = None
    first_y = None
    first_f = None
    seconds = 0.0
    x = y = z = None
    for raw in text.splitlines():
        if raw.startswith(";TYPE:"):
            feature = raw.split(":", 1)[1]
            px = py = None
            continue
        head = raw.split(";", 1)[0].strip()
        if not head.startswith("G1") and not head.startswith("G0"):
            continue
        if head.startswith("G1 E-") or head.startswith("G0 E-"):
            retr += 1
        words = _words(head)
        if first_move is None and ("X" in words or "Y" in words):
            first_move = head
        if "E" in words and words["E"] > 0 and first_y is None and "Y" in words:
            first_y = words["Y"]
            first_f = words.get("F")
        nx = words.get("X", x)
        ny = words.get("Y", y)
        nz = words.get("Z", z)
        if x is not None and nx is not None and y is not None and ny is not None and "F" in words and words["F"] > 0:
            dist = math.hypot(nx - x, ny - y)
            if z is not None and nz is not None:
                dist = math.hypot(dist, nz - z)
            seconds += dist / (words["F"] / 60.0)
        if "X" in words:
            x = words["X"]
        if "Y" in words:
            y = words["Y"]
        if "Z" in words:
            z = words["Z"]
        if "X" in words and "Y" in words:
            cmds += 1
        elif "Z" in words or "E" in words:
            cmds += 1
        if feature in ("Outer wall", "Inner wall") and "E" in words and "X" in words and "Y" in words:
            wall += 1
            wall_e += words["E"]
            if px is not None:
                segs.append(math.hypot(words["X"] - px, words["Y"] - py))
            px, py = words["X"], words["Y"]
        elif feature == "Sparse infill" and "E" in words and "X" in words:
            infill += 1
        elif "E" not in words:
            px = py = None
    segs.sort()
    opt = report.get("toolpath_opt") or {}
    wall_stats = opt.get("wall") or {}
    direction = next((item for item in report["checks"] if item["check"] == "print_direction"), {})
    overlaps = report.get("bond_overlaps_mm") or []
    return {
        "ok": bool(report.get("ok")),
        "layers": report.get("layers"),
        "leaders": report.get("leaders"),
        "cmds": cmds,
        "wall": wall,
        "infill": infill,
        "retractions": retr,
        "median_wall_mm": None if not segs else round(segs[len(segs) // 2], 4),
        "wall_e": round(wall_e, 3),
        "deviation_mm": wall_stats.get("max_deviation_mm"),
        "volume_deviation_pct": wall_stats.get("max_volume_deviation_pct"),
        "overlap_mm": None if not overlaps else min(overlaps),
        "est_min": round(seconds / 60.0, 2),
        "first_move": first_move,
        "first_y": first_y,
        "first_f": first_f,
        "toe_first": bool(direction.get("ok")),
        "toe_detail": direction.get("detail"),
        "retract_reasons": (opt.get("retractions") or {}).get("by_reason"),
        "filament_mm": report.get("filament_mm"),
    }


def _run(triangles, **kwargs):
    t0 = time.perf_counter()
    try:
        text, report = native_orthotic.build_gcode(triangles, **kwargs)
        row = _metrics(text, report)
        row["error"] = None
    except native_orthotic.NativeValidationError as exc:
        row = {"ok": False, "error": str(exc)}
        failed = [item for item in exc.report.get("checks", []) if not item["ok"]]
        row["failed"] = failed
    row["sec"] = round(time.perf_counter() - t0, 2)
    return row


def main() -> None:
    _clear_env()
    placed, _meta = prepare_belt_stl(SAMPLE)
    base = read_stl(placed)
    engraved_path = Path("/tmp/engraved_test_name.stl")
    _engraved_stl(engraved_path)
    engraved, _meta_e = prepare_belt_stl(engraved_path)
    engraved_tris = read_stl(engraved)

    cases = [
        ("standard", base, {"density_percent": 26}),
        ("narrow", _scale_x(base, 0.75), {"density_percent": 26}),
        ("wide", _scale_x(base, 1.25), {"density_percent": 26}),
        ("engraved_test_name", engraved_tris, {"density_percent": 26}),
        ("met_pad", base, {"density_percent": 26, "regions": _regions(base, "pad")}),
        ("morton_met_bar", base, {"density_percent": 26, "regions": _regions(base, "morton")}),
    ]
    for percent in (14, 20, 32, 38):
        cases.append((f"hardness_{percent}", base, {"density_percent": percent}))
    cases.append(("apexlight", base, {"density_percent": 26, "material": "apex_light"}))

    # Tolerance sweep is extra modes on the standard case only.
    extra = {
        "standard": [
            ("wall_0.01", {"wall_simplify_mm": 0.01, "retract_optimize": False, "motion_optimize": False}),
            ("wall_0.05", {"wall_simplify_mm": 0.05, "retract_optimize": False, "motion_optimize": False}),
        ]
    }

    rows = []
    for name, triangles, fixed in cases:
        modes = list(MODES) + extra.get(name, [])
        for mode, flags in modes:
            kwargs = dict(fixed)
            kwargs.update(flags)
            row = _run(triangles, **kwargs)
            row["case"] = name
            row["mode"] = mode
            rows.append(row)
            OUT.write_text(json.dumps(rows, indent=2))
            print(
                f"{name:22} {mode:10} ok={row.get('ok')} wall={row.get('wall')} cmds={row.get('cmds')} "
                f"retr={row.get('retractions')} dev={row.get('deviation_mm')} "
                f"vol%={row.get('volume_deviation_pct')} overlap={row.get('overlap_mm')} "
                f"est={row.get('est_min')} Y={row.get('first_y')} F={row.get('first_f')} "
                f"toe={row.get('toe_first')} leaders={row.get('leaders')} sec={row.get('sec')} "
                f"err={row.get('error')}",
                flush=True,
            )
    print("wrote", OUT, flush=True)


if __name__ == "__main__":
    main()
