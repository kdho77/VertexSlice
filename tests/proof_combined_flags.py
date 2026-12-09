#!/usr/bin/env python3
"""Flags-on G-code identity: baseline 372ceee0 vs this tree, plus one-foot cancel.

Public sample only (validation/test_models/orthocad_sample_top_insole.stl).
VERTEXSLICE_WALL_SIMPLIFY, VERTEXSLICE_RETRACT_OPTIMIZE, and
VERTEXSLICE_MOTION_OPTIMIZE are all 1. No patient geometry.

Baseline is one worker thread (the live queue). Combined serial is one thread.
Combined pairs and the cancel proof use two process-pool slots. The cancelled
foot's child must die. The other foot's bytes must match that foot sliced alone.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
BASE_SHA = "372ceee0dffd5346af9242071f040ec2053939fd"
BASE_ROOT = Path("/tmp/vs-base-372ceee0")
PAYLOAD_DIR = Path("/tmp/vs-combined-flags-payloads")
REPORT_PATH = Path("/tmp/vs-combined-flags-proof.json")
PROFILE = "apex-v2-insole-95a"
CASES = (
    ("core_stl_left", "apex_core", "stl", "left"),
    ("core_stl_right", "apex_core", "stl", "right"),
    ("core_3mf_left", "apex_core", "3mf", "left"),
    ("core_3mf_right", "apex_core", "3mf", "right"),
    ("light_stl_left", "apex_light", "stl", "left"),
    ("light_stl_right", "apex_light", "stl", "right"),
    ("light_3mf_left", "apex_light", "3mf", "left"),
    ("light_3mf_right", "apex_light", "3mf", "right"),
)
PAIRS = (
    ("core_stl", "core_stl_left", "core_stl_right"),
    ("core_3mf", "core_3mf_left", "core_3mf_right"),
    ("light_stl", "light_stl_left", "light_stl_right"),
    ("light_3mf", "light_3mf_left", "light_3mf_right"),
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


def first_extrude(text: str) -> str:
    y = None
    feed = None
    for raw in text.splitlines():
        head = raw.split(";", 1)[0].strip()
        if not head.startswith("G1"):
            continue
        line_y = line_f = line_e = None
        for word in head.split():
            if len(word) < 2 or word[0] not in "YFE":
                continue
            value = float(word[1:])
            if word[0] == "Y":
                line_y = value
            elif word[0] == "F":
                line_f = int(value)
            elif word[0] == "E":
                line_e = value
        if line_y is not None:
            y = line_y
        if line_f is not None:
            feed = line_f
        if line_e is not None and line_e > 0 and y is not None and feed is not None:
            return f"Y{y:.3f} F{feed}"
    return ""


def record(response) -> dict:
    body = response.content if response.status_code == 200 else b""
    text = response.text if response.status_code == 200 else response.text[:800]
    return {
        "status": response.status_code,
        "sha256": hashlib.sha256(body).hexdigest() if body else "",
        "bytes": len(body),
        "first_extrude": first_extrude(response.text) if response.status_code == 200 else "",
        "regions_verified": response.headers.get("x-vertexslice-regions-verified", ""),
        "error": "" if response.status_code == 200 else text,
    }


def _load_payloads() -> dict[str, tuple[str, bytes, str]]:
    out = {}
    for name, _material, kind, _side in CASES:
        meta = json.loads((PAYLOAD_DIR / f"{name}.json").read_text(encoding="utf-8"))
        filename = f"{name}.stl" if kind == "stl" else f"{name}.3mf"
        out[name] = (filename, (PAYLOAD_DIR / f"{name}.bin").read_bytes(), meta["material"])
    return out


async def _post(client, filename: str, body: bytes, material: str):
    return await client.post(
        "/v1/slice",
        data={"profile_id": PROFILE, "material": material, "infill_density": "26"},
        files={"model": (filename, body, "application/octet-stream")},
    )


async def _active_pids() -> dict[str, int]:
    from server.app import slice_queue

    found: dict[str, int] = {}
    with slice_queue._cv:
        items = list(slice_queue._active)
    for item in items:
        prepared = item.prepared
        pid = getattr(item, "child_pid", None)
        if prepared is not None and prepared.filename and pid:
            found[str(prepared.filename)] = int(pid)
    return found


async def run_mode(mode: str) -> dict:
    from httpx import ASGITransport, AsyncClient
    from server.app import app, slice_queue

    slice_queue.start()
    built = _load_payloads()
    result: dict = {"mode": mode, "solos": {}, "pairs": {}, "cancel": None}
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test", timeout=300.0) as client:
        if mode in ("baseline", "serial"):
            for name, _material, _kind, _side in CASES:
                print(f"solo {mode} {name}", file=sys.stderr, flush=True)
                filename, body, material = built[name]
                t0 = time.perf_counter()
                response = await _post(client, filename, body, material)
                row = record(response)
                row["seconds"] = round(time.perf_counter() - t0, 3)
                result["solos"][name] = row
                print(
                    f"  status={row['status']} sha={row['sha256'][:12]} first={row['first_extrude']} s={row['seconds']}",
                    file=sys.stderr,
                    flush=True,
                )
                if row["status"] != 200:
                    print(row["error"], file=sys.stderr)
        if mode == "parallel":
            for label, left_name, right_name in PAIRS:
                print(f"pair {label}", file=sys.stderr, flush=True)
                t0 = time.perf_counter()
                left_task = asyncio.create_task(_post(client, *built[left_name]))
                await asyncio.sleep(0.05)
                right_task = asyncio.create_task(_post(client, *built[right_name]))
                left_response, right_response = await asyncio.gather(left_task, right_task)
                result["pairs"][label] = {
                    "seconds": round(time.perf_counter() - t0, 3),
                    "left": record(left_response),
                    "right": record(right_response),
                }
                print(
                    f"  wall={result['pairs'][label]['seconds']} "
                    f"L={result['pairs'][label]['left']['sha256'][:12]} "
                    f"R={result['pairs'][label]['right']['sha256'][:12]}",
                    file=sys.stderr,
                    flush=True,
                )
        if mode == "cancel":
            result["cancel"] = await _cancel_one(client, built)
    pool = getattr(slice_queue, "_process_pool", None)
    if pool is not None:
        pool.shutdown(wait=True, cancel_futures=True)
    return result


async def _cancel_one(client, built) -> dict:
    """Disconnect the left STL while the right STL is in its own child."""
    left_name = "core_stl_left.stl"
    right_name = "core_stl_right.stl"
    left_task = asyncio.create_task(_post(client, *built["core_stl_left"]))
    await asyncio.sleep(0.05)
    right_task = asyncio.create_task(_post(client, *built["core_stl_right"]))
    left_pid = right_pid = None
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline:
        found = await _active_pids()
        if left_name in found and right_name in found:
            left_pid = found[left_name]
            right_pid = found[right_name]
            break
        if left_task.done() or right_task.done():
            break
        await asyncio.sleep(0.05)
    overlap_s = 0.0
    if left_pid and right_pid:
        started = time.monotonic()
        while time.monotonic() - started < 2.0:
            if _dead(left_pid) or _dead(right_pid) or left_task.done():
                break
            await asyncio.sleep(0.05)
        overlap_s = round(time.monotonic() - started, 3)
    proof = {
        "left_pid": left_pid,
        "right_pid": right_pid,
        "overlap_s": overlap_s,
        "left_state_before": _state(left_pid) if left_pid else "",
        "right_state_before": _state(right_pid) if right_pid else "",
    }
    if not left_pid or not right_pid or _dead(left_pid) or _dead(right_pid):
        proof["ok"] = False
        proof["reason"] = "both feet were not slicing together"
        if not left_task.done():
            left_task.cancel()
        if not right_task.done():
            right_task.cancel()
        return proof
    left_task.cancel()
    try:
        await left_task
        proof["left_cancelled"] = False
    except asyncio.CancelledError:
        proof["left_cancelled"] = True
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and not _dead(left_pid):
        await asyncio.sleep(0.02)
    proof["left_state_after"] = _state(left_pid)
    proof["right_state_after"] = _state(right_pid)
    proof["left_dead"] = _dead(left_pid)
    proof["right_alive"] = not _dead(right_pid)
    proof["right_running_after_left_dead"] = not right_task.done()
    try:
        right_response = await right_task
        proof["right"] = record(right_response)
    except Exception as exc:
        proof["right"] = {"status": 0, "sha256": "", "bytes": 0, "first_extrude": "", "regions_verified": "", "error": str(exc)}
    proof["ok"] = bool(
        proof["left_cancelled"]
        and proof["left_dead"]
        and proof["right_alive"]
        and proof["right_running_after_left_dead"]
        and proof["right"]["status"] == 200
    )
    print(
        f"cancel left_pid={left_pid} {_state(left_pid)} right_pid={right_pid} {_state(right_pid)} "
        f"right_sha={proof['right']['sha256'][:12]}",
        file=sys.stderr,
        flush=True,
    )
    return proof


def child() -> int:
    root = Path(os.environ["PROOF_ROOT"])
    sys.path.insert(0, str(root))
    os.chdir(root)
    os.environ.pop("VERTEXSLICE_ISOLATION_PROBE", None)
    report = asyncio.run(run_mode(os.environ["PROOF_MODE"]))
    print("PROOF_JSON", flush=True)
    print(json.dumps(report), flush=True)
    return 0


def _ensure_payloads() -> None:
    if (PAYLOAD_DIR / "light_3mf_right.bin").exists():
        return
    sys.path.insert(0, str(REPO))
    from tests.proof_parallel_slice import payloads

    PAYLOAD_DIR.mkdir(parents=True, exist_ok=True)
    for name, (filename, body, material) in payloads().items():
        (PAYLOAD_DIR / f"{name}.bin").write_bytes(body)
        (PAYLOAD_DIR / f"{name}.json").write_text(
            json.dumps({"filename": filename, "material": material, "sha256": hashlib.sha256(body).hexdigest()}),
            encoding="utf-8",
        )


def _ensure_baseline() -> None:
    if (BASE_ROOT / "server" / "app.py").exists():
        return
    subprocess.run(
        ["git", "worktree", "add", "--detach", str(BASE_ROOT), BASE_SHA],
        cwd=str(REPO),
        check=True,
    )


def _run_phase(mode: str, root: Path, workers: str | None, executor: str | None) -> dict:
    env = os.environ.copy()
    env["PROOF_CHILD"] = "1"
    env["PROOF_MODE"] = mode
    env["PROOF_ROOT"] = str(root)
    env["PYTHONPATH"] = str(root)
    env["PAYLOAD_DIR"] = str(PAYLOAD_DIR)
    env["VS_APEX_CORE_NATIVE"] = "1"
    env["VERTEXSLICE_APEXLIGHT_NATIVE"] = "1"
    env["VS_APEX_CORE_NATIVE_TIMEOUT_S"] = "180"
    env["VERTEXSLICE_WALL_SIMPLIFY"] = "1"
    env["VERTEXSLICE_RETRACT_OPTIMIZE"] = "1"
    env["VERTEXSLICE_MOTION_OPTIMIZE"] = "1"
    env.pop("VERTEXSLICE_ISOLATION_PROBE", None)
    env.pop("VERTEXSLICE_APEXCORE_FIXED_GYROID", None)
    if workers is None:
        env.pop("VERTEXSLICE_SLICE_WORKERS", None)
        env.pop("VERTEXSLICE_SLICE_EXECUTOR", None)
    else:
        env["VERTEXSLICE_SLICE_WORKERS"] = workers
        env["VERTEXSLICE_SLICE_EXECUTOR"] = executor or "thread"
    print(f"=== {mode} root={root.name} workers={workers} executor={executor}", flush=True)
    proc = subprocess.run(
        [sys.executable, str(Path(__file__).resolve())],
        cwd=str(root),
        env=env,
        text=True,
        stdout=subprocess.PIPE,
    )
    if proc.returncode != 0:
        print(proc.stdout)
        raise SystemExit(proc.returncode or 1)
    marker = proc.stdout.rfind("PROOF_JSON")
    if marker < 0:
        print(proc.stdout)
        raise SystemExit("missing PROOF_JSON")
    return json.loads(proc.stdout[marker:].split("\n", 1)[1])


def main() -> int:
    if os.environ.get("PROOF_CHILD") == "1":
        return child()
    _ensure_baseline()
    _ensure_payloads()
    reports = {
        "baseline_sha": BASE_SHA,
        "baseline": _run_phase("baseline", BASE_ROOT, None, None),
        "serial": _run_phase("serial", REPO, "1", "thread"),
        "parallel": _run_phase("parallel", REPO, "2", "process"),
        "cancel": _run_phase("cancel", REPO, "2", "process"),
    }
    REPORT_PATH.write_text(json.dumps(reports), encoding="utf-8")
    mismatches = []
    base = reports["baseline"]["solos"]
    serial = reports["serial"]["solos"]
    for name in base:
        if base[name]["status"] != 200:
            mismatches.append(f"baseline {name} status {base[name]['status']} {base[name]['error'][:180]}")
            continue
        if serial[name]["status"] != 200:
            mismatches.append(f"serial {name} status {serial[name]['status']} {serial[name]['error'][:180]}")
            continue
        if base[name]["sha256"] != serial[name]["sha256"]:
            mismatches.append(f"sha serial {name} {serial[name]['sha256']} != baseline {base[name]['sha256']}")
        if base[name]["first_extrude"] != serial[name]["first_extrude"]:
            mismatches.append(
                f"extrude serial {name} {serial[name]['first_extrude']} != {base[name]['first_extrude']}"
            )
    for label, left_name, right_name in PAIRS:
        pair = reports["parallel"]["pairs"][label]
        for side, name in (("left", left_name), ("right", right_name)):
            row = pair[side]
            expect = base[name]["sha256"]
            if row["status"] != 200:
                mismatches.append(f"pair {label} {side} status {row['status']} {row['error'][:180]}")
            elif row["sha256"] != expect:
                mismatches.append(f"sha pair {label} {side} {row['sha256']} != baseline {expect}")
    cancel = reports["cancel"]["cancel"]
    expect_right = base["core_stl_right"]["sha256"]
    if not cancel or not cancel.get("ok"):
        mismatches.append(f"cancel not isolated {cancel}")
    elif cancel["right"]["sha256"] != expect_right:
        mismatches.append(f"sha cancel right {cancel['right']['sha256']} != baseline {expect_right}")
    print(REPORT_PATH)
    for name, row in base.items():
        print(
            f"BASE {name} sha={row['sha256']} bytes={row['bytes']} first={row['first_extrude']} "
            f"regions={row['regions_verified']}"
        )
    if mismatches:
        print("MISMATCH")
        for line in mismatches:
            print(line)
        return 1
    print("BYTE_MATCH")
    print(
        f"CANCEL left_dead={cancel['left_dead']} right_alive={cancel['right_alive']} "
        f"right_sha={cancel['right']['sha256']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
