#!/usr/bin/env python3
"""Baseline (372ceee0) vs this tree, flags on and flags off.

Synthetic meshes only. No patient geometry. Prints PROOF_JSON then one JSON
object. A child process is selected with PROOF_ROLE=baseline|combined.
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
LIVE = Path(os.environ.get("PROOF_LIVE_TREE", "/tmp/vs-live-372ceee0"))
PROFILE = "apex-v2-insole-95a"


def _forefoot(length: float, nx: int, ny: int, y_scale: float):
    """Same public stand-in as the curved forefoot, with a chosen grid."""
    columns = []
    for i in range(nx + 1):
        raw_x = length * i / nx
        placed_y = length - raw_x
        if placed_y < 55:
            base = 22 + 12 * placed_y / 55
        elif placed_y < 140:
            base = 34 + 8 * (placed_y - 55) / 85
        else:
            base = 42 - 8 * (placed_y - 140) / max(length - 140, 1)
        base *= y_scale
        neg, pos = base * 0.8, base * 1.15
        if placed_y < 40:
            thickness = 2.2 + 1.6 * placed_y / 40
        elif placed_y < 90:
            thickness = 3.8 + 7.0 * (placed_y - 40) / 50
        elif placed_y < 160:
            thickness = 10.8 + 5 * (placed_y - 90) / 70
        else:
            thickness = 15.8 + 3 * (placed_y - 160) / max(length - 160, 1)
        row = []
        for j in range(ny + 1):
            side = -1 + 2 * j / ny
            y = side * (neg if side < 0 else pos)
            zt = max(1.7, thickness * (1 - 0.25 * side * side))
            if 80 < placed_y < 175 and side > 0.4:
                zt += 14 * ((side - 0.4) / 0.6)
            row.append((raw_x, y, zt))
        columns.append(row)
    tris = []

    def quad(a, b, c, d):
        tris.append((a, b, c))
        tris.append((a, c, d))

    for i in range(nx):
        for j in range(ny):
            b00 = (columns[i][j][0], columns[i][j][1], 0.0)
            b10 = (columns[i + 1][j][0], columns[i + 1][j][1], 0.0)
            b11 = (columns[i + 1][j + 1][0], columns[i + 1][j + 1][1], 0.0)
            b01 = (columns[i][j + 1][0], columns[i][j + 1][1], 0.0)
            quad(b00, b01, b11, b10)
            quad(columns[i][j], columns[i + 1][j], columns[i + 1][j + 1], columns[i][j + 1])
        quad(
            (columns[i][0][0], columns[i][0][1], 0.0),
            (columns[i + 1][0][0], columns[i + 1][0][1], 0.0),
            columns[i + 1][0],
            columns[i][0],
        )
        quad(
            (columns[i][ny][0], columns[i][ny][1], 0.0),
            columns[i][ny],
            columns[i + 1][ny],
            (columns[i + 1][ny][0], columns[i + 1][ny][1], 0.0),
        )
    for j in range(ny):
        quad(
            (columns[nx][j][0], columns[nx][j][1], 0.0),
            columns[nx][j],
            columns[nx][j + 1],
            (columns[nx][j + 1][0], columns[nx][j + 1][1], 0.0),
        )
        quad(
            (columns[0][j][0], columns[0][j][1], 0.0),
            (columns[0][j + 1][0], columns[0][j + 1][1], 0.0),
            columns[0][j + 1],
            columns[0][j],
        )
    return tris


def _scale_y(tris, factor: float):
    out = []
    for tri in tris:
        out.append(tuple((v[0], v[1] * factor, v[2]) for v in tri))
    return out


def _sample_mark(cx: float, z0: float, z1: float):
    """Six block cavities spelling a synthetic SAMPLE. Not a person's name."""
    from tests.test_apexcore_native import _box_tris

    letters = (
        ((-18, -6, -14, -2), (-6, 6, -14, 2), (-14, -10, -2, 6)),  # S
        ((-8, 4, -14, -10), (-2, 2, -10, 6), (-8, 4, 2, 6)),  # A-like bar
        ((6, 10, -14, 6),),
        ((12, 16, -14, 6), (12, 20, -2, 2)),
        ((22, 26, -14, 6),),
        ((28, 36, -14, -10), (28, 32, -10, 6), (32, 36, -6, 6)),
    )
    tris = []
    for strokes in letters:
        for x0, x1, y0, y1 in strokes:
            tris.extend(_box_tris(cx + x0, y0, z0, cx + x1, y1, z1))
    return tris


def _first_extrude(gcode: str) -> str:
    for raw in gcode.splitlines():
        head = raw.split(";", 1)[0].strip()
        if head.startswith("G1") and " E" in f" {head}" and "F" in head:
            if "E" in head and "F" in head:
                return head
    return ""


def _toe_first(gcode: str) -> bool:
    return "; print_direction = toe_first" in gcode


def _placed_stl(src: Path) -> str | None:
    """Re-run the belt placement only, so the outline is in machine XY."""
    try:
        if src.suffix.lower() == ".3mf":
            from server.threemf_modifiers import prepare_belt_3mf

            _dest, meta = prepare_belt_3mf(
                src, dest_dir=src.parent / "placed", x_center_mm=140, print_direction="toe_first"
            )
        else:
            from server.chains.apex_core import prepare_belt_stl

            _path, meta = prepare_belt_stl(src)
        placed = meta.get("placed_main_stl")
        if placed and str(placed).endswith(".stl") and Path(placed).is_file():
            return str(placed)
    except Exception:
        return None
    return None


def _outside_mm(gcode: str, stl_path: str | None) -> float | None:
    """Max XY distance of an extrusion point outside the placed-mesh vertex cloud."""
    if not stl_path or not str(stl_path).endswith(".stl") or not Path(stl_path).is_file():
        return None
    import numpy as np
    import shapely
    from experiments.native_slicer_handoff.engine.meshio import read_stl

    cloud = shapely.multipoints(read_stl(Path(stl_path)).reshape(-1, 3)[:, :2])
    zone = shapely.buffer(cloud, 2.0)
    pts = []
    for raw in gcode.splitlines():
        head = raw.split(";", 1)[0].strip()
        if not head.startswith("G1") or "E" not in head:
            continue
        x = y = e = None
        for word in head.split():
            if len(word) < 2:
                continue
            if word[0] == "X":
                x = float(word[1:])
            elif word[0] == "Y":
                y = float(word[1:])
            elif word[0] == "E":
                e = float(word[1:])
        if x is None or y is None or e is None or e <= 0:
            continue
        pts.append((x, y))
        if len(pts) > 4000:
            break
    if not pts:
        return 0.0
    distances = shapely.distance(shapely.points(np.asarray(pts)), zone)
    return float(np.max(distances))


def _rss_kb() -> int:
    text = Path("/proc/self/status").read_text(encoding="ascii", errors="replace")
    for line in text.splitlines():
        if line.startswith("VmHWM:"):
            return int(line.split()[1])
    return 0


def build_cases(limit: int | None):
    sys.path.insert(0, str(REPO))
    sys.path.insert(0, str(REPO / "experiments" / "native_slicer_handoff" / "engine"))
    from tests.test_apexcore_native import _box_tris, _curved_forefoot_tris, _l_cavity, _mirror_y
    from tests.test_region_verify_speed import _write_regions
    from tests.test_apexcore_native import _forefoot_pad_box, _write_stl

    standard = _curved_forefoot_tris()
    narrow = _scale_y(standard, 0.72)
    wide = _scale_y(standard, 1.28)
    marked = list(standard) + _l_cavity(120.0, 1.0, 3.2) + _sample_mark(120.0, 1.0, 2.6)
    xs = [p[0] for tri in standard for p in tri]
    ys = [p[1] for tri in standard for p in tri]
    leader = _box_tris(min(xs) + 30, max(ys) + 3, 0.4, min(xs) + 48, max(ys) + 16, 2.4)
    with_leader = list(standard) + leader
    meshes = {
        "std": standard,
        "narrow": narrow,
        "wide": wide,
        "engrave": marked,
        "leader": with_leader,
    }
    soft = _forefoot_pad_box(60, 110, 115, 165)
    hard = _forefoot_pad_box(60, 110, 115, 165)
    full = _forefoot_pad_box(5, 230, 70, 210)
    fore = _forefoot_pad_box(60, 110, 110, 170)
    heel = _forefoot_pad_box(150, 210, 110, 170)
    grid_box = _forefoot_pad_box(70, 150, 100, 180)
    cases = []

    def add(name, material, foot, mesh_name, mods, base):
        if mesh_name == "real" and "real" not in meshes:
            meshes["real"] = _forefoot(280.0, 320, 160, 1.0)
        mesh = meshes[mesh_name]
        if foot == "L":
            mesh = _mirror_y(mesh)
        cases.append(
            {
                "name": name,
                "material": material,
                "foot": foot,
                "mesh": mesh,
                "mods": mods,
                "base": base,
                "triangles": len(mesh) + sum(len(_box_tris(*box)) for box, _d, _n in (mods or [])),
            }
        )

    for material in ("apex_core", "apex_light"):
        tag = "core" if material == "apex_core" else "light"
        for foot in ("R", "L"):
            add(f"{tag}_std_{foot}", material, foot, "std", None, 26)
            add(f"{tag}_narrow_{foot}", material, foot, "narrow", None, 26)
            add(f"{tag}_wide_{foot}", material, foot, "wide", None, 26)
            add(f"{tag}_engrave_{foot}", material, foot, "engrave", None, 26)
            add(f"{tag}_leader_{foot}", material, foot, "leader", None, 26)
            add(f"{tag}_soft_{foot}", material, foot, "std", [(soft, "14%", "soft_met")], 26)
            add(f"{tag}_hard_{foot}", material, foot, "std", [(hard, "38%", "hard_met")], 26)
            add(f"{tag}_multi_{foot}", material, foot, "std", [(fore, "38%", "fore"), (heel, "14%", "heel")], 20)
            add(f"{tag}_full_{foot}", material, foot, "std", [(full, "32%", "full_bottom")], 26)
            for pct in (14, 20, 26, 32, 38):
                add(f"{tag}_diag_{pct}_{foot}", material, foot, "std", [(grid_box, f"{pct}%", "pad")], pct)
            for base, region in ((26, 14), (26, 32), (38, 20), (20, 38)):
                add(
                    f"{tag}_off_{base}_{region}_{foot}",
                    material,
                    foot,
                    "std",
                    [(grid_box, f"{region}%", "pad")],
                    base,
                )
            add(f"{tag}_real_{foot}", material, foot, "real", None, 26)
    if limit is not None:
        cases = cases[:limit]
    return cases, _write_stl, _write_regions


def _apply_flags(mode: str) -> None:
    os.environ["VS_APEX_CORE_NATIVE"] = "1"
    os.environ["VERTEXSLICE_APEXLIGHT_NATIVE"] = "1"
    # Real-size meshes exceed the 25s production cap. The default in code stays 25.
    os.environ["VS_APEX_CORE_NATIVE_TIMEOUT_S"] = "180"
    if mode == "on":
        os.environ["VERTEXSLICE_WALL_SIMPLIFY"] = "1"
        os.environ["VERTEXSLICE_RETRACT_OPTIMIZE"] = "1"
        os.environ["VERTEXSLICE_MOTION_OPTIMIZE"] = "1"
    else:
        for name in (
            "VERTEXSLICE_WALL_SIMPLIFY",
            "VERTEXSLICE_RETRACT_OPTIMIZE",
            "VERTEXSLICE_MOTION_OPTIMIZE",
            "VERTEXSLICE_APEXCORE_FIXED_GYROID",
        ):
            os.environ.pop(name, None)


def _slice_direct(case, root: Path, write_stl, write_regions) -> dict:
    from server.chains.apex_core import run_apex_core
    from server.chains.apex_light import run_apex_light
    from server.region_infill import verify_sliced_regions

    work = root / case["name"]
    work.mkdir(parents=True, exist_ok=True)
    if case["mods"] is None:
        src = work / "model.stl"
        write_stl(src, case["mesh"])
    else:
        src = work / "model.3mf"
        write_regions(src, case["mesh"], case["mods"])
    overrides = {"sparse_infill_density": f"{case['base']}%"}
    t0 = time.perf_counter()
    try:
        if case["material"] == "apex_core":
            path, stats = run_apex_core(src, work_dir=work / "out", process_overrides=overrides)
        else:
            path, stats = run_apex_light(src, work_dir=work / "out", process_overrides=overrides)
    except Exception as exc:
        return {
            "name": case["name"],
            "status": "error",
            "error": f"{type(exc).__name__}: {exc}"[:500],
            "seconds": round(time.perf_counter() - t0, 3),
            "triangles": case["triangles"],
        }
    chain_s = time.perf_counter() - t0
    text = path.read_text(encoding="utf-8", errors="replace")
    verify_s = 0.0
    verified = prepared = None
    reason = ""
    measured = None
    if case["mods"] is not None:
        t1 = time.perf_counter()
        report = verify_sliced_regions(
            src,
            text,
            material=case["material"],
            global_density_pct=float(case["base"]),
            engine="native",
            placement=stats.get("_region_placement"),
        )
        verify_s = time.perf_counter() - t1
        verified = report["verified"]
        prepared = report["prepared"]
        if report["regions"]:
            measured = [item["measured_pct"] for item in report["regions"]]
            reason = report["regions"][0]["reason"]
    elapsed = float(stats.get("elapsed_s") or 0)
    prep = max(0.0, chain_s - elapsed)
    return {
        "name": case["name"],
        "status": "ok",
        "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
        "bytes": len(text.encode("utf-8")),
        "seconds": round(chain_s + verify_s, 3),
        "prep_s": round(prep, 3),
        "slice_s": round(elapsed, 3),
        "verify_s": round(verify_s, 3),
        "queue_s": 0.0,
        "first_extrude": _first_extrude(text),
        "toe_first": _toe_first(text),
        "leaders": stats.get("native_leaders"),
        "foot": stats.get("native_foot"),
        "outside_mm": _outside_mm(text, _placed_stl(src)),
        "verified": verified,
        "prepared": prepared,
        "measured_pct": measured,
        "reason": reason,
        "rss_kb": _rss_kb(),
        "triangles": case["triangles"],
        "error": "",
    }


def child() -> int:
    role = os.environ["PROOF_ROLE"]
    if role == "parallel":
        return _parallel_rows(os.environ.get("PROOF_LIMIT"))
    flags = os.environ.get("PROOF_FLAGS", "on")
    limit = os.environ.get("PROOF_LIMIT")
    _apply_flags(flags)
    root_path = LIVE if role == "baseline" else REPO
    sys.path.insert(0, str(root_path))
    sys.path.insert(0, str(root_path / "experiments" / "native_slicer_handoff" / "engine"))
    os.chdir(root_path)
    cases, write_stl, write_regions = build_cases(int(limit) if limit else None)
    # build_cases puts the repo on sys.path. The slice has to import this role's tree.
    sys.path.insert(0, str(root_path / "experiments" / "native_slicer_handoff" / "engine"))
    sys.path.insert(0, str(root_path))
    out_dir = Path(os.environ.get("PROOF_WORKDIR", "/tmp/vs-proof-work")) / f"{role}-{flags}"
    out_dir.mkdir(parents=True, exist_ok=True)
    rows = []
    for case in cases:
        print(f"case {role} {flags} {case['name']}", file=sys.stderr, flush=True)
        rows.append(_slice_direct(case, out_dir, write_stl, write_regions))
    print("PROOF_JSON", flush=True)
    print(json.dumps({"role": role, "flags": flags, "rows": rows}), flush=True)
    return 0


def _run_role(role: str, flags: str, limit: str | None) -> dict:
    import subprocess

    env = os.environ.copy()
    env["PROOF_ROLE"] = role
    env["PROOF_FLAGS"] = flags
    env["PYTHONPATH"] = str(LIVE if role == "baseline" else REPO)
    if limit:
        env["PROOF_LIMIT"] = limit
    else:
        env.pop("PROOF_LIMIT", None)
    for name in ("VERTEXSLICE_SLICE_WORKERS", "VERTEXSLICE_SLICE_EXECUTOR", "VERTEXSLICE_SLICE_ALLOW_FAKE"):
        env.pop(name, None)
    print(f"=== {role} flags={flags}", flush=True)
    proc = subprocess.run(
        [sys.executable, str(Path(__file__).resolve())],
        cwd=str(REPO),
        env=env,
        text=True,
        stdout=subprocess.PIPE,
    )
    if proc.returncode != 0:
        print(proc.stdout[-2000:])
        raise SystemExit(proc.returncode or 1)
    marker = proc.stdout.rfind("PROOF_JSON")
    if marker < 0:
        print(proc.stdout[-2000:])
        raise SystemExit("missing PROOF_JSON")
    return json.loads(proc.stdout[marker:].split("\n", 1)[1])


def _parallel_rows(limit: str | None) -> dict:
    """Two real feet at once, plus one cancel and one timeout beside a live slice."""
    os.environ["VERTEXSLICE_SLICE_WORKERS"] = "2"
    os.environ["VERTEXSLICE_SLICE_EXECUTOR"] = "process"
    os.environ["VERTEXSLICE_SLICE_ALLOW_FAKE"] = "1"
    _apply_flags(os.environ.get("PROOF_FLAGS", "on"))
    sys.path.insert(0, str(REPO))
    sys.path.insert(0, str(REPO / "experiments" / "native_slicer_handoff" / "engine"))
    cases, write_stl, write_regions = build_cases(int(limit) if limit else None)
    from server.app import slice_queue
    from server.jobs import PreparedSlice
    from server.profile_registry import get_profile

    work = Path("/tmp/vs-proof-parallel")
    work.mkdir(parents=True, exist_ok=True)
    slice_queue.start()
    rows = []

    def _prep(case, timeout_s: int, filename: str | None = None):
        folder = work / case["name"]
        folder.mkdir(parents=True, exist_ok=True)
        if case["mods"] is None:
            src = folder / "model.stl"
            write_stl(src, case["mesh"])
        else:
            src = folder / "model.3mf"
            write_regions(src, case["mesh"], case["mods"])
        profile = get_profile(PROFILE, material=case["material"])
        return PreparedSlice(
            model_bytes=src.read_bytes(),
            suffix=src.suffix,
            filename=filename or src.name,
            profile_id=PROFILE,
            material_id=case["material"],
            profile=profile,
            overrides={"sparse_infill_density": f"{case['base']}%", "print_direction": "toe_first"},
            belt_insole_place=True,
            timeout_s=timeout_s,
        )

    def _finish(item, case, t0, cancelled_pid=None):
        item.done.wait(400)
        headers = item.headers or {}
        text = item.text or ""
        pid = cancelled_pid or item.worker_pid
        alive = None
        if pid:
            try:
                os.kill(int(pid), 0)
                alive = True
            except ProcessLookupError:
                alive = False
        return {
            "name": case["name"] if case else item.prepared.filename if item.prepared else "",
            "status": "ok" if item.error is None else type(item.error).__name__,
            "error": "" if item.error is None else str(item.error)[:300],
            "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest() if text else "",
            "seconds": round(time.perf_counter() - t0, 3),
            "queue_s": headers.get("X-Queue-Wait-Seconds", ""),
            "prep_s": headers.get("X-Prep-Seconds", ""),
            "slice_s": headers.get("X-Slice-Seconds", ""),
            "verify_s": headers.get("X-Region-Verify-Seconds", ""),
            "pid": item.worker_pid,
            "temp": headers.get("X-Slice-Temp", ""),
            "cancelled_pid_alive": alive,
            "first_extrude": _first_extrude(text) if text else "",
            "toe_first": _toe_first(text) if text else False,
        }

    # Cancel one real foot while the other is slicing.
    by_name = {case["name"]: case for case in cases}
    left = by_name.get("core_std_L") or (cases[0] if cases else None)
    right = by_name.get("core_std_R") or (cases[1] if len(cases) > 1 else None)
    if left is not None and right is not None and left is not right:
        print(f"cancel-pair {left['name']} {right['name']}", file=sys.stderr, flush=True)
        t0 = time.perf_counter()
        a = slice_queue.submit_sync(_prep(left, 260))
        b = slice_queue.submit_sync(_prep(right, 260))
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline and (not a.worker_pid or not b.worker_pid):
            time.sleep(0.05)
        time.sleep(1.0)
        slice_queue.cancel(a)
        rows.append(_finish(a, left, t0, cancelled_pid=a.worker_pid))
        rows.append(_finish(b, right, t0))
        rows[-2]["phase"] = "cancel"
        rows[-1]["phase"] = "cancel-survivor"

    # Timeout one fake child beside one real slice.
    if cases:
        real = cases[0]
        print(f"timeout-pair fake {real['name']}", file=sys.stderr, flush=True)
        t0 = time.perf_counter()
        slow = slice_queue.submit_sync(
            PreparedSlice(
                model_bytes=b"solid x\nendsolid x\n",
                suffix=".stl",
                filename="fake:sleep:30",
                profile_id=PROFILE,
                material_id="apex_core",
                profile=object(),
                overrides={"sparse_infill_density": "26%", "print_direction": "toe_first"},
                belt_insole_place=True,
                timeout_s=1,
            )
        )
        fast = slice_queue.submit_sync(_prep(real, 260))
        rows.append(_finish(slow, None, t0, cancelled_pid=None))
        row = _finish(fast, real, t0)
        row["phase"] = "timeout-survivor"
        row["name"] = real["name"]
        rows.append(row)
        rows[-2]["phase"] = "timeout"
        rows[-2]["name"] = "fake-sleep"

    grouped: dict[str, list] = {}
    for case in cases:
        grouped.setdefault(case["name"].rsplit("_", 1)[0], []).append(case)
    pairs = list(grouped.values())
    for group in pairs:
        print("pair " + " ".join(case["name"] for case in group), file=sys.stderr, flush=True)
        t0 = time.perf_counter()
        items = [slice_queue.submit_sync(_prep(case, 260)) for case in group]
        for case, item in zip(group, items):
            row = _finish(item, case, t0)
            row["phase"] = "parallel"
            rows.append(row)
    if slice_queue._process_pool is not None:
        slice_queue._process_pool.shutdown(wait=True)
    print("PROOF_JSON", flush=True)
    print(json.dumps({"role": "parallel", "rows": rows}), flush=True)
    return 0


def main() -> int:
    if os.environ.get("PROOF_ROLE"):
        return child()
    if not (LIVE / "server" / "app.py").is_file():
        print(f"missing live tree at {LIVE}", file=sys.stderr)
        return 1
    limit = os.environ.get("PROOF_LIMIT")
    flags = os.environ.get("PROOF_FLAGS", "on,off").split(",")
    reports = {}
    for flag in flags:
        reports[flag] = {
            "baseline": _run_role("baseline", flag, limit),
            "combined": _run_role("combined", flag, limit),
        }
        if flag == "on":
            reports[flag]["parallel"] = _run_role("parallel", flag, limit)
    path = Path("/tmp/slice-combined-proof.json")
    path.write_text(json.dumps(reports), encoding="utf-8")
    print(path)
    mismatches = []
    for flag, pair in reports.items():
        base = {row["name"]: row for row in pair["baseline"]["rows"]}
        comb = {row["name"]: row for row in pair["combined"]["rows"]}
        for name, left in base.items():
            right = comb.get(name)
            if right is None:
                mismatches.append(f"{flag} missing combined {name}")
                continue
            if left.get("status") != "ok" or right.get("status") != "ok":
                same = left.get("status") == right.get("status") == "error"
                kind_l = str(left.get("error", "")).split(":", 1)[0]
                kind_r = str(right.get("error", "")).split(":", 1)[0]
                if same and kind_l == kind_r:
                    print(f"BOTH_ERROR {flag} {name} {kind_l}")
                else:
                    mismatches.append(
                        f"{flag} {name} status {left.get('status')} vs {right.get('status')} {right.get('error')}"
                    )
                continue
            if left["sha256"] != right["sha256"]:
                mismatches.append(f"{flag} sha {name}")
            for prow in reports[flag].get("parallel", {}).get("rows", []):
                if prow.get("name") == name and prow.get("phase") in ("parallel", "cancel-survivor", "timeout-survivor"):
                    if prow.get("status") == "ok" and prow.get("sha256") != right["sha256"]:
                        mismatches.append(f"{flag} parallel sha {name} {prow.get('phase')}")
            print(
                f"ROW {flag} {name} sha={left['sha256'][:12]} "
                f"base={left['seconds']}s comb={right['seconds']}s "
                f"slice={right['slice_s']} prep={right['prep_s']} verify={right['verify_s']} "
                f"first={right['first_extrude'][:48]} toe={right['toe_first']} "
                f"leaders={right['leaders']} outside={right['outside_mm']} "
                f"tris={right['triangles']} rss={right['rss_kb']}"
            )
        for prow in reports[flag].get("parallel", {}).get("rows", []):
            if prow.get("phase") in ("cancel", "cancel-survivor", "timeout", "timeout-survivor"):
                print(
                    f"ISO {flag} {prow.get('phase')} {prow.get('name')} status={prow.get('status')} "
                    f"pid={prow.get('pid')} cancelled_alive={prow.get('cancelled_pid_alive')} "
                    f"sha={str(prow.get('sha256'))[:12]}"
                )
            if prow.get("phase") == "cancel" and prow.get("cancelled_pid_alive") is not False:
                mismatches.append(f"{flag} cancel did not kill pid {prow.get('pid')}")
            if prow.get("phase") == "cancel" and prow.get("status") != "RequestCancelled":
                mismatches.append(f"{flag} cancel status {prow.get('status')}")
            if prow.get("phase") == "timeout" and prow.get("status") != "SliceTimeoutError":
                mismatches.append(f"{flag} timeout status {prow.get('status')} {prow.get('error')}")
            if prow.get("phase") == "timeout" and prow.get("cancelled_pid_alive") is not False:
                mismatches.append(f"{flag} timeout left pid {prow.get('pid')} alive")
    if mismatches:
        print("MISMATCH")
        for line in mismatches:
            print(line)
        return 1
    print("BYTE_MATCH")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
