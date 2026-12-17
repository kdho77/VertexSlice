"""1-wall belt seam: extrude the 0.70 mm along-wall wipe. Leave every other wipe dry.

Synthetic square. No patient mesh.
"""
from __future__ import annotations

import math
import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "experiments" / "native_slicer_handoff" / "engine"))


def _g1(line: str):
    if not line.startswith("G1 ") or " X" not in line:
        return None
    parts = line.split()
    x = float(next(part[1:] for part in parts if part.startswith("X")))
    y = float(next(part[1:] for part in parts if part.startswith("Y")))
    e_word = next((part for part in parts if part.startswith("E")), None)
    feed = next((part[1:] for part in parts if part.startswith("F")), None)
    e_value = None if e_word is None else float(e_word[1:])
    return x, y, e_value, None if feed is None else int(feed)


def _square(y0: float):
    return [(0.0, y0), (30.0, y0), (30.0, y0 + 20.0), (0.0, y0 + 20.0), (0.0, y0)]


class OneWallBeltSeamWipe(unittest.TestCase):
    def test_wet_wipe_only_on_flagged_belt_outer(self):
        import native_orthotic
        from constants import FILAMENT_AREA
        from extrusion import bead_area

        expected = 0.70 * bead_area(1.0) / FILAMENT_AREA
        self.assertAlmostEqual(expected, 0.121, delta=0.001)

        def emit(flag, y0):
            out = native_orthotic._Out()
            out.wet_belt_seam = flag
            out.extrude(_square(y0), 1.0, 35.0, "Outer wall")
            return out.lines

        def seam(lines, y0):
            moves = []
            for line in lines:
                parsed = _g1(line)
                if parsed is not None:
                    moves.append(parsed)
            close = None
            for index, (x, y, e_value, _feed) in enumerate(moves):
                if e_value is not None and e_value > 0 and abs(x) < 1e-3 and abs(y - y0) < 1e-3:
                    close = index
            self.assertIsNotNone(close)
            return moves[close], moves[close + 1], moves[close + 2]

        dry = emit(False, 0.090)
        default = native_orthotic._Out()
        default.extrude(_square(0.090), 1.0, 35.0, "Outer wall")
        self.assertEqual(default.lines, dry)
        _close, wipe, inward = seam(dry, 0.090)
        self.assertEqual(wipe[2], 0.0)
        self.assertEqual(wipe[3], 1260)
        self.assertAlmostEqual(math.hypot(wipe[0], wipe[1] - 0.090), 0.70, places=3)
        self.assertEqual(inward[2], 0.0)
        self.assertIn("E0.00000", "\n".join(dry))

        wet = emit(True, 0.090)
        close, wipe, inward = seam(wet, 0.090)
        self.assertAlmostEqual(close[0], 0.0, places=3)
        self.assertAlmostEqual(close[1], 0.090, places=3)
        self.assertGreater(close[2], 0.0)
        self.assertAlmostEqual(math.hypot(wipe[0] - close[0], wipe[1] - close[1]), 0.70, places=3)
        self.assertAlmostEqual(wipe[1], 0.090, places=3)
        self.assertEqual(f"{wipe[2]:.5f}", f"{expected:.5f}")
        self.assertLessEqual(wipe[3], 1200)
        self.assertEqual(wipe[3], 1200)
        self.assertEqual(inward[2], 0.0)
        self.assertEqual(inward[3], 1260)
        self.assertAlmostEqual(math.hypot(inward[0] - wipe[0], inward[1] - wipe[1]), 0.50, delta=0.05)
        dry_moves = [parsed for line in dry if (parsed := _g1(line)) is not None]
        wet_moves = [parsed for line in wet if (parsed := _g1(line)) is not None]
        self.assertEqual(
            [(item[0], item[1]) for item in dry_moves],
            [(item[0], item[1]) for item in wet_moves],
        )
        changed = [pair for pair in zip(dry, wet) if pair[0] != pair[1]]
        self.assertEqual(len(changed), 1)
        self.assertIn("E0.00000", changed[0][0])
        self.assertIn(f"E{expected:.5f}", changed[0][1])

        off = emit(True, 15.0)
        off_default = native_orthotic._Out()
        off_default.extrude(_square(15.0), 1.0, 35.0, "Outer wall")
        self.assertEqual(off, off_default.lines)
        _close, wipe, inward = seam(off, 15.0)
        self.assertEqual(wipe[2], 0.0)
        self.assertEqual(inward[2], 0.0)
        self.assertIn("E0.00000", "\n".join(off))


if __name__ == "__main__":
    unittest.main()
