#!/usr/bin/env python3
"""Gate for a PodoPrinter file whose body is the production Apex slice.

The production Apex V2 nozzle is 1.0 mm and the insole line widths are 1.0 mm.
PodoPrinter SOLE is 1.2 mm. That body cannot be reused: the paths and the E
values are for a 1.0 mm bead. This script refuses to write a file until a
Podo-only reslice at 1.2 mm width exists. It does not invent a toolpath.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from server.app import run_prepared_slice  # noqa: E402
from server.jobs import PreparedSlice  # noqa: E402
from server.printers.dialect import summarize_gcode  # noqa: E402
from server.printers.registry import PODOPRINTER_SOLE_ID, PRINTER_OVERRIDE_KEY  # noqa: E402
from server.profile_registry import get_profile  # noqa: E402
from server.slice_engine import _slicer_binary  # noqa: E402

FIXTURE = REPO / "validation/test_models/insole_sample.stl"
OUT_DIR = REPO / "docs/podoprinter-samples"
MATERIALS = ("apex_core", "apex_light")

# Machine "Vertex Apex V2 1.0 nozzle" and fdm_process_apex_insole_common.json.
PRODUCTION_NOZZLE_MM = 1.0
PRODUCTION_LINE_WIDTH_MM = 1.0
PODO_NOZZLE_MM = 1.2


def production_body_block() -> str:
    """Why the current production toolpath is not a PodoPrinter test file."""
    return (
        "Stopped. The production nozzle is 1.0 mm, not 0.6 mm "
        "(resources/profiles/IdeaFormer/machine/Vertex Apex V2 1.0 nozzle.json, "
        "nozzle_diameter 1.0). Insole line widths are 1.0 mm "
        "(fdm_process_apex_insole_common.json outer, inner, infill, solid, top, "
        "and initial; ApexLight LINE_WIDTH_MM = 1.0). Filament is already 1.75 mm. "
        "PodoPrinter nozzle is 1.2 mm. The production body spaces centerlines and "
        "computes E for a 1.0 mm bead. A 1.2 mm orifice cannot reuse that body: "
        "the paths are 0.2 mm too close and the filament is short of a 1.2 mm bead. "
        "Dialect edits (X center 75, G32 start, temperature re-send, G92 Z0, fan, "
        "relative E) do not recompute spacing or E. A Podo-only reslice at 1.2 mm "
        "line width is required. The ApexCore lock must keep the Apex V2 path at "
        "1.0 mm or the golden match to 97f117af fails. No file was written."
    )


def main() -> int:
    block = production_body_block()
    if PRODUCTION_LINE_WIDTH_MM + 1e-9 < PODO_NOZZLE_MM:
        print(block, file=sys.stderr)
        return 3
    binary = _slicer_binary()
    print(f"slicer {binary}")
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
            timeout_s=2400,
            printer_id=PODOPRINTER_SOLE_ID,
        )
        gcode, _headers = run_prepared_slice(prepared)
        dest = OUT_DIR / f"podoprinter-sole-{material.replace('_', '-')}.gcode"
        dest.write_text(gcode, encoding="utf-8")
        summaries[dest.name] = summarize_gcode(gcode)
        print(dest.name, json.dumps(summaries[dest.name]))
    (OUT_DIR / "summaries.json").write_text(json.dumps(summaries, indent=2) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except FileNotFoundError as exc:
        print(f"sample G-code was not written: {exc}", file=sys.stderr)
        raise SystemExit(2)
