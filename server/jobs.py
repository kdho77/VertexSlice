"""FIFO slice workers for /v1/slice and /v1/slice/jobs.

VERTEXSLICE_SLICE_WORKERS threads (default 2) run slices off the asyncio event
loop. VERTEXSLICE_SLICE_EXECUTOR=process (the default) runs each slice in a
spawned child so native ApexCore, which holds the GIL, can use a second CPU.
Each worker thread owns a one-process pool. Cancelling a slice SIGKILLs that
child and its descendants only. The other slot is a different process and keeps
running. A shared pool cannot be used for this: killing one ProcessPoolExecutor
worker marks that whole pool broken and terminates its other workers. Job rows
live in a JobStore. claim is atomic, so several processes can share a Redis or
Postgres store and still slice each job once. The default store is in-memory.
Thread mode still SIGKILLs processes that appeared under this server after the
slice started (Linux /proc). That is the in-process path tests use for an Orca
subprocess. The worker slot frees when the slice returns.
"""
from __future__ import annotations

import logging
import multiprocessing
import os
import re
import signal
import threading
import time
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable

from fastapi import HTTPException

from server.job_store import (
    DEFAULT_RETENTION_S,
    JobStore,
    JobView,
    MemoryJobStore,
    StoredJob,
    job_store_from_env,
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
    "kill_pid_tree",
    "slice_executor_from_env",
    "slice_workers_from_env",
]

_POLL_S = 0.25


def slice_workers_from_env() -> int:
    """Concurrent slice slots in this process. Default 2, capped at 8."""
    raw = os.environ.get("VERTEXSLICE_SLICE_WORKERS", "2").strip()
    try:
        count = int(raw)
    except ValueError:
        count = 1
    return max(1, min(count, 8))


def slice_executor_from_env() -> str:
    """process (default) escapes the GIL. thread keeps in-process mocks and tests."""
    raw = os.environ.get("VERTEXSLICE_SLICE_EXECUTOR", "").strip().lower()
    if raw in ("thread", "process"):
        return raw
    return "process"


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
    export_id: str = ""
    foot_id: str = ""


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
    child_pid: int | None = None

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


def configure_slice_logger() -> logging.Logger:
    """Logger for startup flags and one timing line per slice. No request bodies."""
    logger = logging.getLogger("vertexslice")
    if not logger.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
        logger.addHandler(handler)
        logger.setLevel(logging.INFO)
        logger.propagate = False
    return logger


_CORRELATION_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def accept_correlation_id(value: str | None) -> str:
    """Export and foot ids are optional. Anything else is ignored, not logged."""
    if value is None or not _CORRELATION_ID.fullmatch(value):
        return ""
    return value


def correlation_headers(export_id: str, foot_id: str) -> dict[str, str]:
    headers: dict[str, str] = {}
    if export_id:
        headers["X-Export-Id"] = export_id
    if foot_id:
        headers["X-Foot-Id"] = foot_id
    return headers


def append_slice_instrumentation(
    headers: dict[str, str] | None,
    export_id: str = "",
    foot_id: str = "",
) -> dict[str, str]:
    """Keep the runner's header order. Correlation and the profile summary are appended."""
    out = {str(key): str(value) for key, value in dict(headers or {}).items()}
    profile = out.pop("X-Native-Profile", None)
    out.pop("X-Export-Id", None)
    out.pop("X-Foot-Id", None)
    out.update(correlation_headers(export_id, foot_id))
    if profile:
        out["X-Native-Profile"] = profile
    return out


def annotate_queue_timing(
    headers: dict[str, str] | None,
    queue_wait_s: float,
    arrived_at: datetime | None,
) -> dict[str, str]:
    """Add queue-wait and total seconds. Other header values are left as the runner set them."""
    out = {str(key): str(value) for key, value in dict(headers or {}).items()}
    out["X-Queue-Wait-Seconds"] = f"{max(0.0, queue_wait_s):.3f}"
    if arrived_at is None:
        total = max(0.0, queue_wait_s)
    else:
        total = max(0.0, (_utcnow() - arrived_at).total_seconds())
    out["X-Total-Seconds"] = f"{total:.3f}"
    return out


def _slice_error_status(exc: BaseException) -> int | None:
    """Status the HTTP handler would send. None when this process does not map it."""
    if isinstance(exc, HTTPException):
        return int(exc.status_code)
    mapped = {
        "NativeSliceFailed": 422,
        "ModifierRegionsNotApplied": 422,
        "ThreemfError": 400,
        "SliceTimeoutError": 504,
    }.get(type(exc).__name__)
    if mapped is not None:
        return mapped
    if isinstance(exc, (RuntimeError, ValueError)):
        return 500
    return None


def _slice_error_detail(exc: BaseException) -> str:
    if isinstance(exc, HTTPException):
        detail = exc.detail if isinstance(exc.detail, str) else str(exc.detail)
    else:
        detail = str(exc)
    text = " ".join(detail.split())
    if len(text) > 800:
        return text[:800]
    return text


def log_slice_error(exc: BaseException) -> None:
    """One line: class, status, and detail. No mesh bytes and no upload name."""
    status = _slice_error_status(exc)
    configure_slice_logger().info(
        "slice_error class=%s status=%s detail=%s",
        type(exc).__name__,
        "" if status is None else status,
        _slice_error_detail(exc),
    )


def log_slice_timing(
    item: WorkItem,
    profile_id: str,
    material_id: str,
    suffix: str,
    queue_wait_s: float,
    arrived_at: datetime | None,
    export_id: str = "",
    foot_id: str = "",
) -> None:
    headers: dict[str, str] = dict(item.headers or {})
    if not headers and isinstance(item.error, HTTPException) and item.error.headers:
        headers = {str(key): str(value) for key, value in dict(item.error.headers).items()}
    queue = headers.get("X-Queue-Wait-Seconds") or f"{max(0.0, queue_wait_s):.3f}"
    total = headers.get("X-Total-Seconds")
    if not total and arrived_at is not None:
        total = f"{max(0.0, (_utcnow() - arrived_at).total_seconds()):.3f}"
    outcome = "ok" if item.error is None else type(item.error).__name__
    configure_slice_logger().info(
        "slice_timing queue_wait_s=%s prep_s=%s slice_s=%s region_verify_s=%s total_s=%s profile=%s material=%s suffix=%s outcome=%s export_id=%s foot_id=%s",
        queue,
        headers.get("X-Prep-Seconds", ""),
        headers.get("X-Slice-Seconds", ""),
        headers.get("X-Region-Verify-Seconds", ""),
        total or "",
        profile_id,
        material_id,
        suffix,
        outcome,
        export_id,
        foot_id,
    )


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


def kill_new_descendants(root: int, before: set[int]) -> None:
    """SIGKILL processes that appeared under root after `before` was taken.

    Children are signalled before their parents. The slice function and the
    worker thread are not processes in this set, so a successful slice that
    is not cancelled is left alone. Process mode does not use this. A second
    foot's child is also new, and this sweep would kill it too.
    """
    me = os.getpid()
    fresh = [pid for pid in descendant_pids(root) if pid not in before and pid != me and pid > 1]
    for pid in fresh:
        try:
            os.kill(pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass


def kill_pid_tree(pid: int) -> None:
    """SIGKILL one process and its descendants. Every other pid is left alone."""
    if pid <= 1 or pid == os.getpid():
        return
    for child in descendant_pids(pid):
        if child <= 1 or child == os.getpid():
            continue
        try:
            os.kill(child, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
    try:
        os.kill(pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


def _pool_worker_pid(pool: ProcessPoolExecutor) -> int | None:
    """Pid of the live worker in a one-process pool, if it has spawned."""
    procs = getattr(pool, "_processes", None) or {}
    alive = [int(pid) for pid, proc in procs.items() if proc.is_alive()]
    if alive:
        return alive[0]
    return None


def _pool_dead(pool: ProcessPoolExecutor) -> bool:
    """True when this pool spawned a worker and that worker is gone."""
    procs = getattr(pool, "_processes", None) or {}
    if not procs:
        return False
    return not any(proc.is_alive() for proc in procs.values())


class _PoolGroup:
    """One ProcessPoolExecutor per worker slot. shutdown() covers every slot."""

    def __init__(self, queue: "SliceJobQueue"):
        self._queue = queue

    def shutdown(self, wait: bool = True, cancel_futures: bool = False) -> None:
        pools = list(self._queue._pools or [])
        for pool in pools:
            if pool is None:
                continue
            pool.shutdown(wait=wait, cancel_futures=cancel_futures)


def stored_from_prepared(prepared: PreparedSlice, job_id: str) -> StoredJob:
    echoed = correlation_headers(prepared.export_id, prepared.foot_id)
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
        headers=echoed or None,
    )


class SliceJobQueue:
    def __init__(
        self,
        runner: Callable[[PreparedSlice], tuple[str, dict[str, str]]],
        prepare: Callable[[StoredJob], PreparedSlice],
        store: JobStore | None = None,
    ):
        self._runner = runner
        self._prepare = prepare
        self._store = store if store is not None else MemoryJobStore()
        self._sync: list[WorkItem] = []
        self._active: dict[WorkItem, set[int]] = {}
        self._cv = threading.Condition()
        self._threads: list[threading.Thread] = []
        self._max_workers = slice_workers_from_env()
        self._executor_mode = slice_executor_from_env()
        self._pools: list[ProcessPoolExecutor | None] | None = None
        self._process_pool: _PoolGroup | None = None
        self._started = False

    @property
    def store(self) -> JobStore:
        return self._store

    @property
    def retention_s(self) -> int:
        return self._store.retention_s

    @retention_s.setter
    def retention_s(self, value: int) -> None:
        self._store.retention_s = value

    def start(self) -> None:
        with self._cv:
            if self._started:
                return
            self._store.add_waiter(self._cv)
            if self._executor_mode == "process":
                # One pool per slot. Killing a worker breaks only that pool.
                self._pools = [self._new_pool() for _ in range(self._max_workers)]
                self._process_pool = _PoolGroup(self)
            for index in range(self._max_workers):
                thread = threading.Thread(
                    target=self._loop, args=(index,), name=f"slice-job-worker-{index}", daemon=True
                )
                thread.start()
                self._threads.append(thread)
            self._started = True

    def submit_sync(self, prepared: PreparedSlice) -> WorkItem:
        """Queue a slice whose HTTP response stays on this process."""
        self.start()
        item = WorkItem(prepared=prepared, stored=None, arrived_at=_utcnow())
        with self._cv:
            self._sync.append(item)
            self._cv.notify_all()
        self._store.wake()
        return item

    def enqueue(self, prepared: PreparedSlice, job_id: str) -> tuple[str, int]:
        """Accept a job. Returns (job_id, position) captured at acceptance.

        Position is 1-based and counts this job, every unfinished job ahead of
        it, and a slice already running on this process or recorded in the store.
        """
        self.start()
        job = stored_from_prepared(prepared, job_id)
        with self._cv:
            local_extra = self._local_extra_locked()
        position = self._store.enqueue(job, local_extra=local_extra)
        with self._cv:
            self._cv.notify_all()
        return job_id, position

    def cancel(self, item: WorkItem) -> None:
        """Drop a queued sync slice, or kill only the child running this slice."""
        item.cancel.set()
        with self._cv:
            if item in self._sync:
                self._sync.remove(item)
                if item.error is None:
                    item.error = RequestCancelled()
                item.done.set()
                self._cv.notify_all()
                return
            if item not in self._active or item.killer_started:
                return
            item.killer_started = True
            before = set(self._active.get(item, ()))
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
            active = list(self._active)
        self._store.reset()
        for item in queued:
            item.cancel.set()
            if item.error is None:
                item.error = RequestCancelled()
            item.done.set()
        for item in active:
            if not item.done.is_set():
                self.cancel(item)
                item.done.wait(timeout=5)
        self.wait_idle(2)

    def _local_extra_locked(self) -> int:
        """Sync slices on this process are not rows in the store, so count them here."""
        return sum(1 for item in self._active if item.stored is None)

    def _busy_locked(self) -> bool:
        if self._active or self._sync:
            return True
        return self._store.has_pending()

    def _arm_killer(self, item: WorkItem, before: set[int]) -> None:
        def _run() -> None:
            while not item.done.is_set():
                self._kill_cancelled(item, before)
                if item.done.wait(0.05):
                    break
            self._kill_cancelled(item, before)

        threading.Thread(target=_run, name="slice-cancel", daemon=True).start()

    def _kill_cancelled(self, item: WorkItem, before: set[int]) -> None:
        if self._executor_mode == "process":
            if item.child_pid:
                kill_pid_tree(item.child_pid)
            return
        kill_new_descendants(os.getpid(), before)

    def _new_pool(self) -> ProcessPoolExecutor:
        from server.slice_process_runner import pool_initializer

        return ProcessPoolExecutor(
            max_workers=1,
            mp_context=multiprocessing.get_context("spawn"),
            initializer=pool_initializer,
        )

    def _replace_pool(self, slot: int) -> ProcessPoolExecutor:
        """Drop a pool whose worker was killed and open a fresh one on that slot."""
        assert self._pools is not None
        old = self._pools[slot]
        if old is not None:
            try:
                old.shutdown(wait=False, cancel_futures=True)
            except Exception:
                pass
        pool = self._new_pool()
        self._pools[slot] = pool
        return pool

    def _usable_pool(self, slot: int) -> ProcessPoolExecutor:
        assert self._pools is not None
        pool = self._pools[slot]
        if pool is None or getattr(pool, "_broken", False) or _pool_dead(pool):
            return self._replace_pool(slot)
        return pool

    def _loop(self, slot: int) -> None:
        while True:
            item = None
            try:
                item = self._take()
                if item is None:
                    continue
                self._execute(item, slot)
            except Exception as exc:
                if item is not None:
                    item.error = item.error or exc
                    item.done.set()
                with self._cv:
                    if item is not None:
                        self._active.pop(item, None)
                    self._cv.notify_all()

    def _take(self) -> WorkItem | None:
        while True:
            sync = self._claim_sync_if_due()
            if sync is not None:
                return sync
            claimed = self._store.claim()
            if claimed is not None:
                return self._adopt(claimed)
            with self._cv:
                if self._sync:
                    continue
                self._cv.wait(timeout=_POLL_S)

    def _claim_sync_if_due(self) -> WorkItem | None:
        with self._cv:
            if not self._sync:
                return None
            item = self._sync[0]
        oldest = self._store.oldest_queued_at()
        if oldest is not None and item.arrived_at is not None and oldest < item.arrived_at:
            return None
        with self._cv:
            if not self._sync or self._sync[0] is not item:
                return None
            self._sync.pop(0)
            if item.cancel.is_set():
                if item.error is None:
                    item.error = RequestCancelled()
                item.done.set()
                self._cv.notify_all()
                return None
            self._active[item] = set(descendant_pids(os.getpid()))
            return item

    def _adopt(self, stored: StoredJob) -> WorkItem:
        item = WorkItem(prepared=None, stored=stored, arrived_at=stored.queued_at)
        with self._cv:
            self._active[item] = set(descendant_pids(os.getpid()))
        return item

    def _execute(self, item: WorkItem, slot: int) -> None:
        queue_wait_s = 0.0
        if item.arrived_at is not None:
            queue_wait_s = max(0.0, (_utcnow() - item.arrived_at).total_seconds())
        profile_id = ""
        material_id = ""
        suffix = ""
        export_id = ""
        foot_id = ""
        if item.prepared is not None:
            export_id = item.prepared.export_id
            foot_id = item.prepared.foot_id
        elif item.stored is not None and item.stored.headers:
            export_id = accept_correlation_id(item.stored.headers.get("X-Export-Id"))
            foot_id = accept_correlation_id(item.stored.headers.get("X-Foot-Id"))
        try:
            if item.cancel.is_set():
                item.error = RequestCancelled()
                return
            prepared = item.prepared
            if prepared is None:
                if item.stored is None:
                    item.error = RequestCancelled()
                    return
                prepared = self._prepare(item.stored)
            export_id = prepared.export_id
            foot_id = prepared.foot_id
            profile_id = prepared.profile_id
            material_id = prepared.material_id
            suffix = prepared.suffix
            text, headers = self._run_slice(item, prepared, slot)
            item.text = text
            item.headers = append_slice_instrumentation(
                annotate_queue_timing(headers, queue_wait_s, item.arrived_at),
                export_id,
                foot_id,
            )
        except Exception as exc:
            item.error = exc
            if isinstance(exc, HTTPException):
                exc.headers = append_slice_instrumentation(
                    annotate_queue_timing(exc.headers, queue_wait_s, item.arrived_at),
                    export_id,
                    foot_id,
                )
            if not isinstance(exc, RequestCancelled):
                log_slice_error(exc)
        finally:
            if not profile_id and item.stored is not None:
                profile_id = item.stored.profile_id
                material_id = item.stored.material_id
                suffix = item.stored.suffix
            item.prepared = None
            if item.error is None and item.text is None and not item.cancel.is_set():
                item.error = RuntimeError("slice produced no gcode")
            log_slice_timing(
                item,
                profile_id,
                material_id,
                suffix,
                queue_wait_s,
                item.arrived_at,
                export_id,
                foot_id,
            )
            self._finish_stored(item)
            with self._cv:
                self._active.pop(item, None)
                self._cv.notify_all()
            item.done.set()

    def _run_slice(self, item: WorkItem, prepared: PreparedSlice, slot: int) -> tuple[str, dict[str, str]]:
        """Thread mode calls the runner here. Process mode runs it in this slot's child."""
        if self._pools is None:
            return self._runner(prepared)
        from concurrent.futures.process import BrokenProcessPool

        from server.slice_process_runner import (
            SliceProcessError,
            prepared_to_blob,
            reraise_slice_payload,
            reraise_slice_process_error,
            run_prepared_blob,
        )

        pool = self._usable_pool(slot)
        try:
            future = pool.submit(run_prepared_blob, prepared_to_blob(prepared))
            item.child_pid = _pool_worker_pid(pool)
            if item.child_pid is None:
                deadline = time.monotonic() + 2.0
                while item.child_pid is None and time.monotonic() < deadline:
                    time.sleep(0.01)
                    item.child_pid = _pool_worker_pid(pool)
            try:
                result = future.result()
            except BrokenProcessPool:
                if item.cancel.is_set():
                    raise RequestCancelled() from None
                raise
            except SliceProcessError as exc:
                # A raised copy still unpickles. It is a normal result: this slot stays up.
                reraise_slice_process_error(exc)
                raise
            if isinstance(result, dict) and not result.get("ok", False):
                reraise_slice_payload(result)
            if isinstance(result, dict):
                return result["text"], dict(result.get("headers") or {})
            return result
        finally:
            # A child Python exception is returned as data. Only a cancel, or a
            # worker that actually died, replaces this slot. The next job on a
            # live slot must keep this pool.
            if item.cancel.is_set() or getattr(pool, "_broken", False) or _pool_dead(pool):
                self._replace_pool(slot)

    def _finish_stored(self, item: WorkItem) -> None:
        stored = item.stored
        if stored is None or stored.claim_token is None or item.stored_done:
            return
        if isinstance(item.error, RequestCancelled):
            return
        item.stored_done = True
        finished = _utcnow()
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
            error=error_text(item.error),
            gcode=None,
            headers=None,
            finished_at=finished,
        )
