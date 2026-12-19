"""Bounded recovery: in-bound cuts are kept, exhausted bounds emit no G-code."""

from __future__ import annotations

import unittest

from reliability.recovery import run_all


class BoundedRecoveryTest(unittest.TestCase):
    def test_recovery_stays_inside_its_bounds(self):
        rows = run_all()
        failed = [row for row in rows if row["outcome"] != "pass"]
        self.assertEqual(failed, [], failed)
        names = {row["case"] for row in rows}
        self.assertIn("stitch_1e-4", names)
        self.assertIn("stitch_1e-3", names)
        self.assertIn("hausdorff_over_0.01", names)
        self.assertIn("opening_2mm_fail_closed", names)
        self.assertIn("opening_5e-4_recovered", names)
        closed = next(row for row in rows if row["case"] == "opening_2mm_fail_closed")
        self.assertFalse(closed["wrote_gcode"])


if __name__ == "__main__":
    unittest.main()
