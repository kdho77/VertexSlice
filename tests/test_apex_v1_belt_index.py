"""Apex V1 belt index. Synthetic toolpaths only — no patient meshes.

The end move is the Apex V1 change under test. Apex V2 keeps the slicer's
text except the shared Y floor: a non-extruding Y below 0 becomes Y0.090.
Files that already sit at or above that floor stay the same string. Belt travel includes startup priming, the print, and the absolute index move.
The end belt line is always ``G1 Z740 F600``.
"""
from __future__ import annotations

import os

os.environ.setdefault("VERTEXSLICE_SLICE_WORKERS", "1")
os.environ.setdefault("VERTEXSLICE_SLICE_EXECUTOR", "thread")

import re
import sys
import unittest
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from server.printers import (  # noqa: E402
    APEX_V1_BELT_REVOLUTION_MM,
    APEX_V1_START_GCODE,
    PrinterLimitError,
    export_gcode,
    get_printer,
    measure_startup_belt,
    motion_summary,
)
from server.profile_registry import resolve_material  # noqa: E402
from tests.test_apex_v1_printer import synthetic_v2  # noqa: E402

REVOLUTION = Decimal("740")
# Captured from Apex V1 export of synthetic_v2() before the end sequence
# changed. Everything before the end retract must stay byte-identical.
_END_MARK = "\nM83\nG1 E-1 F1800\n"
GOLDEN_V1_BODY = """\
; HEADER_BLOCK_START
; synthetic paired-foot toolpath.
; HEADER_BLOCK_END

; printer_id = apex_v1
; machine_x_translation_mm = -5.000
; machine_x_center_mm = 135.000
; EXECUTABLE_BLOCK_START
M140 S60
M104 S225
M190 S60
M109 S225

T0
G90
M82
G21
M107

G92 X0 Y0 Z0 E0
G28 Y F1000
G28 X F1000

G0 X20 F1000
G0 Y10 F2000
G0 Y0 F200

G1 E10
G1 Z30 E40 F200

G91
G0 Z0.18
G90

G92 Z0
G92 E0
G1 E-1 F3900
G1 E0

M117 Apex V1 Printing
M83
M106 S127
M106 P1 S63
;LAYER_CHANGE
;Z:0.651
; foot left leader
G1 X135.000 Y0.090 F12000
G1 Z0.651 F12000
G1 X125.000 Y0.090 E0.50000 F600
G1 X145.000 Y1.200 E0.25000 F2100
G1 X155.000 Y0.090 F12000
G1 X155.000 Y2.000 E0.10000 F2100
;LAYER_CHANGE
;Z:1.301
; foot right
G1 X115.000 Y0.090 F12000
G1 X115.000 Y0.090 E0.40000 F600
G1 X140.000 Y3.500 E0.20000 F3600"""

# final logical Z, absolute index Z (always 740 mm), total commanded belt mm.
BELT_CASES = (
    ("200", "740", "770.18"),
    ("280", "740", "770.18"),
    ("322.8", "740", "770.18"),
    ("340", "740", "770.18"),
    ("400", "740", "770.18"),
    ("709.82", "740", "770.18"),
    ("710", "740", "770.18"),
    ("800", "740", "770.18"),
    ("1500", "740", "770.18"),
)
# final logical Z values where Z740 is a backward belt move (logical Z > 740).
BACKWARD_INDEX_FINAL_Z = ("800", "1500")
INSOLE_SIZES = (
    ("small", "200"),
    ("medium", "280"),
    ("reference", "322.8"),
    ("large", "340"),
)
MATERIALS = ("apex_core", "apex_comfort", "apex_forge", "apex_light")
_WORD = re.compile(r"([A-Za-z])([+-]?(?:\d+(?:\.\d*)?|\.\d+))")
_MOTION = {"G0", "G00", "G1", "G01", "G2", "G02", "G3", "G03"}


def insole_gcode(*, final_z: str, foot: str, regional: bool) -> str:
    """One synthetic insole. ``final_z`` is belt travel after the start reset."""
    x_lead = "130.000" if foot == "left" else "180.000"
    x_end = "150.000" if foot == "left" else "200.000"
    if regional:
        hardness = [
            "; REGION hardness=soft",
            f"G1 X{x_lead} Y1.000 E0.05000 F2100",
            "; REGION hardness=firm",
            f"G1 X{x_end} Y2.400 E0.08000 F2100",
        ]
    else:
        hardness = [
            "; uniform hardness",
            f"G1 X{x_lead} Y1.000 E0.12000 F2100",
        ]
    lines = [
        "; HEADER_BLOCK_START",
        "; synthetic insole. No patient geometry.",
        f"; foot={foot} regional={int(regional)} belt_z={final_z}",
        "; HEADER_BLOCK_END",
        "",
        "; EXECUTABLE_BLOCK_START",
        "PRINT_START",
        "M104 S225",
        "M106 S127",
        "M106 P1 S63",
        ";LAYER_CHANGE",
        f"; foot {foot}",
        f"G1 X{x_lead} Y0.090 F12000",
        f"G1 Z{final_z} F12000",
        f"G1 X{x_end} Y1.200 E0.50000 F600",
        *hardness,
        ";LAYER_CHANGE",
        f"G1 X{x_end} Y3.000 E0.20000 F2100",
        "M106 S0",
        "; filament end gcode ",
        "M107",
        "G92 Z0 ; Set Belt to zero again",
        "G1 Z740 F300",
        "M104 S0",
        "M140 S0",
        "PRINT_END",
        "; EXECUTABLE_BLOCK_END",
        "; filament used [mm] = 1.00",
    ]
    return "\n".join(lines) + "\n"


def _code(line: str) -> str:
    return line.split(";", 1)[0].strip()


def _words(code: str) -> dict[str, Decimal]:
    return {match.group(1).upper(): Decimal(match.group(2)) for match in _WORD.finditer(code)}


def commanded_belt_mm(gcode: str) -> Decimal:
    """Independent belt sum. G92 does not move the belt."""
    logical = Decimal(0)
    travel = Decimal(0)
    absolute = True
    for raw in gcode.splitlines():
        code = _code(raw)
        if not code:
            continue
        token = code.split()[0].upper()
        words = _words(code)
        if token == "G90":
            absolute = True
        elif token == "G91":
            absolute = False
        elif token == "G92" and "Z" in words:
            logical = words["Z"]
        elif token in _MOTION and "Z" in words:
            if absolute:
                nxt = words["Z"]
                travel += nxt - logical
                logical = nxt
            else:
                travel += words["Z"]
                logical += words["Z"]
        elif token == "G28":
            axes = set(re.findall(r"\b([XYZ])\b", code.upper()))
            if not axes or "Z" in axes:
                raise AssertionError("unexpected Z home: " + code)
    return travel


def _commands(gcode: str) -> list[str]:
    return [code for raw in gcode.splitlines() if (code := _code(raw))]


def _body(gcode: str) -> str:
    head, _end, _tail = gcode.partition(_END_MARK)
    if not _end:
        raise AssertionError("missing Apex V1 end retract")
    return head


def _model_moves(gcode: str, stop: str) -> list[str]:
    lines = gcode.splitlines()
    start = lines.index(";LAYER_CHANGE")
    moves = []
    for line in lines[start:]:
        if line.startswith(stop):
            break
        code = _code(line)
        if code.startswith("G0") or code.startswith("G1"):
            moves.append(code)
    return moves


class BeltIndexTests(unittest.TestCase):
    def test_startup_advance_is_measured_from_the_start_block(self):
        lines = APEX_V1_START_GCODE.format(bed_temp=60, nozzle_temp=225).splitlines()
        advance, frame = measure_startup_belt(lines)
        self.assertEqual(advance, Decimal("30.18"))
        self.assertEqual(frame.logical_mm, Decimal(0))
        self.assertEqual(frame.travel_mm, Decimal(0))
        self.assertTrue(frame.absolute)
        # 30 mm absolute prime plus the relative 0.18 mm hop, nothing else.
        self.assertIn("G1 Z30 E40 F200", lines)
        self.assertIn("G0 Z0.18", lines)
        self.assertEqual(get_printer("apex_v1").belt_revolution_mm, APEX_V1_BELT_REVOLUTION_MM)
        self.assertEqual(APEX_V1_BELT_REVOLUTION_MM, REVOLUTION)
        self.assertIsNone(get_printer("apex_v2").belt_revolution_mm)

    def test_regression_v1_absolute_g1_z740_f600_v2_bytes_unchanged(self):
        raw = synthetic_v2()
        v2 = export_gcode(raw, "apex_v2", nozzle_c=225, material_bed_c=0)
        self.assertIn("G1 Z740 F300", v2)
        self.assertNotIn("G1 Z740 F600", v2)
        self.assertNotIn("G1 Z709.82", v2)
        v1 = export_gcode(raw, "apex_v1", nozzle_c=225, material_bed_c=0)
        index_lines = [
            line for line in v1.splitlines() if _code(line).startswith("G1 Z") and _code(line).endswith("F600")
        ]
        self.assertEqual(index_lines, ["G1 Z740 F600"])
        self.assert_indexed(v1, index_z="740", total="770.18")

    def test_v1_body_matches_main_and_v2_clamps_only_negative_travel_y(self):
        raw = synthetic_v2()
        v2 = export_gcode(raw, "apex_v2", nozzle_c=225, material_bed_c=0)
        # This fixture's three travels sit below Y 0. The floor rewrites only
        # that Y word. Apex V2 still does not grow a belt-index move.
        self.assertEqual(len(raw.splitlines()), len(v2.splitlines()))
        changed = [(old, new) for old, new in zip(raw.splitlines(), v2.splitlines()) if old != new]
        self.assertEqual(
            changed,
            [
                ("G1 X140.000 Y-0.106 F12000", "G1 X140.000 Y0.090 F12000"),
                ("G1 X160.000 Y-0.310 F12000", "G1 X160.000 Y0.090 F12000"),
                ("G1 X120.000 Y-0.029 F12000", "G1 X120.000 Y0.090 F12000"),
            ],
        )
        self.assertNotIn("G1 Z709.82", v2)
        self.assertIn("G1 Z740 F300", v2)
        v1 = export_gcode(raw, "apex_v1", nozzle_c=225, material_bed_c=0)
        self.assertEqual(_body(v1), GOLDEN_V1_BODY)
        self.assertTrue(
            v1.endswith(
                "M104 S0\nM140 S0\nM117 Print Complete\n"
                "; EXECUTABLE_BLOCK_END\n"
                "; filament used [mm] = 12.34\n"
                "; total layer number: 2\n"
            )
        )
        self.assertIn("G1 Z740 F600", v1)
        self.assertEqual(v1.count("G1 Z740 F600"), 1)
        self.assert_indexed(v1, index_z="740", total="770.18")
        self.assert_toolpath_preserved(raw, v1)

    def test_configured_revolution_and_startup_are_not_hardcoded(self):
        raw = synthetic_v2()
        spec = get_printer("apex_v1")
        custom = replace(
            spec,
            belt_revolution_mm=Decimal("800"),
            belt_index_feed_mm_min=Decimal("450"),
        )
        with mock.patch("server.printers.get_printer", return_value=custom):
            exported = export_gcode(raw, "apex_v1", nozzle_c=225, material_bed_c=0)
        self.assertIn("G1 Z800 F450", exported)
        self.assertNotIn("G1 Z769.82 F450", exported)
        self.assertEqual(commanded_belt_mm(exported), Decimal("830.18"))

        longer_prime = APEX_V1_START_GCODE.replace("G1 Z30 E40 F200", "G1 Z25 E40 F200")
        with mock.patch("server.printers.APEX_V1_START_GCODE", longer_prime):
            shifted = export_gcode(raw, "apex_v1", nozzle_c=225, material_bed_c=0)
        advance, _frame = measure_startup_belt(
            longer_prime.format(bed_temp=60, nozzle_temp=225).splitlines()
        )
        self.assertEqual(advance, Decimal("25.18"))
        self.assertIn("G1 Z740 F600", shifted)
        self.assertEqual(commanded_belt_mm(shifted), Decimal("765.18"))
        self.assertEqual(_body(shifted).count("G1 Z25 E40 F200"), 1)

    def test_material_size_foot_and_hardness_matrix(self):
        expected = {final: (index_z, total) for final, index_z, total in BELT_CASES}
        for material_id in MATERIALS:
            spec = resolve_material(material_id)
            bed = 60 if spec.bed_c == 0 else spec.bed_c
            for size, final_z in INSOLE_SIZES:
                index_z, total = expected[final_z]
                for foot in ("left", "right"):
                    for regional in (False, True):
                        raw = insole_gcode(final_z=final_z, foot=foot, regional=regional)
                        with self.subTest(material=material_id, size=size, foot=foot, regional=regional):
                            v2 = export_gcode(raw, "apex_v2", nozzle_c=spec.nozzle_c, material_bed_c=spec.bed_c)
                            self.assertIs(v2, raw)
                            self.assertEqual(v2.encode("utf-8"), raw.encode("utf-8"))
                            self.assertNotIn("G1 Z709.82", v2)
                            self.assertEqual(v2.count("G1 Z740 F300"), 1)
                            v1 = export_gcode(
                                raw,
                                "apex_v1",
                                nozzle_c=spec.nozzle_c,
                                material_bed_c=spec.bed_c,
                            )
                            self.assert_indexed(v1, index_z=index_z, total=total)
                            self.assertIn(f"M104 S{spec.nozzle_c}", v1)
                            self.assertIn(f"M109 S{spec.nozzle_c}", v1)
                            self.assertIn(f"M140 S{bed}", v1)
                            self.assertIn(f"M190 S{bed}", v1)
                            self.assert_toolpath_preserved(raw, v1)
                            body = _body(v1)
                            self.assertIn(f"G1 Z{final_z} F12000", body)
                            self.assertNotIn(f"G1 Z{index_z}", body)
                            self.assertNotIn("M104 S0", body)
                            self.assertNotIn("M140 S0", body)
                            if regional:
                                self.assertIn("; REGION hardness=firm", body)
                            else:
                                self.assertIn("; uniform hardness", body)
                                self.assertNotIn("; REGION", body)

    def test_jobs_longer_than_one_revolution_stay_forward(self):
        expected = {final: (index_z, total) for final, index_z, total in BELT_CASES}
        for final_z in ("400", "709.82", "710", "800", "1500"):
            index_z, total = expected[final_z]
            raw = insole_gcode(final_z=final_z, foot="left", regional=False)
            with self.subTest(final_z=final_z):
                v2 = export_gcode(raw, None, nozzle_c=225, material_bed_c=0)
                self.assertIs(v2, raw)
                v1 = export_gcode(raw, "apex_v1", nozzle_c=225, material_bed_c=0)
                self.assert_indexed(v1, index_z=index_z, total=total)
                if final_z in BACKWARD_INDEX_FINAL_Z:
                    self.assertLess(Decimal(index_z), Decimal(final_z))
                else:
                    self.assertGreater(Decimal(index_z), Decimal(final_z))
                self.assert_toolpath_preserved(raw, v1)
                self.assertEqual(v1.count("G1 Z740 F600"), 1)

    def test_consecutive_jobs_use_absolute_index_destination(self):
        """Every export ends with the same absolute belt index move."""
        index_lines = []
        for final_z in ("200", "340", "800", "1500"):
            raw = insole_gcode(final_z=final_z, foot="right", regional=True)
            v2 = export_gcode(raw, "apex_v2", nozzle_c=245, material_bed_c=0)
            self.assertIs(v2, raw)
            v1 = export_gcode(raw, "apex_v1", nozzle_c=245, material_bed_c=0)
            travel = commanded_belt_mm(v1)
            self.assertEqual(travel, Decimal("770.18"))
            index_lines.append(next(line for line in v1.splitlines() if line.startswith("G1 Z") and "F600" in line))
            self.assert_toolpath_preserved(raw, v1)
        self.assertEqual(index_lines, ["G1 Z740 F600"] * 4)

    def test_midprint_coordinate_reset_does_not_accumulate(self):
        raw = insole_gcode(final_z="1", foot="left", regional=False)
        raw = raw.replace(
            "G1 Z1 F12000\n",
            "G1 Z100 F12000\nG92 Z0\nG1 Z50 F12000\n",
        )
        v1 = export_gcode(raw, "apex_v1", nozzle_c=225, material_bed_c=0)
        # Physical print travel is 150 mm. Logical Z is 50 after the reset.
        self.assertIn("G1 Z740 F600", v1)
        self.assertEqual(commanded_belt_mm(v1), Decimal("870.18"))
        self.assert_indexed(v1, index_z="740", total="870.18")
        body = _body(v1)
        self.assertIn("G1 Z100 F12000", body)
        self.assertIn("G92 Z0", body)
        self.assertIn("G1 Z50 F12000", body)

    def test_relative_belt_move_is_included(self):
        raw = insole_gcode(final_z="10", foot="right", regional=False)
        raw = raw.replace(
            "G1 Z10 F12000\n",
            "G1 Z10 F12000\nG91\nG1 Z15 F1000\nG90\n",
        )
        v1 = export_gcode(raw, "apex_v1", nozzle_c=260, material_bed_c=0)
        self.assert_indexed(v1, index_z="740", total="770.18")
        self.assertIn("G91\nG1 Z15 F1000\nG90\n", v1)

    def test_z_home_is_not_guessed(self):
        raw = insole_gcode(final_z="200", foot="left", regional=False)
        raw = raw.replace(";LAYER_CHANGE\n", ";LAYER_CHANGE\nG28\n", 1)
        with self.assertRaises(PrinterLimitError) as caught:
            export_gcode(raw, "apex_v1", nozzle_c=225, material_bed_c=0)
        self.assertIn("Z home", str(caught.exception))

    def assert_indexed(self, gcode: str, *, index_z: str, total: str) -> None:
        travel = commanded_belt_mm(gcode)
        self.assertEqual(travel, Decimal(total))
        commands = _commands(gcode)
        # The start block also emits M83. The shutdown is the last one, and
        # nothing executable follows the print-complete line.
        end_at = max(index for index, command in enumerate(commands) if command == "M83")
        self.assertEqual(
            commands[end_at:],
            [
                "M83",
                "G1 E-1 F1800",
                "M107",
                "M106 P1 S0",
                "G90",
                "G28 Y",
                "G28 X",
                f"G1 Z{index_z} F600",
                "M400",
                "G92 Z0",
                "G92 E0",
                "M82",
                "M104 S0",
                "M140 S0",
                "M117 Print Complete",
            ],
        )
        self.assertEqual(commands.count("M104 S0"), 1)
        self.assertEqual(commands.count("M140 S0"), 1)
        self.assertEqual([line for line in commands if line in {"G90", "G91"}][-1], "G90")
        self.assertEqual([line for line in commands if line in {"M82", "M83"}][-1], "M82")

    def assert_toolpath_preserved(self, source: str, exported: str) -> None:
        before = _model_moves(source, "; filament end gcode")
        after = _model_moves(exported, "M83")
        self.assertGreaterEqual(len(before), 3)
        self.assertEqual(len(before), len(after))
        for original, shifted in zip(before, after):
            old = _words(original)
            new = _words(shifted)
            for axis in ("Z", "E", "F"):
                self.assertEqual(new.get(axis), old.get(axis), (original, shifted, axis))
            if "Y" in old and old["Y"] < 0:
                self.assertEqual(new.get("Y"), Decimal("0.090"))
            else:
                self.assertEqual(new.get("Y"), old.get("Y"), (original, shifted))
            if "X" in old:
                self.assertEqual(new["X"] - old["X"], Decimal("-5"))
            else:
                self.assertNotIn("X", new)
        v2_stats = motion_summary(source)
        v1_stats = motion_summary(exported)
        self.assertEqual(v1_stats["layers"], v2_stats["layers"])
        self.assertAlmostEqual(v1_stats["extrusion_e"], v2_stats["extrusion_e"], places=5)
        self.assertEqual(v1_stats["extrusion_count"], v2_stats["extrusion_count"])


if __name__ == "__main__":
    unittest.main()
