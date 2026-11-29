#!/usr/bin/env python3
"""Grade one Phase 1 ramp candidate with the existing fail-closed floors.

Does not edit the candidate, does not import the slicer engine, and does not
change any threshold. A ramp result is not an insole result.
"""

from __future__ import annotations

import json
import re
import sys
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import fail_closed_grader as fc  # noqa: E402

G = fc.G
EXPECTED_SHA = "ded7b7f3ff1fbad04bea0940bec1e283ae339e49ff98313f83c31d6f99a64752"
STATION_RE = re.compile(r"STATION=[0-9.]+\s+THICKNESS=[0-9.]+\s+(SOLID|SPARSE)")


def annotate_regions(path: Path, parsed: dict) -> dict:
    """Copy SOLID/SPARSE off the candidate's own station comments.

    V3 used a longer comment prefix. The geometric checks are unchanged.
    """
    regions = []
    region = None
    started = False
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        if line.startswith(";LAYER_CHANGE") or line.startswith(";LAYER:"):
            if started:
                regions.append(region)
            started = True
            region = None
            continue
        match = STATION_RE.search(line)
        if match:
            region = match.group(1)
    if started:
        regions.append(region)
    layers = parsed["layers"]
    if len(regions) != len(layers):
        return {"matched": False, "comments": len(regions), "layers": len(layers)}
    for layer, label in zip(layers, regions):
        layer["region"] = label
    return {
        "matched": True,
        "n_sparse": sum(1 for label in regions if label == "SPARSE"),
        "n_solid": sum(1 for label in regions if label == "SOLID"),
        "n_unlabeled": sum(1 for label in regions if label is None),
    }


def speeds_of(parsed) -> dict:
    outer = Counter()
    for layer in parsed["layers"]:
        for move in layer["moves"]:
            if move.get("feature") != "Outer wall" or not fc._extrudes(move) or not move.get("f"):
                continue
            if abs(move["x1"] - move["x0"]) + abs(move["y1"] - move["y0"]) < 1e-6:
                continue
            outer[round(move["f"] / 60.0, 3)] += 1
    return {"outer_wall_mm_s": dict(outer)}


def main() -> None:
    if len(sys.argv) != 2:
        raise SystemExit("usage: grade_phase1_candidate.py <ramp_candidate.gcode>")
    path = Path(sys.argv[1]).resolve()
    fc._refuse_engine(path)
    digest = fc._sha256(path)
    if digest != EXPECTED_SHA:
        payload = {
            "overall": "FAIL",
            "checks": [fc.fail("FILE-HASH", digest, EXPECTED_SHA).as_dict()],
            "stopped": True,
        }
        print(json.dumps(payload, indent=2))
        raise SystemExit(1)

    text = path.read_text(encoding="utf-8", errors="replace")
    lines = text.splitlines()
    header = "\n".join(lines[:40])
    x_and_z = 0
    for line in lines:
        cmd = line.split(";", 1)[0]
        if not cmd.startswith(("G0", "G1", "G00", "G01")):
            continue
        words = {token[0] for token in cmd.split()[1:] if token and token[0] in "XYZ"}
        if "X" in words and "Z" in words:
            x_and_z += 1

    cli = fc.run_production_cli(path)
    rules = fc.forced_rule_report(text)
    baseline = fc.v3_baseline_bundle()
    parsed = G.parse_ramp(path)
    regions = annotate_regions(path, parsed)
    clear = fc.clearance_report(parsed)
    surface = fc.surface_report(parsed)
    seam = fc.grade_seam(parsed)
    walls = G.wall_overlap(parsed)
    gyro = G.gyroid_metrics(parsed)
    flows = G.flow_and_efix(parsed)
    uns = fc.unsupported_report(parsed)
    z_values = [layer["z_comment"] for layer in parsed["layers"] if layer.get("z_comment") is not None]
    widths = fc._widths(parsed)

    checks = [
        fc.ok("FILE-HASH", digest, EXPECTED_SHA),
        rules["header"],
        rules["r3"],
        cli["check"],
        *fc.grade_clearance(parsed, clear, baseline=baseline["clearance"]),
        fc.grade_layer_transitions_vs_v3(parsed, clear),
        fc.grade_surface_vs_v3(parsed, baseline["surface"])[0],
        seam[0],
        fc.grade_span("WALL-OVERLAP", walls.get("overlap"), fc.WALL_OVERLAP_MM, fc.WALL_OVERLAP_TOL_MM, "no wall pairs"),
        fc.grade_span("GYROID-ANCHOR", gyro.get("chain_overlap"), fc.ANCHOR_MM, fc.ANCHOR_TOL_MM, "no gyroid chains"),
    ]
    if gyro.get("adjacent_n"):
        checks.extend(fc.grade_adjacent(
            gyro["adjacent_overlap"]["p50"],
            gyro["adjacent_positive_fraction"],
            gyro.get("adjacent_min"),
            reference_median_mm=fc.PHASE1_CANDIDATE_ADJ_MEDIAN_MM,
            reference_fraction=fc.PHASE1_CANDIDATE_ADJ_FRAC,
        ))
    else:
        checks.append(fc.fail("GYROID-ADJACENT-MEDIAN", "no adjacent samples", f">= {fc.ADJACENT_MEDIAN_MIN_MM:.3f} mm"))
        checks.append(fc.fail("GYROID-ADJACENT-FRACTION", "no adjacent samples", f">= {fc.ADJACENT_FRACTION_MIN:.3f}"))
    checks.append(fc.grade_width(min(widths) if widths else None))
    checks.append(fc.grade_layer_z(z_values))
    if flows.get("peak"):
        peak = flows["peak"]
        checks.extend(fc.grade_flow(peak["q"], f"layer {peak.get('layer')} {peak.get('feature')}"))
    else:
        checks.extend(fc.grade_flow(float("inf"), "no extrusion"))
    checks.extend(fc.grade_unsupported_length(uns["max_run_mm"]))

    # These rows are not clearance. They are the forced gate methods.
    gate_note = {
        "not_clearance": True,
        "detected_header": rules["header"].measured,
        "fail_rules": rules["fail_rules"],
        "warn_rules": rules["warn_rules"],
        "r3": "FAIL" if "R3-NO-Z-ONLY" in rules["fail_rules"] else "no R3 fail",
        "r7": "FAIL" if any(name.startswith("R7") for name in rules["fail_rules"]) else "no R7 fail",
        "r11": "FAIL" if any(name.startswith("R11") for name in rules["fail_rules"]) else "no R11 fail",
        "r8": "WARN" if any(name.startswith("R8") for name in rules["warn_rules"]) else (
            "FAIL" if any(name.startswith("R8") for name in rules["fail_rules"]) else "no R8 warn"
        ),
    }

    advances = clear.get("advances") or []
    compact = [
        {
            "line": a["line"],
            "dx": round(a["dx"], 5),
            "dy": round(a["dy"], 5),
            "dz": round(a["dz"], 5),
            "has_x": a["has_x"],
            "n_belt_beads": a["n_belt_beads"],
            "center_mm": round(a["center_mm"], 4),
            "nozzle_mm": round(a["nozzle_mm"], 4),
            "return_center_mm": round(a["return_center_mm"], 4),
            "return_nozzle_mm": round(a["return_nozzle_mm"], 4),
        }
        for a in advances
    ]
    clear_public = {key: value for key, value in clear.items() if key != "advances"}
    payload = {
        "file": str(path),
        "sha256": digest,
        "overall": fc.overall(checks),
        "authorized_to_print": False,
        "checks": [c.as_dict() for c in checks],
        "header_text": {
            "experimental_unauthorized": "UNAUTHORIZED" in header and "EXPERIMENTAL" in header,
            "phase1_clearance_fail_comment": "PHASE1_CLEARANCE FAIL" in header,
            "says_substitute_gyroid": "substitute gyroid" in text[:2500] and "not the original gyroid" in text[:2500],
            "says_not_a_sideways_chord": "not a sideways chord" in text[:2500],
        },
        "cli": {
            "exit_code": cli["exit_code"],
            "slicer_skip": "SLICER-SKIP" in cli["output"],
            "check": cli["check"].as_dict(),
            "worker_claim_exit_2": cli["exit_code"] == 2,
        },
        "forced_gate_rules_are_not_clearance": gate_note,
        "x_and_z_on_same_move": x_and_z,
        "regions": regions,
        "clearance": clear_public,
        "advances": compact,
        "surface_bands": surface["bands"],
        "surface_bad": surface["bad"],
        "surface_bad_head": surface["bad_head"],
        "surface_closest_would_call_belt": surface["n_closest_band_would_call_belt"],
        "surface_draw_order_would_clear": surface["n_deposition_order_would_clear"],
        "wall_overlap": walls.get("overlap"),
        "anchor": gyro.get("chain_overlap"),
        "n_chains": gyro.get("n_chains"),
        "adjacent_n": gyro.get("adjacent_n"),
        "adjacent_median_mm": (gyro.get("adjacent_overlap") or {}).get("p50"),
        "adjacent_fraction": gyro.get("adjacent_positive_fraction"),
        "adjacent_min_mm": gyro.get("adjacent_min"),
        "flow_peak": flows.get("peak"),
        "efix_median_ratio": {k: (v or {}).get("p50") for k, v in flows.get("e_over_prediction", {}).items()},
        "unsupported": {
            "max_run_mm": uns["max_run_mm"],
            "min_support_overlap_mm": uns["min_support_overlap_mm"],
            "min_support": uns["min_support"],
            "n_extrusions": uns["n_extrusions"],
        },
        "layer_z_n": len(z_values),
        "speeds": speeds_of(parsed),
        "determinism": "NOT VERIFIED",
        "insole": "not graded; a ramp is not an insole",
        "floors": {
            "contact_max_mm": fc.CONTACT_MAX_MM,
            "adjacent_median_min_mm": fc.ADJACENT_MEDIAN_MIN_MM,
            "adjacent_fraction_min": fc.ADJACENT_FRACTION_MIN,
            "wall_mm": fc.WALL_OVERLAP_MM,
            "wall_tol_mm": fc.WALL_OVERLAP_TOL_MM,
            "unsupported_max_mm": fc.UNSUPPORTED_MAX_MM,
            "ramp_flow_max": fc.RAMP_FLOW_MAX,
            "abs_flow_max": fc.ABS_FLOW_MAX,
        },
    }
    out = HERE / "phase1_candidate_grade.json"
    out.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    print(fc.dumps_checks(checks))
    print("overall", payload["overall"])
    print("cli_exit", cli["exit_code"], "skip", payload["cli"]["slicer_skip"])
    print("beaded", clear["n_beaded"], "clear", clear["n_beaded_clear"], "with_x", clear["n_with_x"])
    print("return_nozzle", clear["beaded_return_nozzle_min_mm"], clear["beaded_return_nozzle_max_mm"])
    print("wrote", out)


if __name__ == "__main__":
    main()
