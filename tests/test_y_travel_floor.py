"""Non-extruding Y below 0 is clamped on every printer. Extruding Y below 0 is refused.

The synthetic file stands in for one export: a header travel, a leader, a
belt-index move, and an end-block travel. No patient mesh.
"""
from __future__ import annotations

import os

os.environ.setdefault("VERTEXSLICE_SLICE_WORKERS", "1")
os.environ.setdefault("VERTEXSLICE_SLICE_EXECUTOR", "thread")

import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from server.printers import (  # noqa: E402
    APEX_V1_Y_TRAVEL_FLOOR_MM,
    PrinterLimitError,
    apply_y_travel_floor,
    export_gcode,
    motion_summary,
)
from tests.test_apex_v1_printer import synthetic_v2  # noqa: E402


def _with_bookend_travels(text: str) -> str:
    """Put negative travels where the model window does not look: header and end.

    The end block switches to G91 before the bare belt index. These travels
    stay in front of that switch, so X140 is a coordinate and not +140 mm.
    """
    text = text.replace(
        "; EXECUTABLE_BLOCK_START\n",
        "G1 X30.000 Y-0.500 F1000 ; header travel\n; EXECUTABLE_BLOCK_START\n",
        1,
    )
    text = text.replace(
        "G90\nG91\n",
        "G1 X140.000 Y-0.220 Z740.000 F300 ; belt index\n"
        "G1 X50.000 Y-0.080 F9000 ; end travel\n"
        "G90\nG91\n",
        1,
    )
    return text


def _extruding_lines(text: str) -> list[str]:
    out = []
    for line in text.splitlines():
        code = line.split(";", 1)[0]
        if "E" not in code:
            continue
        words = {}
        for part in code.split():
            if len(part) > 1 and part[0] in "XYZE":
                try:
                    words[part[0]] = float(part[1:])
                except ValueError:
                    pass
        if words.get("E", 0.0) > 1e-9 and ("X" in words or "Y" in words):
            out.append(line)
    return out


def _changed_lines(before: str, after: str) -> list[tuple[int, str, str]]:
    before_lines = before.splitlines()
    after_lines = after.splitlines()
    if len(before_lines) != len(after_lines):
        raise AssertionError(f"line count {len(before_lines)} vs {len(after_lines)}")
    return [
        (index, old, new)
        for index, (old, new) in enumerate(zip(before_lines, after_lines), start=1)
        if old != new
    ]


class YTravelFloorTests(unittest.TestCase):
    def test_floor_constant_is_the_v1_value(self):
        self.assertEqual(APEX_V1_Y_TRAVEL_FLOOR_MM, 0.090)

    def test_only_travel_y_changes_on_the_default_printer(self):
        raw = _with_bookend_travels(synthetic_v2())
        exported = export_gcode(raw, "apex_v2", nozzle_c=225, material_bed_c=0)
        self.assertIs(apply_y_travel_floor(exported), exported)
        changed = _changed_lines(raw, exported)
        self.assertGreaterEqual(len(changed), 6)
        for _index, old, new in changed:
            self.assertTrue(old.split(";", 1)[0].strip().startswith("G1 ") or old.split(";", 1)[0].strip().startswith("G0 "))
            self.assertNotIn(" E", " " + old.split(";", 1)[0])
            old_words = old.split(";", 1)[0].split()
            new_words = new.split(";", 1)[0].split()
            self.assertEqual(
                [word for word in old_words if not word.startswith("Y")],
                [word for word in new_words if not word.startswith("Y")],
            )
            self.assertLess(float(old_words[old_words.index(next(w for w in old_words if w.startswith("Y")))][1:]), 0.0)
            self.assertEqual(new_words[new_words.index(next(w for w in new_words if w.startswith("Y")))], "Y0.090")
        self.assertEqual(_extruding_lines(raw), _extruding_lines(exported))
        self.assertEqual(motion_summary(exported)["layers"], motion_summary(raw)["layers"])
        self.assertAlmostEqual(motion_summary(exported)["extrusion_e"], motion_summary(raw)["extrusion_e"], places=5)
        self.assertEqual(motion_summary(exported)["negative_y_travels"], 0)
        self.assertGreaterEqual(motion_summary(exported)["travel_y_min"], 0.0)
        self.assertLess(motion_summary(raw)["travel_y_min"], 0.0)
        self.assertIn("; total layer number: 2", exported)
        self.assertEqual(
            [line for line in raw.splitlines() if line.startswith("M73 ") or line.startswith("; estimated")],
            [line for line in exported.splitlines() if line.startswith("M73 ") or line.startswith("; estimated")],
        )
        self.assertIn("G1 X30.000 Y0.090 F1000 ; header travel", exported)
        self.assertIn("G1 X140.000 Y0.090 Z740.000 F300 ; belt index", exported)
        self.assertIn("G1 Z740 F300", exported)
        self.assertIn("G1 X50.000 Y0.090 F9000 ; end travel", exported)
        self.assertIn("G1 X140.000 Y0.090 F12000", exported)

    def test_v1_clamps_header_travel_without_a_second_y_implementation(self):
        raw = _with_bookend_travels(synthetic_v2())
        exported = export_gcode(raw, "apex_v1", nozzle_c=225, material_bed_c=0)
        self.assertIn("G1 X30.000 Y0.090 F1000 ; header travel", exported)
        self.assertNotIn("Y-0.500", exported)
        self.assertNotIn("Y-0.220", exported)
        self.assertNotIn("Y-0.080", exported)
        self.assertEqual(motion_summary(exported)["negative_y_travels"], 0)
        self.assertGreaterEqual(motion_summary(exported)["travel_y_min"], 0.0)
        self.assertAlmostEqual(motion_summary(exported)["extrusion_e"], motion_summary(raw)["extrusion_e"], places=5)
        self.assertEqual(motion_summary(exported)["layers"], 2)
        # Model X still moves by the V1 translation. Header lines are outside that shift.
        self.assertIn("G1 X135.000 Y0.090 F12000", exported)
        self.assertNotIn("G1 X140.000 Y0.090 F12000", exported)

    def test_y0_and_positive_travel_stay_put(self):
        text = "\n".join(
            [
                "G0 Y0 F200",
                "G1 X10.000 Y0.090 F12000",
                "G1 X10.000 Y1.200 E0.10000 F600",
                "G28 Y",
            ]
        ) + "\n"
        self.assertIs(apply_y_travel_floor(text), text)
        self.assertIs(export_gcode(text, None, nozzle_c=225), text)

    def test_extruding_y_below_zero_is_refused_on_every_printer(self):
        text = synthetic_v2(extrusion_y="-0.010")
        for printer in (None, "apex_v2", "apex_v1"):
            with self.assertRaises(PrinterLimitError) as caught:
                export_gcode(text, printer, nozzle_c=225, material_bed_c=0)
            self.assertIn("Y", str(caught.exception))
            self.assertIn("below Y 0", str(caught.exception))

    def test_end_block_extrusion_below_zero_is_refused(self):
        text = synthetic_v2().replace(
            "G28 Y ; Home Y\n",
            "G1 X40.000 Y-0.010 E0.05000 F600\nG28 Y ; Home Y\n",
            1,
        )
        with self.assertRaises(PrinterLimitError) as caught:
            export_gcode(text, "apex_v2", nozzle_c=225)
        self.assertIn("below Y 0", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
