#!/usr/bin/env python3
"""Before/after proof for the shared non-extruding Y floor.

Public sample only (validation/test_models/orthocad_sample_top_insole.stl).
No patient geometry. Prints one JSON object and exits 0 when every case
keeps extruding lines, layer count, E, and the time lines identical, and
the default-printer diff is only travel-line Y.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
SAMPLE = REPO / "validation" / "test_models" / "orthocad_sample_top_insole.stl"
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "experiments" / "native_slicer_handoff" / "engine"))

from server.chains.apex_core import _core_emit, _native_regions, prepare_belt_stl  # noqa: E402
from server.printers import export_gcode, motion_summary  # noqa: E402
from server.profile_registry import resolve_material  # noqa: E402
from server.threemf_modifiers import prepare_belt_3mf  # noqa: E402
from tests.proof_parallel_slice import mirror_stl_y  # noqa: E402
from tests.test_apexcore_native import _write_soft_pad_3mf  # noqa: E402

PAD_BOX = (110.0, -50.0, 2.4, 140.0, 50.0, 6.8)


def _words(code: str) -> dict[str, float]:
    found = {}
    for part in code.split():
        if len(part) > 1 and part[0] in "XYZEF":
            try:
                found[part[0]] = float(part[1:])
            except ValueError:
                pass
    return found


def _is_extruding(code: str) -> bool:
    """A motion line that lays down filament. M201/M203/M205 also carry an E word."""
    if not _is_motion(code):
        return False
    words = _words(code)
    return words.get("E", 0.0) > 1e-9 and ("X" in words or "Y" in words)


def _is_motion(code: str) -> bool:
    head = code.split(";", 1)[0].strip().split(" ", 1)[0] if code.split(";", 1)[0].strip() else ""
    return head in {"G0", "G00", "G1", "G01", "G2", "G02", "G3", "G03"}


def _classify(before: str, after: str) -> dict:
    b_lines = before.splitlines()
    a_lines = after.splitlines()
    if len(b_lines) != len(a_lines):
        return {"ok": False, "reason": f"line count {len(b_lines)} vs {len(a_lines)}", "changed": -1}
    changed = []
    bad = []
    for index, (old, new) in enumerate(zip(b_lines, a_lines), start=1):
        if old == new:
            continue
        old_code = old.split(";", 1)[0]
        new_code = new.split(";", 1)[0]
        old_words = old_code.split()
        new_words = new_code.split()
        old_y = next((word for word in old_words if word.startswith("Y")), "")
        new_y = next((word for word in new_words if word.startswith("Y")), "")
        y_only = (
            _is_motion(old)
            and not _is_extruding(old_code)
            and [part for part in old_words if not part.startswith("Y")] == [part for part in new_words if not part.startswith("Y")]
            and old_y.startswith("Y-")
            and new_y == "Y0.090"
            and old.split(";", 1)[1:] == new.split(";", 1)[1:]
        )
        changed.append({"line": index, "before": old, "after": new})
        if not y_only:
            bad.append(index)
    return {
        "ok": not bad and len(b_lines) == len(a_lines),
        "changed": len(changed),
        "bad_lines": bad[:8],
        "samples": changed[:3],
    }


def _travel_y_max(text: str) -> float | None:
    y = None
    found = []
    for line in text.splitlines():
        code = line.split(";", 1)[0].strip()
        if not _is_motion(code):
            continue
        words = _words(code)
        if "Y" in words:
            y = words["Y"]
        if _is_extruding(code) or y is None or not ({"X", "Y"} & set(words)):
            continue
        found.append(y)
    return max(found) if found else None


def _time_lines(text: str) -> list[str]:
    kept = []
    for line in text.splitlines():
        if (
            line.startswith("; estimated printing time")
            or line.startswith(";TIME:")
            or line.startswith("M73 ")
        ):
            kept.append(line)
    return kept


def _extruding(text: str) -> list[str]:
    out = []
    for line in text.splitlines():
        code = line.split(";", 1)[0]
        if _is_extruding(code):
            out.append(line)
    return out


def _prepare(work: Path, kind: str, side: str):
    if kind == "stl":
        src = work / f"{side}.stl"
        data = SAMPLE.read_bytes() if side == "sample" else mirror_stl_y(SAMPLE.read_bytes())
        src.write_bytes(data)
        prepped, meta = prepare_belt_stl(src)
        return prepped, meta
    from meshio import read_stl
    from tests.proof_parallel_slice import mirror_tris

    tris = [tuple(map(tuple, tri)) for tri in read_stl(SAMPLE)]
    if side == "mirrored":
        tris = mirror_tris(tris)
    src = work / f"{side}.3mf"
    _write_soft_pad_3mf(src, tris, PAD_BOX, density="20%")
    return prepare_belt_3mf(src, dest_dir=work / "prep", x_center_mm=140, print_direction="toe_first")


def _raw(mesh: Path, meta: dict, material: str):
    from native_orthotic import build_gcode, read_stl

    regions = _native_regions(meta, 26, fixed_gyroid=(material == "apex_light"))
    emit = None if material == "apex_light" else _core_emit(material)
    return build_gcode(
        read_stl(mesh),
        x_offset=0.0,
        density_percent=26,
        regions=regions,
        material=material,
        emit=emit,
    )


def main() -> int:
    cases = []
    failures = []
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        for material in ("apex_core", "apex_light"):
            spec = resolve_material(material)
            for kind in ("plain", "regional"):
                for side in ("sample", "mirrored"):
                    name = f"{material} {kind} {side}"
                    started = time.perf_counter()
                    work = root / name.replace(" ", "_")
                    work.mkdir()
                    prepped, meta = _prepare(work, "stl" if kind == "plain" else "3mf", side)
                    mesh = Path(meta["placed_main_stl"]) if meta.get("placed_main_stl") else prepped
                    raw, report = _raw(mesh, meta, material)
                    default = export_gcode(raw, "apex_v2", nozzle_c=spec.nozzle_c, material_bed_c=spec.bed_c)
                    v1 = export_gcode(raw, "apex_v1", nozzle_c=spec.nozzle_c, material_bed_c=spec.bed_c)
                    raw_stats = motion_summary(raw)
                    def_stats = motion_summary(default)
                    v1_stats = motion_summary(v1)
                    diff = _classify(raw, default)
                    extrude_same = _extruding(raw) == _extruding(default)
                    time_same = _time_lines(raw) == _time_lines(default)
                    layers_same = raw_stats["layers"] == def_stats["layers"] == v1_stats["layers"]
                    e_same = abs(raw_stats["extrusion_e"] - def_stats["extrusion_e"]) < 1e-6 and abs(
                        raw_stats["extrusion_e"] - v1_stats["extrusion_e"]
                    ) < 1e-6
                    # V1 bookends replace M73. The trailer time comment must still match.
                    raw_estimate = [line for line in _time_lines(raw) if line.startswith("; estimated") or line.startswith(";TIME:")]
                    v1_estimate = [line for line in _time_lines(v1) if line.startswith("; estimated") or line.startswith(";TIME:")]
                    v1_time_same = raw_estimate == v1_estimate
                    v1_extrude_y = []
                    raw_ex = _extruding(raw)
                    v1_ex = _extruding(v1)
                    extrude_y_same = len(raw_ex) == len(v1_ex)
                    if extrude_y_same:
                        for original, shifted in zip(raw_ex, v1_ex):
                            ow = _words(original.split(";", 1)[0])
                            nw = _words(shifted.split(";", 1)[0])
                            if abs(ow.get("Y", 0.0) - nw.get("Y", 0.0)) > 1e-6 or abs(ow.get("E", 0.0) - nw.get("E", 0.0)) > 1e-9:
                                extrude_y_same = False
                                break
                            if "X" in ow and abs((nw.get("X", 0.0) - ow["X"]) - (-5.0)) > 1e-3:
                                extrude_y_same = False
                                break
                    ok = (
                        diff["ok"]
                        and extrude_same
                        and time_same
                        and layers_same
                        and e_same
                        and v1_time_same
                        and extrude_y_same
                        and def_stats["travel_y_min"] is not None
                        and def_stats["travel_y_min"] >= 0.0
                        and v1_stats["travel_y_min"] is not None
                        and v1_stats["travel_y_min"] >= 0.0
                        and def_stats["negative_y_travels"] == 0
                        and v1_stats["negative_y_travels"] == 0
                    )
                    row = {
                        "case": name,
                        "foot": report.get("foot"),
                        "seconds": round(time.perf_counter() - started, 2),
                        "layers": raw_stats["layers"],
                        "extrusion_e": round(raw_stats["extrusion_e"], 5),
                        "time_lines": _time_lines(raw),
                        "move_y_min_before": raw_stats["travel_y_min"],
                        "move_y_max_before": _travel_y_max(raw),
                        "move_y_min_default": def_stats["travel_y_min"],
                        "move_y_max_default": _travel_y_max(default),
                        "move_y_min_v1": v1_stats["travel_y_min"],
                        "move_y_max_v1": _travel_y_max(v1),
                        "print_y_min": raw_stats["y_min"],
                        "changed_lines": diff["changed"],
                        "diff_samples": diff["samples"],
                        "extruding_lines_identical": extrude_same,
                        "v1_extruding_ye_identical_x_shifted": extrude_y_same,
                        "time_identical_default": time_same,
                        "time_comment_identical_v1": v1_time_same,
                        "ok": ok,
                    }
                    cases.append(row)
                    print(
                        f"{name} foot={report.get('foot')} {row['seconds']}s "
                        f"moveY {raw_stats['travel_y_min']} -> v2 {def_stats['travel_y_min']} "
                        f"v1 {v1_stats['travel_y_min']} changed={diff['changed']} ok={ok}",
                        flush=True,
                    )
                    if not ok:
                        failures.append(name)
    payload = {"failures": failures, "cases": cases}
    print("PROOF_JSON " + json.dumps(payload))
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
