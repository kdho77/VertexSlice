"""Process slots are independent. Fake slices only; no patient geometry.

VERTEXSLICE_SLICE_ALLOW_FAKE is set only in this process. A filename that does
not start with fake: still runs the real slicer.
"""
from __future__ import annotations

import os
import tempfile
import time
import unittest
from pathlib import Path

os.environ.setdefault("VERTEXSLICE_SLICE_WORKERS", "1")
os.environ.setdefault("VERTEXSLICE_SLICE_EXECUTOR", "thread")

PROFILE = "apex-v2-insole-95a"


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def _prepared(name: str, timeout_s: int):
    from server.jobs import PreparedSlice

    return PreparedSlice(
        model_bytes=b"solid x\nendsolid x\n",
        suffix=".stl",
        filename=name,
        profile_id=PROFILE,
        material_id="apex_core",
        profile=object(),
        overrides={"sparse_infill_density": "26%", "print_direction": "toe_first"},
        belt_insole_place=True,
        timeout_s=timeout_s,
    )


def _wait_pids(items, timeout: float = 15.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if all(item.worker_pid for item in items):
            return
        time.sleep(0.02)
    missing = [item.filename if item.prepared is None else item.prepared.filename for item in items if not item.worker_pid]
    raise AssertionError(f"pids not assigned: {missing}")


class SlotIsolationTest(unittest.TestCase):
    def _queue(self):
        from server.job_store import MemoryJobStore
        from server.jobs import SliceJobQueue

        os.environ["VERTEXSLICE_SLICE_WORKERS"] = "2"
        os.environ["VERTEXSLICE_SLICE_EXECUTOR"] = "process"
        os.environ["VERTEXSLICE_SLICE_ALLOW_FAKE"] = "1"

        def runner(_prepared):
            raise AssertionError("process mode must not run the slice in the parent")

        def prepare(stored):
            return _prepared(stored.filename or "x.stl", 30)

        queue = SliceJobQueue(runner, prepare, MemoryJobStore())
        queue.start()
        return queue

    def tearDown(self) -> None:
        queue = getattr(self, "_open", None)
        if queue is not None and queue._process_pool is not None:
            queue._process_pool.shutdown(wait=True)
        os.environ.pop("VERTEXSLICE_SLICE_ALLOW_FAKE", None)
        os.environ["VERTEXSLICE_SLICE_WORKERS"] = "1"
        os.environ["VERTEXSLICE_SLICE_EXECUTOR"] = "thread"

    def test_cancel_kills_only_that_slot(self):
        queue = self._queue()
        self._open = queue
        left = queue.submit_sync(_prepared("fake:sleep:8", 30))
        right = queue.submit_sync(_prepared("fake:sleep:8", 30))
        _wait_pids((left, right))
        self.assertNotEqual(left.worker_pid, right.worker_pid)
        self.assertEqual(len(set(queue._process_pool.pids())), 2)
        left_pid, right_pid = left.worker_pid, right.worker_pid
        left_stamp = Path(tempfile.gettempdir()) / f"vertexslice_slot_{left_pid}"
        right_stamp = Path(tempfile.gettempdir()) / f"vertexslice_slot_{right_pid}"
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline and not (left_stamp.is_file() and right_stamp.is_file()):
            time.sleep(0.02)
        self.assertTrue(left_stamp.is_file())
        self.assertTrue(right_stamp.is_file())
        self.assertTrue(_alive(left_pid))
        self.assertTrue(_alive(right_pid))
        queue.cancel(left)
        self.assertFalse(_alive(left_pid))
        self.assertTrue(_alive(right_pid))
        self.assertTrue(right.done.wait(12))
        self.assertIsNone(right.error)
        self.assertEqual(right.text, "FAKE-GCODE\n")
        self.assertTrue(left.done.wait(3))
        from server.jobs import RequestCancelled

        self.assertIsInstance(left.error, RequestCancelled)
        temps = [right.headers.get("X-Slice-Temp"), left.headers.get("X-Slice-Temp") if left.headers else None]
        self.assertNotEqual(left_stamp.read_text(encoding="ascii"), right_stamp.read_text(encoding="ascii"))
        self.assertTrue(str(temps[0]).startswith("vertexslice_upload_"))

    def test_timeout_does_not_stop_the_other_slot(self):
        queue = self._queue()
        self._open = queue
        slow = queue.submit_sync(_prepared("fake:sleep:30", 1))
        fast = queue.submit_sync(_prepared("fake:ok", 30))
        _wait_pids((slow, fast))
        self.assertNotEqual(slow.worker_pid, fast.worker_pid)
        slow_pid, fast_pid = slow.worker_pid, fast.worker_pid
        self.assertTrue(fast.done.wait(10))
        self.assertIsNone(fast.error)
        self.assertEqual(fast.text, "OK-GCODE\n")
        self.assertTrue(_alive(fast_pid))
        self.assertTrue(slow.done.wait(5))
        from server.slice_engine import SliceTimeoutError

        self.assertIsInstance(slow.error, SliceTimeoutError)
        self.assertFalse(_alive(slow_pid))
        self.assertNotEqual(fast.headers["X-Slice-Temp"], "")
        self.assertNotEqual(fast.headers["X-Slice-Worker-Pid"], str(slow_pid))

    def test_child_error_does_not_stop_the_other_slot(self):
        queue = self._queue()
        self._open = queue
        bad = queue.submit_sync(_prepared("fake:fail:travel_inside", 30))
        good = queue.submit_sync(_prepared("fake:ok", 30))
        _wait_pids((bad, good))
        self.assertNotEqual(bad.worker_pid, good.worker_pid)
        bad_pid, good_pid = bad.worker_pid, good.worker_pid
        self.assertTrue(good.done.wait(15))
        self.assertIsNone(good.error)
        self.assertEqual(good.text, "OK-GCODE\n")
        self.assertTrue(_alive(good_pid))
        self.assertTrue(bad.done.wait(15))
        from server.chains.apex_core import NativeSliceFailed

        self.assertIsInstance(bad.error, NativeSliceFailed)
        self.assertIn("travel_inside", str(bad.error))
        self.assertTrue(_alive(bad_pid))
        self.assertTrue(_alive(good_pid))


if __name__ == "__main__":
    unittest.main()
