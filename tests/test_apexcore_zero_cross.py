"""ApexCore-family travels miss printed walls, and skip retracts that stay inside.

Flags default off. With them off, apex_core, apex_comfort, apex_forge,
apex_bounce, and apex_light G-code stays byte-identical to main at the PR #96
merge. With them on, only travel and retract lines of the ApexCore family
change. Extrusion coordinates, E, F, and order stay put. ApexLight keeps its
own flags and does not read these.

The island fixture is the public OrthoCAD sample plus two boxes that do not
touch the foot: a leader block at the toe, and a small belt-edge island. No
patient mesh. The slicer does not build the leader.
"""
from __future__ import annotations

import hashlib
import math
import os
import struct
import sys
import tempfile
import time
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "validation"))
sys.path.insert(0, str(REPO / "experiments" / "native_slicer_handoff" / "engine"))
sys.path.insert(0, str(REPO / "scripts" / "g2b_heelmod"))

SAMPLE = REPO / "validation" / "test_models" / "orthocad_sample_top_insole.stl"

# Same boxes as tests/test_apexlight_zero_cross.py. Coordinates are in the
# already-placed belt mesh. The leader sits past the toe with a gap. The
# name island sits past the foot, low in z, so it prints near the belt.
LEADER_BOX = (168.0, 182.0, 0.0, 2.4, 0.4, 6.0)
NAME_BOX = (190.0, 202.0, 70.0, 78.0, 0.2, 5.0)

CORE_MATERIALS = ("apex_core", "apex_comfort", "apex_forge", "apex_bounce")
CORE_FLAGS = ("VERTEXSLICE_APEXCORE_ZERO_CROSS", "VERTEXSLICE_APEXCORE_SELECTIVE_RETRACT")
LIGHT_FLAGS = ("VERTEXSLICE_APEXLIGHT_ZERO_CROSS", "VERTEXSLICE_APEXLIGHT_SELECTIVE_RETRACT")

# Full-file sha256 with production toolpath flags and the new flags unset.
# Captured from main ca6d0d13d421f32c1b45de2c029f1c6e7d315408.
FLAGS_OFF_SHA256 = {
    ("apex_core", "plain"): "b754534e6d5dbe4f1e047d563d79c2ec8d53043993d6825e927613bae77a0566",
    ("apex_core", "island"): "0a6a0fa798bd0670a1048c9ac88999d720d445601ebc1f2206a96fd5b1faddf4",
    ("apex_comfort", "plain"): "b754534e6d5dbe4f1e047d563d79c2ec8d53043993d6825e927613bae77a0566",
    ("apex_comfort", "island"): "0a6a0fa798bd0670a1048c9ac88999d720d445601ebc1f2206a96fd5b1faddf4",
    ("apex_forge", "plain"): "70250e696bbf6af13b274895b13da21671e96a109469a6cf4416754abff9b96c",
    ("apex_forge", "island"): "dbc8392841d1cef05813bba477c930989907131f9feffca34936a1da8220e78d",
    ("apex_bounce", "plain"): "b8586c8edad859a157dbd05791f1ffa652d3ac119a6aafe1d41d4b7e65ff053a",
    ("apex_bounce", "island"): "90405b09633637c8def5129ca89d8f267422a5664c794f88f1c7f5205467db1f",
    ("apex_light", "plain"): "3ae4381c2c58a4a6c544c44c0800d01a27c070bcac328124077c869e0da17673",
    ("apex_light", "island"): "2316e82942581b4186023b2bc817a036689f857723d231c9e80b5fad5544a20d",
}

# ApexLight with its own flags on, same commit, before this change.
LIGHT_FLAGS_ON_SHA256 = {
    "plain": "613dd2802acc48f7e505aab61f4f9949a23a6964f435e57251079ab8d8b1dcc7",
    "island": "3ed97b5d84f2db43b68bd237409bd0b0514ecf681e0bea7e70c7dbdec027de82",
}

# First extrusion of the existing toolpath. F600 is the first-layer feed.
# ApexCore does not seat that bead on Y0.090; ApexLight does.
FIRST_EXTRUSION = {
    ("core", "plain"): "G1 X149.092 Y1.597 E0.07740 F600",
    ("core", "island"): "G1 X168.500 Y1.340 E0.04726 F600",
    ("light", "plain"): "G1 X151.546 Y0.090 E0.03823 F600",
    ("light", "island"): "G1 X151.546 Y0.090 E0.03823 F600",
}


def _box_tris(x0, x1, y0, y1, z0, z1):
    corners = [
        (x0, y0, z0), (x1, y0, z0), (x1, y1, z0), (x0, y1, z0),
        (x0, y0, z1), (x1, y0, z1), (x1, y1, z1), (x0, y1, z1),
    ]
    faces = (
        (0, 2, 1), (0, 3, 2),
        (4, 5, 6), (4, 6, 7),
        (0, 1, 5), (0, 5, 4),
        (1, 2, 6), (1, 6, 5),
        (2, 3, 7), (2, 7, 6),
        (3, 0, 4), (3, 4, 7),
    )
    return [tuple(corners[index] for index in face) for face in faces]


def _pack_tri(tri) -> bytes:
    (ax, ay, az), (bx, by, bz), (cx, cy, cz) = tri
    return struct.pack("<12fH", 0, 0, 0, ax, ay, az, bx, by, bz, cx, cy, cz, 0)


def _append_boxes(src: Path, dest: Path, boxes) -> None:
    data = src.read_bytes()
    count = struct.unpack_from("<I", data, 80)[0]
    tris = []
    for box in boxes:
        tris.extend(_box_tris(*box))
    out = bytearray(data[:80])
    out += struct.pack("<I", count + len(tris))
    out += data[84:84 + count * 50]
    for tri in tris:
        out += _pack_tri(tri)
    dest.write_bytes(out)


def _clear_flags() -> None:
    for name in CORE_FLAGS + LIGHT_FLAGS:
        os.environ.pop(name, None)


def _set_core_flags(on: bool) -> None:
    _clear_flags()
    if on:
        for name in CORE_FLAGS:
            os.environ[name] = "1"


def _set_light_flags(on: bool) -> None:
    _clear_flags()
    if on:
        for name in LIGHT_FLAGS:
            os.environ[name] = "1"


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _extrusion_fp(text: str) -> str:
    lines = []
    for raw in text.splitlines():
        body = raw.split(";", 1)[0].strip()
        if not body.startswith("G1"):
            continue
        xy = False
        e_word = None
        for word in body.split():
            if word[:1] in "XY":
                xy = True
            elif word[:1] == "E":
                e_word = word
        if not xy or e_word is None:
            continue
        try:
            if float(e_word[1:]) > 0:
                lines.append(body)
        except ValueError:
            continue
    return hashlib.sha256(("\n".join(lines) + "\n").encode()).hexdigest()


def _first_extrusion(text: str) -> str:
    for line in text.splitlines():
        if not line.startswith("G1 ") or " E" not in line:
            continue
        e = next((float(part[1:]) for part in line.split() if part.startswith("E")), 0.0)
        if e > 0 and " X" in line:
            return line
    return ""


def _retract_counts(text: str) -> tuple[int, int]:
    r15 = r05 = 0
    for line in text.splitlines():
        if line.startswith("G1 E-1.5 "):
            r15 += 1
        elif line.startswith("G1 E-0.5 "):
            r05 += 1
    return r15, r05


def _travel_stats(text: str) -> dict:
    moves = 0
    mm = 0.0
    last = None
    in_travel = False
    zhop = 0
    for line in text.splitlines():
        if line.startswith("G1 ") and " Z" in line and (" X" in line or " Y" in line):
            zhop += 1
        if not line.startswith("G1 X"):
            if line.startswith("G1 "):
                in_travel = False
            continue
        parts = line.split()
        if any(part.startswith("E") for part in parts):
            in_travel = False
            xs = next(float(part[1:]) for part in parts if part.startswith("X"))
            ys = next(float(part[1:]) for part in parts if part.startswith("Y"))
            last = (xs, ys)
            continue
        xs = float(parts[1][1:])
        ys = float(parts[2][1:])
        if not in_travel:
            moves += 1
            in_travel = True
        if last is not None:
            mm += math.hypot(xs - last[0], ys - last[1])
        last = (xs, ys)
    return {"travels": moves, "travel_mm": mm, "zhop": zhop}


def _layer_crossing_rows(report: dict) -> list[dict]:
    """Layers whose outer or inner crossing count is not zero.

    ``layers_with_crossings`` is outer-only. Totals still cover every layer,
    and any non-zero bucket row is checked here when the parser kept it.
    """
    rows = []
    for row in report.get("layers_with_crossings") or []:
        if row.get("perimeter_crossings") or row.get("inner_crossings"):
            rows.append(row)
    return rows


class FlagDefaults(unittest.TestCase):
    def tearDown(self):
        _clear_flags()

    def test_core_flags_default_off_and_do_not_read_the_light_switches(self):
        import native_orthotic

        _clear_flags()
        self.assertFalse(native_orthotic.apexcore_zero_cross_enabled())
        self.assertFalse(native_orthotic.apexcore_selective_retract_enabled())
        os.environ["VERTEXSLICE_APEXCORE_ZERO_CROSS"] = "0"
        os.environ["VERTEXSLICE_APEXCORE_SELECTIVE_RETRACT"] = "yes"
        self.assertFalse(native_orthotic.apexcore_zero_cross_enabled())
        self.assertFalse(native_orthotic.apexcore_selective_retract_enabled())
        _clear_flags()
        os.environ["VERTEXSLICE_APEXLIGHT_ZERO_CROSS"] = "1"
        os.environ["VERTEXSLICE_APEXLIGHT_SELECTIVE_RETRACT"] = "1"
        self.assertFalse(native_orthotic.apexcore_zero_cross_enabled())
        self.assertFalse(native_orthotic.apexcore_selective_retract_enabled())
        self.assertTrue(native_orthotic.apexlight_zero_cross_enabled())
        self.assertTrue(native_orthotic.apexlight_selective_retract_enabled())
        _clear_flags()
        os.environ["VERTEXSLICE_APEXCORE_ZERO_CROSS"] = "1"
        os.environ["VERTEXSLICE_APEXCORE_SELECTIVE_RETRACT"] = "1"
        self.assertFalse(native_orthotic.apexlight_zero_cross_enabled())
        self.assertFalse(native_orthotic.apexlight_selective_retract_enabled())


class CoreSelectiveRetractRule(unittest.TestCase):
    def test_inside_travel_over_2mm_is_skipped_and_an_island_gap_keeps_1_5(self):
        from shapely.geometry import Polygon
        from shapely.ops import unary_union

        import native_orthotic

        foot = Polygon([(0, 0), (20, 0), (20, 20), (0, 20)])
        island = Polygon([(24, 0), (44, 0), (44, 20), (24, 20)])
        plan = {
            "material": unary_union([foot, island]),
            "outers": [],
            "walls": [],
            "inners": [],
        }
        out = native_orthotic._Out()
        out.core_selective = True
        out.retract_log = []
        out.layer_plan = plan
        # Longer than 2 mm, stays inside one island. The locked rule would
        # retract. Selective drops it.
        out.travel([(1, 1), (18, 18)], "inside")
        # Longer than 2 mm, two loops. The 1.5 mm pair stays.
        out.travel([(10, 10), (34, 10)], "island")
        # Shorter than 2 mm and not a wall touch, even though it leaves the
        # outline. The locked rule does not retract, and selective does not add one.
        out.travel([(10, 19), (10, 20.5)], "inside")
        self.assertEqual(out.lines.count("G1 E-1.5 F1800"), 1)
        self.assertEqual(out.lines.count("G1 E1.50 F1800"), 1)
        reasons = [entry["reason"] for entry in out.retract_log]
        self.assertEqual(reasons[0], "inside_footprint")
        self.assertFalse(out.retract_log[0]["retract"])
        self.assertTrue(out.retract_log[1]["retract"])
        self.assertFalse(out.retract_log[2]["retract"])


class ApexCoreFamilySlice(unittest.TestCase):
    """Public sample, plain and with the leader plus the belt island."""

    @classmethod
    def setUpClass(cls):
        from server.chains.apex_core import _core_emit, prepare_belt_stl
        import native_orthotic
        from check_travel_wall_crossings import analyze, apply_production_flags

        apply_production_flags()
        cls.rows = {}
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            placed_src, _meta = prepare_belt_stl(SAMPLE)
            placed = tmp / "placed.stl"
            placed.write_bytes(placed_src.read_bytes())
            island = tmp / "island.stl"
            _append_boxes(placed, island, (LEADER_BOX, NAME_BOX))
            meshes = {"plain": placed, "island": island}
            jobs = []
            for material in CORE_MATERIALS:
                for mesh_name in ("plain", "island"):
                    jobs.append((f"{material}-{mesh_name}-off", material, mesh_name, "off"))
                    jobs.append((f"{material}-{mesh_name}-on", material, mesh_name, "core"))
            for mesh_name in ("plain", "island"):
                jobs.append((f"apex_light-{mesh_name}-off", "apex_light", mesh_name, "off"))
                jobs.append((f"apex_light-{mesh_name}-on", "apex_light", mesh_name, "light"))
            # Core flags must not change ApexLight.
            jobs.append(("apex_light-plain-coreflags", "apex_light", "plain", "core"))
            for name, material, mesh_name, mode in jobs:
                if mode == "core":
                    _set_core_flags(True)
                elif mode == "light":
                    _set_light_flags(True)
                else:
                    _clear_flags()
                started = time.perf_counter()
                text, report = native_orthotic.slice_stl(
                    meshes[mesh_name],
                    x_offset=0.0,
                    material=material,
                    emit=_core_emit(material),
                )
                elapsed = time.perf_counter() - started
                wall = analyze(text)
                stats = _travel_stats(text)
                r15, r05 = _retract_counts(text)
                direction = next(
                    (item for item in report.get("checks", []) if item.get("check") == "print_direction"),
                    {},
                )
                cls.rows[name] = {
                    "text": text,
                    "report": report,
                    "wall": wall,
                    "elapsed": elapsed,
                    "stats": stats,
                    "fp": _extrusion_fp(text),
                    "sha": _sha256(text),
                    "first": _first_extrusion(text),
                    "r15": r15,
                    "r05": r05,
                    "toe_first": bool(direction.get("ok")),
                    "material": material,
                    "mesh": mesh_name,
                }
                print(
                    f"{name} {elapsed:.2f}s outer={wall['totals']['perimeter_crossings']} "
                    f"inner={wall['totals']['inner_crossings']} r15={r15} r05={r05} "
                    f"travels={stats['travels']} travel_mm={stats['travel_mm']:.1f} "
                    f"fp={cls.rows[name]['fp'][:12]} first={cls.rows[name]['first']}",
                    flush=True,
                )
        _clear_flags()

    def test_flags_off_match_main_and_flags_on_keep_extrusion(self):
        for material in CORE_MATERIALS:
            for mesh_name in ("plain", "island"):
                off = self.rows[f"{material}-{mesh_name}-off"]
                on = self.rows[f"{material}-{mesh_name}-on"]
                with self.subTest(material=material, mesh=mesh_name):
                    expected = FLAGS_OFF_SHA256[(material, mesh_name)]
                    self.assertEqual(off["sha"], expected)
                    self.assertEqual(on["fp"], off["fp"])
                    self.assertEqual(on["first"], off["first"])
                    self.assertEqual(off["first"], FIRST_EXTRUSION[("core", mesh_name)])
                    self.assertIn("F600", on["first"])
                    self.assertEqual(on["stats"]["zhop"], 0)
                    self.assertEqual(off["stats"]["zhop"], 0)
                    self.assertTrue(on["toe_first"])
                    self.assertTrue(off["toe_first"])
                    self.assertEqual(on["wall"]["totals"]["perimeter_crossings"], 0)
                    self.assertEqual(on["wall"]["totals"]["inner_crossings"], 0)
                    self.assertEqual(_layer_crossing_rows(on["wall"]), [])
                    self.assertTrue(on["report"]["ok"])
                    self.assertEqual(on["report"].get("outside_segments"), 0)
                    self.assertTrue(on["report"]["toolpath_opt"]["apexcore_zero_cross"])
                    self.assertTrue(on["report"]["toolpath_opt"]["apexcore_selective_retract"])
        island_off = self.rows["apex_core-island-off"]
        self.assertGreater(island_off["wall"]["totals"]["perimeter_crossings"], 0)
        self.assertGreater(island_off["wall"]["totals"]["inner_crossings"], 0)
        # Comfort uses the same toolpath and the same temperatures, so the
        # file matches ApexCore. Forge changes the nozzle line. Bounce scales feeds.
        self.assertEqual(self.rows["apex_comfort-plain-off"]["text"], self.rows["apex_core-plain-off"]["text"])
        self.assertEqual(self.rows["apex_comfort-island-off"]["text"], self.rows["apex_core-island-off"]["text"])
        self.assertNotEqual(self.rows["apex_forge-plain-off"]["sha"], self.rows["apex_core-plain-off"]["sha"])
        self.assertEqual(self.rows["apex_forge-plain-off"]["fp"], self.rows["apex_core-plain-off"]["fp"])
        self.assertNotEqual(self.rows["apex_bounce-plain-off"]["fp"], self.rows["apex_core-plain-off"]["fp"])

    def test_island_selective_retract_drops_inside_retracts(self):
        for material in CORE_MATERIALS:
            off = self.rows[f"{material}-island-off"]
            on = self.rows[f"{material}-island-on"]
            with self.subTest(material=material):
                self.assertLess(on["r15"], off["r15"])
                self.assertLess(on["r05"], off["r05"])
                self.assertGreater(on["r15"], 0)

    def test_apexlight_flags_on_unchanged_and_core_flags_ignored(self):
        for mesh_name in ("plain", "island"):
            off = self.rows[f"apex_light-{mesh_name}-off"]
            on = self.rows[f"apex_light-{mesh_name}-on"]
            with self.subTest(mesh=mesh_name):
                self.assertEqual(off["sha"], FLAGS_OFF_SHA256[("apex_light", mesh_name)])
                self.assertEqual(on["sha"], LIGHT_FLAGS_ON_SHA256[mesh_name])
                self.assertEqual(on["fp"], off["fp"])
                self.assertEqual(on["stats"]["zhop"], 0)
                self.assertEqual(on["first"], FIRST_EXTRUSION[("light", mesh_name)])
                self.assertIn("Y0.090", on["first"])
                self.assertIn("F600", on["first"])
        self.assertEqual(
            self.rows["apex_light-plain-coreflags"]["sha"],
            self.rows["apex_light-plain-off"]["sha"],
        )
        self.assertEqual(
            self.rows["apex_light-plain-on"]["fp"],
            "1a6d3f801afa147a30c67561f0a6404b3b7dfebfb2aeed1f1f20c6fc606e29d0",
        )
        self.assertEqual(self.rows["apex_light-plain-on"]["first"], "G1 X151.546 Y0.090 E0.03823 F600")


if __name__ == "__main__":
    unittest.main()
