"""Belt-line layer entry stays inside the part when the next outline has a gap.

A centered belt seam sits on Y 0.090. The next layer can open a gap on that
line under the seam. The straight chord is outside the new outline, and the
nozzle is already more than 0.6 mm from that outline, so the move cannot be
emitted after the belt advance. It has to travel, while it is still inside
the previous outline, off the belt bead and into the part.

The mesh is synthetic. It has no engraved name and no leader block.
"""
from __future__ import annotations

import math
import os
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "validation"))
sys.path.insert(0, str(REPO / "experiments" / "native_slicer_handoff" / "engine"))
sys.path.insert(0, str(REPO / "scripts" / "g2b_heelmod"))

BELT_Y = 0.09


def _notch_insole_tris():
    """Length along raw X, width along raw Y, thickness along Z.

    The sole is symmetric across the width, so the belt seam is the midpoint.
    A center channel lifts the belt face except for a short bridge. The bridge
    ends on a face phased to a slice plane, so the next layer's Y 0.090 line
    has a gap under the seam and that point is more than 0.6 mm from the new
    outline. The top carries one arch flange so the outline has a hand, and
    the toe is thinner than the heel.
    """
    from constants import plane_z

    length = 110.0
    half = 18.0
    ny = 16
    # The bridge ends 0.55 mm before a slice plane. The next plane meets the
    # end face ~0.78 mm above the belt, past the 0.6 mm travel rim, while the
    # previous plane still has the bridge on Y 0.090.
    end_plane = plane_z(80)
    placed_end = end_plane - 0.55
    raw_end = length - placed_end
    xs = {round(length * i / 44.0, 5) for i in range(45)}
    xs.add(round(raw_end, 5))
    xs.add(round(raw_end - 0.02, 5))
    xs = sorted(xs)

    def center_bottom(x, y, thick):
        if abs(y) > 6.0 or thick < 7.0:
            return 0.0
        # Bridge toward the toe (larger raw X). Past it the channel is open.
        if raw_end - 1e-6 <= x <= raw_end + 15.0:
            return 0.0
        return 6.0

    columns = []
    bottoms = []
    for x in xs:
        placed_from_toe = length - x
        if placed_from_toe < 28.0:
            thick = 3.2 + 2.4 * placed_from_toe / 28.0
        elif placed_from_toe < 70.0:
            thick = 5.6 + 6.0 * (placed_from_toe - 28.0) / 42.0
        else:
            thick = 11.6 + 4.0 * (min(placed_from_toe, 92.0) - 70.0) / 40.0
            # The heel tapers back to the belt so the last plane still meets
            # Y 0.090. A layer that has left the belt cannot inherit a belt seam.
            if placed_from_toe > 92.0:
                thick *= (length - placed_from_toe) / (length - 92.0)
        top = []
        bot = []
        for j in range(ny + 1):
            y = -half + (2.0 * half) * j / ny
            zt = thick
            # Arch flange on one side only. The sole edge stays put.
            if 35.0 < placed_from_toe < 80.0 and y > 6.0:
                zt += 8.0 * ((y - 6.0) / (half - 6.0)) * math.sin(
                    math.pi * (placed_from_toe - 35.0) / 45.0
                )
            top.append((x, y, zt))
            bot.append((x, y, center_bottom(x, y, thick)))
        columns.append(top)
        bottoms.append(bot)
    tris = []

    def quad(a, b, c, d):
        tris.append((a, b, c))
        tris.append((a, c, d))

    nx = len(xs) - 1
    for i in range(nx):
        for j in range(ny):
            quad(bottoms[i][j], bottoms[i][j + 1], bottoms[i + 1][j + 1], bottoms[i + 1][j])
            quad(columns[i][j], columns[i + 1][j], columns[i + 1][j + 1], columns[i][j + 1])
        quad(bottoms[i][0], bottoms[i + 1][0], columns[i + 1][0], columns[i][0])
        quad(bottoms[i][ny], columns[i][ny], columns[i + 1][ny], bottoms[i + 1][ny])
    for j in range(ny):
        quad(bottoms[nx][j], columns[nx][j], columns[nx][j + 1], bottoms[nx][j + 1])
        quad(bottoms[0][j], bottoms[0][j + 1], columns[0][j + 1], columns[0][j])
    return tris


def _write_stl(path: Path, tris) -> None:
    import struct

    with path.open("wb") as handle:
        handle.write(b"synthetic belt gap".ljust(80, b"\0"))
        handle.write(struct.pack("<I", len(tris)))
        for tri in tris:
            flat = [0.0, 0.0, 1.0]
            for vert in tri:
                flat.extend(float(v) for v in vert)
            handle.write(struct.pack("<12fH", *flat, 0))


def _words(line: str) -> dict:
    out = {}
    for word in line.split():
        if word[:1] in "XYZEF" and len(word) > 1:
            try:
                out[word[:1]] = float(word[1:])
            except ValueError:
                pass
    return out


def _belt_gap_layers(sections):
    """Layers whose Y 0.090 line is split, with the previous seam X inside a gap."""
    from shapely.geometry import LineString, Point

    found = []
    previous = None
    for section in sections:
        zone = None
        polys = [poly for poly in section["polys"] if poly is not None and not poly.is_empty]
        if polys:
            from shapely.ops import unary_union

            zone = unary_union(polys)
        spans = []
        if zone is not None and not zone.is_empty:
            minx, _miny, maxx, _maxy = zone.bounds
            hit = zone.intersection(LineString([(minx - 1.0, BELT_Y), (maxx + 1.0, BELT_Y)]))
            parts = []
            if hit.geom_type == "LineString":
                parts = [hit]
            elif hit.geom_type == "MultiLineString":
                parts = list(hit.geoms)
            elif hit.geom_type == "GeometryCollection":
                parts = [geom for geom in hit.geoms if geom.geom_type == "LineString"]
            for part in parts:
                if part.is_empty or len(part.coords) < 2:
                    continue
                xs = [point[0] for point in part.coords]
                if max(xs) - min(xs) > 0.4:
                    spans.append((min(xs), max(xs)))
            spans.sort()
        if previous and spans and previous["spans"]:
            seam = (previous["spans"][0][0] + previous["spans"][-1][1]) / 2.0
            # The centered seam uses every belt edge, so the midpoint of the
            # outermost span ends is the X the next layer inherits.
            prev_covers = any(lo - 0.2 <= seam <= hi + 0.2 for lo, hi in previous["spans"])
            covered = any(lo - 0.2 <= seam <= hi + 0.2 for lo, hi in spans)
            distance = float(Point(seam, BELT_Y).distance(zone))
            # The previous belt still holds the centered seam, and this layer's
            # gap leaves that point past the 0.6 mm travel rim.
            if prev_covers and not covered and distance > 0.6:
                found.append(
                    {
                        "z": float(section["c"]),
                        "prev_z": previous["z"],
                        "seam_x": seam,
                        "spans": spans,
                        "distance": distance,
                    }
                )
        previous = {"z": float(section["c"]), "spans": spans}
    return found


class BeltGapEntryTest(unittest.TestCase):
    """Composed production path: place, then ApexLight with the live flags."""

    def test_belt_gap_entry_stays_inside(self):
        from check_travel_wall_crossings import PRODUCTION_FLAGS, apply_production_flags

        # CI runs this test in the same process as the belt-face fixture.
        # Leaving the live flags set turns fixed gyroid on, which keeps that
        # later slice on the one-core loop. That fixture then missed its
        # 17.5 s budget on a slow runner.
        saved_flags = {key: os.environ.get(key) for key in PRODUCTION_FLAGS}
        apply_production_flags()
        try:
            self._belt_gap_entry_stays_inside()
        finally:
            for key, value in saved_flags.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value

    def _belt_gap_entry_stays_inside(self):
        import time

        import native_orthotic
        from check_travel_wall_crossings import analyze
        from stl_preprocess import prepare_orthocad_insole_stl

        self.assertEqual(os.environ.get("VERTEXSLICE_RETRACT_OPTIMIZE"), "1")
        tris = _notch_insole_tris()
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "belt_gap_insole.stl"
            _write_stl(src, tris)
            placed, _meta = prepare_orthocad_insole_stl(
                src, x_center_mm=140, print_direction="toe_first"
            )
            sections = native_orthotic.sections_of(native_orthotic.read_stl(placed), 0.0)
            gaps = _belt_gap_layers(sections)
            self.assertGreater(len(gaps), 0, "synthetic sole did not open a belt-line gap past 0.6 mm")
            started = time.perf_counter()
            text, report = native_orthotic.slice_stl(placed, material="apex_light")
            elapsed = time.perf_counter() - started
        self.assertTrue(report["ok"], report)
        self.assertEqual(report["outside_segments"], 0)
        self.assertIn(report["foot"], ("LEFT", "RIGHT"))
        self.assertEqual(report.get("leaders"), 0)
        self.assertIn("; print_direction = toe_first", text)
        self.assertIn("leader = cad mesh only", text)
        # The first printed extrusion is the belt line at F600.
        first = ""
        for raw in text.splitlines():
            body = raw.split(";", 1)[0].strip()
            if body.startswith("G1") and "E" in body and "X" in body:
                try:
                    if float(_words(body)["E"]) > 0:
                        first = body
                        break
                except (KeyError, ValueError):
                    continue
        words = _words(first)
        self.assertAlmostEqual(words["Y"], BELT_Y, places=3)
        self.assertEqual(int(words["F"]), 600)
        wall = analyze(text)
        self.assertEqual(wall["totals"]["perimeter_crossings"], 0)
        self.assertEqual(wall["totals"]["inner_crossings"], 0)
        # The export grader records a hit whose endpoint is within 0.3 mm as a
        # seam approach, not as a crossing. Production main 65c4f767 emits one
        # such approach on this fixture. Counted crossings stay at zero.
        self.assertEqual(wall["totals"]["seam_approaches"], 1)
        # The gap layer must not carry a Y 0.090 chord that starts in the gap.
        # The entry was walked inside the previous outline, before the advance.
        leaked = _gap_chords(text, gaps)
        self.assertEqual(leaked, [], leaked)
        self.assertLess(elapsed, 25.0)
        print(
            f"belt-gap layers={len(gaps)} z={gaps[0]['z']:.3f} "
            f"dist={gaps[0]['distance']:.2f} slice={elapsed:.2f}s foot={report['foot']}",
            flush=True,
        )


def _gap_chords(text: str, gaps) -> list:
    """Y 0.090 travels on a gap layer that still start out in the gap."""
    by_z = {round(item["z"], 3): item for item in gaps}
    z = None
    x = y = None
    bad = []
    for raw in text.splitlines():
        if raw.startswith(";Z:"):
            z = round(float(raw[3:]), 3)
            continue
        body = raw.split(";", 1)[0].strip()
        if not body.startswith(("G0", "G1")):
            continue
        words = _words(body)
        if "X" not in words and "Y" not in words:
            continue
        nx = words.get("X", x)
        ny = words.get("Y", y)
        extruding = "E" in words and words["E"] > 1e-6
        if (
            not extruding
            and x is not None
            and z in by_z
            and abs(y - BELT_Y) <= 0.02
            and abs(ny - BELT_Y) <= 0.02
        ):
            item = by_z[z]
            spans = item["spans"]

            def covered(px, spans=spans):
                return any(lo - 0.3 <= px <= hi + 0.3 for lo, hi in spans)

            if not covered(x) or not covered(nx):
                bad.append((z, round(x, 3), round(nx, 3)))
        x, y = nx, ny
    return bad


if __name__ == "__main__":
    unittest.main()
