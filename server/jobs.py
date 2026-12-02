"""Slice workers for /v1/slice and /v1/slice/jobs.

Sync /v1/slice keeps one in-process slice at a time. Job rows live in a
JobStore. Several worker threads, or several worker processes, call claim.
claim is atomic, so each job is sliced once. A job runs in its own process and
temp directory unless VERTEXSLICE_JOB_INPROCESS=1 (the unit tests). A worker that
dies is detected from its heartbeat and boot id; the job is queued again once,
then failed with a clear error. Disconnecting a sync client cancels that
slice's subprocess tree (Linux /proc) and frees this process's sync slot.
"""
from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from fastapi import HTTPException

from server.job_store import (
    DEFAULT_RETENTION_S,
    JobStore,
    JobView,
    MemoryJobStore,
    StoredJob,
    boot_id,
    heartbeat_s,
    job_exec_timeout_s,
    job_memory_mb,
    job_store_from_env,
    slice_workers_from_env,
)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)

__all__ = [
    "DEFAULT_RETENTION_S",
    "JobView",
    "PreparedSlice",
    "RequestCancelled",
    "SliceJobQueue",
    "descendant_pids",
    "error_text",
    "job_store_from_env",
    "kill_new_descendants",
]

_POLL_S = 0.25


class RequestCancelled(Exception):
    """The sync caller went away before this slice produced G-code."""


@dataclass
class PreparedSlice:
    model_bytes: bytes
    suffix: str
    filename: str | None
    profile_id: str
    material_id: str
    profile: object
    overrides: dict
    belt_insole_place: bool
    timeout_s: int


@dataclass(eq=False)
class WorkItem:
    prepared: PreparedSlice | None
    stored: StoredJob | None = None
    arrived_at: datetime | None = None
    cancel: threading.Event = None  # type: ignore[assignment]
    done: threading.Event = None  # type: ignore[assignment]
    text: str | None = None
    headers: dict[str, str] | None = None
    error: BaseException | None = None
    killer_started: bool = False
    stored_done: bool = False

    def __post_init__(self) -> None:
        if self.cancel is None:
            self.cancel = threading.Event()
        if self.done is None:
            self.done = threading.Event()
        if self.arrived_at is None:
            self.arrived_at = _utcnow()


def error_text(exc: BaseException) -> str:
    if isinstance(exc, HTTPException):
        detail = exc.detail
        if isinstance(detail, str):
            return detail
        return str(detail)
    return str(exc)


def _ppid(pid: int) -> int | None:
    try:
        with open(f"/proc/{pid}/status", "r", encoding="ascii", errors="replace") as handle:
            for line in handle:
                if line.startswith("PPid:"):
                    return int(line.split()[1])
    except (OSError, IndexError, ValueError):
        return None
    return None


def descendant_pids(root: int) -> list[int]:
    """Post-order process tree under root. Empty when /proc is unavailable."""
    if not os.path.isdir("/proc"):
        return []
    children: dict[int, list[int]] = {}
    for name in os.listdir("/proc"):
        if not name.isdigit():
            continue
        pid = int(name)
        parent = _ppid(pid)
        if parent is None:
            continue
        children.setdefault(parent, []).append(pid)
    ordered: list[int] = []

    def walk(pid: int) -> None:
        for child in children.get(pid, []):
            walk(child)
            ordered.append(child)

    walk(root)
    return ordered


def kill_new_descendants(root: int, before: set[int], protect: set[int] | None = None) -> None:
    """SIGKILL processes that appeared under root after `before` was taken.

    Children are signalled before their parents. The slice function and the
    worker thread are not processes in this set, so a successful slice that
    is not cancelled is left alone. `protect` is the set of job subprocesses
    that belong to other workers in this process; they and their children stay.
    """
    me = os.getpid()
    skip = set(protect or ())
    if skip:
        expanded = set(skip)
        for pid in list(skip):
            expanded.update(descendant_pids(pid))
        skip = expanded
    fresh = [
        pid
        for pid in descendant_pids(root)
        if pid not in before and pid not in skip and pid != me and pid > 1
    ]
    for pid in fresh:
        try:
            os.kill(pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass


def kill_recorded_child(pid: int | None) -> None:
    """Stop a slice subprocess recorded on a job, without signalling our own group."""
    if pid is None or pid <= 1 or pid == os.getpid():
        return
    try:
        group = os.getpgid(pid)
    except OSError:
        return
    if group == os.getpgrp():
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass
        return
    try:
        os.killpg(group, signal.SIGKILL)
    except OSError:
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass


def _rss_kb(pid: int) -> int:
    try:
        with open(f"/proc/{pid}/status", "r", encoding="ascii", errors="replace") as handle:
            for line in handle:
                if line.startswith("VmRSS:"):
                    return int(line.split()[1])
    except (OSError, IndexError, ValueError):
        return 0
    return 0


def tree_rss_kb(pid: int) -> int:
    total = _rss_kb(pid)
    for child in descendant_pids(pid):
        total += _rss_kb(child)
    return total


def cpuset_for(slot: int, workers: int) -> str:
    count = os.cpu_count() or 1
    per = max(1, count // max(workers, 1))
    start = (slot * per) % count
    return ",".join(str((start + offset) % count) for offset in range(per))


def sweep_job_dirs(max_age_s: float) -> None:
    root = Path(tempfile.gettempdir()) / "vertexslice-jobs"
    if not root.is_dir():
        return
    now = time.time()
    for child in root.iterdir():
        try:
            if now - child.stat().st_mtime > max_age_s:
                shutil.rmtree(child, ignore_errors=True)
        except OSError:
            pass


def stored_from_prepared(prepared: PreparedSlice, job_id: str) -> StoredJob:
    return StoredJob(
        job_id=job_id,
        queued_at=_utcnow(),
        profile_id=prepared.profile_id,
        material_id=prepared.material_id,
        suffix=prepared.suffix,
        filename=prepared.filename,
        overrides=dict(prepared.overrides),
        belt_insole_place=prepared.belt_insole_place,
        timeout_s=prepared.timeout_s,
        model_bytes=prepared.model_bytes,
    )


class _WorkerThread(threading.Thread):
    def __init__(self, slot: int, target: Callable[..., None], args: tuple) -> None:
        super().__init__(target=target, name=f"slice-worker-{slot}", args=args, daemon=True)
        self.slot = slot


class SliceJobQueue:
    def __init__(
        self,
        runner: Callable[[PreparedSlice], tuple[str, dict[str, str]]],
        prepare: Callable[[StoredJob], PreparedSlice],
        store: JobStore | None = None,
        *,
        workers: int | None = None,
        claim_jobs: bool | None = None,
        serve_sync: bool | None = None,
        isolate: bool = False,
    ):
        self._runner = runner
        self._prepare = prepare
        self._store = store if store is not None else MemoryJobStore()
        self._sync: list[WorkItem] = []
        self._currents: dict[int, WorkItem] = {}
        self._current_pids: dict[int, set[int]] = {}
        self._protected_pids: set[int] = set()
        self._cv = threading.Condition()
        self._threads: list[_WorkerThread] = []
        self._started = False
        self._worker_count = workers if workers is not None else slice_workers_from_env()
        if claim_jobs is None:
            claim_jobs = os.environ.get("VERTEXSLICE_CLAIM_JOBS", "1") != "0"
        if serve_sync is None:
            serve_sync = os.environ.get("VERTEXSLICE_SERVE_SYNC", "1") != "0"
        self._claim_jobs = claim_jobs
        self._serve_sync = serve_sync
        self._isolate = isolate

    @property
    def store(self) -> JobStore:
        return self._store

    @property
    def retention_s(self) -> int:
        return self._store.retention_s

    @retention_s.setter
    def retention_s(self, value: int) -> None:
        self._store.retention_s = value

    def set_worker_count(self, count: int) -> None:
        with self._cv:
            self._worker_count = max(1, int(count))
            self._cv.notify_all()

    def alive_workers(self) -> int:
        return sum(1 for thread in self._threads if thread.is_alive())

    def start(self) -> None:
        with self._cv:
            first = not self._started
            if first:
                self._store.add_waiter(self._cv)
                self._started = True
            ids = [self._worker_id(slot) for slot in range(self._desired_threads())] if first else []
        if first:
            for worker_id in ids:
                self._store.register_worker(worker_id)
            if self._claim_jobs:
                self._apply_recovery(self._store.recover_abandoned(startup=True))
            sweep_job_dirs(job_exec_timeout_s() + 60)
        with self._cv:
            self._spawn_locked()

    def submit_sync(self, prepared: PreparedSlice) -> WorkItem:
        """Queue a slice whose HTTP response stays on this process."""
        self.start()
        item = WorkItem(prepared=prepared, stored=None, arrived_at=_utcnow())
        with self._cv:
            self._sync.append(item)
            self._cv.notify()
        self._store.wake()
        return item

    def enqueue(
        self,
        prepared: PreparedSlice,
        job_id: str,
        *,
        idempotency_key: str | None = None,
        request_hash: str | None = None,
    ) -> tuple[str, int, bool]:
        """Accept a job. Returns (job_id, position, created).

        The same idempotency key returns the existing job and created=False.
        Position is 1-based and counts this job, every unfinished job ahead of
        it, and a sync slice already running on this process.
        """
        self.start()
        job = stored_from_prepared(prepared, job_id)
        job.idempotency_key = idempotency_key
        job.request_hash = request_hash
        with self._cv:
            local_extra = self._local_extra_locked()
        accepted_id, position, created = self._store.accept(job, local_extra=local_extra)
        with self._cv:
            self._cv.notify()
        return accepted_id, position, created

    def cancel(self, item: WorkItem) -> None:
        """Drop a queued sync slice, or kill the subprocess tree if it is running."""
        item.cancel.set()
        with self._cv:
            if item in self._sync:
                self._sync.remove(item)
                if item.error is None:
                    item.error = RequestCancelled()
                item.done.set()
                self._cv.notify_all()
                return
            slot = next((key for key, current in self._currents.items() if current is item), None)
            if slot is None or item.killer_started:
                return
            item.killer_started = True
            before = set(self._current_pids.get(slot) or ())
        self._arm_killer(item, before)

    def get(self, job_id: str) -> JobView | None:
        with self._cv:
            local_extra = self._local_extra_locked()
        return self._store.get(job_id, local_extra=local_extra)

    def result(self, job_id: str) -> JobView | None:
        with self._cv:
            local_extra = self._local_extra_locked()
        return self._store.result(job_id, local_extra=local_extra)

    def known_ids(self) -> list[str]:
        return self._store.ids()

    def wait_idle(self, timeout: float) -> bool:
        deadline = time.monotonic() + timeout
        with self._cv:
            while self._busy_locked() and time.monotonic() < deadline:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                self._cv.wait(timeout=remaining)
            return not self._busy_locked()

    def reset_for_tests(self) -> None:
        with self._cv:
            queued = list(self._sync)
            self._sync.clear()
            currents = list(self._currents.values())
        self._store.reset()
        for item in queued:
            item.cancel.set()
            if item.error is None:
                item.error = RequestCancelled()
            item.done.set()
        for current in currents:
            if not current.done.is_set():
                self.cancel(current)
                current.done.wait(timeout=5)
        self.wait_idle(2)

    def _worker_id(self, slot: int) -> str:
        return f"{boot_id()}:{os.getpid()}:{slot}"

    def _desired_threads(self) -> int:
        if self._claim_jobs:
            return max(1, int(self._worker_count))
        if self._serve_sync:
            return 1
        return 0

    def _spawn_locked(self) -> None:
        desired = self._desired_threads()
        alive = {thread.slot for thread in self._threads if thread.is_alive()}
        for slot in range(desired):
            if slot in alive:
                continue
            worker_id = self._worker_id(slot)
            thread = _WorkerThread(slot, self._loop, (slot, worker_id))
            thread.start()
            self._threads.append(thread)

    def _apply_recovery(self, actions: list[tuple[str, str, int | None]]) -> None:
        for _job_id, _action, pid in actions:
            kill_recorded_child(pid)

    def _local_extra_locked(self) -> int:
        """A sync slice on this process is not a row in the store, so count it here."""
        return sum(1 for item in self._currents.values() if item.stored is None)

    def _busy_locked(self) -> bool:
        if self._currents or self._sync:
            return True
        return self._store.has_pending()

    def _arm_killer(self, item: WorkItem, before: set[int]) -> None:
        def _run() -> None:
            while not item.done.is_set():
                with self._cv:
                    protect = set(self._protected_pids)
                kill_new_descendants(os.getpid(), before, protect)
                item.done.wait(0.05)
            with self._cv:
                protect = set(self._protected_pids)
            kill_new_descendants(os.getpid(), before, protect)

        threading.Thread(target=_run, name="slice-cancel", daemon=True).start()

    def _loop(self, slot: int, worker_id: str) -> None:
        self._store.register_worker(worker_id)
        next_recover = time.monotonic() + heartbeat_s()
        try:
            while True:
                with self._cv:
                    if slot >= self._desired_threads():
                        self._cv.notify_all()
                        return
                try:
                    if self._claim_jobs and time.monotonic() >= next_recover:
                        self._store.register_worker(worker_id)
                        self._apply_recovery(self._store.recover_abandoned(startup=False))
                        next_recover = time.monotonic() + heartbeat_s()
                    item = self._take(slot, worker_id)
                    if item is None:
                        return
                    self._execute(item, slot, worker_id)
                except Exception:
                    with self._cv:
                        self._currents.pop(slot, None)
                        self._current_pids.pop(slot, None)
                        self._cv.notify_all()
        finally:
            self._store.retire_worker(worker_id)

    def _take(self, slot: int, worker_id: str) -> WorkItem | None:
        while True:
            with self._cv:
                if slot >= self._desired_threads():
                    return None
            if self._serve_sync:
                sync = self._claim_sync_if_due(slot)
                if sync is not None:
                    return sync
            if self._claim_jobs:
                claimed = self._store.claim(worker_id)
                if claimed is not None:
                    return self._adopt(claimed, slot)
            with self._cv:
                if self._serve_sync and self._sync:
                    continue
                self._cv.wait(timeout=_POLL_S)

    def _claim_sync_if_due(self, slot: int) -> WorkItem | None:
        with self._cv:
            if not self._sync:
                return None
            if any(item.stored is None for item in self._currents.values()):
                return None
            item = self._sync[0]
        # One worker preserves the shared FIFO with jobs. More than one worker,
        # or an API process that does not claim jobs, must not park /v1/slice
        # behind a queue it will not drain.
        if self._claim_jobs and self._worker_count == 1:
            oldest = self._store.oldest_queued_at()
            if oldest is not None and item.arrived_at is not None and oldest < item.arrived_at:
                return None
        with self._cv:
            if not self._sync or self._sync[0] is not item:
                return None
            if any(current.stored is None for current in self._currents.values()):
                return None
            self._sync.pop(0)
            if item.cancel.is_set():
                if item.error is None:
                    item.error = RequestCancelled()
                item.done.set()
                self._cv.notify_all()
                return None
            self._currents[slot] = item
            self._current_pids[slot] = set(descendant_pids(os.getpid()))
            return item

    def _adopt(self, stored: StoredJob, slot: int) -> WorkItem:
        item = WorkItem(prepared=None, stored=stored, arrived_at=stored.queued_at)
        with self._cv:
            self._currents[slot] = item
            self._current_pids[slot] = set(descendant_pids(os.getpid()))
        return item

    def _execute(self, item: WorkItem, slot: int, worker_id: str) -> None:
        stop_beat = threading.Event()

        def _beat() -> None:
            while not stop_beat.wait(heartbeat_s()):
                stored = item.stored
                if stored is None or not stored.claim_token:
                    continue
                if not self._store.heartbeat(stored.job_id, stored.claim_token, worker_id):
                    item.cancel.set()
                    return

        if item.stored is not None:
            threading.Thread(target=_beat, name="slice-heartbeat", daemon=True).start()
        try:
            if item.cancel.is_set() and item.stored is None:
                item.error = RequestCancelled()
                return
            prepared = item.prepared
            if prepared is None:
                if item.stored is None:
                    item.error = RequestCancelled()
                    return
                prepared = self._prepare(item.stored)
            if self._should_isolate(item):
                text, headers = self._run_isolated(prepared, item, slot, worker_id)
            else:
                text, headers = self._runner(prepared)
            if item.cancel.is_set() and item.stored is None:
                item.error = item.error or RequestCancelled()
                return
            item.text = text
            item.headers = headers
        except Exception as exc:
            item.error = exc
        finally:
            stop_beat.set()
            item.prepared = None
            if item.error is None and item.text is None and not item.cancel.is_set():
                item.error = RuntimeError("slice produced no gcode")
            self._finish_stored(item)
            with self._cv:
                if self._currents.get(slot) is item:
                    self._currents.pop(slot, None)
                    self._current_pids.pop(slot, None)
                self._cv.notify_all()
            item.done.set()

    def _should_isolate(self, item: WorkItem) -> bool:
        if not self._isolate or item.stored is None:
            return False
        return os.environ.get("VERTEXSLICE_JOB_INPROCESS") != "1"

    def _run_isolated(
        self,
        prepared: PreparedSlice,
        item: WorkItem,
        slot: int,
        worker_id: str,
    ) -> tuple[str, dict[str, str]]:
        root = Path(tempfile.gettempdir()) / "vertexslice-jobs"
        root.mkdir(parents=True, exist_ok=True)
        job_dir = Path(tempfile.mkdtemp(prefix="job-", dir=root))
        stored = item.stored
        assert stored is not None
        try:
            (job_dir / "model.bin").write_bytes(prepared.model_bytes)
            meta = {
                "profile_id": prepared.profile_id,
                "material_id": prepared.material_id,
                "suffix": prepared.suffix,
                "filename": prepared.filename,
                "overrides": prepared.overrides,
                "belt_insole_place": prepared.belt_insole_place,
                "timeout_s": int(prepared.timeout_s),
            }
            (job_dir / "request.json").write_text(json.dumps(meta), encoding="utf-8")
            env = os.environ.copy()
            env["VERTEXSLICE_JOB_INPROCESS"] = "1"
            env["VERTEXSLICE_JOB_CPUSET"] = cpuset_for(slot, max(1, self._worker_count))
            cpus = max(1, len(env["VERTEXSLICE_JOB_CPUSET"].split(",")))
            env["VERTEXSLICE_JOB_CPU_SECONDS"] = str(max(1, int(prepared.timeout_s) * cpus))
            env["VERTEXSLICE_JOB_MEMORY_MB"] = str(job_memory_mb())
            proc = subprocess.Popen(
                [sys.executable, "-m", "server.jobs", "--run-once", str(job_dir)],
                cwd=str(Path(__file__).resolve().parents[1]),
                env=env,
                start_new_session=True,
            )
            with self._cv:
                self._protected_pids.add(proc.pid)
            try:
                if stored.claim_token:
                    self._store.heartbeat(stored.job_id, stored.claim_token, worker_id, proc.pid)
                return _wait_isolated(proc, item, int(prepared.timeout_s), job_dir, job_memory_mb())
            finally:
                with self._cv:
                    self._protected_pids.discard(proc.pid)
                if proc.poll() is None:
                    kill_recorded_child(proc.pid)
        finally:
            shutil.rmtree(job_dir, ignore_errors=True)

    def _job_error(self, item: WorkItem) -> str:
        exc = item.error or RuntimeError("slice failed")
        from server.slice_engine import SliceTimeoutError

        limit = item.stored.timeout_s if item.stored is not None else job_exec_timeout_s()
        if isinstance(exc, SliceTimeoutError):
            return (
                f"Slice execution exceeded {limit}s. "
                "This limit is execution time only; queue wait is not included. "
                "No G-code was produced."
            )
        return error_text(exc)

    def _finish_stored(self, item: WorkItem) -> None:
        stored = item.stored
        if stored is None or stored.claim_token is None or item.stored_done:
            return
        if isinstance(item.error, RequestCancelled):
            return
        item.stored_done = True
        finished = _utcnow()
        try:
            if item.error is None:
                self._store.update(
                    stored.job_id,
                    stored.claim_token,
                    status="succeeded",
                    error=None,
                    gcode=item.text,
                    headers=dict(item.headers or {}),
                    finished_at=finished,
                )
                return
            self._store.update(
                stored.job_id,
                stored.claim_token,
                status="failed",
                error=self._job_error(item),
                gcode=None,
                headers=None,
                finished_at=finished,
            )
        except RuntimeError:
            item.stored_done = False


def _wait_isolated(
    proc: subprocess.Popen,
    item: WorkItem,
    timeout_s: int,
    job_dir: Path,
    memory_mb: int,
) -> tuple[str, dict[str, str]]:
    from server.slice_engine import SliceTimeoutError

    deadline = time.monotonic() + timeout_s + 30
    limit_kb = memory_mb * 1024
    while proc.poll() is None:
        if item.cancel.is_set() or time.monotonic() > deadline:
            kill_recorded_child(proc.pid)
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass
            if time.monotonic() > deadline:
                raise SliceTimeoutError(
                    f"Slice execution exceeded {timeout_s}s. "
                    "This limit is execution time only; queue wait is not included. "
                    "No G-code was produced."
                )
            raise RuntimeError("slice worker lost the claim")
        rss = tree_rss_kb(proc.pid)
        if rss > limit_kb:
            kill_recorded_child(proc.pid)
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass
            raise RuntimeError(
                f"Slice exceeded the per-job memory limit of {memory_mb} MB "
                f"(peak RSS {rss} KB). No G-code was produced."
            )
        time.sleep(0.25)
    result_path = job_dir / "result.json"
    if not result_path.is_file():
        raise RuntimeError(f"slice process exited {proc.returncode} without a result")
    payload = json.loads(result_path.read_text(encoding="utf-8"))
    if not payload.get("ok"):
        message = str(payload.get("error") or "slice failed")
        if payload.get("error_type") == "SliceTimeoutError":
            raise SliceTimeoutError(message)
        raise RuntimeError(message)
    gcode_path = job_dir / "gcode.txt"
    headers = payload.get("headers") or {}
    return gcode_path.read_text(encoding="utf-8"), {str(key): str(value) for key, value in headers.items()}


def _apply_child_limits() -> None:
    cpuset = os.environ.get("VERTEXSLICE_JOB_CPUSET", "")
    if cpuset and hasattr(os, "sched_setaffinity"):
        try:
            os.sched_setaffinity(0, {int(part) for part in cpuset.split(",") if part.strip()})
        except (OSError, ValueError):
            pass
    raw = os.environ.get("VERTEXSLICE_JOB_CPU_SECONDS", "").strip()
    if raw:
        import resource

        seconds = max(1, int(raw))
        try:
            resource.setrlimit(resource.RLIMIT_CPU, (seconds, seconds + 5))
        except (OSError, ValueError):
            pass


def _run_once(job_dir: str) -> int:
    _apply_child_limits()
    os.environ["VERTEXSLICE_JOB_INPROCESS"] = "1"
    directory = Path(job_dir)
    meta = json.loads((directory / "request.json").read_text(encoding="utf-8"))
    model = (directory / "model.bin").read_bytes()
    from server.app import build_prepared_slice, run_prepared_slice

    stored = StoredJob(
        job_id="child",
        queued_at=_utcnow(),
        profile_id=meta["profile_id"],
        material_id=meta["material_id"],
        suffix=meta["suffix"],
        filename=meta.get("filename"),
        overrides=dict(meta.get("overrides") or {}),
        belt_insole_place=bool(meta.get("belt_insole_place")),
        timeout_s=int(meta["timeout_s"]),
        model_bytes=model,
    )
    out: dict = {"ok": False, "error": "", "error_type": "", "headers": None}
    try:
        text, headers = run_prepared_slice(build_prepared_slice(stored))
        (directory / "gcode.txt").write_text(text, encoding="utf-8")
        out = {"ok": True, "error": "", "error_type": "", "headers": headers}
    except Exception as exc:
        out = {"ok": False, "error": error_text(exc), "error_type": type(exc).__name__, "headers": None}
    (directory / "result.json").write_text(json.dumps(out), encoding="utf-8")
    return 0 if out["ok"] else 1


def worker_main() -> None:
    os.environ["VERTEXSLICE_CLAIM_JOBS"] = "1"
    os.environ["VERTEXSLICE_SERVE_SYNC"] = "0"
    from server.app import build_prepared_slice, run_prepared_slice

    store = job_store_from_env()
    if isinstance(store, MemoryJobStore):
        raise SystemExit("a worker process requires VERTEXSLICE_JOB_STORE=postgres or redis")
    queue = SliceJobQueue(
        run_prepared_slice,
        build_prepared_slice,
        store,
        workers=1,
        claim_jobs=True,
        serve_sync=False,
        isolate=True,
    )
    queue.start()
    stop = threading.Event()

    def _handle(signum: int, _frame: object) -> None:
        stop.set()

    signal.signal(signal.SIGTERM, _handle)
    signal.signal(signal.SIGINT, _handle)
    stop.wait()


def recover_worker_main(worker_id: str) -> None:
    store = job_store_from_env()
    store.retire_worker(worker_id)
    actions = store.recover_abandoned(startup=True)
    for _job_id, _action, pid in actions:
        kill_recorded_child(pid)


def serve_main() -> None:
    if os.environ.get("VERTEXSLICE_SLICE_DRILL") == "1" and os.environ.get("VERTEXSLICE_ALLOW_DRILL") != "1":
        raise SystemExit("VERTEXSLICE_SLICE_DRILL is set. Refusing to serve. Unset it on Railway.")
    kind = os.environ.get("VERTEXSLICE_JOB_STORE", "memory").strip().lower() or "memory"
    port = os.environ.get("PORT", "8080")
    if kind not in ("postgres", "redis"):
        print(
            "vertexslice: VERTEXSLICE_JOB_STORE is not postgres; "
            "in-process workers, jobs are not durable across a process crash",
            flush=True,
        )
        os.execv(
            sys.executable,
            [sys.executable, "-m", "uvicorn", "server.app:app", "--host", "0.0.0.0", "--port", port],
        )
    boot = os.environ.get("VERTEXSLICE_BOOT_ID", "").strip() or uuid.uuid4().hex
    os.environ["VERTEXSLICE_BOOT_ID"] = boot
    workers = slice_workers_from_env()
    print(
        "vertexslice: "
        f"{kind} job store, {workers} worker processes, "
        f"exec limit {job_exec_timeout_s()}s, {job_memory_mb()} MB per job, boot {boot}",
        flush=True,
    )
    api_env = os.environ.copy()
    api_env["VERTEXSLICE_CLAIM_JOBS"] = "0"
    api_env["VERTEXSLICE_SERVE_SYNC"] = "1"
    api_env["VERTEXSLICE_BOOT_ID"] = boot
    api = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "server.app:app", "--host", "0.0.0.0", "--port", port],
        env=api_env,
        start_new_session=True,
    )
    procs: dict[int, subprocess.Popen] = {}

    def spawn() -> subprocess.Popen:
        env = os.environ.copy()
        env["VERTEXSLICE_CLAIM_JOBS"] = "1"
        env["VERTEXSLICE_SERVE_SYNC"] = "0"
        env["VERTEXSLICE_BOOT_ID"] = boot
        env["VERTEXSLICE_SLICE_WORKERS"] = "1"
        return subprocess.Popen(
            [sys.executable, "-m", "server.jobs", "--worker"],
            env=env,
            start_new_session=True,
        )

    for _ in range(workers):
        proc = spawn()
        procs[proc.pid] = proc
    stop = {"flag": False}

    def _handle(signum: int, _frame: object) -> None:
        stop["flag"] = True

    signal.signal(signal.SIGTERM, _handle)
    signal.signal(signal.SIGINT, _handle)
    while not stop["flag"]:
        if api.poll() is not None:
            break
        dead = [pid for pid, proc in procs.items() if proc.poll() is not None]
        for pid in dead:
            procs.pop(pid, None)
            if stop["flag"]:
                continue
            recover_worker_main(f"{boot}:{pid}:0")
            replacement = spawn()
            procs[replacement.pid] = replacement
        time.sleep(0.5)
    for proc in [api, *list(procs.values())]:
        if proc.poll() is None:
            try:
                os.killpg(proc.pid, signal.SIGTERM)
            except OSError:
                proc.terminate()
    deadline = time.monotonic() + 10
    for proc in [api, *list(procs.values())]:
        remaining = deadline - time.monotonic()
        if remaining > 0:
            try:
                proc.wait(timeout=remaining)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except OSError:
                    proc.kill()
    if stop["flag"]:
        raise SystemExit(0)
    raise SystemExit(api.returncode if api.returncode else 1)


def main(argv: list[str] | None = None) -> None:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] in ("--serve", "serve"):
        serve_main()
        return
    if args[0] == "--worker":
        worker_main()
        return
    if args[0] == "--run-once" and len(args) == 2:
        raise SystemExit(_run_once(args[1]))
    if args[0] == "--recover-worker" and len(args) == 2:
        recover_worker_main(args[1])
        return
    raise SystemExit("usage: python -m server.jobs --serve|--worker|--run-once DIR|--recover-worker ID")


if __name__ == "__main__":
    main()


