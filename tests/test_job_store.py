"""Job store: one claim per job, memory by default, redis and postgres selected by env.

No Redis or Postgres server is started. The Redis class is exercised with an
in-process client whose EVAL holds one lock, which is the same atomic boundary
the Lua script has on a real server.
"""
from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
import unittest
from datetime import datetime, timezone
from unittest import mock

from server.job_store import (
    ABANDONED_ERROR,
    DEFAULT_JOB_EXEC_TIMEOUT_S,
    DEFAULT_SLICE_WORKERS,
    MAX_JOB_ATTEMPTS,
    POSTGRES_ABANDON_SQL,
    POSTGRES_CLAIM_SQL,
    REDIS_ABANDON_LUA,
    REDIS_CLAIM_LUA,
    REDIS_ENQUEUE_LUA,
    REDIS_HEARTBEAT_LUA,
    REDIS_UPDATE_LUA,
    IdempotencyConflict,
    MemoryJobStore,
    PostgresJobStore,
    QueueFull,
    RedisJobStore,
    StoredJob,
    boot_id,
    job_store_from_env,
    retention_from_env,
    slice_workers_from_env,
)
from server.jobs import PreparedSlice, SliceJobQueue


def _stored(job_id: str, payload: bytes) -> StoredJob:
    return StoredJob(
        job_id=job_id,
        queued_at=datetime.now(timezone.utc),
        profile_id="apex-v2-insole-95a",
        material_id="apex_core",
        suffix=".stl",
        filename=f"{job_id}.stl",
        overrides={"wall_loops": 2},
        belt_insole_place=True,
        timeout_s=260,
        model_bytes=payload,
    )


def _prepared(payload: bytes) -> PreparedSlice:
    return PreparedSlice(
        model_bytes=payload,
        suffix=".stl",
        filename="m.stl",
        profile_id="apex-v2-insole-95a",
        material_id="apex_core",
        profile=object(),
        overrides={"wall_loops": 2},
        belt_insole_place=True,
        timeout_s=260,
    )


def _prepare(stored: StoredJob) -> PreparedSlice:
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


class FakeRedis:
    """Just enough Redis for the three job scripts. Each EVAL is one critical section."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.hashes: dict[str, dict[str, str]] = {}
        self.lists: dict[str, list[str]] = {}
        self.sets: dict[str, set[str]] = {}
        self.strings: dict[str, str] = {}
        self.claim_evals = 0

    def eval(self, script: str, numkeys: int, *values: str):
        keys = list(values[:numkeys])
        argv = list(values[numkeys:])
        with self._lock:
            if script == REDIS_ENQUEUE_LUA:
                return self._enqueue(keys, argv)
            if script == REDIS_CLAIM_LUA:
                self.claim_evals += 1
                return self._claim(keys, argv)
            if script == REDIS_UPDATE_LUA:
                return self._update(keys, argv)
            if script == REDIS_HEARTBEAT_LUA:
                return self._heartbeat(keys, argv)
            if script == REDIS_ABANDON_LUA:
                return self._abandon(keys, argv)
        raise AssertionError("unexpected Redis script")

    def set(self, key: str, value: str, nx: bool = False):
        with self._lock:
            if nx and key in self.strings:
                return None
            self.strings[key] = value
            return True

    def get(self, key: str):
        with self._lock:
            return self.strings.get(key)

    def delete(self, key: str) -> None:
        with self._lock:
            self.strings.pop(key, None)

    def hset(self, key: str, field: str | None = None, value: str | None = None, mapping: dict | None = None):
        with self._lock:
            bucket = self.hashes.setdefault(key, {})
            if mapping:
                bucket.update({str(k): str(v) for k, v in mapping.items()})
            elif field is not None:
                bucket[field] = "" if value is None else str(value)
            return 1

    def hdel(self, key: str, field: str) -> None:
        with self._lock:
            self.hashes.get(key, {}).pop(field, None)

    def smembers(self, key: str) -> set[str]:
        with self._lock:
            return set(self.sets.get(key, set()))

    def hgetall(self, key: str) -> dict[str, str]:
        with self._lock:
            return dict(self.hashes.get(key, {}))

    def hget(self, key: str, field: str) -> str | None:
        with self._lock:
            return self.hashes.get(key, {}).get(field)

    def lpos(self, key: str, value: str) -> int | None:
        with self._lock:
            try:
                return self.lists.get(key, []).index(value)
            except ValueError:
                return None

    def llen(self, key: str) -> int:
        with self._lock:
            return len(self.lists.get(key, []))

    def lindex(self, key: str, index: int) -> str | None:
        with self._lock:
            items = self.lists.get(key, [])
            if index < 0 or index >= len(items):
                return None
            return items[index]

    def scard(self, key: str) -> int:
        with self._lock:
            return len(self.sets.get(key, set()))

    def _enqueue(self, keys: list[str], argv: list[str]) -> int:
        hash_key, fifo, running = keys
        job_id = argv[0]
        extra = int(argv[1])
        fields: dict[str, str] = {}
        for index in range(2, len(argv), 2):
            fields[argv[index]] = argv[index + 1]
        self.hashes[hash_key] = fields
        self.lists.setdefault(fifo, []).append(job_id)
        running_n = len(self.sets.get(running, set()))
        return len(self.lists[fifo]) + running_n + extra

    def _claim(self, keys: list[str], argv: list[str]) -> str:
        fifo, running = keys
        prefix, started, token, worker_id, epoch = argv
        items = self.lists.setdefault(fifo, [])
        if not items:
            return ""
        job_id = items.pop(0)
        fields = self.hashes.get(prefix + job_id)
        if fields is None or fields.get("status") != "queued":
            return ""
        fields["status"] = "running"
        fields["started_at"] = started
        fields["claim_token"] = token
        fields["worker_id"] = worker_id
        fields["heartbeat_at"] = started
        fields["heartbeat_epoch"] = epoch
        fields["started_epoch"] = epoch
        fields["attempts"] = str(int(fields.get("attempts") or "0") + 1)
        self.sets.setdefault(running, set()).add(job_id)
        return job_id

    def _update(self, keys: list[str], argv: list[str]) -> int:
        hash_key, running = keys
        token, status, error, gcode, headers_json, finished_at, job_id, _ttl, finished_epoch, _idem = argv
        fields = self.hashes.get(hash_key)
        if fields is None or fields.get("claim_token") != token or fields.get("status") != "running":
            return 0
        started = float(fields.get("started_epoch") or "0")
        spent = float(fields.get("exec_spent_s") or "0")
        finished = float(finished_epoch or "0")
        if started > 0 and finished > 0:
            spent += max(0.0, finished - started)
        fields["exec_spent_s"] = str(spent)
        fields["status"] = status
        fields["error"] = error
        fields["gcode"] = gcode
        fields["headers_json"] = headers_json
        fields["finished_at"] = finished_at
        fields.pop("model_b64", None)
        self.sets.get(running, set()).discard(job_id)
        return 1

    def _heartbeat(self, keys: list[str], argv: list[str]) -> int:
        fields = self.hashes.get(keys[0])
        token, started, epoch, worker_id, child = argv
        if fields is None or fields.get("claim_token") != token or fields.get("status") != "running":
            return 0
        fields["heartbeat_at"] = started
        fields["heartbeat_epoch"] = epoch
        fields["worker_id"] = worker_id
        if child:
            fields["child_pid"] = child
        return 1

    def _abandon(self, keys: list[str], argv: list[str]) -> str:
        hash_key, fifo, running, _workers = keys
        token, stale_before, startup, prefix, max_attempts, error, now_iso, now_epoch, job_id, live_since = argv
        fields = self.hashes.get(hash_key)
        if fields is None or fields.get("status") != "running" or fields.get("claim_token") != token:
            return ""
        hb = float(fields.get("heartbeat_epoch") or "0")
        worker = fields.get("worker_id") or ""
        stale = hb <= float(stale_before)
        registered = self.hashes.get(_workers, {}).get(worker)
        same = bool(worker) and worker.startswith(prefix)
        live = same and registered is not None and float(registered) >= float(live_since)
        foreign = startup == "1" and not live
        if not stale and not foreign:
            return ""
        started = float(fields.get("started_epoch") or "0")
        spent = float(fields.get("exec_spent_s") or "0")
        if started > 0:
            spent += max(0.0, float(now_epoch) - started)
        child = fields.get("child_pid") or ""
        fields["exec_spent_s"] = str(spent)
        fields["started_at"] = ""
        fields["started_epoch"] = ""
        fields["claim_token"] = ""
        fields["worker_id"] = ""
        fields["heartbeat_at"] = ""
        fields["heartbeat_epoch"] = ""
        fields["child_pid"] = ""
        self.sets.get(running, set()).discard(job_id)
        if int(fields.get("attempts") or "0") >= int(max_attempts):
            fields["status"] = "failed"
            fields["error"] = error
            fields["finished_at"] = now_iso
            fields["gcode"] = ""
            fields.pop("model_b64", None)
            return "failed|" + child
        fields["status"] = "queued"
        fields["error"] = ""
        fields["finished_at"] = ""
        self.lists.setdefault(fifo, []).insert(0, job_id)
        return "requeued|" + child


class JobStoreTests(unittest.TestCase):
    def test_default_store_is_memory_and_shared_stores_need_a_url(self):
        from server.app import slice_queue

        self.assertIsInstance(slice_queue.store, MemoryJobStore)
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("VERTEXSLICE_JOB_STORE", None)
            self.assertIsInstance(job_store_from_env(), MemoryJobStore)
        with mock.patch.dict(os.environ, {"VERTEXSLICE_JOB_STORE": "redis"}, clear=False):
            os.environ.pop("VERTEXSLICE_REDIS_URL", None)
            with self.assertRaises(RuntimeError) as raised:
                job_store_from_env()
            self.assertIn("VERTEXSLICE_REDIS_URL", str(raised.exception))
        with mock.patch.dict(os.environ, {"VERTEXSLICE_JOB_STORE": "postgres"}, clear=False):
            os.environ.pop("VERTEXSLICE_JOB_DATABASE_URL", None)
            with self.assertRaises(RuntimeError) as raised:
                job_store_from_env()
            self.assertIn("VERTEXSLICE_JOB_DATABASE_URL", str(raised.exception))
        with mock.patch.dict(os.environ, {"VERTEXSLICE_JOB_STORE": "sqlite"}, clear=False):
            with self.assertRaises(RuntimeError):
                job_store_from_env()

    def test_retention_env_cannot_drop_finished_jobs_before_one_hour(self):
        with mock.patch.dict(os.environ, {"VERTEXSLICE_JOB_RETENTION_S": "10"}, clear=False):
            self.assertEqual(retention_from_env(), 3600)
        with mock.patch.dict(os.environ, {"VERTEXSLICE_JOB_RETENTION_S": "7200"}, clear=False):
            self.assertEqual(retention_from_env(), 7200)

    def test_memory_claims_are_exclusive_and_fifo(self):
        ordered = MemoryJobStore()
        fifo_ids = [f"f{index:02d}" for index in range(5)]
        for job_id in fifo_ids:
            ordered.enqueue(_stored(job_id, job_id.encode()), local_extra=0)
        claimed = []
        while True:
            job = ordered.claim()
            if job is None:
                break
            claimed.append(job.job_id)
        self.assertEqual(claimed, fifo_ids)

        store = MemoryJobStore()
        other = MemoryJobStore()
        ids = [f"{index:02d}" for index in range(40)]
        for job_id in ids:
            store.enqueue(_stored(job_id, job_id.encode()), local_extra=0)
        self.assertIsNone(other.claim())
        found: list[str] = []
        lock = threading.Lock()

        def take() -> None:
            while True:
                job = store.claim()
                if job is None:
                    return
                with lock:
                    found.append(job.job_id)

        threads = [threading.Thread(target=take) for _ in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(5)
            self.assertFalse(thread.is_alive())
        self.assertEqual(sorted(found), ids)
        self.assertEqual(len(found), len(set(found)))

    def test_claim_commands_are_single_atomic_steps(self):
        self.assertIn("FOR UPDATE SKIP LOCKED", POSTGRES_CLAIM_SQL)
        self.assertNotIn(";", POSTGRES_CLAIM_SQL)
        self.assertTrue(POSTGRES_CLAIM_SQL.lstrip().startswith("UPDATE"))
        self.assertEqual(POSTGRES_CLAIM_SQL.count("FOR UPDATE"), 1)
        self.assertEqual(REDIS_CLAIM_LUA.count("LPOP"), 1)
        self.assertIn("HSET", REDIS_CLAIM_LUA)
        self.assertIn("SADD", REDIS_CLAIM_LUA)
        source = RedisJobStore.claim.__doc__
        self.assertIsNone(source)
        import inspect

        body = inspect.getsource(RedisJobStore.claim)
        self.assertEqual(body.count(".eval("), 1)
        self.assertIn("REDIS_CLAIM_LUA", body)

    def test_two_workers_share_memory_without_slicing_twice(self):
        self._two_workers(MemoryJobStore())

    def test_two_workers_share_one_redis_claim_script(self):
        client = FakeRedis()
        store = RedisJobStore("redis://not-contacted/0", client=client)
        self._two_workers(store)
        self.assertGreaterEqual(client.claim_evals, 2)
        with self.assertRaises(RuntimeError):
            store.reset()

    def _two_workers(self, store) -> None:
        hold = threading.Event()
        seen: list[bytes] = []
        idents: set[int] = set()
        lock = threading.Lock()

        def runner(prepared: PreparedSlice):
            with lock:
                seen.append(bytes(prepared.model_bytes))
                idents.add(threading.get_ident())
            if not hold.wait(5):
                raise RuntimeError("second worker did not reach the slice")
            return ";shared\n", {"X-Profile-Id": prepared.profile_id}

        first = SliceJobQueue(runner, _prepare, store, workers=1)
        second = SliceJobQueue(runner, _prepare, store, workers=1)
        first.start()
        second.start()
        try:
            first.enqueue(_prepared(b"a"), "job-a")
            first.enqueue(_prepared(b"b"), "job-b")
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline and len(seen) < 2:
                time.sleep(0.02)
            self.assertEqual(sorted(seen), [b"a", b"b"])
            self.assertEqual(len(idents), 2, "both workers should claim a different job")
        finally:
            hold.set()
        self.assertTrue(first.wait_idle(5))
        for job_id in ("job-a", "job-b"):
            view = store.result(job_id)
            self.assertIsNotNone(view)
            assert view is not None
            self.assertEqual(view.status, "succeeded", view.error)
            self.assertEqual(view.gcode, ";shared\n")
            self.assertEqual(view.headers["X-Profile-Id"], "apex-v2-insole-95a")
            again = store.claim()
            self.assertIsNone(again)

    def test_same_idempotency_key_is_one_job_and_a_full_queue_rejects_a_new_one(self):
        store = MemoryJobStore()
        store.max_depth = 1
        first = _stored("a", b"one")
        first.idempotency_key = "k"
        first.request_hash = "h1"
        job_id, position, created = store.accept(first)
        self.assertTrue(created)
        self.assertEqual((job_id, position), ("a", 1))
        again = _stored("b", b"one")
        again.idempotency_key = "k"
        again.request_hash = "h1"
        replay_id, _pos, created = store.accept(again)
        self.assertFalse(created)
        self.assertEqual(replay_id, "a")
        other = _stored("c", b"two")
        other.idempotency_key = "k"
        other.request_hash = "h2"
        with self.assertRaises(IdempotencyConflict):
            store.accept(other)
        fresh = _stored("d", b"three")
        fresh.request_hash = "h3"
        with self.assertRaises(QueueFull) as raised:
            store.accept(fresh)
        self.assertGreaterEqual(raised.exception.retry_after_s, 1)
        self.assertEqual(store.ids(), ["a"])

    def test_abandoned_job_is_requeued_once_then_failed(self):
        store = MemoryJobStore()
        store.enqueue(_stored("job", b"mesh"))
        worker = f"{boot_id()}:{os.getpid()}:7"
        store.register_worker(worker)
        claimed = store.claim(worker)
        self.assertIsNotNone(claimed)
        self.assertEqual(store.recover_abandoned(startup=True), [])
        self.assertEqual(store.get("job").status, "running")
        store.retire_worker(worker)
        actions = store.recover_abandoned(startup=True)
        self.assertEqual(actions[0][1], "requeued")
        self.assertEqual(store.get("job").status, "queued")
        self.assertEqual(store.get("job").attempts, 1)
        again = store.claim("also-dead")
        self.assertEqual(again.attempts, MAX_JOB_ATTEMPTS)
        failed = store.recover_abandoned(startup=True)
        self.assertEqual(failed[0][1], "failed")
        view = store.get("job")
        self.assertEqual(view.status, "failed")
        self.assertEqual(view.error, ABANDONED_ERROR)
        self.assertIsNone(store.claim())

    def test_restarted_queue_finishes_the_abandoned_job_and_stops_its_child(self):
        from server.jobs import kill_recorded_child

        store = MemoryJobStore()
        store.enqueue(_stored("job", b"mesh"))
        claimed = store.claim("previous-boot:9:0")
        child = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(30)"],
            start_new_session=True,
        )
        claimed.child_pid = child.pid
        try:
            ran: list[bytes] = []

            def runner(prepared: PreparedSlice):
                ran.append(bytes(prepared.model_bytes))
                return ";recovered\n", {"X-Profile-Id": prepared.profile_id}

            queue = SliceJobQueue(runner, _prepare, store, workers=1)
            queue.start()
            self.assertTrue(queue.wait_idle(5), "abandoned job did not finish")
            view = store.result("job")
            self.assertIsNotNone(view)
            assert view is not None
            self.assertEqual(view.status, "succeeded", view.error)
            self.assertEqual(view.gcode, ";recovered\n")
            self.assertEqual(view.attempts, 2)
            self.assertEqual(ran, [b"mesh"])
            self.assertIsNotNone(child.poll(), "recovery left the dead worker's slice process running")
        finally:
            if child.poll() is None:
                kill_recorded_child(child.pid)
                child.wait(timeout=2)

    def test_queue_wait_is_not_execution_time(self):
        store = MemoryJobStore()
        store.enqueue(_stored("job", b"mesh"))
        claimed = store.claim("worker")
        assert claimed is not None and claimed.started_at is not None
        store.update(
            claimed.job_id,
            claimed.claim_token,
            status="succeeded",
            error=None,
            gcode=";ok\n",
            headers={"X-Profile-Id": "p"},
            finished_at=claimed.started_at,
        )
        view = store.get("job")
        assert view is not None
        self.assertEqual(view.exec_s, 0.0)
        self.assertEqual(view.elapsed_s, 0.0)
        self.assertIsNotNone(view.queue_wait_s)
        self.assertEqual(view.attempts, 1)

    def test_worker_default_matches_the_eight_gigabyte_budget(self):
        self.assertEqual(DEFAULT_SLICE_WORKERS, 2)
        self.assertEqual(DEFAULT_JOB_EXEC_TIMEOUT_S, 415)
        self.assertEqual(MAX_JOB_ATTEMPTS, 2)
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("VERTEXSLICE_SLICE_WORKERS", None)
            self.assertEqual(slice_workers_from_env(), 2)
        self.assertIn("FOR UPDATE SKIP LOCKED", POSTGRES_ABANDON_SQL)
        self.assertNotIn(";", POSTGRES_ABANDON_SQL)
        self.assertIn("attempts", POSTGRES_ABANDON_SQL)
        self.assertIn("failed", POSTGRES_ABANDON_SQL)
        self.assertIn("queued", POSTGRES_ABANDON_SQL)

    def test_postgres_idempotency_claim_and_recovery(self):
        url = os.environ.get("VERTEXSLICE_TEST_DATABASE_URL", "").strip()
        if not url:
            self.skipTest("VERTEXSLICE_TEST_DATABASE_URL is not set")
        store = PostgresJobStore(url)
        other = PostgresJobStore(url)
        store._ensure()
        assert store._conn is not None
        store._conn.execute("DELETE FROM vertexslice_slice_jobs")
        store._conn.execute("DELETE FROM vertexslice_slice_workers")
        store._conn.commit()
        try:
            first = _stored("pg-a", b"alpha")
            first.idempotency_key = "11111111-1111-1111-1111-111111111111"
            first.request_hash = "same"
            created_id, position, created = store.accept(first)
            self.assertTrue(created)
            self.assertEqual(position, 1)
            replay = _stored("pg-b", b"alpha")
            replay.idempotency_key = first.idempotency_key
            replay.request_hash = "same"
            replay_id, _pos, created = other.accept(replay)
            self.assertFalse(created)
            self.assertEqual(replay_id, created_id)
            clash = _stored("pg-clash", b"other")
            clash.idempotency_key = first.idempotency_key
            clash.request_hash = "other"
            with self.assertRaises(IdempotencyConflict):
                store.accept(clash)
            second = _stored("pg-c", b"beta")
            second.request_hash = "beta"
            store.accept(second)
            left_worker = f"{boot_id()}:{os.getpid()}:1"
            right_worker = f"{boot_id()}:{os.getpid()}:2"
            store.register_worker(left_worker)
            store.register_worker(right_worker)
            left = store.claim(left_worker)
            right = other.claim(right_worker)
            self.assertIsNotNone(left)
            self.assertIsNotNone(right)
            assert left is not None and right is not None
            self.assertNotEqual(left.job_id, right.job_id)
            self.assertIsNone(store.claim("nobody"))
            store.retire_worker(left_worker)
            actions = store.recover_abandoned(startup=True)
            recovered = {job_id: action for job_id, action, _pid in actions}
            self.assertEqual(recovered.get(left.job_id), "requeued")
            self.assertNotIn(right.job_id, recovered)
            again = other.claim("previous-boot:4:0")
            self.assertIsNotNone(again)
            assert again is not None
            self.assertEqual(again.job_id, left.job_id)
            self.assertEqual(again.attempts, 2)
            failed = store.recover_abandoned(startup=True)
            failed_ids = {job_id: action for job_id, action, _pid in failed}
            self.assertEqual(failed_ids.get(left.job_id), "failed")
            view = store.get(left.job_id)
            assert view is not None
            self.assertEqual(view.status, "failed")
            self.assertIn("queued again once", view.error or "")
        finally:
            store._conn.execute("DELETE FROM vertexslice_slice_jobs")
            store._conn.execute("DELETE FROM vertexslice_slice_workers")
            store._conn.commit()
            store._conn.close()
            if other._conn is not None:
                other._conn.close()


if __name__ == "__main__":
    unittest.main()
