"""Apex V2 output sources stay byte-identical to main 97f117af.

The PodoPrinter dialect is a separate path. These files are the ApexCore,
ApexLight, hardness, and flag-off generators. A change here changes Apex G-code.
"""
from __future__ import annotations

import subprocess
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
BASE = "97f117af1c48e94cf9403e0ee113abe0391ceed0"

# Generators and presets the Apex chains and the forge/bounce path read.
# server/app.py is the request gate and is not in this list: the identity
# test in test_podoprinter_sole.py checks that a flag-off slice is not rewritten.
APEX_V2_SOURCES = (
    "server/slice_engine.py",
    "server/profile_registry.py",
    "server/slice_overrides.py",
    "server/forefoot_hollow_band.py",
    "server/chains/__init__.py",
    "server/chains/apex_core.py",
    "server/chains/apex_light.py",
    "server/chains/apex_light_forefoot_fill.py",
    "scripts/g2b_heelmod/slice_apexcore_g2b.py",
    "scripts/g2b_heelmod/postprocess_g2b.py",
    "scripts/g2b_heelmod/pullback_v2.py",
    "scripts/g2b_heelmod/topfix_apexcore.py",
    "scripts/g2b_heelmod/check_gcode.py",
    "scripts/g2b_heelmod/apexcore_95a_locked.json",
    "tools/belt_pp/h_curaE.py",
    "tools/belt_pp/h_curaD.py",
    "tools/belt_pp/pipeline.py",
    "tools/belt_pp/pp_d.py",
    "tools/belt_pp/efix.py",
    "tools/belt_pp/apex_light_post_edit.py",
    "validation/apex_core.py",
    "validation/apex_light.py",
    "validation/apex_gcode_bookends.py",
    "validation/apex_bed_placement.py",
    "validation/apex_belt_y_trim.py",
    "validation/apex_first_layer_y.py",
    "validation/stl_preprocess.py",
    "validation/orca_profile_flatten.py",
    "resources/profiles/IdeaFormer/machine/Vertex Apex V2 1.0 nozzle.json",
    "resources/profiles/IdeaFormer/machine/fdm_vertex_apex_common.json",
    "resources/profiles/IdeaFormer/machine/Vertex Apex V2.json",
    "resources/profiles/IdeaFormer/machine/fdm_ideaformer_common.json",
    "resources/profiles/IdeaFormer/process/0.42mm TPU Insole @Vertex Apex V2.json",
    "resources/profiles/IdeaFormer/process/0.42mm TPU Insole Extra Soft @Vertex Apex V2.json",
    "resources/profiles/IdeaFormer/process/0.42mm TPU Insole Medium @Vertex Apex V2.json",
    "resources/profiles/IdeaFormer/process/0.42mm TPU Insole Hard @Vertex Apex V2.json",
    "resources/profiles/IdeaFormer/process/0.42mm TPU Insole Extra Hard @Vertex Apex V2.json",
    "resources/profiles/IdeaFormer/filament/ApexCore.json",
    "resources/profiles/IdeaFormer/filament/ApexLight.json",
    "resources/profiles/IdeaFormer/filament/ApexForge.json",
    "resources/profiles/IdeaFormer/filament/ApexBounce.json",
    "resources/profiles/IdeaFormer/filament/VERTEX_APEX_CORE_95A.json",
)


class ApexV2GoldenTest(unittest.TestCase):
    def test_sources_match_main_97f117af(self):
        for rel in APEX_V2_SOURCES:
            base = subprocess.check_output(["git", "show", f"{BASE}:{rel}"], cwd=REPO)
            current = (REPO / rel).read_bytes()
            if current != base:
                self.fail(f"{rel} differs from {BASE}")

    def test_shared_start_is_still_print_start(self):
        text = (REPO / "resources/profiles/IdeaFormer/machine/fdm_vertex_apex_common.json").read_text()
        self.assertIn('"machine_start_gcode": "PRINT_START\\n', text)
        self.assertIn("PRINT_END", text)


if __name__ == "__main__":
    unittest.main()
