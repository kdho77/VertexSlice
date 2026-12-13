"""Slice one STL through the server path and print a one-line JSON report.

Usage: python pr110_slice_one.py STL PRINTER MATERIAL PROFILE OUT_GCODE

Uses whatever engine files are already installed under /app. The proof driver
swaps the live image files and the PR #110 files before each process. This
script does not read patient data and is not copied into the image.
"""
from __future__ import annotations

import asyncio
import hashlib
import io
import json
import os
import resource
import sys
import time
from pathlib import Path

os.environ.setdefault("VS_APEX_CORE_NATIVE", "1")
os.environ.setdefault("VERTEXSLICE_APEXLIGHT_NATIVE", "1")
os.environ.setdefault("VS_APEX_CORE_NATIVE_TIMEOUT_S", "180")
os.environ.setdefault("ORCA_RESOURCES", "/app/resources")
os.environ.setdefault("ORCA_SLICER_BIN", "/app/bin/orca-slicer")
os.environ.setdefault("PYTHONPATH", "/app")

sys.path.insert(0, "/app")
sys.path.insert(0, "/app/validation")
sys.path.insert(0, "/app/scripts/g2b_heelmod")


def _peak_kb() -> int:
    # Linux ru_maxrss is kilobytes.
    return int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)


def _metrics(text: str) -> dict:
    from check_travel_wall_crossings import analyze
    from native_validate import _scan_gcode

    sys.path.insert(0, "/app/experiments/native_slicer_handoff/engine")
    walls = analyze(text)
    scan = _scan_gcode(text, hand=False)
    time_s = ""
    estimated = ""
    for line in text.splitlines():
        if not time_s and line.startswith(";TIME:"):
            time_s = line.split(":", 1)[1].strip()
        elif not estimated and line.startswith("; estimated printing time (normal mode) = "):
            estimated = line.split("=", 1)[1].strip()
        if time_s and estimated:
            break
    return {
        "bad_e": int(scan["bad_e"]),
        "perimeter_crossings": int(walls["totals"]["perimeter_crossings"]),
        "inner_crossings": int(walls["totals"].get("inner_crossings", 0)),
        "print_time_s": time_s,
        "print_time_estimated": estimated,
        "bytes": len(text.encode()),
        "sha256": hashlib.sha256(text.encode()).hexdigest(),
        "lines": text.count("\n") + (0 if text.endswith("\n") or not text else 1),
    }


async def _slice(stl: Path, printer: str, material: str, profile: str) -> tuple[str, dict]:
    from starlette.datastructures import UploadFile
    from server import app as server_app

    upload = UploadFile(file=io.BytesIO(stl.read_bytes()), filename=stl.name)
    prepared = await server_app._validated_slice(
        profile,
        upload,
        None,
        None,
        "toe_first",
        True,
        material,
        printer,
    )
    return server_app.run_prepared_slice(prepared)


_ENGINE_FILES = (
    "experiments/native_slicer_handoff/engine/native_orthotic.py",
    "experiments/native_slicer_handoff/engine/native_validate.py",
    "validation/belt_gcode_gate.py",
)


def _install_engine() -> None:
    """Copy PR110_ENGINE_SRC onto /app before the slicer is imported."""
    raw = os.environ.get("PR110_ENGINE_SRC", "").strip()
    if not raw:
        return
    src = Path(raw)
    for rel in _ENGINE_FILES:
        target = Path("/app") / rel
        target.write_bytes((src / rel).read_bytes())


def main() -> int:
    _install_engine()
    if len(sys.argv) != 6:
        print(
            "usage: python pr110_slice_one.py STL PRINTER MATERIAL PROFILE OUT_GCODE",
            file=sys.stderr,
        )
        return 2
    stl = Path(sys.argv[1])
    printer = sys.argv[2]
    material = sys.argv[3]
    profile = sys.argv[4]
    out = Path(sys.argv[5])
    repeat = max(1, int(os.environ.get("PR110_REPEAT", "1")))
    warm = os.environ.get("PR110_WARM", "").strip() == "1"
    failed = 0
    for index in range(repeat):
        started = time.perf_counter()
        report: dict = {
            "stl": stl.name,
            "printer": printer,
            "material": material,
            "profile": profile,
            "run": index,
            "warmup": bool(warm and index == 0),
        }
        try:
            text, headers = asyncio.run(_slice(stl, printer, material, profile))
        except Exception as exc:
            failed += 1
            report.update(
                {
                    "ok": False,
                    "error": str(exc),
                    "travel_inside": None,
                    "elapsed_s": round(time.perf_counter() - started, 3),
                    "peak_rss_kb": _peak_kb(),
                }
            )
            print(json.dumps(report, sort_keys=True), flush=True)
            continue
        slice_s = time.perf_counter() - started
        peak_after_slice = _peak_kb()
        dest = out if repeat == 1 else out.with_name(f"{out.stem}_{index}{out.suffix}")
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(text)
        if index == repeat - 1:
            report.update(_metrics(text))
        report.update(
            {
                "ok": True,
                # The server slice raises before writing when travel_inside fails.
                "travel_inside": 0,
                "elapsed_s": round(slice_s, 3),
                "metrics_s": round(time.perf_counter() - started - slice_s, 3),
                "peak_rss_kb": peak_after_slice,
                "x_printer": headers.get("X-Printer", ""),
                "x_peak_rss_kb": headers.get("X-Peak-RSS-KB", ""),
                "x_slice_seconds": headers.get("X-Slice-Seconds", ""),
                "bytes": len(text.encode()),
            }
        )
        print(json.dumps(report, sort_keys=True), flush=True)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
