"""Apex V1 belt reference and end index. Synthetic toolpaths only, no patient meshes.

Apex V1 sets Z zero once, before priming, and keeps it for the whole job.
Every absolute print Z is offset by the measured priming advance (30.18 mm),
the job ends with absolute ``G1 Z784.5 F600``, and priming + print + index
matches the measured 784.5 mm full rotation. Oversized prints are refused.
Apex V2 keeps the slicer's text except the shared Y floor.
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
    measure_priming_advance,
    motion_summary,
)
from server.profile_registry import resolve_material  # noqa: E402
from tests.test_apex_v1_printer import synthetic_v2  # noqa: E402

REVOLUTION = Decimal("784.5")
PRIMING = Decimal("30.18")
_END_MARK = "\nM83\nG1 E-1 F1800\n"
# Apex V1 export of synthetic_v2() up to the end retract. Only the post-priming
# G92 Z0 is gone and print Z is +30.18 versus the previous reference.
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
G1 Z30.831 F12000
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

INSOLE_SIZES = (
    ("small", "200"),
    ("medium", "280"),
    ("reference", "322.8"),
    ("large", "340"),
)
MATERIALS = ("apex_core", "apex_comfort", "apex_forge", "apex_bounce", "apex_light")
_WORD = re.compile(r"([A-Za-z])([+-]?(?:\d+(?:\.\d*)?|\.\d+))")
_MOTION = {"G0", "G00", "G1", "G01", "G2", "G02", "G3", "G03"}


def insole_gcode(*, final_z: str, foot: str, regional: bool) -> str:
    """One synthetic insole. ``final_z`` is the slicer's last absolute belt Z."""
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


def z_deltas(gcode: str) -> list[Decimal]:
    """Every belt (Z) delta in file order. G92 moves nothing."""
    logical = Decimal(0)
    absolute = True
    deltas = []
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
            step = words["Z"] - logical if absolute else words["Z"]
            logical += step
            deltas.append(step)
    return deltas


def belt_breakdown(gcode: str) -> tuple[Decimal, Decimal, Decimal]:
    """(priming, print, index) physical belt travel, split at the start and end markers."""
    lines = gcode.splitlines()
    first_model = lines.index(";LAYER_CHANGE")
    end_at = len(lines) - 1 - lines[::-1].index("M83")
    priming = commanded_belt_mm("\n".join(lines[:first_model]))
    whole_to_end = commanded_belt_mm("\n".join(lines[:end_at]))
    return priming, whole_to_end - priming, commanded_belt_mm(gcode) - whole_to_end


def _offset(value: str) -> str:
    return format(Decimal(value) + PRIMING, "f")


class BeltIndexTests(unittest.TestCase):
    def test_priming_advance_is_measured_and_z_is_zeroed_before_priming(self):
        lines = APEX_V1_START_GCODE.format(bed_temp=60, nozzle_temp=225).splitlines()
        advance, frame = measure_priming_advance(lines)
        self.assertEqual(advance, PRIMING)
        self.assertEqual(frame.logical_mm, PRIMING)
        self.assertTrue(frame.absolute)
        z_resets = [index for index, line in enumerate(lines) if line.startswith("G92") and " Z" in line]
        self.assertEqual(z_resets, [lines.index("G92 X0 Y0 Z0 E0")])
        self.assertLess(z_resets[0], lines.index("G1 Z30 E40 F200"))
        self.assertNotIn("G92 Z0", lines)
        self.assertIn("G0 Z0.18", lines)
        self.assertIn("G92 E0", lines)
        self.assertEqual(get_printer("apex_v1").belt_revolution_mm, REVOLUTION)
        self.assertEqual(APEX_V1_BELT_REVOLUTION_MM, REVOLUTION)
        self.assertIsNone(get_printer("apex_v2").belt_revolution_mm)

    def test_start_reset_after_priming_is_refused(self):
        lines = APEX_V1_START_GCODE.format(bed_temp=60, nozzle_temp=225).splitlines()
        lines.insert(lines.index("G92 E0"), "G92 Z0")
        with self.assertRaises(PrinterLimitError):
            measure_priming_advance(lines)

    def test_v2_output_is_byte_identical(self):
        raw = synthetic_v2()
        v2 = export_gcode(raw, "apex_v2", nozzle_c=225, material_bed_c=0)
        changed = [(old, new) for old, new in zip(raw.splitlines(), v2.splitlines()) if old != new]
        self.assertEqual(len(raw.splitlines()), len(v2.splitlines()))
        self.assertEqual(
            changed,
            [
                ("G1 X140.000 Y-0.106 F12000", "G1 X140.000 Y0.090 F12000"),
                ("G1 X160.000 Y-0.310 F12000", "G1 X160.000 Y0.090 F12000"),
                ("G1 X120.000 Y-0.029 F12000", "G1 X120.000 Y0.090 F12000"),
            ],
        )
        self.assertIn("G1 Z740 F300", v2)
        self.assertIn("G1 Z0.651 F12000", v2)
        self.assertNotIn("G1 Z740 F600", v2)
        self.assertNotIn("G1 Z770.18 F600", v2)
        self.assertNotIn("G1 Z784.5 F600", v2)
        for final_z in ("200", "322.8", "709.82", "800", "1500"):
            raw = insole_gcode(final_z=final_z, foot="right", regional=True)
            for printer in ("apex_v2", None):
                with self.subTest(final_z=final_z, printer=printer):
                    out = export_gcode(raw, printer, nozzle_c=225, material_bed_c=0)
                    self.assertIs(out, raw)

    def test_v1_body_golden(self):
        v1 = export_gcode(synthetic_v2(), "apex_v1", nozzle_c=225, material_bed_c=0)
        self.assertEqual(_body(v1), GOLDEN_V1_BODY)
        self.assertTrue(
            v1.endswith(
                "M104 S0\nM140 S0\nM117 Print Complete\n"
                "; EXECUTABLE_BLOCK_END\n"
                "; filament used [mm] = 12.34\n"
                "; total layer number: 2\n"
            )
        )
        self.assert_indexed(v1)
        self.assert_toolpath_preserved(synthetic_v2(), v1)

    def test_normal_length_prints(self):
        for material_id in MATERIALS:
            spec = resolve_material(material_id)
            bed = 60 if spec.bed_c == 0 else spec.bed_c
            for size, final_z in INSOLE_SIZES:
                for foot in ("left", "right"):
                    for regional in (False, True):
                        raw = insole_gcode(final_z=final_z, foot=foot, regional=regional)
                        with self.subTest(material=material_id, size=size, foot=foot, regional=regional):
                            v1 = export_gcode(raw, "apex_v1", nozzle_c=spec.nozzle_c, material_bed_c=spec.bed_c)
                            self.assert_indexed(v1)
                            body = _body(v1)
                            self.assertIn(f"G1 Z{_offset(final_z)} F12000", body)
                            self.assertNotIn(f"G1 Z{final_z} F12000", body)
                            self.assertIn(f"M109 S{spec.nozzle_c}", v1)
                            self.assertIn(f"M190 S{bed}", v1)
                            self.assertNotIn("M104 S0", body)
                            self.assertNotIn("M140 S0", body)
                            self.assert_toolpath_preserved(raw, v1)
                            priming, printing, index = belt_breakdown(v1)
                            self.assertEqual(priming, PRIMING)
                            self.assertEqual(printing, Decimal(final_z))
                            self.assertEqual(index, REVOLUTION - PRIMING - Decimal(final_z))

    def test_calibrated_index_travel_supersedes_legacy_reference(self):
        # The old iFactory start reset Z after priming; its Z740 end command
        # advanced a further 740 mm in that frame. Its 770.18 mm total was
        # 14.32 mm below the newly measured 784.5 mm full commanded revolution.
        # Keep a single reference and verify that the calibrated correction is
        # applied exactly once, regardless of print length.
        for final_z in ("200", "271.2", "327.871", "340"):
            with self.subTest(final_z=final_z):
                legacy = (
                    "G90\nG92 Z0\nG1 Z30 E40 F200\nG91\nG0 Z0.18\nG90\n"
                    "G92 Z0\n"
                    f"G1 Z{final_z} F12000\nG1 Z740 F1800\nG92 Z0\n"
                )
                raw = insole_gcode(final_z=final_z, foot="left", regional=True)
                exported = export_gcode(raw, "apex_v1", nozzle_c=225, material_bed_c=0)
                self.assertEqual(commanded_belt_mm(legacy), Decimal("770.18"))
                self.assertEqual(commanded_belt_mm(exported), REVOLUTION)
                self.assertEqual(commanded_belt_mm(exported) - commanded_belt_mm(legacy), Decimal("14.32"))
                self.assertTrue(all(step >= 0 for step in z_deltas(exported)))

    def test_only_end_destination_changes_from_770_18_reference(self):
        raw = synthetic_v2()
        current = get_printer("apex_v1")
        previous = replace(current, belt_revolution_mm=Decimal("770.18"))
        with mock.patch("server.printers.get_printer", return_value=previous):
            before = export_gcode(raw, "apex_v1", nozzle_c=225, material_bed_c=0)
        after = export_gcode(raw, "apex_v1", nozzle_c=225, material_bed_c=0)
        self.assertEqual(before.count("G1 Z770.18 F600"), 1)
        self.assertEqual(after, before.replace("G1 Z770.18 F600", "G1 Z784.5 F600", 1))

    def test_784_5_boundary_is_allowed_with_no_backward_move(self):
        raw = insole_gcode(final_z="754.32", foot="left", regional=False)
        v1 = export_gcode(raw, "apex_v1", nozzle_c=225, material_bed_c=0)
        self.assertIn("G1 Z784.5 F12000", _body(v1))
        self.assert_indexed(v1)
        self.assertEqual(belt_breakdown(v1), (PRIMING, Decimal("754.32"), Decimal(0)))

    def test_oversized_prints_are_rejected(self):
        for final_z in ("754.33", "755", "800", "1500"):
            raw = insole_gcode(final_z=final_z, foot="left", regional=False)
            with self.subTest(final_z=final_z):
                with self.assertRaises(PrinterLimitError) as caught:
                    export_gcode(raw, "apex_v1", nozzle_c=225, material_bed_c=0)
                message = str(caught.exception)
                self.assertIn(f"belt Z {_offset(final_z)} mm", message)
                self.assertIn("past the 784.5 mm belt revolution", message)
                self.assertIn("belt seam", message)
                self.assertIs(export_gcode(raw, "apex_v2", nozzle_c=225, material_bed_c=0), raw)

    def test_three_consecutive_prints_return_to_the_same_belt_section(self):
        position = Decimal(0)
        rows = []
        for final_z in ("200", "322.8", "600"):
            raw = insole_gcode(final_z=final_z, foot="right", regional=True)
            v1 = export_gcode(raw, "apex_v1", nozzle_c=245, material_bed_c=0)
            travel = commanded_belt_mm(v1)
            position += travel
            rows.append((final_z, *belt_breakdown(v1), travel, position % REVOLUTION))
            self.assertEqual(travel, REVOLUTION)
            self.assertEqual(position % REVOLUTION, 0)
        self.assertEqual(position, 3 * REVOLUTION)
        self.assertEqual([row[1] for row in rows], [PRIMING] * 3)
        self.assertEqual(len({row[3] for row in rows}), 3)

    def test_no_negative_z_delta_in_any_v1_file(self):
        cases = [synthetic_v2()] + [
            insole_gcode(final_z=final_z, foot=foot, regional=regional)
            for final_z in ("0.2", "200", "322.8", "740", "754.32")
            for foot in ("left", "right")
            for regional in (False, True)
        ]
        for raw in cases:
            v1 = export_gcode(raw, "apex_v1", nozzle_c=225, material_bed_c=0)
            deltas = z_deltas(v1)
            self.assertTrue(deltas)
            self.assertTrue(all(step >= 0 for step in deltas), deltas)

    def test_backward_belt_move_in_print_is_refused(self):
        raw = insole_gcode(final_z="100", foot="left", regional=False)
        raw = raw.replace("G1 Z100 F12000\n", "G1 Z100 F12000\nG1 Z50 F12000\n")
        with self.assertRaises(PrinterLimitError) as caught:
            export_gcode(raw, "apex_v1", nozzle_c=225, material_bed_c=0)
        self.assertIn("backward", str(caught.exception))

    def test_midprint_z_reset_is_refused(self):
        raw = insole_gcode(final_z="1", foot="left", regional=False)
        raw = raw.replace("G1 Z1 F12000\n", "G1 Z100 F12000\nG92 Z0\nG1 Z50 F12000\n")
        with self.assertRaises(PrinterLimitError) as caught:
            export_gcode(raw, "apex_v1", nozzle_c=225, material_bed_c=0)
        self.assertIn("G92 Z", str(caught.exception))

    def test_relative_belt_move_is_physical_and_not_offset(self):
        raw = insole_gcode(final_z="10", foot="right", regional=False)
        raw = raw.replace("G1 Z10 F12000\n", "G1 Z10 F12000\nG91\nG1 Z15 F1000\nG90\n")
        v1 = export_gcode(raw, "apex_v1", nozzle_c=260, material_bed_c=0)
        self.assertIn("G1 Z40.18 F12000\nG91\nG1 Z15 F1000\nG90\n", v1)
        self.assert_indexed(v1)
        self.assertEqual(belt_breakdown(v1), (PRIMING, Decimal("25"), REVOLUTION - PRIMING - Decimal("25")))

    def test_configured_revolution_and_priming_are_not_hardcoded(self):
        raw = synthetic_v2()
        custom = replace(get_printer("apex_v1"), belt_revolution_mm=Decimal("800"), belt_index_feed_mm_min=Decimal("450"))
        with mock.patch("server.printers.get_printer", return_value=custom):
            exported = export_gcode(raw, "apex_v1", nozzle_c=225, material_bed_c=0)
        self.assertIn("G1 Z800 F450", exported)
        self.assertEqual(commanded_belt_mm(exported), Decimal("800"))

        shorter_prime = APEX_V1_START_GCODE.replace("G1 Z30 E40 F200", "G1 Z25 E40 F200")
        with mock.patch("server.printers.APEX_V1_START_GCODE", shorter_prime):
            shifted = export_gcode(raw, "apex_v1", nozzle_c=225, material_bed_c=0)
        self.assertIn("G1 Z25.831 F12000", shifted)
        self.assertIn("G1 Z784.5 F600", shifted)
        self.assertEqual(commanded_belt_mm(shifted), REVOLUTION)

    def test_z_home_is_not_guessed(self):
        raw = insole_gcode(final_z="200", foot="left", regional=False)
        raw = raw.replace(";LAYER_CHANGE\n", ";LAYER_CHANGE\nG28\n", 1)
        with self.assertRaises(PrinterLimitError) as caught:
            export_gcode(raw, "apex_v1", nozzle_c=225, material_bed_c=0)
        self.assertIn("Z home", str(caught.exception))

    def assert_indexed(self, gcode: str) -> None:
        self.assertEqual(commanded_belt_mm(gcode), REVOLUTION)
        self.assertTrue(all(step >= 0 for step in z_deltas(gcode)))
        commands = _commands(gcode)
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
                "G1 Z784.5 F600",
                "M400",
                "G92 Z0",
                "G92 E0",
                "M82",
                "M104 S0",
                "M140 S0",
                "M117 Print Complete",
            ],
        )
        # Heaters stay on until every belt move has finished.
        last_belt_move = max(i for i, c in enumerate(commands) if c.split()[0] in _MOTION and "Z" in _words(c))
        self.assertEqual(commands[last_belt_move], "G1 Z784.5 F600")
        self.assertEqual(commands[last_belt_move + 1], "M400")
        self.assertGreater(commands.index("M104 S0"), last_belt_move + 1)
        self.assertGreater(commands.index("M140 S0"), last_belt_move + 1)
        self.assertEqual(commands.count("M104 S0"), 1)
        self.assertEqual(commands.count("M140 S0"), 1)
        self.assertEqual(commands.count("G1 Z784.5 F600"), 1)

    def assert_toolpath_preserved(self, source: str, exported: str) -> None:
        before = _model_moves(source, "; filament end gcode")
        after = _model_moves(exported, "M83")
        self.assertGreaterEqual(len(before), 3)
        self.assertEqual(len(before), len(after))
        for original, shifted in zip(before, after):
            old = _words(original)
            new = _words(shifted)
            for axis in ("E", "F"):
                self.assertEqual(new.get(axis), old.get(axis), (original, shifted, axis))
            if "Z" in old:
                self.assertEqual(new["Z"] - old["Z"], PRIMING, (original, shifted))
            else:
                self.assertNotIn("Z", new)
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
