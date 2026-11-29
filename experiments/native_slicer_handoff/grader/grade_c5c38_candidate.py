#!/usr/bin/env python3
"""Independent grade of ramp_candidate.gcode at c5c38f86 vs V3 and 38f59a1."""

from __future__ import annotations

import difflib
import json
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
sys.path.insert(0, str(HERE))

import fail_closed_grader as fc  # noqa: E402
from grade_phase1_candidate import annotate_regions  # noqa: E402

G = fc.G
NEW_SHA = "36553dc98c0665c9ec229eba8a730d6049fe1fa88ba7e30c1a094faf1c4dc07f"
OLD_SHA = "ded7b7f3ff1fbad04bea0940bec1e283ae339e49ff98313f83c31d6f99a64752"
V3 = REPO / "experiments/native_slicer_handoff/references/approved_ramp_v3.gcode"
AXIS = re.compile(r"\b([XYZEF])(-?(?:\d+\.?\d*|\.\d+))")


def _axis_words(cmd: str) -> dict[str, float]:
    return {m.group(1): float(m.group(2)) for m in AXIS.finditer(cmd)}


def parse_modal_z_blocks(path: Path) -> list[dict]:
    """Extract each bare G1 Z F600 and the nearby retract/unretract context."""
    x = y = z = None
    abs_xyz = True
    blocks = []
    pending = None
    ctx_before = []
    for lineno, raw in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
        line = raw.strip()
        if line.startswith(";LAYER_CHANGE"):
            ctx_before = []
        cmd = line.split(";", 1)[0].strip()
        if not cmd:
            continue
        parts = cmd.split()
        code = parts[0].upper()
        if code == "G90":
            abs_xyz = True
            continue
        if code == "G91":
            abs_xyz = False
            continue
        if code not in ("G0", "G1", "G00", "G01"):
            continue
        words = _axis_words(cmd)
        has = set(words)
        if "X" in has:
            x = words["X"] if abs_xyz else (x or 0) + words["X"]
        if "Y" in has:
            y = words["Y"] if abs_xyz else (y or 0) + words["Y"]
        if "Z" in has:
            z = words["Z"] if abs_xyz else (z or 0) + words["Z"]
        if "Z" in has and "X" not in has and "Y" not in has and "E" not in has:
            f = words.get("F")
            entry = {
                "line": lineno,
                "cmd": cmd,
                "z": z,
                "x_modal": x,
                "y_modal": y,
                "f": f,
                "before": list(ctx_before[-4:]),
                "after": None,
            }
            blocks.append(entry)
            pending = entry
            ctx_before = []
            continue
        ctx_before.append((lineno, cmd))
        if pending and "E" in has and words.get("E", 0) > 0.01:
            pending["after"] = (lineno, cmd)
            pending = None
    return blocks


def v3_z_blocks() -> list[dict]:
    return parse_modal_z_blocks(V3)


def compare_layer_advances(new_path: Path) -> dict:
    v3 = v3_z_blocks()
    neu = parse_modal_z_blocks(new_path)
    diffs = []
    n = min(len(v3), len(neu))
    for i in range(n):
        a, b = v3[i], neu[i]
        row = {}
        if abs((a["z"] or 0) - (b["z"] or 0)) > 1e-6:
            row["z_mismatch"] = (a["z"], b["z"])
        if a.get("f") != b.get("f") and not (a.get("f") == 600 and b.get("f") == 600):
            row["f_mismatch"] = (a.get("f"), b.get("f"))
        if abs((a.get("x_modal") or 140) - (b.get("x_modal") or 140)) > 1e-3:
            row["x_modal"] = (a.get("x_modal"), b.get("x_modal"))
        if abs((a.get("y_modal") or 0.09) - (b.get("y_modal") or 0.09)) > 1e-3:
            row["y_modal"] = (a.get("y_modal"), b.get("y_modal"))
        if a["before"] != b["before"]:
            row["before_diff"] = {"v3": a["before"], "new": b["before"]}
        if (a.get("after") or (None, None))[1] != (b.get("after") or (None, None))[1]:
            row["after_diff"] = {"v3": a.get("after"), "new": b.get("after")}
        if a["cmd"] != b["cmd"]:
            row["cmd"] = {"v3": a["cmd"], "new": b["cmd"]}
        if row:
            diffs.append({"index": i + 1, "v3_line": a["line"], "new_line": b["line"], **row})
    y_lift = 0
    for line in new_path.read_text().splitlines():
        cmd = line.split(";", 1)[0]
        if re.search(r"\bG[01]\b.*\bY\b.*\bZ\b", cmd) or re.search(r"\bG[01]\b.*\bZ\b.*\bY\b", cmd):
            y_lift += 1
    after_return = 0
    prev_z = False
    for line in new_path.read_text().splitlines():
        cmd = line.split(";", 1)[0].strip()
        if not cmd.startswith("G1"):
            prev_z = bool(re.search(r"\bZ\b", cmd) and "X" not in cmd and "Y" not in cmd)
            continue
        if prev_z and "Y0.090" in cmd.replace(" ", "") and "F12000" in cmd and "Z" not in cmd:
            after_return += 1
        prev_z = bool(re.search(r"\bZ\b", cmd) and "X" not in cmd and "Y" not in cmd)
    return {
        "v3_bare_z_count": len(v3),
        "new_bare_z_count": len(neu),
        "z_sequence_match": [a["z"] for a in v3] == [b["z"] for b in neu],
        "n_context_diffs": len(diffs),
        "context_diffs_head": diffs[:20],
        "y_z_combined_moves": y_lift,
        "y_return_immediately_after_z": after_return,
    }


def extrusion_sequence(path: Path) -> list[str]:
    parsed = G.parse_ramp(path)
    seq = []
    for layer in parsed["layers"]:
        for m in layer["moves"]:
            if not fc._extrudes(m):
                continue
            parts = [f"X{m['x1']:.5f}", f"Y{m['y1']:.5f}", f"E{m['e']:.5f}"]
            if m.get("f"):
                parts.append(f"F{int(m['f'])}")
            seq.append(" ".join(parts))
    return seq


def executable_diff(old_path: Path, new_path: Path) -> dict:
    def is_exec(line: str) -> bool:
        s = line.split(";", 1)[0].strip()
        return bool(s) and not s.startswith(";")

    old = [l for l in old_path.read_text().splitlines() if is_exec(l)]
    new = [l for l in new_path.read_text().splitlines() if is_exec(l)]
    sm = difflib.SequenceMatcher(a=old, b=new)
    changes = []
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            continue
        for k in range(max(i2 - i1, j2 - j1)):
            o = old[i1 + k] if i1 + k < i2 else None
            n = new[j1 + k] if j1 + k < j2 else None
            kind = "layer-advance" if (n or o) and re.search(r"\bG1\s+Z\b", (n or o) or "") and "Y" not in ((n or o).split(";")[0]) else (
                "retract" if (n or o) and re.search(r"\bE-\d", (n or o) or "") else "other"
            )
            if o == n:
                continue
            changes.append({"old": o, "new": n, "class": kind})
    return {
        "old_exec_lines": len(old),
        "new_exec_lines": len(new),
        "n_changed": len(changes),
        "changes_head": changes[:30],
        "extrusion_identical": extrusion_sequence(old_path) == extrusion_sequence(new_path),
        "extrusion_count_old": len(extrusion_sequence(old_path)),
        "extrusion_count_new": len(extrusion_sequence(new_path)),
    }


def gyroid_both(old_path: Path, new_path: Path) -> dict:
    rows = {}
    for label, path in (("38f59a1", old_path), ("c5c38f86", new_path)):
        parsed = G.parse_ramp(path)
        annotate_regions(path, parsed)
        g = G.gyroid_metrics(parsed)
        rows[label] = {
            "median_mm": (g.get("adjacent_overlap") or {}).get("p50"),
            "fraction": g.get("adjacent_positive_fraction"),
            "min_mm": g.get("adjacent_min"),
            "n_samples": g.get("adjacent_n"),
            "chains": g.get("n_chains"),
        }
    return rows


def grade_file(path: Path, digest: str) -> dict:
    baseline = fc.v3_baseline_bundle()
    text = path.read_text(encoding="utf-8", errors="replace")
    parsed = G.parse_ramp(path)
    annotate_regions(path, parsed)
    clear = fc.clearance_report(parsed)
    rules = fc.forced_rule_report(text)
    cli = fc.run_production_cli(path)
    checks = [
        fc.ok("FILE-HASH", digest, NEW_SHA),
        rules["header"],
        rules["r3"],
        cli["check"],
        *fc.grade_clearance(parsed, clear, baseline=baseline["clearance"]),
        fc.grade_layer_transitions_vs_v3(parsed, clear),
        *fc.grade_surface_vs_v3(parsed, baseline["surface"]),
        *fc.grade_seam(parsed),
    ]
    walls = G.wall_overlap(parsed)
    gyro = G.gyroid_metrics(parsed)
    checks.append(fc.grade_span("WALL-OVERLAP", walls.get("overlap"), fc.WALL_OVERLAP_MM, fc.WALL_OVERLAP_TOL_MM, "no wall pairs"))
    checks.append(fc.grade_span("GYROID-ANCHOR", gyro.get("chain_overlap"), fc.ANCHOR_MM, fc.ANCHOR_TOL_MM, "no gyroid chains"))
    if gyro.get("adjacent_n"):
        checks.extend(fc.grade_adjacent(
            gyro["adjacent_overlap"]["p50"],
            gyro["adjacent_positive_fraction"],
            gyro.get("adjacent_min"),
            reference_median_mm=fc.PHASE1_CANDIDATE_ADJ_MEDIAN_MM,
            reference_fraction=fc.PHASE1_CANDIDATE_ADJ_FRAC,
        ))
    flows = G.flow_and_efix(parsed)
    uns = fc.unsupported_report(parsed)
    return {
        "checks": [c.as_dict() for c in checks],
        "overall": fc.overall(checks),
        "clearance": {k: clear[k] for k in clear if k != "advances"},
        "surface": fc.surface_report(parsed),
        "rules": {
            "header": rules["header"].as_dict(),
            "r3": rules["r3"].as_dict(),
            "fail_rules": rules["fail_rules"],
            "warn_rules": rules["warn_rules"],
            "z_only_count": rules.get("z_only_count"),
        },
        "cli": {"exit_code": cli["exit_code"], "output_tail": cli["output"][-600:]},
        "gyroid": gyro,
        "walls": walls,
        "flows": flows,
        "unsupported": uns,
    }


def main() -> None:
    new_path = Path(sys.argv[1]).resolve()
    old_path = Path(sys.argv[2]).resolve()
    digest = fc._sha256(new_path)
    if digest != NEW_SHA:
        print(json.dumps({"overall": "FAIL", "stopped": True, "FILE-HASH": digest}))
        raise SystemExit(1)
    out = {
        "sha256": digest,
        "layer_advances": compare_layer_advances(new_path),
        "diff_prev": executable_diff(old_path, new_path),
        "gyroid_pair": gyroid_both(old_path, new_path),
        "grade_new": grade_file(new_path, digest),
        "surface_prev": fc.surface_report(G.parse_ramp(old_path)),
    }
    out_path = HERE / "phase1_candidate_c5c38_grade.json"
    out_path.write_text(json.dumps(out, indent=2, default=str) + "\n", encoding="utf-8")
    print(json.dumps({k: out[k] for k in ("sha256", "layer_advances", "diff_prev", "gyroid_pair")}, indent=2)[:4000])
    print("overall", out["grade_new"]["overall"])
    print("wrote", out_path)


if __name__ == "__main__":
    main()