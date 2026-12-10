"""ApexLight travels miss printed walls, and retract only on open air.

The flags default off. With them on, only ApexLight travel and retract
lines may change. Extrusion coordinates, E, and order stay put.

The island fixture is the public OrthoCAD sample plus two boxes that do
not touch the foot: a leader block at the toe, and a small belt-edge
island standing in for a plantar name. No patient mesh.
"""
from __future__ import annotations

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

# Boxes in the already-placed belt mesh. The toe of the placed sample ends
# near x 162. The leader sits past that, with a gap. The name island sits
# past the foot's max x, low in z so it prints near the belt.
LEADER_BOX = (168.0, 182.0, 0.0, 2.4, 0.4, 6.0)
NAME_BOX = (190.0, 202.0, 70.0, 78.0, 0.2, 5.0)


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


def _clear_new_flags() -> None:
    os.environ.pop("VERTEXSLICE_APEXLIGHT_ZERO_CROSS", None)
    os.environ.pop("VERTEXSLICE_APEXLIGHT_SELECTIVE_RETRACT", None)


def _set_new_flags(on: bool) -> None:
    if on:
        os.environ["VERTEXSLICE_APEXLIGHT_ZERO_CROSS"] = "1"
        os.environ["VERTEXSLICE_APEXLIGHT_SELECTIVE_RETRACT"] = "1"
    else:
        _clear_new_flags()


def _extrusion_fp(text: str) -> str:
    """Same bytes as tests/test_native_travel_inside.py _extrusion_sha."""
    import hashlib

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


def _travel_stats(text: str) -> dict:
    """One travel is a run of G1 XY lines with no E. Millimetres include the
    segment from the previous nozzle position into that run."""
    moves = 0
    segments = 0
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
            segments += 1
        last = (xs, ys)
    return {"travels": moves, "segments": segments, "travel_mm": mm, "zhop": zhop}


def _square_loop(x0, y0, x1, y1):
    return [(x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0)]


def _moves_to_gcode(moves) -> str:
    """Walls and travels only. A positioning extrusion (not a wall type) puts
    the nozzle on the first point so the checker does not invent a hop."""
    lines = ["M83", "G90", ";LAYER_CHANGE", ";Z:10"]
    names = {"outer": "Outer wall", "inner": "Inner wall"}
    for kind, pts, _width, _speed, _tag in moves:
        if not pts:
            continue
        x0, y0 = pts[0]
        lines.append(";TYPE:Custom")
        lines.append("G1 X%.3f Y%.3f E0.00001 F1560" % (x0, y0))
        if kind == "travel":
            lines.append(";TYPE:Travel")
            for x, y in pts[1:]:
                lines.append("G1 X%.3f Y%.3f F12720" % (x, y))
            continue
        lines.append(";TYPE:%s" % names.get(kind, kind))
        for x, y in pts[1:]:
            lines.append("G1 X%.3f Y%.3f E0.10000 F1560" % (x, y))
    return "\n".join(lines) + "\n"


class FlagDefaults(unittest.TestCase):
    def tearDown(self):
        _clear_new_flags()

    def test_flags_default_off(self):
        import native_orthotic

        _clear_new_flags()
        self.assertFalse(native_orthotic.apexlight_zero_cross_enabled())
        self.assertFalse(native_orthotic.apexlight_selective_retract_enabled())
        os.environ["VERTEXSLICE_APEXLIGHT_ZERO_CROSS"] = "0"
        os.environ["VERTEXSLICE_APEXLIGHT_SELECTIVE_RETRACT"] = "yes"
        self.assertFalse(native_orthotic.apexlight_zero_cross_enabled())
        self.assertFalse(native_orthotic.apexlight_selective_retract_enabled())


class SelectiveRetractRule(unittest.TestCase):
    def test_inside_any_length_does_not_retract_and_an_island_gap_does(self):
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
        inside, why = native_orthotic._travel_needs_selective_retract([(1, 1), (19, 18)], plan)
        self.assertFalse(inside)
        self.assertEqual(why, "inside_footprint")
        hop, why = native_orthotic._travel_needs_selective_retract([(0, 10), (2, 10)], plan)
        self.assertFalse(hop)
        self.assertEqual(why, "inside_footprint")
        gap, why = native_orthotic._travel_needs_selective_retract([(10, 10), (34, 10)], plan)
        self.assertTrue(gap)
        self.assertEqual(why, "island_gap")
        air, why = native_orthotic._travel_needs_selective_retract([(10, 10), (10, 30)], plan)
        self.assertTrue(air)
        self.assertEqual(why, "leaves_footprint")
        self.assertFalse(
            native_orthotic._layer_change_needs_retract(
                [("travel", [(1, 1), (19, 18)], 0, 0, "inside")], plan
            )
        )
        self.assertTrue(
            native_orthotic._layer_change_needs_retract(
                [("travel", [(10, 10), (34, 10)], 0, 0, "island")], plan
            )
        )
        self.assertFalse(
            native_orthotic._layer_change_needs_retract(
                [("outer", [(0, 0), (1, 0)], 1, 1, None)], plan
            )
        )

        out = native_orthotic._Out()
        out.selective_retract = True
        out.layer_plan = plan
        out.travel([(1, 1), (18, 18)], "inside")
        out.travel([(10, 10), (34, 10)], "island")
        self.assertEqual(out.lines.count("G1 E-1.5 F1800"), 1)
        self.assertEqual(out.lines.count("G1 E1.50 F1800"), 1)


class ZeroCrossRouter(unittest.TestCase):
    def test_island_hop_does_not_cross_a_printed_wall(self):
        import native_orthotic
        from check_travel_wall_crossings import analyze

        def island(origin, kind):
            x0, y0 = origin
            return (kind, _square_loop(x0, y0, x0 + 20, y0 + 20), 1.0, 10.0, None)

        def inner(origin):
            x0, y0 = origin
            return ("inner", _square_loop(x0 + 2, y0 + 2, x0 + 18, y0 + 18), 1.0, 10.0, None)

        moves = [
            island((0, 0), "outer"),
            inner((0, 0)),
            ("travel", [(10, 10), (34, 10)], 0, 0, "island"),
            island((24, 0), "outer"),
            inner((24, 0)),
            ("travel", [(10, 10), (56, 8)], 0, 0, "island"),
            island((48, 0), "outer"),
            inner((48, 0)),
            ("travel", [(4, 4), (16, 15)], 0, 0, "inside"),
            ("travel", [(0, 10), (2, 10)], 0, 0, "wall"),
        ]
        routed = native_orthotic._enforce_apexlight_zero_cross(moves)
        extrude_before = [item for item in moves if item[0] != "travel"]
        extrude_after = [item for item in routed if item[0] != "travel"]
        self.assertEqual(extrude_after, extrude_before)
        report = analyze(_moves_to_gcode(routed))
        self.assertEqual(report["totals"]["perimeter_crossings"], 0)
        self.assertEqual(report["totals"]["inner_crossings"], 0)
        straight = analyze(_moves_to_gcode(moves))
        self.assertGreater(straight["totals"]["perimeter_crossings"], 0)


class ApexLightIslandSlice(unittest.TestCase):
    """Public sample, with and without the two extra bodies."""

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
            jobs = (
                ("light-plain-on", placed, "apex_light", True, None),
                ("light-island-off", island, "apex_light", False, None),
                ("light-island-on", island, "apex_light", True, None),
                ("core-off", placed, "apex_core", False, _core_emit("apex_core")),
                ("core-on", placed, "apex_core", True, _core_emit("apex_core")),
            )
            for name, mesh, material, flags, emit in jobs:
                _set_new_flags(flags)
                kwargs = {"material": material}
                if emit is not None:
                    kwargs["emit"] = emit
                started = time.perf_counter()
                text, report = native_orthotic.slice_stl(mesh, x_offset=0.0, **kwargs)
                elapsed = time.perf_counter() - started
                wall = analyze(text)
                stats = _travel_stats(text)
                cls.rows[name] = {
                    "text": text,
                    "report": report,
                    "wall": wall,
                    "elapsed": elapsed,
                    "stats": stats,
                    "fp": _extrusion_fp(text),
                    "first": _first_extrusion(text),
                    "r15": text.count("G1 E-1.5 F1800"),
                    "r05": text.count("G1 E-0.5 F1800"),
                }
                print(
                    f"{name} {elapsed:.2f}s outer={wall['totals']['perimeter_crossings']} "
                    f"inner={wall['totals']['inner_crossings']} r15={cls.rows[name]['r15']} "
                    f"r05={cls.rows[name]['r05']} travels={stats['travels']} "
                    f"travel_mm={stats['travel_mm']:.1f} fp={cls.rows[name]['fp'][:12]} "
                    f"first={cls.rows[name]['first']}",
                    flush=True,
                )
        _clear_new_flags()

    def test_flags_on_island_fixture_has_zero_crossings(self):
        off = self.rows["light-island-off"]
        on = self.rows["light-island-on"]
        self.assertGreater(off["wall"]["totals"]["perimeter_crossings"], 0)
        self.assertGreater(off["wall"]["totals"]["inner_crossings"], 0)
        self.assertEqual(on["wall"]["totals"]["perimeter_crossings"], 0)
        self.assertEqual(on["wall"]["totals"]["inner_crossings"], 0)
        self.assertEqual(on["fp"], off["fp"])
        self.assertEqual(on["first"], off["first"])
        self.assertIn("Y0.090", on["first"])
        self.assertIn("F600", on["first"])
        self.assertEqual(on["stats"]["zhop"], 0)
        self.assertEqual(off["stats"]["zhop"], 0)
        self.assertLess(on["r15"], off["r15"])
        self.assertLess(on["r05"], off["r05"])
        self.assertGreater(on["r15"], 0)
        self.assertTrue(on["report"]["ok"])
        self.assertEqual(on["report"]["outside_segments"], 0)
        layers = [float(line[3:]) for line in on["text"].splitlines() if line.startswith(";Z:")]
        self.assertGreater(layers[-1], layers[0])

    def test_plain_sample_flags_on_keeps_extrusion_and_drops_inside_retracts(self):
        on = self.rows["light-plain-on"]
        self.assertEqual(on["wall"]["totals"]["perimeter_crossings"], 0)
        self.assertEqual(on["wall"]["totals"]["inner_crossings"], 0)
        self.assertEqual(
            on["fp"],
            "1a6d3f801afa147a30c67561f0a6404b3b7dfebfb2aeed1f1f20c6fc606e29d0",
        )
        self.assertEqual(on["first"], "G1 X151.546 Y0.090 E0.03823 F600")
        self.assertEqual(on["r15"], 0)
        self.assertEqual(on["r05"], 0)
        self.assertEqual(on["stats"]["zhop"], 0)
        self.assertTrue(on["report"]["ok"])

    def test_apexcore_ignores_the_flags(self):
        self.assertEqual(self.rows["core-on"]["text"], self.rows["core-off"]["text"])
        self.assertEqual(
            self.rows["core-off"]["fp"],
            "0a0b6d6c28c7262376b0f08fba42dd298f6d77ad8503b29853520a5bb287ccfa",
        )
        self.assertEqual(self.rows["core-off"]["first"], "G1 X149.092 Y1.597 E0.07740 F600")
        self.assertEqual(self.rows["core-off"]["stats"]["zhop"], 0)
