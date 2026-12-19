"""Production native slice: every enabled material, no travel cuts a wall.

The live chains are the native engine. ApexCore and ApexLight take that path
when their production flags are set; Comfort, Forge, and Bounce always do.
This test sets those flags and calls ``run_material_chain``. It does not
import the Orca wrapper and it does not skip.
"""
from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "validation"))
sys.path.insert(0, str(REPO / "scripts" / "g2b_heelmod"))

from check_travel_wall_crossings import analyze, apply_production_flags  # noqa: E402
from server.chains import run_material_chain  # noqa: E402
from server.profile_registry import get_profile, list_materials  # noqa: E402

STL = REPO / "validation" / "test_models" / "orthocad_sample_top_insole.stl"
PROFILE = "apex-v2-insole-medium"

# The image runs ApexCore and ApexLight on the native engine. Without these
# the chain still has an Orca fallback. This test forces the native path.
_NATIVE_CHAIN_FLAGS = {
    "VS_APEX_CORE_NATIVE": "1",
    "VERTEXSLICE_APEXLIGHT_NATIVE": "1",
}


class ProductionWallCrossings(unittest.TestCase):
    def test_every_enabled_material_has_no_perimeter_crossing(self) -> None:
        self.assertTrue(STL.is_file(), f"missing {STL}")
        materials = [row["id"] for row in list_materials()]
        self.assertEqual(
            materials,
            ["apex_core", "apex_comfort", "apex_forge", "apex_bounce", "apex_light", "apex_vylon"],
        )
        saved = {key: os.environ.get(key) for key in _NATIVE_CHAIN_FLAGS}
        os.environ.update(_NATIVE_CHAIN_FLAGS)
        apply_production_flags()
        try:
            for material in materials:
                profile = get_profile(PROFILE, material=material)
                self.assertIsNotNone(profile, material)
                gcode, stats = run_material_chain(
                    material,
                    STL,
                    profile,
                    work_dir=None,
                    timeout_s=2400,
                    process_overrides=None,
                    print_direction="toe_first",
                )
                self.assertEqual(stats.get("native"), "1", material)
                self.assertEqual(stats.get("binary"), "", material)
                text = gcode.read_text(encoding="utf-8", errors="replace")
                report = analyze(text)
                totals = report["totals"]
                print(
                    f"{material} native={stats.get('native')} "
                    f"outer={totals['perimeter_crossings']} inner={totals['inner_crossings']} "
                    f"seam={totals['seam_approaches']} elapsed={stats.get('elapsed_s')}s",
                    flush=True,
                )
                self.assertEqual(totals["perimeter_crossings"], 0, material)
                self.assertEqual(totals["inner_crossings"], 0, material)
        finally:
            for key, value in saved.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value


if __name__ == "__main__":
    unittest.main()
