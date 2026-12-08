#!/usr/bin/env python3
"""Serial (1 thread, the live path) vs parallel (2 spawned processes).

Public sample only. Prints PROOF_JSON then exits. No patient geometry.
"""
from __future__ import annotations

import asyncio
import hashlib
import io
import json
import os
import struct
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
SAMPLE = REPO / "validation" / "test_models" / "orthocad_sample_top_insole.stl"
PROFILE = "apex-v2-insole-95a"
PAD_BOX = (110.0, -50.0, 2.4, 140.0, 50.0, 6.8)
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


def mirror_stl_y(data: bytes) -> bytes:
    header, count = data[:80], struct.unpack_from("<I", data, 80)[0]
    out = io.BytesIO()
    out.write(header)
    out.write(struct.pack("<I", count))
    off = 84
    import numpy as np

    for _ in range(count):
        chunk = data[off : off + 50]
        floats = struct.unpack("<12f", chunk[:48])
        normal = np.array(floats[:3], dtype=np.float64)
        verts = np.array(floats[3:12], dtype=np.float64).reshape(3, 3)
        verts[:, 1] *= -1.0
        verts = verts[[0, 2, 1]]
        normal[1] *= -1.0
        out.write(struct.pack("<12f", *normal, *verts.ravel()))
        out.write(struct.pack("<H", 0))
        off += 50
    return out.getvalue()


def mirror_tris(tris):
    flipped = []
    for tri in tris:
        verts = [(float(v[0]), -float(v[1]), float(v[2])) for v in tri]
        verts[1], verts[2] = verts[2], verts[1]
        flipped.append(tuple(tuple(v) for v in verts))
    return flipped


def payloads() -> dict[str, tuple[str, bytes, str]]:
    """name -> (filename, bytes, material)."""
    sys.path.insert(0, str(REPO))
    sys.path.insert(0, str(REPO / "experiments" / "native_slicer_handoff" / "engine"))
    from meshio import read_stl
    from tests.test_apexcore_native import _write_soft_pad_3mf

    left = SAMPLE.read_bytes()
    right = mirror_stl_y(left)
    tris = [tuple(map(tuple, tri)) for tri in read_stl(SAMPLE)]
    right_tris = mirror_tris(tris)
    out: dict[str, tuple[str, bytes, str]] = {}
    cache: dict[tuple[str, str, str], bytes] = {}
    for name, material, kind, side in CASES:
        key = (kind, side, material)
        if key not in cache:
            if kind == "stl":
                cache[key] = left if side == "left" else right
            else:
                import tempfile

                path = Path(tempfile.mkdtemp()) / f"{side}.3mf"
                use = tris if side == "left" else right_tris
                _write_soft_pad_3mf(path, use, PAD_BOX, density="14%")
                cache[key] = path.read_bytes()
        filename = f"{name}.stl" if kind == "stl" else f"{name}.3mf"
        out[name] = (filename, cache[key], material)
    return out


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
        if line_e is not None and line_e > 0:
            return f"Y{y} F{feed} {head}"
    return ""


def descendant_rss() -> dict:
    me = os.getpid()
    rows = []
    for name in os.listdir("/proc"):
        if not name.isdigit():
            continue
        pid = int(name)
        status = Path(f"/proc/{pid}/status")
        try:
            text = status.read_text(encoding="ascii", errors="replace")
        except OSError:
            continue
        ppid = rss = hwm = None
        for line in text.splitlines():
            if line.startswith("PPid:"):
                ppid = int(line.split()[1])
            elif line.startswith("VmRSS:"):
                rss = int(line.split()[1])
            elif line.startswith("VmHWM:"):
                hwm = int(line.split()[1])
        if ppid == me and rss is not None:
            rows.append({"pid": pid, "rss_kb": rss, "hwm_kb": hwm or rss})
    rows.sort(key=lambda row: row["rss_kb"], reverse=True)
    return {
        "children": len(rows),
        "rss_kb_each": [row["rss_kb"] for row in rows[:4]],
        "hwm_kb_max": max((row["hwm_kb"] for row in rows), default=0),
        "rss_kb_sum": sum(row["rss_kb"] for row in rows),
    }


async def post(client, filename: str, body: bytes, material: str):
    return await client.post(
        "/v1/slice",
        data={"profile_id": PROFILE, "material": material, "infill_density": "26"},
        files={"model": (filename, body, "application/octet-stream")},
    )


def record(response) -> dict:
    text = response.text if response.status_code == 200 else response.text[:500]
    body = response.content if response.status_code == 200 else b""
    headers = {key: response.headers.get(key, "") for key in (
        "x-slice-seconds",
        "x-prep-seconds",
        "x-region-verify-seconds",
        "x-queue-wait-seconds",
        "x-total-seconds",
        "x-vertexslice-regions-verified",
        "x-vertexslice-regions-prepared",
    )}
    return {
        "status": response.status_code,
        "sha256": hashlib.sha256(body).hexdigest() if body else "",
        "bytes": len(body),
        "first_extrude": first_extrude(response.text) if response.status_code == 200 else "",
        "headers": headers,
        "error": "" if response.status_code == 200 else text,
    }


async def one(client, item) -> tuple[dict, float]:
    filename, body, material = item
    t0 = time.perf_counter()
    response = await post(client, filename, body, material)
    return record(response), time.perf_counter() - t0


async def pair(client, left, right) -> tuple[dict, dict, float, dict]:
    peak = {"rss": descendant_rss()}

    async def sample() -> None:
        while True:
            now = descendant_rss()
            if now["rss_kb_sum"] > peak["rss"]["rss_kb_sum"]:
                peak["rss"] = now
            if now["hwm_kb_max"] > peak["rss"]["hwm_kb_max"]:
                peak["rss"]["hwm_kb_max"] = now["hwm_kb_max"]
            await asyncio.sleep(0.2)

    t0 = time.perf_counter()
    sampler = asyncio.create_task(sample())
    try:
        left_task = asyncio.create_task(post(client, *left))
        await asyncio.sleep(0.05)
        right_task = asyncio.create_task(post(client, *right))
        left_response, right_response = await asyncio.gather(left_task, right_task)
    finally:
        sampler.cancel()
    return record(left_response), record(right_response), time.perf_counter() - t0, peak["rss"]


async def phase(mode: str) -> dict:
    from httpx import ASGITransport, AsyncClient
    from server.app import app, slice_queue

    slice_queue.start()
    built = payloads()
    result: dict = {"mode": mode, "workers": os.environ.get("VERTEXSLICE_SLICE_WORKERS"), "solos": {}, "pairs": {}}
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test", timeout=300.0) as client:
        solo_names = [name for name, _material, _kind, _side in CASES]
        if mode != "serial":
            solo_names = ["core_stl_left"]
        for name in solo_names:
            print(f"solo {mode} {name}", file=sys.stderr, flush=True)
            row, seconds = await one(client, built[name])
            row["seconds"] = round(seconds, 3)
            result["solos"][name] = row
            if row["status"] != 200:
                print(row["error"], file=sys.stderr)
                break
        if mode == "serial":
            pairs = (
                ("core_stl", "core_stl_left", "core_stl_right"),
                ("core_3mf", "core_3mf_left", "core_3mf_right"),
                ("light_stl", "light_stl_left", "light_stl_right"),
            )
        else:
            pairs = (
                ("core_stl", "core_stl_left", "core_stl_right"),
                ("core_3mf", "core_3mf_left", "core_3mf_right"),
                ("light_stl", "light_stl_left", "light_stl_right"),
                ("light_3mf", "light_3mf_left", "light_3mf_right"),
                ("same_core_stl", "core_stl_left", "core_stl_left"),
            )
        for label, left_name, right_name in pairs:
            if mode == "serial" and result["solos"].get(left_name, {}).get("status") != 200:
                continue
            print(f"pair {mode} {label}", file=sys.stderr, flush=True)
            left, right, seconds, rss = await pair(client, built[left_name], built[right_name])
            result["pairs"][label] = {
                "seconds": round(seconds, 3),
                "left": left,
                "right": right,
                "rss": rss,
            }
    return result


def child() -> int:
    os.environ.setdefault("VS_APEX_CORE_NATIVE", "1")
    os.environ.setdefault("VERTEXSLICE_APEXLIGHT_NATIVE", "1")
    os.environ.setdefault("VS_APEX_CORE_NATIVE_TIMEOUT_S", "180")
    sys.path.insert(0, str(REPO))
    report = asyncio.run(phase(os.environ["PROOF_PHASE"]))
    from server.app import slice_queue

    pool = slice_queue._process_pool
    if pool is not None:
        pool.shutdown(wait=True, cancel_futures=True)
    print("PROOF_JSON", flush=True)
    print(json.dumps(report), flush=True)
    return 0


def main() -> int:
    if os.environ.get("PROOF_PHASE"):
        return child()
    import subprocess

    phases = (("serial", "1", "thread"), ("parallel", "2", "process"))
    reports = {}
    for name, workers, executor in phases:
        env = os.environ.copy()
        env["PROOF_PHASE"] = name
        env["VERTEXSLICE_SLICE_WORKERS"] = workers
        env["VERTEXSLICE_SLICE_EXECUTOR"] = executor
        env["VS_APEX_CORE_NATIVE"] = "1"
        env["VERTEXSLICE_APEXLIGHT_NATIVE"] = "1"
        env["VS_APEX_CORE_NATIVE_TIMEOUT_S"] = "180"
        env["PYTHONPATH"] = str(REPO)
        for flag in (
            "VERTEXSLICE_WALL_SIMPLIFY",
            "VERTEXSLICE_RETRACT_OPTIMIZE",
            "VERTEXSLICE_MOTION_OPTIMIZE",
            "VERTEXSLICE_APEXCORE_FIXED_GYROID",
        ):
            env.pop(flag, None)
        print(f"=== phase {name} workers={workers} executor={executor}", flush=True)
        proc = subprocess.run(
            [sys.executable, str(Path(__file__).resolve())],
            cwd=str(REPO),
            env=env,
            text=True,
            stdout=subprocess.PIPE,
        )
        if proc.returncode != 0:
            print(proc.stdout)
            return proc.returncode or 1
        marker = proc.stdout.rfind("PROOF_JSON")
        if marker < 0:
            print(proc.stdout)
            print("missing PROOF_JSON", file=sys.stderr)
            return 1
        reports[name] = json.loads(proc.stdout[marker:].split("\n", 1)[1])
        # stdout of the child is mixed into proc.stdout; the parent prints nothing else from the child
    path = Path("/tmp/slice-parallel-proof.json")
    path.write_text(json.dumps(reports), encoding="utf-8")
    print(path)
    mismatches = []
    serial = reports["serial"]["solos"]
    for name, row in serial.items():
        if row["status"] != 200:
            mismatches.append(f"serial {name} status {row['status']}")
    parallel = reports["parallel"]
    for label, pair_row in parallel["pairs"].items():
        for side, key in (("left", pair_row["left"]), ("right", pair_row["right"])):
            if key["status"] != 200:
                mismatches.append(f"parallel {label} {side} status {key['status']} {key['error'][:200]}")
                continue
            expect_name = "core_stl_left" if label == "same_core_stl" else {
                "core_stl": "core_stl_left" if side == "left" else "core_stl_right",
                "core_3mf": "core_3mf_left" if side == "left" else "core_3mf_right",
                "light_stl": "light_stl_left" if side == "left" else "light_stl_right",
                "light_3mf": "light_3mf_left" if side == "left" else "light_3mf_right",
            }[label]
            expect = serial[expect_name]["sha256"]
            if key["sha256"] != expect:
                mismatches.append(f"sha {label} {side} {key['sha256']} != {expect}")
    if mismatches:
        print("MISMATCH")
        for line in mismatches:
            print(line)
        return 1
    print("BYTE_MATCH")
    serial_solos = reports["serial"]["solos"]
    for name, row in serial_solos.items():
        print(
            f"SOLO {name} {row['seconds']}s slice={row['headers']['x-slice-seconds']} "
            f"prep={row['headers']['x-prep-seconds']} region={row['headers']['x-region-verify-seconds']} "
            f"sha={row['sha256'][:12]} first={row['first_extrude']}"
        )
    for mode in ("serial", "parallel"):
        for label, row in reports[mode]["pairs"].items():
            print(
                f"PAIR {mode} {label} wall={row['seconds']}s "
                f"left_slice={row['left']['headers']['x-slice-seconds']} "
                f"right_slice={row['right']['headers']['x-slice-seconds']} "
                f"left_queue={row['left']['headers']['x-queue-wait-seconds']} "
                f"right_queue={row['right']['headers']['x-queue-wait-seconds']} "
                f"rss_sum_kb={row['rss'].get('rss_kb_sum')} hwm_kb={row['rss'].get('hwm_kb_max')} "
                f"rss_each={row['rss'].get('rss_kb_each')}"
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
