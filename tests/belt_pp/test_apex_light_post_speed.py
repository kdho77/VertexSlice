"""ApexLight post step stays byte-identical to main 97f117af.

The fixtures are G-code the post step already sees (walls plus seam travels).
L and R are one foot and its X mirror. The dense fixture is a 480-point wall
that drives heel routing. The many-layer fixture is 24 closed walls, the shape
of the per-layer inset that dominates a real foot. Each sha256 is
postprocess_C, then efix.fix, then finalize_apex_light, measured on pp_d.py
at 97f117af1c48.
"""
from __future__ import annotations

import contextlib
import hashlib
import io
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.belt_pp import efix, pp_d
from tools.belt_pp.pipeline import finalize_apex_light
import validation.apex_light_postprocess as PP

FIX = Path(__file__).resolve().parent / "fixtures"

# sha256 of the post step on main 97f117af1c48e94cf9403e0ee113abe0391ceed0.
EXPECTED = {
    "apexlight_post_L.gcode": "398a870640403e2f07d6a0aca36d082e75c817816448e21a256d4e91bd2d7298",
    "apexlight_post_R.gcode": "64559b6c9f5ac9cf5f616afec4690cf348f345670f45974aaaeb3dc01ea35cb1",
    "apexlight_dense_heel.gcode": "32909c7071f6ac99a0fac0f26a8a488d4ad722580433bca649f7ebb99539e88f",
    "apexlight_many_layer.gcode": "3ab5e52dfc8a61a1e768c2cf408b56168a520212a526e3c59558c4324bc0166c",
}


def _post(text):
    sink = io.StringIO()
    with contextlib.redirect_stdout(sink), contextlib.redirect_stderr(sink):
        return finalize_apex_light(efix.fix(pp_d.postprocess_C(text, PP)))


class ApexLightPostSpeedTest(unittest.TestCase):
    def test_post_step_matches_main_sha256(self):
        for name, expect in EXPECTED.items():
            text = (FIX / name).read_text()
            digest = hashlib.sha256(_post(text).encode()).hexdigest()
            self.assertEqual(digest, expect, name)


if __name__ == "__main__":
    unittest.main()
