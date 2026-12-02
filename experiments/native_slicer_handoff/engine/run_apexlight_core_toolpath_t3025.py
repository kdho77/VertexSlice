#!/usr/bin/env python3
"""ApexCore G2b toolpath (Arachne, continuous walls) with ApexLight foam material only."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
from pathlib import Path

_ENGINE = Path(__file__).resolve().parent
REPO = _ENGINE.parents[2]
if str(_ENGINE) not in sys.path:
    sys.path.insert(0, str(_ENGINE))
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from comb_travel import rewrite_listed, rewrite_text as comb_rewrite  # noqa: E402
from continuous_walls import rewrite_text as cw_rewrite  # noqa: E402
from rewrite_travels import UnreachableTravels, rewrite_text as travel_rewrite  # noqa: E402

PHASE1 = REPO / "experiments" / "native_slicer_handoff" / "phase1"
DEFAULT_STL = Path("/tmp/vertexslice-native-references/ApexCore_Single_Insole.stl")
STL_SHA = "8eabb8d5e04835d4ee9ee291d4d4c88ada71ab92ea1e8be7fe9c6dd875318649"
GYROID_BASE = Path("/tmp/vertexslice-native-references/ApexCore_Single_Insole_Gyroid_Test.gcode")
GYROID_SHA = "59885df7853a3995e254f243434e7d2b012e1a86b6773693e53b0651e23bd508"
SLICED_BASE = PHASE1 / "ApexLight_Single_Insole_CoreFoam_base_t3025.gcode"
GEOMETRIC_BASE = PHASE1 / "ApexLight_Single_Insole_CoreFoam_geometric_t3025.gcode"
INTERIOR = PHASE1 / "ApexLight_Single_Insole_CoreFoam_InteriorTravel_t3025.gcode"
OUTPUT = PHASE1 / "ApexLight_Single_Insole_CoreToolpath_t3025.gcode"
SETTINGS_TABLE = PHASE1 / "apexlight_core_toolpath_t3025_settings.json"

APEXCORE_T2962 = PHASE1 / "ApexCore_Single_Insole_InteriorTravel_t2962.gcode"
APEXCORE_T3014 = PHASE1 / "ApexCore_Single_Insole_ContinuousWalls_t3014.gcode"
APEXCORE_T3014_SHA = "1e5a8f266a83fceab811d4ece54542617239c1842aabaf2cf779f0966bb584d4"

REPORT_CW = PHASE1 / "continuous_walls_apexlight_t3025_report.json"
REPORT_T3003 = PHASE1 / "comb_travel_apexlight_t3025_t3003_report.json"
REPORT_T3014 = PHASE1 / "comb_travel_apexlight_t3025_t3014_report.json"
REPORT_TRAVEL = PHASE1 / "interior_travel_apexlight_t3025_report.json"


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


_INFILL_FEATURES = frozenset({"Sparse infill", "Gap fill", "Internal solid infill"})


def _apply_foam_material_to_gcode(text: str, *, infill_e_scale: float = 1.0, sparse_density_pct: int = 26) -> str:
    """Same XY toolpath as Gyroid/t2962; swap executable material words for ApexLight foam."""
    from validation import apex_light as al  # noqa: WPS433

    core_flow = 1.03
    e_scale = al.FLOW_RATIO / core_flow
    lines = text.splitlines()
    out: list[str] = []
    axis_e = re.compile(r"^G[01]\s.*\bE(-?\d+(?:\.\d+)?)")
    feature = ""
    for raw in lines:
        line = raw
        if line.startswith(";TYPE:"):
            feature = line.split(":", 1)[1].strip()
        line = re.sub(r"\bM104 S225\b", f"M104 S{al.NOZZLE_C}", line)
        line = re.sub(r"\bM109 S225\b", f"M109 S{al.NOZZLE_C}", line)
        line = re.sub(r"\bM106 S127\b", f"M106 S{int(round(255 * al.FAN_MAX_PERCENT / 100))}", line)
        line = re.sub(r"\bM106 P1 S63\b", f"M106 P1 S{int(round(255 * al.AUX_FAN_PERCENT / 100))}", line)
        if "sparse_infill_density" in line and ";" in line:
            line = re.sub(
                r"sparse_infill_density\s*=\s*[\d.]+%",
                f"sparse_infill_density = {sparse_density_pct}%",
                line,
            )
        match = axis_e.match(line)
        if match and " F" in line:
            try:
                e_val = float(match.group(1))
                if e_val > 0:
                    scale = e_scale
                    if feature in _INFILL_FEATURES and infill_e_scale != 1.0:
                        scale *= infill_e_scale
                    new_e = e_val * scale
                    old = match.group(1)
                    if "." in old:
                        places = len(old.split(".")[1])
                        new_s = f"{new_e:.{places}f}"
                    else:
                        new_s = f"{new_e:.5f}".rstrip("0").rstrip(".")
                    line = line.replace(f"E{old}", f"E{new_s}", 1)
            except ValueError:
                pass
        out.append(line)
    return "\n".join(out) + ("\n" if text.endswith("\n") else "")


def _build_geometric_base(gyroid: Path, dest: Path) -> str:
    if _sha_bytes(gyroid.read_bytes()) != GYROID_SHA:
        raise SystemExit(f"Gyroid base sha mismatch (expected {GYROID_SHA})")
    dest.write_bytes(gyroid.read_bytes())
    return _write_sha(dest)


def _material_settings_table() -> list[dict]:
    from validation import apex_light as al  # noqa: WPS433

    rows = [
        ("nozzle_temperature", "225", str(al.NOZZLE_C), True, "foam material"),
        ("bed_temperature", "60", str(al.BED_C), False, "ApexCore bed unchanged; light uses 0 in Cura not applied to G2b machine"),
        ("layer_height", "0.46", f"{al.LAYER_HEIGHT_MM:.2f}", True, "same effective 0.46; belt step 0.65 is Orca geometry not a separate process height"),
        ("filament_flow_ratio", "1.03", str(al.FLOW_RATIO), True, "global foaming extrusion factor"),
        ("sparse_infill_density", "default core", "26%", True, "VS_SPARSE_INFILL_DENSITY"),
        ("fan_max_speed", "50", str(al.FAN_MAX_PERCENT), True, ""),
        ("additional_cooling_fan_speed", "25", str(al.AUX_FAN_PERCENT), True, ""),
        ("close_fan_the_first_x_layers", "8", str(al.FAN_CLOSE_FIRST_LAYERS), True, ""),
        ("full_fan_speed_layer", "8", str(al.FAN_FULL_SPEED_LAYER), True, ""),
        ("outer_wall_speed", "core locked", str(int(al.OUTER_WALL_MM_S)), True, ""),
        ("inner_wall_speed", "core locked", str(int(al.INNER_WALL_MM_S)), True, ""),
        ("sparse_infill_speed", "core locked", str(int(al.INFILL_MM_S)), True, ""),
        ("initial_layer_speed", "core locked", str(int(al.FIRST_LAYER_MM_S)), True, ""),
        ("travel_speed", "core locked", str(int(al.TRAVEL_MM_S)), True, ""),
        ("outer_wall_flow_ratio", "G2b measured", al.PROCESS_OVERRIDES["outer_wall_flow_ratio"], True, "Orca-calibrated for foam"),
        ("inner_wall_flow_ratio", "G2b measured", al.PROCESS_OVERRIDES["inner_wall_flow_ratio"], True, ""),
        ("sparse_infill_flow_ratio", "G2b measured", al.PROCESS_OVERRIDES["sparse_infill_flow_ratio"], True, ""),
        ("wall_generator", "arachne", "classic (live ApexLight)", False, "keep ApexCore Arachne for continuous walls"),
        ("filter_out_gap_fill", "9999", "1 (live light)", False, "keep core gap-fill suppression"),
        ("seam / travel / retraction / start-end gcode", "ApexCore lock", "ApexLight overrides", False, "unchanged"),
        ("apex_light finalize / forefoot hollow", "n/a", "production light", False, "not material-driven; omitted"),
        (
            "geometric toolpath source",
            "Gyroid_Test.gcode (t2962)",
            "run_apex_core foam slice",
            False,
            "foam Orca slice diverges from t2962 (no gap beads); Gyroid lineage kept for MUST-MATCH toolpath",
        ),
    ]
    return [
        {"setting": r[0], "apex_core": r[1], "apex_light_used": r[2], "applied": r[3], "note": r[4]}
        for r in rows
    ]


def _slice_core_gyroid(stl: Path, dest: Path, *, density: int, wall_loops: int, work_tag: str) -> dict:
    from server.chains.apex_core import run_apex_core

    orca = Path("/tmp/vs-merge/app/bin/orca-slicer")
    if orca.is_file():
        os.environ["ORCA_SLICER_BIN"] = str(orca)
    os.environ.setdefault("ORCA_RESOURCES", str(REPO / "resources"))
    val = str(REPO / "validation")
    os.environ["PYTHONPATH"] = val + (os.pathsep + os.environ["PYTHONPATH"] if os.environ.get("PYTHONPATH") else "")
    work = Path(f"/tmp/apex_core_gyroid_{work_tag}_work")
    out, stats = run_apex_core(
        stl,
        work_dir=work,
        foam_material=False,
        process_overrides={"sparse_infill_density": str(density), "wall_loops": str(wall_loops)},
    )
    dest.write_bytes(out.read_bytes())
    stats["base_sha256"] = _write_sha(dest)
    return stats


def _slice_core_foam(stl: Path, dest: Path, *, verify_stl_sha: bool = True) -> dict:
    from server.chains.apex_core import run_apex_core

    if verify_stl_sha and _sha_bytes(stl.read_bytes()) != STL_SHA:
        raise SystemExit(f"STL sha256 mismatch (expected {STL_SHA})")
    orca = Path("/tmp/vs-merge/app/bin/orca-slicer")
    if orca.is_file():
        os.environ["ORCA_SLICER_BIN"] = str(orca)
    os.environ.setdefault("ORCA_RESOURCES", str(REPO / "resources"))
    val = str(REPO / "validation")
    os.environ["PYTHONPATH"] = val + (os.pathsep + os.environ["PYTHONPATH"] if os.environ.get("PYTHONPATH") else "")
    work = Path("/tmp/apex_core_foam_t3025_work")
    out, stats = run_apex_core(
        stl,
        work_dir=work,
        foam_material=True,
        process_overrides={"sparse_infill_density": "26"},
    )
    dest.write_bytes(out.read_bytes())
    stats["base_sha256"] = _write_sha(dest)
    return stats


def _interior_travel(
    base_text: str,
    stl: Path,
    *,
    strict_gap_beads: bool = True,
    allow_unresolved: bool = False,
) -> tuple[str, dict]:
    from meshio import read_stl

    triangles = read_stl(stl)
    try:
        text, report = travel_rewrite(
            base_text,
            triangles,
            strict_gap_beads=strict_gap_beads,
            strict_sections=strict_gap_beads,
            allow_unresolved=allow_unresolved,
        )
    except UnreachableTravels as exc:
        REPORT_TRAVEL.write_text(json.dumps(exc.report, indent=2) + "\n", encoding="utf-8")
        raise SystemExit(f"interior travel refused: {exc}") from exc
    REPORT_TRAVEL.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return text, report


def apply_toolpath_chain(interior_text: str, *, require_closed_wall_loops: bool = True) -> tuple[str, dict]:
    t2979, cw_rep = cw_rewrite(interior_text, require_closed_wall_loops=require_closed_wall_loops)
    t3003, rep3003 = comb_rewrite(t2979)
    t3014, rep3014 = rewrite_listed(t3003, rep3003.get("unrouted", []))
    rep3014["t3003_unrouted_count"] = len(rep3003.get("unrouted", []))
    REPORT_CW.write_text(json.dumps(cw_rep, indent=2) + "\n", encoding="utf-8")
    REPORT_T3003.write_text(json.dumps(rep3003, indent=2) + "\n", encoding="utf-8")
    REPORT_T3014.write_text(json.dumps(rep3014, indent=2) + "\n", encoding="utf-8")
    summary = {
        "continuous_walls": {
            "rerouted": cw_rep.get("rerouted"),
            "wall_rotations": cw_rep.get("wall_rotations"),
            "split_contours": cw_rep.get("split_contours"),
        },
        "comb_t3003": {k: rep3003[k] for k in ("rerouted", "kept", "unrouted_count", "method") if k in rep3003},
        "comb_t3014": {
            "routed_count": rep3014.get("routed_count"),
            "missed_count": len(rep3014.get("missed", [])),
        },
    }
    return t3014, summary


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stl", type=Path, default=DEFAULT_STL)
    parser.add_argument("--sliced-base", type=Path, default=SLICED_BASE)
    parser.add_argument("--gyroid", type=Path, default=GYROID_BASE)
    parser.add_argument("--geometric-base", type=Path, default=GEOMETRIC_BASE)
    parser.add_argument("--interior", type=Path, default=INTERIOR)
    parser.add_argument("--output", type=Path, default=OUTPUT)
    parser.add_argument("--skip-slice", action="store_true")
    parser.add_argument("--skip-travel", action="store_true", help="Use existing interior-travel file")
    parser.add_argument("--skip-apexcore-check", action="store_true")
    parser.add_argument("--verify-only", action="store_true")
    parser.add_argument(
        "--slice-gyroid-density",
        type=int,
        default=0,
        help="Regenerate geometric base from --stl at this sparse %% (0 = copy --gyroid reference)",
    )
    parser.add_argument("--wall-loops", type=int, default=2)
    parser.add_argument("--infill-e-scale", type=float, default=1.0)
    parser.add_argument("--sparse-density-pct", type=int, default=26)
    parser.add_argument("--skip-gyroid-slice", action="store_true", help="Use existing --geometric-base when regenerating")
    parser.add_argument("--require-closed-wall-loops", type=bool, default=True)
    parser.set_defaults(require_closed_wall_loops=True)
    parser.add_argument("--no-require-closed-wall-loops", action="store_false", dest="require_closed_wall_loops")
    args = parser.parse_args(argv)

    PHASE1.mkdir(parents=True, exist_ok=True)
    SETTINGS_TABLE.write_text(
        json.dumps({"material_overrides": _material_settings_table()}, indent=2) + "\n",
        encoding="utf-8",
    )

    if not args.skip_apexcore_check:
        sha = verify_apexcore_reproduction()
        print("apexcore_t3014_reproduced", sha)
    if args.verify_only:
        return 0

    if not args.skip_slice:
        if not args.stl.is_file():
            raise SystemExit(f"Missing STL {args.stl}")
        print("slice_core_foam", args.stl, "->", args.sliced_base, flush=True)
        stats = _slice_core_foam(args.stl, args.sliced_base)
        print("sliced_base_sha256", stats["base_sha256"], "elapsed_s", stats.get("elapsed_s"), flush=True)
    if args.slice_gyroid_density > 0:
        if args.skip_gyroid_slice:
            if not args.geometric_base.is_file():
                raise SystemExit(f"missing geometric base: {args.geometric_base}")
            geo_sha = _write_sha(args.geometric_base)
            print("reuse_geometric", args.geometric_base, geo_sha, flush=True)
        else:
            print(
                "slice_gyroid",
                args.stl,
                f"density={args.slice_gyroid_density}% walls={args.wall_loops}",
                "->",
                args.geometric_base,
                flush=True,
            )
            stats = _slice_core_gyroid(
                args.stl,
                args.geometric_base,
                density=args.slice_gyroid_density,
                wall_loops=args.wall_loops,
                work_tag=f"t{args.sparse_density_pct}",
            )
            geo_sha = stats["base_sha256"]
    else:
        if not args.gyroid.is_file():
            raise SystemExit(f"Missing Gyroid reference {args.gyroid} (extract_references.py)")
        print("geometric_toolpath", args.gyroid, "->", args.geometric_base, flush=True)
        geo_sha = _build_geometric_base(args.gyroid, args.geometric_base)
    print("geometric_base_sha256", geo_sha, flush=True)

    if not args.skip_travel:
        base_text = args.geometric_base.read_text(encoding="utf-8")
        print("interior_travel", flush=True)
        interior_text, _ = _interior_travel(
            base_text,
            args.stl,
            strict_gap_beads=args.slice_gyroid_density == 0,
            allow_unresolved=args.slice_gyroid_density > 0,
        )
        args.interior.write_text(interior_text, encoding="utf-8")
        print("interior_sha256", _write_sha(args.interior))
    elif not args.interior.is_file():
        raise SystemExit(f"missing interior travel: {args.interior}")

    interior_text = args.interior.read_text(encoding="utf-8")
    out_text, summary = apply_toolpath_chain(interior_text, require_closed_wall_loops=args.require_closed_wall_loops)
    out_text = _apply_foam_material_to_gcode(
        out_text,
        infill_e_scale=args.infill_e_scale,
        sparse_density_pct=args.sparse_density_pct,
    )
    args.output.write_text(out_text, encoding="utf-8")
    out_sha = _write_sha(args.output)
    sidecar = PHASE1 / "core_toolpath_apexlight_t3025_summary.json"
    sidecar.write_text(
        json.dumps({**summary, "output_sha256": out_sha, "output": args.output.name}, indent=2) + "\n",
        encoding="utf-8",
    )
    print("output_sha256", out_sha)
    print(
        "cw_rerouted",
        summary["continuous_walls"].get("rerouted"),
        "split_contours",
        summary["continuous_walls"].get("split_contours"),
        "t3003_rerouted",
        summary["comb_t3003"].get("rerouted"),
        "t3014_routed",
        summary["comb_t3014"].get("routed_count"),
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())