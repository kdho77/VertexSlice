#!/usr/bin/env python3
"""Validate the PodoPrinter review files, Apex V2 golden sources, and tenant rejection.

    python3 scripts/validate_podoprinter_gcode.py
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from server.printers.factory_scan import scan_factory_macros  # noqa: E402
from server.printers.registry import PODOPRINTER_SOLE, PrinterAccessError, authorize_printer  # noqa: E402
from server.printers.validate_output import validate_podoprinter_gcode  # noqa: E402
from tests.test_apex_v2_golden import APEX_V2_SOURCES, BASE  # noqa: E402

FILES = (
    REPO / "experiments/podoprinter/ApexCore_PodoPrinter_Test_L.gcode",
    REPO / "experiments/podoprinter/ApexLight_PodoPrinter_Test_L.gcode",
)


def main() -> int:
    for rel in APEX_V2_SOURCES:
        base = subprocess.check_output(["git", "show", f"{BASE}:{rel}"], cwd=REPO)
        current = (REPO / rel).read_bytes()
        if current != base:
            print(f"FAIL golden {rel} differs from {BASE}")
            return 1
    print(f"PASS golden {len(APEX_V2_SOURCES)} files match {BASE}")
    try:
        authorize_printer(PODOPRINTER_SOLE, "tenant-api-key", "tenant-api-key")
    except PrinterAccessError as exc:
        print(f"PASS tenant rejected: {exc}")
    else:
        print("FAIL tenant key selected PodoPrinter SOLE")
        return 1
    for path in FILES:
        summary = validate_podoprinter_gcode(path.read_text(encoding="utf-8"))
        print(f"PASS {path.name} {summary}")
    rows = scan_factory_macros(REPO / "docs/podoprinter/factory")
    heaters = [row for row in rows if row["kind"] == "heater" or row["kind"] == "literal-270"]
    print(f"PASS factory scan {len(rows)} temperature-related lines, {len(heaters)} heater setpoints")
    for row in rows:
        print(f"  {row['file']}:{row['line']} {row['kind']} {row['text'].strip()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
