#!/usr/bin/env python3
"""Local load and crash drill for POST /v1/slice/jobs.

Not a unit test and not an orca-slicer run. VERTEXSLICE_SLICE_DRILL makes each
job sleep and return a fixed G-code line. This exercises the real HTTP
contract, Postgres, process isolation, a lost acceptance response, and a
worker killed mid-job.

Requires VERTEXSLICE_JOB_DATABASE_URL or VERTEXSLICE_TEST_DATABASE_URL.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import signal
import subprocess
import sys
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import httpx

REPO = Path(__file__).resolve().parents[1]
PROFILE = "apex-v2-insole-95a"
PORT = os.environ.get("VERTEXSLICE_CHAOS_PORT", "8765")
BASE = f"http://127.0.0.1:{PORT}"
N_JOBS = 100
DRILL_GCODE = f";drill {PROFILE}\n".encode()


def percentile(values: list[float], pct: float) -> float:
    if not values:
        return float("nan")
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    rank = (len(ordered) - 1) * (pct / 100.0)
    low = math.floor(rank)
    high = math.ceil(rank)
    if low == high:
        return ordered[low]
    weight = rank - low
    return ordered[low] * (1.0 - weight) + ordered[high] * weight


def database_url() -> str:
    url = os.environ.get("VERTEXSLICE_JOB_DATABASE_URL", "").strip()
    if not url:
        url = os.environ.get("VERTEXSLICE_TEST_DATABASE_URL", "").strip()
    if not url:
        raise SystemExit("set VERTEXSLICE_JOB_DATABASE_URL or VERTEXSLICE_TEST_DATABASE_URL")
    return url


def clear_jobs(url: str) -> None:
    import psycopg

    with psycopg.connect(url) as conn:
        row = conn.execute(
            """
            SELECT 1 FROM information_schema.columns
            WHERE table_name = 'vertexslice_slice_jobs' AND column_name = 'status'
            """
        ).fetchone()
        if row is not None:
            conn.execute("DELETE FROM vertexslice_slice_jobs")
        workers = conn.execute(
            """
            SELECT 1 FROM information_schema.tables
            WHERE table_name = 'vertexslice_slice_workers'
            """
        ).fetchone()
        if workers is not None:
            conn.execute("DELETE FROM vertexslice_slice_workers")
        conn.commit()


def descendant_pids(root: int) -> list[int]:
    children: dict[int, list[int]] = {}
    for name in os.listdir("/proc"):
        if not name.isdigit():
            continue
        pid = int(name)
        try:
            with open(f"/proc/{pid}/status", "r", encoding="ascii", errors="replace") as handle:
                for line in handle:
                    if line.startswith("PPid:"):
                        children.setdefault(int(line.split()[1]), []).append(pid)
                        break
        except (OSError, IndexError, ValueError):
            continue
    ordered: list[int] = []

    def walk(pid: int) -> None:
        for child in children.get(pid, []):
            walk(child)
            ordered.append(child)

    walk(root)
    return ordered


def rss_tree_kb(root: int) -> int:
    total = 0
    for pid in [root, *descendant_pids(root)]:
        try:
            with open(f"/proc/{pid}/status", "r", encoding="ascii", errors="replace") as handle:
                for line in handle:
                    if line.startswith("VmRSS:"):
                        total += int(line.split()[1])
                        break
        except (OSError, IndexError, ValueError):
            continue
    return total


def kill_tree(pid: int) -> None:
    for child in descendant_pids(pid):
        try:
            os.kill(child, signal.SIGKILL)
        except OSError:
            pass
    try:
        os.kill(pid, signal.SIGKILL)
    except OSError:
        pass


def run_once_parents() -> list[tuple[int, int]]:
    """(run-once pid, parent pid) for live slice children."""
    found: list[tuple[int, int]] = []
    for name in os.listdir("/proc"):
        if not name.isdigit():
            continue
        pid = int(name)
        try:
            raw = Path(f"/proc/{pid}/cmdline").read_bytes().replace(b"\x00", b" ").decode("utf-8", "replace")
        except OSError:
            continue
        if "--run-once" not in raw or "server.jobs" not in raw:
            continue
        ppid = 0
        try:
            with open(f"/proc/{pid}/status", "r", encoding="ascii", errors="replace") as handle:
                for line in handle:
                    if line.startswith("PPid:"):
                        ppid = int(line.split()[1])
                        break
        except (OSError, IndexError, ValueError):
            continue
        found.append((pid, ppid))
    return found


def post_job(client: httpx.Client, body: bytes, key: str) -> tuple[float, int, dict]:
    started = time.perf_counter()
    response = client.post(
        f"{BASE}/v1/slice/jobs",
        data={"profile_id": PROFILE, "material": "apex_core"},
        files={"model": ("drill.stl", body, "model/stl")},
        headers={"Idempotency-Key": key},
    )
    elapsed = time.perf_counter() - started
    payload: dict = {}
    try:
        payload = response.json()
    except json.JSONDecodeError:
        payload = {"raw": response.text[:200]}
    return elapsed, response.status_code, payload


def wait_status(job_id: str, timeout_s: float) -> dict:
    deadline = time.monotonic() + timeout_s
    last: dict = {}
    with httpx.Client(timeout=10.0) as client:
        while time.monotonic() < deadline:
            response = client.get(f"{BASE}/v1/slice/jobs/{job_id}")
            last = response.json()
            if last.get("status") in ("succeeded", "failed"):
                return last
            time.sleep(0.05)
    return last


def log_count(path: Path, body: bytes) -> int:
    digest = hashlib.sha256(body).hexdigest()
    if not path.is_file():
        return 0
    return sum(1 for line in path.read_text(encoding="utf-8").splitlines() if line.strip() == digest)


def main() -> int:
    url = database_url()
    clear_jobs(url)
    log_path = Path("/tmp/vertexslice-drill.log")
    log_path.write_text("", encoding="utf-8")
    serve_log = open("/tmp/vertexslice-chaos-serve.log", "w", encoding="utf-8")
    env = os.environ.copy()
    env["VERTEXSLICE_JOB_STORE"] = "postgres"
    env["VERTEXSLICE_JOB_DATABASE_URL"] = url
    env["VERTEXSLICE_SLICE_DRILL"] = "1"
    env["VERTEXSLICE_ALLOW_DRILL"] = "1"
    env["VERTEXSLICE_SLICE_WORKERS"] = "2"
    env["VERTEXSLICE_DRILL_LOG"] = str(log_path)
    env["PORT"] = PORT
    env["PYTHONUNBUFFERED"] = "1"
    env.pop("VERTEXSLICE_JOB_INPROCESS", None)
    env["PYTHONPATH"] = str(REPO)
    proc = subprocess.Popen(
        [sys.executable, "-m", "server.jobs", "--serve"],
        cwd=str(REPO),
        env=env,
        stdout=serve_log,
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    problems: list[str] = []
    report: dict = {}
    peak_kb = 0
    stop_sample = threading.Event()

    def sample() -> None:
        nonlocal peak_kb
        while not stop_sample.is_set():
            peak_kb = max(peak_kb, rss_tree_kb(proc.pid))
            stop_sample.wait(0.2)

    sampler = threading.Thread(target=sample, name="rss-sample", daemon=True)
    sampler.start()
    shared: httpx.Client | None = None
    try:
        deadline = time.monotonic() + 90
        healthy = False
        with httpx.Client(timeout=2.0) as client:
            while time.monotonic() < deadline:
                if proc.poll() is not None:
                    break
                try:
                    response = client.get(f"{BASE}/health")
                    if response.status_code == 200:
                        healthy = True
                        break
                except httpx.HTTPError:
                    pass
                time.sleep(0.2)
        if not healthy:
            tail = Path("/tmp/vertexslice-chaos-serve.log").read_text(encoding="utf-8")[-2000:]
            problems.append("server did not become healthy")
            report["serve_log_tail"] = tail
            report["problems"] = problems
            print(json.dumps(report, indent=2, sort_keys=True))
            return 1

        shared = httpx.Client(
            timeout=30.0,
            limits=httpx.Limits(max_connections=200, max_keepalive_connections=200),
        )
        lost_body = b"DRILL_SLEEP=0.05\nlost-response\n"
        lost_key = str(uuid.uuid4())
        first_ack, first_code, first_body = post_job(shared, lost_body, lost_key)
        second_ack, second_code, second_body = post_job(shared, lost_body, lost_key)
        lost_same = first_body.get("job_id") == second_body.get("job_id") and bool(first_body.get("job_id"))
        lost_status = wait_status(str(first_body.get("job_id")), 30) if lost_same else {}
        lost_runs = log_count(log_path, lost_body)
        if first_code != 202 or second_code != 200 or not lost_same or lost_runs != 1:
            problems.append(
                f"lost-response first={first_code} second={second_code} same={lost_same} runs={lost_runs}"
            )
        if lost_status.get("status") != "succeeded":
            problems.append(f"lost-response status={lost_status.get('status')}")
        report["lost_response"] = {
            "first_status": first_code,
            "second_status": second_code,
            "same_job_id": lost_same,
            "ack_s": [round(first_ack, 4), round(second_ack, 4)],
            "drill_runs": lost_runs,
            "final": lost_status.get("status"),
            "attempts": lost_status.get("attempts"),
        }

        bodies = [f"DRILL_SLEEP=0.05\njob-{index}\n".encode() for index in range(N_JOBS)]
        keys = [str(uuid.uuid4()) for _ in range(N_JOBS)]
        acks: list[float] = []
        codes: list[int] = []
        job_ids: list[str] = []
        burst_started = time.perf_counter()
        with ThreadPoolExecutor(max_workers=N_JOBS) as pool:
            futures = [pool.submit(post_job, shared, bodies[index], keys[index]) for index in range(N_JOBS)]
            for future in as_completed(futures):
                elapsed, code, payload = future.result()
                acks.append(elapsed)
                codes.append(code)
                job_ids.append(str(payload.get("job_id") or ""))
        created = sum(1 for code in codes if code == 202)
        if created != N_JOBS:
            problems.append(f"accepted {created}/{N_JOBS} creates; codes={sorted(set(codes))}")

        finals: list[dict] = []
        with ThreadPoolExecutor(max_workers=20) as pool:
            waits = [pool.submit(wait_status, job_id, 180) for job_id in job_ids if job_id]
            for future in as_completed(waits):
                finals.append(future.result())
        succeeded = [row for row in finals if row.get("status") == "succeeded"]
        failed = [row for row in finals if row.get("status") == "failed"]
        lost = N_JOBS - len(succeeded) - len(failed)
        if lost != 0 or failed:
            problems.append(f"completions={len(succeeded)} failures={len(failed)} lost={lost}")
        waits_s = [float(row["queue_wait_s"]) for row in succeeded if row.get("queue_wait_s") is not None]
        execs = [float(row["exec_s"]) for row in succeeded if row.get("exec_s") is not None]
        sample_id = next((row["job_id"] for row in succeeded), "")
        sample_bytes = b""
        if sample_id:
            with httpx.Client(timeout=10.0) as client:
                result = client.get(f"{BASE}/v1/slice/jobs/{sample_id}/result")
                sample_bytes = result.content
                if result.status_code != 200 or sample_bytes != DRILL_GCODE:
                    problems.append(f"result status={result.status_code} bytes={sample_bytes[:40]!r}")
                if "x-vertexslice-regions" not in {key.lower() for key in result.headers}:
                    # Drill does not slice a 3MF, so the region header is absent. Real
                    # /v1/slice sets it only for 3MF. Record that this drill did not.
                    report["region_header"] = "absent on drill (expected; 3MF only)"
        report["load"] = {
            "n": N_JOBS,
            "creates": created,
            "completions": len(succeeded),
            "failures": len(failed),
            "lost": lost,
            "ack_p50_s": round(percentile(acks, 50), 4),
            "ack_p99_s": round(percentile(acks, 99), 4),
            "ack_max_s": round(max(acks) if acks else float("nan"), 4),
            "queue_wait_p50_s": round(percentile(waits_s, 50), 4),
            "queue_wait_p99_s": round(percentile(waits_s, 99), 4),
            "exec_p50_s": round(percentile(execs, 50), 4),
            "exec_p99_s": round(percentile(execs, 99), 4),
            "burst_wall_s": round(time.perf_counter() - burst_started, 3),
            "result_bytes": sample_bytes.decode("utf-8", "replace"),
        }
        if report["load"]["ack_p99_s"] >= 1.0:
            problems.append(f"ack p99 {report['load']['ack_p99_s']}s is not under 1s")

        kill_body = b"DRILL_SLEEP=12\nkill-worker\n"
        kill_key = str(uuid.uuid4())
        before_children = {pid for pid, _parent in run_once_parents()}
        _ack, kill_code, kill_payload = post_job(shared, kill_body, kill_key)
        kill_id = str(kill_payload.get("job_id") or "")
        seen_child = False
        kill_deadline = time.monotonic() + 20
        while time.monotonic() < kill_deadline:
            fresh = [(pid, parent) for pid, parent in run_once_parents() if pid not in before_children]
            if fresh:
                seen_child = True
                time.sleep(0.3)
                _child, parent = fresh[0]
                if parent > 1 and parent != proc.pid:
                    os.kill(parent, signal.SIGKILL)
                break
            time.sleep(0.05)
        kill_final = wait_status(kill_id, 40) if kill_id else {}
        kill_runs = log_count(log_path, kill_body)
        if kill_code != 202 or not seen_child or kill_final.get("status") != "succeeded":
            problems.append(
                f"kill code={kill_code} saw_child={seen_child} status={kill_final.get('status')} error={kill_final.get('error')}"
            )
        if kill_final.get("attempts") != 2 or kill_runs != 1:
            problems.append(f"kill attempts={kill_final.get('attempts')} drill_runs={kill_runs}")
        report["worker_kill"] = {
            "saw_child": seen_child,
            "status": kill_final.get("status"),
            "attempts": kill_final.get("attempts"),
            "queue_wait_s": kill_final.get("queue_wait_s"),
            "exec_s": kill_final.get("exec_s"),
            "error": kill_final.get("error"),
            "drill_runs": kill_runs,
        }
        stop_sample.set()
        sampler.join(timeout=1)
        report["peak_rss_mb"] = round(peak_kb / 1024, 1)
        report["problems"] = problems
        print(json.dumps(report, indent=2, sort_keys=True))
        print_table(report)
        return 1 if problems else 0
    finally:
        stop_sample.set()
        if shared is not None:
            shared.close()
        if proc.poll() is None:
            kill_tree(proc.pid)
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass
        serve_log.close()


def print_table(report: dict) -> None:
    load = report.get("load") or {}
    lost = report.get("lost_response") or {}
    killed = report.get("worker_kill") or {}
    rows = [
        ("ack p50 (s)", load.get("ack_p50_s")),
        ("ack p99 (s)", load.get("ack_p99_s")),
        ("ack max (s)", load.get("ack_max_s")),
        ("queue_wait p50 (s)", load.get("queue_wait_p50_s")),
        ("queue_wait p99 (s)", load.get("queue_wait_p99_s")),
        ("exec p50 (s)", load.get("exec_p50_s")),
        ("exec p99 (s)", load.get("exec_p99_s")),
        ("completions", load.get("completions")),
        ("failures", load.get("failures")),
        ("lost", load.get("lost")),
        ("peak RSS (MB)", report.get("peak_rss_mb")),
        ("lost-response runs", lost.get("drill_runs")),
        ("lost-response same job", lost.get("same_job_id")),
        ("kill attempts", killed.get("attempts")),
        ("kill status", killed.get("status")),
        ("kill drill runs", killed.get("drill_runs")),
    ]
    print("| check | result |")
    print("| --- | --- |")
    for name, value in rows:
        print(f"| {name} | {value} |")


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except SystemExit:
        raise
    except Exception as exc:
        print(f"chaos setup failed: {exc}", file=sys.stderr)
        raise
