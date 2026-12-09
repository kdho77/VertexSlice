"""skin_bond per body. Synthetic meshes only. No patient geometry.

The insole keeps BOND_MIN_MM (0.15). A leader or neck is checked for support,
walls, and a join, and a closed gyroid loop in the leader is not a bond failure.
"""

from __future__ import annotations

import hashlib
import importlib.util
import math
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np
from shapely.geometry import Point

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "validation"))
sys.path.insert(0, str(REPO / "experiments" / "native_slicer_handoff" / "engine"))
sys.path.insert(0, str(REPO / "tests"))

import test_apexcore_native as helpers  # noqa: E402
import native_orthotic  # noqa: E402
from meshio import read_stl  # noqa: E402

BASE = "372ceee0dffd5346af9242071f040ec2053939fd"
SAMPLE = REPO / "validation" / "test_models" / "orthocad_sample_top_insole.stl"
# Same pad the ApexCore regional tests use. Symmetric in raw Y, so a mirror
# of the shell does not need a mirrored pad.
PAD_BOX = (110.0, -50.0, 2.4, 140.0, 50.0, 6.8)
FLAG_NAMES = (
    "VERTEXSLICE_WALL_SIMPLIFY",
    "VERTEXSLICE_RETRACT_OPTIMIZE",
    "VERTEXSLICE_MOTION_OPTIMIZE",
)


def _box(x0, y0, z0, x1, y1, z1, *, split=False) -> np.ndarray:
    corners = [
        (x0, y0, z0),
        (x1, y0, z0),
        (x1, y1, z0),
        (x0, y1, z0),
        (x0, y0, z1),
        (x1, y0, z1),
        (x1, y1, z1),
        (x0, y1, z1),
    ]
    quads = [(0, 1, 2, 3), (4, 7, 6, 5), (0, 4, 5, 1), (1, 5, 6, 2), (2, 6, 7, 3), (3, 7, 4, 0)]
    tris = []
    for a, b, c, d in quads:
        tris.append((corners[a], corners[b], corners[c]))
        tris.append((corners[a], corners[c], corners[d]))
    if split:
        # One extra triangle on the same face, so this shell is strictly larger
        # than a 12-triangle box when the two are sorted by triangle count.
        first, second, third = tris[0]
        mid = tuple((first[i] + second[i] + third[i]) / 3.0 for i in range(3))
        tris[0] = (first, second, mid)
        tris.append((second, third, mid))
        tris.append((third, first, mid))
    return np.asarray(tris, dtype=np.float64)


def _check(report, name):
    for item in report.get("checks", []):
        if item.get("check") == name:
            return item
    return None


def _overlap(report) -> float | None:
    item = _check(report, "skin_bond")
    if item is None or "min_overlap_mm=" not in item.get("detail", ""):
        return None
    return float(item["detail"].split("min_overlap_mm=")[1].split()[0])


def _first_extrusion(text: str) -> str:
    """The first positive-E move. Y may have been set on an earlier travel."""
    y = None
    for raw in text.splitlines():
        head = raw.split(";", 1)[0].strip()
        if not head.startswith("G1"):
            continue
        line_y = None
        line_e = None
        for word in head.split():
            if len(word) < 2:
                continue
            if word[0] == "Y":
                line_y = word
            elif word[0] == "E":
                line_e = word
        if line_y is not None:
            y = line_y
        if line_e is not None and line_e != "E" and line_e[1] != "-" and float(line_e[1:]) > 0:
            return head
    return ""


def _first_y0090(text: str) -> str:
    """First move onto the belt pin. Travel or extrusion, unchanged either way."""
    for raw in text.splitlines():
        head = raw.split(";", 1)[0].strip()
        if "Y0.090" in head.split():
            return head
    return ""


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _engine_at(commit: str):
    """Load native_orthotic.py from `commit`. It must sit in the engine dir so REPO resolves."""
    source = subprocess.check_output(
        ["git", "show", f"{commit}:experiments/native_slicer_handoff/engine/native_orthotic.py"]
    )
    path = (
        REPO
        / "experiments"
        / "native_slicer_handoff"
        / "engine"
        / f"_native_orthotic_{commit[:8]}.py"
    )
    path.write_bytes(source)
    try:
        spec = importlib.util.spec_from_file_location(f"native_orthotic_{commit[:8]}", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    finally:
        path.unlink(missing_ok=True)
    return module


class LeaderBondTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        work = Path(tempfile.mkdtemp())
        src = work / "foot.stl"
        helpers._write_stl(src, helpers._curved_forefoot_tris())
        from server.chains.apex_core import prepare_belt_stl

        placed, _meta = prepare_belt_stl(src)
        cls.foot = np.asarray(read_stl(placed), dtype=np.float64)
        # Bar overlaps the toe and sticks out in +X. One layer's only infill
        # is a closed gyroid loop in that bar.
        cls.bar = _box(155, 0, 0, 168, 20, 10)
        cls.base = _engine_at(BASE)

    def _foot_bar(self):
        return np.concatenate([self.foot, self.bar])

    def test_threshold_is_unchanged(self):
        self.assertEqual(native_orthotic.BOND_MIN_MM, 0.15)
        self.assertEqual(self.base.BOND_MIN_MM, 0.15)

    def test_floating_leader_loop_refused_at_base_passes_at_head(self):
        tris = self._foot_bar()
        with self.assertRaises(self.base.NativeValidationError) as caught:
            self.base.build_gcode(tris, density_percent=32)
        failed = [item["check"] for item in caught.exception.report["checks"] if not item["ok"]]
        self.assertEqual(failed, ["skin_bond"])
        base_overlap = _overlap(caught.exception.report)
        self.assertIsNotNone(base_overlap)
        self.assertLess(base_overlap, 0.15)

        text, report = native_orthotic.build_gcode(tris, density_percent=32)
        self.assertTrue(report["ok"])
        self.assertGreaterEqual(_overlap(report), 0.15)
        for name in ("leader_continuity", "leader_printability", "leader_connection"):
            item = _check(report, name)
            self.assertIsNotNone(item, name)
            self.assertTrue(item["ok"], item)
        first = _first_extrusion(text)
        self.assertIn("Y0.090", first)
        self.assertIn("F600", first)

        def _keep(*_args, **_kwargs):
            return {"checks": [], "ok": True, "layers": 0, "foot": "RIGHT", "leaders": 0}

        saved = self.base._validate
        self.base._validate = _keep
        try:
            base_text, _base_report = self.base.build_gcode(tris, density_percent=32)
        finally:
            self.base._validate = saved
        if text != base_text:
            head_lines = text.splitlines()
            base_lines = base_text.splitlines()
            count = min(len(head_lines), len(base_lines))
            for index in range(count):
                if head_lines[index] != base_lines[index]:
                    self.fail(
                        f"toolpath differs at line {index + 1}\n"
                        f" head: {head_lines[index]}\n"
                        f" base: {base_lines[index]}"
                    )
            self.fail(f"toolpath line count {len(head_lines)} vs {len(base_lines)}")

    def test_insole_miss_still_refused(self):
        """The same foot and bar, with an insole chain pulled off its wall, and a
        sliced insole box whose gyroid misses. Both stay under 0.15 mm.
        """
        tris = self._foot_bar()
        sections = native_orthotic.sections_of(tris, 0.0)
        bodies = native_orthotic._body_layers(tris, sections, 0.0)
        self.assertIsNotNone(bodies)
        pulled = None
        for index, section in enumerate(sections):
            if index < native_orthotic.BOTTOM_SHELL_LAYERS:
                continue
            plan = native_orthotic._plan_layer(section, bottom_shell=False, density_percent=32)
            gap = native_orthotic._insole_bond_gap(plan, bodies[index])
            if gap is None or not plan["infill"]:
                continue
            wall_w = plan["wall_w"]
            gyroid_w = plan["gyroid_w"] or wall_w
            before = (wall_w + gyroid_w) / 2.0 - gap
            if before < 0.15:
                continue
            # Step every insole chain toward the insole interior. Leader chains
            # stay put, so a leader loop cannot hide or cause this miss.
            insole = bodies[index]["insole"]
            anchor = insole.representative_point()
            grown = native_orthotic._grown_body(bodies[index])
            stepped = []
            for chain in plan["infill"]:
                if native_orthotic._path_is_leader_only(chain, grown["insole"], grown["leader"]):
                    stepped.append(chain)
                    continue
                moved = []
                for x, y in chain:
                    dx, dy = anchor.x - x, anchor.y - y
                    norm = math.hypot(dx, dy) or 1.0
                    nx, ny = x + 1.5 * dx / norm, y + 1.5 * dy / norm
                    if insole.covers(Point(nx, ny)):
                        moved.append((nx, ny))
                    else:
                        moved.append((x, y))
                stepped.append(moved)
            edited = dict(plan)
            edited["infill"] = stepped
            edited["sparse"] = True
            after_gap = native_orthotic._insole_bond_gap(edited, bodies[index])
            if after_gap is None:
                continue
            after = (wall_w + gyroid_w) / 2.0 - after_gap
            if after < 0.15:
                pulled = (round(section["c"], 3), round(before, 3), round(after, 3))
                break
        self.assertIsNotNone(pulled, "no insole layer moved from a good bond to under 0.15")
        _layer, before, after = pulled
        self.assertGreaterEqual(before, 0.15)
        self.assertLess(after, 0.15)

        # Sliced mesh: the insole box is the larger shell. Its closed gyroid
        # loop misses the wall. The leader overlaps it and still passes the
        # leader rules, so the refusal is the insole bond.
        insole = _box(100, 0, 2, 114, 12, 12, split=True)
        leader = _box(112, 0, 2, 128, 12, 12)
        with self.assertRaises(native_orthotic.NativeValidationError) as caught:
            native_orthotic.build_gcode(np.concatenate([insole, leader]), density_percent=32)
        report = caught.exception.report
        bond = _check(report, "skin_bond")
        self.assertFalse(bond["ok"])
        self.assertLess(_overlap(report), 0.15)
        for name in ("leader_continuity", "leader_printability", "leader_connection"):
            self.assertTrue(_check(report, name)["ok"], _check(report, name))

    def test_disconnected_leader_refused(self):
        leader = _box(200, 0, 0, 214, 20, 10)
        tris = np.concatenate([self.foot, leader])
        with self.assertRaises(native_orthotic.NativeValidationError) as caught:
            native_orthotic.build_gcode(tris, density_percent=32)
        failed = [item["check"] for item in caught.exception.report["checks"] if not item["ok"]]
        self.assertIn("leader_connection", failed)
        self.assertFalse(_check(caught.exception.report, "leader_connection")["ok"])
        self.assertIn("join_layers=0", _check(caught.exception.report, "leader_connection")["detail"])

    def test_empty_leader_layer_refused(self):
        # Two bars with a belt gap between them. The foot keeps the scan going,
        # so the missing leader planes are an empty span, and the upper bar
        # does not overlap the bar below it.
        lower = _box(150, 0, 0, 166, 8, 6)
        upper = _box(150, 20, 0, 166, 32, 6)
        tris = np.concatenate([self.foot, lower, upper])
        with self.assertRaises(native_orthotic.NativeValidationError) as caught:
            native_orthotic.build_gcode(tris, density_percent=32)
        report = caught.exception.report
        continuity = _check(report, "leader_continuity")
        printability = _check(report, "leader_printability")
        self.assertFalse(continuity["ok"], continuity)
        self.assertFalse(printability["ok"], printability)
        self.assertIn("empty_layers=", printability["detail"])
        empty = int(printability["detail"].split("empty_layers=")[1].split()[0])
        self.assertGreater(empty, 0)
        self.assertIn("unsupported_layers=", continuity["detail"])
        unsupported = int(continuity["detail"].split("unsupported_layers=")[1].split()[0])
        self.assertGreater(unsupported, 0)


class ByteIdenticalTest(unittest.TestCase):
    """Designs that pass at 372ceee0 stay byte-identical with the three flags on."""

    def test_hash_table(self):
        from server.chains.apex_core import _native_regions, prepare_belt_stl
        from server.threemf_modifiers import prepare_belt_3mf

        base = _engine_at(BASE)
        saved = {}
        for name in FLAG_NAMES:
            saved[name] = os.environ.get(name)
            os.environ[name] = "1"
        rows = []
        try:
            with tempfile.TemporaryDirectory() as td:
                work = Path(td)
                jobs = _hash_jobs(work, prepare_belt_stl, prepare_belt_3mf, _native_regions)
                for label, path, kwargs in jobs:
                    try:
                        base_text, _base_report = base.slice_stl(path, **kwargs)
                    except base.NativeValidationError as exc:
                        self.fail(f"{label} refused at base: {exc}")
                    text, report = native_orthotic.slice_stl(path, **kwargs)
                    self.assertTrue(report["ok"], label)
                    base_sha = _sha(base_text)
                    head_sha = _sha(text)
                    base_first = _first_extrusion(base_text)
                    head_first = _first_extrusion(text)
                    base_pin = _first_y0090(base_text)
                    head_pin = _first_y0090(text)
                    rows.append((label, base_sha, head_first, head_pin))
                    self.assertEqual(head_sha, base_sha, label)
                    self.assertEqual(head_first, base_first, label)
                    self.assertIn("F600", head_first, label)
                    self.assertEqual(head_pin, base_pin, label)
                    self.assertIn("Y0.090", head_pin, label)
        finally:
            for name, value in saved.items():
                if value is None:
                    os.environ.pop(name, None)
                else:
                    os.environ[name] = value
        print("HASH base 372ceee0 vs head, flags wall+retract+motion", flush=True)
        for label, digest, first, pin in rows:
            print(f"{label} identical {digest} first={first} pin={pin}", flush=True)


def _hash_jobs(work: Path, prepare_belt_stl, prepare_belt_3mf, native_regions):
    left_stl, _left_meta = prepare_belt_stl(SAMPLE)
    right_raw = work / "right.stl"
    helpers._y_mirror_stl(SAMPLE, right_raw)
    right_stl, _right_meta = prepare_belt_stl(right_raw)
    shell = [tuple(map(tuple, tri)) for tri in read_stl(SAMPLE)]
    mirrored = helpers._mirror_y(shell)
    left_3mf = work / "left.3mf"
    right_3mf = work / "right.3mf"
    helpers._write_soft_pad_3mf(left_3mf, shell, PAD_BOX, density="14%")
    helpers._write_soft_pad_3mf(right_3mf, mirrored, PAD_BOX, density="14%")
    left_prep, left_meta = prepare_belt_3mf(left_3mf, dest_dir=work / "l3", x_center_mm=140, print_direction="toe_first")
    right_prep, right_meta = prepare_belt_3mf(
        right_3mf, dest_dir=work / "r3", x_center_mm=140, print_direction="toe_first"
    )
    del left_prep, right_prep
    jobs = []
    for foot, stl in (("L", left_stl), ("R", right_stl)):
        for material in ("apex_core", "apex_light"):
            for percent in (26, 32, 38):
                jobs.append(
                    (
                        f"stl {foot} {material} {percent}",
                        stl,
                        {"density_percent": percent, "material": material},
                    )
                )
    for foot, meta in (("L", left_meta), ("R", right_meta)):
        mesh = meta.get("placed_main_stl")
        for material in ("apex_core", "apex_light"):
            for percent in (26, 32, 38):
                regions = native_regions(meta, percent, fixed_gyroid=(material == "apex_light"))
                jobs.append(
                    (
                        f"3mf {foot} {material} {percent}",
                        mesh,
                        {"density_percent": percent, "material": material, "regions": regions},
                    )
                )
    return jobs


if __name__ == "__main__":
    unittest.main()
