"""Dorsal-safe travels, centered belt seam, butt-joint walls, and gyroid chaining.

Synthetic geometry only. No patient mesh.
"""
from __future__ import annotations

import math
import os
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "validation"))
sys.path.insert(0, str(REPO / "experiments" / "native_slicer_handoff" / "engine"))
sys.path.insert(0, str(REPO / "scripts" / "g2b_heelmod"))


def _clear_flags() -> None:
    for name in (
        "VERTEXSLICE_ZERO_CROSS",
        "VERTEXSLICE_APEXLIGHT_ZERO_CROSS",
        "VERTEXSLICE_SELECTIVE_RETRACT",
        "VERTEXSLICE_APEXLIGHT_SELECTIVE_RETRACT",
    ):
        os.environ.pop(name, None)


class SeamCenter(unittest.TestCase):
    def test_flat_belt_span_starts_at_mid_x(self):
        import native_orthotic

        pts = [(0.0, 0.09), (40.0, 0.09), (40.0, 12.0), (0.0, 12.0), (0.0, 0.09)]
        spun = native_orthotic._rotate_bottom(pts)
        self.assertAlmostEqual(spun[0][0], 20.0, places=3)
        self.assertAlmostEqual(spun[0][1], 0.09, places=3)
        self.assertAlmostEqual(spun[-1][0], spun[0][0], places=3)
        # Direction is unchanged: the next vertex is the right end of the edge.
        self.assertGreater(spun[1][0], spun[0][0])

    def test_pointed_tip_keeps_the_lowest_vertex(self):
        import native_orthotic

        pts = [(10.0, 4.0), (0.0, 0.0), (12.0, 5.0), (10.0, 4.0)]
        spun = native_orthotic._rotate_bottom(pts)
        self.assertAlmostEqual(spun[0][0], 0.0, places=3)
        self.assertAlmostEqual(spun[0][1], 0.0, places=3)


def _g1_xyef(line: str):
    if not line.startswith("G1 ") or " X" not in line:
        return None
    parts = line.split()
    x = float(next(part[1:] for part in parts if part.startswith("X")))
    y = float(next(part[1:] for part in parts if part.startswith("Y")))
    e_word = next((part for part in parts if part.startswith("E")), None)
    feed = next((part[1:] for part in parts if part.startswith("F")), None)
    e_value = None if e_word is None else float(e_word[1:])
    return x, y, e_value, feed


class ButtJoint(unittest.TestCase):
    def _assert_butt(self, lines, *, wall_feed: str, wipe_feed: str, slow: bool):
        positive = []
        dry = []
        for line in lines:
            parsed = _g1_xyef(line)
            if parsed is None or parsed[2] is None:
                continue
            x, y, e_value, feed = parsed
            if e_value == 0.0:
                dry.append((x, y, feed))
            elif e_value > 0:
                positive.append((x, y, e_value, feed))
        self.assertGreaterEqual(len(positive), 4)
        # The extruded loop ends on its own start. The stop-short gap is 0.
        self.assertAlmostEqual(positive[-1][0], 0.0, places=3)
        self.assertAlmostEqual(positive[-1][1], 0.0, places=3)
        walked = 0.0
        x = y = 0.0
        spans = []
        for px, py, _e, feed in positive:
            step = math.hypot(px - x, py - y)
            spans.append((walked, walked + step, feed, step))
            walked += step
            x, y = px, py
        self.assertGreater(walked, 10.0)
        for start, end, feed, step in spans:
            self.assertGreater(step, 1e-6)
            mid = 0.5 * (start + end)
            if slow and (mid < 10.0 or mid > walked - 10.0 or walked < 20.0):
                self.assertLessEqual(int(feed), 1200)
            elif slow:
                self.assertEqual(feed, wall_feed)
            else:
                self.assertEqual(feed, wall_feed)
        self.assertGreaterEqual(len(dry), 2)
        self.assertTrue(all(feed == wipe_feed for _x, _y, feed in dry))
        # Dry wipe is 0.70 mm along the perimeter, then 0.50 mm inward.
        # The next travel leaves from that inward point.
        self.assertAlmostEqual(dry[0][0], 0.70, delta=0.02)
        self.assertAlmostEqual(dry[0][1], 0.0, delta=0.02)
        self.assertAlmostEqual(dry[1][0], 0.70, delta=0.05)
        self.assertGreater(dry[1][1], 0.40)
        self.assertLess(dry[1][1], 0.60)
        self.assertEqual(len(dry), 2)

    def test_closed_outer_butts_slows_and_wipes(self):
        import native_orthotic

        out = native_orthotic._Out()
        square = [(0.0, 0.0), (30.0, 0.0), (30.0, 20.0), (0.0, 20.0), (0.0, 0.0)]
        out.extrude(square, 1.0, 26.0, "Outer wall")
        self._assert_butt(out.lines, wall_feed="1560", wipe_feed="936", slow=True)
        # The 30 mm first edge is split at 10 mm. The return edge splits 10 mm out.
        self.assertIn("G1 X10.000 Y0.000", "\n".join(out.lines))
        self.assertIn("G1 X0.000 Y10.000", "\n".join(out.lines))

    def test_overhang_matches_the_outer_butt(self):
        import native_orthotic

        out = native_orthotic._Out()
        square = [(0.0, 0.0), (30.0, 0.0), (30.0, 20.0), (0.0, 20.0), (0.0, 0.0)]
        out.extrude(square, 1.0, 26.0, "Overhang wall")
        self._assert_butt(out.lines, wall_feed="1560", wipe_feed="936", slow=True)

    def test_short_loop_is_slow_the_whole_way(self):
        import native_orthotic

        out = native_orthotic._Out()
        loop = [(0.0, 0.0), (4.0, 0.0), (4.0, 2.0), (0.0, 2.0), (0.0, 0.0)]
        out.extrude(loop, 1.0, 26.0, "Outer wall")
        feeds = []
        end = None
        for line in out.lines:
            parsed = _g1_xyef(line)
            if parsed is None or parsed[2] is None or parsed[2] <= 0:
                continue
            end = (parsed[0], parsed[1])
            feeds.append(int(parsed[3]))
        self.assertEqual(end, (0.0, 0.0))
        self.assertTrue(feeds)
        self.assertTrue(all(feed <= 1200 for feed in feeds))

    def test_slower_than_1200_is_kept_and_not_split(self):
        import native_orthotic

        out = native_orthotic._Out()
        square = [(0.0, 0.0), (30.0, 0.0), (30.0, 20.0), (0.0, 20.0), (0.0, 0.0)]
        # 800 mm/min is already under the seam cap, so the 30 mm edge stays one move.
        out.extrude(square, 1.0, 800.0 / 60.0, "Outer wall")
        text = "\n".join(out.lines)
        self.assertIn("G1 X30.000 Y0.000", text)
        self.assertNotIn("G1 X10.000 Y0.000", text)
        self.assertNotIn("F1200", text)
        self.assertIn("F800", text)

    def test_inner_wall_closes_without_slowing_the_ends(self):
        import native_orthotic

        out = native_orthotic._Out()
        square = [(0.0, 0.0), (30.0, 0.0), (30.0, 20.0), (0.0, 20.0), (0.0, 0.0)]
        out.extrude(square, 1.0, 42.0, "Inner wall")
        self._assert_butt(out.lines, wall_feed="2520", wipe_feed="1512", slow=False)
        self.assertNotIn("F1200", "\n".join(out.lines))

    def test_retract_primes_the_same_length(self):
        import native_orthotic

        out = native_orthotic._Out()
        out.x, out.y = 0.0, 0.0
        out.travel([(0.0, 0.0), (12.0, 0.0)], "island")
        text = "\n".join(out.lines)
        self.assertIn("G1 E-1.5 F1800", text)
        self.assertIn("G1 E1.50 F1800", text)
        retracts = []
        primes = []
        for line in out.lines:
            if not line.startswith("G1 E"):
                continue
            value = float(line.split()[1][1:])
            if value < 0:
                retracts.append(-value)
            elif value > 0:
                primes.append(value)
        self.assertEqual(retracts, primes)


class GyroidChain(unittest.TestCase):
    def test_isolated_stub_is_dropped_and_meeting_ends_weld(self):
        import native_orthotic

        kept = native_orthotic._drop_infill_stubs(
            native_orthotic._weld_chains(
                [
                    [(0.0, 0.0), (0.4, 0.0)],
                    [(10.0, 0.0), (14.0, 0.0)],
                    [(14.0, 0.0), (14.0, 3.0)],
                ]
            )
        )
        self.assertEqual(len(kept), 1)
        self.assertGreater(native_orthotic._length(kept[0]), 5.0)

    def test_order_flips_to_the_nearer_end(self):
        import native_orthotic

        ordered = native_orthotic._order_chains(
            [[(4.0, 0.0), (0.0, 0.0)], [(10.0, 0.0), (14.0, 0.0)]],
            (0.0, 0.2),
        )
        self.assertAlmostEqual(ordered[0][0][0], 0.0, places=3)
        self.assertAlmostEqual(ordered[1][0][0], 10.0, places=3)


class DorsalCorridor(unittest.TestCase):
    def test_long_dorsal_graze_is_pushed_into_the_inset(self):
        from shapely.geometry import LineString, Polygon

        import native_orthotic

        ring = [
            (20.0, 0.09),
            (120.0, 0.09),
            (120.0, 22.0),
            (100.0, 20.0),
            (80.0, 12.0),
            (60.0, 20.0),
            (40.0, 21.0),
            (20.0, 22.0),
        ]
        outer = Polygon(ring)
        inner = outer.buffer(-0.8)
        if inner.geom_type != "Polygon":
            inner = max(inner.geoms, key=lambda geom: geom.area)
        # A long travel 0.4 mm inside the dorsal bead. The dip makes the
        # middle of this chord sit on the outer wall.
        coords = [
            (118.0, 21.2),
            (100.0, 19.4),
            (80.0, 11.6),
            (60.0, 19.4),
            (40.0, 20.4),
            (22.0, 21.2),
        ]
        moves = [
            ("outer", list(outer.exterior.coords), 1.0, 26.0, "extrude"),
            ("inner", list(inner.exterior.coords), 1.0, 42.0, "extrude"),
            ("travel", coords, None, 212.0, "inside"),
        ]
        routed = native_orthotic._enforce_apexlight_zero_cross(moves, {"index": 40, "c": 80.0}, outer)
        travel = next(item[1] for item in routed if item[0] == "travel")
        self.assertEqual(travel[0], coords[0])
        self.assertEqual(travel[-1], coords[-1])
        line = LineString(travel)
        length = float(line.length)
        boundary = outer.boundary
        worst = 99.0
        for frac in (0.35, 0.5, 0.65):
            point = line.interpolate(length * frac)
            worst = min(worst, float(point.distance(boundary)))
        self.assertGreaterEqual(worst, 2.5 - 0.15, f"middle clearance {worst:.2f} path={len(travel)}")
        self.assertEqual(next(item[4] for item in routed if item[0] == "travel"), "inside")

    def test_shelf_graze_enters_the_inset(self):
        """A start on a shelf thinner than 5 mm is more than 14 mm from the inset.

        The travel used to stay on the dorsal bead because the lattice attach
        gave up. The middle of the replacement has to sit in the inset.
        """
        from shapely.geometry import LineString, Polygon

        import native_orthotic

        ring = [
            (0.0, 6.0),
            (28.0, 6.0),
            (28.0, 0.09),
            (170.0, 0.09),
            (170.0, 18.0),
            (28.0, 18.0),
            (28.0, 9.0),
            (0.0, 9.0),
        ]
        outer = Polygon(ring)
        inner = outer.buffer(-0.8)
        if inner.geom_type != "Polygon":
            inner = max(inner.geoms, key=lambda geom: geom.area)
        coords = [(4.0, 7.6)]
        x = 16.0
        while x < 160.0:
            coords.append((x, 16.6))
            x += 8.0
        coords.append((164.0, 16.2))
        moves = [
            ("outer", list(outer.exterior.coords), 1.0, 26.0, "extrude"),
            ("inner", list(inner.exterior.coords), 1.0, 42.0, "extrude"),
            ("travel", coords, None, 212.0, "inside"),
        ]
        routed = native_orthotic._enforce_apexlight_zero_cross(moves, {"index": 80, "c": 120.0}, outer)
        travel = next(item[1] for item in routed if item[0] == "travel")
        self.assertEqual(travel[0], coords[0])
        self.assertEqual(travel[-1], coords[-1])
        line = LineString(travel)
        length = float(line.length)
        worst = 99.0
        for frac in (0.35, 0.5, 0.65):
            point = line.interpolate(length * frac)
            worst = min(worst, float(point.distance(outer.boundary)))
        self.assertGreaterEqual(worst, 2.5 - 0.15, f"shelf clearance {worst:.2f} path={len(travel)}")


def _arch_mesh(path: Path) -> None:
    """Long asymmetric insole with a concave dorsal dip. Not a patient scan."""
    from constants import SQRT2
    from meshio import write_binary_stl

    def part_point(mx, my, plane):
        return (float(mx), float(plane - my / SQRT2), float(my / SQRT2))

    def section(x0, x1, y_left, y_right, dip):
        span = x1 - x0
        top = []
        steps = 14
        for index in range(steps + 1):
            t = index / steps
            x = x1 - t * span
            shoulder = y_right * (1.0 - t) + y_left * t
            y = shoulder - dip * math.sin(math.pi * t)
            top.append((x, max(1.5, y)))
        return [(x0, 0.0), (x1, 0.0), *top]

    keys = [
        (2.0, section(148, 164, 2.2, 2.6, 0.2)),
        (12.0, section(140, 175, 4.0, 6.0, 0.8)),
        (30.0, section(115, 195, 12.0, 22.0, 7.0)),
        (55.0, section(108, 202, 14.0, 26.0, 9.0)),
        (80.0, section(112, 198, 12.0, 22.0, 6.0)),
        (100.0, section(120, 185, 10.0, 18.0, 3.0)),
        (112.0, section(130, 175, 8.0, 14.0, 1.5)),
    ]
    stations = []
    plane = 2.0
    while plane <= 112.0 + 1e-6:
        for (c0, p0), (c1, p1) in zip(keys, keys[1:]):
            if c0 - 1e-6 <= plane <= c1 + 1e-6:
                span = c1 - c0
                t = 0.0 if span < 1e-9 else (plane - c0) / span
                t = max(0.0, min(1.0, t))
                stations.append(
                    (
                        plane,
                        [
                            (p0[i][0] * (1 - t) + p1[i][0] * t, p0[i][1] * (1 - t) + p1[i][1] * t)
                            for i in range(len(p0))
                        ],
                    )
                )
                break
        plane += 4.0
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
        for index in range(len(poly)):
            a = part_point(*poly[index], c)
            b = part_point(*poly[(index + 1) % len(poly)], c)
            tris.append((center, b, a) if flip else (center, a, b))
    write_binary_stl(path, np.asarray(tris, dtype=np.float64), "synthetic concave arch")


def _layers(text: str):
    layers = []
    cur = None
    x = y = None
    for raw in text.splitlines():
        if raw.startswith(";LAYER_CHANGE"):
            cur = {"z": None, "travels": [], "outer": [], "type": ""}
            layers.append(cur)
            continue
        if cur is None:
            continue
        if raw.startswith(";Z:"):
            cur["z"] = float(raw[3:])
            continue
        if raw.startswith(";TYPE:"):
            cur["type"] = raw.split(":", 1)[1].strip()
            continue
        if not raw.startswith("G1 "):
            continue
        words = {}
        for part in raw.split():
            if part[:1] in "XYZEF":
                try:
                    words[part[:1]] = float(part[1:])
                except ValueError:
                    pass
        if "X" not in words and "Y" not in words:
            continue
        nx = words.get("X", x)
        ny = words.get("Y", y)
        if "E" in words and words["E"] > 0 and cur["type"] == "Outer wall" and x is not None:
            cur["outer"].append((x, y, nx, ny))
        if "E" not in words and x is not None and ("X" in words or "Y" in words):
            if not cur["travels"] or cur["travels"][-1]["closed"]:
                cur["travels"].append({"pts": [(x, y)], "closed": False})
            cur["travels"][-1]["pts"].append((nx, ny))
        else:
            if cur["travels"] and not cur["travels"][-1]["closed"]:
                cur["travels"][-1]["closed"] = True
        x, y = nx, ny
    return layers


class SyntheticArch(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _clear_flags()
        import native_orthotic
        from check_travel_wall_crossings import analyze

        cls.rows = {}
        with tempfile.TemporaryDirectory() as tmp:
            mesh = Path(tmp) / "arch.stl"
            _arch_mesh(mesh)
            for material in ("apex_light", "apex_core"):
                for enabled, label in ((True, "on"), (False, "off")):
                    if enabled:
                        _clear_flags()
                    else:
                        os.environ["VERTEXSLICE_ZERO_CROSS"] = "0"
                        os.environ["VERTEXSLICE_APEXLIGHT_SELECTIVE_RETRACT"] = "0"
                    text, report = native_orthotic.slice_stl(mesh, x_offset=0.0, material=material)
                    wall = analyze(text)
                    cls.rows[f"{material}-{label}"] = {
                        "text": text,
                        "report": report,
                        "wall": wall,
                    }
                    travels, travel_mm = _midfoot_travel(text)
                    print(
                        f"{material}-{label} outer={wall['totals']['perimeter_crossings']} "
                        f"inner={wall['totals']['inner_crossings']} ok={report['ok']} "
                        f"r15={text.count('G1 E-1.5 F1800')} r05={text.count('G1 E-0.5 F1800')} "
                        f"midfoot_travels={travels} midfoot_mm={travel_mm:.0f}",
                        flush=True,
                    )
        _clear_flags()

    def _assert_invariants(self, row):
        text = row["text"]
        self.assertTrue(row["report"]["ok"])
        self.assertEqual(row["wall"]["totals"]["perimeter_crossings"], 0)
        self.assertEqual(row["wall"]["totals"]["inner_crossings"], 0)
        self.assertEqual(row["report"]["outside_segments"], 0)
        first = ""
        for line in text.splitlines():
            if line.startswith("G1 ") and "Y0.090" in line and "F600" in line:
                first = line
                break
        self.assertIn("Y0.090", first)
        self.assertIn("F600", first)
        direction = next(item for item in row["report"]["checks"] if item["check"] == "print_direction")
        self.assertTrue(direction["ok"])
        previous = None
        decreases = 0
        for line in text.splitlines():
            if not line.startswith("G1 ") or " Z" not in line:
                continue
            for part in line.split():
                if part.startswith("Z"):
                    value = float(part[1:])
                    if previous is not None and value < previous - 1e-6:
                        decreases += 1
                    previous = value
        self.assertEqual(decreases, 0)
        gaps = [item for item in row["report"]["checks"] if item["check"] == "slice_interior_layer_gap"]
        self.assertTrue(all(item["ok"] for item in gaps))

    def test_both_materials_keep_the_invariants(self):
        self._assert_invariants(self.rows["apex_light-on"])
        self._assert_invariants(self.rows["apex_core-on"])

    def test_both_materials_skip_inside_retracts(self):
        for material in ("apex_light", "apex_core"):
            text = self.rows[f"{material}-on"]["text"]
            self.assertEqual(text.count("G1 E-1.5 F1800"), 0, material)
            self.assertEqual(text.count("G1 E-0.5 F1800"), 0, material)

    def test_outer_walls_butt_on_the_composed_path(self):
        """Closed outers on the synthetic arch extrude to their start, then wipe."""
        text = self.rows["apex_light-on"]["text"]
        checked = 0
        worst_gap = 0.0
        typ = ""
        x = y = None
        chain = []
        dry = []
        modal_f = None

        def finish():
            nonlocal checked, worst_gap
            positive = [item for item in chain if item[2] > 0]
            if len(positive) < 4:
                return
            sx, sy = positive[0][3]
            ex, ey = positive[-1][0], positive[-1][1]
            gap = math.hypot(ex - sx, ey - sy)
            if gap > 0.05:
                return
            length = sum(item[4] for item in positive)
            if length < 20.0:
                return
            checked += 1
            worst_gap = max(worst_gap, gap)
            walked = 0.0
            for px, py, _e, _origin, step, feed in positive:
                mid = walked + step * 0.5
                if mid < 10.0 or mid > length - 10.0:
                    self.assertLessEqual(feed, 1200.0)
                walked += step
            self.assertGreaterEqual(len(dry), 1)
            wipe = math.hypot(dry[0][0] - ex, dry[0][1] - ey)
            self.assertAlmostEqual(wipe, 0.70, delta=0.05)

        for line in text.splitlines():
            if line.startswith(";TYPE:"):
                finish()
                chain, dry = [], []
                typ = line.split(":", 1)[1].strip()
                continue
            parsed = _g1_xyef(line)
            if parsed is None:
                continue
            nx, ny, e_value, feed = parsed
            if feed is not None:
                modal_f = feed
            else:
                feed = modal_f
            # A relative dry wipe omits E. It is at most the 0.70 mm follow.
            if (
                e_value is None
                and typ == "Outer wall"
                and chain
                and x is not None
                and math.hypot(nx - x, ny - y) <= 0.71
            ):
                dry.append((nx, ny))
                x, y = nx, ny
                continue
            if typ != "Outer wall" or e_value is None:
                if chain:
                    finish()
                    chain, dry = [], []
                x, y = nx, ny
                continue
            if e_value == 0.0 and chain:
                dry.append((nx, ny))
            elif e_value > 0 and x is not None:
                if dry:
                    finish()
                    chain, dry = [], []
                chain.append((nx, ny, e_value, (x, y), math.hypot(nx - x, ny - y), float(feed)))
            x, y = nx, ny
        finish()
        self.assertGreater(checked, 10)
        self.assertLessEqual(worst_gap, 0.02)
        print(f"butt joints checked={checked} worst gap={worst_gap:.4f} mm", flush=True)

    def test_belt_seam_is_centered_on_the_first_contact(self):
        text = self.rows["apex_light-on"]["text"]
        seam = None
        prev = None
        for line in text.splitlines():
            if not line.startswith("G1 "):
                continue
            words = {part[:1]: part[1:] for part in line.split() if part[:1] in "XYE"}
            if "X" in words and "Y" in words and "E" in words and float(words["E"]) > 0 and float(words["Y"]) <= 0.1:
                if prev is not None:
                    seam = prev
                break
            if "X" in words and "Y" in words:
                prev = (float(words["X"]), float(words["Y"]))
        self.assertIsNotNone(seam)
        # Toe belt span in the fixture is machine X 148..164. The seam is the
        # center of that span, not the left corner.
        self.assertGreater(seam[0], 152.0)
        self.assertLess(seam[0], 160.0)
        print(f"belt seam machine X {seam[0]:.3f} (span center 156)", flush=True)

    def test_midfoot_travels_stay_off_the_dorsal_wall(self):
        for material in ("apex_light", "apex_core"):
            layers = _layers(self.rows[f"{material}-on"]["text"])
            checked = 0
            worst = 99.0
            for layer in layers:
                if layer["z"] is None or not (40.0 <= layer["z"] <= 80.0):
                    continue
                if len(layer["outer"]) < 4:
                    continue
                for travel in layer["travels"]:
                    pts = travel["pts"]
                    if len(pts) < 2:
                        continue
                    length = sum(math.hypot(b[0] - a[0], b[1] - a[1]) for a, b in zip(pts, pts[1:]))
                    if length < 8.0:
                        continue
                    # Sample the middle. The ends may sit on a wall.
                    marks = (0.35, 0.5, 0.65)
                    walked = 0.0
                    targets = [length * frac for frac in marks]
                    cursor = 0
                    for start, end in zip(pts, pts[1:]):
                        step = math.hypot(end[0] - start[0], end[1] - start[1])
                        while cursor < len(targets) and walked + step >= targets[cursor]:
                            frac = 0.0 if step < 1e-9 else (targets[cursor] - walked) / step
                            px = start[0] + (end[0] - start[0]) * frac
                            py = start[1] + (end[1] - start[1]) * frac
                            dist = min(
                                _seg_dist(px, py, ax, ay, bx, by) for ax, ay, bx, by in layer["outer"]
                            )
                            worst = min(worst, dist)
                            checked += 1
                            cursor += 1
                        walked += step
            self.assertGreater(checked, 0, material)
            self.assertGreaterEqual(worst, 2.5 - 0.2, f"{material} clearance {worst:.2f}")
            print(f"{material} midfoot dorsal clearance {worst:.2f} mm samples={checked}", flush=True)


def _midfoot_travel(text: str) -> tuple[int, float]:
    """Travels on belt planes 40..80 mm. Count and length, for the arch."""
    travels = 0
    mm = 0.0
    z = None
    x = y = None
    in_travel = False
    for line in text.splitlines():
        if line.startswith(";Z:"):
            z = float(line[3:])
            in_travel = False
            continue
        if not line.startswith("G1 "):
            continue
        words = {}
        for part in line.split():
            if part[:1] in "XYE":
                try:
                    words[part[:1]] = float(part[1:])
                except ValueError:
                    pass
        if "X" not in words and "Y" not in words:
            continue
        nx = words.get("X", x)
        ny = words.get("Y", y)
        if "E" in words:
            in_travel = False
        elif x is not None and z is not None and 40.0 <= z <= 80.0:
            if not in_travel:
                travels += 1
                in_travel = True
            mm += math.hypot(nx - x, ny - y)
        x, y = nx, ny
    return travels, mm


class FullSizeThreeMf(unittest.TestCase):
    """The composed production path: belt-place the 3MF, then the native slice.

    The mesh is the public OrthoCAD sample packed as a mesh-only 3MF.
    """

    def test_public_sample_3mf_slices_under_25s(self):
        import os
        import time
        from check_travel_wall_crossings import analyze, apply_production_flags
        from server.chains.apex_core import run_apex_core

        apply_production_flags()
        _clear_flags()
        os.environ["VS_APEX_CORE_NATIVE"] = "1"
        sample = REPO / "validation" / "test_models" / "orthocad_sample_top_insole.stl"
        try:
            with tempfile.TemporaryDirectory() as tmp:
                packed = Path(tmp) / "sample.3mf"
                _stl_as_3mf(sample, packed)
                started = time.perf_counter()
                final, stats = run_apex_core(packed, work_dir=Path(tmp) / "work", material="apex_core")
                elapsed = time.perf_counter() - started
                text = final.read_text(encoding="utf-8")
        finally:
            os.environ.pop("VS_APEX_CORE_NATIVE", None)
        self.assertLess(stats["elapsed_s"], 25.0)
        self.assertLess(elapsed, 25.0)
        wall = analyze(text)
        self.assertEqual(wall["totals"]["perimeter_crossings"], 0)
        self.assertEqual(wall["totals"]["inner_crossings"], 0)
        self.assertEqual(text.count("G1 E-1.5 F1800"), 0)
        self.assertEqual(text.count("G1 E-0.5 F1800"), 0)
        self.assertIn("F600", text)
        self.assertIn("; print_direction = toe_first", text)
        self.assertEqual(stats.get("native_layers"), 438)
        print(
            f"3mf elapsed={elapsed:.2f}s slice={stats['elapsed_s']}s "
            f"layers={stats.get('native_layers')}",
            flush=True,
        )


def _stl_as_3mf(stl: Path, dest: Path) -> None:
    """Mesh-only 3MF. The production placer reads 3D/3dmodel.model."""
    import struct
    import zipfile

    data = stl.read_bytes()
    count = struct.unpack_from("<I", data, 80)[0]
    index = {}
    verts = []
    triangles = []

    def vid(x, y, z):
        key = (round(x, 5), round(y, 5), round(z, 5))
        found = index.get(key)
        if found is None:
            found = len(verts)
            index[key] = found
            verts.append(key)
        return found

    for tri in range(count):
        nums = struct.unpack_from("<12fH", data, 84 + tri * 50)
        corners = []
        for corner in range(3):
            corners.append(vid(nums[3 + 3 * corner], nums[4 + 3 * corner], nums[5 + 3 * corner]))
        triangles.append(corners)
    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<model unit="millimeter" xml:lang="en-US" '
        'xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02">',
        "<resources><object id=\"1\" type=\"model\"><mesh><vertices>",
    ]
    for x, y, z in verts:
        lines.append(f'<vertex x="{x}" y="{y}" z="{z}"/>')
    lines.append("</vertices><triangles>")
    for a, b, c in triangles:
        lines.append(f'<triangle v1="{a}" v2="{b}" v3="{c}"/>')
    lines.append("</triangles></mesh></object></resources><build><item objectid=\"1\"/></build></model>")
    with zipfile.ZipFile(dest, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("3D/3dmodel.model", "\n".join(lines))


def _seg_dist(px, py, ax, ay, bx, by) -> float:
    abx, aby = bx - ax, by - ay
    ab2 = abx * abx + aby * aby
    if ab2 < 1e-12:
        return math.hypot(px - ax, py - ay)
    t = max(0.0, min(1.0, ((px - ax) * abx + (py - ay) * aby) / ab2))
    return math.hypot(px - (ax + t * abx), py - (ay + t * aby))


if __name__ == "__main__":
    unittest.main()
