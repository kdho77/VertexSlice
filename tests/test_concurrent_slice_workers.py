"""Two slice slots overlap. Thread mode is in-process. Process mode is the GIL escape.

These tests do not run a real insole slice. Byte identity of real G-code is
tests/proof_parallel_slice.py.
"""
from __future__ import annotations

import os
import threading
import time
import unittest
from pathlib import Path

os.environ.setdefault("VERTEXSLICE_SLICE_WORKERS", "1")
os.environ.setdefault("VERTEXSLICE_SLICE_EXECUTOR", "thread")

PROFILE = "apex-v2-insole-95a"


class _Env:
    def __init__(self, **values: str):
        self.values = values
        self.old: dict[str, str | None] = {}

    def __enter__(self):
        for key, value in self.values.items():
            self.old[key] = os.environ.get(key)
            os.environ[key] = value
        return self

    def __exit__(self, *_args):
        for key, value in self.old.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def _prepared(name: str, body: bytes = b"solid x\nendsolid x\n"):
    from server.jobs import PreparedSlice

    return PreparedSlice(
        model_bytes=body,
        suffix=".stl",
        filename=name,
        profile_id=PROFILE,
        material_id="apex_core",
        profile=object(),
        overrides={"sparse_infill_density": "26%", "print_direction": "toe_first"},
        belt_insole_place=True,
        timeout_s=260,
    )


class EnvTests(unittest.TestCase):
    def test_workers_default_two_and_cap_at_eight(self):
        from server.jobs import slice_executor_from_env, slice_workers_from_env

        old_w = os.environ.get("VERTEXSLICE_SLICE_WORKERS")
        old_e = os.environ.get("VERTEXSLICE_SLICE_EXECUTOR")
        try:
            os.environ.pop("VERTEXSLICE_SLICE_WORKERS", None)
            os.environ.pop("VERTEXSLICE_SLICE_EXECUTOR", None)
            self.assertEqual(slice_workers_from_env(), 2)
            self.assertEqual(slice_executor_from_env(), "process")
            os.environ["VERTEXSLICE_SLICE_WORKERS"] = "0"
            self.assertEqual(slice_workers_from_env(), 1)
            os.environ["VERTEXSLICE_SLICE_WORKERS"] = "99"
            self.assertEqual(slice_workers_from_env(), 8)
            os.environ["VERTEXSLICE_SLICE_WORKERS"] = "nope"
            self.assertEqual(slice_workers_from_env(), 1)
            os.environ["VERTEXSLICE_SLICE_EXECUTOR"] = "thread"
            self.assertEqual(slice_executor_from_env(), "thread")
        finally:
            if old_w is None:
                os.environ.pop("VERTEXSLICE_SLICE_WORKERS", None)
            else:
                os.environ["VERTEXSLICE_SLICE_WORKERS"] = old_w
            if old_e is None:
                os.environ.pop("VERTEXSLICE_SLICE_EXECUTOR", None)
            else:
                os.environ["VERTEXSLICE_SLICE_EXECUTOR"] = old_e


class OverlapTests(unittest.TestCase):
    def test_two_thread_workers_overlap_and_keep_each_body(self):
        from server.job_store import MemoryJobStore
        from server.jobs import SliceJobQueue

        hold = threading.Event()
        started = threading.Event()
        inflight = {"n": 0, "max": 0}
        lock = threading.Lock()

        def runner(prepared):
            with lock:
                inflight["n"] += 1
                inflight["max"] = max(inflight["max"], inflight["n"])
            try:
                started.set()
                self.assertTrue(hold.wait(10))
                return f"; {prepared.filename}\n", {"X-Slice-Seconds": "0.1"}
            finally:
                with lock:
                    inflight["n"] -= 1

        def prepare(stored):
            return _prepared(stored.filename or "x.stl", stored.model_bytes or b"")

        with _Env(VERTEXSLICE_SLICE_WORKERS="2", VERTEXSLICE_SLICE_EXECUTOR="thread"):
            queue = SliceJobQueue(runner, prepare, MemoryJobStore())
        self.assertEqual(queue._max_workers, 2)
        self.assertIsNone(queue._process_pool)
        items = [queue.submit_sync(_prepared(name)) for name in ("left.stl", "right.stl")]
        self.assertTrue(started.wait(5))
        time.sleep(0.05)
        self.assertGreaterEqual(inflight["max"], 2, inflight)
        hold.set()
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and any(not item.done.is_set() for item in items):
            time.sleep(0.02)
        self.assertTrue(all(item.done.is_set() for item in items))
        self.assertEqual({item.text for item in items}, {"; left.stl\n", "; right.stl\n"})
        for item in items:
            self.assertEqual(item.headers["X-Slice-Seconds"], "0.1")
            self.assertIn("X-Queue-Wait-Seconds", item.headers)
            self.assertIn("X-Total-Seconds", item.headers)
        queue.wait_idle(2)

    def test_two_calls_use_distinct_temp_dirs(self):
        from unittest import mock

        from server.app import run_prepared_slice

        dirs: list[str] = []
        lock = threading.Lock()

        def fake(dest, profile, **kwargs):
            with lock:
                dirs.append(str(Path(dest).parent))
            work = Path(kwargs["work_dir"])
            work.mkdir(parents=True, exist_ok=True)
            path = work / "out.gcode"
            path.write_text("; temp\n", encoding="utf-8")
            return path, {"elapsed_s": 0.01, "peak_rss_kb": 1}

        def run(name: str) -> None:
            text, headers = run_prepared_slice(_prepared(name, name.encode()))
            self.assertEqual(text, "; temp\n")
            self.assertEqual(headers["X-Slice-Seconds"], "0.01")

        with mock.patch("server.app.slice_stl", fake):
            threads = [threading.Thread(target=run, args=(name,)) for name in ("left.stl", "right.stl")]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(10)
                self.assertFalse(thread.is_alive())
        self.assertEqual(len(dirs), 2)
        self.assertEqual(len(set(dirs)), 2)
        for path in dirs:
            self.assertFalse(Path(path).exists(), path)


class ProcessErrorTests(unittest.TestCase):
    def test_http_exception_and_native_failure_round_trip(self):
        import pickle

        from fastapi import HTTPException

        from server.chains.apex_core import NativeSliceFailed
        from server.slice_engine import SliceTimeoutError
        from server.slice_process_runner import freeze_slice_error, reraise_slice_process_error

        def across_queue(exc):
            # The slot result queue pickles the frozen error. In-process reraise
            # is not the path that dropped NativeSliceFailed on the pair run.
            frozen = pickle.loads(pickle.dumps(freeze_slice_error(exc)))
            reraise_slice_process_error(frozen)

        http = HTTPException(status_code=422, detail="regions failed", headers={"X-Slice-Seconds": "1.5"})
        with self.assertRaises(HTTPException) as caught:
            across_queue(http)
        self.assertEqual(caught.exception.status_code, 422)
        self.assertEqual(caught.exception.detail, "regions failed")
        self.assertEqual(caught.exception.headers["X-Slice-Seconds"], "1.5")

        native = NativeSliceFailed("belt_start")
        with self.assertRaises(NativeSliceFailed) as native_caught:
            across_queue(native)
        self.assertIn("belt_start", str(native_caught.exception))

        timeout = SliceTimeoutError("Slice exceeded 260s")
        with self.assertRaises(SliceTimeoutError) as timeout_caught:
            across_queue(timeout)
        self.assertIn("260s", str(timeout_caught.exception))

    def test_process_pool_starts_two_children(self):
        from server.job_store import MemoryJobStore
        from server.jobs import SliceJobQueue

        def runner(_prepared):
            return "; unused\n", {"X-Slice-Seconds": "0"}

        def prepare(stored):
            return _prepared(stored.filename or "x.stl", stored.model_bytes or b"")

        with _Env(VERTEXSLICE_SLICE_WORKERS="2", VERTEXSLICE_SLICE_EXECUTOR="process"):
            queue = SliceJobQueue(runner, prepare, MemoryJobStore())
        try:
            queue.start()
            self.assertIsNotNone(queue._process_pool)
            self.assertEqual(len(queue._threads), 2)
        finally:
            if queue._process_pool is not None:
                queue._process_pool.shutdown(wait=True, cancel_futures=True)


if __name__ == "__main__":
    unittest.main()
