"""Historical native failure modes still fail closed or route inside."""

from __future__ import annotations

import unittest

from reliability.historical import MODES, run_all


class HistoricalRegressionTest(unittest.TestCase):
    def test_every_catalogued_mode_passes(self):
        rows = run_all()
        self.assertEqual([row["mode"] for row in rows], list(MODES))
        failed = [row for row in rows if row["outcome"] != "pass"]
        self.assertEqual(failed, [], failed)


if __name__ == "__main__":
    unittest.main()
