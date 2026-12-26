#!/usr/bin/env python3
"""3-way Hard / Extra Hard gyroid comparison on the public OrthoCAD sample.

Modes: current fixed-pitch, legacy spacing-only, and opt-in hybrid.
The fixture is validation/test_models/orthocad_sample_top_insole.stl.
No patient or customer identifiers are read or written.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "validation"))
sys.path.insert(0, str(REPO / "experiments" / "native_slicer_handoff" / "engine"))

SAMPLE = REPO / "validation" / "test_models" / "orthocad_sample_top_insole.stl"
MODES = ("fixed", "spacing", "hybrid")
PERCENTS = (32, 38)
# ApexCore TPU density used by the belt filament profile.
FILAMENT_DENSITY_G_PER_CM3 = 1.24
_FILAMENT_MM = re.compile(r"^; filament used \[mm\] = ([0-9.]+)\s*$", re.M)
_LAYERS = re.compile(r"^; total layer number: ([0-9]+)\s*$", re.M)


def _apply_mode(mode: str) -> None:
    os.environ.pop("VERTEXSLICE_GYROID_MODE", None)
    os.environ.pop("VERTEXSLICE_APEXCORE_FIXED_GYROID", None)
    os.environ.pop("VERTEXSLICE_FIXED_GYROID", None)
    if mode == "fixed":
        os.environ["VERTEXSLICE_APEXCORE_FIXED_GYROID"] = "1"
        os.environ["VERTEXSLICE_FIXED_GYROID"] = "1"
        os.environ["VERTEXSLICE_GYROID_MODE"] = "fixed"
    elif mode == "spacing":
        os.environ["VERTEXSLICE_GYROID_MODE"] = "spacing"
    elif mode == "hybrid":
        os.environ["VERTEXSLICE_APEXCORE_FIXED_GYROID"] = "1"
        os.environ["VERTEXSLICE_FIXED_GYROID"] = "1"
        os.environ["VERTEXSLICE_GYROID_MODE"] = "hybrid"
    else:
        raise ValueError(mode)


def _peak_flow_mm3_s(text: str) -> float:
    """Cruise volumetric flow. Segments under 0.5 mm are G-code quantization."""
    from constants import FILAMENT_AREA

    peak = 0.0
    x = y = None
    feed = None
    for raw in text.splitlines():
        code = raw.split(";", 1)[0].strip()
        if not code.startswith("G1 "):
            continue
        words = {}
        for part in code.split()[1:]:
            key = part[:1]
            if key in "XYZEF":
                try:
                    words[key] = float(part[1:])
                except ValueError:
                    pass
        if "F" in words and words["F"] > 0:
            feed = words["F"] / 60.0
        nx = words.get("X", x)
        ny = words.get("Y", y)
        extrude = words.get("E")
        if (
            x is not None
            and nx is not None
            and ny is not None
            and extrude is not None
            and extrude > 0
            and feed
        ):
            dist = ((nx - x) ** 2 + (ny - y) ** 2) ** 0.5
            if dist >= 0.5:
                peak = max(peak, (extrude * FILAMENT_AREA / dist) * feed)
        if nx is not None:
            x = nx
        if ny is not None:
            y = ny
    return peak


def _sparse_path_count(text: str) -> int:
    current = None
    count = 0
    for raw in text.splitlines():
        if raw.startswith(";TYPE:"):
            current = raw.split(":", 1)[1].strip()
            continue
        if current == "Sparse infill" and raw.startswith("G1 ") and " E" in raw:
            count += 1
    return count


def _place_sample(work: Path) -> Path:
    from server.chains.apex_core import prepare_belt_stl

    placed, _meta = prepare_belt_stl(SAMPLE)
    dest = work / "placed.stl"
    dest.write_bytes(Path(placed).read_bytes())
    return dest


def _gcode_name(mode: str, percent: int) -> str:
    hardness = {32: "hard_32", 38: "extra_hard_38"}[percent]
    return f"{hardness}_{mode}.gcode"


def write_printable_gcode(dest_dir: Path, placed: Path, mode: str, percent: int) -> Path:
    """Write the live native slice, including the current PRINT_START leader block."""
    import native_orthotic

    _apply_mode(mode)
    text, report = native_orthotic.slice_stl(placed, density_percent=percent)
    if not report.get("ok"):
        raise RuntimeError(f"{mode} {percent}% validation failed: {report}")
    if "PRINT_START" not in text:
        raise RuntimeError(f"{mode} {percent}% G-code is missing the live PRINT_START block")
    dest_dir.mkdir(parents=True, exist_ok=True)
    path = dest_dir / _gcode_name(mode, percent)
    path.write_text(text, encoding="utf-8")
    return path


def run_one(placed: Path, mode: str, percent: int) -> dict:
    import native_orthotic
    from constants import FILAMENT_AREA

    _apply_mode(mode)
    text, report = native_orthotic.slice_stl(placed, density_percent=percent)
    if not report.get("ok"):
        raise RuntimeError(f"{mode} {percent}% validation failed: {report}")
    filament_mm = float(_FILAMENT_MM.search(text).group(1))
    grams = native_orthotic._filament_grams(filament_mm, FILAMENT_DENSITY_G_PER_CM3)
    estimate = native_orthotic._motion_estimate(text)
    layers = int(_LAYERS.search(text).group(1))
    pitch = native_orthotic.gyroid_pitch_mm(percent)
    bead = native_orthotic.sparse_bead_width_mm(percent)
    if mode == "fixed":
        # Production hardness is E on the 1.00 mm bead, not a wider line.
        e_per_mm = (native_orthotic.bead_area(bead) / FILAMENT_AREA) * (percent / 26.0)
    elif mode == "spacing":
        e_per_mm = native_orthotic.bead_area(bead) / FILAMENT_AREA
    else:
        e_per_mm = native_orthotic.bead_area(bead) / FILAMENT_AREA
    return {
        "mode": mode,
        "percent": percent,
        "pitch_mm": round(pitch, 4),
        "bead_mm": round(bead, 4),
        "open_cell_gap_mm": round(pitch - bead, 4),
        "e_per_mm": round(e_per_mm, 5),
        "filament_mm": round(filament_mm, 2),
        "filament_g": round(grams, 2),
        "print_time_s": int(estimate["seconds"]),
        "print_time": native_orthotic._format_print_time(int(estimate["seconds"])),
        "peak_flow_mm3_s": round(_peak_flow_mm3_s(text), 3),
        "layers": layers,
        "sparse_paths": _sparse_path_count(text),
        "report_layers": int(report["layers"]),
    }


def format_table(rows: list[dict]) -> str:
    header = (
        "| hardness | mode | pitch mm | bead mm | open cell gap mm | "
        "filament mm | filament g | print time | peak flow mm3/s | layers | sparse paths |"
    )
    sep = "|---|---|---:|---:|---:|---:|---:|---|---:|---:|---:|"
    lines = [header, sep]
    labels = {32: "Hard 32%", 38: "Extra Hard 38%"}
    for row in rows:
        lines.append(
            "| {hardness} | {mode} | {pitch_mm:.2f} | {bead_mm:.2f} | {open_cell_gap_mm:.2f} | "
            "{filament_mm:.2f} | {filament_g:.2f} | {print_time} ({print_time_s} s) | "
            "{peak_flow_mm3_s:.3f} | {layers} | {sparse_paths} |".format(
                hardness=labels[row["percent"]],
                **row,
            )
        )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true", help="print JSON instead of the markdown table")
    parser.add_argument(
        "--write-gcode-dir",
        type=Path,
        help="write printable Hard/Extra Hard fixed vs hybrid G-codes, including the live PRINT_START block",
    )
    args = parser.parse_args(argv)
    if not SAMPLE.is_file():
        raise SystemExit(f"missing public insole fixture: {SAMPLE}")
    rows = []
    written = []
    with tempfile.TemporaryDirectory() as td:
        placed = _place_sample(Path(td))
        for percent in PERCENTS:
            for mode in MODES:
                print(f"SLICE {mode} {percent}%", flush=True)
                rows.append(run_one(placed, mode, percent))
        if args.write_gcode_dir is not None:
            for percent in PERCENTS:
                for mode in ("fixed", "hybrid"):
                    print(f"WRITE {mode} {percent}%", flush=True)
                    written.append(str(write_printable_gcode(args.write_gcode_dir, placed, mode, percent)))
    if args.json:
        print(json.dumps({"fixture": str(SAMPLE.relative_to(REPO)), "rows": rows}, indent=2))
    else:
        print(format_table(rows))
        print()
        print(json.dumps(rows, indent=2))
    if written:
        print()
        print("wrote printable G-code:")
        for path in written:
            print(path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
