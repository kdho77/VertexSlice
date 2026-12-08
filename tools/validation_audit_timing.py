#!/usr/bin/env python3
"""Instrument production validation timings on synthetic meshes (local audit only).

Does not modify server or engine code. Sets production env flags and reports
wall seconds per check via perf_counter wrappers around the same functions the
live path calls.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
import zipfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
ENGINE = REPO / "experiments" / "native_slicer_handoff/engine"
sys.path[:0] = [str(REPO / "validation"), str(ENGINE), str(REPO)]

# Production flags on live image (PR #82 patch + optimizer flags).
for key, val in {
    "VERTEXSLICE_WALL_SIMPLIFY": "1",
    "VERTEXSLICE_RETRACT_OPTIMIZE": "1",
    "VERTEXSLICE_MOTION_OPTIMIZE": "1",
    "VS_APEX_CORE_NATIVE": "1",
    "VERTEXSLICE_APEXLIGHT_NATIVE": "1",
}.items():
    os.environ.setdefault(key, val)

import native_orthotic as no  # noqa: E402
from meshio import read_stl  # noqa: E402
from server.chains.apex_core import prepare_belt_stl  # noqa: E402
from server.region_infill import verify_sliced_regions  # noqa: E402
from server.threemf_modifiers import prepare_belt_3mf  # noqa: E402
import native_validate as nv  # noqa: E402


SAMPLE_STL = REPO / "validation" / "test_models" / "orthocad_sample_top_insole.stl"


def _timed_validate(sections, plans, moves_by_layer, text: str) -> tuple[dict, dict[str, float]]:
  """Mirror native_orthotic._validate with per-check timings."""
  timings: dict[str, float] = {}
  checks = []

  def add(name, ok, detail):
    checks.append({"check": name, "ok": bool(ok), "detail": detail})

  t0 = time.perf_counter()
  add("layer_count", len(sections) > 0, f"{len(sections)} layers")
  open_walls = 0
  seam_off = 0
  for plan in plans:
    for feature, pts, _w, _s in plan["walls"]:
      if no._is_belt_bead(pts):
        continue
      if len(pts) < 4:
        open_walls += 1
        continue
      if __import__("math").hypot(pts[0][0] - pts[-1][0], pts[0][1] - pts[-1][1]) > 0.05:
        open_walls += 1
      if feature == "outer":
        min_y = min(p[1] for p in pts)
        if pts[0][1] > min_y + 0.5:
          seam_off += 1
  add("wall_continuity", open_walls == 0, f"open_walls={open_walls}")
  add("seam_bottom", seam_off == 0, f"outer_seams_off_bottom={seam_off}")
  timings["wall_continuity+seam_bottom"] = time.perf_counter() - t0

  t0 = time.perf_counter()
  unrouted = 0
  for moves in moves_by_layer:
    for kind, pts, _w, _s, tag in moves:
      if kind == "travel" and tag == "unrouted":
        unrouted += 1
  zones = []
  toolpaths = []
  for plan in plans:
    zone = plan["material"]
    lines = []
    for _feature, pts, _w, _s in plan["walls"]:
      if len(pts) >= 2:
        lines.append(__import__("shapely").geometry.LineString(pts))
    for pts in plan["infill"]:
      if len(pts) >= 2:
        lines.append(__import__("shapely").geometry.LineString(pts))
    zones.append(zone)
    toolpaths.append(__import__("shapely").ops.unary_union(lines) if lines else None)
  timings["build_motion_zones"] = time.perf_counter() - t0

  t0 = time.perf_counter()
  scan = nv._scan_gcode(text)
  timings["gcode_scan"] = time.perf_counter() - t0

  t0 = time.perf_counter()
  motion = nv.motion_defects(text, zones, toolpaths, island_hops=True, scan=scan)
  timings["travel_inside_motion_defects"] = time.perf_counter() - t0

  t0 = time.perf_counter()
  belt = nv.belt_start_defects(text, sections, scan=scan)
  timings["belt_start"] = time.perf_counter() - t0

  outside = motion["outside"] + unrouted
  add("belt_start", belt["ok"], belt["detail"])
  add(
    "travel_inside",
    outside == 0 and motion["extruding_lead_ins"] == 0,
    motion["detail"] + f" unrouted={unrouted}",
  )
  bad_e = scan["bad_e"]
  add("e_sanity", bad_e == 0, f"bad_extrusions={bad_e}")

  t0 = time.perf_counter()
  gaps = []
  for plan in plans:
    gap = no._bond_gap(plan)
    if gap is None:
      continue
    wall_w = plan["wall_w"]
    gyroid_w = plan["gyroid_w"] or wall_w
    overlap = (wall_w + gyroid_w) / 2.0 - gap
    gaps.append(overlap)
  if gaps:
    worst = min(gaps)
    add("skin_bond", worst >= no.BOND_MIN_MM, f"min_overlap_mm={worst:.3f} n={len(gaps)}")
  else:
    add("skin_bond", False, "no sparse layer produced an infill-to-wall gap")
  timings["skin_bond"] = time.perf_counter() - t0

  t0 = time.perf_counter()
  foot = "INCONCLUSIVE"
  try:
    sys.path.insert(0, str(REPO / "validation" / "handedness_gates"))
    from hand_classify import classify_points

    foot = classify_points(scan["hand_points"]).get("foot", "INCONCLUSIVE")
  except Exception as exc:
    foot = f"ERROR {exc}"
  add("handedness", foot in ("LEFT", "RIGHT"), f"foot={foot}")
  timings["handedness"] = time.perf_counter() - t0

  t0 = time.perf_counter()
  ys_low, ys_high = [], []
  xs_low, xs_high = [], []
  zs = [s["c"] for s in sections]
  if zs:
    z0, z1 = min(zs), max(zs)
    span = max(z1 - z0, 1e-6)
    for section, moves in zip(sections, moves_by_layer):
      if section["c"] <= z0 + 0.15 * span:
        yb, xb = ys_low, xs_low
      elif section["c"] >= z1 - 0.15 * span:
        yb, xb = ys_high, xs_high
      else:
        continue
      for kind, pts, _w, _s, _tag in moves:
        if kind == "travel":
          continue
        yb.extend(p[1] for p in pts)
        xb.extend(p[0] for p in pts)
  height_low = max(ys_low) if ys_low else None
  height_high = max(ys_high) if ys_high else None
  width_low = (max(xs_low) - min(xs_low)) if xs_low else None
  width_high = (max(xs_high) - min(xs_high)) if xs_high else None
  toe_first = height_low is not None and height_high is not None and height_low + 2.0 < height_high
  add(
    "print_direction",
    toe_first,
    f"low_z_height={None if height_low is None else round(height_low, 2)} "
    f"high_z_height={None if height_high is None else round(height_high, 2)}",
  )
  leaders = sum(1 for section in sections if len(section["polys"]) >= 2)
  add("leader_loops", True, f"layers_with_extra_outer={leaders}")
  timings["print_direction+leader_loops"] = time.perf_counter() - t0

  report = {
    "checks": checks,
    "layers": len(sections),
    "foot": foot,
    "leaders": leaders,
    "ok": all(item["ok"] for item in checks if item["check"] != "leader_loops"),
  }
  return report, {k: round(v, 4) for k, v in timings.items()}


_orig_validate = no._validate






def run_chain_total(material: str) -> float:
  from server.chains.apex_core import _slice_native
  from server.chains.apex_light import _run_apex_light_native

  stl = SAMPLE_STL
  t0 = time.perf_counter()
  if material == "apex_core":
    prepped, prep_meta = prepare_belt_stl(stl)
    _slice_native(prepped, prep_meta, {"sparse_infill_density": "26%"})
  else:
    _run_apex_light_native(stl, None, 2400, {"sparse_infill_density": "26%"}, "toe_first")
  return round(time.perf_counter() - t0, 4)


def main() -> int:
  results = {
    "mesh": {
      "path": str(SAMPLE_STL),
      "triangles": len(read_stl(SAMPLE_STL)),
    },
    "env": {
      k: os.environ.get(k)
      for k in (
        "VERTEXSLICE_WALL_SIMPLIFY",
        "VERTEXSLICE_RETRACT_OPTIMIZE",
        "VERTEXSLICE_MOTION_OPTIMIZE",
        "VS_APEX_CORE_NATIVE",
        "VERTEXSLICE_APEXLIGHT_NATIVE",
      )
    },
  }

  # Monkeypatch to capture validate timings inside build_gcode
  captured: dict = {}

  def _capture_validate(sections, plans, moves_by_layer, text: str):
    report, timings = _timed_validate(sections, plans, moves_by_layer, text)
    captured["timings"] = timings
    if not report["ok"]:
      raise no.NativeValidationError(report)
    return report

  no._validate = _capture_validate
  prepped, prep_meta = prepare_belt_stl(SAMPLE_STL)
  mesh = prep_meta.get("placed_main_stl") or prepped
  triangles = no.read_stl(Path(mesh))

  t_all = time.perf_counter()
  t0 = time.perf_counter()
  sections = no.sections_of(triangles, 0.0)
  results["apex_core"] = {
    "sections_of_s": round(time.perf_counter() - t0, 4),
    "slice_reaches_end_gate_s": round(time.perf_counter() - t0, 4),
  }
  t0 = time.perf_counter()
  text, report = no.build_gcode(triangles, density_percent=26, material="apex_core")
  slice_core = time.perf_counter() - t_all
  val = captured.get("timings", {})
  results["apex_core"].update(
    {
      "chain_total_s": run_chain_total("apex_core"),
      "build_gcode_wall_s": round(slice_core, 4),
      "native_validate_timings_s": val,
      "native_validate_total_s": round(sum(val.values()), 4),
      "layers": report.get("layers"),
    }
  )

  captured.clear()
  t_all = time.perf_counter()
  t0 = time.perf_counter()
  text_light, rep_light = no.build_gcode(triangles, density_percent=26, material="apex_light")
  light_build = time.perf_counter() - t0
  results["apex_light"] = {
    "build_gcode_wall_s": round(light_build, 4),
    "chain_total_s": run_chain_total("apex_light"),
    "native_validate_timings_s": captured.get("timings", {}),
    "native_validate_total_s": round(sum(captured.get("timings", {}).values()), 4),
    "layers": rep_light.get("layers"),
  }

  # Region verify on 3MF: reuse test builder via exec of minimal fixture
  with tempfile.TemporaryDirectory() as td:
    work = Path(td)
    # Import test helper dynamically (tests only; not shipped)
    sys.path.insert(0, str(REPO / "tests"))
    from test_apexcore_native import NativeGeometryTest, _write_soft_pad_3mf  # noqa: E402

    tris = [tuple(map(tuple, tri)) for tri in read_stl(SAMPLE_STL)]
    box = (110.0, -50.0, 2.4, 140.0, 50.0, 6.8)
    src = work / "model.3mf"
    _write_soft_pad_3mf(src, tris, box, density="20%")
    _dest, meta = prepare_belt_3mf(src, dest_dir=work / "prep", x_center_mm=140, print_direction="toe_first")
    regions = [
      {
        "triangles": meta["placed_modifiers"][0]["triangles"],
        "percent": 20,
        "pattern": "gyroid",
      }
    ]
    gtext, _ = no.slice_stl(meta["placed_main_stl"], density_percent=26, regions=regions)
    t0 = time.perf_counter()
    vreport = verify_sliced_regions(src, gtext, material="apex_core", global_density_pct=26, engine="native")
    results["region_verify_3mf"] = {
      "verify_sliced_regions_s": round(time.perf_counter() - t0, 4),
      "verified": vreport["verified"],
      "prepared": vreport["prepared"],
    }

  no._validate = _orig_validate
  print(json.dumps(results, indent=2))
  return 0


if __name__ == "__main__":
  raise SystemExit(main())