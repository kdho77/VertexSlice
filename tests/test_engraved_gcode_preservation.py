"""Byte-for-byte preservation of engraved production files.

``letter_leader`` and ``test_name`` are sliced for every native material,
both feet, and both printers. The hashes are the immutable production
baseline. This test does not import OrcaSlicer and does not update the
manifest.
"""
from __future__ import annotations

import json
import os
import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from tests.golden_gcode_suite import run_suite  # noqa: E402

MANIFEST = REPO / "tests" / "golden_baselines" / "prod_main_65c4f767.json"
DESIGNS = ("letter_leader", "test_name")
MATERIALS = ("apex_core", "apex_comfort", "apex_forge", "apex_bounce", "apex_light")
FEET = ("LEFT", "RIGHT")
PRINTERS = ("apex_v2", "apex_v1")


def _engraved_rows(document: dict) -> list[dict]:
    return [row for row in document["cases"] if row.get("design") in DESIGNS]


class EngravedGcodePreservationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.document = json.loads(MANIFEST.read_text(encoding="utf-8"))
        cls.rows = _engraved_rows(cls.document)

    def test_manifest_covers_every_engraved_configuration(self) -> None:
        found = {
            (row["design"], row["material"], row["foot"], row["printer"])
            for row in self.rows
        }
        expected = {
            (design, material, foot, printer)
            for design in DESIGNS
            for material in MATERIALS
            for foot in FEET
            for printer in PRINTERS
        }
        self.assertEqual(found, expected)
        self.assertEqual(len(self.rows), 40)

    def test_engraved_files_match_production_bytes(self) -> None:
        wanted = {row["case_id"] for row in self.rows}
        workers = int(os.environ.get("GOLDEN_WORKERS", "3"))
        results, _prepared = run_suite(
            REPO,
            gcode_dir=Path(os.environ.get("ENGRAVED_CANDIDATE_GCODE", "/tmp/engraved-gcode-candidate")),
            workers=workers,
            only=wanted,
            cache=Path(os.environ.get("GOLDEN_CACHE", "/tmp/golden-placed-candidate")),
        )
        candidate = {row["case_id"]: row for row in results}
        full = extrusion = non = 0
        mismatches = []
        for row in self.rows:
            cand = candidate.get(row["case_id"])
            if cand is None:
                mismatches.append(row["case_id"] + " missing")
                continue
            same_full = row.get("full_file_sha256") == cand.get("full_file_sha256")
            same_extrude = row.get("extrusion_sha256") == cand.get("extrusion_sha256")
            same_non = row.get("non_extrusion_sha256") == cand.get("non_extrusion_sha256")
            full += int(same_full)
            extrusion += int(same_extrude)
            non += int(same_non)
            if cand.get("status") != "safe" or not (same_full and same_extrude and same_non):
                mismatches.append(
                    f"{row['case_id']} status={cand.get('status')} "
                    f"full={same_full} extrusion={same_extrude} non_extrusion={same_non} "
                    f"violation={cand.get('violation')}"
                )
        print(
            f"engraved {full}/40 full_file_sha256_matches "
            f"{extrusion}/40 extrusion_sha256_matches "
            f"{non}/40 non_extrusion_sha256_matches",
            flush=True,
        )
        self.assertFalse(mismatches, "\n".join(mismatches))


if __name__ == "__main__":
    unittest.main()
