"""Correlation ids and the opt-in native profile header. The slicer is patched.

No mesh bytes are logged. Invalid ids are dropped. Profiling stays off unless
the slice stats include a profile report.
"""
from __future__ import annotations

import json
import logging
import os
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("VERTEXSLICE_SLICE_WORKERS", "1")
os.environ.setdefault("VERTEXSLICE_SLICE_EXECUTOR", "thread")

PROFILE = "apex-v2-insole-95a"
_EXISTING = (
    "x-slice-seconds",
    "x-prep-seconds",
    "x-region-verify-seconds",
    "x-queue-wait-seconds",
    "x-total-seconds",
)


def _gcode(work_dir, payload: bytes) -> Path:
    work = Path(work_dir)
    work.mkdir(parents=True, exist_ok=True)
    path = work / "out.gcode"
    path.write_bytes(payload)
    return path


class _Capture(logging.Handler):
    def __init__(self) -> None:
        super().__init__()
        self.lines: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.lines.append(record.getMessage())


class CorrelationHeaderTests(unittest.TestCase):
    def setUp(self) -> None:
        from server.app import app, slice_queue
        from server.jobs import configure_slice_logger

        self.app = app
        self.queue = slice_queue
        self.queue.reset_for_tests()
        self.capture = _Capture()
        configure_slice_logger().addHandler(self.capture)

    def tearDown(self) -> None:
        from server.jobs import configure_slice_logger

        configure_slice_logger().removeHandler(self.capture)
        self.queue.wait_idle(3)
        self.queue.reset_for_tests()

    def _stats(self, profile=None):
        stats = {"elapsed_s": 0.05, "peak_rss_kb": 42, "chain": "apex_core-g2b-v1"}
        if profile is not None:
            stats["native_profile"] = profile
        return stats

    def _post(self, client, headers=None, path="/v1/slice"):
        return client.post(
            path,
            data={"profile_id": PROFILE, "material": "apex_core"},
            files={"model": ("box.stl", b"solid box\nendsolid box\n", "model/stl")},
            headers=headers or {},
        )

    def _timing_line(self) -> str:
        lines = [line for line in self.capture.lines if line.startswith("slice_timing ")]
        self.assertTrue(lines, self.capture.lines)
        return lines[-1]

    def _x_names(self, response) -> list[str]:
        names = []
        for key, _value in response.headers.raw:
            text = key.decode("latin1")
            if text.lower().startswith("x-"):
                names.append(text.lower())
        return names

    def test_valid_ids_are_appended_and_invalid_ids_are_dropped(self):
        from fastapi.testclient import TestClient

        def fake(dest, profile, **kwargs):
            return _gcode(kwargs["work_dir"], b"; box\n"), self._stats()

        too_long = "a" * 65
        with mock.patch("server.app.slice_stl", fake):
            client = TestClient(self.app)
            response = self._post(
                client,
                {
                    "X-Export-Id": "export_1",
                    "X-Foot-Id": too_long,
                },
            )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.content, b"; box\n")
        self.assertEqual(response.headers["X-Export-Id"], "export_1")
        self.assertNotIn("X-Foot-Id", response.headers)
        self.assertNotIn("X-Native-Profile", response.headers)
        names = self._x_names(response)
        for earlier, later in zip(_EXISTING, _EXISTING[1:]):
            self.assertLess(names.index(earlier), names.index(later), names)
        self.assertLess(names.index("x-total-seconds"), names.index("x-export-id"), names)
        line = self._timing_line()
        self.assertIn("slice_s=0.05", line)
        self.assertIn("outcome=ok", line)
        self.assertTrue(line.endswith("outcome=ok export_id=export_1 foot_id=") or " export_id=export_1 foot_id=" in line)
        self.assertNotIn(too_long, line)
        self.assertNotIn("box.stl", line)
        self.assertNotIn("solid", line)

    def test_rejected_characters_are_not_logged(self):
        from fastapi.testclient import TestClient

        def fake(dest, profile, **kwargs):
            return _gcode(kwargs["work_dir"], b"; box\n"), self._stats()

        bad = "../secret"
        with mock.patch("server.app.slice_stl", fake):
            client = TestClient(self.app)
            response = self._post(client, {"X-Export-Id": bad, "X-Foot-Id": "Right Foot"})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertNotIn("X-Export-Id", response.headers)
        self.assertNotIn("X-Foot-Id", response.headers)
        line = self._timing_line()
        self.assertIn("export_id= foot_id=", line)
        self.assertNotIn("secret", line)
        self.assertNotIn("Right", line)
        self.assertNotIn(bad, line)

    def test_profile_header_is_absent_until_the_slice_reports_one(self):
        from fastapi.testclient import TestClient

        from server.app import compact_native_profile

        profile = {
            "ops": [
                {"op": "gyroid", "s": 1.25, "entries": 4, "label": "Gyroid generation and clipping"},
                {"op": "gcode_emission", "s": 0.125, "entries": 1},
                {"op": "../secret.stl", "s": 9, "entries": 1},
            ]
        }

        def bare(dest, profile_obj, **kwargs):
            return _gcode(kwargs["work_dir"], b"; bare\n"), self._stats()

        def fake(dest, profile_obj, **kwargs):
            return _gcode(kwargs["work_dir"], b"; box\n"), self._stats(profile)

        client = TestClient(self.app)
        with mock.patch("server.app.slice_stl", bare):
            quiet = self._post(client)
        self.assertEqual(quiet.status_code, 200, quiet.text)
        self.assertEqual(quiet.content, b"; bare\n")
        self.assertNotIn("X-Native-Profile", quiet.headers)
        for name in _EXISTING:
            self.assertIn(name, self._x_names(quiet))

        with mock.patch("server.app.slice_stl", fake):
            on = self._post(
                client,
                {"X-Export-Id": "exp-1", "X-Foot-Id": "foot-1"},
            )
        self.assertEqual(on.status_code, 200, on.text)
        self.assertNotIn("/", on.headers["X-Native-Profile"])
        self.assertNotIn("secret", on.headers["X-Native-Profile"])
        parsed = json.loads(on.headers["X-Native-Profile"])
        self.assertEqual(parsed["gyroid"], {"s": 1.25, "calls": 4})
        self.assertEqual(parsed["gcode_emission"], {"s": 0.125, "calls": 1})
        self.assertNotIn("../secret.stl", parsed)
        self.assertLess(len(on.headers["X-Native-Profile"].encode("utf-8")), 2048)
        self.assertEqual(on.headers["X-Native-Profile"], compact_native_profile(profile))
        names = self._x_names(on)
        self.assertLess(names.index("x-total-seconds"), names.index("x-export-id"), names)
        self.assertLess(names.index("x-export-id"), names.index("x-foot-id"), names)
        self.assertLess(names.index("x-foot-id"), names.index("x-native-profile"), names)
        for name in _EXISTING:
            self.assertIn(name, names)

    def test_job_submit_echoes_ids_onto_the_result(self):
        from fastapi.testclient import TestClient

        def fake(dest, profile, **kwargs):
            return _gcode(kwargs["work_dir"], b"; job\n"), self._stats()

        with mock.patch("server.app.slice_stl", fake):
            client = TestClient(self.app)
            accepted = self._post(
                client,
                {"X-Export-Id": "exp-9", "X-Foot-Id": "foot_L"},
                path="/v1/slice/jobs",
            )
            self.assertEqual(accepted.status_code, 202, accepted.text)
            self.assertEqual(accepted.headers["X-Export-Id"], "exp-9")
            self.assertEqual(accepted.headers["X-Foot-Id"], "foot_L")
            self.assertNotIn("X-Native-Profile", accepted.headers)
            job_id = accepted.json()["job_id"]
            self.queue.wait_idle(3)
            result = client.get(f"/v1/slice/jobs/{job_id}/result")
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(result.content, b"; job\n")
        self.assertEqual(result.headers["X-Export-Id"], "exp-9")
        self.assertEqual(result.headers["X-Foot-Id"], "foot_L")
        self.assertNotIn("X-Native-Profile", result.headers)
        names = self._x_names(result)
        self.assertLess(names.index("x-total-seconds"), names.index("x-export-id"), names)
        self.assertLess(names.index("x-export-id"), names.index("x-foot-id"), names)
        line = self._timing_line()
        self.assertIn("export_id=exp-9 foot_id=foot_L", line)
        self.assertNotIn("box.stl", line)


if __name__ == "__main__":
    unittest.main()
