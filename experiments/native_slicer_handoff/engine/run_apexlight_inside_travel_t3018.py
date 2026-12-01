#!/usr/bin/env python3
"""Slice ApexLight base (production chain) and apply t3003 + t3014 comb travel."""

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
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from comb_travel import rewrite_listed, rewrite_text  # noqa: E402

PHASE1 = REPO / "experiments" / "native_slicer_handoff" / "phase1"
DEFAULT_STL = Path("/tmp/vertexslice-native-references/ApexCore_Single_Insole.stl")
STL_SHA = "8eabb8d5e04835d4ee9ee291d4d4c88ada71ab92ea1e8be7fe9c6dd875318649"
BASE = PHASE1 / "ApexLight_Single_Insole_base_t3018.gcode"
OUTPUT = PHASE1 / "ApexLight_Single_Insole_InsideTravel_t3018.gcode"
T3003_REPORT = PHASE1 / "comb_travel_apexlight_t3003_report.json"
T3014_REPORT = PHASE1 / "comb_travel_apexlight_t3014_report.json"


def _write_sha(path: Path) -> str:
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    path.with_suffix(path.suffix + ".sha256").write_text(digest + "\n", encoding="utf-8")
    return digest


def _slice_base(stl: Path, dest: Path) -> dict:
    from server.chains.apex_light import run_apex_light

    if hashlib.sha256(stl.read_bytes()).hexdigest() != STL_SHA:
        raise SystemExit(f"STL sha256 mismatch (expected {STL_SHA})")
    work = Path("/tmp/apex_light_t3018_work")
    out, stats = run_apex_light(stl, work_dir=work)
    dest.write_bytes(out.read_bytes())
    stats["base_sha256"] = _write_sha(dest)
    return stats


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stl", type=Path, default=DEFAULT_STL)
    parser.add_argument("--base", type=Path, default=BASE)
    parser.add_argument("--output", type=Path, default=OUTPUT)
    parser.add_argument("--skip-slice", action="store_true", help="Use existing base G-code")
    args = parser.parse_args(argv)

    if not args.skip_slice:
        if not args.stl.is_file():
            raise SystemExit(
                f"Missing STL {args.stl}. Run extract_references.py to /tmp/vertexslice-native-references."
            )
        print("slice", args.stl, "->", args.base, flush=True)
        stats = _slice_base(args.stl, args.base)
        print("base_sha256", stats["base_sha256"], "elapsed_s", stats.get("elapsed_s"), flush=True)
    elif not args.base.is_file():
        raise SystemExit(f"missing base: {args.base}")

    text = args.base.read_text(encoding="utf-8")
    t3003, rep3003 = rewrite_text(text)
    args.base.parent.mkdir(parents=True, exist_ok=True)
    T3003_REPORT.write_text(json.dumps(rep3003, indent=2) + "\n", encoding="utf-8")
    targets = rep3003.get("unrouted", [])
    t3014, rep3014 = rewrite_listed(t3003, targets)
    rep3014["t3003_unrouted_count"] = len(targets)
    T3014_REPORT.write_text(json.dumps(rep3014, indent=2) + "\n", encoding="utf-8")
    args.output.write_text(t3014, encoding="utf-8")
    out_sha = _write_sha(args.output)
    print("output_sha256", out_sha, "t3003_rerouted", rep3003["rerouted"], "t3014_routed", rep3014["routed_count"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())