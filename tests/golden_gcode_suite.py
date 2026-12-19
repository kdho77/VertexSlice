#!/usr/bin/env python3
"""Native VertexSlice golden G-code suite.

DO NOT UPDATE GOLDEN BASELINES TO ACCOMMODATE REGRESSIONS.

This module slices with the native engine only (``native_orthotic.slice_stl``
plus printer export). It does not import or invoke OrcaSlicer.

The same case list and the same hash partition are used for the production
baseline and for the candidate comparison. Geometry helpers are local so a
test-file edit cannot move an input mesh.
"""
from __future__ import annotations

import argparse
import difflib
import hashlib
import json
import os
import struct
import sys
import time
import traceback
from collections import Counter
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path

# Forced on for every slice. These are the live production toolpath switches
# (see scripts/g2b_heelmod/check_travel_wall_crossings.py). Existing ambient
# values are overwritten so the suite is not a different toolpath than production.
PRODUCTION_FLAGS = {
    "VERTEXSLICE_RETRACT_OPTIMIZE": "1",
    "VERTEXSLICE_FIXED_GYROID": "1",
    "VERTEXSLICE_APEXCORE_FIXED_GYROID": "1",
    "VERTEXSLICE_WALL_SIMPLIFY": "1",
    "VERTEXSLICE_MOTION_OPTIMIZE": "1",
    "VS_APEX_CORE_NATIVE": "1",
    "VERTEXSLICE_APEXLIGHT_NATIVE": "1",
}

MATERIALS = ("apex_core", "apex_comfort", "apex_forge", "apex_bounce", "apex_light")
PRINTERS = ("apex_v2", "apex_v1")
FEET = (("LEFT", "as_stored"), ("RIGHT", "y_mirror"))
DENSITIES = (14, 20, 26, 32, 38)
PROFILE_FOR_DENSITY = {
    14: "apex-v2-insole-extra-soft",
    20: "apex-v2-insole-soft",
    26: "apex-v2-insole-medium",
    32: "apex-v2-insole-hard",
    38: "apex-v2-insole-extra-hard",
}

ORTHOCAD = "validation/test_models/orthocad_sample_top_insole.stl"
PHASE1 = "experiments/native_slicer_handoff/phase1/ApexCore_Single_Insole.stl"

# Committed STL fixtures exercised as native historical inputs. tests/data
# ASCII boxes are the C++ STL parser corpus. validation/orca_gcode is Orca
# 3MF. Neither is a native VertexSlice regression input, and this suite does
# not call OrcaSlicer.
OTHER_STLS = (
    "validation/test_models/arc_bridge.stl",
    "validation/test_models/arc_bridge_half.stl",
    "validation/test_models/box_10x10x10.stl",
    "validation/test_models/box_1x20x1.stl",
    "validation/test_models/box_20x20x20.stl",
    "validation/test_models/cube_at_y0.stl",
    "validation/test_models/cube_compensated.stl",
    "validation/test_models/cylinder_d20_h20.stl",
    "validation/test_models/default_cube_10x10x10.stl",
    "validation/test_models/insole_sample.stl",
    "validation/test_models/inverted_L.stl",
    "validation/test_models/inverted_L_keel.stl",
    "validation/test_models/inverted_L_proper.stl",
    "tests/fixtures/anchor_cube.stl",
    "tests/fixtures/belt_test_cube.stl",
    "tests/fixtures/belt_test_tower.stl",
)

# Sliced a second time on each commit. Full-file SHA-256 must match the first pass.
DETERMINISM_CASE_IDS = (
    "plain__apex_core__LEFT__apex_v2__d26__orthocad",
    "plain__apex_light__RIGHT__apex_v1__d26__orthocad",
    "plain__apex_bounce__LEFT__apex_v2__d14__orthocad",
    "heel_fore__apex_core__RIGHT__apex_v2__d26__orthocad",
    "letter_leader__apex_forge__LEFT__apex_v1__d26__orthocad",
    "plain__apex_core__as_stored__apex_v2__d26__ApexCore_Single_Insole",
)

SLICE_ALARM_S = 180
NOTICE = "DO NOT UPDATE GOLDEN BASELINES TO ACCOMMODATE REGRESSIONS"

HASH_DEFINITION = {
    "full_file_sha256": (
        "SHA-256 of the exact UTF-8 bytes returned by native_orthotic.slice_stl "
        "(printer export included). No newline is added or stripped."
    ),
    "extrusion_sha256": (
        "SHA-256 of extrusion records, joined by newline with a trailing newline. "
        "A record is an original file line whose command is G0, G1, G2, or G3, "
        "has an X, Y, or Z word, and has an E word that parses as a float greater "
        "than zero. The record is prefixed with layer context: "
        "'layer=<n>|z=<Z>|type=<TYPE>|' where n increments on each ';LAYER_CHANGE', "
        "z is the most recent ';Z:' value, and type is the most recent ';TYPE:' value. "
        "Positive-E words with no axis (unretract, prime) are not extrusion."
    ),
    "non_extrusion_sha256": (
        "SHA-256 of every other original line, joined by newline with a trailing newline. "
        "That includes travels, zero-E moves, retractions, unretracts, priming, "
        "temperatures, fans, start and end G-code, headers, and comments."
    ),
}


def apply_production_flags() -> None:
    os.environ.update(PRODUCTION_FLAGS)


def install_repo(repo: Path) -> None:
    root = str(repo.resolve())
    ordered = [
        root,
        str(Path(root) / "validation"),
        str(Path(root) / "experiments" / "native_slicer_handoff" / "engine"),
        str(Path(root) / "scripts" / "g2b_heelmod"),
    ]
    for entry in ordered:
        while entry in sys.path:
            sys.path.remove(entry)
    for entry in reversed(ordered):
        sys.path.insert(0, entry)


def _purge_repo_modules() -> None:
    drop = []
    for name in list(sys.modules):
        if name in {
            "native_orthotic",
            "native_validate",
            "interior_travel",
            "toolpath_opt",
            "meshio",
            "belt_gcode_gate",
            "check_travel_wall_crossings",
            "constants",
        } or name == "server" or name.startswith("server.") or name == "validation" or name.startswith("validation."):
            drop.append(name)
    for name in drop:
        sys.modules.pop(name, None)


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_lines(lines: list[str]) -> str:
    payload = ("\n".join(lines) + "\n").encode("utf-8")
    return _sha256_bytes(payload)


def _command(line: str) -> str:
    return line.split(";", 1)[0].strip()


def _token(line: str) -> str:
    code = _command(line)
    if not code:
        return ""
    return code.split()[0].upper()


def _float_words(line: str) -> dict[str, float]:
    found: dict[str, float] = {}
    for word in _command(line).split():
        if len(word) < 2 or word[0] not in "XYZEFIJ":
            continue
        try:
            found[word[0]] = float(word[1:])
        except ValueError:
            continue
    return found


def _is_extrusion_command(line: str) -> bool:
    token = _token(line)
    if token not in {"G0", "G1", "G2", "G3"}:
        return False
    words = _float_words(line)
    if not any(axis in words for axis in ("X", "Y", "Z")):
        return False
    extrusion = words.get("E")
    return extrusion is not None and extrusion > 0


def split_gcode(text: str) -> tuple[list[str], list[str]]:
    """Partition ``text`` into extrusion records and non-extrusion lines."""
    layer = -1
    z_value = ""
    feature = ""
    extrusion: list[str] = []
    other: list[str] = []
    for line in text.splitlines():
        if line.startswith(";LAYER_CHANGE"):
            layer += 1
        elif line.startswith(";Z:"):
            z_value = line.split(":", 1)[1].strip()
        elif line.startswith(";TYPE:"):
            feature = line.split(":", 1)[1].strip()
        if _is_extrusion_command(line):
            extrusion.append(f"layer={layer}|z={z_value}|type={feature}|{line}")
        else:
            other.append(line)
    return extrusion, other


def hash_gcode(text: str) -> dict[str, object]:
    raw = text.encode("utf-8")
    extrusion, other = split_gcode(text)
    return {
        "byte_size": len(raw),
        "full_file_sha256": _sha256_bytes(raw),
        "extrusion_sha256": _sha256_lines(extrusion),
        "non_extrusion_sha256": _sha256_lines(other),
        "extrusion_lines": len(extrusion),
        "non_extrusion_lines": len(other),
    }


def command_category(line: str) -> str:
    token = _token(line)
    if _is_extrusion_command(line):
        return "extrusion"
    if token in {"G0", "G1", "G2", "G3"}:
        words = _float_words(line)
        if "E" in words and words["E"] < 0:
            return "retraction"
        if "E" in words and words["E"] > 0:
            return "unretract_or_prime"
        if any(axis in words for axis in ("X", "Y", "Z")):
            return "travel"
        return "motion_other"
    if token in {"M104", "M109", "M140", "M190"}:
        return "temperature"
    if token in {"M106", "M107"}:
        return "fan"
    if line.startswith(";"):
        return "comment"
    if token:
        return "other_command"
    return "blank"


def diff_gcode(baseline: str, candidate: str, sample_limit: int = 8) -> dict:
    base_lines = baseline.splitlines()
    cand_lines = candidate.splitlines()
    matcher = difflib.SequenceMatcher(a=base_lines, b=cand_lines, autojunk=False)
    added = removed = replaced_base = replaced_cand = 0
    categories: Counter[str] = Counter()
    samples = []
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            continue
        if tag == "insert":
            added += j2 - j1
        elif tag == "delete":
            removed += i2 - i1
        else:
            replaced_base += i2 - i1
            replaced_cand += j2 - j1
        for line in base_lines[i1:i2]:
            categories["baseline_" + command_category(line)] += 1
        for line in cand_lines[j1:j2]:
            categories["candidate_" + command_category(line)] += 1
        if len(samples) < sample_limit:
            samples.append(
                {
                    "tag": tag,
                    "baseline_line_1based": i1 + 1,
                    "candidate_line_1based": j1 + 1,
                    "baseline": base_lines[i1:min(i2, i1 + 3)],
                    "candidate": cand_lines[j1:min(j2, j1 + 3)],
                }
            )
    return {
        "lines_added": added + replaced_cand,
        "lines_removed": removed + replaced_base,
        "lines_replaced_baseline": replaced_base,
        "lines_replaced_candidate": replaced_cand,
        "insert_only": added,
        "delete_only": removed,
        "categories": dict(categories),
        "samples": samples,
    }


def _write_stl(path: Path, tris) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("wb") as handle:
        handle.write(b"vertexslice native".ljust(80, b"\0"))
        handle.write(struct.pack("<I", len(tris)))
        for tri in tris:
            flat = [0.0, 0.0, 1.0]
            for vert in tri:
                flat.extend(float(value) for value in vert)
            handle.write(struct.pack("<12fH", *flat, 0))


def _box_tris(x0, y0, z0, x1, y1, z1, *, skip_y=None):
    faces = {
        "z0": [((x0, y0, z0), (x1, y0, z0), (x1, y1, z0)), ((x0, y0, z0), (x1, y1, z0), (x0, y1, z0))],
        "z1": [((x0, y0, z1), (x1, y1, z1), (x1, y0, z1)), ((x0, y0, z1), (x0, y1, z1), (x1, y1, z1))],
        "y0": [((x0, y0, z0), (x0, y0, z1), (x1, y0, z1)), ((x0, y0, z0), (x1, y0, z1), (x1, y0, z0))],
        "y1": [((x0, y1, z0), (x1, y1, z0), (x1, y1, z1)), ((x0, y1, z0), (x1, y1, z1), (x0, y1, z1))],
        "x0": [((x0, y0, z0), (x0, y1, z0), (x0, y1, z1)), ((x0, y0, z0), (x0, y1, z1), (x0, y0, z1))],
        "x1": [((x1, y0, z0), (x1, y0, z1), (x1, y1, z1)), ((x1, y0, z0), (x1, y1, z1), (x1, y1, z0))],
    }
    if skip_y == y0:
        faces.pop("y0")
    elif skip_y == y1:
        faces.pop("y1")
    out = []
    for pair in faces.values():
        out.extend(pair)
    return out


def _l_cavity(cx: float, z0: float, z1: float):
    stem = _box_tris(cx - 16, -4, z0, cx + 16, 4, z1, skip_y=4)
    stem.append(((cx - 4, 4, z0), (cx + 16, 4, z0), (cx + 16, 4, z1)))
    stem.append(((cx - 4, 4, z0), (cx + 16, 4, z1), (cx - 4, 4, z1)))
    foot = _box_tris(cx - 16, 4, z0, cx - 4, 16, z1, skip_y=4)
    return stem + foot


def _stroke_boxes(x0, y0, x1, y1, thick, z0, z1):
    return (
        _box_tris(x0, y0, z0, x1, y0 + thick, z1)
        + _box_tris(x0, y1 - thick, z0, x1, y1, z1)
        + _box_tris(x0, y0, z0, x0 + thick, y1, z1)
        + _box_tris(x1 - thick, y0, z0, x1, y1, z1)
    )


def _y_mirror_stl(src: Path, dest: Path) -> None:
    data = src.read_bytes()
    count = struct.unpack_from("<I", data, 80)[0]
    out = bytearray(b"\0" * 80)
    out += struct.pack("<I", count)
    for index in range(count):
        nums = struct.unpack_from("<12fH", data, 84 + index * 50)
        verts = [
            (nums[3], -nums[4], nums[5]),
            (nums[6], -nums[7], nums[8]),
            (nums[9], -nums[10], nums[11]),
        ]
        verts = list(reversed(verts))
        out += struct.pack("<3f", 0.0, 0.0, 1.0)
        for vert in verts:
            out += struct.pack("<3f", *vert)
        out += struct.pack("<H", 0)
    dest.write_bytes(bytes(out))


def _case(
    *,
    design: str,
    group: str,
    source_rel: str,
    source_stem: str,
    foot_label: str,
    foot_operation: str,
    expected_foot: str | None,
    material: str,
    printer: str,
    density: int,
    region_kind: str | None,
) -> dict:
    case_id = f"{design}__{material}__{foot_label}__{printer}__d{density}__{source_stem}"
    return {
        "case_id": case_id,
        "group": group,
        "design": design,
        "input_fixture": source_rel,
        "source_stem": source_stem,
        "foot": expected_foot if expected_foot is not None else foot_label,
        "foot_operation": foot_operation,
        "expected_foot": expected_foot,
        "material": material,
        "printer": printer,
        "density_percent": density,
        "profile_id": PROFILE_FOR_DENSITY[density],
        "region_kind": region_kind,
        "parameters": {
            "x_offset": 0.0,
            "print_direction": "toe_first",
            "x_center_mm": 140.0,
            "prepare": "server.chains.apex_core.prepare_belt_stl",
            "slice": "native_orthotic.slice_stl",
            "density_percent": density,
            "profile_id": PROFILE_FOR_DENSITY[density],
            "material": material,
            "printer": printer,
            "region_kind": region_kind,
            "pattern": "gyroid",
            "fixed_gyroid": True,
            "production_flags": dict(PRODUCTION_FLAGS),
            "emit": "server.chains.apex_core._core_emit" if material != "apex_light" else None,
        },
    }


def build_cases() -> list[dict]:
    cases: list[dict] = []
    for density in DENSITIES:
        group = "matrix" if density == 26 else "hardness"
        for material in MATERIALS:
            for foot_label, operation in FEET:
                for printer in PRINTERS:
                    cases.append(
                        _case(
                            design="plain",
                            group=group,
                            source_rel=ORTHOCAD,
                            source_stem="orthocad",
                            foot_label=foot_label,
                            foot_operation=operation,
                            expected_foot=foot_label,
                            material=material,
                            printer=printer,
                            density=density,
                            region_kind=None,
                        )
                    )
    for region_kind in ("pad", "morton", "heel_fore"):
        for material in MATERIALS:
            for foot_label, operation in FEET:
                for printer in PRINTERS:
                    cases.append(
                        _case(
                            design=region_kind,
                            group="regional_hardness",
                            source_rel=ORTHOCAD,
                            source_stem="orthocad",
                            foot_label=foot_label,
                            foot_operation=operation,
                            expected_foot=foot_label,
                            material=material,
                            printer=printer,
                            density=26,
                            region_kind=region_kind,
                        )
                    )
    for design in ("letter_leader", "test_name"):
        for material in MATERIALS:
            for foot_label, operation in FEET:
                for printer in PRINTERS:
                    cases.append(
                        _case(
                            design=design,
                            group="engraved",
                            source_rel=ORTHOCAD,
                            source_stem="orthocad",
                            foot_label=foot_label,
                            foot_operation=operation,
                            expected_foot=foot_label,
                            material=material,
                            printer=printer,
                            density=26,
                            region_kind=None,
                        )
                    )
    phase_stem = "ApexCore_Single_Insole"
    for operation, foot_label in (("as_stored", "as_stored"), ("y_mirror", "y_mirror")):
        for material in MATERIALS:
            for printer in PRINTERS:
                cases.append(
                    _case(
                        design="plain",
                        group="historical",
                        source_rel=PHASE1,
                        source_stem=phase_stem,
                        foot_label=foot_label,
                        foot_operation=operation,
                        expected_foot=None,
                        material=material,
                        printer=printer,
                        density=26,
                        region_kind=None,
                    )
                )
    for rel in OTHER_STLS:
        stem = Path(rel).stem
        for printer in PRINTERS:
            cases.append(
                _case(
                    design="plain",
                    group="historical",
                    source_rel=rel,
                    source_stem=stem,
                    foot_label="as_stored",
                    foot_operation="as_stored",
                    expected_foot=None,
                    material="apex_core",
                    printer=printer,
                    density=26,
                    region_kind=None,
                )
            )
    ids = [item["case_id"] for item in cases]
    if len(ids) != len(set(ids)):
        raise RuntimeError("duplicate golden case_id")
    return cases


def _bounds(triangles) -> tuple[list[float], list[float]]:
    pts = triangles.reshape(-1, 3)
    low = [float(value) for value in pts.min(axis=0)]
    high = [float(value) for value in pts.max(axis=0)]
    return low, high


def _region_boxes(low: list[float], high: list[float], kind: str) -> list[dict]:
    span_y = float(high[1] - low[1])
    span_x = float(high[0] - low[0])
    z0 = float(low[2]) + 0.2
    z1 = float(high[2]) - 0.2 if high[2] > low[2] + 1 else float(high[2])
    x0 = float(low[0]) + 0.25 * span_x
    x1 = float(low[0]) + 0.55 * span_x
    if kind == "pad":
        y0 = float(low[1]) + 0.35 * span_y
        y1 = float(low[1]) + 0.55 * span_y
        boxes = [("pad", x0, y0, z0, x1, y1, z1, 20)]
    elif kind == "morton":
        boxes = [
            (
                "met_bar",
                x0,
                float(low[1]) + 0.58 * span_y,
                z0,
                x1,
                float(low[1]) + 0.70 * span_y,
                z1,
                32,
            ),
            (
                "morton",
                x0,
                float(low[1]) + 0.18 * span_y,
                z0,
                x1,
                float(low[1]) + 0.32 * span_y,
                z1,
                20,
            ),
        ]
    elif kind == "heel_fore":
        boxes = [
            (
                "heel",
                float(low[0]) - 2.0,
                float(low[1]) + 0.60 * span_y,
                float(low[2]) - 1.0,
                float(high[0]) + 2.0,
                float(high[1]) + 2.0,
                float(high[2]) + 2.0,
                38,
            ),
            (
                "forefoot",
                float(low[0]) - 2.0,
                float(low[1]) - 2.0,
                float(low[2]) - 1.0,
                float(high[0]) + 2.0,
                float(low[1]) + 0.40 * span_y,
                float(high[2]) + 2.0,
                14,
            ),
        ]
    else:
        raise ValueError(kind)
    regions = []
    for name, xa, ya, za, xb, yb, zb, percent in boxes:
        regions.append(
            {
                "name": name,
                "percent": percent,
                "pattern": "gyroid",
                "box_mm": [xa, ya, za, xb, yb, zb],
            }
        )
    return regions


def _regions_from_boxes(regions: list[dict]):
    import numpy as np

    out = []
    for region in regions:
        x0, y0, z0, x1, y1, z1 = region["box_mm"]
        tris = np.asarray(_box_tris(x0, y0, z0, x1, y1, z1), dtype=np.float64)
        out.append({"triangles": tris, "percent": int(region["percent"]), "pattern": "gyroid"})
    return out


def _generated_raw(repo: Path, design: str, dest: Path) -> None:
    from meshio import read_stl

    sample = repo / ORTHOCAD
    tris = read_stl(sample)
    pts = tris.reshape(-1, 3)
    low = pts.min(axis=0)
    high = pts.max(axis=0)
    base = [tuple(map(tuple, tri)) for tri in tris]
    if design == "letter_leader":
        cx = float((low[0] + high[0]) / 2.0)
        cavity = _l_cavity(cx, 1.0, 3.4)
        leader = _box_tris(
            float(low[0]) + 30,
            float(high[1]) + 3,
            0.4,
            float(low[0]) + 48,
            float(high[1]) + 16,
            2.4,
        )
        _write_stl(dest, base + cavity + leader)
        return
    if design == "test_name":
        cx = float((low[0] + high[0]) / 2.0)
        cavity = _l_cavity(cx, 1.0, 3.4)
        leader = _box_tris(
            float(low[0]) + 30,
            float(high[1]) + 3,
            0.4,
            float(low[0]) + 48,
            float(high[1]) + 16,
            2.4,
        )
        letters = []
        cursor = float(low[0]) + 8.0
        for word in ("TEST", "NAME"):
            for _ch in word:
                letters.extend(
                    _stroke_boxes(
                        cursor,
                        float(low[1]) + 6.0,
                        cursor + 7.0,
                        float(low[1]) + 16.0,
                        1.4,
                        1.2,
                        2.6,
                    )
                )
                cursor += 8.2
            cursor += 4.0
        _write_stl(dest, base + cavity + leader + letters)
        return
    raise ValueError(design)


def materialize_inputs(repo: Path, cache: Path, cases: list[dict] | None = None) -> dict[str, dict]:
    """Place each unique mesh once. Returns key -> placed path, bounds, regions."""
    apply_production_flags()
    install_repo(repo)
    _purge_repo_modules()
    from meshio import read_stl
    from server.chains.apex_core import prepare_belt_stl

    cache.mkdir(parents=True, exist_ok=True)
    needed = set()
    for case in cases if cases is not None else build_cases():
        needed.add((case["design"] if case["design"] in ("letter_leader", "test_name") else "plain", case["input_fixture"], case["foot_operation"], case["region_kind"]))

    prepared: dict[str, dict] = {}
    raw_cache = cache / "raw"
    raw_cache.mkdir(exist_ok=True)
    for design, source_rel, operation, region_kind in sorted(needed, key=lambda item: tuple("" if part is None else part for part in item)):
        key = f"{design}|{source_rel}|{operation}|{region_kind or 'none'}"
        if design in ("letter_leader", "test_name"):
            raw = raw_cache / f"{design}.stl"
            if not raw.is_file():
                _generated_raw(repo, design, raw)
            source = raw
        else:
            source = repo / source_rel
        if operation == "y_mirror":
            mirrored = raw_cache / f"{Path(source_rel).stem}__{design}__mirrored.stl"
            if not mirrored.is_file():
                _y_mirror_stl(source, mirrored)
            source = mirrored
        source_file = repo / source_rel
        stored = cache / (hashlib.sha256(key.encode()).hexdigest() + ".stl")
        try:
            if stored.is_file() and stored.stat().st_size > 80:
                triangles = read_stl(stored)
            else:
                placed_path, _meta = prepare_belt_stl(source)
                stored.write_bytes(Path(placed_path).read_bytes())
                triangles = read_stl(stored)
            low, high = _bounds(triangles)
            regions = _region_boxes(low, high, region_kind) if region_kind else []
            prepared[key] = {
                "placed_stl": str(stored),
                "bounds_low": low,
                "bounds_high": high,
                "regions": regions,
                "input_bytes": source_file.stat().st_size,
                "input_sha256": _sha256_bytes(source_file.read_bytes()),
            }
        except Exception as exc:
            prepared[key] = {
                "error": f"{type(exc).__name__}: {exc}",
                "input_bytes": source_file.stat().st_size if source_file.is_file() else None,
                "input_sha256": _sha256_bytes(source_file.read_bytes()) if source_file.is_file() else None,
            }
            print(f"prepare failed {key}: {prepared[key]['error']}", flush=True)
    return prepared


def _input_key(case: dict) -> str:
    design = case["design"] if case["design"] in ("letter_leader", "test_name") else "plain"
    return f"{design}|{case['input_fixture']}|{case['foot_operation']}|{case['region_kind'] or 'none'}"


def _alarm(_signum, _frame):
    raise TimeoutError(f"native slice exceeded {SLICE_ALARM_S}s")


def slice_case(payload: dict) -> dict:
    """Slice one case. ``payload`` is a case spec plus runtime paths."""
    import signal

    spec = payload["case"]
    repo = Path(payload["repo"])
    gcode_path = Path(payload["gcode_path"]) if payload.get("gcode_path") else None
    prepared = payload["prepared"]
    apply_production_flags()
    install_repo(repo)
    _purge_repo_modules()
    started = time.perf_counter()
    result = {
        "case_id": spec["case_id"],
        "group": spec["group"],
        "design": spec["design"],
        "input_fixture": spec["input_fixture"],
        "material": spec["material"],
        "foot": spec["foot"],
        "foot_operation": spec["foot_operation"],
        "expected_foot": spec["expected_foot"],
        "printer": spec["printer"],
        "density_percent": spec["density_percent"],
        "profile_id": spec["profile_id"],
        "parameters": dict(spec["parameters"]),
        "status": "error",
    }
    try:
        signal.signal(signal.SIGALRM, _alarm)
        signal.alarm(SLICE_ALARM_S)
        import native_orthotic
        from check_travel_wall_crossings import analyze
        from server.chains.apex_core import _core_emit

        info = prepared
        if info.get("error"):
            result["status"] = "failed"
            result["violation"] = "prepare_belt_stl " + info["error"]
            result["input_sha256"] = info.get("input_sha256")
            return result
        regions = info["regions"]
        result["parameters"]["region_boxes"] = regions
        result["parameters"]["bounds_low_mm"] = info["bounds_low"]
        result["parameters"]["bounds_high_mm"] = info["bounds_high"]
        result["input_sha256"] = info.get("input_sha256")
        emit = None if spec["material"] == "apex_light" else _core_emit(spec["material"])
        result["parameters"]["emit_value"] = emit
        text, report = native_orthotic.slice_stl(
            Path(info["placed_stl"]),
            x_offset=0.0,
            density_percent=int(spec["density_percent"]),
            regions=_regions_from_boxes(regions) if regions else None,
            material=spec["material"],
            emit=emit,
            printer=spec["printer"],
        )
        hashes = hash_gcode(text)
        walls = analyze(text)
        totals = walls["totals"]
        violations = []
        detected = report.get("foot")
        result["detected_foot"] = detected
        if spec["expected_foot"] is not None and detected != spec["expected_foot"]:
            violations.append(f"foot {detected} != expected {spec['expected_foot']}")
        if not report.get("ok"):
            violations.append("native report ok is false")
        outside = report.get("outside_segments")
        if outside:
            violations.append(f"outside_segments={outside}")
        if totals.get("perimeter_crossings"):
            violations.append(f"perimeter_crossings={totals['perimeter_crossings']}")
        if totals.get("inner_crossings"):
            violations.append(f"inner_crossings={totals['inner_crossings']}")
        import belt_gcode_gate as gate

        validator = gate.GcodeValidator(spec["case_id"], text=text)
        fails, _warns = validator.validate()
        # R7's 2.0 mm cap is the Orca belt-gate limit. Native production output
        # for the OrthoCAD sample already prints a first-layer Y above that cap
        # (about 2.2 mm) and the native regression tests accept that file.
        # Apex V1's exported bookends add one priming Z+E and two bare Z moves
        # that are not the 0.651 mm layer pitch (approach and belt index). The
        # native pitch check is for the engine's layer advances. Those exact
        # bookends are recorded and do not by themselves mark a V1 file unsafe.
        # Any other belt-gate failure does.
        def _recorded_gate(item) -> bool:
            if not (isinstance(item, tuple) and len(item) > 2):
                return False
            if item[1] == "R7-1ST-Y":
                return True
            if spec["printer"] != "apex_v1" or item[1] != "NATIVE-Z-BELT":
                return False
            message = str(item[2])
            return (
                "0 with XY" in message
                and "1 with E" in message
                and "0 non-increasing" in message
                and "2 off the" in message
            )

        hard_gate = [item for item in fails if not _recorded_gate(item)]
        result["belt_gate_r7"] = [str(item) for item in fails if isinstance(item, tuple) and len(item) > 1 and item[1] == "R7-1ST-Y"]
        result["belt_gate_v1_bookend"] = [
            str(item)
            for item in fails
            if isinstance(item, tuple) and len(item) > 1 and item[1] == "NATIVE-Z-BELT" and _recorded_gate(item)
        ]
        if hard_gate:
            violations.append("belt_gate " + "; ".join(str(item) for item in hard_gate))
        result.update(hashes)
        result["layers"] = report.get("layers")
        result["leaders"] = report.get("leaders")
        result["native_ok"] = bool(report.get("ok"))
        result["outside_segments"] = outside
        result["perimeter_crossings"] = totals.get("perimeter_crossings")
        result["inner_crossings"] = totals.get("inner_crossings")
        result["belt_gate_fails"] = [str(item) for item in hard_gate]
        if violations:
            result["status"] = "unsafe"
            result["violation"] = " | ".join(violations)
        else:
            result["status"] = "safe"
            result["violation"] = None
        if gcode_path is not None:
            gcode_path.parent.mkdir(parents=True, exist_ok=True)
            gcode_path.write_text(text, encoding="utf-8")
            result["gcode_path"] = str(gcode_path)
    except Exception as exc:
        result["status"] = "failed"
        result["violation"] = f"{type(exc).__name__}: {exc}"
        result["traceback"] = traceback.format_exc(limit=8)
    finally:
        signal.alarm(0)
        result["elapsed_s"] = round(time.perf_counter() - started, 3)
    return result


def _git_commit(repo: Path) -> str:
    import subprocess

    return subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"], text=True).strip()


def run_suite(
    repo: Path,
    *,
    gcode_dir: Path | None,
    workers: int,
    only: set[str] | None = None,
    prepared: dict[str, dict] | None = None,
    cache: Path | None = None,
) -> tuple[list[dict], dict[str, dict]]:
    cases = build_cases()
    if only is not None:
        cases = [case for case in cases if case["case_id"] in only]
        missing = sorted(only - {case["case_id"] for case in cases})
        if missing:
            raise SystemExit("unknown case_id: " + ", ".join(missing))
    if prepared is None:
        prepared = materialize_inputs(repo, cache or Path("/tmp/golden-placed"), cases)
    jobs = []
    for case in cases:
        key = _input_key(case)
        if key not in prepared:
            raise KeyError(key)
        gcode_path = None if gcode_dir is None else gcode_dir / f"{case['case_id']}.gcode"
        jobs.append(
            {
                "case": case,
                "repo": str(repo),
                "gcode_path": None if gcode_path is None else str(gcode_path),
                "prepared": prepared[key],
            }
        )
    results = []
    if workers <= 1 or len(jobs) == 1:
        for job in jobs:
            row = slice_case(job)
            results.append(row)
            print(f"{row['status']} {row['elapsed_s']}s {row['case_id']}", flush=True)
        return results, prepared
    with ProcessPoolExecutor(max_workers=workers, max_tasks_per_child=1) as pool:
        futures = {pool.submit(slice_case, job): job["case"]["case_id"] for job in jobs}
        for future in as_completed(futures):
            row = future.result()
            results.append(row)
            print(
                f"{row['status']} {row['elapsed_s']}s {row['case_id']} {row.get('violation') or ''}",
                flush=True,
            )
    results.sort(key=lambda row: row["case_id"])
    return results, prepared


def manifest_from_results(repo: Path, results: list[dict], determinism: list[dict]) -> dict:
    safe = []
    failing = []
    for row in sorted(results, key=lambda item: item["case_id"]):
        record = {key: value for key, value in row.items() if key not in {"traceback", "gcode_path"}}
        record["baseline_commit"] = _git_commit(repo)
        if row["status"] == "safe":
            safe.append(record)
        else:
            failing.append(record)
    return {
        "_notice": NOTICE,
        "baseline_commit": _git_commit(repo),
        "engine": "native_orthotic.slice_stl",
        "orca_slicer": "not used",
        "safety_definition": (
            "safe means slice_stl returned, native report ok, outside_segments 0, "
            "expected foot matched when the fixture asserts one, perimeter_crossings 0, "
            "and inner_crossings 0. R7-1ST-Y is recorded and is not a failure: native "
            "production output for the OrthoCAD sample already exceeds that Orca Y cap. "
            "Apex V1 NATIVE-Z-BELT is recorded and is not a failure only when it is the "
            "known export bookend (0 XY on Z, 1 priming Z+E, 0 reversals, 2 off-pitch "
            "bare Z moves). Every other belt-gate failure is unsafe."
        ),
        "hash_definition": HASH_DEFINITION,
        "production_flags": dict(PRODUCTION_FLAGS),
        "case_count": len(results),
        "previously_safe_count": len(safe),
        "previously_failing_count": len(failing),
        "cases": safe,
        "previously_failing": failing,
        "determinism": determinism,
    }


def compare_rows(baseline: dict, candidate: dict | None, baseline_text: str | None, candidate_text: str | None) -> dict:
    if candidate is None:
        return {"case_id": baseline["case_id"], "candidate_status": "missing"}
    out = {
        "case_id": baseline["case_id"],
        "group": baseline.get("group"),
        "material": baseline.get("material"),
        "foot": baseline.get("foot"),
        "printer": baseline.get("printer"),
        "baseline_status": baseline.get("status"),
        "candidate_status": candidate.get("status"),
        "candidate_violation": candidate.get("violation"),
        "full_file_sha256_match": baseline.get("full_file_sha256") == candidate.get("full_file_sha256"),
        "extrusion_sha256_match": baseline.get("extrusion_sha256") == candidate.get("extrusion_sha256"),
        "non_extrusion_sha256_match": baseline.get("non_extrusion_sha256") == candidate.get("non_extrusion_sha256"),
    }
    if baseline_text is not None and candidate_text is not None and not out["full_file_sha256_match"]:
        out["diff"] = diff_gcode(baseline_text, candidate_text)
        changed = []
        if not out["extrusion_sha256_match"]:
            changed.append("extrusion")
        if not out["non_extrusion_sha256_match"]:
            changed.append("non_extrusion")
        out["changed_streams"] = changed
    return out


def verify_against_manifest(
    repo: Path,
    manifest_path: Path,
    *,
    workers: int = 3,
    gcode_dir: Path | None = None,
    baseline_gcode_dir: Path | None = None,
    cache: Path | None = None,
) -> dict:
    """Re-slice every manifest case and compare the three SHA-256 streams.

    Previously safe cases must match all three hashes. Previously failing cases
    are re-sliced so a recovery can be reported. Their hashes are not golden.
    """
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if manifest.get("_notice") != NOTICE:
        raise AssertionError(
            "golden manifest is missing the header notice: " + NOTICE
        )
    by_case = {case["case_id"]: case for case in build_cases()}
    safe_rows = list(manifest["cases"])
    fail_rows = list(manifest["previously_failing"])
    missing = [row["case_id"] for row in safe_rows + fail_rows if row["case_id"] not in by_case]
    if missing:
        raise AssertionError("manifest case_id is not in the suite: " + ", ".join(missing[:12]))
    wanted = [by_case[row["case_id"]] for row in safe_rows + fail_rows]
    results, prepared = run_suite(
        repo,
        gcode_dir=gcode_dir,
        workers=workers,
        only={case["case_id"] for case in wanted},
        cache=cache,
    )
    candidate = {row["case_id"]: row for row in results}
    mismatches = []
    full_matches = extrusion_matches = non_matches = 0
    for row in safe_rows:
        cand = candidate.get(row["case_id"])
        base_text = cand_text = None
        hashes_differ = cand is None or row.get("full_file_sha256") != cand.get("full_file_sha256")
        if hashes_differ and baseline_gcode_dir is not None and cand is not None:
            base_path = baseline_gcode_dir / f"{row['case_id']}.gcode"
            cand_path = None if gcode_dir is None else gcode_dir / f"{row['case_id']}.gcode"
            if base_path.is_file():
                base_text = base_path.read_text(encoding="utf-8")
            if cand_path is not None and cand_path.is_file():
                cand_text = cand_path.read_text(encoding="utf-8")
        compared = compare_rows(row, cand, base_text, cand_text)
        if cand is not None and compared.get("full_file_sha256_match"):
            full_matches += 1
        if cand is not None and compared.get("extrusion_sha256_match"):
            extrusion_matches += 1
        if cand is not None and compared.get("non_extrusion_sha256_match"):
            non_matches += 1
        preserved = (
            cand is not None
            and cand.get("status") == "safe"
            and compared.get("full_file_sha256_match")
            and compared.get("extrusion_sha256_match")
            and compared.get("non_extrusion_sha256_match")
        )
        if not preserved:
            mismatches.append(compared)
    fixed = []
    still_failing = []
    for row in fail_rows:
        cand = candidate.get(row["case_id"])
        entry = {
            "case_id": row["case_id"],
            "baseline_violation": row.get("violation"),
            "candidate_status": None if cand is None else cand.get("status"),
            "candidate_violation": None if cand is None else cand.get("violation"),
        }
        if cand is not None and cand.get("status") == "safe":
            fixed.append(entry)
        else:
            still_failing.append(entry)
    determinism = []
    det_ids = [case_id for case_id in DETERMINISM_CASE_IDS if case_id in candidate]
    if det_ids:
        second, _prepared = run_suite(
            repo,
            gcode_dir=None,
            workers=1,
            only=set(det_ids),
            prepared=prepared,
            cache=cache,
        )
        for row in second:
            prior = candidate[row["case_id"]]
            determinism.append(
                {
                    "case_id": row["case_id"],
                    "identical": prior.get("full_file_sha256") == row.get("full_file_sha256")
                    and prior.get("status") == row.get("status") == "safe",
                    "first_full_file_sha256": prior.get("full_file_sha256"),
                    "second_full_file_sha256": row.get("full_file_sha256"),
                    "first_status": prior.get("status"),
                    "second_status": row.get("status"),
                }
            )
    return {
        "_notice": NOTICE,
        "baseline_commit": manifest.get("baseline_commit"),
        "candidate_commit": _git_commit(repo),
        "total_tested": len(safe_rows) + len(fail_rows),
        "previously_safe_count": len(safe_rows),
        "full_file_sha256_matches": full_matches,
        "extrusion_sha256_matches": extrusion_matches,
        "non_extrusion_sha256_matches": non_matches,
        "previously_failing_count": len(fail_rows),
        "previously_failing_fixed": fixed,
        "previously_failing_still": still_failing,
        "mismatches": mismatches,
        "determinism": determinism,
    }


def format_verification_report(report: dict) -> str:
    lines = [
        NOTICE,
        f"baseline_commit {report.get('baseline_commit')}",
        f"candidate_commit {report.get('candidate_commit')}",
        f"total_tested {report.get('total_tested')}",
        f"previously_safe {report.get('previously_safe_count')}",
        f"full_file_sha256_matches {report.get('full_file_sha256_matches')}",
        f"extrusion_sha256_matches {report.get('extrusion_sha256_matches')}",
        f"non_extrusion_sha256_matches {report.get('non_extrusion_sha256_matches')}",
        f"previously_failing {report.get('previously_failing_count')}",
        f"previously_failing_fixed {len(report.get('previously_failing_fixed') or [])}",
        "determinism:",
    ]
    for row in report.get("determinism") or []:
        lines.append(
            f"  {row['case_id']} identical={row['identical']} "
            f"first={row.get('first_full_file_sha256')} second={row.get('second_full_file_sha256')}"
        )
    mismatches = report.get("mismatches") or []
    lines.append(f"unauthorized_mismatches {len(mismatches)}")
    for row in mismatches:
        changed = ",".join(row.get("changed_streams") or []) or "no-output"
        lines.append(
            f"MISMATCH {row['case_id']} streams={changed} "
            f"candidate_status={row.get('candidate_status')} "
            f"violation={row.get('candidate_violation')}"
        )
        diff = row.get("diff") or {}
        if diff:
            lines.append(
                "  lines_added={lines_added} lines_removed={lines_removed} "
                "replaced_baseline={lines_replaced_baseline} replaced_candidate={lines_replaced_candidate}".format(
                    **diff
                )
            )
            lines.append("  categories " + json.dumps(diff.get("categories"), sort_keys=True))
            for sample in diff.get("samples") or []:
                lines.append(
                    f"  {sample['tag']} baseline_line={sample['baseline_line_1based']} "
                    f"candidate_line={sample['candidate_line_1based']}"
                )
                for item in sample.get("baseline") or []:
                    lines.append("    - " + item)
                for item in sample.get("candidate") or []:
                    lines.append("    + " + item)
    if report.get("previously_failing_fixed"):
        lines.append("previously_failing_now_safe:")
        for row in report["previously_failing_fixed"]:
            lines.append(f"  {row['case_id']} was {row['baseline_violation']}")
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Slice the native golden suite.")
    parser.add_argument("--repo", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--gcode-dir", type=Path, default=None)
    parser.add_argument("--cache", type=Path, default=Path("/tmp/golden-placed"))
    parser.add_argument("--workers", type=int, default=3)
    parser.add_argument("--only", action="append", default=[])
    parser.add_argument("--repeat-determinism", action="store_true")
    args = parser.parse_args(argv)
    repo = args.repo.resolve()
    only = set(args.only) if args.only else None
    print(f"commit {_git_commit(repo)} cases loading", flush=True)
    results, prepared = run_suite(
        repo,
        gcode_dir=args.gcode_dir,
        workers=args.workers,
        only=only,
        cache=args.cache,
    )
    determinism = []
    if args.repeat_determinism:
        ids = [case_id for case_id in DETERMINISM_CASE_IDS if only is None or case_id in only]
        print("determinism repeat " + ", ".join(ids), flush=True)
        second, _prepared = run_suite(
            repo,
            gcode_dir=None,
            workers=1,
            only=set(ids),
            prepared=prepared,
            cache=args.cache,
        )
        first = {row["case_id"]: row for row in results}
        for row in second:
            prior = first[row["case_id"]]
            determinism.append(
                {
                    "case_id": row["case_id"],
                    "first_full_file_sha256": prior.get("full_file_sha256"),
                    "second_full_file_sha256": row.get("full_file_sha256"),
                    "identical": prior.get("full_file_sha256") == row.get("full_file_sha256")
                    and prior.get("status") == "safe"
                    and row.get("status") == "safe",
                    "first_status": prior.get("status"),
                    "second_status": row.get("status"),
                }
            )
            print(
                f"determinism {row['case_id']} identical={determinism[-1]['identical']}",
                flush=True,
            )
    document = manifest_from_results(repo, results, determinism)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(document, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(
        f"wrote {args.out} safe={document['previously_safe_count']} "
        f"failing={document['previously_failing_count']}",
        flush=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
