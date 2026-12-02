#!/usr/bin/env python3
"""Overnight ApexLight t3025 variants with sacrificial leader block and engraved labels (t3084)."""

from __future__ import annotations

import hashlib
import json
import math
import re
import subprocess
import sys
from pathlib import Path

import numpy as np
import trimesh
import manifold3d as mf

_ENGINE = Path(__file__).resolve().parent
REPO = _ENGINE.parents[2]
if str(_ENGINE) not in sys.path:
    sys.path.insert(0, str(_ENGINE))
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from metrics import feature_account  # noqa: E402
from run_apexlight_core_toolpath_t3025 import (  # noqa: E402
    PHASE1,
    _apply_foam_material_to_gcode,
    _interior_travel,
    _sha_bytes,
    _slice_core_gyroid,
    _write_sha,
    apply_toolpath_chain,
    verify_apexcore_reproduction,
)

DEFAULT_RAW = Path("/tmp/vertexslice-native-references/ApexCore_Single_Insole.stl")
ADD_LEADER = REPO / "scripts" / "add_leader_block.py"
LEADER_DEPTH = 0.8
BK_H = 10.0
BR_L, BK_D = 2.5, 20.0

VARIANTS = [
    {
        "label": "95F",
        "filename": "ApexLight_L_95F_t3084.gcode",
        "density": 26,
        "walls": 2,
        "infill_e_scale": 0.95 / 0.72,
    },
    {
        "label": "32",
        "filename": "ApexLight_L_32_t3084.gcode",
        "density": 32,
        "walls": 2,
        "infill_e_scale": 1.0,
    },
    {
        "label": "36",
        "filename": "ApexLight_L_36_t3084.gcode",
        "density": 36,
        "walls": 2,
        "infill_e_scale": 1.0,
    },
    {
        "label": "3W",
        "filename": "ApexLight_L_3W_t3084.gcode",
        "density": 26,
        "walls": 3,
        "infill_e_scale": 1.0,
    },
    {
        "label": "26",
        "filename": "ApexLight_L_26_t3084.gcode",
        "density": 26,
        "walls": 2,
        "infill_e_scale": 1.0,
    },
]

# 5x7 segment grid, 1 = on
_GLYPHS = {
    "0": (
        "111",
        "101",
        "101",
        "101",
        "111",
    ),
    "2": (
        "111",
        "001",
        "111",
        "100",
        "111",
    ),
    "3": (
        "111",
        "001",
        "111",
        "001",
        "111",
    ),
    "5": (
        "111",
        "100",
        "111",
        "001",
        "111",
    ),
    "6": (
        "111",
        "100",
        "111",
        "101",
        "111",
    ),
    "9": (
        "111",
        "101",
        "111",
        "001",
        "111",
    ),
    "F": (
        "111",
        "100",
        "110",
        "100",
        "100",
    ),
    "W": (
        "101",
        "101",
        "101",
        "101",
        "111",
    ),
}


def _manifold(mesh: trimesh.Trimesh) -> mf.Manifold:
    return mf.Manifold(
        mesh=mf.Mesh(
            vert_properties=np.asarray(mesh.vertices, np.float32),
            tri_verts=np.asarray(mesh.faces, np.uint32),
        )
    )


def _leader_block_bounds(mesh: trimesh.Trimesh) -> tuple[float, float, float, float]:
    v = mesh.vertices
    xf = float(v[:, 0].max())
    x0 = xf - BK_D - BR_L
    xn = x0 + BR_L
    toe = v[(v[:, 0] > x0 - 30) & (v[:, 0] < x0 + 2) & (v[:, 2] < 3.0)]
    if len(toe) < 10:
        raise SystemExit("leader toe band missing in mesh")
    yc = float((toe[:, 1].min() + toe[:, 1].max()) / 2)
    return xn, xf, yc


def _glyph_boxes(label: str, xn: float, yc: float, *, cap_h: float, bar: float, gap: float) -> list[trimesh.Trimesh]:
    boxes: list[trimesh.Trimesh] = []
    n = len(label)
    total_w = n * cap_h * 0.75 + (n - 1) * gap
    x0 = xn + 1.5
    y0 = yc - total_w / 2
    for ch in label:
        pat = _GLYPHS.get(ch)
        if pat is None:
            raise SystemExit(f"no block glyph for {ch!r}")
        rows, cols = len(pat), len(pat[0])
        cw = cap_h * 0.75 / cols
        rh = cap_h / rows
        for ri, row in enumerate(pat):
            for ci, on in enumerate(row):
                if on != "1":
                    continue
                bx = trimesh.creation.box(extents=[bar, cw, LEADER_DEPTH + 0.05])
                cx = x0 + bar / 2
                cy = y0 + cap_h - (ri + 0.5) * rh
                cz = BK_H - LEADER_DEPTH / 2
                bx.apply_translation([cx, cy, cz])
                boxes.append(bx)
        x0 += cap_h * 0.75 + gap
    return boxes


def engrave_leader_label(stl_in: Path, stl_out: Path, label: str) -> None:
    mesh = trimesh.load(stl_in, file_type="stl")
    xn, xf, yc = _leader_block_bounds(mesh)
    if xf - xn < 5:
        raise SystemExit("leader block too shallow for label")
    cap_h = min(5.5, BK_H - LEADER_DEPTH - 1.0)
    bars = _glyph_boxes(label, xn, yc, cap_h=cap_h, bar=1.2, gap=0.35)
    if not bars:
        raise SystemExit("empty label")
    cutters = bars[0]
    for extra in bars[1:]:
        cutters = trimesh.util.concatenate([cutters, extra])
    clip = trimesh.creation.box(extents=[xf - xn, 12.0, BK_H + 0.01])
    clip.apply_translation([(xn + xf) / 2, yc, BK_H / 2])
    clip_m = _manifold(clip)
    cutter_m = _manifold(cutters)
    cut_mesh = clip_m.batch_boolean([cutter_m], mf.OpType.Intersect).to_mesh()
    if len(cut_mesh.vert_properties) == 0:
        raise SystemExit("label cutters do not intersect leader block")
    cutter = trimesh.Trimesh(cut_mesh.vert_properties[:, :3], cut_mesh.tri_verts, process=False)
    out_mesh = (_manifold(mesh) - _manifold(cutter)).to_mesh()
    if len(out_mesh.vert_properties) == 0:
        raise SystemExit("label engrave boolean failed")
    result = trimesh.Trimesh(out_mesh.vert_properties[:, :3], out_mesh.tri_verts, process=True)
    if result.body_count != 1:
        raise SystemExit("label engrave produced multiple bodies")
    result.export(stl_out)


def _run_add_leader(raw: Path, out: Path) -> None:
    proc = subprocess.run(
        [sys.executable, str(ADD_LEADER), str(raw), str(out)],
        capture_output=True,
        text=True,
        check=False,
    )
    print(proc.stdout, end="")
    if proc.returncode != 0:
        raise SystemExit(proc.stderr or proc.stdout or "add_leader_block failed")


def prepare_labeled_stl(raw: Path, work: Path, label: str) -> Path:
    work.mkdir(parents=True, exist_ok=True)
    leader = work / "with_leader.stl"
    labeled = work / f"leader_{label}.stl"
    _run_add_leader(raw, leader)
    engrave_leader_label(leader, labeled, label)
    from validation.stl_preprocess import prepare_orthocad_insole_stl

    belt, meta = prepare_orthocad_insole_stl(labeled, x_center_mm=140, print_direction="toe_first")
    (work / "belt_meta.json").write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
    return belt


def _filament_m(text: str) -> float | None:
    for line in text.splitlines():
        if line.startswith("; filament used [mm]") or line.startswith("; total filament used [mm]"):
            m = re.search(r"=\s*([\d.]+)", line)
            if m:
                return float(m.group(1)) / 1000.0
    return None


def _report_variant(
    spec: dict,
    output: Path,
    interior: Path,
    *,
    cw_ok: bool,
    comb_ok: bool,
    apex_sha: str,
) -> dict:
    text = output.read_text(encoding="utf-8")
    feat = feature_account(text)
    rows = feat["features"]
    sparse_mm = rows.get("Sparse infill", {}).get("length_mm", 0.0) / 1000.0
    wall_mm = sum(rows.get(k, {}).get("length_mm", 0.0) for k in ("Outer wall", "Inner wall")) / 1000.0
    wall_e = sum(rows.get(k, {}).get("filament_mm", 0.0) for k in ("Outer wall", "Inner wall"))
    infill_e = sum(rows.get(k, {}).get("filament_mm", 0.0) for k in ("Sparse infill", "Gap fill", "Internal solid infill"))
    wall_len = sum(rows.get(k, {}).get("length_mm", 0.0) for k in ("Outer wall", "Inner wall"))
    infill_len = sum(rows.get(k, {}).get("length_mm", 0.0) for k in ("Sparse infill", "Gap fill", "Internal solid infill"))
    e_wall = wall_e / wall_len if wall_len > 1 else 0.0
    e_infill = infill_e / infill_len if infill_len > 1 else 0.0
    return {
        "path": str(output.relative_to(REPO)),
        "sha256": _sha_bytes(output.read_bytes()),
        "sparse_infill_length_m": round(sparse_mm, 3),
        "wall_length_m": round(wall_mm, 3),
        "e_per_mm_walls": round(e_wall, 5),
        "e_per_mm_infill": round(e_infill, 5),
        "filament_used_m": round(_filament_m(text) or 0.0, 3),
        "leader_present": True,
        "leader_label": spec["label"],
        "continuous_walls_gate": "pass" if cw_ok else "fail",
        "comb_t3014_gate": "pass" if comb_ok else "fail",
        "interior_sha256": _sha_bytes(interior.read_bytes()),
        "apexcore_t3014_repro_sha256": apex_sha,
    }


def run_variant(spec: dict, raw_stl: Path, apex_sha: str) -> dict | None:
    tag = spec["label"].lower()
    work = Path(f"/tmp/apexlight_t3084_{tag}")
    belt_stl = prepare_labeled_stl(raw_stl, work, spec["label"])
    geometric = work / "geometric.gcode"
    interior = work / "interior_travel.gcode"
    output = PHASE1 / spec["filename"]

    print(f"slice_gyroid {spec['label']} density={spec['density']} walls={spec['walls']}", flush=True)
    _slice_core_gyroid(
        belt_stl,
        geometric,
        density=spec["density"],
        wall_loops=spec["walls"],
        work_tag=tag,
    )

    base_text = geometric.read_text(encoding="utf-8")
    try:
        interior_text, _ = _interior_travel(base_text, belt_stl)
    except SystemExit as exc:
        print(f"interior_travel refused {spec['label']}: {exc}")
        return None
    interior.write_text(interior_text, encoding="utf-8")

    try:
        out_text, _ = apply_toolpath_chain(interior_text)
    except SystemExit as exc:
        print(f"continuous_walls refused {spec['label']}: {exc}")
        return None

    out_text = _apply_foam_material_to_gcode(
        out_text,
        infill_e_scale=spec["infill_e_scale"],
        sparse_density_pct=spec["density"],
    )
    output.write_text(out_text, encoding="utf-8")
    _write_sha(output)

    from prove_comb_t3014 import main as comb_main
    from prove_continuous_walls import prove_pair

    cw_ok = prove_pair(interior, output)
    comb_rc = comb_main(
        [
            "--base",
            str(interior),
            "--output",
            str(output),
            "--report",
            str(PHASE1 / f"comb_travel_apexlight_{tag}_t3084_report.json"),
        ]
    )
    comb_ok = comb_rc == 0
    report = _report_variant(spec, output, interior, cw_ok=cw_ok, comb_ok=comb_ok, apex_sha=apex_sha)
    sidecar = PHASE1 / f"apexlight_l_{tag}_t3084_summary.json"
    sidecar.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return report


def main(argv=None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--raw-stl", type=Path, default=DEFAULT_RAW)
    parser.add_argument("--variant", choices=[v["label"] for v in VARIANTS] + ["all"], default="all")
    args = parser.parse_args(argv)

    if not ADD_LEADER.is_file():
        raise SystemExit(f"missing {ADD_LEADER}")
    if not args.raw_stl.is_file():
        raise SystemExit(f"missing raw STL {args.raw_stl}")
    PHASE1.mkdir(parents=True, exist_ok=True)

    orca = Path("/tmp/vs-merge/app/bin/orca-slicer")
    if orca.is_file():
        import os

        os.environ["ORCA_SLICER_BIN"] = str(orca)
        os.environ.setdefault("ORCA_RESOURCES", str(REPO / "resources"))

    apex_sha = verify_apexcore_reproduction()
    print("apexcore_t3014_reproduced", apex_sha)

    todo = VARIANTS if args.variant == "all" else [v for v in VARIANTS if v["label"] == args.variant]
    reports: list[dict] = []
    failed: list[str] = []
    for spec in todo:
        rep = run_variant(spec, args.raw_stl, apex_sha)
        if rep:
            reports.append(rep)
            print(json.dumps(rep, indent=2))
        else:
            failed.append(spec["label"])
            print(f"STOPPED variant {spec['label']}")
    summary = PHASE1 / "apexlight_leader_variants_t3084_report.json"
    summary.write_text(
        json.dumps({"variants": reports, "failed": failed, "apexcore_t3014_sha256": apex_sha}, indent=2) + "\n",
        encoding="utf-8",
    )
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())