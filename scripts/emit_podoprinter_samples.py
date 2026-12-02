#!/usr/bin/env python3
"""Slice the repo fixture insole for PodoPrinter SOLE and write the sample G-code.

Uses the same server path as POST /v1/slice. Requires the orca-slicer binary
(ORCA_SLICER_BIN or a built binary). This does not talk to a printer.

    python3 scripts/emit_podoprinter_samples.py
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


def main() -> int:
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
