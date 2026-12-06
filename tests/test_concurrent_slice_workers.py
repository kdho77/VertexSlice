"""Two slice worker threads: overlap without changing per-job G-code."""

from __future__ import annotations

import asyncio
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
SAMPLE = REPO / "validation" / "test_models" / "orthocad_sample_top_insole.stl"
PROFILE = "apex-v2-insole-95a"


class SliceWorkerConcurrencyTests(unittest.TestCase):
    def test_two_workers_run_slices_overlapped(self):
        os.environ["VERTEXSLICE_SLICE_WORKERS"] = "2"
        os.environ["VERTEXSLICE_SLICE_EXECUTOR"] = "thread"
        from server.job_store import MemoryJobStore
        from server.jobs import PreparedSlice, SliceJobQueue

        hold = threading.Event()
        started = threading.Event()
        inflight = {"n": 0, "max": 0}
        lock = threading.Lock()

        def runner(prepared: PreparedSlice):
            with lock:
                inflight["n"] += 1
                inflight["max"] = max(inflight["max"], inflight["n"])
            try:
                started.set()
                self.assertTrue(hold.wait(10))
                tag = prepared.filename or "x"
                return f"; {tag}\n", {"X-Slice-Seconds": "0.1"}
            finally:
                with lock:
                    inflight["n"] -= 1

        def prepare(stored):
            return PreparedSlice(
                model_bytes=stored.model_bytes or b"",
                suffix=stored.suffix,
                filename=stored.filename,
                profile_id=stored.profile_id,
                material_id=stored.material_id,
                profile=object(),
                overrides=dict(stored.overrides),
                belt_insole_place=stored.belt_insole_place,
                timeout_s=stored.timeout_s,
            )

        queue = SliceJobQueue(runner, prepare, MemoryJobStore())
        self.assertEqual(queue._max_workers, 2)
        items = []
        for name in ("left.stl", "right.stl"):
            items.append(
                queue.submit_sync(
                    PreparedSlice(
                        model_bytes=b"solid x\nendsolid x\n",
                        suffix=".stl",
                        filename=name,
                        profile_id=PROFILE,
                        material_id="apex_core",
                        profile=object(),
                        overrides={},
                        belt_insole_place=True,
                        timeout_s=260,
                    )
                )
            )
        self.assertTrue(started.wait(5))
        time.sleep(0.05)
        self.assertGreaterEqual(inflight["max"], 2, inflight)
        hold.set()
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and any(not item.done.is_set() for item in items):
            time.sleep(0.02)
        self.assertTrue(all(item.done.is_set() for item in items))
        texts = {item.text for item in items}
        self.assertEqual(texts, {"; left.stl\n", "; right.stl\n"})
        queue.wait_idle(2)


class NativeConcurrentSliceHttpTests(unittest.TestCase):
    """Live ApexCore native pair through POST /v1/slice (subprocess, workers=2)."""

    @classmethod
    def setUpClass(cls):
        cls._skip = None
        if not SAMPLE.is_file():
            cls._skip = "sample STL missing"
            return
        try:
            sys.path.insert(0, str(REPO / "experiments" / "native_slicer_handoff" / "engine"))
            import native_orthotic  # noqa: F401
        except Exception as exc:
            cls._skip = f"native engine unavailable: {exc}"
            return
        cls.left_bytes = SAMPLE.read_bytes()

    def setUp(self):
        if self._skip:
            self.skipTest(self._skip)

    def test_concurrent_pair_matches_solo_and_finishes_in_one_slice_time(self):
        script = REPO / "tests" / "_concurrent_native_slice_child.py"
        self.assertTrue(script.is_file())
        env = os.environ.copy()
        env["VERTEXSLICE_SLICE_WORKERS"] = "2"
        env["VERTEXSLICE_SLICE_EXECUTOR"] = "process"
        env["VS_APEX_CORE_NATIVE"] = "1"
        env.setdefault("PYTHONPATH", str(REPO))
        import subprocess

        proc = subprocess.run(
            [sys.executable, str(script)],
            cwd=str(REPO),
            env=env,
            capture_output=True,
            text=True,
            timeout=600,
        )
        if proc.returncode != 0:
            self.fail(f"child exit {proc.returncode}\nstdout:\n{proc.stdout}\nstderr:\n{proc.stderr}")
        lines = [ln for ln in proc.stdout.strip().splitlines() if ln.startswith("METRIC ")]
        metrics = {}
        for line in lines:
            _, key, val = line.split(" ", 2)
            metrics[key] = val
        solo_left = float(metrics["solo_left_s"])
        solo_right = float(metrics["solo_right_s"])
        pair_wall = float(metrics["pair_wall_s"])
        one_slice = max(solo_left, solo_right)
        self.assertLess(pair_wall, one_slice * 1.35 + 2.0, metrics)
        self.assertGreater(pair_wall, one_slice * 0.5, metrics)
        self.assertEqual(metrics["concurrent_match_left"], "1")
        self.assertEqual(metrics["concurrent_match_right"], "1")
        self.assertEqual(metrics["workers"], "2")
        if metrics.get("apexlight_flag_off_ok") != "1":
            sys.stderr.write(
                "note: apex_light Orca path not exercised here (no orca-slicer in PATH)\n"
            )


if __name__ == "__main__":
    unittest.main()