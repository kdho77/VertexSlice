"""PodoPrinter SOLE dialect, access control, and ApexLight infill-width hook."""
from __future__ import annotations

import os
import struct
import sys
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from server.materials.infill_width import (  # noqa: E402
    FACTORY_REFERENCE_APPLIED,
    FACTORY_REFERENCE_E_PER_MM,
    apply_infill_line_width,
    e_per_mm,
    infill_spacing_mm,
)
from server.printers.factory_scan import scan_factory_macros  # noqa: E402
from server.printers.nozzle_math import (  # noqa: E402
    APEXCORE_OUTER_E_PER_MM,
    APEXLIGHT_FLOW_RATIO,
    APEXLIGHT_LAYER_HEIGHT_MM,
    APEXLIGHT_OUTER_E_PER_MM,
    belt_step_mm,
    scaled_e_per_mm,
    scaled_line_width_mm,
)
from server.printers.validate_output import validate_podoprinter_gcode  # noqa: E402
from server.printers.dialect import (  # noqa: E402
    RRF_AUDIT,
    adapt_podoprinter_gcode,
    maybe_adapt,
    measure_belt_length_mm,
    render_end,
    render_start,
)
from server.printers.registry import (  # noqa: E402
    APEX_V2,
    APEX_V2_ID,
    PODOPRINTER_SOLE,
    PRINTER_OVERRIDE_KEY,
    PrinterAccessError,
    PrinterLimitError,
    authorize_printer,
    resolve_printer,
)
from server.profile_registry import list_profiles, resolve_material  # noqa: E402
from validation.apex_light import (  # noqa: E402
    FLOW_RATIO,
    LAYER_HEIGHT_MM,
    LINE_WIDTH_MM,
    NOZZLE_C,
    PROCESS_OVERRIDES,
    e_per_mm as apex_light_e_per_mm,
)

FIXTURE = REPO / "validation/test_models/insole_sample.stl"
INTERNAL = "podoprinter-internal-secret"
TENANT = "tenant-api-key"


def _engine_gcode() -> str:
    """One insole, Apex-style bookends, extrusion centered away from X75."""
    return "\n".join(
        [
            "; HEADER_BLOCK_START",
            "; total layer number: 1",
            "; HEADER_BLOCK_END",
            "; EXECUTABLE_BLOCK_START",
            "PRINT_START",
            "M82 ;absolute extrusion mode",
            "M104 S225",
            "M109 S225",
            "M83 ;relative extrusion mode",
            "SET_PRESSURE_ADVANCE ADVANCE=0.05",
            "M204 S3000",
            "G1 X250 E15 F2000",
            ";LAYER_CHANGE",
            "; printing object insole_sample.stl id:1 copy 0",
            ";TYPE:Outer wall",
            "G1 X100 Y0.2 Z0.5 F1200",
            "G1 X110 Y0.2 E0.5",
            "G1 X110 Y0.4 E0.5",
            "G1 X100 Y0.4 E0.5",
            "G1 X100 Y0.2 E0.5",
            ";TYPE:Travel",
            "G1 X105 Y0.3 F24000",
            ";TYPE:Sparse infill",
            "G1 X106 Y0.3 E0.2 F2100",
            "SET_VELOCITY_LIMIT ACCEL=5000 ACCEL_TO_DECEL=2500",
            "M106 P1 S64",
            "M567 P0 E1:1:0",
            "G1 E-1.5 F1800",
            "; stop printing object insole_sample.stl id:1 copy 0",
            "PRINT_END",
            "M84",
            "; EXECUTABLE_BLOCK_END",
            "; filament used [mm] = 12.00",
            "; estimated printing time (normal mode) = 2m 0s",
            "",
        ]
    )


def _commands(text: str) -> list[str]:
    words: list[str] = []
    for line in text.splitlines():
        code = line.split(";", 1)[0].strip()
        if code:
            words.append(code.split()[0])
    return words


def _exec_until_layer(text: str) -> list[str]:
    started = False
    out: list[str] = []
    for line in text.splitlines():
        if line.strip() == "; EXECUTABLE_BLOCK_START":
            started = True
            continue
        if line.strip().startswith(";LAYER_CHANGE"):
            break
        if not started:
            continue
        code = line.split(";", 1)[0].strip()
        if code:
            out.append(code)
    return out


def _adapt(
    text: str,
    *,
    nozzle: int = 225,
    belt: int = 0,
    length: float = 50.0,
    name: str = "ApexCore",
) -> str:
    return adapt_podoprinter_gcode(
        text,
        PODOPRINTER_SOLE,
        nozzle_c=nozzle,
        belt_c=belt,
        belt_length_mm=length,
        material_name=name,
    )


class DialectTest(unittest.TestCase):
    def test_apex_flag_off_is_the_same_string(self):
        blob = "PRINT_START\nSET_PRESSURE_ADVANCE ADVANCE=0.05\nG1 X1\n"
        self.assertIs(maybe_adapt(blob, APEX_V2), blob)

    def test_start_uses_material_temps_and_homes_before_motion(self):
        text = _adapt(_engine_gcode(), nozzle=225, belt=0)
        commands = _exec_until_layer(text)
        self.assertEqual(
            commands,
            [
                "T0",
                "M106 P0 S0",
                "G90",
                "M83",
                "M190 S0",
                "M109 S225",
                "G32",
                "M190 S0",
                "M109 S225",
                "G90",
                "M83",
                "G92 Z0",
                "M220 S100",
            ],
        )
        self.assertEqual(commands.count("G32"), 1)
        self.assertFalse(any(line == "G28" or line.startswith("G28 ") for line in commands))
        self.assertFalse(any(line == "G91" or line.startswith("G91 ") for line in commands))
        self.assertLess(commands.index("G32"), commands.index("G92 Z0"))
        g32_at = commands.index("G32")
        self.assertGreater(commands.index("M109 S225", g32_at), g32_at)
        self.assertNotIn("M562", text)
        self.assertNotIn("M107", commands)
        self.assertNotIn("S270", text)
        self.assertNotIn("S60", text)
        self.assertIn("homeall.g", text)
        self.assertIn("bed.g", text)

    def test_preamble_part_fan_survives_the_dropped_start(self):
        raw = _engine_gcode().replace(
            ";LAYER_CHANGE",
            "M106 S127\nM106 P1 S63\nM106 P3 S255\n;LAYER_CHANGE",
            1,
        )
        text = _adapt(raw)
        before_layer = text.split(";LAYER_CHANGE", 1)[0]
        self.assertIn("M106 P0 S127", before_layer)
        self.assertNotIn("M106 P1", before_layer)
        self.assertNotIn("M106 P3", before_layer)
        self.assertLess(before_layer.index("G32"), before_layer.index("M106 P0 S127"))

    def test_apexlight_temp_is_the_baseline_260(self):
        self.assertEqual(NOZZLE_C, 260)
        text = _adapt(_engine_gcode(), nozzle=NOZZLE_C, belt=0, name="ApexLight")
        self.assertIn("M109 S260", text)
        self.assertNotIn("M109 S255", text)
        self.assertNotIn("M109 S270", text)

    def test_end_advances_belt_by_length_plus_margin(self):
        text = _adapt(_engine_gcode(), length=50)
        end = text.split("; PodoPrinter SOLE end", 1)[1]
        commands = [line.split(";", 1)[0].strip() for line in end.splitlines() if line.split(";", 1)[0].strip()]
        self.assertEqual(
            commands,
            [
                "M83",
                "G1 E-1 F600",
                "G90",
                "G1 Y20 F3000",
                "G91",
                "G1 Z70 F10000",
                "G90",
                "G92 Z0",
                "G10 P0 S-273.15 R-273.15",
                "M140 S-273.15",
                "M106 P0 S0",
                "M84",
            ],
        )
        self.assertLess(commands.index("G91"), commands.index("G1 Z70 F10000"))
        self.assertNotIn("G1 Z100", text)

    def test_centers_on_x75_without_scaling(self):
        text = _adapt(_engine_gcode())
        # Source extrusion X is 100..110. A rigid shift lands the center on 75 and keeps the 10 mm span.
        self.assertIn("G1 X70 Y0.2 Z0.5 F1200", text)
        self.assertIn("G1 X80 Y0.2 E0.5", text)
        # A short fat bead is capped, then the programmed feed is restored.
        self.assertIn("G1 X80 Y0.4 E0.5 F240", text)
        self.assertIn("G1 X70 Y0.4 E0.5 F1200", text)
        self.assertNotIn("G1 X250", text)
        self.assertNotRegex(text, r"\bG1 X1[0-9]{2}")

    def test_walls_and_interior_travel_are_preserved(self):
        text = _adapt(_engine_gcode())
        body = text.split(";LAYER_CHANGE", 1)[1].split("; stop printing object", 1)[0]
        self.assertIn(";TYPE:Outer wall", body)
        self.assertIn(";TYPE:Travel", body)
        self.assertIn(";TYPE:Sparse infill", body)
        self.assertIn("G1 X75 Y0.3 F24000", body)
        travel = next(line for line in body.splitlines() if "F24000" in line)
        self.assertNotIn("E", travel.split(";", 1)[0])

    def test_profile_does_not_scale_extrusion(self):
        text = _adapt(_engine_gcode())
        self.assertNotIn("extrusion multiplier", text)
        self.assertNotIn("\nM221", text)
        self.assertNotIn("\nM567", text)
        self.assertIn("G1 X80 Y0.4 E0.5", text)

    def test_extrusion_math_and_extruder_speed_cap(self):
        text = _adapt(_engine_gcode())
        body = text.split(";LAYER_CHANGE", 1)[1]
        # 10 mm path, 0.2 mm filament, F2100 is under the 10 mm/s extruder cap.
        self.assertIn("G1 X76 Y0.3 E0.2 F2100", body)
        # Pure retract at F1800 is 30 mm/s of filament. The cap is F600.
        self.assertIn("G1 E-1.5 F600", body)
        self.assertNotIn("F1800", body)
        absolute = "\n".join(
            [
                "M82",
                ";LAYER_CHANGE",
                "; printing object insole_sample.stl id:1 copy 0",
                "G1 X100 Y0.2 Z0.5",
                "G1 X110 Y0.2 E1.0",
                "G1 X110 Y0.4 E1.5",
                "; stop printing object insole_sample.stl id:1 copy 0",
                "",
            ]
        )
        converted = _adapt(absolute)
        converted_body = converted.split(";LAYER_CHANGE", 1)[1]
        self.assertIn("G1 X80 Y0.2 E1", converted_body)
        self.assertIn("G1 X80 Y0.4 E0.5", converted_body)
        self.assertNotIn("M82", converted)

    def test_no_klipper_mixing_or_motion_overrides(self):
        text = _adapt(_engine_gcode() + "M73 P10 R2\n")
        commands = _commands(text)
        for token in (
            "PRINT_START",
            "PRINT_END",
            "SET_PRESSURE_ADVANCE",
            "SET_GCODE_OFFSET",
            "SET_VELOCITY_LIMIT",
            "M562",
            "M567",
            "M201",
            "M203",
            "M204",
            "M205",
            "M566",
            "M572",
            "M92",
        ):
            self.assertNotIn(token, commands)
        self.assertIn("M106 P0 S64", text)
        self.assertNotIn("M106 P1", text)
        self.assertNotIn("M106 P3", text)
        with self.assertRaises(PrinterLimitError):
            _adapt(_engine_gcode().replace("M106 P1 S64", "M106 P3 S255"))
        self.assertIn("M73", commands)
        for row in RRF_AUDIT:
            if row["emitted"]:
                continue
            self.assertNotIn(row["command"], commands)

    def test_oversize_is_a_validation_error(self):
        wide = _engine_gcode().replace("G1 X100 ", "G1 X0 ").replace("G1 X110 ", "G1 X160 ")
        with self.assertRaises(PrinterLimitError) as caught:
            _adapt(wide)
        self.assertIn("not scaled", str(caught.exception))

    def test_y_outside_the_gantry_is_a_validation_error(self):
        tall = _engine_gcode().replace("Y0.2", "Y120").replace("Y0.4", "Y121").replace("Y0.3", "Y120.5")
        with self.assertRaises(PrinterLimitError) as caught:
            _adapt(tall)
        self.assertIn("not scaled", str(caught.exception))

    def test_two_insoles_are_rejected(self):
        text = _engine_gcode().replace(
            "; printing object insole_sample.stl id:1 copy 0",
            "; printing object left.stl id:1 copy 0\n; printing object right.stl id:2 copy 0",
            1,
        )
        with self.assertRaises(PrinterLimitError) as caught:
            _adapt(text)
        self.assertIn("one insole", str(caught.exception))

    def test_fixture_belt_length_and_templates(self):
        length = measure_belt_length_mm(FIXTURE, "toe_first", PODOPRINTER_SOLE)
        self.assertEqual(length, 50.0)
        start = render_start(PODOPRINTER_SOLE, 225, 0)
        self.assertNotIn("M562", start)
        end = render_end(PODOPRINTER_SOLE, 20, length + PODOPRINTER_SOLE.belt_margin_mm)
        self.assertIn("G1 Z70 F10000", end)
        self.assertNotIn("G1 Z100", end)


class AccessTest(unittest.TestCase):
    def test_default_printer_is_apex(self):
        self.assertEqual(resolve_printer(None).printer_id, APEX_V2_ID)
        self.assertEqual(resolve_printer("").display_name, "Vertex Apex V2")
        self.assertEqual(resolve_printer("Vertex Apex V2").printer_id, APEX_V2_ID)
        self.assertFalse(APEX_V2.internal_only)

    def test_profile_name_and_unverified_fields(self):
        printer = resolve_printer("PodoPrinter SOLE")
        self.assertEqual(printer.display_name, "PodoPrinter SOLE")
        self.assertTrue(printer.internal_only)
        self.assertEqual(printer.firmware, "reprapfirmware")
        self.assertEqual(printer.x_min, 0)
        self.assertEqual(printer.x_max, 150)
        self.assertEqual(printer.x_center, 75)
        self.assertEqual(printer.y_min, -2)
        self.assertEqual(printer.y_max, 100)
        self.assertTrue(printer.z_continuous)
        self.assertEqual(printer.x_steps, 160)
        self.assertEqual(printer.y_steps, 160)
        self.assertEqual(printer.z_steps, 234.3)
        self.assertEqual(printer.e_steps, 670)
        self.assertEqual(printer.max_extrusion_mm_s, 10)
        self.assertEqual(printer.factory_pressure_advance_s, 0.02)
        self.assertFalse(printer.emit_motion_overrides)
        self.assertFalse(printer.emit_pressure_advance)
        self.assertFalse(printer.emit_mixing)
        self.assertEqual(printer.belt_angle_deg, 45)
        self.assertTrue(printer.belt_angle_verified)
        self.assertEqual(printer.nozzle_diameter_mm, 1.2)
        self.assertEqual(printer.filament_diameter_mm, 1.75)
        self.assertEqual(printer.belt_width_mm, 150)
        self.assertEqual(printer.lights_fan, 3)
        self.assertIsNone(printer.infill_line_width_mm)
        self.assertEqual(printer.part_fan, 0)
        self.assertIn("homeall.g", printer.must_inspect_macros)
        self.assertIn("bed.g", printer.must_inspect_macros)
        self.assertIn("filaments/Left/load.g", printer.must_inspect_macros)
        self.assertIn("filaments/Right/config.g", printer.must_inspect_macros)

    def test_tenant_key_cannot_select_it(self):
        os.environ["VERTEXSLICE_INTERNAL_API_KEY"] = INTERNAL
        with self.assertRaises(PrinterAccessError):
            authorize_printer(PODOPRINTER_SOLE, TENANT, TENANT)
        with self.assertRaises(PrinterAccessError):
            authorize_printer(PODOPRINTER_SOLE, None, TENANT)
        with self.assertRaises(PrinterAccessError):
            authorize_printer(PODOPRINTER_SOLE, INTERNAL, INTERNAL)
        authorize_printer(PODOPRINTER_SOLE, INTERNAL, TENANT)
        authorize_printer(APEX_V2, None, TENANT)

    def test_unset_internal_key_fails_closed(self):
        os.environ.pop("VERTEXSLICE_INTERNAL_API_KEY", None)
        with self.assertRaises(PrinterAccessError):
            authorize_printer(PODOPRINTER_SOLE, INTERNAL, TENANT)

    def test_api_rejects_tenants_and_hides_the_printer(self):
        from fastapi.testclient import TestClient

        from server import app as app_module

        os.environ["VERTEXSLICE_INTERNAL_API_KEY"] = INTERNAL
        previous = app_module.API_KEY
        app_module.API_KEY = TENANT
        try:
            client = TestClient(app_module.app)
            payload = FIXTURE.read_bytes()
            files = {"model": ("insole_sample.stl", payload, "model/stl")}
            data = {"profile_id": "apex-v2-insole-95a", "material": "apex_core", "printer": "PodoPrinter SOLE"}
            denied = client.post("/v1/slice", data=data, files=files, headers={"X-API-Key": TENANT})
            self.assertEqual(denied.status_code, 403, denied.text)
            self.assertIn("internal dogfood", denied.text)
            denied_job = client.post("/v1/slice/jobs", data=data, files=files, headers={"X-API-Key": TENANT})
            self.assertEqual(denied_job.status_code, 403)
            listed = client.get("/v1/printers", headers={"X-API-Key": TENANT})
            self.assertEqual(listed.status_code, 200)
            self.assertEqual([row["id"] for row in listed.json()["printers"]], [APEX_V2_ID])
            dogfood = client.get(
                "/v1/printers",
                headers={"X-API-Key": TENANT, "X-VertexSlice-Internal-Key": INTERNAL},
            )
            self.assertEqual(
                [row["id"] for row in dogfood.json()["printers"]],
                [APEX_V2_ID, "podoprinter-sole"],
            )
            profiles = client.get("/v1/profiles", headers={"X-API-Key": TENANT})
            self.assertNotIn("PodoPrinter", profiles.text)
            self.assertNotIn("podoprinter", profiles.text)
            unknown = client.post(
                "/v1/slice",
                data={**data, "printer": "shop-floor-2"},
                files=files,
                headers={"X-API-Key": TENANT, "X-VertexSlice-Internal-Key": INTERNAL},
            )
            self.assertEqual(unknown.status_code, 400)
            forge = client.post(
                "/v1/slice",
                data={**data, "material": "apex_forge"},
                files=files,
                headers={"X-API-Key": TENANT, "X-VertexSlice-Internal-Key": INTERNAL},
            )
            self.assertEqual(forge.status_code, 400)
        finally:
            app_module.API_KEY = previous

    def test_public_profile_list_is_unchanged(self):
        ids = [row["id"] for row in list_profiles()]
        self.assertIn("apex-v2-insole-95a", ids)
        self.assertNotIn("podoprinter-sole", ids)
        machine_dir = REPO / "resources/profiles/IdeaFormer/machine"
        names = {path.name for path in machine_dir.iterdir()}
        self.assertNotIn("PodoPrinter SOLE.json", names)

    def test_prepared_slice_keeps_apex_bytes_and_strips_the_printer_key(self):
        from server.app import run_prepared_slice
        from server.jobs import PreparedSlice
        from server.profile_registry import get_profile

        marker = "; FLAG-OFF-UNIQUE\nPRINT_START\nG1 X140 Y1 E0.2\n"
        captured: dict = {}

        def fake(dest, profile, **kwargs):
            captured["overrides"] = kwargs.get("process_overrides")
            path = Path(kwargs["work_dir"]) / "out.gcode"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(marker, encoding="utf-8")
            return path, {"elapsed_s": 0.1}

        profile = get_profile("apex-v2-insole-95a")
        prepared = PreparedSlice(
            model_bytes=b"solid x\nendsolid x\n",
            suffix=".stl",
            filename="m.stl",
            profile_id="apex-v2-insole-95a",
            material_id="apex_core",
            profile=profile,
            overrides={"sparse_infill_density": "20%", "print_direction": "toe_first"},
            belt_insole_place=True,
            timeout_s=30,
        )
        with mock.patch("server.app.slice_stl", fake):
            text, headers = run_prepared_slice(prepared)
        self.assertEqual(text, marker)
        self.assertEqual(headers["X-Printer"], APEX_V2_ID)
        self.assertNotIn(PRINTER_OVERRIDE_KEY, captured["overrides"])

        def fake_podo(dest, profile, **kwargs):
            captured["podo_overrides"] = kwargs.get("process_overrides")
            path = Path(kwargs["work_dir"]) / "out.gcode"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(_engine_gcode(), encoding="utf-8")
            return path, {"elapsed_s": 0.2}

        podo = PreparedSlice(
            model_bytes=FIXTURE.read_bytes(),
            suffix=".stl",
            filename="insole_sample.stl",
            profile_id="apex-v2-insole-95a",
            material_id="apex_core",
            profile=profile,
            overrides={
                "sparse_infill_density": "20%",
                "print_direction": "toe_first",
                PRINTER_OVERRIDE_KEY: "podoprinter-sole",
            },
            belt_insole_place=True,
            timeout_s=30,
            printer_id="podoprinter-sole",
        )
        with mock.patch("server.app.slice_stl", fake_podo):
            podo_text, podo_headers = run_prepared_slice(podo)
        self.assertEqual(podo_headers["X-Printer"], "podoprinter-sole")
        self.assertNotIn(PRINTER_OVERRIDE_KEY, captured["podo_overrides"])
        self.assertIn("M109 S225", podo_text)
        self.assertIn("G1 Z70 F10000", podo_text)
        self.assertNotIn("PRINT_START", _commands(podo_text))
        self.assertNotIn("M567", _commands(podo_text))


class InfillWidthTest(unittest.TestCase):
    def test_baseline_matches_apexlight_and_is_not_applied(self):
        self.assertFalse(FACTORY_REFERENCE_APPLIED)
        baseline = e_per_mm(LINE_WIDTH_MM, LAYER_HEIGHT_MM, FLOW_RATIO, 1.75)
        self.assertAlmostEqual(baseline, apex_light_e_per_mm(FLOW_RATIO, LINE_WIDTH_MM, LAYER_HEIGHT_MM), places=9)
        self.assertNotIn("sparse_infill_line_width", PROCESS_OVERRIDES)
        self.assertEqual(apply_infill_line_width(PROCESS_OVERRIDES, None), dict(PROCESS_OVERRIDES))
        self.assertNotEqual(FACTORY_REFERENCE_E_PER_MM["infill"], baseline)

    def test_width_changes_spacing_and_volume(self):
        narrow = e_per_mm(1.0, 0.46, 0.72, 1.75)
        wide = e_per_mm(2.0, 0.46, 0.72, 1.75)
        self.assertAlmostEqual(wide, narrow * 2.0, places=9)
        self.assertEqual(infill_spacing_mm(2.0), 2.0)
        flowed = e_per_mm(1.0, 0.46, 1.44, 1.75)
        self.assertAlmostEqual(flowed, narrow * 2.0, places=9)
        self.assertEqual(infill_spacing_mm(1.0), 1.0)
        applied = apply_infill_line_width(PROCESS_OVERRIDES, 2.0)
        self.assertEqual(applied["sparse_infill_line_width"], "2")
        self.assertEqual(applied["sparse_infill_flow_ratio"], PROCESS_OVERRIDES["sparse_infill_flow_ratio"])


class LimitTest(unittest.TestCase):
    def test_oversize_mesh_is_rejected(self):
        path = Path(os.environ.get("TMPDIR", "/tmp")) / "podoprinter-wide.stl"
        # Belt orient maps model Y onto across-belt X. 200 mm there does not fit a 150 mm axis.
        _write_box(path, 0, 0, 0, 40, 200, 5)
        with self.assertRaises(PrinterLimitError) as caught:
            measure_belt_length_mm(path, "toe_first", PODOPRINTER_SOLE)
        self.assertIn("not scaled", str(caught.exception))
        self.assertEqual(resolve_material("apex_light").nozzle_c, 260)
        with self.assertRaises(PrinterLimitError):
            PODOPRINTER_SOLE.check_request("apex_core", 310, 0)


def _write_box(path: Path, x0: float, y0: float, z0: float, x1: float, y1: float, z1: float) -> None:
    verts = [
        (x0, y0, z0),
        (x1, y0, z0),
        (x1, y1, z0),
        (x0, y1, z0),
        (x0, y0, z1),
        (x1, y0, z1),
        (x1, y1, z1),
        (x0, y1, z1),
    ]
    faces = [(0, 2, 1), (0, 3, 2), (4, 5, 6), (4, 6, 7), (0, 1, 5), (0, 5, 4), (2, 3, 7), (2, 7, 6), (1, 2, 6), (1, 6, 5), (0, 4, 7), (0, 7, 3)]
    path.write_bytes(b"")  # placeholder so the writer can open
    with path.open("wb") as handle:
        handle.write(b"podoprinter wide" + b"\0" * 64)
        handle.write(struct.pack("<I", len(faces)))
        for i, j, k in faces:
            handle.write(struct.pack("<3f", 0.0, 0.0, 1.0))
            for index in (i, j, k):
                handle.write(struct.pack("<3f", *verts[index]))
            handle.write(struct.pack("<H", 0))


class LineWidthProfileTest(unittest.TestCase):
    def test_podo_widths_are_1_2_and_production_stays_1_0(self):
        import json

        from server.printers.line_width import WIDTH_KEYS, apply_line_width, load_overlay

        common = json.loads(
            (REPO / "resources/profiles/IdeaFormer/process/fdm_process_apex_insole_common.json").read_text()
        )
        machine = json.loads(
            (REPO / "resources/profiles/IdeaFormer/machine/Vertex Apex V2 1.0 nozzle.json").read_text()
        )
        light = json.loads((REPO / "resources/profiles/IdeaFormer/filament/ApexLight.json").read_text())
        for key in WIDTH_KEYS:
            self.assertEqual(common[key], "1.0")
        self.assertEqual(machine["nozzle_diameter"], ["1.0"])
        self.assertEqual(light["filament_flow_ratio"], ["0.72"])

        core = load_overlay("apex_core")
        apex_light = load_overlay("apex_light")
        self.assertFalse(core["foaming"])
        self.assertTrue(apex_light["foaming"])
        self.assertFalse(core["leader"])
        self.assertFalse(apex_light["leader"])
        self.assertEqual(apex_light["filament_flow_ratio_kept"], "0.72")
        for key in WIDTH_KEYS:
            self.assertEqual(core["line_widths_mm"][key], "1.2")
            self.assertEqual(apex_light["line_widths_mm"][key], "1.2")

        process = dict(common)
        process["filament_flow_ratio"] = "1.03"
        process["layer_height"] = "0.46"
        process["wall_loops"] = "2"
        process["sparse_infill_pattern"] = "gyroid"
        process["sparse_infill_density"] = "20%"
        process["outer_wall_speed"] = "26"
        process["sparse_infill_speed"] = "26"
        written = apply_line_width(process, "apex_core")
        self.assertEqual(written, list(WIDTH_KEYS) + ["layer_height", "first_layer_height", "initial_layer_print_height"])
        for key in WIDTH_KEYS:
            self.assertEqual(process[key], "1.2")
        self.assertEqual(process["filament_flow_ratio"], "1.03")
        self.assertEqual(process["layer_height"], "0.552")
        self.assertEqual(process["first_layer_height"], "0.552")
        self.assertEqual(process["initial_layer_print_height"], "0.552")
        self.assertEqual(process["outer_wall_speed"], "26")
        self.assertEqual(process["sparse_infill_speed"], "26")
        self.assertNotIn("print_flow_ratio", process)
        self.assertEqual(process["wall_loops"], "2")
        self.assertEqual(process["sparse_infill_pattern"], "gyroid")
        self.assertEqual(process["sparse_infill_density"], "20%")
        self.assertNotIn("nozzle_diameter", process)

        nozzle = {"nozzle_diameter": ["1.0"], "retraction_length": ["0"]}
        self.assertEqual(apply_line_width(nozzle, "apex_light"), ["nozzle_diameter"])
        self.assertEqual(nozzle["nozzle_diameter"], ["1.2"])
        self.assertEqual(nozzle["retraction_length"], ["0"])
        self.assertNotIn("line_width", nozzle)

        filament = {"filament_flow_ratio": ["0.72"], "nozzle_temperature": ["260"]}
        self.assertEqual(apply_line_width(filament, "apex_light"), [])
        self.assertEqual(filament["filament_flow_ratio"], ["0.72"])

        self.assertNotIn("print_flow_ratio", core)
        self.assertNotIn("print_flow_ratio", apex_light)
        self.assertNotIn("speeds_mm_s", core)
        self.assertNotIn("speeds_mm_s", apex_light)
        self.assertEqual(core["layer_height_mm"]["layer_height"], "0.552")
        self.assertEqual(apex_light["layer_height_mm"]["layer_height"], "0.552")
        self.assertEqual(process["filament_flow_ratio"], "1.03")
        self.assertEqual(filament["filament_flow_ratio"], ["0.72"])
        self.assertNotIn("print_flow_ratio", filament)

    def test_sparse_infill_override_widens_only_the_infill_bead(self):
        import json
        from tempfile import TemporaryDirectory

        from server.printers.line_width import apply_line_width_file

        process = {
            "line_width": "1.0",
            "outer_wall_line_width": "1.0",
            "inner_wall_line_width": "1.0",
            "sparse_infill_line_width": "1.0",
            "initial_layer_line_width": "1.0",
            "internal_solid_infill_line_width": "1.0",
            "top_surface_line_width": "1.0",
            "sparse_infill_pattern": "gyroid",
            "layer_height": "0.46",
        }
        override = json.loads(
            (REPO / "experiments/podoprinter/podoprinter_apexlight_thickline_override.json").read_text()
        )
        self.assertEqual(
            set(override["process_overrides"]),
            {"sparse_infill_pattern", "sparse_infill_line_width"},
        )
        self.assertEqual(override["process_overrides"]["sparse_infill_pattern"], "line")
        self.assertEqual(override["process_overrides"]["sparse_infill_line_width"], "1.46016")
        with TemporaryDirectory() as folder:
            path = Path(folder) / "process.json"
            path.write_text(json.dumps(process), encoding="utf-8")
            written = apply_line_width_file(path, "apex_light")
            plain = json.loads(path.read_text())
            self.assertEqual(plain["sparse_infill_line_width"], "1.2")
            self.assertEqual(plain["outer_wall_line_width"], "1.2")
            self.assertEqual(plain["sparse_infill_pattern"], "gyroid")
            self.assertIn("sparse_infill_line_width", written)
            os.environ["VS_EXTRA_PO"] = json.dumps(override["process_overrides"])
            try:
                apply_line_width_file(path, "apex_light")
            finally:
                os.environ.pop("VS_EXTRA_PO", None)
            thick = json.loads(path.read_text())
        self.assertEqual(thick["sparse_infill_line_width"], "1.46016")
        self.assertEqual(thick["outer_wall_line_width"], "1.2")
        self.assertEqual(thick["inner_wall_line_width"], "1.2")
        self.assertEqual(thick["line_width"], "1.2")
        self.assertEqual(thick["layer_height"], "0.552")
        self.assertEqual(thick["sparse_infill_pattern"], "gyroid")

    def test_belt_step_follows_the_scaled_layer_height(self):
        import io
        import zipfile
        from tempfile import TemporaryDirectory

        from server.printers.line_width import patch_3mf_layer_height

        raw = (
            '   <option opt_key="layer_height">0.65053824</option>\n'
            '   <option opt_key="outer_wall_flow_ratio">1.0142</option>\n'
        )
        with TemporaryDirectory() as folder:
            path = Path(folder) / "model.3mf"
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w") as archive:
                archive.writestr("Metadata/layer_config_ranges.xml", raw)
            path.write_bytes(buf.getvalue())
            self.assertEqual(patch_3mf_layer_height(path, "apex_core"), 1)
            with zipfile.ZipFile(path) as archive:
                text = archive.read("Metadata/layer_config_ranges.xml").decode()
        self.assertIn('opt_key="layer_height">0.78064589', text)
        self.assertIn("outer_wall_flow_ratio", text)
        self.assertNotIn("0.65053824", text)


class ReviewFileTest(unittest.TestCase):

    def test_nozzle_math_keeps_the_two_materials_apart(self):
        self.assertAlmostEqual(scaled_line_width_mm(1.0), 1.2)
        core = scaled_e_per_mm(APEXCORE_OUTER_E_PER_MM)
        light = scaled_e_per_mm(APEXLIGHT_OUTER_E_PER_MM)
        self.assertAlmostEqual(core, APEXCORE_OUTER_E_PER_MM * 1.2)
        self.assertAlmostEqual(light, APEXLIGHT_OUTER_E_PER_MM * 1.2)
        self.assertNotAlmostEqual(core, light, places=4)
        self.assertEqual(APEXLIGHT_FLOW_RATIO, 0.72)
        self.assertAlmostEqual(belt_step_mm(0.42), 0.42 * (2 ** 0.5), places=6)
        self.assertAlmostEqual(belt_step_mm(APEXLIGHT_LAYER_HEIGHT_MM), 0.65, places=2)
        # Layer height is not scaled. The 2.0 mm factory infill width is not the wall width.
        self.assertNotEqual(APEXLIGHT_LAYER_HEIGHT_MM, 0.42)
        self.assertNotEqual(scaled_line_width_mm(1.0), 2.0)

    def test_factory_macros_have_no_heater_setpoint(self):
        rows = scan_factory_macros(REPO / "docs/podoprinter/factory")
        self.assertTrue(any(row["file"] == "homeall.g" and row["kind"] == "fan" for row in rows))
        self.assertTrue(any("M106 P3 T50 H1" in row["text"] for row in rows))
        self.assertFalse(any(row["kind"] == "heater" for row in rows))
        self.assertFalse(any("270" in row["text"] for row in rows))
        bed = (REPO / "docs/podoprinter/factory/bed.g").read_text(encoding="utf-8")
        self.assertIn("G28", bed)
        self.assertIn("G92 Y{move.axes[1].min}", bed)
        self.assertTrue(bed.strip().endswith("M566 X300 Y300        ; reset maximum instantaneous speed changes (mm/min)"))

    def test_review_files_pass_the_machine_checks(self):
        for name, nozzle in (
            ("ApexCore_PodoPrinter_Test_L.gcode", "225"),
            ("ApexLight_PodoPrinter_Test_L.gcode", "260"),
        ):
            text = (REPO / "experiments/podoprinter" / name).read_text(encoding="utf-8")
            summary = validate_podoprinter_gcode(text)
            self.assertIn(f"M109 S{nozzle}", text)
            self.assertNotIn("M109 S270", text)
            self.assertEqual(summary["objects"], ["orthocad_sample_top_insole.stl"])
            self.assertGreater(summary["filament_mm"], 1000)
            self.assertGreater(summary["stations"], 100)
            self.assertLess(summary["z_max"], 273.2)


if __name__ == "__main__":
    unittest.main()
