#!/usr/bin/env python3
"""Slice one production-style insole per PodoPrinter material at 1.2 mm.

The production Apex V2 profiles stay at a 1.0 mm nozzle and 1.0 mm line
widths. ``run_prepared_slice`` points the production chain at the PodoPrinter
width wrapper, which sets the nozzle and every line width to 1.2 mm before
orca-slicer runs. The slicer computes E. This script does not scale E and
does not add a leader.
"""
from __future__ import annotations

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
    "apex_core": "PodoPrinter_ApexCore_test.gcode",
    "apex_light": "PodoPrinter_ApexLight_test.gcode",
}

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
    if problems:
        raise SystemExit(f"{material} is not a printable PodoPrinter file: " + "; ".join(problems))


def main() -> int:
    for material in MATERIALS:
        load_overlay(material)
        overlay = load_overlay(material)
        for key in WIDTH_KEYS:
            if overlay["line_widths_mm"][key] != "1.2":
                raise SystemExit(f"{material} {key} is not 1.2")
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
    (OUT_DIR / "summaries.json").write_text(json.dumps(summaries, indent=2, default=str) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(f"PodoPrinter test G-code was not written: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
