"""Native-aware validation entry. This is not the production gate.

`motion_defects` is the orthotic check the slice runs before it writes.
It fails a move that leaves the layer outline, extruding or not, and an
extruding lead-in that is not the wall path.


It parses the candidate and runs the production rule functions. It does not
set the slicer identity to OrcaSlicer. A production SLICER-SKIP is not a pass.
R3 fails the same bare-Z belt advance on this file and on the approved V3
ramp. That conflict is reported. It is not clearance and not a print authorization.
"""

import importlib.util
import sys
from pathlib import Path

from shapely.geometry import LineString
from shapely.prepared import prep

ENGINE = Path(__file__).resolve().parent
REPO = ENGINE.parents[2]
V3 = REPO / "experiments/native_slicer_handoff/references/approved_ramp_v3.gcode"


def _gate():
    spec = importlib.util.spec_from_file_location(
        "belt_gcode_gate", REPO / "validation" / "belt_gcode_gate.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _run_rules(gate, path: Path):
    text = path.read_text(encoding="utf-8", errors="replace")
    detected = gate.detect_slicer(text.splitlines())
    validator = gate.GcodeValidator(str(path), text=text)
    # Do not assign validator.slicer = "orcaslicer". The header is native.
    validator.parse()
    for name in (
        "check_zmach",
        "check_z_constancy",
        "check_no_negative_z",
        "check_no_z_only",
        "check_z_per_layer",
        "check_no_extrusion_z",
        "check_y_hops",
        "check_first_layer_y",
        "check_z_step",
        "check_z_monotonic",
    ):
        getattr(validator, name)()
    return detected, validator.results


def _words(code: str) -> dict:
    out = {}
    for word in code.split():
        if word and word[0] in "XYZEF" and len(word) > 1:
            try:
                out[word[0]] = float(word[1:])
            except ValueError:
                continue
    return out


def motion_defects(text: str, zones, toolpaths) -> dict:
    """Check every XY move against that layer's outline.

    `zones` and `toolpaths` line up with `;LAYER_CHANGE` blocks. A zone is
    the layer material. A toolpath is the extrusion centerlines. An XY move
    that leaves the outline by more than 0.6 mm is a defect whether or not
    it extrudes. The first extruding move after a bare Z advance is a
    lead-in, and it fails unless it already lies on the wall or infill path.
    """
    blocks = []
    current = []
    for line in text.splitlines():
        if line.startswith(";LAYER_CHANGE"):
            blocks.append(current)
            current = []
            continue
        current.append(line)
    blocks.append(current)
    layers = blocks[1:]
    outside = 0
    outside_mm = 0.0
    lead_ins = 0
    lead_outside = 0
    if len(layers) != len(zones):
        return {
            "outside": len(zones) + 1,
            "outside_mm": 0.0,
            "extruding_lead_ins": 0,
            "lead_ins_outside": 0,
            "detail": f"layer_blocks={len(layers)} zones={len(zones)}",
        }
    prepared = []
    buffered = []
    for zone in zones:
        if zone is None or zone.is_empty:
            prepared.append(None)
            buffered.append(None)
        else:
            grown = zone.buffer(0.6)
            buffered.append(grown)
            prepared.append(prep(grown))
    pos = None
    for lines, ready, zone, paths in zip(layers, prepared, buffered, toolpaths):
        pending_z = False
        for line in lines:
            code = line.split(";", 1)[0].strip()
            if not code.startswith("G0") and not code.startswith("G1"):
                continue
            words = _words(code)
            has_xy = "X" in words or "Y" in words
            if "Z" in words and not has_xy:
                pending_z = True
                continue
            if not has_xy or pos is None and "X" in words and "Y" in words:
                if "X" in words and "Y" in words:
                    # First positioning move has no previous point to test.
                    if pos is None:
                        pos = (words["X"], words["Y"])
                        pending_z = False
                        continue
                if not has_xy:
                    continue
            x = words.get("X", pos[0] if pos else None)
            y = words.get("Y", pos[1] if pos else None)
            if pos is None or x is None or y is None:
                if x is not None and y is not None:
                    pos = (x, y)
                continue
            nxt = (x, y)
            seg = LineString([pos, nxt])
            length = float(seg.length)
            if length >= 1e-4:
                leaked = 0.0
                if ready is None or not ready.covers(seg):
                    leaked = length if zone is None else float(seg.difference(zone).length)
                if leaked > 0.05:
                    outside += 1
                    outside_mm += leaked
                    if pending_z and "E" in words:
                        lead_outside += 1
                if pending_z and "E" in words and length > 0.2:
                    # Touching the path at one end is still a lead-in. The
                    # middle of a real wall or infill segment lies on it.
                    mid = seg.interpolate(0.5, normalized=True)
                    gap = None if paths is None or paths.is_empty else float(mid.distance(paths))
                    on_path = gap is not None and gap <= 0.35
                    if not on_path:
                        lead_ins += 1
            pos = nxt
            pending_z = False
    return {
        "outside": outside,
        "outside_mm": outside_mm,
        "extruding_lead_ins": lead_ins,
        "lead_ins_outside": lead_outside,
        "detail": (
            f"segments_outside={outside} mm={outside_mm:.2f} "
            f"extruding_lead_ins={lead_ins} lead_ins_outside={lead_outside}"
        ),
    }


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv:
        print("usage: native_validate.py CANDIDATE.gcode", file=sys.stderr)
        return 2
    path = Path(argv[0])
    if not path.is_file():
        print(f"missing {path}", file=sys.stderr)
        return 2
    text = path.read_text(encoding="utf-8", errors="replace")
    head = "\n".join(text.splitlines()[:12]).lower()
    if "unauthorized for printer execution" not in head:
        print("FAIL header does not say unauthorized for printer execution")
        return 1
    if "safe to print" in head or "authorized to print" in head:
        print("FAIL header claims the file may be printed")
        return 1
    gate = _gate()
    detected, results = _run_rules(gate, path)
    print("NATIVE VALIDATION")
    print("This entry is not Orca and it does not treat SLICER-SKIP as a pass.")
    print(f"production detect_slicer: {detected}")
    if detected != "orcaslicer":
        print(
            "The production CLI would return SLICER-SKIP on this header. "
            "That skip is not a pass. The rules below were executed anyway."
        )
    fails = 0
    for status, name, detail in results:
        print(f"{status:4} {name} {detail}")
        if status == "FAIL":
            fails += 1
    r3 = next((row for row in results if row[1] == "R3-NO-Z-ONLY"), None)
    v3_detected, v3_results = _run_rules(gate, V3)
    v3_r3 = next((row for row in v3_results if row[1] == "R3-NO-Z-ONLY"), None)
    print("R3 CONFLICT (labeled comparison, not a pass, not clearance)")
    print(f"candidate R3: {r3}")
    print(f"V3 reference R3: {v3_r3} (detect_slicer={v3_detected})")
    print(
        "Both fail R3-NO-Z-ONLY on the printed bare G1 Z belt advance. "
        "R3 was not edited and no X or Y word was added to the Z move."
    )
    print("NOT AUTHORIZED FOR PRINTER EXECUTION")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
