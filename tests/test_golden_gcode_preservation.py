"""Strict production G-code preservation.

DO NOT UPDATE GOLDEN BASELINES TO ACCOMMODATE REGRESSIONS.

``tests/golden_baselines/prod_main_65c4f767.json`` is the immutable native
output of production ``main`` at 65c4f767. This test re-slices that suite with
the native VertexSlice engine and fails on any unauthorized difference in
``full_file_sha256``, ``extrusion_sha256``, or ``non_extrusion_sha256``.

It does not import or run OrcaSlicer, and it does not modify slicer code.
"""
from __future__ import annotations

import json
import os
import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from tests.golden_gcode_suite import (  # noqa: E402
    NOTICE,
    format_verification_report,
    verify_against_manifest,
)

MANIFEST = REPO / "tests" / "golden_baselines" / "prod_main_65c4f767.json"


class GoldenGcodePreservationTest(unittest.TestCase):
    def test_manifest_notice_is_present(self) -> None:
        self.assertTrue(MANIFEST.is_file(), MANIFEST)
        document = json.loads(MANIFEST.read_text(encoding="utf-8"))
        self.assertEqual(document["_notice"], NOTICE)
        self.assertTrue(document["baseline_commit"].startswith("65c4f767"))
        self.assertGreater(document["previously_safe_count"], 0)

    def test_previously_safe_gcode_is_byte_for_byte(self) -> None:
        workers = int(os.environ.get("GOLDEN_WORKERS", "3"))
        report = verify_against_manifest(
            REPO,
            MANIFEST,
            workers=workers,
            gcode_dir=Path(os.environ.get("GOLDEN_CANDIDATE_GCODE", "/tmp/golden-gcode-candidate")),
            baseline_gcode_dir=Path(os.environ.get("GOLDEN_BASELINE_GCODE", "/tmp/golden-gcode-65c4f767")),
            cache=Path(os.environ.get("GOLDEN_CACHE", "/tmp/golden-placed-candidate")),
        )
        text = format_verification_report(report)
        print(text, flush=True)
        Path("/tmp/golden-compare-report.json").write_text(
            json.dumps(report, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        determinism_ok = bool(report["determinism"]) and all(row["identical"] for row in report["determinism"])
        self.assertTrue(determinism_ok, text)
        self.assertFalse(report["mismatches"], text)


if __name__ == "__main__":
    unittest.main()
