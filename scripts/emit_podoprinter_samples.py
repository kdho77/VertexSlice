#!/usr/bin/env python3
"""Slice one production-style insole per PodoPrinter material.

The production Apex V2 profiles stay at a 1.0 mm nozzle, 1.0 mm line widths,
and 0.46 mm layer height. ``run_prepared_slice`` points the production chain
at the PodoPrinter wrapper, which sets the nozzle and every line width to
1.2 mm and the layer height to 0.552 mm before orca-slicer runs. Speeds,
infill, walls, temperatures, fan, retraction, and filament flow stay on the
V2 chain. This script does not emit a firmware flow override and does not
add a leader.

The earlier test files stay in place. This writes the V2-match files beside them.
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from server.app import run_prepared_slice  # noqa: E402
from server.jobs import PreparedSlice  # noqa: E402
from server.printers.extrusion_report import report_gcode  # noqa: E402
from server.printers.line_width import WIDTH_KEYS, find_real_orca, load_overlay  # noqa: E402
from server.printers.registry import PODOPRINTER_SOLE_ID, PRINTER_OVERRIDE_KEY  # noqa: E402
from server.profile_registry import get_profile  # noqa: E402

FIXTURE = REPO / "validation/test_models/orthocad_sample_top_insole.stl"
OUT_DIR = REPO / "experiments/podoprinter/test-output"
MATERIALS = ("apex_core", "apex_light")
NAMES = {
    "apex_core": "PodoPrinter_ApexCore_v2match.gcode",
    "apex_light": "PodoPrinter_ApexLight_v2match.gcode",
}
# Earlier files from this pipeline. They stay byte-for-byte.
UNCHANGED = (
    (
        "PodoPrinter_ApexCore_test.gcode",
        "a81976b2622dcc629e8f290f64a298f05944878e668454527a4e76dfcaba0184",
    ),
    (
        "PodoPrinter_ApexLight_test.gcode",
        "f52aa9661ae4ec021d8cbb02de27bae84b5af040e55dec0c83ad339d31a1f5ab",
    ),
    (
        "PodoPrinter_ApexCore_flow115.gcode",
        "c88473597a9c788ab269df278dbd76226ffa75008698c8785d183a6fcc261de1",
    ),
    (
        "PodoPrinter_ApexLight_flow115.gcode",
        "d5bac7ab87b78cb69537ff59099bb9b45958970d9adf6c88c630c45de31837b3",
    ),
)
FILAMENT_FLOW = {"apex_core": "1.03", "apex_light": "0.72"}

# Published production E/mm at a 1.0 mm bead. The ratio below is measured
# PodoPrinter E/mm divided by these values. The slicer is not told the ratio.
PRODUCTION_E_PER_MM = {
    "apex_core": {"Outer wall": 0.1859, "Sparse infill": 0.1796},
    "apex_light": {"Outer wall": 0.1919, "Inner wall": 0.1787, "Sparse infill": 0.2054},
}
MATERIAL_TEMPS = {"apex_core": (225.0, 0.0), "apex_light": (260.0, 0.0)}


def _require_printable(material: str, gcode: str, measured: dict) -> None:
    """Bounds, one G32, material temperatures, part fan, and a real infill body."""
    nozzle, belt = MATERIAL_TEMPS[material]
    problems = []
    if measured["g32"] != 1:
        problems.append(f"G32 count {measured['g32']}")
    if measured["g28"]:
        problems.append("G28 is present")
    if measured["forbidden"]:
        problems.append(f"forbidden {measured['forbidden']}")
    # Comments name M567 to say it is absent. Only executable words count,
    # and report_gcode already collected those in ``forbidden``.
    if len(measured["objects"]) != 1:
        problems.append(f"objects {measured['objects']}")
    if measured["layers"] < 10:
        problems.append(f"only {measured['layers']} layers")
    wall = (measured["features"].get("Outer wall") or {}).get("e_mm") or 0
    infill = (measured["features"].get("Sparse infill") or {}).get("e_mm") or 0
    if wall <= 0 or infill <= 0:
        problems.append("outline-only: missing wall or gyroid extrusion")
    center = measured["x_center"]
    if center is None or abs(center - 75.0) > 0.05:
        problems.append(f"X center {center}")
    if measured["x_min"] is None or measured["x_min"] < -0.05 or measured["x_max"] > 150.05:
        problems.append(f"X {measured['x_min']}..{measured['x_max']}")
    if measured["y_min"] is None or measured["y_min"] < -2.05 or measured["y_max"] > 100.05:
        problems.append(f"Y {measured['y_min']}..{measured['y_max']}")
    if nozzle not in measured["temps"].get("M109", []):
        problems.append(f"nozzle temps {measured['temps'].get('M109')}")
    if belt not in measured["temps"].get("M190", []):
        problems.append(f"belt temps {measured['temps'].get('M190')}")
    if not any(line.startswith("M106 P0 ") for line in measured["fans"]):
        problems.append(f"fans {measured['fans']}")
    fan_on = False
    for line in measured["fans"]:
        for word in line.split():
            if word.startswith("S") and word[1:].replace(".", "", 1).isdigit() and float(word[1:]) > 0:
                fan_on = True
    if not fan_on:
        problems.append(f"part fan never turns on: {measured['fans']}")
    if "1.20mm" not in gcode and "1.2mm" not in gcode:
        problems.append("slicer header does not record 1.2 mm extrusion width")
    if "; layer_height = 0.552" not in gcode:
        problems.append("layer_height is not 0.552")
    if "; outer_wall_speed = 26" not in gcode or "; inner_wall_speed = 42" not in gcode:
        problems.append("wall speeds are not the V2 26/42")
    if "; sparse_infill_speed = 26" not in gcode or "; sparse_infill_density = 26%" not in gcode:
        problems.append("infill is not the V2 26% at 26 mm/s")
    if "; print_flow_ratio = 1\n" not in gcode and not any(
        line.strip() == "; print_flow_ratio = 1" for line in gcode.splitlines()
    ):
        problems.append("print_flow_ratio is not 1")
    if f"; filament_flow_ratio = {FILAMENT_FLOW[material]}" not in gcode:
        problems.append("filament flow is not the V2 value")
    if "extrusion multiplier" in gcode or "\nM221" in gcode:
        problems.append("an extra flow multiplier is present")
    step = _layer_step(gcode)
    if abs(step - 0.780646) > 0.001:
        problems.append(f"belt layer step {step} is not 0.552 * sqrt(2)")
    if problems:
        raise SystemExit(f"{material} is not a printable PodoPrinter file: " + "; ".join(problems))


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _layer_step(gcode: str) -> float:
    heights = [float(line[3:]) for line in gcode.splitlines() if line.startswith(";Z:")]
    deltas = [round(b - a, 6) for a, b in zip(heights, heights[1:]) if 0.5 < (b - a) < 1.0]
    if not deltas:
        return 0.0
    return max(set(deltas), key=deltas.count)


def _require_unchanged() -> None:
    outputs = set(NAMES.values())
    for name, digest in UNCHANGED:
        if name in outputs:
            raise SystemExit(f"would overwrite {name}")
        path = OUT_DIR / name
        got = _sha256(path)
        if got != digest:
            raise SystemExit(f"{name} sha {got} != {digest}")


def main() -> int:
    _require_unchanged()
    for material in MATERIALS:
        overlay = load_overlay(material)
        for key in WIDTH_KEYS:
            if overlay["line_widths_mm"][key] != "1.2":
                raise SystemExit(f"{material} {key} is not 1.2")
        if overlay["layer_height_mm"]["layer_height"] != "0.552":
            raise SystemExit(f"{material} layer height is not 0.552")
        if "print_flow_ratio" in overlay or "speeds_mm_s" in overlay:
            raise SystemExit(f"{material} overlay still overrides flow or speed")
    binary = find_real_orca()
    if binary is None:
        print("orca-slicer binary not found (set ORCA_SLICER_BIN)", file=sys.stderr)
        return 2
    os.environ["ORCA_SLICER_BIN"] = binary
    if not FIXTURE.is_file():
        raise SystemExit(f"missing insole {FIXTURE}")
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    model = FIXTURE.read_bytes()
    summaries = {}
    selected = sys.argv[1:] or list(MATERIALS)
    for material in selected:
        profile = get_profile("apex-v2-insole-95a", material=material)
        if profile is None:
            raise SystemExit(f"missing profile for {material}")
        prepared = PreparedSlice(
            model_bytes=model,
            suffix=".stl",
            filename=FIXTURE.name,
            profile_id="apex-v2-insole-95a",
            material_id=material,
            profile=profile,
            overrides={
                "print_direction": "toe_first",
                PRINTER_OVERRIDE_KEY: PODOPRINTER_SOLE_ID,
            },
            belt_insole_place=True,
            timeout_s=3600,
            printer_id=PODOPRINTER_SOLE_ID,
        )
        gcode, headers = run_prepared_slice(prepared)
        dest = OUT_DIR / NAMES[material]
        dest.write_text(gcode, encoding="utf-8")
        measured = report_gcode(gcode)
        _require_printable(material, gcode, measured)
        ratios = {}
        for feature, production in PRODUCTION_E_PER_MM[material].items():
            got = (measured["features"].get(feature) or {}).get("e_per_mm")
            ratios[feature] = None if not got else round(got / production, 3)
        summaries[dest.name] = {
            "headers": headers,
            "measured": measured,
            "e_per_mm_ratio_vs_production_1_0": ratios,
        }
        print(dest.name, json.dumps(summaries[dest.name], default=str))
    _require_unchanged()
    (OUT_DIR / "summaries.json").write_text(json.dumps(summaries, indent=2, default=str) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(f"PodoPrinter test G-code was not written: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
