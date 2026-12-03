"""t3038 travel rework on an ApexCore G-code file.

``VS_APEX_CORE_REWORK=t3038`` selects it. Any other value, including an
unset variable, does nothing and the caller does not read the G-code.

The stored Orca file ``ApexCore_Single_Insole_Gyroid_Test.gcode`` runs the
five passes that produced ``ApexCore_Single_Insole_Retract1p5_t3038.gcode``:
interior travel (the two authorized gap beads plus the STL inset router),
continuous walls, comb, the heel route on travels comb could not place
inside, and the 1.5 mm travel retract.

Any other file keeps that travel order without the two gyroid bead edits.
Continuous walls still runs with ``require_closed_wall_loops=False``.
A layer whose walls are one closed outer and one closed inner uses
``comb_travel`` unchanged. A layer with several enclosed faces (split inner
walls, a hole, a leader, a letter) is the union of those faces: holes are
the enclosed voids, and comb walks the innermost face that contains both
ends. A travel between faces of one outer uses the straight line when that
line stays in the section, otherwise the STL inset router, otherwise the
heel route. Separate islands that do not share a section keep the Orca
travel. The 1.5 mm retract still runs.
"""

from __future__ import annotations

import hashlib
import os
import sys
from pathlib import Path

from shapely.geometry import LineString, Point, Polygon
from shapely.ops import polygonize, unary_union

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
    "The gyroid STL inset router was not applied. That pass seats two gap "
    "beads at fixed line numbers of ApexCore_Single_Insole_Gyroid_Test.gcode. "
    "This file has one closed section per layer, so comb and the heel route "
    "use that section directly."
)
# A face this close to the single-loop polygon is the same section.
_FACE_MATCH_MM2 = 0.05
_HOST_MM = 0.45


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


def _faces(segments) -> list:
    """Enclosed faces of a layer's wall segments. Open chains contribute none."""
    lines = []
    for start, end in segments:
        if (start[0] - end[0]) ** 2 + (start[1] - end[1]) ** 2 < 1e-12:
            continue
        lines.append(LineString([start, end]))
    if not lines:
        return []
    faces = []
    for face in polygonize(unary_union(lines)):
        poly = face if face.is_valid else face.buffer(0)
        parts = list(poly.geoms) if poly.geom_type == "MultiPolygon" else [poly]
        for part in parts:
            if part.geom_type == "Polygon" and part.area >= 0.5:
                faces.append(part)
    return faces


def _shell(face: Polygon) -> Polygon:
    shell = Polygon(face.exterior.coords)
    return shell if shell.is_valid else shell.buffer(0)


def _material_outers(faces: list) -> list:
    """Outer-wall faces that are plastic. A void inside a loop is dropped.

    An island sitting in that void is kept: it lies inside an even number of
    the other faces' shells. Two loops side by side are both kept.
    """
    kept = []
    for face in faces:
        point = face.representative_point()
        shells = 0
        for other in faces:
            if other is face:
                continue
            if _shell(other).covers(point):
                shells += 1
        if shells % 2 == 0:
            kept.append(face)
    return kept


def _innermost(faces: list) -> list:
    """Inner-wall faces that contain no other inner face.

    Two side-by-side infill regions are both kept. Concentric walls keep the
    inner fill and drop the ring between the walls.
    """
    kept = []
    for face in faces:
        shell = _shell(face)
        contains_other = False
        for other in faces:
            if other is face or other.area >= face.area:
                continue
            if shell.covers(other.representative_point()):
                contains_other = True
                break
        if not contains_other:
            kept.append(face)
    return kept


def _same_section(face, other) -> bool:
    if face is None or other is None:
        return face is None and other is None
    left = face if face.is_valid else face.buffer(0)
    right = other if other.is_valid else other.buffer(0)
    if left.geom_type != "Polygon" or right.geom_type != "Polygon":
        return False
    return left.symmetric_difference(right).area < _FACE_MATCH_MM2


def _layer_mode(layer, comb):
    """``simple`` uses comb_travel's own polygon. ``multi`` uses every face."""
    try:
        outer_faces = _faces(layer["outer"])
        inner_faces = _faces(layer["inner"])
    except Exception:
        # No face we can trust. Leave this layer's travels on the Orca path.
        return ("multi", None, [], [])
    as_outer = comb._as_polygon(layer["outer"])
    as_inner = comb._as_polygon(layer["inner"])
    one_outer = outer_faces[0] if len(outer_faces) == 1 else None
    one_inner = inner_faces[0] if len(inner_faces) == 1 else None
    if _same_section(one_outer, as_outer) and _same_section(one_inner, as_inner):
        return ("simple", comb._layer_geom(layer), [], [])
    outers = _material_outers(outer_faces)
    inners = _innermost(inner_faces)
    return ("multi", None, outers, inners)


def _near(point, poly: Polygon, tol: float = _HOST_MM) -> bool:
    place = Point(point)
    return poly.covers(place) or poly.distance(place) <= tol


def _common_polygon(start, end, polygons: list):
    """The smallest polygon that contains both ends, or None."""
    if not polygons:
        return None
    start_ids = {id(poly) for poly in polygons if _near(start, poly)}
    common = [poly for poly in polygons if id(poly) in start_ids and _near(end, poly)]
    if not common:
        return None
    common.sort(key=lambda poly: poly.area)
    return common[0]


def _path_inside(points, section: Polygon) -> bool:
    if section is None or len(points) < 2:
        return False
    line = LineString([(float(point[0]), float(point[1])) for point in points])
    if line.length < 1e-9:
        return True
    # 0.08 mm covers a point that lands on the wall centerline.
    return section.buffer(0.08).covers(line)


def _inner_ok(points, inners: list, start, end) -> bool:
    """A path may leave an inner face it starts or ends in. No other face."""
    if len(points) < 2 or not inners:
        return True
    line = LineString([(float(point[0]), float(point[1])) for point in points])
    owned = {id(poly) for poly in inners if _near(start, poly, 0.6) or _near(end, poly, 0.6)}
    for poly in inners:
        if id(poly) in owned:
            continue
        if line.crosses(poly.boundary) or line.intersection(poly).length > 0.3:
            return False
    return True


def _emit_travel(comb, replace: dict, chain, path) -> bool:
    emitted = comb._emit(path, chain["feed"], chain["pts"][-1])
    if not emitted:
        return False
    replace[chain["lines"][0]] = emitted
    for extra in chain["lines"][1:]:
        replace[extra] = []
    return True


def _inset_route(router, start, end):
    try:
        return router.route((float(start[0]), float(start[1])), (float(end[0]), float(end[1])))
    except Exception:
        return None


def _rewrite_travels(text: str, comb) -> tuple[str, dict]:
    """Comb, then the section router, then the heel route.

    A layer comb_travel already describes (one outer face and one inner face)
    calls that code. Any other layer uses the same ``plan_travel`` and
    ``heel_route`` on the face that actually contains the travel.
    """
    from inset import InsetRouter

    lines = text.splitlines()
    layers, chains = comb.load(lines)
    modes = {}
    multi_layers = 0
    loop_layers = 0
    for layer in layers:
        mode = _layer_mode(layer, comb)
        modes[layer["index"]] = mode
        if mode[0] == "multi":
            multi_layers += 1
            if len(mode[2]) > 1 or len(mode[3]) > 1:
                loop_layers += 1
    replace = {}
    pending_heel = []
    comb_layers: set[int] = set()
    heel_layers: set[int] = set()
    interior_layers: set[int] = set()
    comb_rerouted = 0
    comb_unrouted = 0
    heel_routed = 0
    heel_missed = 0
    interior_routed = 0
    kept = 0
    routers = {}

    def _finish_multi(chain, host, inners) -> str:
        """Route a travel that the innermost comb did not take.

        Returns ``kept``, ``interior``, ``heel``, or ``miss``.
        """
        nonlocal interior_routed, heel_routed, heel_missed
        start, end = chain["pts"][0], chain["pts"][-1]
        if _path_inside(chain["pts"], host) and _inner_ok(chain["pts"], inners, start, end):
            return "kept"
        straight = [start, end]
        if _path_inside(straight, host) and _inner_ok(straight, inners, start, end):
            if _emit_travel(comb, replace, chain, straight):
                interior_routed += 1
                interior_layers.add(chain["layer"])
                return "interior"
        if chain["layer"] not in routers:
            routers[chain["layer"]] = {}
        key = id(host)
        router = routers[chain["layer"]].get(key)
        if router is None:
            router = InsetRouter(host, 1.0)
            routers[chain["layer"]][key] = router
        path = _inset_route(router, start, end)
        if path and _path_inside(path, host) and _inner_ok(path, inners, start, end):
            if _emit_travel(comb, replace, chain, path):
                interior_routed += 1
                interior_layers.add(chain["layer"])
                return "interior"
        path = comb.heel_route(start, end, host)
        if path and _path_inside(path, host) and _inner_ok(path, inners, start, end):
            if _emit_travel(comb, replace, chain, path):
                heel_routed += 1
                heel_layers.add(chain["layer"])
                return "heel"
        heel_missed += 1
        return "miss"

    for chain in chains:
        index = chain["layer"]
        mode = modes.get(index)
        if mode is None:
            comb_unrouted += 1
            continue
        start, end = chain["pts"][0], chain["pts"][-1]
        if mode[0] == "simple":
            geom = mode[1]
            original = comb.score_path(chain["pts"], geom, chain["start_wall"], chain["end_wall"])
            if geom.perimeter is None:
                pending_heel.append(chain)
                comb_unrouted += 1
                continue
            if comb._score_ok(original) and comb._acceptable(
                chain["pts"], geom, chain["start_wall"], chain["end_wall"]
            ):
                kept += 1
                comb_layers.add(index)
                continue
            path, _kind = comb.plan_travel(start, end, geom, chain["start_wall"], chain["end_wall"])
            if path is None:
                pending_heel.append(chain)
                comb_unrouted += 1
                continue
            if _emit_travel(comb, replace, chain, path):
                comb_rerouted += 1
                comb_layers.add(index)
            else:
                pending_heel.append(chain)
                comb_unrouted += 1
            continue
        _kind, _geom, outers, inners = mode
        host = _common_polygon(start, end, outers)
        if host is None:
            # Another island, or a point outside every wall. Orca's travel stays.
            comb_unrouted += 1
            continue
        host_inners = [
            poly
            for poly in inners
            if host.covers(poly.representative_point()) or host.distance(poly.representative_point()) <= _HOST_MM
        ]
        inner = _common_polygon(start, end, host_inners)
        if inner is not None:
            geom = comb._LayerGeom(host, inner)
            original = comb.score_path(chain["pts"], geom, chain["start_wall"], chain["end_wall"])
            if comb._score_ok(original) and comb._acceptable(
                chain["pts"], geom, chain["start_wall"], chain["end_wall"]
            ):
                kept += 1
                comb_layers.add(index)
                continue
            path, _kind = comb.plan_travel(start, end, geom, chain["start_wall"], chain["end_wall"])
            if (
                path is not None
                and _path_inside(path, host)
                and _inner_ok(path, host_inners, start, end)
                and _emit_travel(comb, replace, chain, path)
            ):
                comb_rerouted += 1
                comb_layers.add(index)
                continue
        outcome = _finish_multi(chain, host, host_inners)
        if outcome == "kept":
            kept += 1
        elif outcome == "miss":
            comb_unrouted += 1

    for chain in pending_heel:
        mode = modes.get(chain["layer"])
        geom = mode[1] if mode is not None else None
        outer = None if geom is None else geom.outer
        path = comb.heel_route(chain["pts"][0], chain["pts"][-1], outer)
        if path is None or not _emit_travel(comb, replace, chain, path):
            heel_missed += 1
            continue
        heel_routed += 1
        heel_layers.add(chain["layer"])

    out = []
    for lineno, raw in enumerate(lines):
        if lineno in replace:
            out.extend(replace[lineno])
        else:
            out.append(raw)
    new_text = "\n".join(out) + ("\n" if text.endswith("\n") else "")
    return new_text, {
        "multi_layers": multi_layers,
        "loop_layers": loop_layers,
        "comb_layers": len(comb_layers),
        "heel_layers": len(heel_layers),
        "interior_layers": len(interior_layers),
        "comb_rerouted": comb_rerouted,
        "comb_unrouted": comb_unrouted,
        "comb_kept": kept,
        "heel_routed": heel_routed,
        "heel_missed": heel_missed,
        "interior_routed": interior_routed,
    }


def _apply_general(text: str, comb, walls, retract) -> tuple[str, dict]:
    census = wall_loop_census(text)
    # Split Orca wall chains stay as extruded. The longest inner loop is the
    # cavity, and every wall loop is an obstacle. That is the existing
    # require_closed_wall_loops=False path.
    rewritten, wall_report = walls.rewrite_text(text, require_closed_wall_loops=False)
    rewritten, travel_report = _rewrite_travels(rewritten, comb)
    rewritten, retracts = _retract(rewritten, retract)
    interior_note = None if travel_report["loop_layers"] else INTERIOR_NOT_APPLIED
    return rewritten, {
        "path": "patient",
        "interior_routed": travel_report["interior_routed"],
        "walls_rerouted": wall_report.get("rerouted"),
        "walls_unrouted": len(wall_report.get("unrouted") or []),
        "comb_rerouted": travel_report["comb_rerouted"],
        "comb_unrouted": travel_report["comb_unrouted"],
        "heel_routed": travel_report["heel_routed"],
        "heel_missed": travel_report["heel_missed"],
        "retracts_added": retracts,
        "stopped": None,
        "interior_note": interior_note,
        "wall_loops": census,
        "multi_layers": travel_report["multi_layers"],
        "loop_layers": travel_report["loop_layers"],
        "comb_layers": travel_report["comb_layers"],
        "heel_layers": travel_report["heel_layers"],
        "interior_layers": travel_report["interior_layers"],
        "comb_kept": travel_report["comb_kept"],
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
