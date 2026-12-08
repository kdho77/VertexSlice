"""Run one prepared slice in a spawned child (native ApexCore holds the GIL).

Each slot is its own process. Cancelling or timing out a slice SIGKILLs that
slot's process and its children, then starts a replacement for that slot only.
"""

from __future__ import annotations

import importlib
import os
import queue
import signal
import tempfile
import threading
import time
import uuid
from pathlib import Path

from server.jobs import PreparedSlice, RequestCancelled, descendant_pids


class SliceProcessError(Exception):
    """Pickle-safe copy of a slice failure, rebuilt into the original type in the parent.

    The result queue pickles this with Exception.args. Those args are the
    constructor fields, so the parent receives the same object the child sent.
    """

    def __init__(
        self,
        module: str,
        qualname: str,
        exc_args: tuple,
        status_code: int | None,
        detail: object,
        headers: dict[str, str] | None,
    ):
        super().__init__(module, qualname, tuple(exc_args), status_code, detail, headers)
        self.module = module
        self.qualname = qualname
        self.exc_args = tuple(exc_args)
        self.status_code = status_code
        self.detail = detail
        self.headers = headers

    def __str__(self) -> str:
        if isinstance(self.detail, str) and self.detail:
            return self.detail
        if self.exc_args:
            return str(self.exc_args[0])
        return self.qualname


def pool_initializer() -> None:
    """Mark this process as a slice child before server.app builds its own queue."""
    os.environ["VERTEXSLICE_SLICE_CHILD"] = "1"
    from server.app import run_prepared_slice

    run_prepared_slice  # imported so the first slice does not pay for it


def prepared_to_blob(prepared: PreparedSlice) -> dict:
    return {
        "model_bytes": prepared.model_bytes,
        "suffix": prepared.suffix,
        "filename": prepared.filename,
        "profile_id": prepared.profile_id,
        "material_id": prepared.material_id,
        "overrides": dict(prepared.overrides),
        "belt_insole_place": prepared.belt_insole_place,
        "timeout_s": prepared.timeout_s,
    }


def freeze_slice_error(exc: BaseException) -> SliceProcessError:
    headers = getattr(exc, "headers", None)
    if headers is not None:
        headers = {str(key): str(value) for key, value in dict(headers).items()}
    detail = getattr(exc, "detail", None)
    if detail is not None and not isinstance(detail, (str, int, float)):
        detail = str(detail)
    args = tuple(arg if isinstance(arg, (str, int, float)) else str(arg) for arg in exc.args)
    status = getattr(exc, "status_code", None)
    return SliceProcessError(type(exc).__module__, type(exc).__qualname__, args, status, detail, headers)


def reraise_slice_process_error(exc: SliceProcessError) -> None:
    cls = getattr(importlib.import_module(exc.module), exc.qualname)
    if exc.status_code is not None:
        try:
            raise cls(status_code=exc.status_code, detail=exc.detail, headers=exc.headers) from None
        except TypeError:
            pass
    raise cls(*exc.exc_args) from None


def _fake_slice(filename: str) -> tuple[str, dict[str, str]] | None:
    """Test-only stand-in. Ignored unless VERTEXSLICE_SLICE_ALLOW_FAKE=1."""
    if os.environ.get("VERTEXSLICE_SLICE_ALLOW_FAKE") != "1":
        return None
    name = filename or ""
    if not name.startswith("fake:"):
        return None
    spec = name[len("fake:") :]
    delay = 0.0
    body = "FAKE-GCODE\n"
    if spec == "ok":
        body = "OK-GCODE\n"
    elif spec.startswith("sleep:"):
        delay = float(spec.split(":", 1)[1])
    elif spec.startswith("fail:"):
        from server.chains.apex_core import NativeSliceFailed

        raise NativeSliceFailed(spec.split(":", 1)[1] or "native slice failed")
    else:
        return None
    tmp = tempfile.mkdtemp(prefix="vertexslice_upload_")
    stamp = Path(tempfile.gettempdir()) / f"vertexslice_slot_{os.getpid()}"
    stamp.write_text(os.path.basename(tmp), encoding="ascii")
    try:
        if delay > 0:
            time.sleep(delay)
        return body, {
            "X-Slice-Seconds": f"{delay:.3f}",
            "X-Prep-Seconds": "0.000",
            "X-Region-Verify-Seconds": "0.000",
            "X-Slice-Worker-Pid": str(os.getpid()),
            "X-Slice-Temp": os.path.basename(tmp),
        }
    finally:
        import shutil

        shutil.rmtree(tmp, ignore_errors=True)


def run_prepared_blob(blob: dict) -> tuple[str, dict[str, str]]:
    faked = _fake_slice(str(blob.get("filename") or ""))
    if faked is not None:
        return faked
    from server.app import run_prepared_slice
    from server.profile_registry import get_profile

    profile = get_profile(blob["profile_id"], material=blob["material_id"])
    if profile is None:
        raise RuntimeError(f"Unknown profile_id: {blob['profile_id']}")
    prepared = PreparedSlice(
        model_bytes=blob["model_bytes"],
        suffix=blob["suffix"],
        filename=blob["filename"],
        profile_id=blob["profile_id"],
        material_id=blob["material_id"],
        profile=profile,
        overrides=dict(blob["overrides"]),
        belt_insole_place=blob["belt_insole_place"],
        timeout_s=blob["timeout_s"],
    )
    try:
        return run_prepared_slice(prepared)
    except SliceProcessError:
        raise
    except Exception as exc:
        raise freeze_slice_error(exc) from None


def slot_main(tasks, results) -> None:
    """One long-lived slice process. A sentinel of None exits the loop."""
    os.environ["VERTEXSLICE_SLICE_CHILD"] = "1"
    while True:
        message = tasks.get()
        if message is None:
            return
        token, blob = message
        try:
            value = run_prepared_blob(blob)
            results.put((token, None, value))
        except Exception as exc:
            results.put((token, exc, None))


def _kill_tree(pid: int) -> None:
    """SIGKILL pid and every process under it. The sibling slot is not under it."""
    if pid <= 1:
        return
    for child in descendant_pids(pid):
        if child <= 1:
            continue
        try:
            os.kill(child, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
    try:
        os.kill(pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


class SliceProcessSlots:
    """N spawned slice processes. Killing one does not touch the others."""

    def __init__(self, count: int):
        import multiprocessing

        self._ctx = multiprocessing.get_context("spawn")
        self._lock = threading.Lock()
        self._cv = threading.Condition(self._lock)
        self.slots = [self._make(index) for index in range(count)]
        self._free = list(self.slots)

    def _make(self, index: int) -> dict:
        tasks = self._ctx.Queue()
        results = self._ctx.Queue()
        proc = self._ctx.Process(
            target=slot_main,
            args=(tasks, results),
            name=f"slice-slot-{index}",
            daemon=True,
        )
        proc.start()
        return {"index": index, "tasks": tasks, "results": results, "proc": proc, "gen": 0}

    def pids(self) -> list[int]:
        with self._lock:
            return [int(slot["proc"].pid) for slot in self.slots if slot["proc"].pid]

    def shutdown(self, wait: bool = True, cancel_futures: bool = False) -> None:
        del wait, cancel_futures
        with self._lock:
            slots = list(self.slots)
        for slot in slots:
            self._stop(slot)

    def _stop(self, slot: dict) -> None:
        proc = slot.get("proc")
        if proc is None:
            return
        if proc.is_alive() and proc.pid:
            _kill_tree(int(proc.pid))
        proc.join(timeout=2)

    def kill_slot(self, slot: dict) -> None:
        """Replace this slot's process. Other slots keep their pids."""
        with self._lock:
            self._replace_locked(slot)

    def _replace_locked(self, slot: dict) -> None:
        proc = slot["proc"]
        slot["gen"] += 1
        if proc is not None and proc.pid and proc.is_alive():
            _kill_tree(int(proc.pid))
            proc.join(timeout=2)
        slot["tasks"] = self._ctx.Queue()
        slot["results"] = self._ctx.Queue()
        new_proc = self._ctx.Process(
            target=slot_main,
            args=(slot["tasks"], slot["results"]),
            name=f"slice-slot-{slot['index']}",
            daemon=True,
        )
        new_proc.start()
        slot["proc"] = new_proc

    def _acquire(self) -> dict:
        with self._cv:
            while not self._free:
                self._cv.wait()
            return self._free.pop()

    def _release(self, slot: dict) -> None:
        with self._cv:
            self._free.append(slot)
            self._cv.notify()

    def run(self, blob: dict, cancel, timeout_s: int, assign) -> tuple[str, dict[str, str]]:
        """Run blob on one free slot. assign(slot, pid) fires once the process is known."""
        from server.slice_engine import SliceTimeoutError

        slot = self._acquire()
        try:
            if cancel.is_set():
                raise RequestCancelled()
            with self._lock:
                gen = slot["gen"]
                proc = slot["proc"]
                tasks = slot["tasks"]
                results = slot["results"]
                pid = int(proc.pid)
            assign(slot, pid)
            if cancel.is_set():
                self._kill_if(slot, gen, proc)
                raise RequestCancelled()
            token = uuid.uuid4().hex
            tasks.put((token, blob))
            deadline = time.monotonic() + max(1, int(timeout_s))
            while True:
                if cancel.is_set():
                    self._kill_if(slot, gen, proc)
                    raise RequestCancelled()
                if time.monotonic() >= deadline:
                    self._kill_if(slot, gen, proc)
                    raise SliceTimeoutError(
                        f"Slice exceeded {int(timeout_s)}s and was stopped on worker pid {pid}."
                    )
                try:
                    got_token, err, value = results.get(timeout=0.05)
                except (queue.Empty, EOFError, ValueError):
                    if cancel.is_set():
                        self._kill_if(slot, gen, proc)
                        raise RequestCancelled()
                    if not proc.is_alive():
                        self._kill_if(slot, gen, proc)
                        raise RuntimeError(f"slice worker pid {pid} exited before producing G-code")
                    continue
                if got_token != token:
                    continue
                if cancel.is_set():
                    self._kill_if(slot, gen, proc)
                    raise RequestCancelled()
                if err is not None:
                    raise err
                return value
        finally:
            self._release(slot)

    def _kill_if(self, slot: dict, gen: int, proc) -> None:
        with self._lock:
            if slot["gen"] != gen or slot["proc"] is not proc:
                return
            self._replace_locked(slot)
