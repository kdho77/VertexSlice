"""Timing headers on POST /v1/slice. The slicer is patched. G-code bytes are the fake body.

X-Slice-Seconds stays the elapsed_s value the slice function returned.
"""
from __future__ import annotations

import asyncio
import logging
import os
import time
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("VERTEXSLICE_SLICE_WORKERS", "1")
os.environ.setdefault("VERTEXSLICE_SLICE_EXECUTOR", "thread")

REPO = Path(__file__).resolve().parents[1]
PROFILE = "apex-v2-insole-95a"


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


class SliceTimingTests(unittest.TestCase):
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
        self.queue.reset_for_tests()

    def _stats(self):
        return {"elapsed_s": 0.05, "peak_rss_kb": 42, "chain": "apex_core-g2b-v1"}

    def test_headers_split_queue_prep_slice_and_region(self):
        asyncio.run(self._headers())

    async def _headers(self):
        import httpx

        def fake(dest, profile, **kwargs):
            time.sleep(0.15)
            return _gcode(kwargs["work_dir"], b"; timing\n"), self._stats()

        def verify(*_args, **_kwargs):
            time.sleep(0.05)
            return {"prepared": 1, "verified": 1}

        with mock.patch("server.app.slice_stl", fake), mock.patch("server.app.is_3mf_file", return_value=True), mock.patch(
            "server.region_infill.verify_sliced_regions", verify
        ):
            transport = httpx.ASGITransport(app=self.app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test", timeout=10.0) as client:
                response = await client.post(
                    "/v1/slice",
                    data={"profile_id": PROFILE, "material": "apex_core", "infill_density": "26"},
                    files={"model": ("model.3mf", b"solid t\nendsolid t\n", "model/3mf")},
                )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.content, b"; timing\n")
        self.assertEqual(response.headers["X-Slice-Seconds"], "0.05")
        prep = float(response.headers["X-Prep-Seconds"])
        region = float(response.headers["X-Region-Verify-Seconds"])
        queue_wait = float(response.headers["X-Queue-Wait-Seconds"])
        total = float(response.headers["X-Total-Seconds"])
        self.assertGreater(prep, 0.05)
        self.assertLess(prep, 0.5)
        self.assertGreater(region, 0.02)
        self.assertLess(region, 0.4)
        self.assertGreaterEqual(queue_wait, 0.0)
        self.assertGreater(total, prep)
        lines = [line for line in self.capture.lines if line.startswith("slice_timing ")]
        self.assertTrue(lines, self.capture.lines)
        self.assertIn("slice_s=0.05", lines[-1])
        self.assertIn("outcome=ok", lines[-1])
        self.assertNotIn("model.3mf", lines[-1])

    def test_stl_region_time_is_zero_and_second_request_waits(self):
        asyncio.run(self._queue_wait())

    async def _queue_wait(self):
        import httpx

        hold = __import__("threading").Event()
        started = __import__("threading").Event()

        def fake(dest, profile, **kwargs):
            payload = Path(dest).read_bytes()
            if payload.startswith(b"first"):
                started.set()
                self.assertTrue(hold.wait(5))
            return _gcode(kwargs["work_dir"], b"; " + payload), {"elapsed_s": 1.25, "peak_rss_kb": 1}

        with mock.patch("server.app.slice_stl", fake):
            transport = httpx.ASGITransport(app=self.app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test", timeout=10.0) as client:
                first = asyncio.create_task(
                    client.post(
                        "/v1/slice",
                        data={"profile_id": PROFILE, "material": "apex_core"},
                        files={"model": ("a.stl", b"first", "model/stl")},
                    )
                )
                self.assertTrue(await asyncio.to_thread(started.wait, 5))
                second_task = asyncio.create_task(
                    client.post(
                        "/v1/slice",
                        data={"profile_id": PROFILE, "material": "apex_core"},
                        files={"model": ("b.stl", b"second", "model/stl")},
                    )
                )
                await asyncio.sleep(0.2)
                hold.set()
                first_response, second = await asyncio.gather(first, second_task)
        self.assertEqual(first_response.status_code, 200, first_response.text)
        self.assertEqual(second.status_code, 200, second.text)
        self.assertEqual(first_response.headers["X-Slice-Seconds"], "1.25")
        self.assertEqual(second.headers["X-Slice-Seconds"], "1.25")
        self.assertEqual(second.headers["X-Region-Verify-Seconds"], "0.000")
        self.assertGreater(float(second.headers["X-Queue-Wait-Seconds"]), 0.05)
        self.assertLess(float(first_response.headers["X-Queue-Wait-Seconds"]), float(second.headers["X-Queue-Wait-Seconds"]))


if __name__ == "__main__":
    unittest.main()
