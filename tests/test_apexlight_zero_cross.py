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
    os.environ.pop("VERTEXSLICE_ZERO_CROSS", None)
    os.environ.pop("VERTEXSLICE_APEXLIGHT_ZERO_CROSS", None)
    os.environ.pop("VERTEXSLICE_SELECTIVE_RETRACT", None)
    os.environ.pop("VERTEXSLICE_APEXLIGHT_SELECTIVE_RETRACT", None)


def _set_new_flags(on: bool) -> None:
    # Unset means on. An "off" slice has to write the kill switch.
    if on:
        _clear_new_flags()
        os.environ["VERTEXSLICE_APEXLIGHT_ZERO_CROSS"] = "1"
        os.environ["VERTEXSLICE_APEXLIGHT_SELECTIVE_RETRACT"] = "1"
    else:
        os.environ["VERTEXSLICE_ZERO_CROSS"] = "0"
        os.environ["VERTEXSLICE_APEXLIGHT_ZERO_CROSS"] = "0"
        os.environ["VERTEXSLICE_APEXLIGHT_SELECTIVE_RETRACT"] = "0"


def _g1_e_count(text: str, token: str) -> int:
    """G1 lines whose E word is exactly ``token``. A repeated F may be absent."""
    count = 0
    for raw in text.splitlines():
        parts = raw.split(";", 1)[0].strip().split()
        if parts[:1] == ["G1"] and token in parts:
            count += 1
    return count


def _extrusion_fp(text: str) -> str:
    """Same bytes as tests/test_native_travel_inside.py _extrusion_sha."""
    import hashlib

    from gcode_modal_dedup import ensure_modal_feed

    lines = []
    modal = None
    for raw in text.splitlines():
        body = raw.split(";", 1)[0].strip()
        body, modal = ensure_modal_feed(body, modal)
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

    def test_flags_default_on(self):
        import native_orthotic

        _clear_new_flags()
        self.assertTrue(native_orthotic.zero_cross_enabled())
        self.assertTrue(native_orthotic.apexlight_zero_cross_enabled())
        self.assertTrue(native_orthotic.selective_retract_enabled())
        self.assertTrue(native_orthotic.apexlight_selective_retract_enabled())
        os.environ["VERTEXSLICE_ZERO_CROSS"] = "0"
        self.assertFalse(native_orthotic.zero_cross_enabled())
        self.assertFalse(native_orthotic.apexlight_zero_cross_enabled())
        os.environ["VERTEXSLICE_ZERO_CROSS"] = "1"
        os.environ["VERTEXSLICE_APEXLIGHT_ZERO_CROSS"] = "0"
        os.environ["VERTEXSLICE_APEXLIGHT_SELECTIVE_RETRACT"] = "0"
        self.assertFalse(native_orthotic.zero_cross_enabled())
        self.assertFalse(native_orthotic.selective_retract_enabled())
        self.assertFalse(native_orthotic.apexlight_selective_retract_enabled())
        os.environ["VERTEXSLICE_APEXLIGHT_SELECTIVE_RETRACT"] = "1"
        os.environ["VERTEXSLICE_SELECTIVE_RETRACT"] = "0"
        self.assertFalse(native_orthotic.selective_retract_enabled())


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
                ("core-island-on", island, "apex_core", True, _core_emit("apex_core")),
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
                    "r15": _g1_e_count(text, "E-1.5"),
                    "r05": _g1_e_count(text, "E-0.5"),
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
            "efe7222ebbac15a4767027aa8feaaf89c62d5aa42ecf6b52695e448899f8644e",
        )
        self.assertEqual(on["first"], "G1 X146.004 Y0.090 E0.44359 F600")
        self.assertEqual(on["r15"], 0)
        self.assertEqual(on["r05"], 0)
        self.assertEqual(on["stats"]["zhop"], 0)
        self.assertTrue(on["report"]["ok"])

    def test_apexcore_routes_by_default(self):
        # Butt joint, seam, and gyroid order are not behind the kill switch, so
        # the positive-E fingerprint matches. The travel text does not:
        # ApexCore now takes the same zero-cross router as ApexLight.
        self.assertEqual(self.rows["core-on"]["fp"], self.rows["core-off"]["fp"])
        self.assertEqual(self.rows["core-on"]["wall"]["totals"]["perimeter_crossings"], 0)
        self.assertEqual(self.rows["core-on"]["wall"]["totals"]["inner_crossings"], 0)
        self.assertEqual(self.rows["core-on"]["stats"]["zhop"], 0)
        self.assertEqual(self.rows["core-off"]["stats"]["zhop"], 0)
        self.assertIn("F600", self.rows["core-on"]["first"])
        self.assertTrue(self.rows["core-on"]["report"]["ok"])
        # One island: no in-layer and no layer-change retract. The kill switch
        # restores them. A second body (the island fixture) still retracts.
        self.assertEqual(self.rows["core-on"]["r15"], 0)
        self.assertEqual(self.rows["core-on"]["r05"], 0)
        self.assertGreater(self.rows["core-off"]["r15"], 0)
        island = self.rows["core-island-on"]
        self.assertEqual(island["wall"]["totals"]["perimeter_crossings"], 0)
        self.assertEqual(island["wall"]["totals"]["inner_crossings"], 0)
        self.assertGreater(island["r15"], 0)
        self.assertEqual(island["r15"], _g1_e_count(island["text"], "E1.50"))
        self.assertTrue(island["report"]["ok"])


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


def _rounded_leader(x0, x1, y0, y1, z1, segs=8):
    """Flat on the belt, rounded cap. A separate body, not part of the insole."""
    radius = min((x1 - x0) * 0.35, max(z1 - 0.5, 0.4) * 0.55)
    profile = [(x0, 0.0), (x1, 0.0), (x1, z1 - radius)]
    for index in range(1, segs):
        angle = math.pi * index / segs
        profile.append((x1 - radius + radius * math.cos(angle), z1 - radius + radius * math.sin(angle)))
    profile.append((x1 - radius, z1))
    profile.append((x0 + radius, z1))
    for index in range(1, segs):
        angle = math.pi - math.pi * index / segs
        profile.append((x0 + radius + radius * math.cos(angle), z1 - radius + radius * math.sin(angle)))
    profile.append((x0, z1 - radius))
    clean = [profile[0]]
    for point in profile[1:]:
        if math.hypot(point[0] - clean[-1][0], point[1] - clean[-1][1]) > 1e-3:
            clean.append(point)
    if math.hypot(clean[0][0] - clean[-1][0], clean[0][1] - clean[-1][1]) < 1e-3:
        clean.pop()
    count = len(clean)
    ring0 = [(point[0], y0, point[1]) for point in clean]
    ring1 = [(point[0], y1, point[1]) for point in clean]
    tris = []
    for index in range(count):
        nxt = (index + 1) % count
        tris.append((ring0[index], ring0[nxt], ring1[nxt]))
        tris.append((ring0[index], ring1[nxt], ring1[index]))
    cap0 = ((x0 + x1) / 2.0, y0, z1 * 0.35)
    cap1 = ((x0 + x1) / 2.0, y1, z1 * 0.35)
    for index in range(count):
        nxt = (index + 1) % count
        tris.append((cap0, ring0[nxt], ring0[index]))
        tris.append((cap1, ring1[index], ring1[nxt]))
    return tris


def _test_stroke_specs(origin_x, origin_y):
    """TEST plus an O frame, in the sole plane. The O's four bars leave a counter."""
    z0, z1 = 1.75, 3.15
    local = [
        (0.0, 5.2, 6.2, 7.6),
        (1.9, 3.3, 0.0, 7.6),
        (6.2, 7.5, 0.0, 7.6),
        (6.2, 11.2, 6.2, 7.6),
        (6.2, 10.6, 3.0, 4.4),
        (6.2, 11.2, 0.0, 1.4),
        (12.2, 17.2, 6.2, 7.6),
        (12.2, 17.2, 3.0, 4.4),
        (12.2, 17.2, 0.0, 1.4),
        (12.2, 13.6, 3.0, 7.6),
        (15.8, 17.2, 0.0, 4.4),
        (18.2, 23.4, 6.2, 7.6),
        (20.1, 21.5, 0.0, 7.6),
        (24.6, 30.2, 0.0, 1.7),
        (24.6, 30.2, 5.9, 7.6),
        (24.6, 26.3, 0.4, 7.2),
        (28.5, 30.2, 0.4, 7.2),
    ]
    return [
        (origin_x + x0, origin_x + x1, origin_y + y0, origin_y + y1, z0, z1)
        for x0, x1, y0, y1 in local
    ]


# Interior of the placed public sample, checked with the shell ray. The foot
# is then shifted +20 mm in y so the leaders occupy the first belt planes.
_LETTER_ORIGIN = {"left": (121.0, 178.2), "right": (124.0, 175.0)}
_FOOT_SHIFT_Y = 20.0


def _realistic_mesh(foot: str, dest: Path) -> None:
    """Public sample, two toe leaders, and an engraved TEST. No patient mesh."""
    import numpy as np
    from meshio import read_stl, write_binary_stl
    from server.chains.apex_core import prepare_belt_stl
    import native_orthotic

    with tempfile.TemporaryDirectory() as tmp:
        src = Path(tmp) / "src.stl"
        if foot == "right":
            _y_mirror(SAMPLE, src)
        else:
            src.write_bytes(SAMPLE.read_bytes())
        placed, _meta = prepare_belt_stl(src)
        foot_tris = read_stl(placed)
    origin = _LETTER_ORIGIN[foot]
    strokes = []
    for spec in _test_stroke_specs(*origin):
        strokes.extend(_box_tris(*spec))
    outside = 0
    for tri in strokes:
        for vert in tri:
            if not native_orthotic._point_in_shell(np.asarray(vert, dtype=float), foot_tris):
                outside += 1
    if outside:
        raise RuntimeError(f"{foot} TEST has {outside} vertices outside the foot")
    pts = foot_tris.reshape(-1, 3)
    band = pts[pts[:, 1] < 12.0]
    mid = float((band[:, 0].min() + band[:, 0].max()) * 0.5)
    leaders = []
    for x0 in (mid - 15.0, mid + 3.0):
        leaders.extend(_rounded_leader(x0, x0 + 12.0, 0.4, 18.2, 9.2))
    shifted = foot_tris.copy()
    shifted[:, :, 1] += _FOOT_SHIFT_Y
    letters = np.asarray(strokes, dtype=np.float64)
    letters[:, :, 1] += _FOOT_SHIFT_Y
    write_binary_stl(dest, np.concatenate([shifted, np.asarray(leaders, dtype=np.float64), letters]), "two leaders and TEST")


class FailureNamesTheLayer(unittest.TestCase):
    def test_travel_wall_crossing_names_layer_and_islands(self):
        from shapely.geometry import Polygon

        import native_orthotic

        foot = Polygon([(0, 0), (40, 0), (40, 20), (0, 20)])
        with self.assertRaises(native_orthotic.NativeValidationError) as caught:
            native_orthotic._zero_cross_failed(
                (5.0, 4.0),
                (35.0, 16.0),
                layer={"index": 12, "c": 7.806},
                outers=[foot],
                inners=[],
            )
        message = str(caught.exception)
        self.assertIn("travel_wall_crossing", message)
        self.assertIn("layer 12", message)
        self.assertIn("Z7.806", message)
        self.assertIn("from (5.000,4.000) to (35.000,16.000)", message)
        self.assertIn("start island", message)
        self.assertIn("end island", message)


class BeltLeaderGap(unittest.TestCase):
    def test_two_belt_beads_do_not_route_below_the_outline(self):
        from shapely.geometry import box
        from shapely.ops import unary_union

        import native_orthotic
        from check_travel_wall_crossings import analyze

        zone = unary_union([box(0, 0, 12, 0.4), box(18, 0, 30, 0.4)])
        moves = [
            ("outer", [(0.5, 0.09), (11.5, 0.09)], 1.0, 10.0, None),
            ("outer", [(18.5, 0.09), (29.5, 0.09)], 1.0, 10.0, None),
            ("travel", [(25.0, 0.09), (5.0, 0.09)], 0.0, 0.0, "island"),
        ]
        routed = native_orthotic._enforce_apexlight_zero_cross(moves, {"index": 1, "c": 0.651}, zone)
        travel = [item for item in routed if item[0] == "travel"][0][1]
        self.assertGreater(min(point[1] for point in travel), -0.05)
        report = analyze(_moves_to_gcode(routed))
        self.assertEqual(report["totals"]["perimeter_crossings"], 0)
        self.assertEqual(report["totals"]["inner_crossings"], 0)
        edges, _vertices = native_orthotic._printed_wall_edges(moves, "outer")
        self.assertTrue(native_orthotic._path_hits_grid([(25.0, 0.09), (5.0, 0.09)], native_orthotic._PrintedEdgeGrid(edges)))
        self.assertFalse(native_orthotic._path_hits_grid(travel, native_orthotic._PrintedEdgeGrid(edges)))


class RealisticLeaderFixture(unittest.TestCase):
    """Two toe leaders and an engraved TEST, both feet, flags on and off."""

    @classmethod
    def setUpClass(cls):
        import native_orthotic
        from check_travel_wall_crossings import analyze, apply_production_flags

        apply_production_flags()
        cls.rows = {}
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            for foot in ("left", "right"):
                mesh = tmp / f"{foot}.stl"
                _realistic_mesh(foot, mesh)
                for flags in (False, True):
                    name = f"{foot}-{'on' if flags else 'off'}"
                    _set_new_flags(flags)
                    started = time.perf_counter()
                    text, report = native_orthotic.slice_stl(mesh, x_offset=0.0, material="apex_light")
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
                        "r15": _g1_e_count(text, "E-1.5"),
                        "r05": _g1_e_count(text, "E-0.5"),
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

    def test_flags_on_has_no_wall_crossing_and_keeps_extrusion(self):
        for foot in ("left", "right"):
            off = self.rows[f"{foot}-off"]
            on = self.rows[f"{foot}-on"]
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
            self.assertTrue(on["report"]["ok"])
            self.assertTrue(off["report"]["ok"])
            self.assertEqual(on["report"]["outside_segments"], 0)
            self.assertEqual(off["report"]["outside_segments"], 0)
            self.assertIn("print_direction = toe_first", on["text"])


class ExistingIslandRightFoot(unittest.TestCase):
    """The sample plus one toe box and one belt island, on the right foot.

    The left foot is ApexLightIslandSlice. The boxes sit past that placed mesh.
    """

    @classmethod
    def setUpClass(cls):
        from server.chains.apex_core import prepare_belt_stl
        import native_orthotic
        from check_travel_wall_crossings import analyze, apply_production_flags

        apply_production_flags()
        cls.rows = {}
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            for foot in ("right",):
                src = tmp / f"{foot}-src.stl"
                if foot == "right":
                    _y_mirror(SAMPLE, src)
                else:
                    src.write_bytes(SAMPLE.read_bytes())
                placed_src, _meta = prepare_belt_stl(src)
                placed = tmp / f"{foot}-placed.stl"
                placed.write_bytes(placed_src.read_bytes())
                island = tmp / f"{foot}-island.stl"
                _append_boxes(placed, island, (LEADER_BOX, NAME_BOX))
                for flags in (False, True):
                    name = f"{foot}-{'on' if flags else 'off'}"
                    _set_new_flags(flags)
                    started = time.perf_counter()
                    text, report = native_orthotic.slice_stl(island, x_offset=0.0, material="apex_light")
                    elapsed = time.perf_counter() - started
                    wall = analyze(text)
                    stats = _travel_stats(text)
                    cls.rows[name] = {
                        "report": report,
                        "wall": wall,
                        "elapsed": elapsed,
                        "stats": stats,
                        "fp": _extrusion_fp(text),
                        "first": _first_extrusion(text),
                        "r15": _g1_e_count(text, "E-1.5"),
                        "r05": _g1_e_count(text, "E-0.5"),
                        "toe": "print_direction = toe_first" in text,
                    }
                    print(
                        f"island-{name} {elapsed:.2f}s outer={wall['totals']['perimeter_crossings']} "
                        f"inner={wall['totals']['inner_crossings']} r15={cls.rows[name]['r15']} "
                        f"r05={cls.rows[name]['r05']} travels={stats['travels']} "
                        f"travel_mm={stats['travel_mm']:.1f} fp={cls.rows[name]['fp'][:12]} "
                        f"first={cls.rows[name]['first']}",
                        flush=True,
                    )
        _clear_new_flags()

    def test_right_foot_flags_on_clears_the_walls_and_keeps_extrusion(self):
        for foot in ("right",):
            off = self.rows[f"{foot}-off"]
            on = self.rows[f"{foot}-on"]
            self.assertGreater(off["wall"]["totals"]["perimeter_crossings"], 0)
            self.assertEqual(on["wall"]["totals"]["perimeter_crossings"], 0)
            self.assertEqual(on["wall"]["totals"]["inner_crossings"], 0)
            self.assertEqual(on["fp"], off["fp"])
            self.assertEqual(on["first"], off["first"])
            self.assertIn("Y0.090", on["first"])
            self.assertIn("F600", on["first"])
            self.assertEqual(on["stats"]["zhop"], 0)
            self.assertTrue(on["toe"])
            self.assertTrue(on["report"]["ok"])
            self.assertEqual(on["report"]["outside_segments"], 0)
            self.assertLess(on["r15"], off["r15"])
