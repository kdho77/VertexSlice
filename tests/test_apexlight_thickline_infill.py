"""ApexLight V2 thick-infill artifacts (straight line, and gyroid at 20%).

The production ApexLight profile stays gyroid at 1.0 mm and 26%. These checks
cover the test-only overrides and the G-code sliced from
orthocad_sample_top_insole.stl through golden_env + h_curaE, then
finalize_apex_light and fill_forefoot_hollow. They do not slice.
"""
from __future__ import annotations

import json
import math
import re
import statistics
import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "validation"))

from apex_light import NOZZLE_C, PROCESS_OVERRIDES  # noqa: E402
from apex_toe_first import assert_toe_first_gcode  # noqa: E402
from server.chains.apex_light import golden_env  # noqa: E402

OVERRIDE = REPO / "experiments" / "apexlight-thickline" / "apexlight_v2_thickline_override.json"
GCODE = REPO / "experiments" / "apexlight-thickline" / "ApexLight_V2_thickline_test.gcode"
GYROID_OVERRIDE = REPO / "experiments" / "apexlight-thickline" / "apexlight_v2_thickgyroid_override.json"
GYROID_GCODE = REPO / "experiments" / "apexlight-thickline" / "ApexLight_V2_thickgyroid20_test.gcode"
_WORD = re.compile(r"([A-Z])(-?[\d.]+)")
_LEADER = {"Skirt", "Brim", "Support", "Support interface", "Prime tower", "Wipe tower"}
_WALLS = ("Outer wall", "Inner wall", "Overhang wall")


def _config(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    in_cfg = False
    for line in text.splitlines():
        if line.startswith("; CONFIG_BLOCK_START"):
            in_cfg = True
            continue
        if line.startswith("; CONFIG_BLOCK_END"):
            break
        if in_cfg and line.startswith("; ") and " = " in line:
            key, value = line[2:].split(" = ", 1)
            out[key] = value
    return out


def _features(text: str) -> dict:
    typ = ""
    x = y = None
    acc: dict[str, list[float]] = {}
    lengths: list[float] = []
    types: set[str] = set()
    even = [0.0, 0.0]
    odd = [0.0, 0.0]
    layer = -1
    for line in text.splitlines():
        raw = line.strip()
        if raw.startswith(";LAYER_CHANGE"):
            layer += 1
            continue
        if raw.startswith(";TYPE:"):
            typ = raw[6:].strip()
            types.add(typ)
            continue
        body = raw.split(";", 1)[0].strip()
        if not body.startswith(("G0", "G1")):
            continue
        words = dict(_WORD.findall(body))
        nx = float(words["X"]) if "X" in words else x
        ny = float(words["Y"]) if "Y" in words else y
        extrude = float(words["E"]) if "E" in words else 0.0
        if (
            typ
            and x is not None
            and nx is not None
            and ("X" in words or "Y" in words)
            and extrude > 0
        ):
            dist = math.hypot(nx - x, ny - y)
            if dist > 0.05:
                slot = acc.setdefault(typ, [0.0, 0.0])
                slot[0] += dist
                slot[1] += extrude
                if typ == "Sparse infill":
                    lengths.append(dist)
                    if dist > 0.5:
                        ang = abs(math.degrees(math.atan2(ny - y, nx - x))) % 180
                        near0 = min(ang, 180 - ang) <= 20
                        near90 = abs(ang - 90) <= 20
                        bucket = even if layer % 2 == 0 else odd
                        if near0:
                            bucket[0] += dist
                        elif near90:
                            bucket[1] += dist
        if nx is not None:
            x, y = nx, ny
    return {"acc": acc, "lengths": lengths, "types": types, "even": even, "odd": odd}


class ApexLightThickLineInfillTest(unittest.TestCase):
    def test_override_is_infill_only_and_production_profile_stays_gyroid(self):
        payload = json.loads(OVERRIDE.read_text(encoding="utf-8"))
        self.assertEqual(
            set(payload["process_overrides"]),
            {"sparse_infill_pattern", "sparse_infill_line_width"},
        )
        self.assertEqual(payload["process_overrides"]["sparse_infill_pattern"], "line")
        self.assertEqual(payload["process_overrides"]["sparse_infill_line_width"], "1.2168")
        self.assertEqual(payload["base_material"], "apex_light")
        self.assertEqual(payload["base_profile"], "apex-v2-insole-medium")
        self.assertEqual(PROCESS_OVERRIDES["sparse_infill_pattern"], "gyroid")
        self.assertNotIn("sparse_infill_line_width", PROCESS_OVERRIDES)
        self.assertEqual(PROCESS_OVERRIDES["sparse_infill_speed"], "26")

    def test_thickline_gcode_matches_production_except_line_infill(self):
        text = GCODE.read_text(encoding="utf-8", errors="replace")
        cfg = _config(text)
        override = json.loads(OVERRIDE.read_text(encoding="utf-8"))["process_overrides"]
        env = golden_env(REPO / "validation" / "test_models" / "orthocad_sample_top_insole.stl")
        expected_flow = float(PROCESS_OVERRIDES["sparse_infill_flow_ratio"]) * float(
            env["VS_FLOWMUL_INFILL"]
        )
        self.assertEqual(cfg["sparse_infill_pattern"], override["sparse_infill_pattern"])
        self.assertEqual(cfg["sparse_infill_line_width"], override["sparse_infill_line_width"])
        self.assertEqual(cfg["sparse_infill_density"], "26%")
        self.assertEqual(cfg["sparse_infill_speed"], PROCESS_OVERRIDES["sparse_infill_speed"])
        self.assertEqual(cfg["sparse_infill_flow_ratio"], f"{expected_flow:.4f}")
        self.assertEqual(cfg["nozzle_temperature"], str(NOZZLE_C))
        self.assertEqual(cfg["first_layer_temperature"], str(NOZZLE_C))
        self.assertEqual(cfg["layer_height"], "0.46")
        self.assertEqual(cfg["wall_loops"], "2")
        self.assertIn("PRINT_START", text)
        self.assertIn("PRINT_END", text)
        self.assertEqual(
            [line for line in text.splitlines() if "estimated printing time" in line],
            ["; estimated printing time (normal mode) = 1h 22m 6s"],
        )

        feats = _features(text)
        self.assertFalse(feats["types"] & _LEADER)
        wall_len = wall_e = 0.0
        for name in _WALLS:
            length, extrude = feats["acc"][name]
            wall_len += length
            wall_e += extrude
        infill_len, infill_e = feats["acc"]["Sparse infill"]
        ratio = (infill_e / infill_len) / (wall_e / wall_len)
        self.assertGreater(ratio, 1.33)
        self.assertLess(ratio, 1.37)
        median = statistics.median(feats["lengths"])
        self.assertGreater(median, 3.5)
        self.assertLess(median, 5.0)
        even0, even90 = feats["even"]
        odd0, odd90 = feats["odd"]
        self.assertGreater(even0, even90)
        self.assertGreater(odd90, odd0)
        self.assertEqual(assert_toe_first_gcode(text), [])

    def test_thick_gyroid_override_is_density_and_width_only(self):
        payload = json.loads(GYROID_OVERRIDE.read_text(encoding="utf-8"))
        self.assertEqual(
            set(payload["process_overrides"]),
            {"sparse_infill_pattern", "sparse_infill_density", "sparse_infill_line_width"},
        )
        self.assertEqual(payload["process_overrides"]["sparse_infill_pattern"], "gyroid")
        self.assertEqual(payload["process_overrides"]["sparse_infill_density"], "20%")
        self.assertEqual(payload["process_overrides"]["sparse_infill_line_width"], "1.2188")
        self.assertEqual(PROCESS_OVERRIDES["sparse_infill_pattern"], "gyroid")
        self.assertNotIn("sparse_infill_density", PROCESS_OVERRIDES)
        self.assertNotIn("sparse_infill_line_width", PROCESS_OVERRIDES)

    def test_thick_gyroid_gcode_is_20_percent_and_about_1_35x_wall(self):
        text = GYROID_GCODE.read_text(encoding="utf-8", errors="replace")
        cfg = _config(text)
        override = json.loads(GYROID_OVERRIDE.read_text(encoding="utf-8"))["process_overrides"]
        env = golden_env(REPO / "validation" / "test_models" / "orthocad_sample_top_insole.stl")
        expected_flow = float(PROCESS_OVERRIDES["sparse_infill_flow_ratio"]) * float(
            env["VS_FLOWMUL_INFILL"]
        )
        self.assertEqual(cfg["sparse_infill_pattern"], override["sparse_infill_pattern"])
        self.assertEqual(cfg["sparse_infill_pattern"], "gyroid")
        self.assertEqual(cfg["sparse_infill_density"], "20%")
        self.assertEqual(cfg["sparse_infill_line_width"], override["sparse_infill_line_width"])
        self.assertEqual(cfg["sparse_infill_speed"], PROCESS_OVERRIDES["sparse_infill_speed"])
        self.assertEqual(cfg["sparse_infill_flow_ratio"], f"{expected_flow:.4f}")
        self.assertEqual(cfg["nozzle_temperature"], str(NOZZLE_C))
        self.assertEqual(cfg["layer_height"], "0.46")
        self.assertEqual(cfg["wall_loops"], "2")
        self.assertIn("PRINT_START", text)
        self.assertIn("PRINT_END", text)
        self.assertEqual(
            [line for line in text.splitlines() if "estimated printing time" in line],
            ["; estimated printing time (normal mode) = 1h 21m 56s"],
        )
        feats = _features(text)
        self.assertFalse(feats["types"] & _LEADER)
        wall_len = wall_e = 0.0
        for name in _WALLS:
            length, extrude = feats["acc"][name]
            wall_len += length
            wall_e += extrude
        infill_len, infill_e = feats["acc"]["Sparse infill"]
        ratio = (infill_e / infill_len) / (wall_e / wall_len)
        self.assertGreater(ratio, 1.33)
        self.assertLess(ratio, 1.37)
        median = statistics.median(feats["lengths"])
        self.assertGreater(median, 0.7)
        self.assertLess(median, 2.0)
        self.assertEqual(assert_toe_first_gcode(text), [])


if __name__ == "__main__":
    unittest.main()
