#!/usr/bin/env python3
"""Prove the frozen STL surface-protection validator.

Builds the mandatory controls from ApexCore_Single_Insole.stl when asked,
then checks those controls, split-invariance, the three rejected insole
files, and the live-Orca wall benchmark. Does not import the slicer engine,
does not route travel, and does not modify the production gate.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
sys.path.insert(0, str(HERE))

import surface_protection as sp  # noqa: E402

STL_SHA = "8eabb8d5e04835d4ee9ee291d4d4c88ada71ab92ea1e8be7fe9c6dd875318649"
FAILED_SHA = "59885df7853a3995e254f243434e7d2b012e1a86b6773693e53b0651e23bd508"
V2_SHA = "a94dd66740b0020c8ca450323f7d58165e6b1ceeb3070fa7742e94652cca94c5"
ORCA_SHA = "89ff023a5e32168e359faa9b0531088baa804393c2380713709423f2eb0021b6"
CONTAINED_SHA = "6be4b24f032d9fb264656cd3e288625e0ffb528bc08335e958194f881cfd563a"
CONTAINED_COMMIT = "58fba2447d96b7b8d0530bda45700d191c3e5b03"
GATE_SHA = "a7e0a5e9c3763b14ec26ff5da4289f313dd7654f8f835763586f44379e1bc995"
V3_SHA = "3425054763c89875b60770da70ac0e2c704153c1aa58c7520adf7e8aee562afa"
WIDTH = 0.99

CONTROLS = HERE / "controls"
EXPECT = {
    "N1_concave_crossing": "FAIL",
    "N2_collinear_wall": "FAIL",
    "N3_parallel_0_05": "FAIL",
    "N4_split_crossing": "FAIL",
    "N5_disconnected_gap": "FAIL",
    "P1_endpoint_access": "PASS",
    "P2_interior_straight": "PASS",
    "P3_around_concavity": "PASS",
    "N6_tangent_contact": "FAIL",
    "N7_endpoint_near_crossing": "FAIL",
}


def _fmt(point) -> str:
    return f"X{point[0]:.5f} Y{point[1]:.5f}"


def _header(name: str, plane: str, level: float, note: str) -> list[str]:
    return [
        f";CONTROL {name}",
        f";PLANE {plane}",
        f";LEVEL {level:.8f}",
        f";WALL_SPACING_MM {WIDTH:.2f}",
        f"; {note}",
        "M83",
    ]


def _write(path: Path, lines: list[str]) -> None:
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _deep_points(section: sp.Section, minimum: float) -> np.ndarray:
    mins = section.edge_a.min(axis=0)
    maxs = section.edge_a.max(axis=0)
    xs = np.linspace(mins[0], maxs[0], 36)
    ys = np.linspace(mins[1], maxs[1], 24)
    gx, gy = np.meshgrid(xs, ys)
    pts = np.column_stack([gx.ravel(), gy.ravel()])
    inside = section.inside_many(pts)
    if not np.any(inside):
        return np.zeros((0, 2))
    dist = np.full(len(pts), -1.0)
    dist[inside] = section.distance_many(pts[inside])
    return pts[dist >= minimum]


def _inward(loop: np.ndarray, index: int, distance: float) -> np.ndarray:
    prev = loop[index - 1]
    cur = loop[index]
    nxt = loop[(index + 1) % len(loop)]
    d1 = cur - prev
    d2 = nxt - cur
    n1 = np.array([-d1[1], d1[0]], dtype=np.float64)
    n2 = np.array([-d2[1], d2[0]], dtype=np.float64)
    n1 /= max(np.linalg.norm(n1), 1e-12)
    n2 /= max(np.linalg.norm(n2), 1e-12)
    normal = n1 + n2
    if np.linalg.norm(normal) < 1e-6:
        normal = n1
    normal /= np.linalg.norm(normal)
    return cur + normal * distance


def _edge_normal(loop: np.ndarray, index: int) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    p0 = loop[index]
    p1 = loop[(index + 1) % len(loop)]
    edge = p1 - p0
    normal = np.array([-edge[1], edge[0]], dtype=np.float64)
    normal /= max(np.linalg.norm(normal), 1e-12)
    return p0, p1, normal


def build_controls(mesh: sp.Mesh) -> None:
    CONTROLS.mkdir(exist_ok=True)
    level = mesh.plane_k(96.930)
    starts, ends = mesh.slice_belt(96.930)
    section = sp.Section(sp.chain_loops(starts, ends))
    offset = sp.OFFSET_FACTOR * WIDTH
    section.ensure_clearance(offset)
    loop = max(section.loops, key=lambda item: abs(sp.polygon_area(item)))
    count = len(loop)

    crossing = None
    for step in (20, 35, 50, 80):
        for index in range(0, count, 2):
            a = _inward(loop, index, 0.35)
            b = _inward(loop, (index + step) % count, 0.35)
            if section.signed_clearance(a) < 0.05 or section.signed_clearance(b) < 0.05:
                continue
            facts = sp.classify_segment(a, b, section, False, False)
            if facts["outside"] > 0.4 and facts["label"] == "prohibited":
                crossing = (a, b, facts["outside"])
                break
        if crossing:
            break
    if crossing is None:
        raise SystemExit("could not build N1 from the STL slice")

    longest = 0
    long_index = 0
    for index in range(count):
        length = float(np.linalg.norm(loop[(index + 1) % count] - loop[index]))
        if length > longest:
            longest = length
            long_index = index
    wall_a, wall_b = loop[long_index], loop[(long_index + 1) % count]
    parallel = None
    for index in range(count):
        p0, p1, normal = _edge_normal(loop, index)
        if np.linalg.norm(p1 - p0) < 1.0:
            continue
        for sign in (1.0, -1.0):
            a = p0 + sign * normal * 0.05
            b = p1 + sign * normal * 0.05
            if section.signed_clearance(a) < 0.02 or section.signed_clearance(b) < 0.02:
                continue
            facts = sp.classify_segment(a, b, section, False, False)
            if facts["label"] == "prohibited" and facts["outside"] < 0.02 and facts["near"][0.05] > 0.5:
                parallel = (a, b)
                break
        if parallel:
            break
    if parallel is None:
        raise SystemExit("could not build N3 from the STL slice")

    deep = _deep_points(section, offset + 0.15)
    if len(deep) < 3:
        raise SystemExit("slice has no interior deep enough for the positive controls")
    straight = None
    for i in range(0, min(len(deep), 25)):
        for j in range(i + 1, min(len(deep), 25)):
            facts = sp.classify_segment(deep[i], deep[j], section, False, False)
            if facts["label"] == "interior" and facts["length"] > 2.0:
                straight = (deep[i], deep[j])
                break
        if straight:
            break
    if straight is None:
        raise SystemExit("could not build an interior segment")

    around = _around_concavity(mesh)
    if around is None:
        raise SystemExit("could not build an interior path around a concavity")

    access = None
    for index in range(0, count, 4):
        start = _inward(loop, index, 0.40)
        land = _inward(loop, index, offset + 0.35)
        if section.signed_clearance(start) < 0.2:
            continue
        if section.signed_clearance(land) < offset:
            continue
        facts = sp.classify_segment(start, land, section, True, False)
        if facts["label"] != "prohibited" and facts["access"] > 0.2:
            access = (start, land)
            break
    if access is None:
        raise SystemExit("could not build localized endpoint access")
    trunk = None
    for point in deep[:40]:
        facts = sp.classify_segment(access[1], point, section, False, False)
        if facts["label"] == "interior" and facts["length"] > 1.0:
            trunk = point
            break
    if trunk is None:
        raise SystemExit("endpoint access does not reach an interior trunk")

    tangent = None
    for index in range(0, count, 5):
        start = _inward(loop, index, 0.60)
        end = loop[index]
        if section.signed_clearance(start) < 0.2:
            continue
        facts = sp.classify_segment(start, end, section, False, False)
        if facts["label"] == "prohibited" and facts["outside"] <= sp.CONTACT_MM:
            tangent = (start, end)
            break
    if tangent is None:
        raise SystemExit("could not build a tangent contact")

    end_cross = None
    for index in range(0, count, 3):
        _p0, _p1, normal = _edge_normal(loop, index)
        mid = 0.5 * (_p0 + _p1)
        start = mid + normal * 1.2
        end = mid - normal * 0.04
        if section.signed_clearance(start) < 0.4:
            start = mid - normal * 1.2
            end = mid + normal * 0.04
        facts = sp.classify_segment(start, end, section, False, False)
        if facts["label"] == "prohibited" and 0.0 < facts["outside"] < 0.15:
            end_cross = (start, end)
            break
    if end_cross is None:
        raise SystemExit("could not build an endpoint-near crossing")

    gap = _disconnected(mesh)
    if gap is None:
        raise SystemExit("could not build N5 from a disconnected STL slice")

    cuts = _uneven_cuts(250)
    n4 = []
    for t0, t1 in zip(cuts, cuts[1:]):
        n4.append(crossing[0] + t1 * (crossing[1] - crossing[0]) if t0 == 0 else None)
    # points at each cut
    n4_pts = [crossing[0] + t * (crossing[1] - crossing[0]) for t in cuts]

    files = {
        "N1_concave_crossing": _header("N1_concave_crossing", "belt-k", level, "MUST FAIL. Both ends inside, chord leaves the slice.")
        + [f"G1 {_fmt(crossing[0])} F12000", f"G1 {_fmt(crossing[1])} F12000"],
        "N2_collinear_wall": _header("N2_collinear_wall", "belt-k", level, "MUST FAIL. Travel on an outer-wall edge.")
        + [f"G1 {_fmt(wall_a)} F12000", f"G1 {_fmt(wall_b)} F12000"],
        "N3_parallel_0_05": _header("N3_parallel_0_05", "belt-k", level, "MUST FAIL. Parallel to an outer wall at 0.05 mm.")
        + [f"G1 {_fmt(parallel[0])} F12000", f"G1 {_fmt(parallel[1])} F12000"],
        "N4_split_crossing": _header("N4_split_crossing", "belt-k", level, "MUST FAIL. The N1 crossing split into 250 uneven moves.")
        + [f"G1 {_fmt(n4_pts[0])} F12000"]
        + [f"G1 {_fmt(point)} F12000" for point in n4_pts[1:]],
        "N5_disconnected_gap": _header("N5_disconnected_gap", "horizontal", gap[0], "MUST FAIL. Crosses the gap between two real slice components.")
        + [f"G1 {_fmt(gap[1])} F12000", f"G1 {_fmt(gap[2])} F12000"],
        "P1_endpoint_access": _header("P1_endpoint_access", "belt-k", level, "MUST PASS. Localized departure from an extrusion endpoint, then the interior.")
        + [
            f"G1 {_fmt(access[0] - (access[1] - access[0]) * 0.05)} F12000",
            f"G1 {_fmt(access[0])} E0.20000 F600",
            f"G1 {_fmt(access[1])} F12000",
        ] + ([f"G1 {_fmt(trunk)} F12000"] if trunk is not None else []),
        "P2_interior_straight": _header("P2_interior_straight", "belt-k", level, "MUST PASS. Straight travel inside the 1.5-spacing region.")
        + [f"G1 {_fmt(straight[0])} F12000", f"G1 {_fmt(straight[1])} F12000"],
        "P3_around_concavity": _header(
            "P3_around_concavity", "horizontal", around[0],
            "MUST PASS. Path around a concavity of a horizontal STL slice, inside the permitted region.",
        ) + [f"G1 {_fmt(around[1])} F12000", f"G1 {_fmt(around[2])} F12000", f"G1 {_fmt(around[3])} F12000"],
        "N6_tangent_contact": _header("N6_tangent_contact", "belt-k", level, "MUST FAIL. Touches the boundary without a proper crossing.")
        + [f"G1 {_fmt(tangent[0])} F12000", f"G1 {_fmt(tangent[1])} F12000"],
        "N7_endpoint_near_crossing": _header("N7_endpoint_near_crossing", "belt-k", level, "MUST FAIL. Crossing is in the last fraction of a millimetre.")
        + [f"G1 {_fmt(end_cross[0])} F12000", f"G1 {_fmt(end_cross[1])} F12000"],
    }
    for name, lines in files.items():
        _write(CONTROLS / f"{name}.gcode", lines)
    print(f"wrote {len(files)} controls at belt K {level:.6f}")


def _uneven_cuts(pieces: int) -> list[float]:
    weights = []
    for i in range(pieces):
        weights.append(0.2 if i % 17 else (8.0 if i % 5 == 0 else 1.0))
    total = sum(weights)
    cuts = [0.0]
    acc = 0.0
    for weight in weights:
        acc += weight / total
        cuts.append(min(1.0, acc))
    cuts[-1] = 1.0
    return cuts


def _around_concavity(mesh: sp.Mesh):
    """A real horizontal slice whose 1.5-spacing region is still concave."""
    for height in (8.0, 10.0, 2.0, 20.0):
        starts, ends = mesh.slice_horizontal(height)
        if starts is None:
            continue
        section = sp.Section(sp.chain_loops(starts, ends))
        if section.empty:
            continue
        section.ensure_clearance(sp.OFFSET_FACTOR * WIDTH)
        if section.max_clearance < sp.OFFSET_FACTOR * WIDTH + 0.3:
            continue
        deep = _deep_points(section, section.required + 0.1)
        limit = min(len(deep), 16)
        for i in range(limit):
            for j in range(i + 1, limit):
                direct = sp.classify_segment(deep[i], deep[j], section, False, False)
                if direct["label"] != "prohibited":
                    continue
                for k in range(limit):
                    if k in (i, j):
                        continue
                    left = sp.classify_segment(deep[i], deep[k], section, False, False)
                    right = sp.classify_segment(deep[k], deep[j], section, False, False)
                    if left["label"] == "interior" and right["label"] == "interior":
                        return height, deep[i], deep[k], deep[j]
    return None


def _disconnected(mesh: sp.Mesh):
    for height in (5.0, 18.0, 4.0, 6.0, 12.0, 3.0):
        starts, ends = mesh.slice_horizontal(height)
        if starts is None:
            continue
        section = sp.Section(sp.chain_loops(starts, ends))
        if len(section.loops) < 2:
            continue
        section.ensure_clearance(1.0)
        interiors = []
        for loop in section.loops:
            if abs(sp.polygon_area(loop)) < 2.0:
                continue
            candidate = loop.mean(axis=0)
            if section.inside_one(candidate) and section.signed_clearance(candidate) > 0.3:
                interiors.append(candidate)
                continue
            for vertex_index in range(0, len(loop), max(1, len(loop) // 8)):
                point = _inward(loop, vertex_index, 0.6)
                if section.inside_one(point) and section.signed_clearance(point) > 0.2:
                    interiors.append(point)
                    break
        if len(interiors) >= 2:
            facts = sp.classify_segment(interiors[0], interiors[1], section, False, False)
            if facts["outside"] > 0.2:
                return height, interiors[0], interiors[1]
    return None


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise SystemExit(message)


def main() -> None:
    if "--build-controls" in sys.argv:
        mesh = sp.Mesh.load(Path("/tmp/vs-refs/ApexCore_Single_Insole.stl"))
        _require(_sha(Path("/tmp/vs-refs/ApexCore_Single_Insole.stl")) == STL_SHA, "STL hash")
        build_controls(mesh)
        return

    square = sp.self_test_square()
    _require(square["ok"], f"synthetic self-test failed: {square}")

    gate = REPO / "validation" / "belt_gcode_gate.py"
    v3 = REPO / "experiments/native_slicer_handoff/references/approved_ramp_v3.gcode"
    _require(_sha(gate) == GATE_SHA, "gate sha256 changed")
    _require(_sha(v3) == V3_SHA, "V3 sha256 changed")

    stl = Path("/tmp/vs-refs/ApexCore_Single_Insole.stl")
    failed = Path("/tmp/vs-refs/ApexCore_Single_Insole_Gyroid_Test.gcode")
    _require(stl.is_file() and _sha(stl) == STL_SHA, "FAIL FILE-HASH STL")
    _require(failed.is_file() and _sha(failed) == FAILED_SHA, "FAIL FILE-HASH failed print")
    v2 = HERE / "fixtures" / "ApexCore_Single_Insole_InteriorTravel_V2.gcode"
    orca = HERE / "fixtures" / "live_orca_model_belt270_apexcore.gcode"
    _require(_sha(v2) == V2_SHA, "FAIL FILE-HASH V2")
    _require(_sha(orca) == ORCA_SHA, "FAIL FILE-HASH live Orca")
    contained = Path("/tmp/vs-refs/insole_travel_contained.gcode")
    if not contained.is_file() or _sha(contained) != CONTAINED_SHA:
        contained.write_bytes(subprocess.check_output([
            "git", "show", f"{CONTAINED_COMMIT}:experiments/native_slicer_handoff/phase1/insole_travel_contained.gcode",
        ], cwd=REPO))
    _require(_sha(contained) == CONTAINED_SHA, "FAIL FILE-HASH contained candidate")

    mesh = sp.Mesh.load(stl)
    control_rows = []
    outsides = {}
    for name, want in EXPECT.items():
        path = CONTROLS / f"{name}.gcode"
        _require(path.is_file(), f"missing control {name}")
        row = sp.grade_control_file(path, mesh)
        row["expected"] = want
        control_rows.append(row)
        outsides[name] = row["outside_mm"]
        print(f"{name} {row['status']} want {want} prohibited {row['prohibited_mm']:.3f} outside {row['outside_mm']:.3f}")
        _require(row["status"] == want, f"{name} is {row['status']}, required {want}")
    n1_row = next(row for row in control_rows if row["name"] == "N1_concave_crossing")
    n4_row = next(row for row in control_rows if row["name"] == "N4_split_crossing")
    _require(abs(n1_row["prohibited_mm"] - n4_row["prohibited_mm"]) < 0.05, "N4 split changed the prohibited length")

    # Split invariance on this insole's own slice, uneven cuts, pass and fail.
    starts, ends = mesh.slice_belt(96.930)
    section = sp.Section(sp.chain_loops(starts, ends))
    section.ensure_clearance(sp.OFFSET_FACTOR * WIDTH)
    p2 = sp.grade_control_file(CONTROLS / "P2_interior_straight.gcode", mesh)
    n1 = sp.grade_control_file(CONTROLS / "N1_concave_crossing.gcode", mesh)
    _require(p2["moves"] and n1["moves"], "missing STL split subjects")

    def endpoints(path: Path):
        pts = []
        for line in path.read_text().splitlines():
            if line.startswith("G1") or line.startswith("G0"):
                words = dict(sp._AXIS.findall(line.split(";", 1)[0]))
                if "X" in words and "Y" in words:
                    pts.append(np.array([float(words["X"]), float(words["Y"])]))
        return pts

    def split_ok(a, b, kind: str) -> bool:
        whole = sp.classify_segment(a, b, section, False, False)
        cuts = _uneven_cuts(180)
        prohibited = 0.0
        labels = []
        for t0, t1 in zip(cuts, cuts[1:]):
            piece = sp.classify_segment(a + t0 * (b - a), a + t1 * (b - a), section, False, False)
            prohibited += piece["prohibited"]
            labels.append(piece["label"])
        if kind == "pass":
            return whole["label"] != "prohibited" and all(label != "prohibited" for label in labels)
        return (
            whole["label"] == "prohibited"
            and abs(prohibited - whole["prohibited"]) < 0.05
            and any(label == "prohibited" for label in labels)
        )

    p2_pts = endpoints(CONTROLS / "P2_interior_straight.gcode")
    n1_pts = endpoints(CONTROLS / "N1_concave_crossing.gcode")
    _require(split_ok(p2_pts[0], p2_pts[1], "pass"), "STL passing split changed the outcome")
    _require(split_ok(n1_pts[0], n1_pts[1], "fail"), "STL failing split changed the outcome")

    print("grading rejected files")
    rejected = []
    for label, path, digest in (
        ("failed-print", failed, FAILED_SHA),
        ("interior-travel-v2", v2, V2_SHA),
        ("contained-58fba244", contained, CONTAINED_SHA),
    ):
        report = sp.grade_machine_file(path, mesh, digest)
        _require(report["status"] == "FAIL", f"{label} was not FAIL")
        named = [row for row in report["violations"] if row["line"] == 58475] if label == "failed-print" else []
        if label == "failed-print":
            _require(named, "did not flag line 58475")
        rejected.append({
            "name": label,
            "sha256": report["sha256"],
            "status": report["status"],
            "wall_width_mm": report["wall_width_mm"],
            "offset_mm": report["offset_mm"],
            "frame": {k: v for k, v in report["frame"].items() if k != "failed_layers"},
            "failed_layer_count": len(report["frame"]["failed_layers"]),
            "metrics": report["metrics"],
            "violation_count": report["violation_count"],
            "named_hop": named,
            "violations": report["violations"],
        })
        print(label, report["status"], "violations", report["violation_count"],
              "prohibited", round(report["metrics"]["prohibited_mm"], 1))

    print("benchmark live orca")
    benchmark = sp.grade_wall_benchmark(orca, ORCA_SHA)
    _require(benchmark["status"] == "BENCHMARK", "live Orca benchmark failed closed for the wrong reason")

    freeze_path = HERE / "surface_protection_freeze.json"
    freeze_note = "not checked"
    if freeze_path.is_file():
        expected = json.loads(freeze_path.read_text(encoding="utf-8"))
        actual = {
            "surface_protection.py": _sha(HERE / "surface_protection.py"),
            "prove_surface_protection.py": _sha(HERE / "prove_surface_protection.py"),
        }
        for path in sorted(CONTROLS.glob("*.gcode")):
            actual[f"controls/{path.name}"] = _sha(path)
        for key, digest in expected["hashes"].items():
            _require(actual.get(key) == digest, f"FROZEN hash changed for {key}")
        freeze_note = "PASS"
    else:
        freeze_note = "ABSENT"

    phase1 = subprocess.run([sys.executable, str(HERE / "prove_phase1_grader.py")], cwd=REPO)
    _require(phase1.returncode == 0, "prove_phase1_grader.py failed")

    out = {
        "square_self_test": square,
        "controls": [{k: v for k, v in row.items() if k != "moves"} | {"moves": row["moves"]} for row in control_rows],
        "n1_n4_outside_mm": {"N1": outsides["N1_concave_crossing"], "N4": outsides["N4_split_crossing"]},
        "rejected": rejected,
        "live_orca_benchmark": benchmark,
        "gate_sha256": _sha(gate),
        "v3_sha256": _sha(v3),
        "freeze": freeze_note,
        "established_requires": "controls match, split-invariance holds, frame holds on the three files, and all three are FAIL",
    }
    # The three files are FAIL. Frame must also hold or the verdict is not established.
    frames_ok = all(row["frame"]["status"] == "PASS" for row in rejected)
    controls_ok = all(row["status"] == row["expected"] for row in control_rows)
    established = controls_ok and frames_ok and freeze_note in {"PASS", "ABSENT"} and square["ok"]
    out["verdict"] = "ESTABLISHED" if established and frames_ok else "NOT ESTABLISHED"
    if not frames_ok:
        out["verdict_reason"] = "INSOLE-FRAME did not hold on every rejected file"
    elif not controls_ok:
        out["verdict_reason"] = "a mandatory control did not match its required outcome"
    else:
        out["verdict_reason"] = "positives pass, required negatives fail, split-invariance holds, STL frame holds, and the three rejected files FAIL"
    dest = HERE / "surface_protection_report.json"
    dest.write_text(json.dumps(out, indent=2), encoding="utf-8")
    print(out["verdict"])
    print(out["verdict_reason"])


if __name__ == "__main__":
    main()
