"""Apex V1 is a machine profile on the existing slicer. Only native Core and Forge wall feeds change on V2.

The synthetic toolpath below stands in for one paired-foot export: a leader
travel, both feet, and the Klipper bookends the Apex V2 path emits today.
"""
from __future__ import annotations

import os

os.environ.setdefault("VERTEXSLICE_SLICE_WORKERS", "1")
os.environ.setdefault("VERTEXSLICE_SLICE_EXECUTOR", "thread")

import sys
import time
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
ENGINE = REPO / "experiments" / "native_slicer_handoff" / "engine"
sys.path.insert(0, str(ENGINE))

from decimal import Decimal  # noqa: E402

from server.printers import (  # noqa: E402
    APEX_V1_BELT_INDEX_FEED_MM_MIN,
    APEX_V1_START_GCODE,
    APEX_V1_X_TRANSLATION_MM,
    KLIPPER_COMMANDS,
    PrinterLimitError,
    UnknownPrinter,
    export_gcode,
    motion_summary,
    render_apex_v1_end_gcode,
    resolve_printer,
)
from server.profile_registry import resolve_material  # noqa: E402

PROFILE = "apex-v2-insole-95a"
KLIPPER_TOKENS = (
    "SET_PRINT_STATS_INFO",
    "SET_PRESSURE_ADVANCE",
    "SET_GCODE_OFFSET",
    "PRINT_START",
    "PRINT_END",
)


def synthetic_v2(*, extrusion_x: str = "130.000", extrusion_y: str = "0.090") -> str:
    """Deterministic Apex V2-shaped file. X values are the V2 placement."""
    return "\n".join(
        [
            "; HEADER_BLOCK_START",
            "; synthetic paired-foot toolpath.",
            "; HEADER_BLOCK_END",
            "",
            "; EXECUTABLE_BLOCK_START",
            "M73 P0 R0",
            "M201 X5000 Y5000 Z100 E5000",
            "M203 X500 Y500 Z20 E60",
            "M204 P10000 R1000 T10000",
            "M205 X10.00 Y10.00 Z0.40 E2.50",
            ";TYPE:Custom",
            "PRINT_START",
            "M104 S225",
            "M105",
            "M109 S225",
            "SET_PRESSURE_ADVANCE ADVANCE=0.05",
            "SET_GCODE_OFFSET Z=0",
            "G92 Y0.25",
            "M82 ;absolute extrusion mode",
            "M83 ;relative extrusion mode",
            "M106 S127",
            "M106 P1 S63",
            "SET_PRINT_STATS_INFO TOTAL_LAYER=2",
            ";LAYER_CHANGE",
            ";Z:0.651",
            "; foot left leader",
            "G1 X140.000 Y-0.106 F12000",
            "G1 Z0.651 F12000",
            f"G1 X{extrusion_x} Y{extrusion_y} E0.50000 F600",
            "G1 X150.000 Y1.200 E0.25000 F2100",
            "SET_PRINT_STATS_INFO CURRENT_LAYER=1",
            "G92 Y0.25",
            "G1 X160.000 Y-0.310 F12000",
            "G1 X160.000 Y2.000 E0.10000 F2100",
            ";LAYER_CHANGE",
            ";Z:1.301",
            "; foot right",
            "G1 X120.000 Y-0.029 F12000",
            "G1 X120.000 Y0.090 E0.40000 F600",
            "G1 X145.000 Y3.500 E0.20000 F3600",
            "M106 S0",
            "M106 P1 S0",
            ";TYPE:Custom",
            "; filament end gcode ",
            ";M106 P3 S0",
            "M107",
            "G92 E0 ; Set Extruder to zero",
            "G1 E-1 ; Retract 1mm",
            "G90",
            "G91",
            "G92 Z0 ; Set Belt to zero again",
            "G1 Z740 F300",
            "G28 Y ; Home Y",
            "G28 X ; Home X",
            "M104 S0 ; Extruder heater off",
            "M140 S0 ; Heated bed heater off",
            "G92 Z0",
            "M82 ;absolute extrusion mode",
            "M104 S0",
            "PRINT_END",
            "M73 P100 R0",
            "; EXECUTABLE_BLOCK_END",
            "; filament used [mm] = 12.34",
            "; total layer number: 2",
        ]
    ) + "\n"


def _command_lines(text: str) -> list[str]:
    out = []
    for line in text.splitlines():
        code = line.split(";", 1)[0].strip()
        if code:
            out.append(code)
    return out


def _between(lines: list[str], start: str, stop: str) -> list[str]:
    begin = lines.index(start) + 1
    end = begin
    while end < len(lines) and lines[end] != stop:
        end += 1
    return lines[begin:end]


class PrinterIdentityTests(unittest.TestCase):
    def test_omitted_printer_is_apex_v2(self):
        self.assertEqual(resolve_printer(None), "apex_v2")
        self.assertEqual(resolve_printer(""), "apex_v2")
        self.assertEqual(resolve_printer("   "), "apex_v2")
        self.assertEqual(resolve_printer("APEX_V2"), "apex_v2")
        self.assertEqual(resolve_printer("Apex_V1"), "apex_v1")

    def test_unknown_printer(self):
        with self.assertRaises(UnknownPrinter) as caught:
            resolve_printer("apex_v3")
        self.assertIn("apex_v1", str(caught.exception))
        self.assertIn("apex_v2", str(caught.exception))

    def test_v2_export_is_the_same_string_when_travel_y_is_legal(self):
        text = synthetic_v2().replace("Y-0.106", "Y1.106").replace("Y-0.310", "Y1.310").replace("Y-0.029", "Y1.029")
        self.assertNotIn("Y-", text)
        self.assertIs(export_gcode(text, None, nozzle_c=225, material_bed_c=0), text)
        self.assertIs(export_gcode(text, "apex_v2", nozzle_c=999, material_bed_c=70), text)

    def test_v2_clamps_negative_travel_y(self):
        text = synthetic_v2()
        exported = export_gcode(text, "apex_v2", nozzle_c=225, material_bed_c=0)
        self.assertEqual(motion_summary(exported)["negative_y_travels"], 0)
        self.assertGreaterEqual(motion_summary(exported)["travel_y_min"], 0.0)
        self.assertAlmostEqual(motion_summary(exported)["extrusion_e"], motion_summary(text)["extrusion_e"], places=5)
        self.assertEqual(motion_summary(exported)["layers"], motion_summary(text)["layers"])

    def test_translation_is_the_center_difference(self):
        self.assertEqual(APEX_V1_X_TRANSLATION_MM, -5.0)

    def test_materials_are_one_registry(self):
        from server.printers import list_printers

        payload = list_printers()
        self.assertTrue(payload["materials_shared"])
        self.assertTrue(payload["slicing_profiles_shared"])
        self.assertEqual(payload["default"], "apex_v2")
        ids = [row["id"] for row in payload["printers"]]
        self.assertEqual(ids, ["apex_v2", "apex_v1"])
        materials = [row["id"] for row in payload["materials"]]
        self.assertEqual(
            materials,
            ["apex_core", "apex_comfort", "apex_forge", "apex_bounce", "apex_light", "apex_vylon"],
        )
        v2 = payload["printers"][0]
        self.assertEqual(v2["y_travel_floor_mm"], 0.090)
        v1 = payload["printers"][1]
        self.assertEqual(v1["y_travel_floor_mm"], 0.090)
        self.assertEqual(v1["x_center_mm"], 135.0)
        self.assertEqual(v1["x_translation_mm"], -5.0)
        self.assertEqual(v1["bed_x_mm"], 270.0)
        self.assertEqual(v1["default_bed_c"], 60)
        self.assertEqual(v1["firmware"], "reprapfirmware")
        self.assertNotIn("filament", v1)
        self.assertEqual(v1["belt_revolution_mm"], 780.0)
        self.assertEqual(v1["belt_index_feed_mm_min"], 600.0)
        v2 = payload["printers"][0]
        self.assertEqual(
            set(v2),
            {
                "id",
                "display_name",
                "firmware",
                "bed_x_mm",
                "x_min_mm",
                "x_max_mm",
                "x_center_mm",
                "x_translation_mm",
                "default_bed_c",
                "heated_belt",
                "extrusion_mode",
                "belt_angle_deg",
                "y_axis",
                "z_axis",
                "y_travel_floor_mm",
            },
        )


class ApexV1GcodeTests(unittest.TestCase):
    def setUp(self):
        self.v2 = synthetic_v2()
        self.v1 = export_gcode(self.v2, "apex_v1", nozzle_c=225, material_bed_c=0)

    def test_native_core_wall_feeds_and_cooling(self):
        def layer(span):
            return (
                ";LAYER_CHANGE\nG1 X40 Y1 F12720\n;TYPE:Outer wall\n"
                f"G1 X{40 + span} Y1 E{span * 0.172:.3f} F2100\n"
                f";TYPE:Inner wall\nG1 X40 Y1 E{span * 0.172:.3f} F2520\n"
            )

        extra = (
            ";TYPE:Outer wall\nG1 X50 Y1 E1 F1200\nG1 X51 Y1 E0 F2100\n"
            "G1 X52 Y1 E0.4 F2100\n;TYPE:Sparse infill\nG1 X53 Y1 E0.2 F3600\n"
        )
        layers = layer(160) * 6 + extra + layer(120) + layer(50)
        source = self.v2.replace(";LAYER_CHANGE", layers + ";LAYER_CHANGE", 1)
        base = export_gcode(source, "apex_v1", nozzle_c=225, check_final=False)
        fast = export_gcode(source, "apex_v1", nozzle_c=225, native_material="apex_core", check_final=False)
        parts = fast.split(";LAYER_CHANGE")
        self.assertEqual(parts[:6], base.split(";LAYER_CHANGE")[:6])
        self.assertIn("E27.520 F4200", parts[6])
        self.assertIn("E27.520 F4800", parts[6])
        self.assertIn("E20.640 F3000", parts[7])
        self.assertIn("E20.640 F3600", parts[7])
        self.assertEqual(parts[8:], base.split(";LAYER_CHANGE")[8:])
        changes = [(x, y) for x, y in zip(base.splitlines(), fast.splitlines(), strict=True) if x != y]
        self.assertEqual(len(changes), 4)
        for before, after in changes:
            self.assertEqual(before.rsplit(" F", 1)[0], after.rsplit(" F", 1)[0])
        for printer in ("apex_v1", "apex_v2", None):
            stock = export_gcode(source, printer, nozzle_c=225, check_final=False)
            for material in ("apex_light", "apex_comfort", "apex_bounce"):
                self.assertEqual(
                    export_gcode(source, printer, nozzle_c=225, native_material=material, check_final=False),
                    stock,
                )
            for material in ("apex_core", "apex_forge"):
                accelerated = export_gcode(
                    source, printer, nozzle_c=225, native_material=material, check_final=False
                )
                diff = [(x, y) for x, y in zip(stock.splitlines(), accelerated.splitlines(), strict=True) if x != y]
                self.assertEqual([(x.split()[-1], y.split()[-1]) for x, y in diff],
                                 [("F2100", "F4200"), ("F2520", "F4800"), ("F2100", "F3000"), ("F2520", "F3600")])
                for x, y in diff:
                    self.assertEqual(x.rsplit(" F", 1)[0], y.rsplit(" F", 1)[0])

    def test_native_export_then_server_export_applies_wall_feeds_once(self):
        layer = ";LAYER_CHANGE\n;TYPE:Inner wall\nG1 X40 Y1 F12720\nG1 X200 Y1 E27 F2520\nG1 X40 Y1 E27 F2520\n"
        source = self.v2.replace(";LAYER_CHANGE", layer * 6 + ";LAYER_CHANGE", 1)
        source = source.replace("; synthetic paired-foot toolpath.", "; native ApexCore. No post-slice rewrite.")
        for material, temp in (("apex_core", 225), ("apex_forge", 245)):
            first = export_gcode(source, None, nozzle_c=temp, native_material=material, check_final=False)
            self.assertEqual(first.count(" F4800\n"), 2)
            for printer in ("apex_v1", "apex_v2"):
                direct = export_gcode(source, printer, nozzle_c=temp, native_material=material, check_final=False)
                with mock.patch("server.printers._speed_up_walls", side_effect=AssertionError("second pass")):
                    result = export_gcode(first, printer, nozzle_c=temp, native_material=material, check_final=False)
                self.assertEqual(result, direct)

    def test_start_and_single_end_match_the_spec(self):
        lines = self.v1.splitlines()
        start_at = lines.index("; EXECUTABLE_BLOCK_START") + 1
        fans = lines.index("M106 S127")
        self.assertEqual(
            lines[start_at:fans],
            APEX_V1_START_GCODE.format(bed_temp=60, nozzle_temp=225).splitlines(),
        )
        self.assertEqual(lines[fans:fans + 3], ["M106 S127", "M106 P1 S63", ";LAYER_CHANGE"])
        complete = lines.index("M117 Print Complete")
        # Belt index is absolute Z780 at F600 so the belt stops past the seam.
        end = render_apex_v1_end_gcode(
            Decimal("780"),
            feed_mm_min=APEX_V1_BELT_INDEX_FEED_MM_MIN,
        ).splitlines()
        self.assertEqual(lines[complete - len(end) + 1 : complete + 1], end)
        self.assertEqual(lines.count("M117 Print Complete"), 1)
        self.assertEqual(lines.count("M117 Apex V1 Printing"), 1)
        self.assertEqual(lines.count("; EXECUTABLE_BLOCK_END"), 1)
        self.assertNotIn("G1 E-1 ; Retract 1mm", self.v1)
        self.assertIn("G1 Z780 F600", self.v1)
        self.assertNotIn("G1 Z770.18 F600", self.v1)
        self.assertNotIn("G1 Z740 F600", self.v1)
        self.assertNotIn("G1 Z709.82", self.v1)
        self.assertNotIn("G92 Y0.25", self.v1)
        self.assertIn("G92 X0 Y0 Z0 E0", self.v1)
        self.assertEqual(sum(1 for line in lines if line.startswith("G28 ")), 4)
        self.assertIn("; filament used [mm] = 12.34", self.v1)

    def test_no_klipper_commands(self):
        commands = _command_lines(self.v1)
        for token in KLIPPER_TOKENS:
            self.assertNotIn(token, commands)
            self.assertNotIn(token, self.v1)
        self.assertEqual(motion_summary(self.v1)["klipper_commands"], 0)
        self.assertTrue(KLIPPER_COMMANDS.issuperset(KLIPPER_TOKENS))

    def test_constant_x_shift_and_unchanged_extrusion(self):
        v2_lines = _between(self.v2.splitlines(), ";LAYER_CHANGE", "; filament end gcode ")
        v1_lines = _between(self.v1.splitlines(), ";LAYER_CHANGE", "M83")
        # The end block also starts with M83, which is the stop above. The
        # opening M83 is before the first layer, so this window is the model.
        self.assertEqual(v2_lines[0], ";Z:0.651")
        v2_moves = [line for line in v2_lines if line.startswith("G1 X")]
        v1_moves = [line for line in v1_lines if line.startswith("G1 X")]
        self.assertEqual(len(v2_moves), len(v1_moves))
        self.assertGreaterEqual(len(v2_moves), 8)
        for original, shifted in zip(v2_moves, v1_moves):
            self.assertTrue(original.startswith("G1 X"))
            old_x = float(original.split()[1][1:])
            new_x = float(shifted.split()[1][1:])
            self.assertAlmostEqual(new_x - old_x, -5.0, places=3)
            old_y = float(original.split()[2][1:])
            new_y = float(shifted.split()[2][1:])
            if "E" in original and float(original.split("E", 1)[1].split()[0]) > 0:
                self.assertEqual(shifted.split()[2], original.split()[2])
                self.assertIn(original.split("E", 1)[1], shifted)
            elif old_y < 0:
                self.assertEqual(new_y, 0.090)
            else:
                self.assertEqual(shifted.split()[2], original.split()[2])
            self.assertIn(original.split("F", 1)[1] if "F" in original else "", shifted if "F" in original else shifted)
        # Print Z is offset by the 30.18 mm priming advance in the single V1 reference.
        self.assertIn("G1 Z30.831 F12000", self.v1)
        self.assertNotIn("G1 Z0.651 F12000", self.v1)
        v2_stats = motion_summary(self.v2)
        v1_stats = motion_summary(self.v1)
        self.assertEqual(v1_stats["layers"], v2_stats["layers"])
        self.assertEqual(v1_stats["layers"], 2)
        self.assertAlmostEqual(v1_stats["extrusion_e"], v2_stats["extrusion_e"], places=5)
        self.assertAlmostEqual(v1_stats["first_extrusion_y"], v2_stats["first_extrusion_y"], places=5)
        self.assertAlmostEqual(v1_stats["first_extrusion_y"], 0.090, places=5)
        self.assertAlmostEqual(v1_stats["y_min"], v2_stats["y_min"], places=5)
        self.assertAlmostEqual(v1_stats["y_max"], v2_stats["y_max"], places=5)
        self.assertAlmostEqual(v1_stats["x_min"] - v2_stats["x_min"], -5.0, places=3)
        self.assertAlmostEqual(
            (v1_stats["x_max"] - v1_stats["x_min"]),
            (v2_stats["x_max"] - v2_stats["x_min"]),
            places=3,
        )
        self.assertEqual(v1_stats["negative_y_travels"], 0)
        self.assertEqual(v2_stats["negative_y_travels"], 3)
        self.assertGreaterEqual(v1_stats["travel_y_min"], 0.0)

    def test_negative_y_travels_clamp_without_moving_extrusion(self):
        for bad in ("Y-0.106", "Y-0.310", "Y-0.029"):
            self.assertIn(bad, self.v2)
            self.assertNotIn(bad, self.v1)
        self.assertEqual(self.v1.count("Y0.090"), self.v2.count("Y0.090") + 3)
        self.assertIn("G1 X135.000 Y0.090 F12000", self.v1)
        self.assertIn("G1 X125.000 Y0.090 E0.50000 F600", self.v1)

    def test_out_of_bounds_extrusion_is_rejected(self):
        low = synthetic_v2(extrusion_x="1.000")
        with self.assertRaises(PrinterLimitError) as caught:
            export_gcode(low, "apex_v1", nozzle_c=225, material_bed_c=0)
        self.assertIn("printer limit:", str(caught.exception))
        self.assertIn("X", str(caught.exception))
        high = synthetic_v2(extrusion_x="276.000")
        with self.assertRaises(PrinterLimitError):
            export_gcode(high, "apex_v1", nozzle_c=225, material_bed_c=0)
        under_y = synthetic_v2(extrusion_y="-0.010")
        with self.assertRaises(PrinterLimitError) as y_caught:
            export_gcode(under_y, "apex_v1", nozzle_c=225, material_bed_c=0)
        self.assertIn("Y", str(y_caught.exception))
        on_bed = export_gcode(synthetic_v2(extrusion_x="5.000"), "apex_v1", nozzle_c=225, material_bed_c=0)
        self.assertIn("X0.000", on_bed)
        far = export_gcode(synthetic_v2(extrusion_x="275.000"), "apex_v1", nozzle_c=225, material_bed_c=0)
        self.assertIn("X270.000", far)

    def test_every_shared_material_keeps_one_toolpath(self):
        expected_bed = {
            "apex_core": 60,
            "apex_comfort": 60,
            "apex_forge": 60,
            "apex_bounce": 70,
            "apex_light": 60,
        }
        v2_stats = motion_summary(self.v2)
        for material_id, bed in expected_bed.items():
            spec = resolve_material(material_id)
            self.assertEqual(expected_bed[material_id], bed)
            same = export_gcode(self.v2, "apex_v2", nozzle_c=spec.nozzle_c, material_bed_c=spec.bed_c)
            self.assertEqual(motion_summary(same)["negative_y_travels"], 0)
            self.assertAlmostEqual(motion_summary(same)["extrusion_e"], v2_stats["extrusion_e"], places=5)
            exported = export_gcode(
                self.v2,
                "apex_v1",
                nozzle_c=spec.nozzle_c,
                material_bed_c=spec.bed_c,
            )
            self.assertIn(f"M104 S{spec.nozzle_c}", exported)
            self.assertIn(f"M109 S{spec.nozzle_c}", exported)
            self.assertIn(f"M140 S{bed}", exported)
            self.assertIn(f"M190 S{bed}", exported)
            stats = motion_summary(exported)
            self.assertEqual(stats["layers"], v2_stats["layers"])
            self.assertAlmostEqual(stats["extrusion_e"], v2_stats["extrusion_e"], places=5)
            self.assertAlmostEqual(stats["first_extrusion_y"], 0.090, places=5)
            self.assertEqual(stats["klipper_commands"], 0)
            self.assertEqual(stats["negative_y_travels"], 0)
            self.assertAlmostEqual(stats["x_min"] - v2_stats["x_min"], -5.0, places=3)

    def test_apex_light_layer_fans_stay_on_the_model(self):
        text = synthetic_v2().replace(
            "M106 S127\nM106 P1 S63\n",
            "",
        ).replace(
            ";Z:0.651\n",
            ";Z:0.651\nM106 S0\nM106 P1 S0\n",
        )
        exported = export_gcode(text, "apex_v1", nozzle_c=260, material_bed_c=0)
        lines = exported.splitlines()
        printing = lines.index("M117 Apex V1 Printing")
        self.assertEqual(lines[printing + 1], "M83")
        self.assertEqual(lines[printing + 2], ";LAYER_CHANGE")
        self.assertIn("M106 S0", lines[lines.index(";LAYER_CHANGE") + 1 :])
        self.assertIn("M104 S260", exported)
        self.assertEqual(motion_summary(exported)["extrusion_e"], motion_summary(text)["extrusion_e"])


class ApiPrinterTests(unittest.TestCase):
    def setUp(self):
        from server.app import app, slice_queue

        self.app = app
        self.queue = slice_queue
        self.queue.reset_for_tests()

    def tearDown(self):
        self.queue.wait_idle(3)
        self.queue.reset_for_tests()

    def _fake(self, payload: str, *, native: bool = False):
        def fake(dest, profile, **kwargs):
            path = Path(kwargs["work_dir"]) / "out.gcode"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(payload, encoding="utf-8")
            return path, {"elapsed_s": 0.01, "peak_rss_kb": 1, "chain": "test", "native": str(int(native))}

        return fake

    def test_native_wall_speed_material_selection(self):
        from fastapi.testclient import TestClient

        layer = ";LAYER_CHANGE\n;TYPE:Outer wall\nG1 X40 Y1 F12720\nG1 X200 Y1 E27 F2100\nG1 X40 Y1 E27 F2100\n"
        payload = synthetic_v2().replace(";LAYER_CHANGE", layer * 6 + ";LAYER_CHANGE", 1)
        client = TestClient(self.app)
        for printer in ("apex_v1", "apex_v2"):
            for native, material, expected in (
                (True, "apex_core", 2),
                (False, "apex_core", 0),
                (True, "apex_forge", 2),
                (True, "apex_comfort", 0),
                (True, "apex_bounce", 0),
                (False, "apex_forge", 0),
                (True, "apex_light", 0),
            ):
                with (
                    mock.patch("server.app.slice_stl", self._fake(payload, native=native)),
                    mock.patch("server.final_gcode.validate_final_gcode"),
                ):
                    response = client.post(
                        "/v1/slice",
                        data={"profile_id": PROFILE, "printer": printer, "material": material},
                        files={"model": ("model.stl", b"solid s\nendsolid s\n", "model/stl")},
                    )
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual(response.text.count(" F4200\n"), expected)
                self.assertEqual("G1 Z780 F600\nM400" in response.text, printer == "apex_v1")

    def test_omitted_printer_matches_apex_v2_bytes(self):
        from fastapi.testclient import TestClient

        payload = synthetic_v2()
        with mock.patch("server.app.slice_stl", self._fake(payload)):
            client = TestClient(self.app)
            omitted = client.post(
                "/v1/slice",
                data={"profile_id": PROFILE},
                files={"model": ("synthetic.stl", b"solid s\nendsolid s\n", "model/stl")},
            )
            explicit = client.post(
                "/v1/slice",
                data={"profile_id": PROFILE, "printer": "apex_v2"},
                files={"model": ("synthetic.stl", b"solid s\nendsolid s\n", "model/stl")},
            )
        self.assertEqual(omitted.status_code, 200, omitted.text)
        self.assertEqual(explicit.status_code, 200, explicit.text)
        expected = export_gcode(payload, "apex_v2", nozzle_c=225, material_bed_c=0).encode("utf-8")
        self.assertEqual(omitted.content, expected)
        self.assertEqual(explicit.content, omitted.content)
        self.assertNotEqual(omitted.content, payload.encode("utf-8"))
        self.assertEqual(omitted.headers["x-printer"], "apex_v2")
        self.assertEqual(explicit.headers["x-printer"], "apex_v2")

    def test_invalid_printer_is_422_on_slice_and_jobs(self):
        from fastapi.testclient import TestClient

        client = TestClient(self.app)
        files = {"model": ("synthetic.stl", b"solid s\nendsolid s\n", "model/stl")}
        for path in ("/v1/slice", "/v1/slice/jobs"):
            response = client.post(path, data={"profile_id": PROFILE, "printer": "not-a-printer"}, files=files)
            self.assertEqual(response.status_code, 422, response.text)
            self.assertIn("Unknown printer", response.json()["detail"])

    def test_v1_slice_and_job_share_the_export(self):
        from fastapi.testclient import TestClient

        payload = synthetic_v2()
        expected = export_gcode(payload, "apex_v1", nozzle_c=225, material_bed_c=0).encode("utf-8")
        with mock.patch("server.app.slice_stl", self._fake(payload)):
            client = TestClient(self.app)
            sync = client.post(
                "/v1/slice",
                data={"profile_id": PROFILE, "printer": "apex_v1", "material": "apex_core"},
                files={"model": ("pair.stl", b"solid s\nendsolid s\n", "model/stl")},
            )
            accepted = client.post(
                "/v1/slice/jobs",
                data={"profile_id": PROFILE, "printer": "apex_v1", "material": "apex_forge"},
                files={"model": ("pair.stl", b"solid s\nendsolid s\n", "model/stl")},
            )
            self.assertEqual(accepted.status_code, 202, accepted.text)
            job_id = accepted.json()["job_id"]
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                body = client.get(f"/v1/slice/jobs/{job_id}").json()
                if body["status"] in ("succeeded", "failed"):
                    break
                time.sleep(0.02)
            result = client.get(f"/v1/slice/jobs/{job_id}/result")
        self.assertEqual(sync.status_code, 200, sync.text)
        self.assertEqual(sync.content, expected)
        self.assertEqual(sync.headers["x-printer"], "apex_v1")
        self.assertIn(b"M104 S245", result.content)
        self.assertIn(b"M140 S60", result.content)
        self.assertNotIn(b"PRINT_START", result.content)
        self.assertEqual(result.status_code, 200, result.text)

    def test_v1_limit_is_422_on_the_job_result(self):
        from fastapi.testclient import TestClient

        payload = synthetic_v2(extrusion_x="1.000")
        with mock.patch("server.app.slice_stl", self._fake(payload)):
            client = TestClient(self.app)
            sync = client.post(
                "/v1/slice",
                data={"profile_id": PROFILE, "printer": "apex_v1"},
                files={"model": ("synthetic.stl", b"solid s\nendsolid s\n", "model/stl")},
            )
            accepted = client.post(
                "/v1/slice/jobs",
                data={"profile_id": PROFILE, "printer": "apex_v1"},
                files={"model": ("synthetic.stl", b"solid s\nendsolid s\n", "model/stl")},
            )
            job_id = accepted.json()["job_id"]
            deadline = time.monotonic() + 5
            body = {}
            while time.monotonic() < deadline:
                body = client.get(f"/v1/slice/jobs/{job_id}").json()
                if body["status"] == "failed":
                    break
                time.sleep(0.02)
            result = client.get(f"/v1/slice/jobs/{job_id}/result")
        self.assertEqual(sync.status_code, 422, sync.text)
        self.assertIn("printer limit:", sync.json()["detail"])
        self.assertEqual(body["status"], "failed")
        self.assertIn("printer limit:", body["error"])
        self.assertEqual(result.status_code, 422, result.text)

    def test_default_printer_negative_extrusion_is_422(self):
        from fastapi.testclient import TestClient

        payload = synthetic_v2(extrusion_y="-0.010")
        with mock.patch("server.app.slice_stl", self._fake(payload)):
            client = TestClient(self.app)
            sync = client.post(
                "/v1/slice",
                data={"profile_id": PROFILE},
                files={"model": ("synthetic.stl", b"solid s\nendsolid s\n", "model/stl")},
            )
            accepted = client.post(
                "/v1/slice/jobs",
                data={"profile_id": PROFILE, "printer": "apex_v2"},
                files={"model": ("synthetic.stl", b"solid s\nendsolid s\n", "model/stl")},
            )
            job_id = accepted.json()["job_id"]
            deadline = time.monotonic() + 5
            body = {}
            while time.monotonic() < deadline:
                body = client.get(f"/v1/slice/jobs/{job_id}").json()
                if body["status"] == "failed":
                    break
                time.sleep(0.02)
            result = client.get(f"/v1/slice/jobs/{job_id}/result")
        self.assertEqual(sync.status_code, 422, sync.text)
        self.assertIn("printer limit:", sync.json()["detail"])
        self.assertIn("Y", sync.json()["detail"])
        self.assertEqual(body["status"], "failed")
        self.assertIn("printer limit:", body["error"])
        self.assertEqual(result.status_code, 422, result.text)

    def test_printers_endpoint(self):
        from fastapi.testclient import TestClient

        client = TestClient(self.app)
        response = client.get("/v1/printers")
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(body["default"], "apex_v2")
        self.assertEqual([row["id"] for row in body["printers"]], ["apex_v2", "apex_v1"])


class EngineEntrypointTests(unittest.TestCase):
    def test_native_slice_stl_keeps_v2_and_exports_v1(self):
        import native_orthotic as native

        payload = synthetic_v2()
        with mock.patch.object(native, "read_stl", return_value=object()), mock.patch.object(
            native, "build_gcode", return_value=(payload, {"layers": 2})
        ):
            plain, report = native.slice_stl(Path("synthetic.stl"))
            named, _report = native.slice_stl(Path("synthetic.stl"), printer="apex_v2")
            exported, _report = native.slice_stl(Path("synthetic.stl"), printer="apex_v1", material="apex_bounce")
            with self.assertRaises(native.NativeUnsupported):
                native.slice_stl(Path("synthetic.stl"), printer="nope")
        clamped = export_gcode(payload, "apex_v2", nozzle_c=225, material_bed_c=0)
        self.assertEqual(plain, clamped)
        self.assertEqual(named, clamped)
        self.assertEqual(motion_summary(plain)["negative_y_travels"], 0)
        self.assertEqual(report["layers"], 2)
        self.assertIn("M140 S70", exported)
        self.assertIn("M104 S220", exported)
        self.assertEqual(motion_summary(exported)["klipper_commands"], 0)
        self.assertEqual(motion_summary(exported)["negative_y_travels"], 0)

    def test_cli_defaults_to_apex_v2(self):
        import cli

        buf = StringIO()
        with redirect_stdout(buf):
            with self.assertRaises(SystemExit) as caught:
                cli.main(["slice", "--help"])
        self.assertEqual(caught.exception.code, 0)
        help_text = buf.getvalue()
        self.assertIn("apex_v1", help_text)
        self.assertIn("apex_v2", help_text)
        payload = synthetic_v2()
        self.assertEqual(
            cli._for_printer(payload, "apex_v2"),
            export_gcode(payload, "apex_v2", nozzle_c=225, material_bed_c=0),
        )
        self.assertEqual(motion_summary(cli._for_printer(payload, "apex_v2"))["negative_y_travels"], 0)

    def test_stored_job_defaults_missing_printer_to_apex_v2(self):
        from datetime import datetime, timezone

        from server.job_store import StoredJob

        now = datetime.now(timezone.utc)
        job = StoredJob(job_id="job", queued_at=now, printer_id="apex_v1", model_bytes=b"stl")
        again = StoredJob.from_fields(job.fields())
        self.assertEqual(again.printer_id, "apex_v1")
        fields = job.fields()
        del fields["printer_id"]
        legacy = StoredJob.from_fields(fields)
        self.assertEqual(legacy.printer_id, "apex_v2")


if __name__ == "__main__":
    unittest.main()
