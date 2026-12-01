#!/usr/bin/env python3
"""Apply t2979 continuous_walls + t3003 + t3014 to ApexLight base_t3018 (t3023)."""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

_ENGINE = Path(__file__).resolve().parent
REPO = _ENGINE.parents[2]
if str(_ENGINE) not in sys.path:
    sys.path.insert(0, str(_ENGINE))

from comb_travel import rewrite_listed, rewrite_text as comb_rewrite  # noqa: E402
from continuous_walls import rewrite_text as cw_rewrite  # noqa: E402

PHASE1 = REPO / "experiments" / "native_slicer_handoff" / "phase1"
BASE = PHASE1 / "ApexLight_Single_Insole_base_t3018.gcode"
OUTPUT = PHASE1 / "ApexLight_Single_Insole_NewToolpath_t3023.gcode"
CW_REPORT = PHASE1 / "continuous_walls_apexlight_t3023_report.json"
T3003_REPORT = PHASE1 / "comb_travel_apexlight_t3023_t3003_report.json"
T3014_REPORT = PHASE1 / "comb_travel_apexlight_t3023_t3014_report.json"

APEXCORE_T2962 = PHASE1 / "ApexCore_Single_Insole_InteriorTravel_t2962.gcode"
APEXCORE_T3014 = PHASE1 / "ApexCore_Single_Insole_ContinuousWalls_t3014.gcode"
APEXCORE_T3014_SHA = "1e5a8f266a83fceab811d4ece54542617239c1842aabaf2cf779f0966bb584d4"


def _sha_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _write_sha(path: Path) -> str:
    digest = _sha_bytes(path.read_bytes())
    path.with_suffix(path.suffix + ".sha256").write_text(digest + "\n", encoding="utf-8")
    return digest


def _apexcore_chain(text: str) -> str:
    t2979, _ = cw_rewrite(text)
    t3003, rep3003 = comb_rewrite(t2979)
    t3014, _ = rewrite_listed(t3003, rep3003.get("unrouted", []))
    return t3014


def verify_apexcore_reproduction() -> str:
    if not APEXCORE_T2962.is_file() or not APEXCORE_T3014.is_file():
        raise SystemExit("missing ApexCore t2962 or t3014 fixture in phase1")
    expect = _sha_bytes(APEXCORE_T3014.read_bytes())
    if expect != APEXCORE_T3014_SHA:
        raise SystemExit(f"ApexCore t3014 fixture sha mismatch: {expect}")
    got = _sha_bytes(_apexcore_chain(APEXCORE_T2962.read_text(encoding="utf-8")).encode("utf-8"))
    if got != APEXCORE_T3014_SHA:
        raise SystemExit(f"ApexCore chain sha mismatch: got {got} expected {APEXCORE_T3014_SHA}")
    return got


def apply_new_toolpath(base_text: str) -> tuple[str, dict]:
    t2979, cw_rep = cw_rewrite(base_text, require_closed_wall_loops=False)
    t3003, rep3003 = comb_rewrite(t2979)
    t3014, rep3014 = rewrite_listed(t3003, rep3003.get("unrouted", []))
    rep3014["t3003_unrouted_count"] = len(rep3003.get("unrouted", []))
    rep3014_path = T3014_REPORT
    rep3014_path.write_text(json.dumps(rep3014, indent=2) + "\n", encoding="utf-8")
    T3003_REPORT.write_text(json.dumps(rep3003, indent=2) + "\n", encoding="utf-8")
    report = {
        "continuous_walls": cw_rep,
        "comb_t3003": {k: rep3003[k] for k in ("rerouted", "kept", "unrouted_count", "method") if k in rep3003},
        "comb_t3014": {
            "routed_count": rep3014.get("routed_count"),
            "missed_count": len(rep3014.get("missed", [])),
        },
    }
    return t3014, report


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", type=Path, default=BASE)
    parser.add_argument("--output", type=Path, default=OUTPUT)
    parser.add_argument("--skip-apexcore-check", action="store_true")
    parser.add_argument("--verify-only", action="store_true", help="Only run ApexCore reproduction check")
    args = parser.parse_args(argv)

    if not args.skip_apexcore_check:
        sha = verify_apexcore_reproduction()
        print("apexcore_t3014_reproduced", sha)
    if args.verify_only:
        return 0

    if not args.base.is_file():
        raise SystemExit(f"missing base: {args.base}")
    text = args.base.read_text(encoding="utf-8")
    out_text, summary = apply_new_toolpath(text)

    PHASE1.mkdir(parents=True, exist_ok=True)
    cw_full = summary["continuous_walls"]
    (CW_REPORT).write_text(json.dumps(cw_full, indent=2) + "\n", encoding="utf-8")

    args.output.write_text(out_text, encoding="utf-8")
    out_sha = _write_sha(args.output)
    sidecar = PHASE1 / "new_toolpath_apexlight_t3023_summary.json"
    sidecar.write_text(
        json.dumps(
            {
                **summary,
                "base": str(args.base.name),
                "output": str(args.output.name),
                "output_sha256": out_sha,
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    print("output_sha256", out_sha)
    print(
        "cw_rerouted",
        cw_full.get("rerouted"),
        "t3003_rerouted",
        summary["comb_t3003"].get("rerouted"),
        "t3014_routed",
        summary["comb_t3014"].get("routed_count"),
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())