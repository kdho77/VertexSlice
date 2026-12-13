"""Layer-entry travels that step outside the previous outline.

The next seam can sit more than 0.6 mm outside the previous section. The
whole chord then fails on both layers: on the new one the nozzle starts
outside the rim, and on the previous one the seam itself is past the rim.
Widening the 0.6 mm pad does not fix that. The handoff is split on the two
outlines.

Every fixture here is synthetic. No patient geometry.
"""
from __future__ import annotations

import math
import os
import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "validation"))
sys.path.insert(0, str(REPO / "experiments" / "native_slicer_handoff" / "engine"))
sys.path.insert(0, str(REPO / "scripts" / "g2b_heelmod"))


def _plan(poly):
    return {
        "material": poly,
        "outers": [],
        "inners": [],
        "walls": [],
        "infill": [],
        "sparse": False,
    }


def _segments_outside(zone, paths):
    """``motion_defects`` for one layer of travels. Same ``segments_outside`` token."""
    from native_validate import motion_defects

    lines = [";LAYER_CHANGE", ";Z:1.000"]
    for path in paths:
        for x, y in path:
            lines.append(f"G1 X{x:.3f} Y{y:.3f} F12720")
    text = "\n".join(lines) + "\n"
    return motion_defects(text, [zone], [None], island_hops=True)


def _split_entry(start, end, prev_poly, new_poly):
    import native_orthotic

    split = native_orthotic._park_offbelt_entry(
        start, end, [], _plan(prev_poly), next_plan=_plan(new_poly)
    )
    return split


def _assert_both_inside(test, prev_poly, new_poly, prefix, suffix):
    import native_orthotic

    prev_zone, prev_prep = native_orthotic._layer_zone_prep(_plan(prev_poly))
    new_zone, new_prep = native_orthotic._layer_zone_prep(_plan(new_poly))
    test.assertTrue(native_orthotic._path_stays_in_zone(prefix, prev_zone, prev_prep))
    test.assertTrue(native_orthotic._path_stays_in_zone(suffix, new_zone, new_prep))
    prev_report = _segments_outside(prev_poly, [prefix])
    new_report = _segments_outside(new_poly, [suffix])
    test.assertEqual(prev_report["outside"], 0, prev_report["detail"])
    test.assertEqual(new_report["outside"], 0, new_report["detail"])
    test.assertIn("segments_outside=0", prev_report["detail"])
    test.assertIn("segments_outside=0", new_report["detail"])
    test.assertEqual(prefix[-1], suffix[0])


class LayerEntrySplitTest(unittest.TestCase):
    def test_straight_edge_step_out_stays_inside_both_layers(self):
        """seg_len=2.49 with 1.99 mm of the chord outside the new raw polygon.

        Parking that whole chord on the previous layer still leaves 0.50 mm
        outside the 0.6 mm rim. The split has to put each piece on its own layer.
        """
        from shapely.geometry import LineString, Polygon

        import native_orthotic

        prev = Polygon([(-20.0, 0.0), (1.39, 0.0), (1.39, 20.0), (-20.0, 20.0)])
        new = Polygon([(1.99, 0.0), (30.0, 0.0), (30.0, 20.0), (1.99, 20.0)])
        start = (0.0, 10.0)
        end = (2.49, 10.0)
        chord = LineString([start, end])
        raw = chord.difference(new)
        prev_buf = chord.difference(prev.buffer(0.6))
        self.assertAlmostEqual(chord.length, 2.49, delta=0.005)
        self.assertAlmostEqual(raw.length, 1.99, delta=0.02)
        self.assertAlmostEqual(prev_buf.length, 0.50, delta=0.02)
        self.assertGreater(end[0] - 1.39, 0.6)
        self.assertFalse(native_orthotic._point_near_zone(end, prev))
        before = _segments_outside(new, [[start, end]])
        self.assertGreater(before["outside"], 0, before["detail"])
        self.assertIn("seg_len=2.49", before["detail"])
        self.assertIn("raw_mm=1.99", before["detail"])

        split = _split_entry(start, end, prev, new)
        self.assertIsInstance(split, tuple)
        prefix, suffix = split
        _assert_both_inside(self, prev, new, prefix, suffix)

    def test_angled_and_long_step_outs_stay_inside_both_layers(self):
        from shapely.geometry import LineString, Polygon

        import native_orthotic

        # 3.97 mm chord, not perpendicular to the shared edge.
        prev = Polygon([(0.0, 0.0), (30.0, 0.0), (30.0, 40.0), (0.0, 40.0)])
        new = Polygon([(30.45, 0.0), (70.0, 0.0), (70.0, 40.0), (30.45, 40.0)])
        angle = math.radians(32.0)
        start = (27.40, 10.0)
        end = (start[0] + 3.97 * math.cos(angle), start[1] + 3.97 * math.sin(angle))
        chord = LineString([start, end])
        self.assertAlmostEqual(chord.length, 3.97, delta=0.01)
        self.assertGreater(float(chord.difference(new).length), 0.6)
        self.assertFalse(native_orthotic._point_near_zone(end, prev))
        self.assertGreater(_segments_outside(new, [[start, end]])["outside"], 0)
        split = _split_entry(start, end, prev, new)
        self.assertIsInstance(split, tuple)
        _assert_both_inside(self, prev, new, split[0], split[1])

        # Longer than 4.5 mm, against a slanted edge.
        prev = Polygon([(0.0, 0.0), (20.0, 0.0), (23.0, 20.0), (0.0, 20.0)])
        new = Polygon([(20.7, 0.0), (23.7, 20.0), (50.0, 20.0), (50.0, 0.0)])
        start = (18.5, 8.0)
        end = (24.5, 12.0)
        chord = LineString([start, end])
        self.assertGreater(chord.length, 4.5)
        self.assertFalse(native_orthotic._point_near_zone(end, prev))
        self.assertFalse(prev.intersects(new))
        self.assertGreater(_segments_outside(new, [[start, end]])["outside"], 0)
        split = _split_entry(start, end, prev, new)
        self.assertIsInstance(split, tuple)
        _assert_both_inside(self, prev, new, split[0], split[1])

    def test_out_of_zone_unrouted_is_not_retagged_fallback(self):
        """``_enforce_apexlight_zero_cross`` must not hide an outside chord.

        The travel starts 3 mm past the outline and crosses the only wall.
        No in-zone route exists. The kept tag stays ``unrouted``, so a later
        count cannot report unrouted=0.
        """
        from shapely.geometry import Point, Polygon

        import native_orthotic

        wall = [(0.0, 0.0), (20.0, 0.0), (20.0, 12.0), (0.0, 12.0), (0.0, 0.0)]
        zone = Polygon([(-0.5, -0.5), (20.5, -0.5), (20.5, 12.5), (-0.5, 12.5)])
        start = (-4.0, 6.0)
        end = (10.0, 6.0)
        self.assertGreater(float(Point(start).distance(zone)), 3.0)
        moves = [
            ("outer", wall, 1.0, 35.0, "extrude"),
            ("travel", [start, end], None, 212.0, "unrouted"),
        ]
        updated = native_orthotic._enforce_apexlight_zero_cross(moves, zone=zone)
        travels = [item for item in updated if item[0] == "travel"]
        self.assertEqual(len(travels), 1)
        _kind, pts, _w, _s, tag = travels[0]
        self.assertEqual(tag, "unrouted")
        self.assertEqual(pts[0], start)
        self.assertEqual(pts[-1], end)
        unrouted = sum(1 for item in updated if item[0] == "travel" and item[4] == "unrouted")
        self.assertGreater(unrouted, 0)
        self.assertNotEqual(tag, "fallback")


def _part_point(mx, my, plane):
    from constants import SQRT2

    return (float(mx), float(plane - my / SQRT2), float(my / SQRT2))


def _foot(y0, y1, arch, shift):
    ring = [
        (122.0, y0),
        (174.0, y0),
        (174.0, y1),
        (170.0, y1 + arch),
        (122.0, y1),
    ]
    return [(x + shift, y) for x, y in ring]


def _steep_loft_tris(mirror=False):
    """Foot sole, then a run of sections translated past each other.

    Consecutive steep sections do not overlap. Their 0.6 mm rims still meet,
    which is the handoff the entry split has to use. Synthetic only.
    """
    import numpy as np
    from constants import plane_z

    rows = []
    shift = 0.0
    for index in range(4, 162):
        # The first belt layer stays under the R7 2 mm ceiling. The steep
        # tail, where consecutive sections stop overlapping, is unchanged.
        if index < 36:
            y1 = 1.2
        elif index < 140:
            y1 = 1.2 + 10.0 * (index - 36) / 104.0
        else:
            y1 = 11.2 + 6.0 * min(index - 140, 12) / 12.0
        y0 = 0.0
        arch = 14.0 if 70 <= index <= 105 else 0.0
        if index >= 152:
            y0 = 4.0
            y1 = 16.0
            arch = 0.0
            shift += 52.8
        rows.append((plane_z(index) + 0.20, _foot(y0, y1, arch, shift)))
    tris = []
    for (c0, p0), (c1, p1) in zip(rows, rows[1:]):
        count = len(p0)
        for index in range(count):
            a = _part_point(*p0[index], c0)
            b = _part_point(*p0[(index + 1) % count], c0)
            c = _part_point(*p1[(index + 1) % count], c1)
            d = _part_point(*p1[index], c1)
            tris.append((a, b, c))
            tris.append((a, c, d))
    for plane, ring, flip in ((rows[0][0], rows[0][1], True), (rows[-1][0], rows[-1][1], False)):
        cx = sum(point[0] for point in ring) / len(ring)
        cy = sum(point[1] for point in ring) / len(ring)
        center = _part_point(cx, cy, plane)
        for index in range(len(ring)):
            a = _part_point(*ring[index], plane)
            b = _part_point(*ring[(index + 1) % len(ring)], plane)
            tris.append((center, b, a) if flip else (center, a, b))
    out = np.asarray(tris, dtype=np.float64)
    if mirror:
        # Same belt span as the heel-lift fixture. Winding flips with the mirror.
        out = out.copy()
        out[:, :, 0] = 296.0 - out[:, :, 0]
        out = out[:, [0, 2, 1], :]
    return out


def _positive_extrusion_lines(text):
    """XY moves with a positive relative E. Travels and retracts are excluded."""
    kept = []
    for line in text.splitlines():
        if not line.startswith("G1 ") or "X" not in line or "E" not in line:
            continue
        for word in line.split():
            if word.startswith("E") and float(word[1:]) > 1e-9:
                kept.append(line)
                break
    return kept


def _belt_advance_report(text):
    """Z-only belt advances. A line that also moves X or Y is the v7 crash."""
    advances = []
    monotonic_break = 0
    previous = None
    xy_on_advance = 0
    e_on_advance = 0
    for line in text.splitlines():
        if not line.startswith("G1 "):
            continue
        words = {part[0]: part[1:] for part in line.split()[1:] if part and part[0] in "XYZEF"}
        if "Z" not in words:
            continue
        if "X" in words or "Y" in words:
            xy_on_advance += 1
        if "E" in words:
            e_on_advance += 1
        z_value = float(words["Z"])
        if previous is not None and z_value + 1e-6 < previous:
            monotonic_break += 1
        previous = z_value
        advances.append(z_value)
    return {
        "count": len(advances),
        "xy_on_advance": xy_on_advance,
        "e_on_advance": e_on_advance,
        "monotonic_break": monotonic_break,
    }


def _native_gate(text):
    """Production validate() on a native file. R7, R11, and the bare Z check."""
    import belt_gcode_gate as gate

    validator = gate.GcodeValidator("<synthetic>", text=text)
    fails, _warns = validator.validate()
    found = {rule: (status, message) for status, rule, message in validator.results}
    return validator.slicer, fails, found


class SteepLoftEntryTest(unittest.TestCase):
    def test_nonoverlapping_loft_travel_inside_passes(self):
        import hashlib
        from shapely.ops import unary_union

        from check_travel_wall_crossings import PRODUCTION_FLAGS, analyze, apply_production_flags
        import native_orthotic

        saved = {key: os.environ.get(key) for key in PRODUCTION_FLAGS}
        apply_production_flags()
        try:
            tris = _steep_loft_tris()
            sections = native_orthotic.sections_of(tris, 0.0)
            separated = 0
            farthest = 0.0
            for left, right in zip(sections, sections[1:]):
                gap = float(unary_union(left["polys"]).distance(unary_union(right["polys"])))
                farthest = max(farthest, gap)
                if gap > 0.05:
                    separated += 1
                    self.assertLess(gap, 1.2, "rims must still meet so a handoff exists")
            self.assertGreater(separated, 0)
            self.assertGreater(farthest, 0.2)

            cases = (
                ("apex_core", False, "LEFT"),
                ("apex_core", True, "RIGHT"),
                ("apex_light", False, "LEFT"),
                ("apex_light", True, "RIGHT"),
                ("apex_forge", False, "LEFT"),
                ("apex_forge", True, "RIGHT"),
                ("apex_bounce", False, "LEFT"),
                ("apex_bounce", True, "RIGHT"),
            )
            extrusion_with_split = None
            travel_counts = []
            for material, mirror, foot in cases:
                mesh = tris if not mirror else _steep_loft_tris(mirror=True)
                text, report = native_orthotic.build_gcode(
                    mesh, density_percent=20, material=material
                )
                travel = next(item for item in report["checks"] if item["check"] == "travel_inside")
                self.assertTrue(travel["ok"], f"{material} {foot} {travel['detail']}")
                self.assertIn("segments_outside=0", travel["detail"])
                self.assertIn("unrouted=0", travel["detail"])
                self.assertEqual(report["outside_segments"], 0, material)
                self.assertEqual(report["foot"], foot, material)
                self.assertIn(";LAYER_CHANGE", text)
                walls = analyze(text)
                self.assertEqual(
                    walls["totals"]["perimeter_crossings"],
                    0,
                    f"{material} {foot} perimeter crossings",
                )
                self.assertEqual(
                    walls["totals"]["inner_crossings"],
                    0,
                    f"{material} {foot} inner crossings",
                )
                belt = _belt_advance_report(text)
                self.assertGreater(belt["count"], 0, material)
                self.assertEqual(belt["xy_on_advance"], 0, material)
                self.assertEqual(belt["e_on_advance"], 0, material)
                self.assertEqual(belt["monotonic_break"], 0, material)
                import belt_gcode_gate as gate
                from constants import LAYER_STEP

                self.assertEqual(gate.FIRST_LAYER_Y_MAX, 2.0)
                self.assertEqual(gate.Y_GANTRY_MIN, -0.05)
                self.assertEqual(gate.MAX_Z_ONLY_MOVES, 0)
                self.assertAlmostEqual(gate.NATIVE_BELT_Z_STEP, LAYER_STEP, places=12)
                slicer, fails, gates = _native_gate(text)
                self.assertEqual(slicer, "vertexslice", material)
                self.assertNotIn("SLICER-SKIP", gates)
                self.assertEqual(fails, [], f"{material} {foot} {fails}")
                self.assertEqual(gates["R7-1ST-Y"][0], "OK", gates["R7-1ST-Y"][1])
                self.assertEqual(gates["R11-GANTRY"][0], "OK", gates["R11-GANTRY"][1])
                self.assertEqual(gates["NATIVE-Z-BELT"][0], "OK", gates["NATIVE-Z-BELT"][1])
                # Complete emitted travels, graded without the router's predicate.
                crossed = _emitted_travel_crossings(text)
                interior = [hit for hit in crossed["hits"] if hit[0] == "interior"]
                vertex = [hit for hit in crossed["hits"] if hit[0] == "vertex"]
                # Open crossings are still rejected by the router. A travel that
                # only touches a wall vertex and leaves on the other side is
                # counted here; the endpoint test does not see it.
                self.assertEqual(interior, [], f"{material} {foot} {interior[:3]}")
                self.assertGreater(crossed["travel_moves"], 0, f"{material} {foot}")
                travel_counts.append(
                    (material, foot, crossed["travel_moves"], len(vertex))
                )
                print(
                    f"TRAVEL_MOVES {material} {foot} moves={crossed['travel_moves']} "
                    f"vertex_hits={len(vertex)} interior_hits=0",
                    flush=True,
                )
                if material == "apex_core" and foot == "LEFT":
                    injected, edge = _inject_crossing_after_wall(text)
                    found = _emitted_travel_crossings(injected)
                    self.assertGreater(found["travel_moves"], crossed["travel_moves"])
                    self.assertTrue(
                        any(hit[0] == "interior" and _same_edge(hit[3], edge) for hit in found["hits"]),
                        found["hits"][:4],
                    )
                    early = _inject_crossing_before_wall(text)
                    early_hits = _emitted_travel_crossings(early)["hits"]
                    self.assertFalse(
                        any(hit[0] == "interior" and _same_edge(hit[3], edge) for hit in early_hits),
                        early_hits[:4],
                    )
                    extrusion_with_split = hashlib.sha256(
                        "\n".join(_positive_extrusion_lines(text)).encode()
                    ).hexdigest()

            # The split may change travels. It must not change extrusion.
            real_split = native_orthotic._split_layer_entry_handoff
            native_orthotic._split_layer_entry_handoff = lambda *args, **kwargs: None
            saved_validate = native_orthotic._validate
            native_orthotic._validate = lambda *args, **kwargs: {
                "checks": [],
                "layers": 0,
                "foot": "LEFT",
                "leaders": 0,
                "outside_segments": 0,
                "ok": True,
            }
            try:
                bare, _report = native_orthotic.build_gcode(
                    tris, density_percent=20, material="apex_core"
                )
            finally:
                native_orthotic._split_layer_entry_handoff = real_split
                native_orthotic._validate = saved_validate
            bare_hash = hashlib.sha256(
                "\n".join(_positive_extrusion_lines(bare)).encode()
            ).hexdigest()
            self.assertEqual(extrusion_with_split, bare_hash)
        finally:
            for key, old in saved.items():
                if old is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = old


def _same_edge(left, right):
    return all(abs(a - b) <= 1e-6 for a, b in zip(left, right))


def _first_printed_wall(text):
    """Line index and segment of the first long outer or inner extrusion."""
    pen = None
    absolute = True
    e_pos = 0.0
    feature = ""
    for index, raw in enumerate(text.splitlines()):
        stripped = raw.strip()
        if stripped.startswith(";TYPE:"):
            feature = stripped.split(":", 1)[1].strip().lower()
            continue
        body = raw.split(";", 1)[0].strip()
        if not body:
            continue
        head = _command_head(body)
        if head == "M82":
            absolute = True
            continue
        if head == "M83":
            absolute = False
            continue
        if head == "G92":
            words = _xy_words(body)
            if "E" in words:
                e_pos = words["E"]
            continue
        if head not in ("G0", "G1", "G00", "G01"):
            continue
        words = _xy_words(body)
        delta, e_pos = _extrusion_delta(words, absolute, e_pos)
        if "X" not in words and "Y" not in words:
            continue
        nxt = (
            words.get("X", pen[0] if pen else 0.0),
            words.get("Y", pen[1] if pen else 0.0),
        )
        if pen is None:
            pen = nxt
            continue
        if pen != nxt and delta > 1e-9 and feature in ("outer wall", "inner wall"):
            if math.hypot(nxt[0] - pen[0], nxt[1] - pen[1]) > 1.0:
                return index, (pen[0], pen[1], nxt[0], nxt[1])
        pen = nxt
    raise AssertionError("emitted gcode has no printed wall")


def _crossing_lines(edge):
    x0, y0, x1, y1 = edge
    length = math.hypot(x1 - x0, y1 - y0)
    nx, ny = -(y1 - y0) / length, (x1 - x0) / length
    mx, my = (x0 + x1) / 2.0, (y0 + y1) / 2.0
    ax, ay = mx + nx * 3.0, my + ny * 3.0
    bx, by = mx - nx * 3.0, my - ny * 3.0
    return [
        "G1 X%.3f Y%.3f F12720" % (ax, ay),
        "G1 X%.3f Y%.3f F12720" % (bx, by),
    ]


def _inject_crossing_after_wall(text):
    """A non-extruding XY chord through a wall build_gcode already extruded."""
    index, edge = _first_printed_wall(text)
    rows = text.splitlines()
    rows[index + 1 : index + 1] = _crossing_lines(edge)
    return "\n".join(rows) + "\n", edge


def _inject_crossing_before_wall(text):
    """The same chord placed before that wall has been extruded."""
    index, edge = _first_printed_wall(text)
    rows = text.splitlines()
    rows[index:index] = _crossing_lines(edge)
    return "\n".join(rows) + "\n"


def _xy_words(body):
    words = {}
    for part in body.split()[1:]:
        if part and part[0] in "XYZE":
            words[part[0]] = float(part[1:])
    return words


def _orient_test(ax, ay, bx, by, cx, cy):
    """Test-local orientation. Not the router's crossing predicate."""
    return (bx - ax) * (cy - ay) - (by - ay) * (cx - ax)


def _open_segments_cross(ax, ay, bx, by, cx, cy, dx, dy):
    """Proper intersection of the open segments. Shared endpoints are not hits."""
    o1 = _orient_test(ax, ay, bx, by, cx, cy)
    o2 = _orient_test(ax, ay, bx, by, dx, dy)
    o3 = _orient_test(cx, cy, dx, dy, ax, ay)
    o4 = _orient_test(cx, cy, dx, dy, bx, by)
    eps = 1e-9
    if abs(o1) <= eps or abs(o2) <= eps or abs(o3) <= eps or abs(o4) <= eps:
        return False
    return o1 * o2 < 0.0 and o3 * o4 < 0.0


def _command_head(body):
    return body.split(None, 1)[0].upper()


def _extrusion_delta(words, absolute, e_pos):
    """Filament advance for one move. M82 compares with the absolute position.

    M83 uses the E word itself. A missing E word advances nothing. G92 is not
    a move; the caller stores that E word as the new absolute position.
    """
    if "E" not in words:
        return 0.0, e_pos
    if absolute:
        delta = words["E"] - e_pos
        return delta, words["E"]
    return words["E"], e_pos + words["E"]


def _emitted_travel_crossings(text):
    """Crossings of emitted non-extruding XY moves against walls already printed.

    Production ``travel()`` does not write ``;TYPE:Travel``. A travel is an
    XY move whose filament does not advance, in M82 or M83, after G92 E.
    A wall counts only after its extruding move, and only on the current
    layer. A wall that appears later in the file has not been printed yet.
    """
    hits = []
    travel_moves = 0
    walls = []
    travel = []
    feature = ""
    pen = None
    absolute = True
    e_pos = 0.0

    def note_segment(start, end):
        for edge in walls:
            if _open_segments_cross(start[0], start[1], end[0], end[1], *edge):
                hits.append(("interior", start, end, edge))

    def note_vertex():
        if len(travel) < 3:
            return
        vx, vy = travel[-2]
        px, py = travel[-3]
        qx, qy = travel[-1]
        for ex0, ey0, ex1, ey1 in walls:
            on_start = abs(vx - ex0) <= 6e-4 and abs(vy - ey0) <= 6e-4
            on_end = abs(vx - ex1) <= 6e-4 and abs(vy - ey1) <= 6e-4
            if not on_start and not on_end:
                continue
            side_in = _orient_test(ex0, ey0, ex1, ey1, px, py)
            side_out = _orient_test(ex0, ey0, ex1, ey1, qx, qy)
            span = math.hypot(ex1 - ex0, ey1 - ey0)
            tol = 1e-6 * max(span, 1.0)
            if side_in * side_out < 0.0 and abs(side_in) > tol and abs(side_out) > tol:
                hits.append(("vertex", (vx, vy), (ex0, ey0, ex1, ey1)))

    for raw in text.splitlines():
        stripped = raw.strip()
        if stripped.startswith(";LAYER_CHANGE"):
            travel = []
            walls = []
            continue
        if stripped.startswith(";TYPE:"):
            feature = stripped.split(":", 1)[1].strip().lower()
            continue
        body = raw.split(";", 1)[0].strip()
        if not body:
            continue
        head = _command_head(body)
        if head == "M82":
            absolute = True
            continue
        if head == "M83":
            absolute = False
            continue
        if head == "G92":
            words = _xy_words(body)
            if "E" in words:
                e_pos = words["E"]
            if pen is not None and ("X" in words or "Y" in words):
                pen = (words.get("X", pen[0]), words.get("Y", pen[1]))
                travel = []
            elif pen is None and ("X" in words or "Y" in words):
                pen = (words.get("X", 0.0), words.get("Y", 0.0))
            continue
        if head not in ("G0", "G1", "G00", "G01"):
            continue
        words = _xy_words(body)
        delta, e_pos = _extrusion_delta(words, absolute, e_pos)
        extruding = delta > 1e-9
        if "X" not in words and "Y" not in words:
            continue
        nxt = (
            words.get("X", pen[0] if pen else 0.0),
            words.get("Y", pen[1] if pen else 0.0),
        )
        if pen is None:
            pen = nxt
            continue
        if pen == nxt:
            continue
        if extruding and feature in ("outer wall", "inner wall"):
            travel = []
            walls.append((pen[0], pen[1], nxt[0], nxt[1]))
        elif not extruding:
            if not travel or travel[-1] != pen:
                travel.append(pen)
            travel.append(nxt)
            travel_moves += 1
            note_segment(pen, nxt)
            note_vertex()
        else:
            travel = []
        pen = nxt
    return {"hits": hits, "travel_moves": travel_moves}


def _wall_gcode(wall, travel):
    """One outer wall plus one travel, in the form the crossing grader reads."""
    lines = [";LAYER_CHANGE", ";Z:1.000", ";TYPE:Outer wall", "G1 X%.3f Y%.3f" % wall[0]]
    for point in wall[1:]:
        lines.append("G1 X%.3f Y%.3f E0.050" % point)
    lines.append(";TYPE:Travel")
    for point in travel:
        lines.append("G1 X%.3f Y%.3f" % point)
    return "\n".join(lines) + "\n"


class WallCrossingAndRimTest(unittest.TestCase):
    def test_wall_crossing_fallback_is_not_interior(self):
        """A chord that cuts a bead is not returned, and is not tagged interior.

        The straight move stays inside the 0.6 mm rim and crosses one printed
        edge whose vertices lie outside that rim, so a door stop cannot land
        inside the outline. The old fallback would have returned that chord.
        """
        from shapely.geometry import Polygon, box

        import native_orthotic

        zone = box(0.0, 0.0, 20.0, 20.0)
        _zone, prep = native_orthotic._layer_zone_prep(_plan(zone))
        wall = [("outer", [(10.0, -30.0), (10.0, 50.0)], 1.0, 10.0, "extrude")]
        grid = native_orthotic._previous_wall_grid(wall)
        start = (5.0, 10.0)
        goal = (15.0, 10.0)
        straight = [start, goal]
        self.assertTrue(native_orthotic._path_hits_grid(straight, grid))
        self.assertTrue(native_orthotic._path_stays_in_zone(straight, zone, prep))
        routed = native_orthotic._route_within_rim(start, goal, zone, prep, grid)
        self.assertIsNone(routed)

        # A handoff past the 0.30 mm footprint retracts. No wall is crossed.
        prev = Polygon([(0.0, 0.0), (30.0, 0.0), (30.0, 20.0), (0.0, 20.0)])
        new = Polygon([(30.8, 0.0), (60.0, 0.0), (60.0, 20.0), (30.8, 20.0)])
        split = native_orthotic._park_offbelt_entry(
            (20.0, 10.0), (32.0, 10.0), [], _plan(prev), next_plan=_plan(new), next_moves=[]
        )
        self.assertIsInstance(split, tuple)
        prefix, suffix = split
        _assert_both_inside(self, prev, new, prefix, suffix)
        out = native_orthotic._Out()
        out.selective_retract = True
        out.retract_mm = 1.5
        out.layer_plan = _plan(prev)
        out.x, out.y = prefix[0]
        out.travel(prefix, "interior")
        self.assertTrue(
            any(line.startswith("G1 E-") for line in out.lines),
            out.lines,
        )
        inside = native_orthotic._Out()
        inside.selective_retract = True
        inside.retract_mm = 1.5
        inside.layer_plan = _plan(prev)
        inside.x, inside.y = (5.0, 10.0)
        inside.travel([(5.0, 10.0), (8.0, 10.0)], "interior")
        self.assertFalse(any(line.startswith("G1 E-") for line in inside.lines))

    def test_through_vertex_is_rejected_and_same_side_touch_is_kept(self):
        """A door on a printed vertex still crosses the wall.

        Each half ends on the vertex, so the router's endpoint-excluding
        predicate misses it. The emitted polyline is graded on its own.
        """
        from shapely.geometry import box

        import native_orthotic

        zone = box(0.0, 0.0, 20.0, 20.0)
        _zone, prep = native_orthotic._layer_zone_prep(_plan(zone))
        wall = [("outer", [(10.0, 0.0), (10.0, 20.0)], 1.0, 10.0, "extrude")]
        grid = native_orthotic._previous_wall_grid(wall)
        start = (8.0, 10.0)
        goal = (12.0, 10.0)
        door = [(8.0, 10.0), (10.0, 0.0), (12.0, 10.0)]
        self.assertFalse(native_orthotic._path_hits_grid(door, grid))
        self.assertTrue(native_orthotic._changes_wall_side(door, grid))
        # Layer-entry asks the door helper to refuse a side change. Other
        # routers keep the default, which only satisfies the half-segment test.
        self.assertIsNone(
            native_orthotic._split_on_printed_edges(
                start, goal, grid, zone, prep, reject_side_change=True
            )
        )
        doored = native_orthotic._split_on_printed_edges(start, goal, grid, zone, prep)
        if doored is not None:
            self.assertTrue(native_orthotic._changes_wall_side(doored, grid))
        self.assertIsNone(native_orthotic._route_within_rim(start, goal, zone, prep, grid))
        emitted = _wall_gcode([(10.0, 0.0), (10.0, 20.0)], door)
        hits = _emitted_travel_crossings(emitted)["hits"]
        self.assertTrue(any(hit[0] == "vertex" for hit in hits), hits)
        same = [(8.0, 5.0), (10.0, 0.0), (8.0, 12.0)]
        self.assertFalse(native_orthotic._changes_wall_side(same, grid))
        same_hits = _emitted_travel_crossings(_wall_gcode([(10.0, 0.0), (10.0, 20.0)], same))
        self.assertEqual(same_hits["hits"], [])
        # The straight chord crosses the wall interior. The emitted grader
        # sees that without asking the router.
        chord_hits = _emitted_travel_crossings(
            _wall_gcode([(10.0, 0.0), (10.0, 20.0)], [start, goal])
        )["hits"]
        self.assertTrue(any(hit[0] == "interior" for hit in chord_hits), chord_hits)

    def test_extrusion_mode_and_future_wall(self):
        """Travels are non-extruding XY moves. A later wall is not a hit.

        M82 repeats the same E word and does not extrude. M83 treats a
        positive E word as extrusion. G92 E restarts the absolute position.
        None of these lines carry ``;TYPE:Travel``.
        """
        absolute = "\n".join(
            [
                "M82",
                "G92 E0",
                ";LAYER_CHANGE",
                ";TYPE:Outer wall",
                "G1 X0.000 Y0.000",
                "G1 X0.000 Y10.000 E1.00000",
                "G1 X-2.000 Y5.000 E1.00000",
                "G1 X2.000 Y5.000 E1.00000",
            ]
        )
        found = _emitted_travel_crossings(absolute)
        self.assertGreater(found["travel_moves"], 0)
        self.assertTrue(any(hit[0] == "interior" for hit in found["hits"]), found["hits"])

        reset = "\n".join(
            [
                "M82",
                "G92 E0",
                ";LAYER_CHANGE",
                ";TYPE:Outer wall",
                "G1 X0.000 Y0.000",
                "G1 X0.000 Y10.000 E1.00000",
                "G92 E0",
                "G1 X0.000 Y20.000 E0.50000",
            ]
        )
        after_reset = _emitted_travel_crossings(reset)
        self.assertEqual(after_reset["hits"], [])
        self.assertEqual(after_reset["travel_moves"], 0)

        relative = "\n".join(
            [
                "M83",
                ";LAYER_CHANGE",
                ";TYPE:Outer wall",
                "G1 X0.000 Y0.000",
                "G1 X0.000 Y10.000 E0.05000",
                "G1 X-2.000 Y5.000",
                "G1 X2.000 Y5.000",
            ]
        )
        relative_hits = _emitted_travel_crossings(relative)["hits"]
        self.assertTrue(any(hit[0] == "interior" for hit in relative_hits), relative_hits)

        future = "\n".join(
            [
                "M83",
                ";LAYER_CHANGE",
                "G1 X-2.000 Y5.000",
                "G1 X2.000 Y5.000",
                ";TYPE:Outer wall",
                "G1 X0.000 Y0.000",
                "G1 X0.000 Y10.000 E0.05000",
            ]
        )
        self.assertEqual(_emitted_travel_crossings(future)["hits"], [])
        self.assertGreater(_emitted_travel_crossings(future)["travel_moves"], 0)

    def test_whole_chord_parking_rejects_hop_and_vertex(self):
        """The whole-chord park uses the strict rim and the side-change test.

        An island hop still passes the ordinary zone test. A door on a printed
        vertex still misses the endpoint-excluding grid test. Neither may be
        tagged interior.
        """
        from shapely.geometry import MultiPolygon, box

        import native_orthotic

        left = box(0.0, 0.0, 10.0, 10.0)
        right = box(30.0, 0.0, 40.0, 10.0)
        islands = MultiPolygon([left, right])
        zone, prep = native_orthotic._layer_zone_prep(_plan(islands))
        hop = [(9.0, 5.0), (31.0, 5.0)]
        self.assertTrue(native_orthotic._path_stays_in_zone(hop, zone, prep))
        self.assertFalse(native_orthotic._path_strictly_in_rim(hop, zone, prep))
        self.assertFalse(native_orthotic._whole_chord_park_ok(hop, zone, prep, None))
        parked = native_orthotic._park_offbelt_entry(
            (9.0, 5.0),
            (31.0, 5.0),
            [],
            _plan(islands),
            next_plan=_plan(box(31.0, 0.0, 50.0, 10.0)),
        )
        if isinstance(parked, list):
            self.assertTrue(native_orthotic._whole_chord_park_ok(parked, zone, prep, None))
            self.assertNotEqual([(round(p[0], 3), round(p[1], 3)) for p in parked], hop)

        square = box(0.0, 0.0, 20.0, 20.0)
        square_zone, square_prep = native_orthotic._layer_zone_prep(_plan(square))
        wall = [("outer", [(10.0, 0.0), (10.0, 20.0)], 1.0, 10.0, "extrude")]
        grid = native_orthotic._previous_wall_grid(wall)
        door = [(8.0, 10.0), (10.0, 0.0), (12.0, 10.0)]
        straight = [(8.0, 10.0), (12.0, 10.0)]
        self.assertFalse(native_orthotic._path_hits_grid(door, grid))
        self.assertTrue(native_orthotic._changes_wall_side(door, grid))
        self.assertTrue(native_orthotic._path_strictly_in_rim(door, square_zone, square_prep))
        self.assertFalse(native_orthotic._whole_chord_park_ok(door, square_zone, square_prep, grid))
        self.assertTrue(native_orthotic._path_hits_grid(straight, grid))
        self.assertFalse(
            native_orthotic._whole_chord_park_ok(straight, square_zone, square_prep, grid)
        )
        routed = native_orthotic._park_offbelt_entry(
            (8.0, 10.0),
            (12.0, 10.0),
            wall,
            _plan(square),
            next_plan=_plan(square),
        )
        if isinstance(routed, list):
            self.assertFalse(native_orthotic._changes_wall_side(routed, grid))
            self.assertTrue(
                native_orthotic._whole_chord_park_ok(routed, square_zone, square_prep, grid)
            )

    def test_layer_entry_rejects_island_hop_outside_the_rim(self):
        """A hop between islands stays legal for ordinary travels.

        The layer-entry handoff does not use that exemption. The gap here is
        far outside both 0.6 mm rims.
        """
        from shapely.geometry import MultiPolygon, box

        import native_orthotic

        left = box(0.0, 0.0, 10.0, 10.0)
        right = box(30.0, 0.0, 40.0, 10.0)
        islands = MultiPolygon([left, right])
        zone, prep = native_orthotic._layer_zone_prep(_plan(islands))
        hop = [(9.0, 5.0), (31.0, 5.0)]
        self.assertTrue(native_orthotic._path_stays_in_zone(hop, zone, prep))
        self.assertTrue(
            native_orthotic._segment_stays_in_zone(9.0, 5.0, 31.0, 5.0, zone, prep)
        )
        self.assertFalse(native_orthotic._path_strictly_in_rim(hop, zone, prep))
        nxt = box(31.0, 0.0, 50.0, 10.0)
        split = native_orthotic._split_layer_entry_handoff(
            (5.0, 5.0), (35.0, 5.0), [], _plan(islands), _plan(nxt)
        )
        self.assertIsNone(split)

    def test_narrow_shared_rim_and_disjoint_buffers(self):
        """A rim thinner than 0.10 mm, and buffers that do not meet at all."""
        from shapely.geometry import box

        import native_orthotic

        prev = box(0.0, 0.0, 20.0, 20.0)
        # Gap 1.15 mm. The 0.6 mm rims overlap by 0.05 mm, under 0.10 mm.
        narrow = box(21.15, 0.0, 40.0, 20.0)
        both = prev.buffer(0.6).intersection(narrow.buffer(0.6))
        self.assertFalse(both.is_empty)
        self.assertLess(both.area, 0.10 * 20.0)
        self.assertTrue(both.buffer(-0.05).is_empty or both.buffer(-0.05).area < 1e-6)
        rim = native_orthotic._shared_entry_rim(prev, narrow)
        self.assertIsNotNone(rim)
        self.assertGreater(rim.area, 0.0)
        split = _split_entry((10.0, 10.0), (30.0, 10.0), prev, narrow)
        if split is not None:
            self.assertIsInstance(split, tuple)
            _assert_both_inside(self, prev, narrow, split[0], split[1])
            from shapely.geometry import Point

            for point in split[0]:
                printed = native_orthotic._printed_point(point)
                self.assertLessEqual(float(prev.distance(Point(printed))), 0.6)
            for point in split[1]:
                printed = native_orthotic._printed_point(point)
                self.assertLessEqual(float(narrow.distance(Point(printed))), 0.6)

        # Gap 2 mm. The buffered rims do not meet. No handoff, no interior tag.
        apart = box(22.0, 0.0, 40.0, 20.0)
        self.assertIsNone(native_orthotic._shared_entry_rim(prev, apart))
        self.assertIsNone(_split_entry((10.0, 10.0), (30.0, 10.0), prev, apart))
        self.assertGreater(float(prev.distance(apart)), 1.2)

    def test_rounding_and_skipped_submicron_move(self):
        """%.3f and a skipped sub-micron vertex must not hide an outside chord."""
        from shapely.geometry import Polygon, box

        import native_orthotic

        zone = box(0.0, 0.0, 10.0, 10.0)
        _zone, prep = native_orthotic._layer_zone_prep(_plan(zone))
        # 10.6006 prints as 10.601, which is outside the 0.6 mm rim at x=10.6.
        outside = (10.6006, 5.0)
        printed = native_orthotic._printed_point(outside)
        self.assertGreater(printed[0], 10.6)
        self.assertIsNone(
            native_orthotic._accept_rim_path([(5.0, 5.0), outside], (5.0, 5.0), outside, zone, prep)
        )
        notch = Polygon(
            [(0.0, 0.0), (20.0, 0.0), (20.0, 10.0), (12.0, 10.0), (10.0, 8.0), (8.0, 10.0), (0.0, 10.0)]
        )
        _notch, notch_prep = native_orthotic._layer_zone_prep(_plan(notch))
        start = (8.2, 9.7)
        mid = (8.2002, 9.7)
        goal = (11.8, 9.7)
        self.assertLess(abs(mid[0] - start[0]), 5e-4)
        self.assertFalse(
            native_orthotic._path_stays_in_zone([start, goal], notch, notch_prep)
        )
        self.assertIsNone(
            native_orthotic._accept_rim_path([start, mid, goal], start, goal, notch, notch_prep)
        )

    def test_concave_and_disconnected_outlines(self):
        from shapely.geometry import MultiPolygon, Polygon, box

        import native_orthotic

        # U outline. The straight chord crosses the mouth. The walk stays in.
        prev = Polygon(
            [(0.0, 0.0), (40.0, 0.0), (40.0, 30.0), (25.0, 30.0), (25.0, 12.0), (15.0, 12.0), (15.0, 30.0), (0.0, 30.0)]
        )
        new = Polygon([(point[0] + 1.0, point[1]) for point in prev.exterior.coords])
        start = (8.0, 20.0)
        # Past the previous right edge by more than 0.6 mm, still inside the new arm.
        end = (40.7, 20.0)
        straight = [start, end]
        prev_zone, prev_prep = native_orthotic._layer_zone_prep(_plan(prev))
        self.assertFalse(native_orthotic._path_stays_in_zone(straight, prev_zone, prev_prep))
        split = _split_entry(start, end, prev, new)
        self.assertIsInstance(split, tuple)
        _assert_both_inside(self, prev, new, split[0], split[1])
        self.assertGreater(len(split[0]), 2)

        # Two islands. The handoff uses the near island and does not jump the gap.
        left = box(0.0, 0.0, 20.0, 20.0)
        right = box(50.0, 0.0, 70.0, 20.0)
        islands = MultiPolygon([left, right])
        nxt = box(21.0, 0.0, 40.0, 20.0)
        split = _split_entry((10.0, 10.0), (30.0, 10.0), islands, nxt)
        self.assertIsInstance(split, tuple)
        _assert_both_inside(self, islands, nxt, split[0], split[1])
        self.assertTrue(all(point[0] < 25.0 for point in split[0]))
        self.assertTrue(all(point[0] > 18.0 for point in split[1]))


if __name__ == "__main__":
    unittest.main()
