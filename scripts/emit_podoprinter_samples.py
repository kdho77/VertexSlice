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
from server.printers.validate_output import validate_podoprinter_gcode  # noqa: E402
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
    for material in MATERIALS:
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
        machine = validate_podoprinter_gcode(gcode)
        measured = report_gcode(gcode)
        ratios = {}
        for feature, production in PRODUCTION_E_PER_MM[material].items():
            got = (measured["features"].get(feature) or {}).get("e_per_mm")
            ratios[feature] = None if not got else round(got / production, 3)
        summaries[dest.name] = {
            "headers": headers,
            "machine": machine,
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
