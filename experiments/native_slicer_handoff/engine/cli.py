"""Standalone Phase 1 slicer.

STL coordinates are part millimetres: x across the belt, y along the belt,
z height above the belt. The engine applies X = x + 140, Y = sqrt(2)*z,
Z = y + z once. It does not upload and it does not talk to a printer.

Slice exit status is separate from the production gate CLI. Exit 0 means the
ramp was written, determinism and manufacturing thresholds held, and the
pre-wall top-surface travel count is zero. Disk clearance is risk information
only and does not control slice exit.
"""

import argparse
import hashlib
import importlib.util
import json
import sys
from pathlib import Path

from gcode import build_gcode
from meshio import ramp_solid_triangles, read_stl, write_binary_stl
from slice import slice_mesh
from metrics import MEDIAN_MIN_MM, emitted_adjacent, required_positive
from v3_layer_compare import (
    compare_transitions,
    side_travel_hits,
    top_surface_travel_hits,
    write_layer_transitions_md,
)

ENGINE = Path(__file__).resolve().parent
REPO = ENGINE.parents[2]


def _for_printer(text: str, printer: str) -> str:
    """Clamp non-extruding Y below 0. Apex V1 also rewrites bookends and X."""
    if str(REPO) not in sys.path:
        sys.path.insert(0, str(REPO))
    from constants import TEMP_C
    from server.printers import export_gcode

    return export_gcode(text, printer, nozzle_c=TEMP_C, material_bed_c=0)
FLOW_RAMP_MAX = 27.50
ANCHOR_MIN = 0.2290
ANCHOR_MAX = 0.23081
GYROID_MEDIAN_MIN = MEDIAN_MIN_MM


def _write_ramp(path: Path) -> None:
    header = "phase1 analytic ramp; experimental; not patient geometry"
    write_binary_stl(path, ramp_solid_triangles(), header)


def _jsonable_advance(row):
    out = {}
    for key, value in row.items():
        if isinstance(value, float):
            out[key] = round(value, 6)
        else:
            out[key] = value
    return out


def _summary(report, *, comparison, top_audit, side_audit, adjacent, delivery_ok: bool) -> dict:
    beaded = [r for r in report["advances"] if r.get("prior_bead")]

    def col(name):
        return [r[name] for r in beaded if r.get(name) is not None]

    def rng(values):
        if not values:
            return None
        return {"min": min(values), "max": max(values), "median": sorted(values)[len(values) // 2]}

    overlaps = report["anchor_overlaps"]
    return {
        "layers": report["layers"],
        "extrusions": report["extrusions"],
        "filament_mm": round(report["filament_mm"], 3),
        "peak_flow_mm3_s": round(report["peak_flow_mm3_s"], 4),
        "advances": len(report["advances"]),
        "beaded_advances": len(beaded),
        "v3_exact_beaded_matches": comparison["exact_v3_matches"],
        "v3_transition_differences": len(comparison["differences"]),
        "top_surface_pre_wall_hits": top_audit["count"],
        "side_pre_wall_hits": side_audit["count"],
        "return_nozzle_gap_mm": rng(col("return_nozzle_gap_mm")),
        "path_ellipse_contact_mm": rng(col("path_ellipse_contact_mm")),
        "pure_z_contact_mm": rng(col("pure_z_contact_mm")),
        "legacy_lift_contact_mm": rng(col("legacy_lift_contact_mm")),
        "rejected_chord_contact_mm": rng(col("chord_contact_mm")),
        "anchor_chains": len(overlaps),
        "anchor_overlap_mm": {
            "min": min(overlaps) if overlaps else None,
            "max": max(overlaps) if overlaps else None,
            "median": sorted(overlaps)[len(overlaps) // 2] if overlaps else None,
        },
        "adjacent_gyroid": report.get("adjacent_gyroid"),
        "emitted_adjacent": adjacent,
        "delivery_ok": delivery_ok,
    }


def _delivery_ok(report, comparison, top_audit, side_audit, adjacent, standard="travel") -> tuple[bool, list[str]]:
    reasons = []
    overlaps = report["anchor_overlaps"]
    if overlaps:
        if min(overlaps) < ANCHOR_MIN - 1e-6 or max(overlaps) > ANCHOR_MAX + 1e-6:
            reasons.append(
                f"anchor overlap {min(overlaps):.6f}..{max(overlaps):.6f} outside {ANCHOR_MIN}..{ANCHOR_MAX}"
            )
    # The exact 14406/14495 lock and the 0.717238 mm median are the travel-only
    # standard. The density file is graded against V3, not against that lock.
    if standard == "travel":
        samples = adjacent.get("samples") or 0
        positive = adjacent.get("positive") or 0
        need = required_positive(samples)
        if samples == 0 or positive < need:
            reasons.append(
                f"gyroid positive samples {positive} of {samples} below {need} "
                f"(baseline 14406/14495 = {14406/14495:.16f})"
            )
        if (adjacent.get("median_mm") or 0) < GYROID_MEDIAN_MIN - 1e-9:
            reasons.append(f"gyroid median {adjacent.get('median_mm')} < {GYROID_MEDIAN_MIN}")
    if report["peak_flow_mm3_s"] > FLOW_RAMP_MAX + 1e-6:
        reasons.append(f"peak flow {report['peak_flow_mm3_s']} > {FLOW_RAMP_MAX}")
    if report.get("rejected_narrow"):
        reasons.append(f"rejected narrow layers: {len(report['rejected_narrow'])}")
    if comparison["exact_v3_matches"] != comparison["beaded_advances"]:
        reasons.append(
            f"V3 beaded advance matches {comparison['exact_v3_matches']}/{comparison['beaded_advances']}"
        )
    if top_audit["count"] != 0:
        reasons.append(f"top-surface pre-wall hits {top_audit['count']}")
    if side_audit["count"] != 0:
        reasons.append(f"side pre-wall hits {side_audit['count']}")
    return (not reasons, reasons)


def _production_gate_exit(gcode_path: Path) -> int:
    spec = importlib.util.spec_from_file_location(
        "belt_gcode_gate", REPO / "validation" / "belt_gcode_gate.py"
    )
    gate = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gate)
    validator = gate.GcodeValidator(str(gcode_path))
    return validator.print_report()


def _write_clearance_md(path: Path, report: dict, summary: dict) -> None:
    beaded = [r for r in report["advances"] if r.get("prior_bead")]
    lines = [
        "# Phase 1 disk clearance versus V3 (risk information only)",
        "",
        "This is not a print authorization and not an acceptance criterion.",
        "The candidate layer advance matches the physically printed V3 ramp: "
        "`G1 Z` at the belt-center seam after retract, with no Y lift.",
        "",
        "## Model (unchanged, unvalidated)",
        "",
        "The tip is still modeled as a 0.5 mm radius disk in the machine XZ plane.",
        "These numbers compare that model on the emitted V3-style Z advance to the "
        "former Y-lift trajectory and to pure-Z point contact. They do not override "
        "the printed V3 manufacturing baseline.",
        "",
        "## Risk summary",
        "",
        f"Beaded advances: {summary['beaded_advances']}.",
        f"V3-style path ellipse contact (mm): {summary['path_ellipse_contact_mm']}.",
        f"Pure-Z point contact (mm): {summary['pure_z_contact_mm']}.",
        f"Former Y-lift contact (mm), not emitted: {summary['legacy_lift_contact_mm']}.",
        f"Return nozzle gap at the seam (mm): {summary['return_nozzle_gap_mm']}.",
        f"Rejected chord contact, not emitted (mm): {summary['rejected_chord_contact_mm']}.",
        "",
        "| # | Z | bead mm | dZ | pure-Z mm | V3 Z contact mm | legacy lift mm | nozzle gap |",
        "|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    first = report["advances"][0]
    lines.append(
        f"| {first['index']} | {first.get('z_after', '—')} | — | — | — | — | — | — |"
    )
    for row in beaded:
        lines.append(
            "| {index} | {z_after:.3f} | {bead_width_mm:.3f} | {dz_mm:.3f} | "
            "{pure_z_contact_mm:.3f} | {path_ellipse_contact_mm:.3f} | "
            "{legacy_lift_contact_mm:.3f} | {return_nozzle_gap_mm:.3f} |".format(**row)
        )
    lines.append("")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Phase 1 native belt slicer")
    sub = parser.add_subparsers(dest="cmd", required=True)

    ramp = sub.add_parser("write-ramp", help="write the analytic ramp STL")
    ramp.add_argument("--stl", required=True)

    rewrite = sub.add_parser("rewrite", help="repair travel in the printed ApexCore file")
    rewrite.add_argument("--stl", required=True)
    rewrite.add_argument("--source", required=True)
    rewrite.add_argument("--gcode", required=True)
    rewrite.add_argument("--report", required=True)

    sl = sub.add_parser("slice", help="slice an STL to candidate G-code")
    sl.add_argument("--frame", choices=("part", "apexcore"), default="part",
                    help="part uses Y along the belt; apexcore seats the transverse STL Y axis across the belt")
    sl.add_argument("--stl", required=True)
    sl.add_argument("--gcode", required=True)
    sl.add_argument("--report", help="JSON clearance report")
    sl.add_argument("--clearance-md", help="markdown risk write-up")
    sl.add_argument("--layer-compare-md", help="markdown V3 layer-transition table")
    sl.add_argument(
        "--no-ramp-ceiling",
        action="store_true",
        help="enforce only the 35 mm^3/s ceiling",
    )
    sl.add_argument(
        "--standard",
        choices=("travel", "density"),
        default="travel",
        help="travel keeps the exact 14406/14495 lock; density does not",
    )
    sl.add_argument(
        "--printer",
        choices=("apex_v2", "apex_v1"),
        default="apex_v2",
        help="Machine profile. Every printer clamps non-extruding Y below 0 to Y0.090. apex_v1 also shifts X and rewrites bookends.",
    )
    args = parser.parse_args(argv)

    if args.cmd == "write-ramp":
        _write_ramp(Path(args.stl))
        print(args.stl)
        return 0

    triangles = read_stl(Path(args.stl))
    if args.cmd == "rewrite":
        from rewrite_travels import rewrite_text, UnreachableTravels
        src, target = Path(args.source), Path(args.gcode)
        if src.resolve() == target.resolve():
            parser.error("choose a separate output file for the rewrite")
        try:
            text, report = rewrite_text(src.read_text(), triangles)
        except UnreachableTravels as exc:
            Path(args.report).write_text(json.dumps(exc.report, indent=2) + "\n")
            print(exc, file=sys.stderr)
            return 2
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
        report["sha256"] = hashlib.sha256(text.encode()).hexdigest()
        Path(args.report).write_text(json.dumps(report, indent=2) + "\n")
        return 0
    if args.frame == "apexcore":
        from polygon_plan import sections as anatomical_sections, plan
        from gcode import emit_plans
        plans = []
        failures = []
        for index, z, polygon in anatomical_sections(triangles):
            try:
                plans.append(plan(index, z, polygon, ramp_flow=not args.no_ramp_ceiling))
            except ValueError as exc:
                failures.append({"layer": index, "reason": str(exc)})
        result = {"layers": len(plans) + len(failures), "planned_layers": len(plans),
                  "rejected_layers": failures}
        if failures or not plans:
            if args.report:
                Path(args.report).write_text(json.dumps(result, indent=2) + "\n")
            print(json.dumps(result))
            return 2
        text, report = emit_plans(plans, ramp_flow=not args.no_ramp_ceiling, rejected_narrow=[])
        exported = _for_printer(text, args.printer)
        result.update(sha256=hashlib.sha256(exported.encode()).hexdigest(),
                      peak_flow_mm3_s=report["peak_flow_mm3_s"], extrusions=report["extrusions"])
        path = Path(args.gcode)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(exported, encoding="utf-8")
        if args.report:
            Path(args.report).write_text(json.dumps(result, indent=2) + "\n")
        print(json.dumps(result))
        return 0
    sections = slice_mesh(triangles)
    text, report = build_gcode(sections, ramp_flow=not args.no_ramp_ceiling)
    # Delivery checks stay on the sliced toolpath. The written file is the printer export.
    exported = _for_printer(text, args.printer)
    gcode_path = Path(args.gcode)
    gcode_path.parent.mkdir(parents=True, exist_ok=True)
    gcode_path.write_text(exported, encoding="utf-8")
    digest = hashlib.sha256(exported.encode("utf-8")).hexdigest()
    comparison = compare_transitions(text)
    top_audit = top_surface_travel_hits(text, report["plans"])
    side_audit = side_travel_hits(text, report["plans"])
    adjacent = emitted_adjacent(text)
    delivery_ok, delivery_reasons = _delivery_ok(
        report, comparison, top_audit, side_audit, adjacent, standard=args.standard
    )
    summary = _summary(
        report,
        comparison=comparison,
        top_audit=top_audit,
        side_audit=side_audit,
        adjacent=adjacent,
        delivery_ok=delivery_ok,
    )
    summary["sha256"] = digest
    summary["gcode"] = str(gcode_path)
    summary["slicer_exit"] = 0 if delivery_ok else 2
    summary["production_gate_exit"] = _production_gate_exit(gcode_path)
    if delivery_reasons:
        summary["delivery_fail_reasons"] = delivery_reasons
    print(json.dumps(summary, indent=2, sort_keys=True))
    if args.report:
        payload = {
            "summary": summary,
            "advances": [_jsonable_advance(r) for r in report["advances"]],
            "anchor_overlaps": [round(v, 6) for v in report["anchor_overlaps"]],
            "layer_compare": {
                "exact_v3_matches": comparison["exact_v3_matches"],
                "beaded_advances": comparison["beaded_advances"],
                "differences": [
                    {"layer": d["layer"], "v3_sig": d["v3_sig"], "cand_sig": d["cand_sig"]}
                    for d in comparison["differences"]
                ],
            },
        }
        Path(args.report).write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    if args.clearance_md:
        _write_clearance_md(Path(args.clearance_md), report, summary)
    layer_md = args.layer_compare_md or (
        str(gcode_path.parent / "LAYER_TRANSITIONS_VS_V3.md")
        if "phase1" in gcode_path.parts
        else None
    )
    if layer_md:
        write_layer_transitions_md(
            Path(layer_md), text, comparison, top_audit, side_audit
        )
    return 0 if delivery_ok else 2


if __name__ == "__main__":
    sys.exit(main())
