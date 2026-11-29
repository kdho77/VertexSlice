"""Standalone Phase 1 slicer.

STL coordinates are part millimetres: x across the belt, y along the belt,
z height above the belt. The engine applies X = x + 140, Y = sqrt(2)*z,
Z = y + z once. It does not upload and it does not talk to a printer.

Exit status 2 means the file was written and the coordinated advance does
not clear the nozzle. That is a failed clearance result, not a pass.
"""

import argparse
import hashlib
import json
import sys
from pathlib import Path

from gcode import build_gcode
from meshio import ramp_solid_triangles, read_stl, write_binary_stl
from slice import slice_mesh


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


def _summary(report) -> dict:
    beaded = [r for r in report["advances"] if r.get("prior_bead")]
    def col(name):
        return [r[name] for r in beaded if r.get(name) is not None]

    def rng(values):
        if not values:
            return None
        return {"min": min(values), "max": max(values), "median": sorted(values)[len(values) // 2]}

    pure = col("pure_z_contact_mm")
    lift = col("path_ellipse_contact_mm")
    longer = sum(
        1 for r in beaded if r["path_ellipse_contact_mm"] > r["pure_z_contact_mm"] + 1e-3
    )
    return {
        "layers": report["layers"],
        "extrusions": report["extrusions"],
        "filament_mm": round(report["filament_mm"], 3),
        "peak_flow_mm3_s": round(report["peak_flow_mm3_s"], 4),
        "clearance_fail": report["clearance_fail"],
        "advances": len(report["advances"]),
        "beaded_advances": len(beaded),
        "clear_throughout": sum(1 for r in beaded if r["disk_clear_throughout"]),
        "endpoint_disk_hit": sum(1 for r in beaded if r["endpoint_disk_hit"]),
        "pure_z_contact_mm": rng(pure),
        "lift_ellipse_contact_mm": rng(lift),
        "rejected_chord_contact_mm": rng(col("chord_contact_mm")),
        "lift_longer_than_pure_z": longer,
        "return_nozzle_gap_mm": rng(col("return_nozzle_gap_mm")),
        "return_center_gap_mm": rng(col("return_center_gap_mm")),
        "dy_mm": rng(col("dy_mm")),
        "anchor_chains": len(report["anchor_overlaps"]),
        "anchor_overlap_mm": rng(report["anchor_overlaps"]),
        "adjacent_gyroid": report.get("adjacent_gyroid"),
    }


def _write_clearance_md(path: Path, report: dict, summary: dict) -> None:
    beaded = [r for r in report["advances"] if r.get("prior_bead")]
    lines = [
        "# Phase 1 coordinated lift and belt advance",
        "",
        "This file is the measurement of the candidate advance. It is not a print authorization.",
        "The sideways chord `G1 X{x+w} Y0.090 Zz` then `G1 X{x} Y0.090` is not emitted.",
        "A bare `G1 Z` is not emitted. R3 compliance is not clearance.",
        "",
        "## Nozzle and bead model",
        "",
        "The tip is a disk of radius 0.5 mm (the 1.0 mm orifice) in the machine XZ plane at the commanded Y.",
        "A shoulder wider than the orifice is not in the coupon and is not assumed.",
        "A bead of width w running along X has machine-Y half-width w/2 and along-belt half-width (w/2)/sqrt(2).",
        "The point nozzle is inside that ellipse. The disk hits the bead when the tip Y is inside w/2 of the centerline and the tip Z is within the along-belt half-width plus 0.5 mm.",
        "Deposited beads are not moved. The return ends at the belt-center seam.",
        "",
        "## Trajectory",
        "",
        "From the seam, one linear move takes machine Z across the layer step and raises Y by sqrt(2) times that step, which is a physical lift at constant along-belt position (dy = 0).",
        "The Y target is capped to the midpoint between the belt centerline and that layer's top centerline, so the path stays closer to the belt edge than to the top.",
        "A second move returns Y to 0.090 at the new Z, with no X word. The layer change stays at the belt-face center.",
        "",
        "## Result",
        "",
        f"Beaded advances: {summary['beaded_advances']}.",
        f"Nozzle disk clear throughout the departure and the return: {summary['clear_throughout']} of {summary['beaded_advances']}.",
        f"Endpoint disk still intersects deposited plastic: {summary['endpoint_disk_hit']} of {summary['beaded_advances']}.",
        f"Pure-Z point contact (mm): {summary['pure_z_contact_mm']}.",
        f"Emitted-path ellipse contact (mm): {summary['lift_ellipse_contact_mm']}.",
        f"Advances whose ellipse contact is longer than pure Z: {summary['lift_longer_than_pure_z']}.",
        f"Rejected chord contact, not emitted (mm): {summary['rejected_chord_contact_mm']}.",
        f"Return center gap, dZ minus along-belt half-width (mm): {summary['return_center_gap_mm']}.",
        f"Return nozzle gap, that quantity minus 0.5 mm: {summary['return_nozzle_gap_mm']}.",
        f"Commanded lift dY (mm): {summary['dy_mm']}.",
        "",
        "The seam of the next layer is one belt step, about 0.651 mm, past the bead center.",
        "The along-belt half-width of a 0.78 to 1.29 mm bead is 0.276 to 0.455 mm, so the center is past the bead by 0.195 to 0.375 mm.",
        "The 0.5 mm tip radius is larger than that gap on every beaded advance, so the disk intersects the previous belt bead at Y = 0.090, Z = Z_next.",
        "No path that finishes on that seam clears the tip there. Leaving along +Y crosses the solid wall stack or, on a short layer, the top. Leaving along -Y is through the belt.",
        "The emitted lift therefore does not establish nozzle clearance. Clearance fails. The candidate is fail-closed: the header says unauthorized, and the process exits 2.",
        "",
        "Pure Z remains the shortest point-contact exit of this ellipse. Any added X or Y motion lengthens that contact.",
        "The lift is still a real Y change, so it is not a zero-delta restatement, and it does not run along the bead the way the chord does.",
        "",
        "## Per advance",
        "",
        "| # | Z | bead mm | dZ | dY | lift Y | capped | pure-Z mm | lift contact mm | chord mm | center gap | nozzle gap | Y seam | clear |",
        "|---:|---:|---:|---:|---:|---:|---|---:|---:|---:|---:|---:|---:|---|",
    ]
    first = report["advances"][0]
    lines.append(
        f"| {first['index']} | — | — | — | — | {first['y_lift']:.3f} | {first['capped']} | — | — | — | — | — | {first['y_seam_after']:.3f} | yes, no prior bead |"
    )
    for row in beaded:
        lines.append(
            "| {index} | {z_after:.3f} | {bead_width_mm:.3f} | {dz_mm:.3f} | {dy_mm:.3f} | {y_lift:.3f} | {capped} | "
            "{pure_z_contact_mm:.3f} | {path_ellipse_contact_mm:.3f} | {chord_contact_mm:.3f} | "
            "{return_center_gap_mm:.3f} | {return_nozzle_gap_mm:.3f} | {y_seam_after:.3f} | "
            "{flag} |".format(flag="no" if not row["disk_clear_throughout"] else "yes", **row)
        )
    lines.append("")
    lines.append("Chord contact is the rejected sideways move, computed for comparison. It is not in the G-code.")
    lines.append("")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Phase 1 native belt slicer")
    sub = parser.add_subparsers(dest="cmd", required=True)

    ramp = sub.add_parser("write-ramp", help="write the analytic ramp STL")
    ramp.add_argument("--stl", required=True)

    sl = sub.add_parser("slice", help="slice an STL to candidate G-code")
    sl.add_argument("--stl", required=True)
    sl.add_argument("--gcode", required=True)
    sl.add_argument("--report", help="JSON clearance report")
    sl.add_argument("--clearance-md", help="markdown clearance write-up")
    sl.add_argument(
        "--no-ramp-ceiling",
        action="store_true",
        help="enforce only the 35 mm^3/s ceiling",
    )
    args = parser.parse_args(argv)

    if args.cmd == "write-ramp":
        _write_ramp(Path(args.stl))
        print(args.stl)
        return 0

    triangles = read_stl(Path(args.stl))
    sections = slice_mesh(triangles)
    text, report = build_gcode(sections, ramp_flow=not args.no_ramp_ceiling)
    gcode_path = Path(args.gcode)
    gcode_path.parent.mkdir(parents=True, exist_ok=True)
    gcode_path.write_text(text, encoding="utf-8")
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    summary = _summary(report)
    summary["sha256"] = digest
    summary["gcode"] = str(gcode_path)
    print(json.dumps(summary, indent=2, sort_keys=True))
    if args.report:
        payload = {
            "summary": summary,
            "advances": [_jsonable_advance(r) for r in report["advances"]],
            "anchor_overlaps": [round(v, 6) for v in report["anchor_overlaps"]],
        }
        Path(args.report).write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    if args.clearance_md:
        _write_clearance_md(Path(args.clearance_md), report, summary)
    return 2 if report["clearance_fail"] else 0


if __name__ == "__main__":
    sys.exit(main())
