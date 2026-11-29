"""Native-aware validation entry. This is not the production gate.

It parses the candidate and runs the production rule functions. It does not
set the slicer identity to OrcaSlicer. A production SLICER-SKIP is not a pass.
R3 fails the same bare-Z belt advance on this file and on the approved V3
ramp. That conflict is reported. It is not clearance and not a print authorization.
"""

import importlib.util
import sys
from pathlib import Path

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
