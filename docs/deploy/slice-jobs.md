# Slice jobs

`POST /v1/slice` is unchanged. It still waits for the slice and still uses the 260s cap in `server/app.py`.

`POST /v1/slice/jobs` accepts the same multipart body plus an `Idempotency-Key` UUID. The response is the job id, `queued`, and the queue position. It does not wait for G-code. Poll `GET /v1/slice/jobs/{id}` and download `GET /v1/slice/jobs/{id}/result`.

A full queue returns 429 with `Retry-After`. The same idempotency key and the same request return the existing job (200). The same key with a different request returns 409.

## Store

Production uses Postgres. Redis implements the same contract, but a volatile Redis loses the queue on restart. The default store is process-local memory, which is what the unit tests use and what a process without the env below falls back to. Memory mode is not durable: the supervisor logs that and execs uvicorn with in-process workers.

| Variable | Production value |
| --- | --- |
| `VERTEXSLICE_JOB_STORE` | `postgres` |
| `VERTEXSLICE_JOB_DATABASE_URL` | Railway Postgres `DATABASE_URL` |

The API process and the worker processes must share that URL. One replica is enough. Do not run a second replica against a memory store.

Finished rows, including G-code, are deleted after `VERTEXSLICE_JOB_RETENTION_S` (default and floor 3600 seconds). Model bytes are cleared when the job succeeds or fails for the last time. Each attempt uses its own directory under `/tmp/vertexslice-jobs` and that directory is removed when the attempt returns. A worker killed with SIGKILL can leave that directory until the next worker sweeps files older than the execution limit plus 60 seconds.

## Workers and limits

Railway is one 8 vCPU / 8 GB replica. The defaults match that machine, not a bigger one.

| Knob | Default | Why |
| --- | --- | --- |
| `VERTEXSLICE_SLICE_WORKERS` | 2 | Two 3 GB jobs fit in 8 GB and leave about 2 GB for the API and the OS. Four concurrent slices would not. |
| `VERTEXSLICE_JOB_MEMORY_MB` | 3072 | Parent RSS of the job process tree. This is not `RLIMIT_AS`. |
| CPU set | 4 cores per job on 8 vCPU | `cpuset_for` splits `os.cpu_count()` across the worker slots. On the Railway 8 vCPU host that is 4 and 4. |
| `VERTEXSLICE_JOB_QUEUE_MAX` | 128 | 100 simultaneous accepts fit. The 101st past the cap is a 429. |
| `VERTEXSLICE_JOB_HEARTBEAT_S` | 5 | |
| `VERTEXSLICE_JOB_STALE_S` | 30 | A live worker that stops heartbeating is treated as dead. A new boot id recovers immediately. |
| Attempts | 2 | Requeue once, then fail with an explicit error. The job is not dropped. |

`python -m server.jobs --serve` starts the API with `VERTEXSLICE_CLAIM_JOBS=0` and one worker process per slot. The API serves `/v1/slice` and the job routes. It does not claim queued jobs. Each job is `python -m server.jobs --run-once` in its own session. If a worker process exits, the supervisor requeues that worker's running job and starts a replacement.

## Execution limit

ApexLight on the production image was measured at about 166s with no queue, about 160s of that in the Python belt post-process. The jobs path uses `int(166 * 2.5) = 415` seconds (`VERTEXSLICE_JOB_EXEC_TIMEOUT_S`). Queue wait is not part of that limit. `queue_wait_s` and `exec_s` are separate fields on the status payload.

The 260s cap stays on `/v1/slice` only. Both paths call `run_prepared_slice`. The timeout is the subprocess kill timer. A slice that finishes under both caps is the same G-code. This change does not alter geometry, profiles, or the slicer.

Do not set `VERTEXSLICE_SLICE_DRILL` on Railway. `--serve` refuses to start when that variable is `1` unless `VERTEXSLICE_ALLOW_DRILL=1`. Drill is the local load script only.

## Deploy

This branch was not deployed. Do these steps in order. Setting the new start command before the database env makes the process fall back to memory mode.

1. Add a Postgres plugin on the VertexSlice Railway service. Leave the service at one replica, 8 vCPU / 8 GB.
2. Set `VERTEXSLICE_JOB_STORE=postgres`.
3. Set `VERTEXSLICE_JOB_DATABASE_URL` to that plugin's `DATABASE_URL` (Railway reference `${{Postgres.DATABASE_URL}}` when the plugin is named Postgres). Do not commit the URL.
4. Leave the optional knobs unset unless you are changing the budget above. Do not set `VERTEXSLICE_SLICE_DRILL`.
5. Deploy this revision. The start command in `railway.json` and `Dockerfile.server` is `python -m server.jobs --serve`. If the service has a dashboard start-command override, set that override to the same command. The health check stays `GET /health`.
6. Confirm the log line `postgres job store, 2 worker processes, exec limit 415s, 3072 MB per job`. A line that says jobs are not durable means the store env was not visible to the process.

Rollback is the previous deployment. Its start command is `uvicorn server.app:app --host 0.0.0.0 --port $PORT`. Rolling back the image without rolling back that command will not boot the old process. Do not point the old image at this Postgres schema and expect it to migrate backwards.

## Local checks

Unit tests (no slicer):

```bash
VERTEXSLICE_JOB_INPROCESS=1 python3 -m unittest tests.test_job_store tests.test_slice_jobs
```

Postgres recovery is included when `VERTEXSLICE_TEST_DATABASE_URL` is set.

Load and crash drill (no slicer, needs Postgres):

```bash
VERTEXSLICE_TEST_DATABASE_URL=... python3 tests/load_chaos_slice_jobs.py
```

That script submits 100 jobs at once, repeats one idempotency key, and SIGKILLs the worker whose child is the running job. Drill RSS is Python, not orca-slicer.

Real-slicer load regression (PR #65 VM proof — production Dockerfile, orca-slicer, Postgres):

```bash
# After: docker build -f Dockerfile.server --build-arg SKIP_DOCKER_SLICE_PROOF=1 -t vertexslice:pr-f91b9f14 .
# and the same at main 97f117af as vertexslice:main-97f117af
./scripts/run_loadtest_jobs_stack.sh
```

`scripts/loadtest_jobs.py` is the collector; results land in `docs/loadtest/2026-12-03-pr65-loadtest.md` by default. See that file for counts, timings, sha256 pairs, and gaps (Railway, Vercel edge, OrthoCAD client).

One local drill on this VM (4 CPUs, Postgres on localhost, drill sleep instead of orca-slicer):

| check | result |
| --- | --- |
| ack p50 / p99 / max | 0.060 s / 0.079 s / 0.090 s |
| queue_wait p50 / p99 | 12.572 s / 24.891 s |
| exec p50 / p99 | 0.505 s / 0.513 s |
| completions / failures / lost | 100 / 0 / 0 |
| peak RSS | 298 MB |
| lost acceptance response | same job id, one execution |
| worker SIGKILL mid-job | requeued, attempts 2, then succeeded, one execution |

The queue wait is process startup under two workers. The 0.05 s drill sleep is inside exec. Ack is the server response with 100 requests in flight.

## Untested on a live Railway slice

- ApexCore and ApexLight meshes were not sliced in this environment. There is no orca-slicer binary here. Byte identity is the shared `run_prepared_slice` path plus a patched `slice_stl` test: the jobs path passes 415s and `/v1/slice` passes 260s, and a slice that finishes does not depend on that timer.
- Real per-job RSS of orca-slicer plus the belt post-process was not measured. 3072 MB is the budget that fits two jobs in 8 GB, not a measured peak.
- Customer auth, regional-hardness, and token charging live in OrthoCAD. This service still applies the same API key and the same profile and material checks as `/v1/slice`. One idempotency key cannot create two jobs.
- No Railway env change and no deploy were made from this branch.
