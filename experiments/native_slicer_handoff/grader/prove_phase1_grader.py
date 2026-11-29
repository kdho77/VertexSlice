#!/usr/bin/env python3
"""Prove the fail-closed Phase 1 grader on V3 and on the negative controls.

Does not modify the production gate, does not pass --upload, and does not
read experiments/native_slicer_handoff/engine. Writes
negative_controls/results.json.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
sys.path.insert(0, str(HERE))

import fail_closed_grader as fc  # noqa: E402

G = fc.G
CTRL = HERE / "negative_controls"
PUBLIC = REPO / "experiments/native_slicer_handoff/references/approved_ramp_v3.gcode"
OUT = CTRL / "results.json"


def check_dict(c: fc.Check) -> dict:
    return c.as_dict()


def must_fail(name: str, checks: list[fc.Check], want: str) -> dict:
    hit = [c for c in checks if c.name == want]
    if not hit or hit[0].status != "FAIL":
        raise SystemExit(f"{name}: expected {want} FAIL, got {checks}")
    return {"file": name, "check": hit[0].name, "status": hit[0].status, "measured": hit[0].measured, "threshold": hit[0].threshold}


def main() -> None:
    fc.self_check()
    rows = []
    numeric = []

    gate = fc.gate_bytes_unchanged()
    if gate.status != "PASS":
        raise SystemExit(gate)

    # Production CLI. Exit 0 + SLICER-SKIP must be a grader FAIL.
    cli = fc.run_production_cli(PUBLIC)
    if "--upload" in " ".join(sys.argv):
        raise SystemExit("refusing --upload")
    naive_would_pass = cli["exit_code"] == 0
    rows.append({
        "file": "validation/belt_gcode_gate.py on references/approved_ramp_v3.gcode",
        "check": cli["check"].name,
        "status": cli["check"].status,
        "measured": cli["check"].measured,
        "threshold": cli["check"].threshold,
        "naive_exit_0_would_pass": naive_would_pass,
        "output_has_slicer_skip": "SLICER-SKIP" in cli["output"],
    })
    if cli["check"].status != "FAIL" or not naive_would_pass:
        raise SystemExit("production CLI was not exit 0 with a grader FAIL")

    for label, path in (
        ("negative_controls/skipped_reported_pass.txt", CTRL / "skipped_reported_pass.txt"),
        ("negative_controls/rules_never_called.txt", CTRL / "rules_never_called.txt"),
    ):
        c = fc.grade_reported_pass(path.read_text(encoding="utf-8"))
        rows.append({"file": label, "check": c.name, "status": c.status, "measured": c.measured, "threshold": c.threshold})
        if c.status != "FAIL":
            raise SystemExit(label)

    missing = fc.grade_ramp_path(Path("/tmp/no-such-phase1-grader-file.gcode"))
    rows.append(check_dict(missing["checks"][0]) | {"file": "missing path"})
    if missing["checks"][0].status != "FAIL":
        raise SystemExit("missing file did not fail")
    original_parse = G.parse_ramp

    def _explode(_path):
        raise RuntimeError("forced grader exception")

    G.parse_ramp = _explode
    try:
        exploded = fc.grade_ramp_path(PUBLIC)
    finally:
        G.parse_ramp = original_parse
    rows.append(check_dict(exploded["checks"][0]) | {"file": "exception inside grade_ramp_path"})
    if exploded["checks"][0].name != "EXCEPTION" or exploded["overall"] != "FAIL":
        raise SystemExit(exploded["checks"][0])

    baseline = fc.v3_baseline_bundle()
    # Chord is worse than V3; bare Z matches V3 contact; zero-delta is a delta regression guard.
    for name, want_swept in (
        ("chord_belt_face.gcode", "FAIL"),
        ("bare_z.gcode", "PASS"),
        ("zero_delta.gcode", "PASS"),
    ):
        path = CTRL / name
        parsed = G.parse_ramp(path)
        rules = fc.forced_rule_report(path.read_text(encoding="utf-8"))
        rep = fc.clearance_report(parsed)
        checks = fc.grade_clearance(parsed, rep, baseline=baseline["clearance"])
        swept = next(c for c in checks if c.name == "CLEARANCE-SWEPT")
        if swept.status != want_swept:
            raise SystemExit(f"{name}: expected CLEARANCE-SWEPT {want_swept}, got {swept.status}")
        row = check_dict(swept) | {
            "file": name,
            "r3_fail_rules": rules["fail_rules"],
            "r3_warn_rules": rules["warn_rules"],
            "header": rules["header"].status,
            "center_mm": [rep["center_min_mm"], rep["center_max_mm"]],
            "nozzle_max_mm": rep["nozzle_max_mm"],
            "return_center_max_mm": rep["return_center_max_mm"],
            "return_nozzle_max_mm": rep["return_nozzle_max_mm"],
            "delta": check_dict(next(c for c in checks if c.name == "CLEARANCE-DELTA")),
        }
        rows.append(row)

    pure, _hyp, chord = G.chord_contact_length(1.0, G.DZ_NOM)
    nominal = {
        "w_mm": 1.0,
        "dz_mm": G.DZ_NOM,
        "pure_z_contact_mm": pure,
        "chord_contact_mm": chord,
        "note": "Published comparison at w=1.00. The chord is longer. It is not a passing advance.",
    }

    # Full-ramp chord, written only under /tmp. Not a committed G-code.
    rewritten = G.rewrite(PUBLIC.read_text(encoding="utf-8", errors="replace"), "chord")
    tmp = Path("/tmp/vertexslice-phase1-grader-chord.gcode")
    tmp.write_text(rewritten)
    chord_parsed = G.parse_ramp(tmp)
    chord_rep = fc.clearance_report(chord_parsed)
    chord_checks = fc.grade_clearance(chord_parsed, chord_rep, baseline=baseline["clearance"])
    chord_swept = next(c for c in chord_checks if c.name == "CLEARANCE-SWEPT")
    rows.append({
        "file": "/tmp rewrite of approved_ramp_v3.gcode (not committed)",
        "check": chord_swept.name,
        "status": chord_swept.status,
        "measured": chord_swept.measured,
        "threshold": chord_swept.threshold,
        "center_min_mm": chord_rep["center_min_mm"],
        "center_max_mm": chord_rep["center_max_mm"],
        "n_center_fail": chord_rep["n_center_fail"],
        "n_advances": chord_rep["n_advances"],
        "n_delta_fail": chord_rep["n_delta_fail"],
        "return_nozzle_max_mm": chord_rep["return_nozzle_max_mm"],
        "return_center_max_mm": chord_rep["return_center_max_mm"],
    })
    if chord_swept.status != "FAIL":
        raise SystemExit("rewritten chord did not show additional risk versus V3")
    if not (0.40 <= chord_rep["center_min_mm"] <= 0.46 and 0.95 <= chord_rep["center_max_mm"] <= 1.05):
        raise SystemExit(f"chord range is not the published 0.430–1.011: {chord_rep['center_min_mm']} {chord_rep['center_max_mm']}")

    # Surface holes.
    for name in ("travel_before_top.gcode", "travel_belt_through_top.gcode"):
        parsed = G.parse_ramp(CTRL / name)
        rep = fc.surface_report(parsed)
        checks = fc.grade_surface_vs_v3(parsed)
        row = must_fail(f"negative_controls/{name}", checks, "SURFACE-TOP-SIDE")
        row["bands"] = rep["bands"]
        row["closest_band_would_call_belt"] = rep["closest_band_would_call_belt"]
        row["deposition_order_would_clear"] = rep["deposition_order_would_clear"]
        row["bad_head"] = rep["bad_head"]
        rows.append(row)

    # Manufacturing defects that already failed in the Phase 0 grade.
    parsed = G.parse_ramp(CTRL / "seam_on_top.gcode")
    rows.append(must_fail("negative_controls/seam_on_top.gcode", fc.grade_seam(parsed), "SEAM") | {"file": "negative_controls/seam_on_top.gcode"})
    for name in ("overlap_0_10.gcode", "overlap_0_40.gcode"):
        summary = G.wall_overlap(G.parse_ramp(CTRL / name)).get("overlap")
        c = fc.grade_span("WALL-OVERLAP", summary, fc.WALL_OVERLAP_MM, fc.WALL_OVERLAP_TOL_MM, "none")
        rows.append(must_fail(name, [c], "WALL-OVERLAP") | {"file": f"negative_controls/{name}"})
    peak = G.flow_and_efix(G.parse_ramp(CTRL / "flow_w140.gcode"))["peak"]["q"]
    flow_checks = fc.grade_flow(peak, "w=1.40 at 60 mm/s")
    rows.append(must_fail("flow_w140.gcode", flow_checks, "FLOW-ABS") | {"file": "negative_controls/flow_w140.gcode"})
    rows.append(must_fail("flow_w140.gcode", flow_checks, "FLOW-RAMP") | {"file": "negative_controls/flow_w140.gcode"})
    c = fc.grade_width(min(fc._widths(G.parse_ramp(CTRL / "width_0_30.gcode"))))
    rows.append(must_fail("width_0_30.gcode", [c], "BEAD-WIDTH") | {"file": "negative_controls/width_0_30.gcode"})
    anchor = G.gyroid_metrics(G.parse_ramp(CTRL / "anchor_gap.gcode")).get("chain_overlap")
    c = fc.grade_span("GYROID-ANCHOR", anchor, fc.ANCHOR_MM, fc.ANCHOR_TOL_MM, "none")
    rows.append(must_fail("anchor_gap.gcode", [c], "GYROID-ANCHOR") | {"file": "negative_controls/anchor_gap.gcode"})
    bridge = fc.unsupported_report(G.parse_ramp(CTRL / "unsupported_bridge.gcode"))
    c = fc.grade_unsupported_length(bridge["max_run_mm"])[0]
    rows.append(must_fail("unsupported_bridge.gcode", [c], "UNSUPPORTED-RUN") | {"file": "negative_controls/unsupported_bridge.gcode"})

    weak = json.loads((CTRL / "weak_gyroid.json").read_text(encoding="utf-8"))
    weak_checks = fc.grade_adjacent(weak["median_overlap_mm"], weak["positive_fraction"], weak["minimum_mm"])
    for want in ("GYROID-ADJACENT-MEDIAN", "GYROID-ADJACENT-FRACTION"):
        rows.append(must_fail("weak_gyroid.json", weak_checks, want) | {"file": "negative_controls/weak_gyroid.json"})

    numeric.append(check_dict(fc.grade_flow(G.flow(1.20, 60.0), "w=1.20 at 60 mm/s")[0]))
    numeric.append(check_dict(fc.grade_layer_z([0.200])))
    numeric.append(check_dict(fc.grade_belt_y(0.127)))
    numeric.append(check_dict(fc.grade_wall_speed(18.0)))
    numeric.append(check_dict(fc.grade_efix_ratio(1.0 / G.SQRT2)))
    numeric.append(check_dict(fc.grade_adjacent(0.690, 0.50)[1]))
    numeric.append(check_dict(fc.grade_bond_claim(True)))
    for c in numeric:
        if c["status"] != "FAIL":
            raise SystemExit(c)

    # V3 is the empirical manufacturing baseline. Clearance is reported vs itself.
    print("measuring V3", flush=True)
    parsed = G.parse_ramp(PUBLIC)
    walls = G.wall_overlap(parsed)
    gyro = G.gyroid_metrics(parsed)
    flows = G.flow_and_efix(parsed)
    surface = fc.surface_report(parsed)
    seam = fc.grade_seam(parsed)
    clear = fc.clearance_report(parsed)
    uns = fc.unsupported_report(parsed)
    header = fc.forced_rule_report(PUBLIC.read_text(encoding="utf-8", errors="replace"))
    spread = _adjacent_spread(parsed)

    v3_checks = [
        header["header"],
        header["r3"],
        fc.grade_span("WALL-OVERLAP", walls.get("overlap"), fc.WALL_OVERLAP_MM, fc.WALL_OVERLAP_TOL_MM, "none"),
        fc.grade_span("GYROID-ANCHOR", gyro.get("chain_overlap"), fc.ANCHOR_MM, fc.ANCHOR_TOL_MM, "none"),
        *fc.grade_adjacent(gyro["adjacent_overlap"]["p50"], gyro["adjacent_positive_fraction"], gyro["adjacent_min"]),
        fc.grade_surface_vs_v3(parsed, surface)[0],
        seam[0],
        *fc.grade_flow(flows["peak"]["q"], f"layer {flows['peak']['layer']} {flows['peak']['feature']}"),
        fc.grade_unsupported_length(uns["max_run_mm"])[0],
        fc.grade_width(min(fc._widths(parsed))),
        *fc.grade_clearance(parsed, clear, baseline=clear),
        fc.grade_layer_transitions_vs_v3(parsed, clear),
    ]
    manufacturing = {
        "WALL-OVERLAP", "GYROID-ANCHOR", "GYROID-ADJACENT-MEDIAN", "GYROID-ADJACENT-FRACTION",
        "SURFACE-TOP-SIDE", "SEAM", "FLOW-RAMP", "FLOW-ABS", "UNSUPPORTED-RUN", "BEAD-WIDTH",
        "CLEARANCE-SWEPT", "CLEARANCE-DELTA", "LAYER-TRANSITIONS-VS-V3",
    }
    v3_rows = [check_dict(c) for c in v3_checks]
    for c in v3_checks:
        if c.name in manufacturing and c.status != "PASS":
            raise SystemExit(f"V3 manufacturing row failed: {c}")
    if header["header"].measured != "detected unknown":
        raise SystemExit("V3 header detection mismatch")
    if "R3-NO-Z-ONLY" not in header["fail_rules"]:
        raise SystemExit("forced gate must still report R3 on V3 bare-Z advances")
    if clear["n_center_fail"] < 100:
        raise SystemExit(f"V3 bare-Z contact not reported: {clear['n_center_fail']}")

    insole = [check_dict(c) for c in fc.grade_insole()]
    if insole[0]["status"] != "FAIL":
        raise SystemExit("insole without inputs passed")

    efix = {k: (v or {}).get("p50") for k, v in flows["e_over_prediction"].items()}
    scope = subprocess.run(
        ["git", "diff", "--name-only", "HEAD", "--", "validation", "server", "scripts", "Dockerfile", "railway.json", "src",
         "experiments/native_slicer_handoff/NATIVE_SLICER_REFERENCE_ANALYSIS.md",
         "experiments/native_slicer_handoff/extract_references.py"],
        cwd=REPO, capture_output=True, text=True, check=True,
    ).stdout.strip()

    payload = {
        "gate_sha256": gate.measured,
        "gate_bytes_check": gate.status,
        "git_diff_forbidden": scope,
        "nominal_w1": nominal,
        "chord_rewrite_not_committed": str(tmp),
        "rejections": rows,
        "numeric_rejections": numeric,
        "v3": {
            "checks": v3_rows,
            "clearance": {k: clear[k] for k in (
                "status", "n_advances", "n_center_fail", "n_nozzle_fail", "n_same_layer_fail",
                "n_delta_fail", "center_min_mm", "center_max_mm", "nozzle_max_mm",
                "same_layer_max_mm", "same_layer_longest", "belt_retrace_n", "belt_retrace_max_mm",
                "belt_retrace_line", "n_return_nozzle_fail", "return_nozzle_max_mm",
                "return_center_max_mm",
            )},
            "same_layer_head": clear["same_layer_head"],
            "surface_bands": surface["bands"],
            "unsupported": {
                "max_run_mm": uns["max_run_mm"],
                "min_support_overlap_mm": uns["min_support_overlap_mm"],
                "min_support": uns["min_support"],
                "n_extrusions": uns["n_extrusions"],
            },
            "adjacent_spread": spread,
            "efix_median_ratio": efix,
            "flow_peak": flows["peak"],
            "wall_overlap": walls.get("overlap"),
            "anchor": gyro.get("chain_overlap"),
            "n_chains": gyro.get("n_chains"),
            "r3_fail_rules_when_forced": header["fail_rules"],
        },
        "insole_without_inputs": insole,
        "tolerances": {
            "adjacent_median_min_mm": fc.ADJACENT_MEDIAN_MIN_MM,
            "adjacent_fraction_min": fc.ADJACENT_FRACTION_MIN,
            "wall_overlap_mm": fc.WALL_OVERLAP_MM,
            "wall_overlap_tol_mm": fc.WALL_OVERLAP_TOL_MM,
            "anchor_mm": fc.ANCHOR_MM,
            "anchor_tol_mm": fc.ANCHOR_TOL_MM,
            "contact_max_mm": fc.CONTACT_MAX_MM,
            "unsupported_max_mm": fc.UNSUPPORTED_MAX_MM,
            "ramp_flow_max": fc.RAMP_FLOW_MAX,
            "abs_flow_max": fc.ABS_FLOW_MAX,
        },
    }
    OUT.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({
        "wrote": str(OUT),
        "gate": gate.status,
        "cli": rows[0]["status"],
        "chord_range": [chord_rep["center_min_mm"], chord_rep["center_max_mm"]],
        "v3_clearance_model": clear["status"],
        "v3_clearance_vs_self": [c for c in v3_checks if c.name.startswith("CLEARANCE")][0].status if v3_checks else None,
        "v3_center": [clear["center_min_mm"], clear["center_max_mm"]],
        "v3_same_layer_fail": clear["n_same_layer_fail"],
        "v3_same_layer_max": clear["same_layer_max_mm"],
        "v3_unsupported": uns["max_run_mm"],
        "v3_min_support": uns["min_support_overlap_mm"],
        "v3_surface": surface["bands"],
        "v3_adjacent": [gyro["adjacent_overlap"]["p50"], gyro["adjacent_positive_fraction"]],
        "manufacturing": [check_dict(c) for c in v3_checks if c.name in manufacturing],
    }, indent=2))


def _all_advances(parsed):
    return []


def _adjacent_spread(parsed) -> dict:
    even, odd = [], []
    layers = parsed["layers"]
    for li, layer in enumerate(layers):
        if layer.get("region") != "SPARSE":
            continue
        if li + 1 >= len(layers) or layers[li + 1].get("region") != "SPARSE":
            continue
        gyro, nxt = [], []
        for m in layer["moves"]:
            if m.get("feature") == "Sparse infill" and m.get("e") and m["e"] > 0.01 and m.get("x0") is not None and m.get("width"):
                gyro.append(((m["x0"], m["y0"]), (m["x1"], m["y1"]), m["width"]))
        for m in layers[li + 1]["moves"]:
            if m.get("feature") == "Sparse infill" and m.get("e") and m["e"] > 0.01 and m.get("x0") is not None and m.get("width"):
                nxt.append(((m["x0"], m["y0"]), (m["x1"], m["y1"]), m["width"]))
        for k, (a, b, wg) in enumerate(gyro):
            ax0, ax1 = sorted((a[0], b[0]))
            ay0, ay1 = sorted((a[1], b[1]))
            best = None
            bw = None
            for c, d, ww in nxt:
                if ax1 < min(c[0], d[0]) - 8 or max(c[0], d[0]) < ax0 - 8:
                    continue
                if ay1 < min(c[1], d[1]) - 8 or max(c[1], d[1]) < ay0 - 8:
                    continue
                dist = G.seg_dist(a, b, c, d)
                if best is None or dist < best:
                    best, bw = dist, ww
            if best is None:
                continue
            (even if k % 2 == 0 else odd).append((wg + bw) / 2.0 - best)
    import numpy as np
    def pack(arr):
        a = np.asarray(arr, dtype=float)
        return {"n": int(a.size), "median": float(np.median(a)), "fraction": float(np.mean(a > 0)), "min": float(a.min())}
    pe, po = pack(even), pack(odd)
    return {
        "even": pe,
        "odd": po,
        "median_delta_mm": abs(pe["median"] - po["median"]),
        "fraction_delta": abs(pe["fraction"] - po["fraction"]),
    }


if __name__ == "__main__":
    main()
