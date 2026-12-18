"""Travels stay inside the walls, and the t3038 retracts come back.

The OrthoCAD sample is the public stand-in for a production insole. Both
feet, and every material that runs native in production. Measured on the
pre-fix engine (cursor/pr92-thin-deploy-1209 @ a3ee5463) this file had:

    left  core/comfort/forge/bounce  outer 97 (heel 65)  inner 422
    left  light                      same crossings, and only the end G1 E-1
    right core/comfort/forge/bounce  outer 99 (heel 69)  inner 421
    right light                      same crossings, and only the end G1 E-1

Core-family in-layer retracts were already G1 E-1.5 (F1800, Bounce F1440)
on travels over 2 mm. No material emitted the 0.5 mm layer-change pair.
ApexLight's profile retract was 0, so it had no in-layer retract at all.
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

# Positive-E fingerprint after the centered belt seam, the butt joint
# (closed walls extrude to their start, then a 0.70 mm dry wipe), and
# gyroid chaining. Travel and retract lines are not in the hash.
# Comfort and Forge share Core.
EXTRUSION_SHA = {
    ("left", "apex_core"): "54efd21036eb6acbc63c7ba7d1051ed79181647ebbc2517a3188d54330601fa4",
    ("left", "apex_comfort"): "54efd21036eb6acbc63c7ba7d1051ed79181647ebbc2517a3188d54330601fa4",
    ("left", "apex_forge"): "54efd21036eb6acbc63c7ba7d1051ed79181647ebbc2517a3188d54330601fa4",
    ("left", "apex_bounce"): "94a04db9958617b4be54b0e321d4e45dd32f065c4c8fbf6556d5805cfe05b3cd",
    ("left", "apex_light"): "efe7222ebbac15a4767027aa8feaaf89c62d5aa42ecf6b52695e448899f8644e",
    ("right", "apex_core"): "15c4fee6d2d3d748ad8ffab3011e22859933b95e95a834d65b5c4446282d2443",
    ("right", "apex_comfort"): "15c4fee6d2d3d748ad8ffab3011e22859933b95e95a834d65b5c4446282d2443",
    ("right", "apex_forge"): "15c4fee6d2d3d748ad8ffab3011e22859933b95e95a834d65b5c4446282d2443",
    ("right", "apex_bounce"): "0f0cb78c4d0fcd19794cb5061ad551e3a7504e56cf45389452091f25352a183d",
    ("right", "apex_light"): "110d9e3e33bd97818dc150822742deead5ac98ea011d0260e9fd1853ff202031",
}
# Positive-E G1 with the E word removed. Captured on a579827 before the
# ApexLight Medium wall scale. X/Y/Z/F of every extrusion stay that path;
# only Outer wall and Inner wall E words move, by the Medium factors
# 1.2732 and 1.2200. Core-family hashes above are the full lines, E included.
LIGHT_EXTRUSION_GEOM_SHA = {
    "left": "66df7f206f10aa48f05f2d99fd6fab56b1066fc59a4f02b5e78397f91a953963",
    "right": "3b99c91f0216ff5eadb0e315b62bfcf493fcd18beb13639134c074da83a63c35",
}
FIRST_EXTRUSION = {
    "left": {
        "core": "G1 X149.535 Y1.528 E0.05660 F600",
        "light": "G1 X146.004 Y0.090 E0.44359 F600",
    },
    "right": {
        "core": "G1 X129.808 Y1.529 E0.05660 F600",
        "light": "G1 X128.454 Y0.090 E0.43213 F600",
    },
}
# In-layer 1.5 mm retracts before open-air retracts applied to every
# material. This one-island sample kept the filament down on travels that
# stay inside, so the new count is far below these baselines.
RETRACT_15_BEFORE = {
    ("left", "core"): 4895,
    ("left", "light"): 5354,
    ("right", "core"): 4895,
    ("right", "light"): 5429,
}


def _y_mirror(src: Path, dest: Path) -> None:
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


def _extrusion_sha(text: str) -> str:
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


def _extrusion_geom_sha(text: str) -> str:
    """Positive-E G1 with E removed, so a wall-flow change cannot move the hash."""
    digest = hashlib.sha256()
    for raw in text.splitlines():
        body = raw.split(";", 1)[0].strip()
        if not body.startswith("G1"):
            continue
        parts = body.split()
        e_word = next((part for part in parts if part.startswith("E")), None)
        if e_word is None or not any(part[:1] in "XY" for part in parts):
            continue
        try:
            if float(e_word[1:]) <= 0:
                continue
        except ValueError:
            continue
        digest.update(" ".join(part for part in parts if not part.startswith("E")).encode())
        digest.update(b"\n")
    return digest.hexdigest()


def _first_extrusion(text: str) -> str:
    for raw in text.splitlines():
        body = raw.split(";", 1)[0].strip()
        if not body.startswith("G1"):
            continue
        e_word = next((word for word in body.split() if word.startswith("E")), None)
        if e_word is None or "X" not in body:
            continue
        try:
            if float(e_word[1:]) > 0:
                return body
        except ValueError:
            continue
    return ""


def _words(line: str) -> dict[str, str]:
    return {word[0]: word[1:] for word in line.split()[1:] if word}


def _retract_audit(text: str, feed: int) -> dict[str, int]:
    """Every in-layer travel over 2 mm retracts 1.5 mm. Later Z lines retract 0.5 mm."""
    lines = [raw.split(";", 1)[0].strip() for raw in text.splitlines()]
    retract = f"G1 E-1.5 F{feed}"
    down = f"G1 E-0.5 F{feed}"
    up = f"G1 E0.50 F{feed}"
    x = y = None
    index = 0
    long_travels = 0
    long_retracted = 0
    z_lines = 0
    z_paired = 0
    while index < len(lines):
        line = lines[index]
        if not line.startswith("G1"):
            index += 1
            continue
        words = _words(line)
        if "X" in words or "Y" in words:
            if "E" in words:
                if "X" in words:
                    x = float(words["X"])
                if "Y" in words:
                    y = float(words["Y"])
                index += 1
                continue
            previous = next((lines[pos] for pos in range(index - 1, -1, -1) if lines[pos].startswith("G1")), "")
            length = 0.0
            px, py = x, y
            while index < len(lines) and lines[index].startswith("G1"):
                step = _words(lines[index])
                if "E" in step or "Z" in step:
                    break
                nx = float(step["X"]) if "X" in step else px
                ny = float(step["Y"]) if "Y" in step else py
                if px is not None and nx is not None and py is not None and ny is not None:
                    length += math.hypot(nx - px, ny - py)
                px, py = nx, ny
                index += 1
            x, y = px, py
            if length > 2.0:
                long_travels += 1
                if previous == retract:
                    long_retracted += 1
            continue
        if "Z" in words:
            z_lines += 1
            previous = next((lines[pos] for pos in range(index - 1, -1, -1) if lines[pos].startswith("G1")), "")
            nxt = next((lines[pos] for pos in range(index + 1, len(lines)) if lines[pos].startswith("G1")), "")
            if z_lines > 1 and previous == down and nxt == up:
                z_paired += 1
            index += 1
            continue
        index += 1
    return {
        "long_travels": long_travels,
        "long_retracted": long_retracted,
        "z_lines": z_lines,
        "z_paired": z_paired,
    }


class TravelInsideTest(unittest.TestCase):
    """Both feet, five production native materials, one public insole."""

    @classmethod
    def setUpClass(cls):
        from server.chains.apex_core import _core_emit, prepare_belt_stl
        import native_orthotic
        from check_travel_wall_crossings import analyze, apply_production_flags

        # The printer runs these. A harness that leaves retract-optimize off
        # slices a different path than production and will not catch a bypass.
        apply_production_flags()

        cls.slices = {}
        with tempfile.TemporaryDirectory() as tmp:
            right = Path(tmp) / "right.stl"
            _y_mirror(SAMPLE, right)
            placed = {}
            for foot, src in (("left", SAMPLE), ("right", right)):
                prepped, _meta = prepare_belt_stl(src)
                placed[foot] = Path(tmp) / f"{foot}-placed.stl"
                placed[foot].write_bytes(prepped.read_bytes())
            for foot in ("left", "right"):
                for material in ("apex_core", "apex_comfort", "apex_forge", "apex_bounce", "apex_light"):
                    kwargs = {"material": material}
                    if material != "apex_light":
                        kwargs["emit"] = _core_emit(material)
                    started = time.perf_counter()
                    text, report = native_orthotic.slice_stl(placed[foot], x_offset=0.0, **kwargs)
                    elapsed = time.perf_counter() - started
                    wall = analyze(text)
                    cls.slices[(foot, material)] = {
                        "text": text,
                        "report": report,
                        "elapsed": elapsed,
                        "wall": wall,
                    }
                    print(
                        f"{foot} {material} {elapsed:.2f}s "
                        f"outer={wall['totals']['perimeter_crossings']} "
                        f"inner={wall['totals']['inner_crossings']} "
                        f"sha={_extrusion_sha(text)} first={_first_extrusion(text)} "
                        f"r15={text.count('G1 E-1.5 F1800')}+{text.count('G1 E-1.5 F1440')}",
                        flush=True,
                    )

    def test_no_wall_crossing_and_extrusion_unchanged(self):
        for (foot, material), row in self.slices.items():
            totals = row["wall"]["totals"]
            label = f"{foot} {material}"
            self.assertEqual(totals["perimeter_crossings"], 0, label)
            self.assertEqual(totals["inner_crossings"], 0, label)
            self.assertEqual(row["report"]["outside_segments"], 0, label)
            self.assertTrue(row["report"]["ok"], label)
            opt = row["report"].get("toolpath_opt") or {}
            self.assertTrue(opt.get("retract_optimize"), label)
            self.assertGreater(opt.get("wall_simplify_mm") or 0, 0, label)
            self.assertTrue(opt.get("motion_optimize"), label)
            pinned = EXTRUSION_SHA[(foot, material)]
            if material in ("apex_core", "apex_forge"):
                from tests.approved_wall_feeds import assert_only_approved_wall_delta, revert_approved_wall_feeds

                restored = revert_approved_wall_feeds(row["text"])
                assert_only_approved_wall_delta(self, row["text"], restored, label)
                self.assertEqual(_extrusion_sha(restored), pinned, label)
            else:
                self.assertEqual(_extrusion_sha(row["text"]), pinned, label)
                self.assertNotIn("Wall speeds up to 70/80 mm/s.", row["text"])
            family = "light" if material == "apex_light" else "core"
            self.assertEqual(_first_extrusion(row["text"]), FIRST_EXTRUSION[foot][family], label)
            if material == "apex_light":
                self.assertEqual(_extrusion_geom_sha(row["text"]), LIGHT_EXTRUSION_GEOM_SHA[foot], label)
            # Production refuses a native slice that takes longer than 25 s.
            self.assertLess(row["elapsed"], 25.0, label)
            self.assertTrue(opt.get("selective_retract"), label)

    def test_open_air_retracts_only_on_the_single_island_sample(self):
        for (foot, material), row in self.slices.items():
            feed = 1440 if material == "apex_bounce" else 1800
            family = "light" if material == "apex_light" else "core"
            text = row["text"]
            label = f"{foot} {material}"
            pair = text.count(f"G1 E-1.5 F{feed}")
            self.assertEqual(pair, text.count(f"G1 E1.50 F{feed}"), label)
            layers = text.count(";LAYER_CHANGE")
            self.assertEqual(text.count("G1 E-1 ; Retract 1mm"), 1, label)
            # Inside one island the filament stays down. The baseline is the
            # old retract-every-long-travel count.
            self.assertLess(pair, RETRACT_15_BEFORE[(foot, family)] // 10, label)
            down = text.count(f"G1 E-0.5 F{feed}")
            self.assertEqual(down, text.count(f"G1 E0.50 F{feed}"), label)
            self.assertLess(down, layers - 1, label)
            audit = _retract_audit(text, feed)
            self.assertGreater(audit["long_travels"], 0, label)
            self.assertLess(audit["long_retracted"], audit["long_travels"], label)
            other = 1800 if feed == 1440 else 1440
            self.assertNotIn(f"G1 E-1.5 F{other}", text, label)
            self.assertNotIn(f"G1 E-0.5 F{other}", text, label)

    def test_comfort_matches_core_and_forge_keeps_core_extrusion(self):
        for foot in ("left", "right"):
            core = self.slices[(foot, "apex_core")]["text"]
            from tests.approved_wall_feeds import assert_only_approved_wall_delta

            assert_only_approved_wall_delta(self, core, self.slices[(foot, "apex_comfort")]["text"], f"{foot} comfort")
            self.assertEqual(_extrusion_sha(self.slices[(foot, "apex_forge")]["text"]), _extrusion_sha(core))
            self.assertIn("M109 S245", self.slices[(foot, "apex_forge")]["text"])
            self.assertIn("M109 S220", self.slices[(foot, "apex_bounce")]["text"])
            self.assertIn("M190 S70", self.slices[(foot, "apex_bounce")]["text"])


class RetractOptimizeBypassTest(unittest.TestCase):
    """VERTEXSLICE_RETRACT_OPTIMIZE=1 must not restore the old gap comb.

    The old path replaced the inner-wall route and then skipped the retract
    on any travel it called 'inside', including travels longer than 2 mm.
    """

    def test_long_inside_travel_retracts_and_keeps_its_path(self):
        from check_travel_wall_crossings import apply_production_flags
        import native_orthotic
        from shapely.geometry import Polygon
        import toolpath_opt as opt

        apply_production_flags()
        self.assertEqual(os.environ.get("VERTEXSLICE_RETRACT_OPTIMIZE"), "1")
        square = Polygon([(0.0, 0.0), (40.0, 0.0), (40.0, 40.0), (0.0, 40.0)])
        zones = opt.build_comb_zones([square], 1.0)
        out = native_orthotic._Out()
        out.retract_optimize = True
        out.retract_log = []
        out.inner_comb_zones = zones
        out.travel([(5.0, 5.0), (30.0, 6.0)], "interior")
        text = "\n".join(out.lines)
        self.assertIn("G1 E-1.5 F1800", text)
        self.assertIn("G1 X5.000 Y5.000", text)
        self.assertIn("G1 X30.000 Y6.000", text)
        self.assertEqual(out.retract_log[0]["reason"], "long_interior")

        short = native_orthotic._Out()
        short.retract_optimize = True
        short.retract_log = []
        short.inner_comb_zones = zones
        short.travel([(5.0, 5.0), (6.0, 5.0)], "interior")
        self.assertFalse(any(line.startswith("G1 E") for line in short.lines))
        self.assertEqual(short.retract_log[0]["reason"], "short_inside")

    def test_travel_to_a_bottom_edge_start_stays_inside_the_inner_wall(self):
        import native_orthotic
        from shapely.geometry import Polygon, Point

        material = Polygon([(0, 12), (30, 12), (40, 0), (50, 12), (80, 12), (80, 40), (0, 40)])
        outer = material.buffer(-0.5)
        inner = material.buffer(-1.27)
        if outer.geom_type != "Polygon":
            outer = max(outer.geoms, key=lambda geom: geom.area)
        if inner.geom_type != "Polygon":
            inner = max(inner.geoms, key=lambda geom: geom.area)
        outer_pts = native_orthotic._rotate_bottom(list(outer.exterior.coords))
        inner_pts = native_orthotic._rotate_bottom(list(inner.exterior.coords))
        plan = {
            "material": material,
            "outers": [outer],
            "inners": [inner],
            "walls": [
                ("outer", outer_pts, 1.0, 30.0),
                ("inner", inner_pts, 1.0, 30.0),
            ],
        }
        cache = native_orthotic._plan_cache(plan)
        start = (20.0, 30.0)
        end = outer_pts[0]
        self.assertGreater(Point(end).distance(inner), 1.0)
        path, kind = native_orthotic._connect(start, end, cache, outer)
        self.assertNotEqual(kind, "unrouted")
        self.assertFalse(native_orthotic._printed_path_blocked(path, cache.get("inner_walls")))
        self.assertTrue(native_orthotic._printed_path_blocked([start, end], cache.get("inner_walls")))

    def test_simplified_chord_door_is_seated_on_the_printed_wall(self):
        import native_orthotic

        # The comb door sits 0.02 mm off the chord simplify left behind.
        # The stub from that door clips the chord. Seating moves the door
        # onto a printed vertex so the stub leaves the wall instead.
        inner = [(0.0, 0.0), (10.0, 0.0), (20.0, 0.0)]
        door = (10.02, 0.02)
        target = (10.0, -1.0)
        approach = (10.0, 1.0)
        moves = [
            ("inner", inner, 1.0, 30.0, "extrude"),
            ("outer", [(0.0, -1.0), (10.0, -1.0), (20.0, -1.0)], 1.0, 30.0, "extrude"),
            ("travel", [approach, door, target], None, 200.0, "orca"),
        ]
        self.assertTrue(native_orthotic._crosses_printed(door, target, [(0.0, 0.0, 10.0, 0.0), (10.0, 0.0, 20.0, 0.0)]))
        seated = native_orthotic._seat_travel_doors(moves)
        travel = next(item for item in seated if item[0] == "travel")
        edges, _verts = native_orthotic._printed_wall_edges(seated, "inner")
        points = travel[1]
        self.assertGreaterEqual(len(points), 3)
        for left, right in zip(points, points[1:]):
            self.assertFalse(native_orthotic._crosses_printed(left, right, edges))
        self.assertEqual(points[0], approach)
        self.assertEqual(points[-1], target)
