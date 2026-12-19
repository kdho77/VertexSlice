"""Curated 100-design manifest. Slicing is the runner, not this unit test."""

from __future__ import annotations

import json
import unittest
from collections import Counter
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]


class CorpusManifestTest(unittest.TestCase):
    def test_one_hundred_designs_are_deterministic_and_cover_the_envelope(self):
        from reliability.corpus import (
            CORPUS_COUNT,
            FAST_IDS,
            US_SIZES,
            manifest_json,
            manifest_records,
        )
        from reliability.geometry import DENSITIES, MATERIALS

        self.assertEqual(manifest_json(), manifest_json())
        rows = manifest_records()
        self.assertEqual(len(rows), CORPUS_COUNT)
        ids = [row["id"] for row in rows]
        self.assertEqual(ids, [f"C{index:03d}" for index in range(1, 101)])
        self.assertEqual(len({row["geometry_sha256"] for row in rows}), CORPUS_COUNT)
        self.assertEqual(Counter(row["material"] for row in rows), {name: 20 for name in MATERIALS})
        self.assertEqual(set(Counter(row["foot"] for row in rows)), {"L", "R"})
        self.assertGreaterEqual(Counter(row["foot"] for row in rows)["L"], 40)
        self.assertEqual(
            set(row["us_size"] for row in rows),
            {size["us_size"] for size in US_SIZES},
        )
        self.assertEqual(set(row["heel_lift_mm"] for row in rows), {0.0, 2.0})
        self.assertEqual(set(row["wedge"] for row in rows), {"none", "medial"})
        self.assertEqual(set(row["arch"] for row in rows), {"low", "medium", "high"})
        self.assertEqual(set(row["pad"] for row in rows), {"none", "heel", "forefoot"})
        self.assertEqual(set(row["engrave"] for row in rows), {"none", "wall", "plantar"})
        self.assertEqual(set(row["corridor"] for row in rows), {"narrow", "open"})
        self.assertEqual(set(row["wall"] for row in rows), {"thin", "thick"})
        self.assertEqual(set(row["density_percent"] for row in rows), set(DENSITIES))
        for row in rows:
            if row["pad"] == "none":
                self.assertIsNone(row["pad_density_percent"])
            else:
                self.assertNotEqual(row["pad_density_percent"], row["density_percent"])
            self.assertEqual(len(row["geometry_sha256"]), 64)

    def test_fast_subset_covers_every_axis(self):
        from reliability.corpus import FAST_IDS, manifest_records

        rows = [row for row in manifest_records() if row["id"] in FAST_IDS]
        self.assertEqual(len(rows), len(FAST_IDS))
        self.assertEqual({row["material"] for row in rows}, {
            "apex_core", "apex_comfort", "apex_forge", "apex_bounce", "apex_light",
        })
        self.assertEqual({row["foot"] for row in rows}, {"L", "R"})
        self.assertEqual({row["heel_lift_mm"] for row in rows}, {0.0, 2.0})
        self.assertIn("medial", {row["wedge"] for row in rows})
        self.assertIn("narrow", {row["corridor"] for row in rows})
        self.assertTrue({row["pad"] for row in rows} & {"heel", "forefoot"})
        self.assertTrue({row["engrave"] for row in rows} & {"wall", "plantar"})
        self.assertEqual({row["wall"] for row in rows}, {"thin", "thick"})

    def test_committed_manifest_matches_the_generator(self):
        from reliability.corpus import manifest_json

        committed = (REPO / "reliability" / "corpus_manifest.json").read_text(encoding="utf-8")
        self.assertEqual(committed, manifest_json())

    def test_package_does_not_invoke_another_slicer(self):
        root = REPO / "reliability"
        text = "\n".join(path.read_text(encoding="utf-8") for path in root.glob("*.py"))
        self.assertNotIn("orca-slicer", text.lower())
        self.assertNotIn("subprocess", text)


if __name__ == "__main__":
    unittest.main()
