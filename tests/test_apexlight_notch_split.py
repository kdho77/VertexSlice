"""ApexLight travels around an outer-edge notch that splits the inner wall.

The fixture loops are a de-identified rectangular notch in belt-frame
millimetres. The synthetic foot is generated here. No patient mesh.
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

import numpy as np

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "validation"))
sys.path.insert(0, str(REPO / "experiments" / "native_slicer_handoff" / "engine"))
sys.path.insert(0, str(REPO / "scripts" / "g2b_heelmod"))

FIXTURE = REPO / "tests" / "data" / "apexlight_notch_fixture.json"


def _set_flags(on: bool) -> None:
    os.environ["VERTEXSLICE_APEXLIGHT_ZERO_CROSS"] = "1" if on else "0"
    os.environ["VERTEXSLICE_APEXLIGHT_SELECTIVE_RETRACT"] = "1" if on else "0"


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
        body = line.split(";", 1)[0].strip()
        if not body.startswith("G1"):
            continue
        words = body.split()
        e_word = next((word for word in words if word.startswith("E")), None)
        if e_word is None:
            continue
        try:
            if float(e_word[1:]) > 0 and any(word.startswith("X") for word in words):
                return body
        except ValueError:
            continue
    return ""


def _zhop(text: str) -> int:
    count = 0
    for line in text.splitlines():
        if line.startswith("G1 ") and " Z" in line and (" X" in line or " Y" in line):
            count += 1
    return count


def _moves_to_gcode(moves) -> str:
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


def _layer_moves(layer):
    moves = []
    for loop in layer["loops"]:
        kind = "outer" if loop["type"] == "Outer wall" else "inner"
        pts = [tuple(point) for point in loop["pts"]]
        moves.append((kind, pts, 1.0, 10.0, None))
    start, end = layer["travel"]
    moves.append(("travel", [tuple(start), tuple(end)], 0.0, 0.0, "unrouted"))
    return moves


def _write_notched_foot(path: Path) -> None:
    """A long asymmetric section with a belt-edge notch near the heel.

    The toe is a short bead so the first layers are not a sparse bottom shell.
    The arch is taller on one side so the handedness check can name the foot.
    The heel notch is 4 mm deep and about 12 mm wide.
    """
    from constants import SQRT2
    from meshio import write_binary_stl

    def part_point(mx, my, plane):
        placed_z = my / SQRT2
        return (float(mx), float(plane - placed_z), float(placed_z))

    def section(x0, x1, y_left, y_right, notch_d):
        span = x1 - x0
        nx0 = x0 + 0.38 * span
        nx1 = nx0 + min(12.0, 0.22 * span)
        return [
            (x0, 0.0),
            (nx0, 0.0),
            (nx0, notch_d),
            (nx1, notch_d),
            (nx1, 0.0),
            (x1, 0.0),
            (x1, y_right),
            (x0, y_left),
        ]

    def lerp(left, right, t):
        return [
            (left[i][0] * (1 - t) + right[i][0] * t, left[i][1] * (1 - t) + right[i][1] * t)
            for i in range(len(left))
        ]

    keys = [
        (2.0, section(140, 152, 1.8, 1.8, 0.05)),
        (7.0, section(140, 152, 1.8, 1.8, 0.05)),
        (18.0, section(118, 168, 8.0, 11.0, 0.4)),
        (48.0, section(105, 178, 11.0, 14.0, 0.5)),
        (72.0, section(100, 182, 8.0, 30.0, 1.5)),
        (100.0, section(96, 184, 16.0, 22.0, 4.0)),
        (116.0, section(100, 180, 18.0, 24.0, 4.0)),
    ]
    stations = []
    plane = 2.0
    while plane <= 116.0 + 1e-6:
        for (c0, p0), (c1, p1) in zip(keys, keys[1:]):
            if c0 - 1e-6 <= plane <= c1 + 1e-6:
                span = c1 - c0
                t = 0.0 if span < 1e-9 else (plane - c0) / span
                stations.append((plane, lerp(p0, p1, max(0.0, min(1.0, t)))))
                break
        plane += 5.0
    tris = []
    for (c0, p0), (c1, p1) in zip(stations, stations[1:]):
        count = len(p0)
        for index in range(count):
            a = part_point(*p0[index], c0)
            b = part_point(*p0[(index + 1) % count], c0)
            c = part_point(*p1[(index + 1) % count], c1)
            d = part_point(*p1[index], c1)
            tris.append((a, b, c))
            tris.append((a, c, d))
    for c, poly, flip in (
        (stations[0][0], stations[0][1], True),
        (stations[-1][0], stations[-1][1], False),
    ):
        cx = sum(point[0] for point in poly) / len(poly)
        cy = sum(point[1] for point in poly) / len(poly)
        center = part_point(cx, cy, c)
        count = len(poly)
        for index in range(count):
            a = part_point(*poly[index], c)
            b = part_point(*poly[(index + 1) % count], c)
            tris.append((center, b, a) if flip else (center, a, b))
    write_binary_stl(path, np.asarray(tris, dtype=np.float64), "synthetic notched foot")


class NotchWallRoute(unittest.TestCase):
    """The straight chord crosses a wall. The routed travel does not."""

    @classmethod
    def setUpClass(cls):
        cls.fixture = json.loads(FIXTURE.read_text())

    def _route(self, layer, extra_outer=None):
        from shapely.geometry import Polygon

        import native_orthotic
        from check_travel_wall_crossings import analyze

        moves = _layer_moves(layer)
        if extra_outer is not None:
            moves.insert(1, ("outer", extra_outer, 1.0, 10.0, None))
        outer = next(item[1] for item in moves if item[0] == "outer")
        zone = Polygon(outer)
        routed = native_orthotic._enforce_apexlight_zero_cross(
            moves, {"index": 398, "c": layer["z"]}, zone
        )
        straight = analyze(_moves_to_gcode(moves))
        after = analyze(_moves_to_gcode(routed))
        return moves, routed, straight, after

    def test_split_inner_chord_is_rejected_and_the_route_is_not(self):
        for name in ("foot_a", "foot_b"):
            layer = next(iter(self.fixture[name].values()))
            moves, routed, straight, after = self._route(layer)
            self.assertGreater(straight["totals"]["perimeter_crossings"] + straight["totals"]["inner_crossings"], 0, name)
            self.assertEqual(after["totals"]["perimeter_crossings"], 0, name)
            self.assertEqual(after["totals"]["inner_crossings"], 0, name)
            walls_before = [item for item in moves if item[0] != "travel"]
            walls_after = [item for item in routed if item[0] != "travel"]
            self.assertEqual(walls_after, walls_before, name)
            travel = next(item for item in routed if item[0] == "travel")
            start, end = layer["travel"]
            self.assertEqual(travel[1][0], tuple(start))
            self.assertEqual(travel[1][-1], tuple(end))
            self.assertNotEqual(travel[4], "fallback", name)

    def test_clear_travel_is_unchanged(self):
        import native_orthotic

        layer = next(iter(self.fixture["foot_b"].values()))
        moves = _layer_moves(layer)
        moves[-1] = ("travel", [(112.0, 2.0), (114.0, 2.4)], 0.0, 0.0, "inside")
        routed = native_orthotic._enforce_apexlight_zero_cross(moves, {"index": 1, "c": 1.0}, None)
        travel = next(item for item in routed if item[0] == "travel")
        self.assertEqual(travel[1], [(112.0, 2.0), (114.0, 2.4)])
        self.assertEqual(travel[4], "inside")

    def test_sealed_mouth_does_not_fail_the_slice(self):
        """A barrier across the belt mouth used to raise travel_wall_crossing.

        No wall-free path stays inside the outline, so the flags-off chord is
        kept. The function returns it instead of raising. The chord is still
        outside the outline, so the incoming ``unrouted`` tag stays
        ``unrouted`` and travel_inside cannot report unrouted=0. Emit still
        retracts: with no layer plan the selective rule treats it as leaving
        the footprint.
        """
        import native_orthotic

        layer = next(iter(self.fixture["foot_b"].values()))
        barrier = [(120.0, 0.0), (150.0, 0.0), (150.0, 0.02), (120.0, 0.02), (120.0, 0.0)]
        _moves, routed, _straight, after = self._route(layer, extra_outer=barrier)
        travel = next(item for item in routed if item[0] == "travel")
        self.assertEqual(travel[4], "unrouted")
        self.assertGreater(after["totals"]["perimeter_crossings"] + after["totals"]["inner_crossings"], 0)
        out = native_orthotic._Out()
        out.selective_retract = True
        out.retract_mm = 1.5
        out.travel(travel[1], travel[4])
        self.assertIn("G1 E-1.5 F1800", out.lines)
        self.assertIn("G1 E1.50 F1800", out.lines)


class SyntheticNotchFoot(unittest.TestCase):
    """Server-side slice of a generated foot with a heel-edge notch."""

    @classmethod
    def setUpClass(cls):
        import native_orthotic
        from check_travel_wall_crossings import analyze, apply_production_flags

        apply_production_flags()
        cls.rows = {}
        with tempfile.TemporaryDirectory() as tmp:
            mesh = Path(tmp) / "notch-foot.stl"
            _write_notched_foot(mesh)
            for flags in (False, True):
                _set_flags(flags)
                started = time.perf_counter()
                text, report = native_orthotic.slice_stl(mesh, x_offset=0.0, material="apex_light")
                elapsed = time.perf_counter() - started
                name = "on" if flags else "off"
                wall = analyze(text)
                cls.rows[name] = {
                    "text": text,
                    "report": report,
                    "wall": wall,
                    "elapsed": elapsed,
                    "fp": _extrusion_fp(text),
                    "first": _first_extrusion(text),
                    "r15": text.count("G1 E-1.5 F1800"),
                    "r05": text.count("G1 E-0.5 F1800"),
                }
                print(
                    f"notch-foot-{name} {elapsed:.2f}s "
                    f"outer={wall['totals']['perimeter_crossings']} "
                    f"inner={wall['totals']['inner_crossings']} "
                    f"r15={cls.rows[name]['r15']} r05={cls.rows[name]['r05']} "
                    f"first={cls.rows[name]['first']}",
                    flush=True,
                )
        os.environ.pop("VERTEXSLICE_ZERO_CROSS", None)
        os.environ.pop("VERTEXSLICE_APEXLIGHT_ZERO_CROSS", None)
        os.environ.pop("VERTEXSLICE_SELECTIVE_RETRACT", None)
        os.environ.pop("VERTEXSLICE_APEXLIGHT_SELECTIVE_RETRACT", None)

    def test_flags_on_passes_and_crosses_nothing(self):
        on = self.rows["on"]
        off = self.rows["off"]
        self.assertTrue(on["report"]["ok"])
        self.assertTrue(off["report"]["ok"])
        self.assertEqual(on["report"]["outside_segments"], 0)
        self.assertEqual(off["report"]["outside_segments"], 0)
        self.assertEqual(on["wall"]["totals"]["perimeter_crossings"], 0)
        self.assertEqual(on["wall"]["totals"]["inner_crossings"], 0)
        self.assertEqual(on["fp"], off["fp"])
        self.assertEqual(on["first"], off["first"])
        self.assertIn("Y0.090", on["first"])
        self.assertIn("F600", on["first"])
        self.assertEqual(_zhop(on["text"]), 0)
        self.assertEqual(_zhop(off["text"]), 0)
        self.assertIn("print_direction = toe_first", on["text"])
        self.assertIn("leader = cad mesh only", on["text"])
        direction = next(item for item in on["report"]["checks"] if item["check"] == "print_direction")
        self.assertTrue(direction["ok"])
        self.assertLess(on["r15"], off["r15"])


if __name__ == "__main__":
    unittest.main()
