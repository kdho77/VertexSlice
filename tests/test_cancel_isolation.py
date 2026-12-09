"""Cancelling one slice SIGKILLs only that child. The other slot keeps its bytes.

Process mode uses one pool per worker. Killing a shared ProcessPoolExecutor
worker marks the whole pool broken, so these tests use the queue's own slots.
VERTEXSLICE_ISOLATION_PROBE makes the child wait and return a fixed body. No
mesh is sliced here. Flags-on G-code identity is tests/proof_combined_flags.py.
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

os.environ.setdefault("VERTEXSLICE_SLICE_WORKERS", "1")
os.environ.setdefault("VERTEXSLICE_SLICE_EXECUTOR", "thread")

PROFILE = "apex-v2-insole-95a"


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


def _state(pid: int) -> str:
    try:
        text = Path(f"/proc/{pid}/status").read_text(encoding="ascii", errors="replace")
    except OSError:
        return "gone"
    for line in text.splitlines():
        if line.startswith("State:"):
            return line.split()[1]
    return "unknown"


def _dead(pid: int) -> bool:
    return _state(pid) in ("gone", "Z", "X")


class KillTreeTests(unittest.TestCase):
    def test_kill_pid_tree_stops_one_process_and_its_child(self):
        from server.jobs import kill_pid_tree

        sibling = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        grandchild_file = None
        parent = None
        try:
            with tempfile.TemporaryDirectory() as tmp:
                grandchild_file = Path(tmp) / "child.pid"
                parent = subprocess.Popen(
                    [
                        sys.executable,
                        "-c",
                        "import subprocess, sys, time; "
                        "from pathlib import Path; "
                        "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)']); "
                        "Path(sys.argv[1]).write_text(str(p.pid)); "
                        "time.sleep(60)",
                        str(grandchild_file),
                    ]
                )
                deadline = time.monotonic() + 5
                grandchild = 0
                while time.monotonic() < deadline and not grandchild_file.exists():
                    time.sleep(0.02)
                self.assertTrue(grandchild_file.exists(), "grandchild pid was not written")
                grandchild = int(grandchild_file.read_text().strip())
                self.assertFalse(_dead(sibling.pid))
                self.assertFalse(_dead(parent.pid))
                self.assertFalse(_dead(grandchild))
                kill_pid_tree(parent.pid)
                deadline = time.monotonic() + 3
                while time.monotonic() < deadline and not (_dead(parent.pid) and _dead(grandchild)):
                    time.sleep(0.02)
                self.assertTrue(_dead(parent.pid), _state(parent.pid))
                self.assertTrue(_dead(grandchild), _state(grandchild))
                self.assertFalse(_dead(sibling.pid), _state(sibling.pid))
                self.assertIsNone(sibling.poll())
        finally:
            for proc in (parent, sibling):
                if proc is not None and proc.poll() is None:
                    proc.kill()
                    proc.wait(timeout=2)


class ProcessCancelTests(unittest.TestCase):
    def test_cancel_one_slot_leaves_the_other_bytes(self):
        from server.job_store import MemoryJobStore
        from server.jobs import RequestCancelled, SliceJobQueue

        keys = {
            "VERTEXSLICE_SLICE_WORKERS": "2",
            "VERTEXSLICE_SLICE_EXECUTOR": "process",
            "VERTEXSLICE_ISOLATION_PROBE": "1",
        }
        old = {key: os.environ.get(key) for key in keys}
        old["VERTEXSLICE_ISOLATION_PID_DIR"] = os.environ.get("VERTEXSLICE_ISOLATION_PID_DIR")
        old["VERTEXSLICE_ISOLATION_RELEASE"] = os.environ.get("VERTEXSLICE_ISOLATION_RELEASE")
        queue = None
        try:
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                pid_dir = root / "pids"
                pid_dir.mkdir()
                release = root / "release"
                os.environ.update(keys)
                os.environ["VERTEXSLICE_ISOLATION_PID_DIR"] = str(pid_dir)
                os.environ["VERTEXSLICE_ISOLATION_RELEASE"] = str(release)
                queue = SliceJobQueue(lambda _prepared: ("", {}), lambda stored: stored, MemoryJobStore())

                release.write_text("go", encoding="ascii")
                solo = queue.submit_sync(_prepared("right.stl", b"solo-right"))
                self.assertTrue(solo.done.wait(60), "solo probe did not finish")
                self.assertIsNone(solo.error)
                self.assertEqual(solo.text, "; probe right.stl\n")
                solo_sha_body = solo.text
                release.unlink()
                for path in pid_dir.glob("*.pid"):
                    path.unlink()

                left = queue.submit_sync(_prepared("left.stl", b"pair-left"))
                right = queue.submit_sync(_prepared("right.stl", b"pair-right"))
                deadline = time.monotonic() + 30
                while time.monotonic() < deadline:
                    if left.child_pid and right.child_pid and (pid_dir / "left.stl.pid").exists() and (
                        pid_dir / "right.stl.pid"
                    ).exists():
                        break
                    time.sleep(0.02)
                self.assertTrue(left.child_pid and right.child_pid, "both slice children did not start")
                left_pid = int((pid_dir / "left.stl.pid").read_text().strip())
                right_pid = int((pid_dir / "right.stl.pid").read_text().strip())
                self.assertEqual(left.child_pid, left_pid)
                self.assertEqual(right.child_pid, right_pid)
                self.assertNotEqual(left_pid, right_pid)
                self.assertFalse(_dead(left_pid))
                self.assertFalse(_dead(right_pid))

                queue.cancel(left)
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline and not _dead(left_pid):
                    time.sleep(0.02)
                self.assertTrue(_dead(left_pid), f"cancelled child still {_state(left_pid)}")
                self.assertFalse(_dead(right_pid), f"sibling child died ({_state(right_pid)})")
                self.assertFalse(right.done.is_set(), "sibling finished before it was released")

                release.write_text("go", encoding="ascii")
                self.assertTrue(left.done.wait(10), "cancelled slice did not settle")
                self.assertTrue(right.done.wait(10), "sibling slice did not finish")
                self.assertIsInstance(left.error, RequestCancelled)
                self.assertIsNone(left.text)
                self.assertIsNone(right.error)
                self.assertEqual(right.text, solo_sha_body)
                self.assertFalse(_dead(right_pid), f"sibling died after release ({_state(right_pid)})")
        finally:
            if queue is not None and queue._process_pool is not None:
                release_path = os.environ.get("VERTEXSLICE_ISOLATION_RELEASE")
                if release_path:
                    try:
                        Path(release_path).write_text("go", encoding="ascii")
                    except OSError:
                        pass
                queue._process_pool.shutdown(wait=False, cancel_futures=True)
            for key, value in old.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value


if __name__ == "__main__":
    unittest.main()
