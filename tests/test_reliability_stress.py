"""The 10,000-case generator is seeded, sharded, and deterministic.

This module does not slice the full sweep. The runner does that.
"""

from __future__ import annotations

import unittest


class StressGeneratorTest(unittest.TestCase):
    def test_ten_thousand_cases_partition_across_shards(self):
        from reliability.stress import CASE_COUNT, ROOT_SEED, case_spec, shard_indices

        self.assertEqual(CASE_COUNT, 10_000)
        shards = 8
        seen = []
        for shard in range(shards):
            seen.extend(shard_indices(CASE_COUNT, shards, shard))
        self.assertEqual(sorted(seen), list(range(CASE_COUNT)))
        self.assertEqual(len(seen), len(set(seen)))
        first = shard_indices(CASE_COUNT, shards, 0, limit=3)
        self.assertEqual(first, [0, 8, 16])

    def test_same_index_is_the_same_spec(self):
        from reliability.stress import ROOT_SEED, case_spec

        left = case_spec(41)
        right = case_spec(41)
        self.assertEqual(left, right)
        self.assertEqual(left["seed"], ROOT_SEED + 41)
        self.assertNotEqual(case_spec(41), case_spec(42))
        self.assertIn(left["material"], (
            "apex_core", "apex_comfort", "apex_forge", "apex_bounce", "apex_light",
        ))
        self.assertIn(left["density_percent"], (14, 20, 26, 32, 38))

    def test_shard_rejects_a_bad_index(self):
        from reliability.stress import shard_indices

        with self.assertRaises(ValueError):
            shard_indices(100, 4, 4)


if __name__ == "__main__":
    unittest.main()
