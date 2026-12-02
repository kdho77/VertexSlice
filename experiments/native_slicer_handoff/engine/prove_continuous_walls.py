"""Proof for ApexCore_Single_Insole_ContinuousWalls_t2979.gcode.

Compares the rewritten file with the printed t2962 baseline. Not the Phase 1 suite.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

from PIL import Image, ImageDraw

from continuous_walls import _axes, _parse

ROOT = Path(__file__).resolve().parents[1]
PHASE1 = ROOT / "phase1"
BASELINE = PHASE1 / "ApexCore_Single_Insole_InteriorTravel_t2962.gcode"
REWRITTEN = PHASE1 / "ApexCore_Single_Insole_ContinuousWalls_t2979.gcode"
REPORT = PHASE1 / "continuous_walls_t2979_report.json"
RAMP = ROOT / "references" / "approved_ramp_v3.gcode"
PREVIEW = PHASE1 / "preview_t2979"

BASELINE_SHA = "be4b294105f9b2ddaf19437d760bfb7e86b1a82db425b070bffcd1ec85b25b11"
RAMP_SHA = "3425054763c89875b60770da70ac0e2c704153c1aa58c7520adf7e8aee562afa"
INTERIOR = re.compile(r"^G1 X-?\d+\.\d{3} Y-?\d+\.\d{3} F12000 ;interior$")
PREVIEW_LAYERS = (175, 220, 255, 270, 300, 336)


def _sha(path: Path) -> str:
    digest = hashlib.sha256()
    digest.update(path.read_bytes())
    return digest.hexdigest()


def _is_xy_travel(raw: str) -> bool:
    cmd = raw.split(";", 1)[0].strip()
    if not cmd.startswith("G0") and not cmd.startswith("G1"):
        return False
    axes = _axes(cmd)
    if "E" in axes or "Z" in axes:
        return False
    return "X" in axes or "Y" in axes


def _skeleton(lines, skip: set[int]) -> list[str]:
    return [raw for index, raw in enumerate(lines) if index not in skip]


def _check_hashes() -> list[str]:
    notes = []
    baseline = _sha(BASELINE)
    ramp = _sha(RAMP)
    rewritten = _sha(REWRITTEN)
    notes.append(f"baseline_sha256 {baseline} {'OK' if baseline == BASELINE_SHA else 'MISMATCH'}")
    notes.append(f"ramp_v3_sha256 {ramp} {'OK' if ramp == RAMP_SHA else 'MISMATCH'}")
    notes.append(f"rewritten_sha256 {rewritten}")
    if baseline != BASELINE_SHA or ramp != RAMP_SHA:
        raise SystemExit("a locked reference file changed")
    (REWRITTEN.with_suffix(".gcode.sha256")).write_text(rewritten + "\n", encoding="utf-8")
    return notes


def _check_structure(base_lines, new_lines, base_chains, new_chains) -> list[str]:
    notes = []
    base_skip = {line for chain in base_chains if not chain["locked"] for line in chain["lines"]}
    new_skip = {line for chain in new_chains if not chain["locked"] for line in chain["lines"]}
    if _skeleton(base_lines, base_skip) != _skeleton(new_lines, new_skip):
        raise SystemExit("non-travel lines differ: extrusion, retract, Z, seam, or temps moved")
    notes.append("skeleton_identical extrusion retract Z seam temps comments")

    base_walls = _parse(base_lines)[1]
    new_walls = _parse(new_lines)[1]
    if len(base_walls) != len(new_walls):
        raise SystemExit("wall loop count changed")
    for old, new in zip(base_walls, new_walls):
        if old["feature"] != new["feature"] or old["layer"] != new["layer"] or old["pts"] != new["pts"]:
            raise SystemExit(f"wall geometry changed on layer {old['layer']} {old['feature']}")
    notes.append(f"wall_loops_identical {len(base_walls)}")

    if len(base_chains) != len(new_chains):
        raise SystemExit(f"travel chain count {len(base_chains)} -> {len(new_chains)}")
    moved = 0
    for old, new in zip(base_chains, new_chains):
        if old["locked"] != new["locked"] or old["layer"] != new["layer"]:
            raise SystemExit("travel chain lock or layer changed")
        if old["pts"][0] != new["pts"][0] or old["pts"][-1] != new["pts"][-1]:
            raise SystemExit(f"travel endpoint moved on layer {old['layer']}")
        if old["locked"]:
            old_raw = [base_lines[line] for line in old["lines"]]
            new_raw = [new_lines[line] for line in new["lines"]]
            if old_raw != new_raw:
                raise SystemExit("a locked travel changed")
            continue
        if [base_lines[line] for line in old["lines"]] != [new_lines[line] for line in new["lines"]]:
            moved += 1
            for line in new["lines"]:
                if not INTERIOR.match(new_lines[line]):
                    raise SystemExit(f"replacement is not an interior travel: {new_lines[line]}")
    notes.append(f"travel_chains {len(base_chains)} endpoints_unchanged rewritten_chains {moved}")
    return notes


def _preview(base_lines, new_lines) -> list[str]:
    PREVIEW.mkdir(exist_ok=True)
    _, base_walls, seams = _parse(base_lines)
    base_chains, _, _ = _parse(base_lines)
    new_chains, _, _ = _parse(new_lines)
    written = []
    for layer in PREVIEW_LAYERS:
        walls = [wall for wall in base_walls if wall["layer"] == layer]
        if not walls:
            continue
        old = [chain for chain in base_chains if chain["layer"] == layer and not chain["locked"]]
        new = [chain for chain in new_chains if chain["layer"] == layer and not chain["locked"]]
        changed = [
            (before, after)
            for before, after in zip(old, new)
            if [base_lines[line] for line in before["lines"]] != [new_lines[line] for line in after["lines"]]
        ]
        path = _draw_layer(layer, walls, seams.get(layer), changed)
        written.append(str(path.relative_to(ROOT)))
    return written


def _draw_layer(layer, walls, seam, changed) -> Path:
    points = [point for wall in walls for point in wall["pts"]]
    for before, after in changed:
        points.extend(before["pts"])
        points.extend(after["pts"])
    xs = [point[0] for point in points]
    ys = [point[1] for point in points]
    min_x, max_x = min(xs) - 3.0, max(xs) + 3.0
    min_y, max_y = min(ys) - 3.0, max(ys) + 3.0
    width, height = 1100, 780
    scale = min((width - 40) / (max_x - min_x), (height - 50) / (max_y - min_y))

    def xy(point):
        return (20 + (point[0] - min_x) * scale, height - 30 - (point[1] - min_y) * scale)

    image = Image.new("RGB", (width, height), "white")
    draw = ImageDraw.Draw(image)
    for before, _after in changed:
        draw.line([xy(point) for point in before["pts"]], fill=(220, 70, 70), width=2)
    for _before, after in changed:
        draw.line([xy(point) for point in after["pts"]], fill=(20, 90, 200), width=2)
    for wall in walls:
        color = (20, 20, 20) if wall["feature"] == "Outer wall" else (140, 140, 140)
        draw.line([xy(point) for point in wall["pts"]], fill=color, width=2)
    if seam is not None:
        sx, sy = xy(seam)
        draw.ellipse((sx - 5, sy - 5, sx + 5, sy + 5), fill=(20, 150, 60))
    z = walls[0]["z"]
    draw.text((16, 8), f"layer {layer}  Z {z:.3f}  red baseline travel  blue interior  green seam", fill=(0, 0, 0))
    dest = PREVIEW / f"layer_{layer}.png"
    image.save(dest)
    return dest


def prove_pair(base: Path, output: Path) -> bool:
    """Skeleton + wall-loop check between interior-travel base and toolpath output."""
    base_lines = base.read_text(encoding="utf-8").splitlines()
    new_lines = output.read_text(encoding="utf-8").splitlines()
    base_chains = _parse(base_lines)[0]
    new_chains = _parse(new_lines)[0]
    try:
        _check_structure(base_lines, new_lines, base_chains, new_chains)
    except SystemExit:
        return False
    return True


def main() -> None:
    notes = _check_hashes()
    base_text = BASELINE.read_text(encoding="utf-8")
    new_text = REWRITTEN.read_text(encoding="utf-8")
    base_lines = base_text.splitlines()
    new_lines = new_text.splitlines()
    base_chains = _parse(base_lines)[0]
    new_chains = _parse(new_lines)[0]
    notes.extend(_check_structure(base_lines, new_lines, base_chains, new_chains))
    report = json.loads(REPORT.read_text(encoding="utf-8"))
    notes.append(
        "bands "
        + json.dumps(
            {
                name: {
                    key: bucket[key]
                    for key in (
                        "chains",
                        "locked",
                        "kept",
                        "rerouted",
                        "unrouted",
                        "travel_mm_before",
                        "travel_mm_after",
                        "cross_before",
                        "cross_after",
                        "ride_mm_before",
                        "ride_mm_after",
                        "outside_mm_before",
                        "outside_mm_after",
                    )
                }
                for name, bucket in report["bands"].items()
            }
        )
    )
    notes.append(f"wall_rotations {len(report['wall_rotations'])} split_contours {len(report['split_contours'])}")
    notes.append(f"unrouted {len(report['unrouted'])}")
    for item in report["unrouted"]:
        notes.append(
            f"  no_route L{item['layer']} Z{item['z']} ({item['x0']},{item['y0']})->({item['x1']},{item['y1']}) {item['why']}"
        )
    notes.extend("preview " + path for path in _preview(base_lines, new_lines))
    print("\n".join(notes))


if __name__ == "__main__":
    main()
