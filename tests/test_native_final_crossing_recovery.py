"""Native travel meter versus final G-code crossing recovery.

The planner can keep a chord whose unrounded coordinates miss a wall. The
exported ``%.3f`` travel then crosses that wall, native validation still
passes, and ``validate_final_gcode`` rejects the file. Recovery runs only
after that inspection counts a crossing. A file that already passes stays
byte-for-byte identical. ``validate_final_gcode`` is not relaxed.
"""
from __future__ import annotations

import hashlib
import os
import sys
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("VERTEXSLICE_SLICE_WORKERS", "1")
os.environ.setdefault("VERTEXSLICE_SLICE_EXECUTOR", "thread")

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "validation"))
sys.path.insert(0, str(REPO / "experiments" / "native_slicer_handoff" / "engine"))
sys.path.insert(0, str(REPO / "scripts" / "g2b_heelmod"))

from check_travel_wall_crossings import travel_crosses_edge  # noqa: E402
from server.final_crossing_recovery import recover_final_crossings  # noqa: E402
from server.final_gcode import inspect_final_gcode, validate_final_gcode  # noqa: E402
from server.printers import PrinterLimitError, export_gcode  # noqa: E402
from tests.golden_gcode_suite import apply_production_flags  # noqa: E402
from tests.test_apex_v1_printer import synthetic_v2  # noqa: E402

PHASE1 = REPO / "experiments" / "native_slicer_handoff" / "phase1" / "ApexCore_Single_Insole.stl"
SAFE_SHA = "f0ec930b96634b54f67213255f19d90a5175d07119368594bd69e479d7d6602c"

# Printed inner wall from the mirrored ApexCore_Single_Insole first layer,
# and the travel the native planner kept.
_INNER_EDGE = (132.157, 1.313, 131.628, 1.379)
_RAW_START = (131.77264073280298, 1.36076537788365)
_RAW_END = (133.0457649690111, 0.5296585233306448)
_PRINTED_START = (131.773, 1.361)
_PRINTED_END = (133.046, 0.530)


def _with_model(lines: list[str]) -> str:
    text = synthetic_v2()
    start = text.index(";LAYER_CHANGE")
    end = text.index("; filament end gcode ")
    body = "\n".join([";LAYER_CHANGE", ";Z:1.000", "G1 Z1.000 F12000", *lines, ""])
    return text[:start] + body + text[end:]


def _unrecoverable_ride() -> str:
    """Travel that rides an inner bead. Both ends are the wall vertices."""
    return _with_model(
        [
            ";TYPE:Outer wall",
            "G1 X100.000 Y5.000 F12000",
            "G1 X120.000 Y5.000 E0.40000 F600",
            "G1 X120.000 Y15.000 E0.40000 F600",
            "G1 X100.000 Y15.000 E0.40000 F600",
            "G1 X100.000 Y5.000 E0.40000 F600",
            ";TYPE:Inner wall",
            "G1 X110.000 Y10.000 F12000",
            "G1 X118.000 Y10.000 E0.20000 F600",
            "G1 X110.000 Y10.000 F12000",
        ]
    )


class PrintedChordDiscrepancyTests(unittest.TestCase):
    def test_unrounded_chord_misses_and_printed_chord_crosses(self):
        raw_hit = travel_crosses_edge(
            _RAW_START[0], _RAW_START[1], _RAW_END[0], _RAW_END[1], *_INNER_EDGE
        )
        printed_hit = travel_crosses_edge(
            _PRINTED_START[0],
            _PRINTED_START[1],
            _PRINTED_END[0],
            _PRINTED_END[1],
            *_INNER_EDGE,
        )
        self.assertFalse(raw_hit)
        self.assertTrue(printed_hit)

    def test_recovery_clears_the_printed_inner_crossing(self):
        gcode = _with_model(
            [
                ";TYPE:Inner wall",
                "G1 X132.469 Y1.300 F12000",
                "G1 X132.157 Y1.313 E0.05000 F600",
                "G1 X131.628 Y1.379 E0.05000 F600",
                "G1 X132.797 Y1.300 E0.05000 F600",
                "G1 X132.469 Y1.300 E0.05000 F600",
                "G1 X131.773 Y1.361 F12000",
                "G1 X133.046 Y0.530 F12000",
            ]
        )
        before = inspect_final_gcode(gcode, "apex_v2")
        self.assertEqual(before["inner_crossings"], 1, before)
        recovered, diagnostics = recover_final_crossings(gcode, "apex_v2")
        after = inspect_final_gcode(recovered, "apex_v2")
        self.assertTrue(after["ok"], after)
        self.assertEqual(after["inner_crossings"], 0)
        self.assertEqual(after["perimeter_crossings"], 0)
        self.assertIsNotNone(diagnostics)
        self.assertEqual(diagnostics["crossings_before"]["inner"], 1)
        self.assertEqual(diagnostics["crossings_after"]["inner"], 0)
        self.assertNotIn("final_crossing_recovery", recovered)
        validate_final_gcode(recovered, "apex_v2")

    def test_unrecoverable_crossing_stays_rejected(self):
        gcode = _unrecoverable_ride()
        before = inspect_final_gcode(gcode, "apex_v2")
        self.assertGreater(before["inner_crossings"], 0, before)
        recovered, diagnostics = recover_final_crossings(gcode, "apex_v2")
        self.assertEqual(recovered, gcode)
        self.assertIsNotNone(diagnostics)
        self.assertGreater(diagnostics["crossings_after"]["inner"], 0)
        with self.assertRaises(PrinterLimitError) as caught:
            validate_final_gcode(recovered, "apex_v2")
        self.assertIn("inner_crossings", str(caught.exception))

    def test_passing_file_is_unchanged_and_does_not_activate(self):
        gcode = _with_model(
            [
                ";TYPE:Outer wall",
                "G1 X100.000 Y5.000 F12000",
                "G1 X110.000 Y5.000 E0.20000 F600",
                "G1 X110.000 Y8.000 F12000",
            ]
        )
        exported = export_gcode(gcode, "apex_v2", nozzle_c=225, material_bed_c=0)
        recovered, diagnostics = recover_final_crossings(exported, "apex_v2")
        self.assertIs(recovered, exported)
        self.assertIsNone(diagnostics)
        self.assertTrue(inspect_final_gcode(exported, "apex_v2")["ok"])


class NativeSliceRecoveryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        apply_production_flags()

    def _slice_phase1(self, *, mirrored: bool, printer: str = "apex_v2"):
        import native_orthotic
        from server.chains.apex_core import prepare_belt_stl
        from tests.golden_gcode_suite import _y_mirror_stl

        with tempfile.TemporaryDirectory() as tmp:
            source = PHASE1
            if mirrored:
                source = Path(tmp) / "mirrored.stl"
                _y_mirror_stl(PHASE1, source)
            placed, _meta = prepare_belt_stl(source)
            return native_orthotic.slice_stl(
                Path(placed),
                density_percent=26,
                material="apex_core",
                printer=printer,
            )

    def test_mirrored_insole_recovers_and_passes_final_validation(self):
        text, report = self._slice_phase1(mirrored=True, printer="apex_v2")
        inspected = inspect_final_gcode(text, "apex_v2")
        self.assertTrue(inspected["ok"], inspected)
        self.assertEqual(inspected["inner_crossings"], 0)
        self.assertEqual(inspected["perimeter_crossings"], 0)
        validate_final_gcode(text, "apex_v2")
        recovery = report.get("final_crossing_recovery")
        self.assertIsNotNone(recovery)
        self.assertTrue(recovery["activated"])
        self.assertGreaterEqual(recovery["crossings_before"]["inner"], 1)
        self.assertEqual(recovery["crossings_after"]["inner"], 0)
        self.assertGreaterEqual(recovery["recovery_attempts"], 1)
        self.assertIn("elapsed_ms", recovery)
        self.assertTrue(recovery["events"])
        self.assertIn("layer", recovery["events"][0])
        self.assertIn("crossing_type", recovery["events"][0])
        self.assertNotIn("final_crossing_recovery", text)
        self.assertNotIn("recovery_attempts", text)

    def test_already_safe_insole_stays_byte_identical(self):
        text, report = self._slice_phase1(mirrored=False, printer="apex_v2")
        digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
        self.assertEqual(digest, SAFE_SHA)
        self.assertNotIn("final_crossing_recovery", report)
        self.assertTrue(inspect_final_gcode(text, "apex_v2")["ok"])
        self.assertNotIn("final_crossing_recovery", text)


if __name__ == "__main__":
    unittest.main()
