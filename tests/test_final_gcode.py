"""The printer file is checked after Apex V1 / V2 export, not only before it.

A Y-floor clamp or a three-decimal rewrite can turn a route that missed a
wall into a crossing. Export must reject that file. A route that is still
legal keeps the same bytes. Synthetic toolpaths only.
"""
from __future__ import annotations

import os
import sys
import time
import unittest
from decimal import Decimal
from pathlib import Path
from unittest import mock

os.environ.setdefault("VERTEXSLICE_SLICE_WORKERS", "1")
os.environ.setdefault("VERTEXSLICE_SLICE_EXECUTOR", "thread")

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "scripts" / "g2b_heelmod"))

from server.final_gcode import inspect_final_gcode, validate_final_gcode  # noqa: E402
from server.printers import PrinterLimitError, apply_y_travel_floor, export_gcode  # noqa: E402
from tests.test_apex_v1_printer import PROFILE, synthetic_v2  # noqa: E402

NATIVE = REPO / "experiments/native_slicer_handoff/phase1/ApexCore_Native_TestOrder_1202.gcode"


def _crossing_gcode() -> str:
    """One outer wall and a dip that misses it until Y is raised to 0.090.

    Unclamped, the segment crosses X 105 below the wall. At Y 0.090 it
    crosses the bead, and neither end is within the 0.3 mm seam exclusion.
    """
    text = synthetic_v2()
    start = text.index(";LAYER_CHANGE")
    end = text.index("; filament end gcode ")
    body = "\n".join(
        [
            ";LAYER_CHANGE",
            ";Z:1.000",
            "G1 Z1.000 F12000",
            ";TYPE:Outer wall",
            ";WIDTH:1.00000",
            "G1 X105.000 Y0.300 F12000",
            "G1 X105.000 Y3.000 E0.40000 F600",
            "G1 X104.000 Y1.200 F12000",
            "G1 X105.400 Y-0.800 F12000",
            "M106 S0",
            "M106 P1 S0",
            ";TYPE:Custom",
            "",
        ]
    )
    return text[:start] + body + text[end:]


def _extruding_lines(text: str) -> list[str]:
    kept = []
    for line in text.splitlines():
        code = line.split(";", 1)[0].strip()
        if not (code.startswith("G0") or code.startswith("G1")):
            continue
        words = {}
        for part in code.split():
            if len(part) > 1 and part[0] in "XYZE":
                try:
                    words[part[0]] = float(part[1:])
                except ValueError:
                    pass
        if words.get("E", 0.0) > 1e-9 and ("X" in words or "Y" in words):
            kept.append(line)
    return kept


def _with_model(lines: list[str]) -> str:
    """Put ``lines`` in the model window so Apex V1 can separate start and end."""
    text = synthetic_v2()
    start = text.index(";LAYER_CHANGE")
    end = text.index("; filament end gcode ")
    body = "\n".join(
        [
            ";LAYER_CHANGE",
            ";Z:1.000",
            "G1 Z1.000 F12000",
            *lines,
            "",
        ]
    )
    return text[:start] + body + text[end:]


class FinalGcodeTests(unittest.TestCase):
    def test_unclamped_dip_is_negative_y_and_not_a_crossing(self):
        raw = _crossing_gcode()
        report = inspect_final_gcode(raw, "apex_v2")
        self.assertGreater(report["negative_travel_y"], 0)
        self.assertEqual(report["perimeter_crossings"], 0)
        self.assertEqual(report["inner_crossings"], 0)
        self.assertFalse(report["ok"])

    def test_y_floor_rounding_crosses_and_both_printers_reject(self):
        raw = _crossing_gcode()
        floored = apply_y_travel_floor(raw)
        self.assertIn("Y0.090", floored)
        self.assertNotIn("Y-0.800", floored)
        floored_report = inspect_final_gcode(floored, "apex_v2")
        self.assertEqual(floored_report["negative_travel_y"], 0)
        self.assertGreater(floored_report["perimeter_crossings"], 0)
        self.assertFalse(floored_report["ok"])
        for printer in ("apex_v2", "apex_v1"):
            with self.subTest(printer=printer):
                before = raw
                with self.assertRaises(PrinterLimitError) as caught:
                    export_gcode(before, printer, nozzle_c=225, material_bed_c=0)
                message = str(caught.exception)
                self.assertIn("final gcode rejected", message)
                self.assertIn("perimeter_crossings", message)
                self.assertIn("not delivered", message)

    def test_legal_v2_file_is_the_same_string(self):
        text = synthetic_v2().replace("Y-0.106", "Y1.106").replace("Y-0.310", "Y1.310").replace("Y-0.029", "Y1.029")
        self.assertNotIn("Y-", text)
        started = time.perf_counter()
        exported = export_gcode(text, "apex_v2", nozzle_c=225, material_bed_c=0)
        elapsed = time.perf_counter() - started
        self.assertIs(exported, text)
        report = inspect_final_gcode(exported, "apex_v2")
        self.assertTrue(report["ok"], report)
        self.assertEqual(report["perimeter_crossings"], 0)
        self.assertLess(elapsed, 1.0, f"small file export+validate {elapsed:.3f}s")
        self.assertLess(report["elapsed_s"], 1.0)

    def test_legal_clamp_does_not_change_extrusion(self):
        raw = synthetic_v2()
        exported = export_gcode(raw, "apex_v2", nozzle_c=225, material_bed_c=0)
        self.assertEqual(_extruding_lines(raw), _extruding_lines(exported))
        self.assertNotIn("Y-", exported)
        report = inspect_final_gcode(exported, "apex_v2")
        self.assertTrue(report["ok"], report)
        v1 = export_gcode(raw, "apex_v1", nozzle_c=225, material_bed_c=0)
        v1_report = inspect_final_gcode(v1, "apex_v1")
        self.assertTrue(v1_report["ok"], v1_report)
        self.assertEqual(Decimal(v1_report["belt_travel_mm"]), Decimal("780"))
        # Extrusion length is preserved. V1 X is the existing -5 mm shift.
        raw_e = [line.split("E", 1)[1] for line in _extruding_lines(raw)]
        v1_e = [line.split("E", 1)[1] for line in _extruding_lines(v1)]
        self.assertEqual(raw_e, v1_e)

    def test_travel_x_limits_follow_the_printer(self):
        wide = _with_model(["G1 X260.000 Y1.000 F12000", "G1 X140.000 Y1.000 E0.10000 F600"])
        with self.assertRaises(PrinterLimitError) as v2_caught:
            export_gcode(wide, "apex_v2", nozzle_c=225, material_bed_c=0)
        self.assertIn("x_limit", str(v2_caught.exception))
        # 260 - 5 = 255, inside the 270 mm Apex V1 bed.
        v1 = export_gcode(wide, "apex_v1", nozzle_c=225, material_bed_c=0)
        self.assertIn("X255.000", v1)
        low = _with_model(["G1 X1.000 Y1.000 F12000", "G1 X140.000 Y1.000 E0.10000 F600"])
        exported_v2 = export_gcode(low, "apex_v2", nozzle_c=225, material_bed_c=0)
        self.assertIn("X1.000", exported_v2)
        with self.assertRaises(PrinterLimitError) as v1_caught:
            export_gcode(low, "apex_v1", nozzle_c=225, material_bed_c=0)
        self.assertIn("x_limit", str(v1_caught.exception))

    def test_missing_reprime_and_bad_e_are_rejected(self):
        missing = _with_model(
            [
                "G1 E-1.500 F1800",
                "G1 X140.000 Y1.000 F12000",
                "G1 X142.000 Y1.000 E0.10000 F600",
            ]
        )
        bad_e = _with_model(["G1 X140.000 Y1.000 E-0.50000 F600"])
        for printer in ("apex_v2", "apex_v1"):
            with self.subTest(printer=printer, case="reprime"):
                with self.assertRaises(PrinterLimitError) as caught:
                    export_gcode(missing, printer, nozzle_c=225, material_bed_c=0)
                self.assertIn("retract_pairs", str(caught.exception))
            with self.subTest(printer=printer, case="bad_e"):
                with self.assertRaises(PrinterLimitError) as caught:
                    export_gcode(bad_e, printer, nozzle_c=225, material_bed_c=0)
                self.assertIn("bad_e", str(caught.exception))

    def test_belt_backward_is_rejected(self):
        backward = _with_model(["G1 Z0.000 F12000"])
        with self.assertRaises(PrinterLimitError) as caught:
            export_gcode(backward, "apex_v2", nozzle_c=225, material_bed_c=0)
        self.assertIn("belt_backward", str(caught.exception))
        with self.assertRaises(PrinterLimitError) as v1_caught:
            export_gcode(backward, "apex_v1", nozzle_c=225, material_bed_c=0)
        self.assertIn("backward", str(v1_caught.exception).lower())

    def test_g92_below_zero_is_not_left_as_a_travel(self):
        text = "\n".join(
            [
                "G90",
                "M83",
                "G92 X10 Y-1.000",
                "G1 X12.000 F12000",
                "G1 X14.000 Y1.000 E0.01000 F600",
            ]
        ) + "\n"
        with self.assertRaises(PrinterLimitError) as caught:
            export_gcode(text, "apex_v2", nozzle_c=225, material_bed_c=0)
        self.assertIn("negative_travel_y", str(caught.exception))
        self.assertNotIn("Y0.090", str(caught.exception))

    def test_native_export_recovers_the_clamped_crossing_when_a_door_exists(self):
        engine = REPO / "experiments" / "native_slicer_handoff" / "engine"
        sys.path.insert(0, str(engine))
        from native_orthotic import _export_printer

        # export_gcode still rejects the unrecovered clamp. Native export
        # re-routes that counted crossing when a printed wall vertex clears it.
        for printer in ("apex_v2", "apex_v1"):
            with self.subTest(printer=printer):
                text, recovery = _export_printer(_crossing_gcode(), printer, "apex_core", None)
                report = inspect_final_gcode(text, printer)
                self.assertTrue(report["ok"], report)
                self.assertEqual(report["perimeter_crossings"], 0)
                self.assertIsNotNone(recovery)
                self.assertTrue(recovery["activated"])
                self.assertNotIn("final_crossing_recovery", text)

    def _legal(self) -> str:
        return (
            synthetic_v2()
            .replace("Y-0.106", "Y1.106")
            .replace("Y-0.310", "Y1.310")
            .replace("Y-0.029", "Y1.029")
        )

    def test_engine_validation_is_not_behind_the_http_defer_flag(self):
        """Geometry and toolpath checks run inside the slicer, not the export flag."""
        import inspect

        engine = REPO / "experiments" / "native_slicer_handoff" / "engine"
        sys.path.insert(0, str(engine))
        import native_orthotic

        build = inspect.getsource(native_orthotic.build_gcode)
        self.assertIn("report = _validate(", build)
        module = inspect.getsource(native_orthotic)
        self.assertNotIn("deferred_final_gcode_check", module)
        self.assertNotIn("_DEFER_FINAL_GCODE_CHECK", module)

    def test_direct_slice_stl_and_cli_still_validate(self):
        engine = REPO / "experiments" / "native_slicer_handoff" / "engine"
        sys.path.insert(0, str(engine))
        import native_orthotic
        from cli import _for_printer

        legal = self._legal()
        calls: list[str] = []
        real = validate_final_gcode

        def spy(text, printer):
            calls.append(printer)
            return real(text, printer)

        with mock.patch("server.final_gcode.validate_final_gcode", spy), mock.patch.object(
            native_orthotic, "read_stl", return_value=object()
        ), mock.patch.object(native_orthotic, "build_gcode", return_value=(legal, {"layers": 1})):
            text, report = native_orthotic.slice_stl(Path("unused.stl"))
            self.assertEqual(report["layers"], 1)
            self.assertEqual(calls, ["apex_v2"])
            # Default material is apex_core: native export applies wall feeds and +5 C.
            self.assertIn("M104 S230", text)
            self.assertIn("M109 S230", text)
            self.assertTrue(inspect_final_gcode(text, "apex_v2")["ok"])
            exported = _for_printer(legal, "apex_v1")
        self.assertEqual(calls, ["apex_v2", "apex_v1"])
        self.assertNotEqual(exported, legal)
        report = inspect_final_gcode(exported, "apex_v1")
        self.assertTrue(report["ok"], report)

    def test_http_checks_the_delivered_file_once_sync_and_async(self):
        from fastapi.testclient import TestClient

        from server.app import app, slice_queue

        legal = self._legal()
        calls: list[tuple[str, str]] = []
        real = validate_final_gcode

        def spy(text, printer):
            calls.append((printer, text))
            return real(text, printer)

        def fake(dest, profile, **kwargs):
            engine = REPO / "experiments" / "native_slicer_handoff" / "engine"
            sys.path.insert(0, str(engine))
            from native_orthotic import _export_printer

            # The chain export. Under the HTTP defer flag this must not check.
            text, _recovery = _export_printer(legal, None, "apex_core", None)
            path = Path(kwargs["work_dir"]) / "out.gcode"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
            return path, {"elapsed_s": 0.01, "peak_rss_kb": 1, "chain": "test", "native": "1"}

        slice_queue.reset_for_tests()
        try:
            with mock.patch("server.final_gcode.validate_final_gcode", spy), mock.patch(
                "server.app.slice_stl", fake
            ):
                client = TestClient(app)
                for printer in ("apex_v2", "apex_v1"):
                    with self.subTest(printer=printer, mode="sync"):
                        before = len(calls)
                        sync = client.post(
                            "/v1/slice",
                            data={"profile_id": PROFILE, "printer": printer, "material": "apex_core"},
                            files={"model": ("synthetic.stl", b"solid s\nendsolid s\n", "model/stl")},
                        )
                        self.assertEqual(sync.status_code, 200, sync.text)
                        self.assertEqual(len(calls) - before, 1)
                        checked_printer, checked = calls[-1]
                        self.assertEqual(checked_printer, printer)
                        self.assertEqual(sync.text, checked)
                    with self.subTest(printer=printer, mode="async"):
                        before = len(calls)
                        accepted = client.post(
                            "/v1/slice/jobs",
                            data={"profile_id": PROFILE, "printer": printer, "material": "apex_core"},
                            files={"model": ("synthetic.stl", b"solid s\nendsolid s\n", "model/stl")},
                        )
                        self.assertEqual(accepted.status_code, 202, accepted.text)
                        job_id = accepted.json()["job_id"]
                        deadline = time.monotonic() + 5
                        body = {}
                        while time.monotonic() < deadline:
                            body = client.get(f"/v1/slice/jobs/{job_id}").json()
                            if body["status"] in ("succeeded", "failed"):
                                break
                            time.sleep(0.02)
                        result = client.get(f"/v1/slice/jobs/{job_id}/result")
                        self.assertEqual(body["status"], "succeeded", body)
                        self.assertEqual(result.status_code, 200, result.text)
                        self.assertEqual(len(calls) - before, 1)
                        checked_printer, checked = calls[-1]
                        self.assertEqual(checked_printer, printer)
                        self.assertEqual(result.text, checked)
        finally:
            slice_queue.wait_idle(3)
            slice_queue.reset_for_tests()

    def test_http_slice_and_jobs_reject_both_printers(self):
        from fastapi.testclient import TestClient

        from server.app import app, slice_queue

        payload = _crossing_gcode()

        def fake(dest, profile, **kwargs):
            path = Path(kwargs["work_dir"]) / "out.gcode"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(payload, encoding="utf-8")
            return path, {"elapsed_s": 0.01, "peak_rss_kb": 1, "chain": "test"}

        slice_queue.reset_for_tests()
        try:
            with mock.patch("server.app.slice_stl", fake):
                client = TestClient(app)
                for printer in ("apex_v2", "apex_v1"):
                    with self.subTest(printer=printer):
                        sync = client.post(
                            "/v1/slice",
                            data={"profile_id": PROFILE, "printer": printer},
                            files={"model": ("synthetic.stl", b"solid s\nendsolid s\n", "model/stl")},
                        )
                        accepted = client.post(
                            "/v1/slice/jobs",
                            data={"profile_id": PROFILE, "printer": printer},
                            files={"model": ("synthetic.stl", b"solid s\nendsolid s\n", "model/stl")},
                        )
                        self.assertEqual(accepted.status_code, 202, accepted.text)
                        job_id = accepted.json()["job_id"]
                        deadline = time.monotonic() + 5
                        body = {}
                        while time.monotonic() < deadline:
                            body = client.get(f"/v1/slice/jobs/{job_id}").json()
                            if body["status"] in ("succeeded", "failed"):
                                break
                            time.sleep(0.02)
                        result = client.get(f"/v1/slice/jobs/{job_id}/result")
                        self.assertEqual(sync.status_code, 422, sync.text)
                        self.assertIn("final gcode rejected", sync.json()["detail"])
                        self.assertIn("perimeter_crossings", sync.json()["detail"])
                        self.assertEqual(body["status"], "failed")
                        self.assertIn("final gcode rejected", body["error"])
                        self.assertEqual(result.status_code, 422, result.text)
        finally:
            slice_queue.wait_idle(3)
            slice_queue.reset_for_tests()

    def test_crossing_count_matches_the_production_grader(self):
        self.assertTrue(NATIVE.is_file(), f"missing {NATIVE}")
        text = NATIVE.read_text(encoding="utf-8", errors="replace")
        from check_travel_wall_crossings import analyze

        started = time.perf_counter()
        report = inspect_final_gcode(text, "apex_v2")
        elapsed = time.perf_counter() - started
        graded = analyze(text)
        self.assertEqual(report["perimeter_crossings"], graded["totals"]["perimeter_crossings"])
        self.assertEqual(report["inner_crossings"], graded["totals"]["inner_crossings"])
        self.assertGreater(report["perimeter_crossings"], 0)
        self.assertEqual(report["negative_travel_y"], 0)
        self.assertEqual(report["bad_e"], 0)
        self.assertEqual(report["retract_pairs"], 0)
        self.assertEqual(report["belt_backward"], 0)
        self.assertLess(elapsed, 8.0, f"final validation {elapsed:.3f}s")
        # The stored phase1 file predates the zero-cross path. Matching the
        # grader is the tolerance lock. Delivering it would be a reject.
        with self.assertRaises(PrinterLimitError):
            validate_final_gcode(text, "apex_v2")


if __name__ == "__main__":
    unittest.main()
