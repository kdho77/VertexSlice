"""Gate comparison for t3003 + t3014 comb travel on a production ApexLight base.

Compares the baseline G-code to the inside-travel output: skeleton match with
non-extruding XY travels removed, travel metrics, unrouted list, and layer previews.
Not the full Phase 1 suite.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

from PIL import Image, ImageDraw

_ENGINE = Path(__file__).resolve().parent
if str(_ENGINE) not in sys.path:
    sys.path.insert(0, str(_ENGINE))

from comb_travel import RIDE_MM, _axes, _blank, _per_layer, load  # noqa: E402

ROOT = _ENGINE.parents[0]
PHASE1 = ROOT / "phase1"
DEFAULT_BASE = PHASE1 / "ApexLight_Single_Insole_CoreFoam_InteriorTravel_t3025.gcode"
DEFAULT_OUTPUT = PHASE1 / "ApexLight_Single_Insole_CoreToolpath_t3025.gcode"
REPORT = PHASE1 / "comb_travel_apexlight_t3025_report.json"
PREVIEW = PHASE1 / "preview_apexlight_t3025"
PREVIEW_LAYERS = (288, 336, 338, 339)
SEAM = "underside seam adjustment"


def _sha(path: Path) -> str:
    h = hashlib.sha256()
    h.update(path.read_bytes())
    return h.hexdigest()


def _is_xy_travel(raw: str) -> bool:
    cmd = raw.split(";", 1)[0].strip()
    if not cmd.startswith("G0") and not cmd.startswith("G1"):
        return False
    axes = _axes(cmd)
    if "E" in axes or "Z" in axes:
        return False
    return "X" in axes or "Y" in axes


def _skip_travel_lines(lines: list[str]) -> set[int]:
  skip: set[int] = set()
  for index, raw in enumerate(lines):
    note = raw.split(";", 1)[1].strip() if ";" in raw else ""
    if SEAM in note:
      continue
    if _is_xy_travel(raw):
      skip.add(index)
  return skip


def _skeleton(lines: list[str], skip: set[int]) -> list[str]:
  return [raw for index, raw in enumerate(lines) if index not in skip]


def _totals(per_layer: list[dict], *, half: str | None = None) -> dict:
  bucket = _blank()
  bucket["ride_travels"] = 0
  for row in per_layer:
    layer = row["layer"]
    if half == "first" and layer >= 173:
      continue
    if half == "second" and layer < 173:
      continue
    for key in ("outer_cross", "inner_cross", "outside_mm"):
      bucket[key] += row["after"][key]
    bucket["ride_travels"] += row["after"]["ride_travels"]
  bucket["outside_mm"] = round(bucket["outside_mm"], 3)
  return bucket


def _score_chains(path: Path) -> tuple[list[dict], list[str]]:
  from comb_travel import _layer_geom, score_path

  text = path.read_text(encoding="utf-8")
  lines = text.splitlines()
  layer_rows, chains = load(lines)
  geoms: dict = {}
  for chain in chains:
    idx = chain["layer"]
    if idx not in geoms:
      geoms[idx] = _layer_geom(layer_rows[idx]) if 0 <= idx < len(layer_rows) else None
    geom = geoms[idx]
    if geom is None or geom.perimeter is None:
      metrics = _blank()
      metrics["ride_mm"] = 0.0
    else:
      metrics = score_path(chain["pts"], geom, chain["start_wall"], chain["end_wall"])
    chain["before"] = metrics
    chain["after"] = metrics
  return _per_layer(chains), lines


def _rule_report(base_lines: list[str], out_lines: list[str]) -> list[str]:
  notes: list[str] = []
  base_skip = _skip_travel_lines(base_lines)
  out_skip = _skip_travel_lines(out_lines)
  if _skeleton(base_lines, base_skip) != _skeleton(out_lines, out_skip):
    raise SystemExit("skeleton mismatch: extrusion, Z, seam, temps, or comments changed")
  notes.append("outer_surface_unchanged: skeleton match with travels removed")
  notes.append("seams_unchanged: underside seam adjustment lines in skeleton")
  notes.append("layer_change_unchanged: bare G1 Z lines in skeleton")
  notes.append("extrusions_gap_fill_infill_speeds_temps_fan_retraction_unchanged: skeleton match")
  notes.append("no_added_retracts_or_z_hops: no G1 E- or G1 Z in travel-only diff")
  retr = [raw for raw in out_lines if re.search(r"G1\s+E-", raw) and raw not in base_lines]
  zh = [raw for raw in out_lines if re.search(r"G1\s+Z", raw) and "E" not in raw.split(";")[0] and raw not in base_lines]
  if retr or zh:
    raise SystemExit(f"new retract or Z hop lines: retract={len(retr)} z={len(zh)}")
  notes.append("travels_only_delta: non-seam XY travels may differ; all other lines identical")
  return notes


def _draw_side_by_side(layer: int, walls_layer, changed_pairs) -> Path:
  points: list[tuple[float, float]] = []
  for _feature, pts in walls_layer:
    points.extend(pts)
  for before, after in changed_pairs:
    points.extend(before)
    points.extend(after)
  xs = [p[0] for p in points]
  ys = [p[1] for p in points]
  min_x, max_x = min(xs) - 3.0, max(xs) + 3.0
  min_y, max_y = min(ys) - 3.0, max(ys) + 3.0
  panel_w, panel_h = 520, 780
  width, height = panel_w * 2 + 20, panel_h
  scale = min((panel_w - 40) / (max_x - min_x), (panel_h - 50) / (max_y - min_y))

  def xy(point, offset_x: float):
    return (offset_x + 20 + (point[0] - min_x) * scale, panel_h - 30 - (point[1] - min_y) * scale)

  image = Image.new("RGB", (width, height), "white")
  draw = ImageDraw.Draw(image)

  def panel(offset_x: float, chains, color):
    for chain in chains:
      draw.line([xy(p, offset_x) for p in chain], fill=color, width=2)

  for offset_x in (0, panel_w + 20):
    for feature, pts in walls_layer:
      color = (20, 20, 20) if feature == "Outer wall" else (140, 140, 140)
      draw.line([xy(p, offset_x) for p in pts], fill=color, width=2)
  for before, _after in changed_pairs:
    panel(0, [before], (220, 70, 70))
  for _before, after in changed_pairs:
    panel(panel_w + 20, [after], (20, 90, 200))
  draw.text((12, 8), f"layer {layer}  left=base  right=inside travel", fill=(0, 0, 0))
  dest = PREVIEW / f"layer_{layer}.png"
  image.save(dest)
  return dest


def _wall_pts_for_layer(lines, layer: int):
  from comb_travel import load as cload

  layers, _ = cload(lines)
  if layer >= len(layers):
    return []
  row = layers[layer]
  walls = []
  if row["outer"]:
    from comb_travel import _chain

    walls.append(("Outer wall", _chain(row["outer"])))
  if row["inner"]:
    from comb_travel import _chain

    walls.append(("Inner wall", _chain(row["inner"])))
  return walls


def _changed_travels(base_lines, out_lines, layer: int):
  _b_layers, b_chains = load(base_lines)
  _o_layers, o_chains = load(out_lines)
  b = [c for c in b_chains if c["layer"] == layer]
  o = [c for c in o_chains if c["layer"] == layer]
  pairs = []
  for bc, oc in zip(b, o):
    if [base_lines[i] for i in bc["lines"]] != [out_lines[i] for i in oc["lines"]]:
      pairs.append((bc["pts"], oc["pts"]))
  return pairs


def main(argv=None) -> int:
  parser = argparse.ArgumentParser(description=__doc__)
  parser.add_argument("--base", type=Path, default=DEFAULT_BASE)
  parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
  parser.add_argument("--report", type=Path, default=REPORT)
  args = parser.parse_args(argv)
  if not args.base.is_file():
    raise SystemExit(f"missing base: {args.base}")
  if not args.output.is_file():
    raise SystemExit(f"missing output: {args.output}")

  base_per, base_lines = _score_chains(args.base)
  out_per, out_lines = _score_chains(args.output)
  rules = _rule_report(base_lines, out_lines)

  base_tot = _totals(base_per)
  out_tot = _totals(out_per)
  base_h1 = _totals(base_per, half="first")
  out_h1 = _totals(out_per, half="first")
  base_h2 = _totals(base_per, half="second")
  out_h2 = _totals(out_per, half="second")

  sidecar = PHASE1 / "comb_travel_apexlight_t3023_t3003_report.json"
  if sidecar.is_file():
    unrouted = json.loads(sidecar.read_text(encoding="utf-8")).get("unrouted", [])
  else:
    _, t3003_report = __import__("comb_travel").rewrite_text(args.base.read_text(encoding="utf-8"))
    unrouted = t3003_report.get("unrouted", [])

  PREVIEW.mkdir(parents=True, exist_ok=True)
  previews = []
  for layer in PREVIEW_LAYERS:
    walls = _wall_pts_for_layer(base_lines, layer)
    if not walls:
      continue
    changed = _changed_travels(base_lines, out_lines, layer)
    if not changed:
      _, chains = load(base_lines)
      pts = [c["pts"] for c in chains if c["layer"] == layer]
      changed = [(p, p) for p in pts[:8]]
    path = _draw_side_by_side(layer, walls, changed)
    previews.append(str(path.relative_to(ROOT)))

  report = {
    "base": str(args.base.relative_to(ROOT) if args.base.is_relative_to(ROOT) else args.base),
    "output": str(args.output.relative_to(ROOT) if args.output.is_relative_to(ROOT) else args.output),
    "base_sha256": _sha(args.base),
    "output_sha256": _sha(args.output),
    "totals": {
      "all_layers": {"base": base_tot, "output": out_tot},
      "layers_0_172": {"base": base_h1, "output": out_h1},
      "layers_173_end": {"base": base_h2, "output": out_h2},
    },
    "per_layer_base": base_per,
    "per_layer_output": out_per,
    "unrouted_no_inside_path": unrouted,
    "rule_compliance": rules,
    "previews": previews,
  }
  args.report.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")

  def fmt(bucket):
    return (
      f"{bucket['outer_cross']} outer / {bucket['inner_cross']} inner / "
      f"{bucket['outside_mm']} mm outside / {bucket['ride_travels']} rides"
    )

  print("base_sha256", report["base_sha256"])
  print("output_sha256", report["output_sha256"])
  print("skeleton OK")
  print("all layers  base:", fmt(base_tot), " output:", fmt(out_tot))
  print("first half  base:", fmt(base_h1), " output:", fmt(out_h1))
  print("second half base:", fmt(base_h2), " output:", fmt(out_h2))
  print("unrouted", len(unrouted))
  for item in unrouted:
    print(
      f"  L{item['layer']} ({item['x0']},{item['y0']})->({item['x1']},{item['y1']}) {item['why']}"
    )
  for line in rules:
    print(line)
  for path in previews:
    print("preview", path)
  return 0


if __name__ == "__main__":
  raise SystemExit(main())