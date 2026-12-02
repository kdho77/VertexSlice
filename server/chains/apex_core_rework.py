"""t3038 travel rework on an ApexCore G-code file.

``VS_APEX_CORE_REWORK=t3038`` selects it. Any other value, including an
unset variable, does nothing and the caller does not read the G-code.

The stored Orca file ``ApexCore_Single_Insole_Gyroid_Test.gcode`` runs the
five passes that produced ``ApexCore_Single_Insole_Retract1p5_t3038.gcode``:
interior travel (the two authorized gap beads plus the STL inset router),
continuous walls, comb, the heel route on travels comb could not place
inside, and the 1.5 mm travel retract.

Any other file skips the interior pass. That pass edits two fixed lines of
the gyroid file and refuses a layer whose section is not a single loop.
Continuous walls then runs with ``require_closed_wall_loops=False``, which
leaves split wall extrusions where Orca wrote them and treats every wall
loop as an obstacle. Comb and the heel route run only when every layer has
one outer loop and one inner loop. Both collapse a layer to its largest
loop, so a name stroke or a separate leader is left on the Orca path
instead of being given a new route.
"""

from __future__ import annotations

import hashlib
import os
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
ENGINE = REPO / "experiments" / "native_slicer_handoff" / "engine"
POSTPROCESS = REPO / "experiments" / "native_slicer_handoff" / "postprocess"
GYROID_STL = REPO / "experiments" / "native_slicer_handoff" / "phase1" / "ApexCore_Single_Insole.stl"

GYROID_INPUT_SHA256 = "59885df7853a3995e254f243434e7d2b012e1a86b6773693e53b0651e23bd508"
T3038_SHA256 = "701c1f16c01369ebbbf025e4b1a0cc520d2d8a1c76a87c6807ba0d409f24faaf"
REWORK_VALUE = "t3038"

# A wall component shorter than this is a speck, not a letter or a leader.
_MIN_LOOP_MM = 2.0
_JOIN_MM = 0.05

INTERIOR_NOT_APPLIED = (
    "rewrite_travels was not applied. It seats two gap beads at fixed line "
    "numbers of ApexCore_Single_Insole_Gyroid_Test.gcode and refuses a layer "
    "whose STL section is not exactly one closed loop."
)
COMB_HEEL_STOPPED = (
    "comb and heel route were not applied. comb_travel._as_polygon keeps only "
    "the largest loop on a layer, and heel_route walks that one outer edge. "
    "This file has a layer with more than one outer or inner wall loop "
    "(name letters or a separate leader). Those travels stay on the path "
    "continuous walls left. No replacement route was invented for them."
)


def rework_enabled() -> bool:
    return os.environ.get("VS_APEX_CORE_REWORK", "").strip() == REWORK_VALUE


def _load_engine():
    for folder in (ENGINE, POSTPROCESS):
        text = str(folder)
        if text not in sys.path:
            sys.path.insert(0, text)
    import add_travel_retract_1p5 as retract
    import comb_travel
    import continuous_walls

    return comb_travel, continuous_walls, retract


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _components(segments: list, tol: float = _JOIN_MM, min_length: float = _MIN_LOOP_MM) -> int:
    """Connected wall chains longer than ``min_length``. One closed loop is one."""
    count = len(segments)
    if count == 0:
        return 0
    parent = list(range(count))

    def find(index: int) -> int:
        while parent[index] != index:
            parent[index] = parent[parent[index]]
            index = parent[index]
        return index

    def union(left: int, right: int) -> None:
        root_left, root_right = find(left), find(right)
        if root_left != root_right:
            parent[root_right] = root_left

    buckets: dict[tuple[int, int], list[int]] = {}
    ends: list[tuple[tuple[float, float], tuple[float, float]]] = []
    for index, (start, end) in enumerate(segments):
        ends.append((start, end))
        for point in (start, end):
            buckets.setdefault((round(point[0] / tol), round(point[1] / tol)), []).append(index)
    tol2 = tol * tol
    for index, (start, end) in enumerate(ends):
        for point in (start, end):
            key = (round(point[0] / tol), round(point[1] / tol))
            for dx in (-1, 0, 1):
                for dy in (-1, 0, 1):
                    for other in buckets.get((key[0] + dx, key[1] + dy), ()):
                        if other <= index:
                            continue
                        other_start, other_end = ends[other]
                        near = False
                        for candidate in (other_start, other_end):
                            gap = (point[0] - candidate[0]) ** 2 + (point[1] - candidate[1]) ** 2
                            if gap <= tol2:
                                near = True
                                break
                        if near:
                            union(index, other)
    groups: dict[int, list[int]] = {}
    for index in range(count):
        groups.setdefault(find(index), []).append(index)
    kept = 0
    for indexes in groups.values():
        length = 0.0
        for index in indexes:
            start, end = segments[index]
            length += ((start[0] - end[0]) ** 2 + (start[1] - end[1]) ** 2) ** 0.5
        if length >= min_length:
            kept += 1
    return kept


def wall_loop_census(text: str) -> dict:
    """How many separate outer and inner wall chains each layer has."""
    comb, _walls, _retract = _load_engine()
    layers, _chains = comb.load(text.splitlines())
    max_outer = 0
    max_inner = 0
    multi = []
    for layer in layers:
        outer = _components(layer["outer"])
        inner = _components(layer["inner"])
        max_outer = max(max_outer, outer)
        max_inner = max(max_inner, inner)
        if outer > 1 or inner > 1:
            multi.append({"layer": layer["index"], "outer": outer, "inner": inner})
    return {
        "layers": len(layers),
        "max_outer": max_outer,
        "max_inner": max_inner,
        "multi_count": len(multi),
        "multi_layers": multi[:12],
    }


def _retract(text: str, retract) -> tuple[str, int]:
    lines_nl = text.splitlines(True)
    lines = [line.rstrip("\r\n") for line in lines_nl]
    runs, end_state = retract.find_travel_runs(lines)
    add, _already, _short, _unknown = retract.choose_runs_to_retract(lines, runs)
    output, _inserted = retract.build_output(lines_nl, add, end_state.relative_e)
    return output, len(add)


def _apply_gyroid(text: str, comb, walls, retract) -> tuple[str, dict]:
    from meshio import read_stl
    from rewrite_travels import rewrite_text as interior

    if not GYROID_STL.is_file():
        raise FileNotFoundError(GYROID_STL)
    rewritten, interior_report = interior(text, read_stl(GYROID_STL))
    rewritten, wall_report = walls.rewrite_text(rewritten)
    rewritten, comb_report = comb.rewrite_text(rewritten)
    rewritten, heel_report = comb.rewrite_listed(rewritten, comb_report.get("unrouted", []))
    rewritten, retracts = _retract(rewritten, retract)
    return rewritten, {
        "path": "gyroid_t3038",
        "interior_routed": interior_report.get("routed"),
        "walls_rerouted": wall_report.get("rerouted"),
        "walls_unrouted": len(wall_report.get("unrouted") or []),
        "comb_rerouted": comb_report.get("rerouted"),
        "comb_unrouted": comb_report.get("unrouted_count"),
        "heel_routed": heel_report.get("routed_count"),
        "heel_missed": len(heel_report.get("missed") or []),
        "retracts_added": retracts,
        "stopped": None,
        "interior_note": None,
    }


def _apply_general(text: str, comb, walls, retract) -> tuple[str, dict]:
    census = wall_loop_census(text)
    # Split Orca wall chains stay as extruded. The longest inner loop is the
    # cavity, and every wall loop is an obstacle. That is the existing
    # require_closed_wall_loops=False path. One loop matches the default.
    rewritten, wall_report = walls.rewrite_text(text, require_closed_wall_loops=False)
    stopped = None
    comb_report = None
    heel_report = None
    if census["max_outer"] > 1 or census["max_inner"] > 1:
        stopped = COMB_HEEL_STOPPED
    else:
        rewritten, comb_report = comb.rewrite_text(rewritten)
        rewritten, heel_report = comb.rewrite_listed(rewritten, comb_report.get("unrouted", []))
    rewritten, retracts = _retract(rewritten, retract)
    return rewritten, {
        "path": "patient",
        "interior_routed": 0,
        "walls_rerouted": wall_report.get("rerouted"),
        "walls_unrouted": len(wall_report.get("unrouted") or []),
        "comb_rerouted": None if comb_report is None else comb_report.get("rerouted"),
        "comb_unrouted": None if comb_report is None else comb_report.get("unrouted_count"),
        "heel_routed": None if heel_report is None else heel_report.get("routed_count"),
        "heel_missed": None if heel_report is None else len(heel_report.get("missed") or []),
        "retracts_added": retracts,
        "stopped": stopped,
        "interior_note": INTERIOR_NOT_APPLIED,
        "wall_loops": census,
    }


def apply_t3038(text: str) -> tuple[str, dict]:
    """Return rewritten G-code and a short count report.

    The gyroid source file is recognized by sha256 and takes the pass order
    that reproduces t3038. Every other file takes the patient path.
    """
    comb, walls, retract = _load_engine()
    digest = _sha(text)
    if digest == GYROID_INPUT_SHA256:
        rewritten, report = _apply_gyroid(text, comb, walls, retract)
    else:
        rewritten, report = _apply_general(text, comb, walls, retract)
    report["input_sha256"] = digest
    report["output_sha256"] = _sha(rewritten)
    return rewritten, report
