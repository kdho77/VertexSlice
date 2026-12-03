"""Job store for /v1/slice/jobs.

The worker calls accept, claim, heartbeat, update, get, and result. claim moves
the oldest queued job to running in one atomic step, so two processes cannot
take the same job. accept is idempotent on Idempotency-Key. A running job whose
worker is gone is queued again once, then failed with a clear error.

The default store is in-memory and is the one tests and a single process use.
Production uses VERTEXSLICE_JOB_STORE=postgres so a crashed process does not
drop the queue. Redis implements the same contract. Nothing here opens a
connection unless that store is selected.
"""
from __future__ import annotations

import base64
import json
import os
import threading
import time
import uuid
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

DEFAULT_RETENTION_S = 60 * 60

# ApexLight on the production image measured about 166s, about 160s of that in
# the Python belt post-process. 2.5x (415s) lets a slice that already runs past
# the 260s sync cap finish, and still ends a stuck job. Queue wait is separate.
APEXLIGHT_BENCH_EXEC_S = 166
DEFAULT_JOB_EXEC_TIMEOUT_S = int(APEXLIGHT_BENCH_EXEC_S * 2.5)  # 415
# Railway is one 8 vCPU / 8 GB replica. Two jobs leave about 2 GB for the API
# and the OS when each job is capped at 3 GB. Four concurrent slices would not.
DEFAULT_SLICE_WORKERS = 2
DEFAULT_JOB_MEMORY_MB = 3072
DEFAULT_QUEUE_MAX = 128
DEFAULT_HEARTBEAT_S = 5
DEFAULT_STALE_S = 30
MAX_JOB_ATTEMPTS = 2
ABANDONED_ERROR = (
    "The slice worker stopped before this job finished. "
    "It was queued again once and the worker stopped again. "
    "No G-code was produced."
)
_PROCESS_BOOT = uuid.uuid4().hex
_PREFIX = "vertexslice:slice_jobs"
_FIFO_KEY = f"{_PREFIX}:fifo"
_RUNNING_KEY = f"{_PREFIX}:running"
_WORKERS_KEY = f"{_PREFIX}:workers"
_IDEM_PREFIX = f"{_PREFIX}:idem:"
_HASH_PREFIX = f"{_PREFIX}:"
_ADVISORY_LOCK = 814201166

# One Redis script. LPOP and the status write commit together.
REDIS_CLAIM_LUA = """
local id = redis.call('LPOP', KEYS[1])
if not id then
  return ''
end
local key = ARGV[1] .. id
if redis.call('HGET', key, 'status') ~= 'queued' then
  return ''
end
redis.call('HSET', key, 'status', 'running', 'started_at', ARGV[2], 'claim_token', ARGV[3], 'worker_id', ARGV[4], 'heartbeat_at', ARGV[2], 'heartbeat_epoch', ARGV[5], 'started_epoch', ARGV[5])
redis.call('HINCRBY', key, 'attempts', 1)
redis.call('SADD', KEYS[2], id)
return id
"""

REDIS_HEARTBEAT_LUA = """
local key = KEYS[1]
if redis.call('HGET', key, 'claim_token') ~= ARGV[1] then
  return 0
end
if redis.call('HGET', key, 'status') ~= 'running' then
  return 0
end
redis.call('HSET', key, 'heartbeat_at', ARGV[2], 'heartbeat_epoch', ARGV[3], 'worker_id', ARGV[4])
if ARGV[5] ~= '' then
  redis.call('HSET', key, 'child_pid', ARGV[5])
end
return 1
"""

# One script. The claim token must still match, so two workers cannot both abandon the same attempt.
REDIS_ABANDON_LUA = """
local key = KEYS[1]
local fifo = KEYS[2]
local running = KEYS[3]
if redis.call('HGET', key, 'status') ~= 'running' then
  return ''
end
if redis.call('HGET', key, 'claim_token') ~= ARGV[1] then
  return ''
end
local hb = tonumber(redis.call('HGET', key, 'heartbeat_epoch') or '0')
local worker = redis.call('HGET', key, 'worker_id') or ''
local stale = hb <= tonumber(ARGV[2])
local startup = ARGV[3] == '1'
local prefix = ARGV[4]
local same = worker ~= '' and string.sub(worker, 1, string.len(prefix)) == prefix
local registered = redis.call('HGET', KEYS[4], worker)
local live = same and registered and tonumber(registered) >= tonumber(ARGV[10])
local foreign = startup and not live
if not stale and not foreign then
  return ''
end
local attempts = tonumber(redis.call('HGET', key, 'attempts') or '0')
local started = tonumber(redis.call('HGET', key, 'started_epoch') or '0')
local spent = tonumber(redis.call('HGET', key, 'exec_spent_s') or '0')
local now_epoch = tonumber(ARGV[8])
if started > 0 then
  spent = spent + math.max(0, now_epoch - started)
end
local child = redis.call('HGET', key, 'child_pid') or ''
local job_id = ARGV[9]
redis.call('HSET', key, 'exec_spent_s', tostring(spent), 'started_at', '', 'started_epoch', '', 'claim_token', '', 'worker_id', '', 'heartbeat_at', '', 'heartbeat_epoch', '', 'child_pid', '')
redis.call('SREM', running, job_id)
if attempts >= tonumber(ARGV[5]) then
  redis.call('HSET', key, 'status', 'failed', 'error', ARGV[6], 'finished_at', ARGV[7], 'gcode', '')
  redis.call('HDEL', key, 'model_b64')
  return 'failed|' .. child
end
redis.call('HSET', key, 'status', 'queued', 'error', '', 'finished_at', '')
redis.call('LPUSH', fifo, job_id)
return 'requeued|' .. child
"""

REDIS_ENQUEUE_LUA = """
local key = KEYS[1]
local job_id = ARGV[1]
local extra = tonumber(ARGV[2])
for i = 3, #ARGV, 2 do
  redis.call('HSET', key, ARGV[i], ARGV[i + 1])
end
redis.call('RPUSH', KEYS[2], job_id)
return redis.call('LLEN', KEYS[2]) + redis.call('SCARD', KEYS[3]) + extra
"""

REDIS_UPDATE_LUA = """
local key = KEYS[1]
if redis.call('HGET', key, 'claim_token') ~= ARGV[1] then
  return 0
end
if redis.call('HGET', key, 'status') ~= 'running' then
  return 0
end
local started = tonumber(redis.call('HGET', key, 'started_epoch') or '0')
local spent = tonumber(redis.call('HGET', key, 'exec_spent_s') or '0')
local finished_epoch = tonumber(ARGV[9])
if started > 0 and finished_epoch > 0 then
  spent = spent + math.max(0, finished_epoch - started)
end
redis.call('HSET', key, 'status', ARGV[2], 'error', ARGV[3], 'gcode', ARGV[4], 'headers_json', ARGV[5], 'finished_at', ARGV[6], 'exec_spent_s', tostring(spent))
redis.call('HDEL', key, 'model_b64')
redis.call('SREM', KEYS[2], ARGV[7])
local ttl = tonumber(ARGV[8])
if ttl > 0 then
  redis.call('EXPIRE', key, ttl)
  local idem = redis.call('HGET', key, 'idempotency_key')
  if idem and idem ~= '' then
    redis.call('EXPIRE', ARGV[10] .. idem, ttl)
  end
end
return 1
"""

_JOB_COLUMNS = """
    job_id, status, queued_at, started_at, finished_at, error, claim_token,
    profile_id, material_id, suffix, filename, overrides_json, belt_insole_place,
    timeout_s, model_bytes, gcode, headers_json,
    idempotency_key, request_hash, attempts, worker_id, heartbeat_at, exec_spent_s, child_pid
"""

_CREATE_SQL = """
CREATE TABLE IF NOT EXISTS vertexslice_slice_jobs (
    job_id text PRIMARY KEY,
    status text NOT NULL,
    queued_at timestamptz NOT NULL,
    started_at timestamptz,
    finished_at timestamptz,
    error text,
    claim_token text,
    profile_id text NOT NULL,
    material_id text NOT NULL,
    suffix text NOT NULL,
    filename text,
    overrides_json text NOT NULL,
    belt_insole_place boolean NOT NULL,
    timeout_s integer NOT NULL,
    model_bytes bytea,
    gcode text,
    headers_json text,
    idempotency_key text,
    request_hash text,
    attempts integer NOT NULL DEFAULT 0,
    worker_id text,
    heartbeat_at timestamptz,
    exec_spent_s double precision NOT NULL DEFAULT 0,
    child_pid integer
)
"""

_ALTER_SQL = (
    "ALTER TABLE vertexslice_slice_jobs ADD COLUMN IF NOT EXISTS idempotency_key text",
    "ALTER TABLE vertexslice_slice_jobs ADD COLUMN IF NOT EXISTS request_hash text",
    "ALTER TABLE vertexslice_slice_jobs ADD COLUMN IF NOT EXISTS attempts integer NOT NULL DEFAULT 0",
    "ALTER TABLE vertexslice_slice_jobs ADD COLUMN IF NOT EXISTS worker_id text",
    "ALTER TABLE vertexslice_slice_jobs ADD COLUMN IF NOT EXISTS heartbeat_at timestamptz",
    "ALTER TABLE vertexslice_slice_jobs ADD COLUMN IF NOT EXISTS exec_spent_s double precision NOT NULL DEFAULT 0",
    "ALTER TABLE vertexslice_slice_jobs ADD COLUMN IF NOT EXISTS child_pid integer",
)

_WORKERS_SQL = """
CREATE TABLE IF NOT EXISTS vertexslice_slice_workers (
    worker_id text PRIMARY KEY,
    boot_id text NOT NULL,
    heartbeat_at timestamptz NOT NULL
)
"""

_IDEMPOTENCY_INDEX_SQL = """
CREATE UNIQUE INDEX IF NOT EXISTS vertexslice_slice_jobs_idempotency
ON vertexslice_slice_jobs (idempotency_key)
WHERE idempotency_key IS NOT NULL
"""

_CREATE_INDEX_SQL = """
CREATE INDEX IF NOT EXISTS vertexslice_slice_jobs_queue
ON vertexslice_slice_jobs (queued_at, job_id)
WHERE status = 'queued'
"""

# One statement: cap lock, depth check, insert, and position. A duplicate
# idempotency key raises unique_violation and the caller returns the old job.
POSTGRES_ACCEPT_SQL = """
WITH locked AS (
    SELECT 1 AS ok FROM (SELECT pg_advisory_xact_lock(%s)) AS held
),
depth AS (
    SELECT COUNT(*)::int AS n
    FROM vertexslice_slice_jobs
    WHERE status IN ('queued', 'running')
      AND EXISTS (SELECT 1 FROM locked)
),
inserted AS (
    INSERT INTO vertexslice_slice_jobs (
        job_id, status, queued_at, profile_id, material_id, suffix, filename,
        overrides_json, belt_insole_place, timeout_s, model_bytes,
        idempotency_key, request_hash, attempts, exec_spent_s
    )
    SELECT %s, 'queued', %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 0, 0
    FROM depth
    WHERE depth.n < %s
    RETURNING job_id, queued_at
)
SELECT
    inserted.job_id,
    CASE WHEN inserted.job_id IS NULL THEN NULL ELSE (
        (SELECT COUNT(*)::int FROM vertexslice_slice_jobs
         WHERE status = 'queued' AND (queued_at, job_id) < (inserted.queued_at, inserted.job_id))
      + 1
      + (SELECT COUNT(*)::int FROM vertexslice_slice_jobs WHERE status = 'running')
      + %s
    ) END AS position
FROM depth
LEFT JOIN inserted ON true
"""

# Single statement. SKIP LOCKED is what keeps two workers off the same row.
POSTGRES_CLAIM_SQL = """
UPDATE vertexslice_slice_jobs AS job
SET status = 'running', started_at = %s, heartbeat_at = %s, claim_token = %s,
    worker_id = %s, attempts = job.attempts + 1
WHERE job.job_id = (
    SELECT candidate.job_id
    FROM vertexslice_slice_jobs AS candidate
    WHERE candidate.status = 'queued'
    ORDER BY candidate.queued_at, candidate.job_id
    FOR UPDATE SKIP LOCKED
    LIMIT 1
)
RETURNING """ + _JOB_COLUMNS

# One statement. A dead worker's row is queued again, or failed when attempts is already at the cap.
# RETURNING uses the pre-update child_pid so the caller can stop that process.
POSTGRES_ABANDON_SQL = """
WITH candidate AS (
    SELECT job_id, child_pid
    FROM vertexslice_slice_jobs
    WHERE status = 'running'
      AND (
            COALESCE(heartbeat_at, started_at, queued_at) <= %s::timestamptz
            OR (
                %s::boolean
                AND (
                    worker_id IS NULL
                    OR strpos(worker_id, %s) <> 1
                    OR NOT EXISTS (
                        SELECT 1 FROM vertexslice_slice_workers AS worker
                        WHERE worker.worker_id = vertexslice_slice_jobs.worker_id
                          AND worker.boot_id = %s
                          AND worker.heartbeat_at >= %s::timestamptz
                    )
                )
            )
      )
    ORDER BY queued_at, job_id
    FOR UPDATE SKIP LOCKED
    LIMIT 1
),
updated AS (
    UPDATE vertexslice_slice_jobs AS job
    SET
        exec_spent_s = job.exec_spent_s + EXTRACT(EPOCH FROM (%s::timestamptz - COALESCE(job.started_at, %s::timestamptz))),
        status = CASE WHEN job.attempts >= %s THEN 'failed' ELSE 'queued' END,
        error = CASE WHEN job.attempts >= %s THEN %s ELSE NULL END,
        finished_at = CASE WHEN job.attempts >= %s THEN %s::timestamptz ELSE NULL END,
        model_bytes = CASE WHEN job.attempts >= %s THEN NULL ELSE job.model_bytes END,
        gcode = CASE WHEN job.attempts >= %s THEN NULL ELSE job.gcode END,
        headers_json = CASE WHEN job.attempts >= %s THEN NULL ELSE job.headers_json END,
        started_at = NULL,
        claim_token = NULL,
        worker_id = NULL,
        heartbeat_at = NULL,
        child_pid = NULL
    FROM candidate
    WHERE job.job_id = candidate.job_id
    RETURNING job.job_id, job.status, candidate.child_pid AS child_pid
)
SELECT job_id, status, child_pid FROM updated
"""


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    text = dt.astimezone(timezone.utc).isoformat()
    if text.endswith("+00:00"):
        return text[:-6] + "Z"
    return text


def _parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    text = value.strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    parsed = datetime.fromisoformat(text)
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def retention_from_env() -> int:
    """Finished jobs stay at least 60 minutes. A lower env value is raised to that floor."""
    raw = os.environ.get("VERTEXSLICE_JOB_RETENTION_S", "").strip()
    if not raw:
        return DEFAULT_RETENTION_S
    try:
        value = int(raw)
    except ValueError:
        return DEFAULT_RETENTION_S
    if value < DEFAULT_RETENTION_S:
        return DEFAULT_RETENTION_S
    return value


def boot_id() -> str:
    raw = os.environ.get("VERTEXSLICE_BOOT_ID", "").strip()
    return raw or _PROCESS_BOOT


def _positive_int(name: str, default: int) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    return value if value > 0 else default


def job_exec_timeout_s() -> int:
    return _positive_int("VERTEXSLICE_JOB_EXEC_TIMEOUT_S", DEFAULT_JOB_EXEC_TIMEOUT_S)


def slice_workers_from_env() -> int:
    return _positive_int("VERTEXSLICE_SLICE_WORKERS", DEFAULT_SLICE_WORKERS)


def job_memory_mb() -> int:
    return _positive_int("VERTEXSLICE_JOB_MEMORY_MB", DEFAULT_JOB_MEMORY_MB)


def queue_max_from_env() -> int:
    return _positive_int("VERTEXSLICE_JOB_QUEUE_MAX", DEFAULT_QUEUE_MAX)


def heartbeat_s() -> float:
    return float(_positive_int("VERTEXSLICE_JOB_HEARTBEAT_S", DEFAULT_HEARTBEAT_S))


def stale_s() -> float:
    return float(_positive_int("VERTEXSLICE_JOB_STALE_S", DEFAULT_STALE_S))


def retry_after_s() -> int:
    """Seconds until one running job can free a slot. Queue wait is not added."""
    return max(1, job_exec_timeout_s())


class QueueFull(Exception):
    def __init__(self, retry_after: int | None = None):
        self.retry_after_s = int(retry_after if retry_after is not None else retry_after_s())
        super().__init__("slice queue is full")


class IdempotencyConflict(Exception):
    def __init__(self, job_id: str):
        self.job_id = job_id
        super().__init__(f"Idempotency-Key already belongs to job {job_id}")


@dataclass
class StoredJob:
    job_id: str
    queued_at: datetime
    status: str = "queued"
    started_at: datetime | None = None
    finished_at: datetime | None = None
    finished_mono: float | None = None
    error: str | None = None
    claim_token: str | None = None
    profile_id: str = ""
    material_id: str = ""
    suffix: str = ".stl"
    filename: str | None = None
    overrides: dict[str, Any] = field(default_factory=dict)
    belt_insole_place: bool = True
    timeout_s: int = 260
    model_bytes: bytes | None = None
    gcode: str | None = None
    headers: dict[str, str] | None = None
    idempotency_key: str | None = None
    request_hash: str | None = None
    attempts: int = 0
    worker_id: str | None = None
    heartbeat_at: datetime | None = None
    exec_spent_s: float = 0.0
    child_pid: int | None = None

    def fields(self) -> dict[str, str]:
        return {
            "job_id": self.job_id,
            "status": self.status,
            "queued_at": _iso(self.queued_at) or "",
            "started_at": _iso(self.started_at) or "",
            "finished_at": _iso(self.finished_at) or "",
            "error": self.error or "",
            "claim_token": self.claim_token or "",
            "profile_id": self.profile_id,
            "material_id": self.material_id,
            "suffix": self.suffix,
            "filename": self.filename or "",
            "overrides_json": json.dumps(self.overrides, separators=(",", ":"), sort_keys=True),
            "belt_insole_place": "1" if self.belt_insole_place else "0",
            "timeout_s": str(int(self.timeout_s)),
            "model_b64": base64.b64encode(self.model_bytes or b"").decode("ascii"),
            "gcode": self.gcode or "",
            "headers_json": json.dumps(self.headers or {}, separators=(",", ":"), sort_keys=True),
            "idempotency_key": self.idempotency_key or "",
            "request_hash": self.request_hash or "",
            "attempts": str(int(self.attempts or 0)),
            "worker_id": self.worker_id or "",
            "heartbeat_at": _iso(self.heartbeat_at) or "",
            "heartbeat_epoch": str(int(self.heartbeat_at.timestamp())) if self.heartbeat_at else "0",
            "started_epoch": str(int(self.started_at.timestamp())) if self.started_at else "0",
            "exec_spent_s": str(float(self.exec_spent_s or 0)),
            "child_pid": str(int(self.child_pid)) if self.child_pid else "",
        }

    @classmethod
    def from_fields(cls, fields: dict[str, str]) -> StoredJob:
        model_b64 = fields.get("model_b64") or ""
        model = base64.b64decode(model_b64.encode("ascii")) if model_b64 else None
        headers_raw = fields.get("headers_json") or ""
        headers = json.loads(headers_raw) if headers_raw else None
        overrides_raw = fields.get("overrides_json") or "{}"
        return cls(
            job_id=fields["job_id"],
            queued_at=_parse_iso(fields.get("queued_at")) or _utcnow(),
            status=fields.get("status") or "queued",
            started_at=_parse_iso(fields.get("started_at")),
            finished_at=_parse_iso(fields.get("finished_at")),
            error=fields.get("error") or None,
            claim_token=fields.get("claim_token") or None,
            profile_id=fields.get("profile_id") or "",
            material_id=fields.get("material_id") or "",
            suffix=fields.get("suffix") or ".stl",
            filename=fields.get("filename") or None,
            overrides=json.loads(overrides_raw),
            belt_insole_place=fields.get("belt_insole_place") == "1",
            timeout_s=int(fields.get("timeout_s") or "260"),
            model_bytes=model,
            gcode=fields.get("gcode") or None,
            headers={str(key): str(value) for key, value in headers.items()} if headers else None,
            idempotency_key=fields.get("idempotency_key") or None,
            request_hash=fields.get("request_hash") or None,
            attempts=int(fields.get("attempts") or "0"),
            worker_id=fields.get("worker_id") or None,
            heartbeat_at=_parse_iso(fields.get("heartbeat_at")),
            exec_spent_s=float(fields.get("exec_spent_s") or "0"),
            child_pid=int(fields["child_pid"]) if (fields.get("child_pid") or "").isdigit() else None,
        )


@dataclass
class JobView:
    job_id: str
    status: str
    position: int | None
    queued_at: str
    started_at: str | None
    finished_at: str | None
    elapsed_s: float | None
    error: str | None
    queue_wait_s: float | None = None
    exec_s: float | None = None
    attempts: int = 0
    gcode: str | None = None
    headers: dict[str, str] | None = None

    def public(self) -> dict:
        return {
            "job_id": self.job_id,
            "status": self.status,
            "position": self.position,
            "queue_wait_s": self.queue_wait_s,
            "exec_s": self.exec_s,
            "error": self.error,
            "attempts": self.attempts,
            "queued_at": self.queued_at,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "elapsed_s": self.elapsed_s,
        }


def _timings(job: StoredJob, now: datetime) -> tuple[float, float | None, float | None]:
    """queue_wait_s, exec_s, elapsed_s.

    exec_s is time spent slicing, across attempts. queue_wait_s is the rest of
    the wall clock. elapsed_s is the current attempt only, and is null until
    that attempt has started. Those match the fields the sync-era status
    payload already returned.
    """
    current = 0.0
    if job.status == "running" and job.started_at is not None:
        current = max(0.0, (now - job.started_at).total_seconds())
    exec_total = float(job.exec_spent_s or 0) + current
    if job.started_at is None and exec_total == 0 and int(job.attempts or 0) == 0:
        exec_s: float | None = None
    else:
        exec_s = round(exec_total, 3)
    end = job.finished_at or now
    wall = max(0.0, (end - job.queued_at).total_seconds())
    executed = exec_total if exec_s is not None else 0.0
    queue_wait = round(max(0.0, wall - executed), 3)
    if job.started_at is None:
        elapsed = None
    else:
        elapsed_end = job.finished_at or now
        elapsed = round(max(0.0, (elapsed_end - job.started_at).total_seconds()), 3)
    return queue_wait, exec_s, elapsed


def _view_for(job: StoredJob, position: int | None, now: datetime | None = None) -> JobView:
    moment = now or _utcnow()
    queue_wait, exec_s, elapsed = _timings(job, moment)
    error = job.error if job.status == "failed" else None
    return JobView(
        job_id=job.job_id,
        status=job.status,
        position=position,
        queued_at=_iso(job.queued_at) or "",
        started_at=_iso(job.started_at),
        finished_at=_iso(job.finished_at),
        elapsed_s=elapsed,
        error=error,
        queue_wait_s=queue_wait,
        exec_s=exec_s,
        attempts=int(job.attempts or 0),
        gcode=job.gcode,
        headers=dict(job.headers) if job.headers is not None else None,
    )


class _Waiters:
    def __init__(self) -> None:
        self._items: list[threading.Condition] = []
        self._lock = threading.Lock()

    def add(self, cv: threading.Condition) -> None:
        with self._lock:
            if cv not in self._items:
                self._items.append(cv)

    def wake(self) -> None:
        with self._lock:
            items = list(self._items)
        for cv in items:
            with cv:
                cv.notify_all()


class JobStore:
    """accept / claim / heartbeat / update / get / result. claim is atomic on every implementation."""

    def __init__(self) -> None:
        self.retention_s = DEFAULT_RETENTION_S
        self.max_depth = queue_max_from_env()
        self.stale_s = stale_s()
        self._waiters = _Waiters()

    def add_waiter(self, cv: threading.Condition) -> None:
        self._waiters.add(cv)

    def wake(self) -> None:
        self._waiters.wake()

    def enqueue(self, job: StoredJob, local_extra: int = 0) -> int:
        raise NotImplementedError

    def accept(self, job: StoredJob, local_extra: int = 0) -> tuple[str, int, bool]:
        """Insert the job, or return the existing one when the idempotency key matches.

        The third value is True when this call created the row. A full queue raises
        QueueFull. The same key with a different request hash raises IdempotencyConflict.
        """
        raise NotImplementedError

    def claim(self, worker_id: str | None = None) -> StoredJob | None:
        """Take the oldest queued job, or return None. A job is claimed by at most one caller."""
        raise NotImplementedError

    def heartbeat(
        self,
        job_id: str,
        claim_token: str,
        worker_id: str | None = None,
        child_pid: int | None = None,
    ) -> bool:
        """Refresh a running claim. False means this worker no longer owns the job."""
        raise NotImplementedError

    def register_worker(self, worker_id: str) -> None:
        raise NotImplementedError

    def retire_worker(self, worker_id: str) -> None:
        raise NotImplementedError

    def recover_abandoned(self, *, startup: bool) -> list[tuple[str, str, int | None]]:
        """Requeue or fail running jobs whose worker is gone.

        Each item is (job_id, 'requeued'|'failed', child_pid). child_pid is the
        slice process to stop, when one was recorded. A job is requeued once.
        The next time its worker is gone, it is failed and not left running.
        """
        raise NotImplementedError

    def update(
        self,
        job_id: str,
        claim_token: str,
        *,
        status: str,
        error: str | None,
        gcode: str | None,
        headers: dict[str, str] | None,
        finished_at: datetime,
    ) -> None:
        raise NotImplementedError

    def get(self, job_id: str, local_extra: int = 0) -> JobView | None:
        raise NotImplementedError

    def result(self, job_id: str, local_extra: int = 0) -> JobView | None:
        return self.get(job_id, local_extra=local_extra)

    def oldest_queued_at(self) -> datetime | None:
        raise NotImplementedError

    def has_pending(self) -> bool:
        raise NotImplementedError

    def ids(self) -> list[str]:
        raise NotImplementedError

    def reset(self) -> None:
        raise RuntimeError("reset is only implemented for the in-memory job store")


class MemoryJobStore(JobStore):
    """Process-local FIFO. claim holds the store lock across the queued-to-running change."""

    def __init__(self) -> None:
        super().__init__()
        self._lock = threading.Lock()
        self._jobs: dict[str, StoredJob] = {}
        self._fifo: deque[str] = deque()
        self._last_queued: datetime | None = None
        self._idem: dict[str, str] = {}
        self._workers: dict[str, datetime] = {}

    def enqueue(self, job: StoredJob, local_extra: int = 0) -> int:
        _job_id, position, _created = self.accept(job, local_extra=local_extra)
        return position

    def accept(self, job: StoredJob, local_extra: int = 0) -> tuple[str, int, bool]:
        with self._lock:
            self._purge_locked()
            if job.idempotency_key:
                existing_id = self._idem.get(job.idempotency_key)
                existing = self._jobs.get(existing_id) if existing_id else None
                if existing_id and existing is None:
                    self._idem.pop(job.idempotency_key, None)
                elif existing is not None:
                    if existing.request_hash != job.request_hash:
                        raise IdempotencyConflict(existing.job_id)
                    position = self._position_locked(existing, local_extra)
                    return existing.job_id, position if position is not None else 0, False
            active = sum(1 for item in self._jobs.values() if item.status in ("queued", "running"))
            if active >= self.max_depth:
                raise QueueFull()
            job.queued_at = self._next_queued_locked()
            job.status = "queued"
            job.attempts = int(job.attempts or 0)
            self._jobs[job.job_id] = job
            self._fifo.append(job.job_id)
            if job.idempotency_key:
                self._idem[job.idempotency_key] = job.job_id
            position = self._index_locked(job.job_id) + self._running_locked() + local_extra + 1
        self.wake()
        return job.job_id, position, True

    def claim(self, worker_id: str | None = None) -> StoredJob | None:
        with self._lock:
            while self._fifo:
                job_id = self._fifo.popleft()
                job = self._jobs.get(job_id)
                if job is None or job.status != "queued":
                    continue
                now = _utcnow()
                job.status = "running"
                job.started_at = now
                job.heartbeat_at = now
                job.claim_token = uuid.uuid4().hex
                job.worker_id = worker_id
                job.attempts = int(job.attempts or 0) + 1
                return job
            return None

    def heartbeat(
        self,
        job_id: str,
        claim_token: str,
        worker_id: str | None = None,
        child_pid: int | None = None,
    ) -> bool:
        now = _utcnow()
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None or job.claim_token != claim_token or job.status != "running":
                return False
            job.heartbeat_at = now
            if worker_id:
                job.worker_id = worker_id
                self._workers[worker_id] = now
            if child_pid:
                job.child_pid = int(child_pid)
            return True

    def register_worker(self, worker_id: str) -> None:
        with self._lock:
            self._workers[worker_id] = _utcnow()

    def retire_worker(self, worker_id: str) -> None:
        with self._lock:
            self._workers.pop(worker_id, None)

    def recover_abandoned(self, *, startup: bool) -> list[tuple[str, str, int | None]]:
        now = _utcnow()
        actions: list[tuple[str, str, int | None]] = []
        with self._lock:
            for job in list(self._jobs.values()):
                if not self._is_abandoned_locked(job, now, startup):
                    continue
                child = job.child_pid
                action = self._abandon_locked(job, now)
                actions.append((job.job_id, action, child))
        if actions:
            self.wake()
        return actions

    def update(
        self,
        job_id: str,
        claim_token: str,
        *,
        status: str,
        error: str | None,
        gcode: str | None,
        headers: dict[str, str] | None,
        finished_at: datetime,
    ) -> None:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None or job.claim_token != claim_token or job.status != "running":
                raise RuntimeError(f"lost claim on slice job {job_id}")
            job.status = status
            job.error = error
            job.gcode = gcode
            job.headers = dict(headers) if headers is not None else None
            if job.started_at is not None:
                job.exec_spent_s = float(job.exec_spent_s or 0) + max(
                    0.0, (finished_at - job.started_at).total_seconds()
                )
            job.finished_at = finished_at
            job.finished_mono = time.monotonic()
            job.model_bytes = None
            job.child_pid = None

    def get(self, job_id: str, local_extra: int = 0) -> JobView | None:
        with self._lock:
            self._purge_locked()
            job = self._jobs.get(job_id)
            if job is None:
                return None
            return _view_for(job, self._position_locked(job, local_extra))

    def oldest_queued_at(self) -> datetime | None:
        with self._lock:
            for job_id in self._fifo:
                job = self._jobs.get(job_id)
                if job is not None and job.status == "queued":
                    return job.queued_at
            return None

    def has_pending(self) -> bool:
        with self._lock:
            return any(job.status in ("queued", "running") for job in self._jobs.values())

    def ids(self) -> list[str]:
        with self._lock:
            self._purge_locked()
            return list(self._jobs)

    def reset(self) -> None:
        with self._lock:
            self._jobs.clear()
            self._fifo.clear()
            self._idem.clear()
            self._last_queued = None
            self.retention_s = DEFAULT_RETENTION_S

    def _next_queued_locked(self) -> datetime:
        now = _utcnow()
        if self._last_queued is not None and now <= self._last_queued:
            now = self._last_queued + timedelta(microseconds=1)
        self._last_queued = now
        return now

    def _position_locked(self, job: StoredJob, local_extra: int) -> int | None:
        if job.status != "queued":
            return None
        return self._index_locked(job.job_id) + self._running_locked() + local_extra + 1

    def _is_abandoned_locked(self, job: StoredJob, now: datetime, startup: bool) -> bool:
        if job.status != "running":
            return False
        beat = job.heartbeat_at or job.started_at
        age = (now - beat).total_seconds() if beat is not None else self.stale_s
        stale = age >= self.stale_s
        if not startup:
            return stale
        prefix = boot_id() + ":"
        same_boot = bool(job.worker_id) and str(job.worker_id).startswith(prefix)
        registered = bool(job.worker_id) and job.worker_id in self._workers
        if not same_boot or not registered:
            return True
        return stale

    def _abandon_locked(self, job: StoredJob, now: datetime) -> str:
        if job.started_at is not None:
            job.exec_spent_s = float(job.exec_spent_s or 0) + max(0.0, (now - job.started_at).total_seconds())
        job.started_at = None
        job.claim_token = None
        job.worker_id = None
        job.heartbeat_at = None
        job.child_pid = None
        if int(job.attempts or 0) >= MAX_JOB_ATTEMPTS:
            job.status = "failed"
            job.error = ABANDONED_ERROR
            job.finished_at = now
            job.finished_mono = time.monotonic()
            job.model_bytes = None
            job.gcode = None
            job.headers = None
            return "failed"
        job.status = "queued"
        job.error = None
        job.finished_at = None
        if job.job_id not in self._fifo:
            self._fifo.appendleft(job.job_id)
        return "requeued"

    def _index_locked(self, job_id: str) -> int:
        try:
            return self._fifo.index(job_id)
        except ValueError:
            return 0

    def _running_locked(self) -> int:
        return sum(1 for job in self._jobs.values() if job.status == "running")

    def _purge_locked(self) -> None:
        now = time.monotonic()
        expired = [
            job_id
            for job_id, job in self._jobs.items()
            if job.finished_mono is not None and (now - job.finished_mono) >= self.retention_s
        ]
        for job_id in expired:
            job = self._jobs.pop(job_id)
            if job.idempotency_key:
                self._idem.pop(job.idempotency_key, None)
            job.gcode = None
            job.headers = None
            job.model_bytes = None


def _hash_key(job_id: str) -> str:
    return _HASH_PREFIX + job_id


class RedisJobStore(JobStore):
    """Shared FIFO. claim is one EVAL, so two replicas cannot pop the same id."""

    def __init__(self, url: str, client: Any = None) -> None:
        super().__init__()
        self.retention_s = retention_from_env()
        if client is None:
            try:
                import redis
            except ImportError as exc:
                raise RuntimeError("VERTEXSLICE_JOB_STORE=redis requires the redis package") from exc
            client = redis.Redis.from_url(url, decode_responses=True)
        self._client = client

    def enqueue(self, job: StoredJob, local_extra: int = 0) -> int:
        _job_id, position, _created = self.accept(job, local_extra=local_extra)
        return position

    def accept(self, job: StoredJob, local_extra: int = 0) -> tuple[str, int, bool]:
        if job.idempotency_key:
            replay = self._replay_idempotency(job, local_extra)
            if replay is not None:
                return replay
            owned = self._client.set(_IDEM_PREFIX + job.idempotency_key, job.job_id, nx=True)
            if not owned:
                replay = self._replay_idempotency(job, local_extra)
                if replay is not None:
                    return replay
                raise IdempotencyConflict(job.job_id)
        depth = int(self._client.llen(_FIFO_KEY) or 0) + int(self._client.scard(_RUNNING_KEY) or 0)
        if depth >= self.max_depth:
            if job.idempotency_key:
                self._client.delete(_IDEM_PREFIX + job.idempotency_key)
            raise QueueFull()
        try:
            position = self._push(job, local_extra)
        except Exception:
            if job.idempotency_key:
                current = self._client.get(_IDEM_PREFIX + job.idempotency_key)
                if current == job.job_id:
                    self._client.delete(_IDEM_PREFIX + job.idempotency_key)
            raise
        return job.job_id, position, True

    def _push(self, job: StoredJob, local_extra: int) -> int:
        job.queued_at = job.queued_at or _utcnow()
        job.status = "queued"
        fields = job.fields()
        args: list[str] = [job.job_id, str(int(local_extra))]
        for key, value in fields.items():
            args.append(key)
            args.append(value)
        position = self._client.eval(
            REDIS_ENQUEUE_LUA,
            3,
            _hash_key(job.job_id),
            _FIFO_KEY,
            _RUNNING_KEY,
            *args,
        )
        self.wake()
        return int(position)

    def _replay_idempotency(self, job: StoredJob, local_extra: int) -> tuple[str, int, bool] | None:
        existing_id = self._client.get(_IDEM_PREFIX + (job.idempotency_key or ""))
        if not existing_id:
            return None
        fields = None
        for _ in range(20):
            fields = self._client.hgetall(_hash_key(str(existing_id)))
            if fields:
                break
            time.sleep(0.01)
        if not fields:
            self._client.delete(_IDEM_PREFIX + (job.idempotency_key or ""))
            return None
        existing = StoredJob.from_fields(fields)
        if existing.request_hash != job.request_hash:
            raise IdempotencyConflict(existing.job_id)
        view = self.get(existing.job_id, local_extra=local_extra)
        position = view.position if view is not None and view.position is not None else 0
        return existing.job_id, position, False

    def claim(self, worker_id: str | None = None) -> StoredJob | None:
        token = uuid.uuid4().hex
        now = _utcnow()
        started = _iso(now) or ""
        epoch = str(int(now.timestamp()))
        job_id = self._client.eval(
            REDIS_CLAIM_LUA,
            2,
            _FIFO_KEY,
            _RUNNING_KEY,
            _HASH_PREFIX,
            started,
            token,
            worker_id or "",
            epoch,
        )
        if not job_id:
            return None
        fields = self._client.hgetall(_hash_key(str(job_id)))
        if not fields:
            return None
        return StoredJob.from_fields(fields)

    def heartbeat(
        self,
        job_id: str,
        claim_token: str,
        worker_id: str | None = None,
        child_pid: int | None = None,
    ) -> bool:
        now = _utcnow()
        wrote = self._client.eval(
            REDIS_HEARTBEAT_LUA,
            1,
            _hash_key(job_id),
            claim_token,
            _iso(now) or "",
            str(int(now.timestamp())),
            worker_id or "",
            str(int(child_pid)) if child_pid else "",
        )
        if int(wrote or 0) == 1 and worker_id:
            self._client.hset(_WORKERS_KEY, worker_id, str(int(now.timestamp())))
        return int(wrote or 0) == 1

    def register_worker(self, worker_id: str) -> None:
        self._client.hset(_WORKERS_KEY, worker_id, str(int(_utcnow().timestamp())))

    def retire_worker(self, worker_id: str) -> None:
        self._client.hdel(_WORKERS_KEY, worker_id)
        members = self._client.smembers(_RUNNING_KEY) or []
        for job_id in members:
            key = _hash_key(str(job_id))
            if self._client.hget(key, "worker_id") == worker_id:
                self._client.hset(key, mapping={"heartbeat_epoch": "0"})

    def recover_abandoned(self, *, startup: bool) -> list[tuple[str, str, int | None]]:
        now = _utcnow()
        now_epoch = int(now.timestamp())
        stale_before = now_epoch - int(self.stale_s)
        live_since = stale_before
        actions: list[tuple[str, str, int | None]] = []
        members = list(self._client.smembers(_RUNNING_KEY) or [])
        for job_id in members:
            job_id = str(job_id)
            fields = self._client.hgetall(_hash_key(job_id))
            if not fields:
                continue
            token = fields.get("claim_token") or ""
            result = self._client.eval(
                REDIS_ABANDON_LUA,
                4,
                _hash_key(job_id),
                _FIFO_KEY,
                _RUNNING_KEY,
                _WORKERS_KEY,
                token,
                str(stale_before),
                "1" if startup else "0",
                boot_id() + ":",
                str(MAX_JOB_ATTEMPTS),
                ABANDONED_ERROR,
                _iso(now) or "",
                str(now_epoch),
                job_id,
                str(live_since),
            )
            text = str(result or "")
            if not text:
                continue
            action, _, child = text.partition("|")
            pid = int(child) if child.isdigit() else None
            actions.append((job_id, action, pid))
        if actions:
            self.wake()
        return actions

    def update(
        self,
        job_id: str,
        claim_token: str,
        *,
        status: str,
        error: str | None,
        gcode: str | None,
        headers: dict[str, str] | None,
        finished_at: datetime,
    ) -> None:
        ttl = int(self.retention_s)
        wrote = self._client.eval(
            REDIS_UPDATE_LUA,
            2,
            _hash_key(job_id),
            _RUNNING_KEY,
            claim_token,
            status,
            error or "",
            gcode or "",
            json.dumps(headers or {}, separators=(",", ":"), sort_keys=True),
            _iso(finished_at) or "",
            job_id,
            str(ttl),
            str(int(finished_at.timestamp())),
            _IDEM_PREFIX,
        )
        if int(wrote or 0) != 1:
            raise RuntimeError(f"lost claim on slice job {job_id}")

    def get(self, job_id: str, local_extra: int = 0) -> JobView | None:
        fields = self._client.hgetall(_hash_key(job_id))
        if not fields:
            return None
        job = StoredJob.from_fields(fields)
        position = None
        if job.status == "queued":
            index = self._client.lpos(_FIFO_KEY, job_id)
            running = int(self._client.scard(_RUNNING_KEY) or 0)
            position = int(index or 0) + running + local_extra + 1
        return _view_for(job, position)

    def oldest_queued_at(self) -> datetime | None:
        job_id = self._client.lindex(_FIFO_KEY, 0)
        if not job_id:
            return None
        raw = self._client.hget(_hash_key(str(job_id)), "queued_at")
        return _parse_iso(raw if isinstance(raw, str) else None)

    def has_pending(self) -> bool:
        if int(self._client.llen(_FIFO_KEY) or 0) > 0:
            return True
        return int(self._client.scard(_RUNNING_KEY) or 0) > 0

    def ids(self) -> list[str]:
        found: list[str] = []
        for key in self._client.scan_iter(match=_HASH_PREFIX + "*", count=200):
            text = str(key)
            if text in (_FIFO_KEY, _RUNNING_KEY, _WORKERS_KEY) or text.startswith(_IDEM_PREFIX):
                continue
            found.append(text[len(_HASH_PREFIX):])
        return found


class PostgresJobStore(JobStore):
    """Shared FIFO. claim is one UPDATE ... FOR UPDATE SKIP LOCKED."""

    def __init__(self, url: str) -> None:
        super().__init__()
        self.retention_s = retention_from_env()
        self._url = url
        self._lock = threading.Lock()
        self._conn: Any = None
        self._ready = False
        self._purged_at = 0.0

    def enqueue(self, job: StoredJob, local_extra: int = 0) -> int:
        _job_id, position, _created = self.accept(job, local_extra=local_extra)
        return position

    def accept(self, job: StoredJob, local_extra: int = 0) -> tuple[str, int, bool]:
        with self._lock:
            self._ensure()
            assert self._conn is not None
            job.queued_at = _utcnow()
            job.status = "queued"
            try:
                with self._conn.transaction():
                    self._purge_tx_sometimes()
                    row = self._conn.execute(
                        POSTGRES_ACCEPT_SQL,
                        (
                            _ADVISORY_LOCK,
                            job.job_id,
                            job.queued_at,
                            job.profile_id,
                            job.material_id,
                            job.suffix,
                            job.filename,
                            json.dumps(job.overrides, separators=(",", ":"), sort_keys=True),
                            job.belt_insole_place,
                            int(job.timeout_s),
                            job.model_bytes,
                            job.idempotency_key,
                            job.request_hash,
                            int(self.max_depth),
                            int(local_extra),
                        ),
                    ).fetchone()
            except Exception as exc:
                replay = self._idempotency_replay(exc, job, local_extra)
                if replay is None:
                    raise
                result = replay
            else:
                if row is None or row[0] is None:
                    raise QueueFull()
                result = (str(row[0]), int(row[1] or 0), True)
        self.wake()
        return result

    def _purge_tx_sometimes(self) -> None:
        now = time.monotonic()
        if now - self._purged_at < 2.0:
            return
        self._purge_tx()
        self._purged_at = now

    def _idempotency_replay(
        self,
        exc: BaseException,
        job: StoredJob,
        local_extra: int,
    ) -> tuple[str, int, bool] | None:
        try:
            from psycopg.errors import UniqueViolation
        except ImportError:
            return None
        if not isinstance(exc, UniqueViolation):
            return None
        name = getattr(getattr(exc, "diag", None), "constraint_name", "") or ""
        if name != "vertexslice_slice_jobs_idempotency":
            return None
        assert self._conn is not None
        with self._conn.transaction():
            found = self._conn.execute(
                """
                SELECT job_id, request_hash, status, queued_at
                FROM vertexslice_slice_jobs
                WHERE idempotency_key = %s
                """,
                (job.idempotency_key,),
            ).fetchone()
            if found is None:
                return None
            job_id, request_hash, status, queued_at = found
            if request_hash != job.request_hash:
                raise IdempotencyConflict(str(job_id)) from exc
            if status != "queued":
                return str(job_id), 0, False
            stub = StoredJob(
                job_id=str(job_id),
                queued_at=_aware(queued_at) or _utcnow(),
                status="queued",
                profile_id=job.profile_id,
                material_id=job.material_id,
                suffix=job.suffix,
                filename=job.filename,
                overrides={},
                belt_insole_place=job.belt_insole_place,
                timeout_s=job.timeout_s,
            )
            position = self._position_tx(stub, local_extra)
        return str(job_id), int(position or 0), False

    def _position_tx(self, job: StoredJob, local_extra: int) -> int | None:
        assert self._conn is not None
        if job.status != "queued":
            return None
        ahead = self._conn.execute(
            """
            SELECT
                (SELECT COUNT(*) FROM vertexslice_slice_jobs
                 WHERE status = 'queued' AND (queued_at, job_id) <= (%s, %s))
              + (SELECT COUNT(*) FROM vertexslice_slice_jobs WHERE status = 'running')
              + %s
            """,
            (job.queued_at, job.job_id, int(local_extra)),
        ).fetchone()
        return int(ahead[0])

    def claim(self, worker_id: str | None = None) -> StoredJob | None:
        token = uuid.uuid4().hex
        started = _utcnow()
        with self._lock:
            self._ensure()
            assert self._conn is not None
            with self._conn.transaction():
                row = self._conn.execute(
                    POSTGRES_CLAIM_SQL, (started, started, token, worker_id)
                ).fetchone()
            if row is None:
                return None
            return _job_from_row(row)

    def heartbeat(
        self,
        job_id: str,
        claim_token: str,
        worker_id: str | None = None,
        child_pid: int | None = None,
    ) -> bool:
        now = _utcnow()
        with self._lock:
            self._ensure()
            assert self._conn is not None
            with self._conn.transaction():
                row = self._conn.execute(
                    """
                    UPDATE vertexslice_slice_jobs
                    SET heartbeat_at = %s,
                        worker_id = COALESCE(%s, worker_id),
                        child_pid = COALESCE(%s, child_pid)
                    WHERE job_id = %s AND claim_token = %s AND status = 'running'
                    RETURNING job_id
                    """,
                    (now, worker_id, child_pid, job_id, claim_token),
                ).fetchone()
                if row is not None and worker_id:
                    self._conn.execute(
                        """
                        INSERT INTO vertexslice_slice_workers (worker_id, boot_id, heartbeat_at)
                        VALUES (%s, %s, %s)
                        ON CONFLICT (worker_id) DO UPDATE
                        SET heartbeat_at = EXCLUDED.heartbeat_at, boot_id = EXCLUDED.boot_id
                        """,
                        (worker_id, boot_id(), now),
                    )
            return row is not None

    def register_worker(self, worker_id: str) -> None:
        now = _utcnow()
        with self._lock:
            self._ensure()
            assert self._conn is not None
            self._conn.execute(
                """
                INSERT INTO vertexslice_slice_workers (worker_id, boot_id, heartbeat_at)
                VALUES (%s, %s, %s)
                ON CONFLICT (worker_id) DO UPDATE
                SET heartbeat_at = EXCLUDED.heartbeat_at, boot_id = EXCLUDED.boot_id
                """,
                (worker_id, boot_id(), now),
            )
            self._conn.commit()

    def retire_worker(self, worker_id: str) -> None:
        with self._lock:
            self._ensure()
            assert self._conn is not None
            self._conn.execute(
                "DELETE FROM vertexslice_slice_workers WHERE worker_id = %s",
                (worker_id,),
            )
            self._conn.commit()

    def recover_abandoned(self, *, startup: bool) -> list[tuple[str, str, int | None]]:
        now = _utcnow()
        stale_before = now - timedelta(seconds=self.stale_s)
        prefix = boot_id() + ":"
        actions: list[tuple[str, str, int | None]] = []
        with self._lock:
            self._ensure()
            assert self._conn is not None
            for _ in range(1000):
                with self._conn.transaction():
                    row = self._conn.execute(
                        POSTGRES_ABANDON_SQL,
                        (
                            stale_before,
                            startup,
                            prefix,
                            boot_id(),
                            stale_before,
                            now,
                            now,
                            MAX_JOB_ATTEMPTS,
                            MAX_JOB_ATTEMPTS,
                            ABANDONED_ERROR,
                            MAX_JOB_ATTEMPTS,
                            now,
                            MAX_JOB_ATTEMPTS,
                            MAX_JOB_ATTEMPTS,
                            MAX_JOB_ATTEMPTS,
                        ),
                    ).fetchone()
                if row is None:
                    break
                job_id, status, child = row
                action = "failed" if status == "failed" else "requeued"
                pid = int(child) if child is not None else None
                actions.append((str(job_id), action, pid))
        if actions:
            self.wake()
        return actions

    def update(
        self,
        job_id: str,
        claim_token: str,
        *,
        status: str,
        error: str | None,
        gcode: str | None,
        headers: dict[str, str] | None,
        finished_at: datetime,
    ) -> None:
        with self._lock:
            self._ensure()
            assert self._conn is not None
            with self._conn.transaction():
                row = self._conn.execute(
                    """
                    UPDATE vertexslice_slice_jobs
                    SET status = %s,
                        error = %s,
                        gcode = %s,
                        headers_json = %s,
                        finished_at = %s,
                        model_bytes = NULL,
                        child_pid = NULL,
                        exec_spent_s = exec_spent_s + EXTRACT(EPOCH FROM (%s - COALESCE(started_at, %s)))
                    WHERE job_id = %s AND claim_token = %s AND status = 'running'
                    RETURNING job_id
                    """,
                    (
                        status,
                        error,
                        gcode,
                        json.dumps(headers, separators=(",", ":"), sort_keys=True) if headers is not None else None,
                        finished_at,
                        finished_at,
                        finished_at,
                        job_id,
                        claim_token,
                    ),
                ).fetchone()
            if row is None:
                raise RuntimeError(f"lost claim on slice job {job_id}")

    def get(self, job_id: str, local_extra: int = 0) -> JobView | None:
        with self._lock:
            self._ensure()
            assert self._conn is not None
            with self._conn.transaction():
                self._purge_tx()
                row = self._conn.execute(
                    f"SELECT {_JOB_COLUMNS} FROM vertexslice_slice_jobs WHERE job_id = %s",
                    (job_id,),
                ).fetchone()
                if row is None:
                    return None
                job = _job_from_row(row)
                position = self._position_tx(job, local_extra) if job.status == "queued" else None
                if job.status == "queued" and position is not None:
                    # _position_tx counts this job (<=). The public position is that count
                    # plus running jobs. It already includes this job, so do not add one.
                    pass
            return _view_for(job, position)

    def oldest_queued_at(self) -> datetime | None:
        with self._lock:
            self._ensure()
            assert self._conn is not None
            row = self._conn.execute(
                """
                SELECT queued_at FROM vertexslice_slice_jobs
                WHERE status = 'queued'
                ORDER BY queued_at, job_id
                LIMIT 1
                """
            ).fetchone()
            self._conn.commit()
            if row is None or row[0] is None:
                return None
            queued_at = row[0]
            if queued_at.tzinfo is None:
                return queued_at.replace(tzinfo=timezone.utc)
            return queued_at.astimezone(timezone.utc)

    def has_pending(self) -> bool:
        with self._lock:
            self._ensure()
            assert self._conn is not None
            row = self._conn.execute(
                "SELECT 1 FROM vertexslice_slice_jobs WHERE status IN ('queued', 'running') LIMIT 1"
            ).fetchone()
            self._conn.commit()
            return row is not None

    def ids(self) -> list[str]:
        with self._lock:
            self._ensure()
            assert self._conn is not None
            with self._conn.transaction():
                self._purge_tx()
                rows = self._conn.execute(
                    "SELECT job_id FROM vertexslice_slice_jobs ORDER BY queued_at, job_id"
                ).fetchall()
            return [row[0] for row in rows]

    def _ensure(self) -> None:
        if self._ready and self._conn is not None and not self._conn.closed:
            return
        try:
            import psycopg
        except ImportError as exc:
            raise RuntimeError("VERTEXSLICE_JOB_STORE=postgres requires the psycopg package") from exc
        self._conn = psycopg.connect(self._url)
        # API and worker processes bootstrap schema at the same time on first boot.
        with self._conn.transaction():
            self._conn.execute("SELECT pg_advisory_xact_lock(758293451)")
            self._conn.execute(_CREATE_SQL)
            for statement in _ALTER_SQL:
                self._conn.execute(statement)
            self._conn.execute(_CREATE_INDEX_SQL)
            self._conn.execute(_IDEMPOTENCY_INDEX_SQL)
            self._conn.execute(_WORKERS_SQL)
        self._ready = True

    def _purge_tx(self) -> None:
        assert self._conn is not None
        cutoff = _utcnow() - timedelta(seconds=self.retention_s)
        self._conn.execute(
            """
            DELETE FROM vertexslice_slice_jobs
            WHERE finished_at IS NOT NULL AND finished_at <= %s
            """,
            (cutoff,),
        )


def _aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _job_from_row(row: tuple) -> StoredJob:
    (
        job_id, status, queued_at, started_at, finished_at, error, claim_token,
        profile_id, material_id, suffix, filename, overrides_json, belt, timeout_s,
        model_bytes, gcode, headers_json,
    ) = row[:17]
    extra = list(row[17:]) + [None] * 7
    idempotency_key, request_hash, attempts, worker_id, heartbeat_at, exec_spent_s, child_pid = extra[:7]
    if isinstance(model_bytes, memoryview):
        model_bytes = bytes(model_bytes)
    headers = json.loads(headers_json) if headers_json else None
    return StoredJob(
        job_id=job_id,
        queued_at=_aware(queued_at) or _utcnow(),
        status=status,
        started_at=_aware(started_at),
        finished_at=_aware(finished_at),
        error=error,
        claim_token=claim_token,
        profile_id=profile_id,
        material_id=material_id,
        suffix=suffix,
        filename=filename,
        overrides=json.loads(overrides_json or "{}"),
        belt_insole_place=bool(belt),
        timeout_s=int(timeout_s),
        model_bytes=model_bytes,
        gcode=gcode,
        headers={str(key): str(value) for key, value in headers.items()} if headers else None,
        idempotency_key=idempotency_key or None,
        request_hash=request_hash or None,
        attempts=int(attempts or 0),
        worker_id=worker_id or None,
        heartbeat_at=_aware(heartbeat_at) if isinstance(heartbeat_at, datetime) else _parse_iso(heartbeat_at) if isinstance(heartbeat_at, str) else None,
        exec_spent_s=float(exec_spent_s or 0),
        child_pid=int(child_pid) if child_pid not in (None, "") else None,
    )


def job_store_from_env() -> JobStore:
    """memory (default), redis, or postgres. The shared stores are not contacted in memory mode."""
    kind = os.environ.get("VERTEXSLICE_JOB_STORE", "memory").strip().lower() or "memory"
    if kind == "memory":
        store: JobStore = MemoryJobStore()
        store.retention_s = retention_from_env()
        return store
    if kind == "redis":
        url = os.environ.get("VERTEXSLICE_REDIS_URL", "").strip()
        if not url:
            raise RuntimeError("VERTEXSLICE_JOB_STORE=redis requires VERTEXSLICE_REDIS_URL")
        return RedisJobStore(url)
    if kind == "postgres":
        url = os.environ.get("VERTEXSLICE_JOB_DATABASE_URL", "").strip()
        if not url:
            raise RuntimeError("VERTEXSLICE_JOB_STORE=postgres requires VERTEXSLICE_JOB_DATABASE_URL")
        return PostgresJobStore(url)
    raise RuntimeError(
        f"Unknown VERTEXSLICE_JOB_STORE={kind!r}. Use memory, redis, or postgres."
    )
