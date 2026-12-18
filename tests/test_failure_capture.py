"""Failure capture is off by default and redacts identifiers when it runs."""

from __future__ import annotations

import json
import os
import unittest
from pathlib import Path
from unittest.mock import patch

from server import failure_capture
from server.failure_capture import ENV_DIR, ENV_FLAG


class _Prepared:
    def __init__(self, filename, blob):
        self.filename = filename
        self.model_bytes = blob
        self.material_id = "apex_core"
        self.profile_id = "apex-v2-insole-95a"
        self.printer_id = "apex_v2"
        self.overrides = {"sparse_infill_density": "26%", "print_direction": "toe_first"}


class _Boom:
    @property
    def filename(self):
        raise AssertionError("success path read a filename")

    @property
    def model_bytes(self):
        raise AssertionError("success path read mesh bytes")


class FailureCaptureTest(unittest.TestCase):
    def setUp(self):
        self._flag = os.environ.get(ENV_FLAG)
        self._directory = os.environ.get(ENV_DIR)
        os.environ.pop(ENV_FLAG, None)
        os.environ.pop(ENV_DIR, None)

    def tearDown(self):
        if self._flag is None:
            os.environ.pop(ENV_FLAG, None)
        else:
            os.environ[ENV_FLAG] = self._flag
        if self._directory is None:
            os.environ.pop(ENV_DIR, None)
        else:
            os.environ[ENV_DIR] = self._directory

    def test_success_does_no_work_even_when_capture_is_enabled(self):
        os.environ[ENV_FLAG] = "1"
        with patch.object(failure_capture.hashlib, "sha256", side_effect=AssertionError("hashed")):
            self.assertIsNone(failure_capture.on_success())
        # Disabled failures also return before hashing or reading the request.
        os.environ.pop(ENV_FLAG, None)
        with patch.object(failure_capture.hashlib, "sha256", side_effect=AssertionError("hashed")):
            self.assertIsNone(failure_capture.capture_failure(RuntimeError("x"), status=422, prepared=_Boom()))

    def test_disabled_capture_writes_nothing(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            os.environ[ENV_DIR] = tmp
            result = failure_capture.capture_failure(
                RuntimeError("patient jane@clinic.example failed"),
                status=422,
                prepared=_Prepared("Jane Doe.stl", b"mesh-bytes"),
            )
            self.assertIsNone(result)
            self.assertEqual(list(Path(tmp).iterdir()), [])

    def test_enabled_failure_writes_a_redacted_bundle(self):
        import tempfile

        blob = b"solid-native-mesh"
        with tempfile.TemporaryDirectory() as tmp:
            os.environ[ENV_FLAG] = "1"
            os.environ[ENV_DIR] = tmp
            exc = RuntimeError(
                "native ApexCore validation failed: travel_inside, skin_bond: "
                "jane.doe@clinic.example phone +1 415 555 0134 "
                "token=secret-value path=/home/patient/foot.stl"
            )
            folder = failure_capture.capture_failure(
                exc,
                status=422,
                prepared=_Prepared("Jane Doe jane@clinic.example.stl", blob),
            )
            self.assertIsNotNone(folder)
            meta = json.loads((folder / "meta.json").read_text(encoding="utf-8"))
            raw = json.dumps(meta)
            self.assertEqual(meta["schema"], failure_capture.SCHEMA)
            self.assertEqual(meta["status"], 422)
            self.assertEqual(meta["error_type"], "RuntimeError")
            self.assertEqual(meta["checks"], ["travel_inside", "skin_bond"])
            self.assertEqual(meta["material_id"], "apex_core")
            self.assertEqual(meta["input_bytes"], len(blob))
            self.assertEqual(len(meta["input_sha256"]), 64)
            self.assertEqual(len(meta["filename_sha256"]), 64)
            self.assertNotIn("Jane Doe", raw)
            self.assertNotIn("@", raw)
            self.assertNotIn("415 555", raw)
            self.assertNotIn("secret-value", raw)
            self.assertNotIn("/home/patient", raw)
            self.assertIn("[redacted-email]", meta["detail"])
            self.assertIn("[redacted-phone]", meta["detail"])
            self.assertIn("[redacted-path]", meta["detail"])
            self.assertIn("token=[redacted]", meta["detail"])
            self.assertEqual((folder / "input.stl").read_bytes(), blob)
            names = sorted(path.name for path in folder.iterdir())
            self.assertEqual(names, ["input.stl", "meta.json"])

    def test_slice_error_logger_is_the_only_jobs_hook(self):
        source = (Path(__file__).resolve().parents[1] / "server" / "jobs.py").read_text(encoding="utf-8")
        self.assertIn("def log_slice_error", source)
        self.assertIn("capture_failure(exc, status=status, prepared=prepared)", source)
        timing = source.split("def log_slice_timing", 1)[1].split("\ndef ", 1)[0]
        self.assertNotIn("capture_failure", timing)


if __name__ == "__main__":
    unittest.main()
