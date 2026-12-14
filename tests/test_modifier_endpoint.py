"""Manufacturing endpoint is the physical insole. Modifiers may drop a short terminal.

A tapered modifier may omit closed slivers at either end. Each loop stays
under 0.5 mm². The contiguous run is at most two planes and sums to less than
1.0 mm². An interior drop, a detached speck, a longer run, or a heavier sum
is still refused. These meshes are synthetic. No patient file.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

import numpy as np

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "experiments" / "native_slicer_handoff" / "engine"))

from constants import plane_z  # noqa: E402
import native_orthotic  # noqa: E402
from native_orthotic import (  # noqa: E402
    MIN_AREA,
    TIP_GRAZE_MAX_AREA,
    TIP_GRAZE_MAX_PLANES,
    NativeUnsupported,
    NativeValidationError,
)


def _loft(stations):
    """Watertight ruled solid. Each station is ``(y, [(x, z), ...])``."""
    tris = []
    rings = []
    for y, ring in stations:
        rings.append([(point[0], y, point[1]) for point in ring])

    def quad(a, b, c, d):
        tris.append((a, b, c))
        tris.append((a, c, d))

    for left, right in zip(rings, rings[1:]):
        count = len(left)
        for index in range(count):
            quad(left[index], left[(index + 1) % count], right[(index + 1) % count], right[index])

    def center(ring):
        return (
            sum(point[0] for point in ring) / len(ring),
            ring[0][1],
            sum(point[2] for point in ring) / len(ring),
        )

    def fan(ring, tip, reverse):
        count = len(ring)
        for index in range(count):
            start = ring[index]
            end = ring[(index + 1) % count]
            tris.append((tip, end, start) if reverse else (tip, start, end))

    fan(rings[0], center(rings[0]), True)
    fan(rings[-1], center(rings[-1]), False)
    return np.asarray(tris, dtype=np.float64)


def _flange(x0, x1, z_left, z_right, frac=0.62):
    """Cross-section with a taller +X side so the toolpath has a hand."""
    knee = x0 + (x1 - x0) * frac
    shelf = min(x1 - 1.0, knee + 10.0)
    return [(x0, 0.0), (x1, 0.0), (x1, z_right), (shelf, z_right), (knee, z_left), (x0, z_left)]


def _insole():
    """Synthetic toe-first foot. Low toe, tall heel, arch flange on +X."""
    specs = (
        (0, 110, 165, 2.2, 7.5),
        (40, 105, 170, 2.6, 8.5),
        (80, 100, 175, 3.0, 10.5),
        (120, 108, 168, 5.5, 12.0),
        (170, 118, 158, 8.0, 14.5),
    )
    return _loft([(y, _flange(x0, x1, z_left, z_right)) for y, x0, x1, z_left, z_right in specs])


def _box(x0, y0, z0, x1, y1, z1):
    corners = [
        (x0, y0, z0), (x1, y0, z0), (x1, y1, z0), (x0, y1, z0),
        (x0, y0, z1), (x1, y0, z1), (x1, y1, z1), (x0, y1, z1),
    ]
    faces = (
        (0, 1, 2), (0, 2, 3),
        (4, 6, 5), (4, 7, 6),
        (0, 4, 5), (0, 5, 1),
        (3, 2, 6), (3, 6, 7),
        (0, 3, 7), (0, 7, 4),
        (1, 5, 6), (1, 6, 2),
    )
    return np.asarray([[corners[i], corners[j], corners[k]] for i, j, k in faces], dtype=np.float64)


def _cone(x0, x1, y_base, y_tip, z0, z1):
    """Pyramid from a rectangle to one point. The round tip of a met pad."""
    cx = (x0 + x1) / 2.0
    cz = (z0 + z1) / 2.0
    rect = [(x0, y_base, z0), (x1, y_base, z0), (x1, y_base, z1), (x0, y_base, z1)]
    tip = (cx, y_tip, cz)
    tris = [(rect[i], rect[(i + 1) % 4], tip) for i in range(4)]
    tris.append((rect[0], rect[2], rect[1]))
    tris.append((rect[0], rect[3], rect[2]))
    return np.asarray(tris, dtype=np.float64)


def _rounded_modifier():
    """Pad whose last two belt planes are closed slivers under 0.5 mm²."""
    return np.concatenate([
        _box(150.0, 40.0, 0.6, 168.0, 55.0, 4.0),
        _cone(150.0, 168.0, 55.0, 71.0, 0.6, 4.0),
    ])


def _wide_tail_modifier():
    """Two trailing islands on two planes. Each loop is under 0.5 mm².

    The planes together sum past 1.0 mm², so the tip graze still refuses.
    """
    return np.concatenate([
        _box(150.0, 40.0, 0.8, 166.0, 52.0, 3.6),
        _box(154.0, 52.0, 1.4, 154.35, 54.5, 2.3),
        _box(160.0, 52.0, 1.4, 160.35, 54.5, 2.3),
    ])


def _three_plane_islands():
    """Two islands whose trailing run is three planes and sums under 1.0 mm²."""
    return np.concatenate([
        _box(150.0, 40.0, 0.8, 166.0, 52.0, 3.6),
        _box(154.0, 52.0, 1.6, 154.2, 55.2, 2.2),
        _box(160.0, 52.0, 1.6, 160.2, 55.2, 2.2),
    ])


def _three_sliver_modifier():
    """Rounded pad whose last three planes are each under 0.5 mm² and sum over it."""
    return np.concatenate([
        _box(150.0, 40.0, 0.6, 168.0, 55.0, 4.0),
        _cone(150.0, 168.0, 55.0, 76.0, 0.6, 4.0),
    ])


def _interior_sliver_modifier():
    """Two kept blocks with one closed plane under 0.5 mm² between them."""
    return np.concatenate([
        _box(150.0, 40.0, 0.8, 166.0, 46.0, 2.2),
        _box(158.0, 47.1, 1.2, 158.4, 47.8, 1.5),
        _box(150.0, 48.1, 0.9, 166.0, 60.0, 3.3),
    ])


def _tapered_modifier():
    """Teardrop. A pyramid at the low-Y end and the high-Y end of one block.

    Belt planes graze both tips. Those terminal sections are closed and under
    0.5 mm². The body between them stays above the minimum.
    """
    return np.concatenate([
        _cone(150.0, 168.0, 40.0, 24.0, 0.6, 4.0),
        _box(150.0, 40.0, 0.6, 168.0, 55.0, 4.0),
        _cone(150.0, 168.0, 55.0, 71.0, 0.6, 4.0),
    ])


def _short_leading_modifier():
    """One leading graze under 0.5 mm², then the body, then the trailing tip."""
    return np.concatenate([
        _cone(150.0, 168.0, 40.0, 32.0, 0.6, 4.0),
        _box(150.0, 40.0, 0.6, 168.0, 55.0, 4.0),
        _cone(150.0, 168.0, 55.0, 71.0, 0.6, 4.0),
    ])


def _long_leading_taper():
    """Leading pyramid whose dropped planes sum past 0.5 mm² and outrun one pitch."""
    return np.concatenate([
        _cone(150.0, 168.0, 40.0, 8.0, 0.6, 4.0),
        _box(150.0, 40.0, 0.6, 168.0, 55.0, 4.0),
    ])


def _detached_speck():
    """A closed speck two planes before the body. The plane between them misses.

    The speck's y+z range sits inside one belt pitch, so only that plane cuts
    it, and the cut is under 0.5 mm². The body starts after the next plane.
    """
    speck_c = plane_z(49)
    z0 = 1.50
    y0 = (speck_c - 0.12) - z0
    # Z grows by 0.30 mm while Y steps back 0.06 mm, so y+z spans 0.24 mm.
    # That is inside one 0.65 mm belt pitch and still closes a loop under 0.5 mm².
    speck = _box(150.0, y0, z0, 153.0, y0 - 0.06, z0 + 0.30)
    gap_c = plane_z(50)
    body = _box(150.0, gap_c + 0.08 - 0.9, 0.9, 166.0, gap_c + 18.0, 3.2)
    return np.concatenate([speck, body])


def _leading_graze_with_interior_gap():
    """One leading graze near 0.07 mm², then a real waist between two blocks."""
    return np.concatenate([
        _cone(150.0, 166.0, 40.0, 34.0, 0.8, 2.2),
        _box(150.0, 40.0, 0.8, 166.0, 46.0, 2.2),
        _box(158.0, 47.1, 1.2, 158.4, 47.8, 1.5),
        _box(150.0, 48.1, 0.9, 166.0, 60.0, 3.3),
    ])


def _undersized_modifier():
    """Every belt section is under 0.5 mm². Not a terminal graze of a real region."""
    return _box(158.0, 40.0, 1.6, 158.4, 40.3, 1.9)


def _gapped_modifier():
    """Two blocks with a belt-plane gap between them. Not a closed sliver tail."""
    return np.concatenate([
        _box(150.0, 40.0, 0.8, 166.0, 48.0, 3.0),
        _box(150.0, 70.0, 0.8, 166.0, 90.0, 3.0),
    ])


def _region(triangles, percent=20):
    return {"triangles": triangles, "percent": percent, "pattern": "gyroid"}


def _last_z(gcode: str) -> str:
    zones = [line[3:] for line in gcode.splitlines() if line.startswith(";Z:")]
    return zones[-1]


def _first_extrusion(gcode: str) -> str:
    for line in gcode.splitlines():
        head = line.split(";", 1)[0].strip()
        if not head.startswith("G1"):
            continue
        words = head.split()
        if any(word.startswith("E") and word != "E0" and not word.startswith("E-") for word in words):
            return head
    raise AssertionError("no extrusion")


def _plane_areas(triangles):
    """Kept and dropped area per belt plane, using the section minimum.

    ``dropped`` is the area ``_split_loops_at_min_area`` discards. That is the
    same polygon area ``_loop_shapes`` compares with ``MIN_AREA``.
    """
    yz = triangles[:, :, 1] + triangles[:, :, 2]
    zmax = float(yz.max())
    shells = native_orthotic._shells(triangles)
    shell_yz = []
    for shell in shells:
        belt = shell[:, :, 1] + shell[:, :, 2]
        shell_yz.append((belt.min(axis=1), belt.max(axis=1)))
    rows = []
    index = 0
    while True:
        index += 1
        c = plane_z(index)
        if c > zmax + 1e-4:
            break
        kept_area = 0.0
        dropped = 0.0
        hit = False
        for shell, (shell_min, shell_max) in zip(shells, shell_yz):
            if not np.any((shell_min <= c + 1e-6) & (shell_max >= c - 1e-6)):
                continue
            hit = True
            loops, _chains = native_orthotic._cut_shell(shell, c, shell_min, shell_max)
            kept, area = native_orthotic._split_loops_at_min_area(loops, 0.0)
            dropped += area
            kept_area += sum(float(geom.area) for geom in kept)
        if hit and (dropped > 0.0 or kept_area > 0.0):
            rows.append((index, c, kept_area, dropped))
    return rows


def _dropped_tail(triangles):
    """Planes past the last emitted modifier section, with the section-filter area."""
    sections = native_orthotic.sections_of(triangles, 0.0, physical_endpoint=False)
    last_c = float(sections[-1]["c"])
    dropped = [(c, area) for _index, c, kept, area in _plane_areas(triangles) if c > last_c and area > 0.0 and kept == 0.0]
    return sections, dropped


class ModifierEndpointTest(unittest.TestCase):
    def test_rounded_modifier_slivers_slice_and_insole_endpoint_stays(self):
        insole = _insole()
        modifier = _rounded_modifier()
        insole_sections = native_orthotic.sections_of(insole, 0.0)
        insole_last = insole_sections[-1]["c"]

        with self.assertRaises(NativeValidationError) as refused:
            native_orthotic.sections_of(modifier, 0.0)
        message = str(refused.exception)
        self.assertIn("slice_reaches_end", message)
        self.assertIn("not fully sliced", message)
        self.assertIn("below part end", message)

        _sections, dropped = _dropped_tail(modifier)
        self.assertEqual(len(dropped), 2, dropped)
        areas = []
        for _plane, area in dropped:
            self.assertGreater(area, 0.0)
            self.assertLess(area, MIN_AREA)
            areas.append(area)
        self.assertLess(sum(areas), MIN_AREA)

        alone, alone_report = native_orthotic.build_gcode(insole, density_percent=26)
        text, report = native_orthotic.build_gcode(
            insole, density_percent=26, regions=[_region(modifier)]
        )

        self.assertTrue(report["ok"])
        self.assertEqual(report["layers"], len(insole_sections))
        self.assertEqual(alone_report["layers"], len(insole_sections))
        self.assertEqual(_last_z(text), f"{insole_last:.3f}")
        self.assertEqual(_last_z(alone), f"{insole_last:.3f}")
        self.assertEqual(_first_extrusion(text), _first_extrusion(alone))
        self.assertIn("Y0.090", _first_extrusion(text))
        self.assertIn("F600", _first_extrusion(text))

    def test_dropped_modifier_plane_at_least_half_mm_still_refuses(self):
        insole = _insole()
        sections = native_orthotic.sections_of(insole, 0.0)

        heavy = _wide_tail_modifier()
        _first, _last, _leading, interior, trailing = self._ends(heavy)
        self.assertEqual(interior, [])
        self.assertEqual(len(trailing), 2, trailing)
        self.assertGreaterEqual(sum(row[3] for row in trailing), TIP_GRAZE_MAX_AREA)
        with self.assertRaises(NativeUnsupported) as heavy_caught:
            native_orthotic._modifier_layers(sections, [_region(heavy)], 0.0)
        heavy_message = str(heavy_caught.exception)
        self.assertIn("slivers on the terminal planes sum to", heavy_message)
        self.assertIn("each is under the 0.5 mm^2 minimum", heavy_message)
        self.assertNotIn("meets the", heavy_message)
        self.assertNotIn("slice_reaches_end", heavy_message)

        thin = _three_plane_islands()
        _first, _last, _leading, interior, trailing = self._ends(thin)
        self.assertEqual(interior, [])
        self.assertEqual(len(trailing), 3, trailing)
        self.assertLess(sum(row[3] for row in trailing), TIP_GRAZE_MAX_AREA)
        for row in trailing:
            self.assertLess(row[3], MIN_AREA)
        with self.assertRaises(NativeUnsupported) as thin_caught:
            native_orthotic._modifier_layers(sections, [_region(thin)], 0.0)
        thin_message = str(thin_caught.exception)
        self.assertIn(
            f"dropped trailing run is {TIP_GRAZE_MAX_PLANES + 1} planes, more than {TIP_GRAZE_MAX_PLANES}",
            thin_message,
        )
        self.assertIn("each is under the 0.5 mm^2 minimum", thin_message)
        self.assertNotIn("slice_reaches_end", thin_message)

    def test_insole_that_stops_short_keeps_the_same_message(self):
        toe = _box(100.0, 0.0, 0.4, 160.0, 30.0, 5.0)
        heel = _box(120.0, 80.0, 0.4, 150.0, 110.0, 6.0)
        short = np.concatenate([toe, heel])

        with self.assertRaises(NativeValidationError) as caught:
            native_orthotic.build_gcode(short, density_percent=26)
        message = str(caught.exception)
        self.assertTrue(message.startswith("native ApexCore validation failed:"))
        self.assertIn("slice_reaches_end", message)
        self.assertIn("not fully sliced", message)
        self.assertIn("below part end", message)
        self.assertIn("minus one layer pitch", message)

        with self.assertRaises(NativeValidationError) as direct:
            native_orthotic.sections_of(short, 0.0)
        self.assertEqual(str(direct.exception), message)

    def test_modifier_gap_still_refuses(self):
        insole = _insole()
        native_orthotic.sections_of(insole, 0.0)
        with self.assertRaises(NativeUnsupported) as caught:
            native_orthotic.build_gcode(
                insole, density_percent=26, regions=[_region(_gapped_modifier())]
            )
        message = str(caught.exception)
        self.assertIn("gap", message)
        self.assertIn("not dropped", message)
        self.assertNotIn("slice_reaches_end", message)

    def test_three_trailing_slivers_summing_past_the_minimum_refuse(self):
        modifier = _three_sliver_modifier()
        rows = _plane_areas(modifier)
        kept = [row for row in rows if row[2] > 0.0]
        last_kept = kept[-1][0]
        trailing = [row for row in rows if row[0] > last_kept and row[2] == 0.0 and row[3] > 0.0]
        self.assertGreaterEqual(len(trailing), 3, trailing)
        areas = [row[3] for row in trailing]
        for area in areas:
            self.assertLess(area, MIN_AREA)
        self.assertGreaterEqual(sum(areas), MIN_AREA)

        insole = _insole()
        sections = native_orthotic.sections_of(insole, 0.0)
        with self.assertRaises(NativeUnsupported) as caught:
            native_orthotic._modifier_layers(sections, [_region(modifier)], 0.0)
        message = str(caught.exception)
        self.assertIn("dropped trailing run is", message)
        self.assertIn(f"more than {TIP_GRAZE_MAX_PLANES}", message)
        self.assertIn("slivers on the terminal planes sum to", message)
        self.assertIn("each is under the 0.5 mm^2 minimum", message)
        self.assertNotIn("meets the", message)
        self.assertNotIn("slice_reaches_end", message)
        self.assertEqual(native_orthotic.sections_of(insole, 0.0)[-1]["c"], sections[-1]["c"])

    def test_interior_sliver_before_the_last_section_refuses(self):
        modifier = _interior_sliver_modifier()
        rows = _plane_areas(modifier)
        kept = [row for row in rows if row[2] > 0.0]
        last_kept = kept[-1][0]
        interior = [row for row in rows if row[0] < last_kept and row[2] == 0.0 and row[3] > 0.0]
        self.assertEqual(len(interior), 1, interior)
        _index, _c, kept_area, dropped = interior[0]
        self.assertEqual(kept_area, 0.0)
        self.assertGreater(dropped, 0.0)
        self.assertLess(dropped, MIN_AREA)
        self.assertTrue(any(row[0] > interior[0][0] and row[2] >= MIN_AREA for row in rows))

        insole = _insole()
        sections = native_orthotic.sections_of(insole, 0.0)
        with self.assertRaises(NativeUnsupported) as caught:
            native_orthotic._modifier_layers(sections, [_region(modifier)], 0.0)
        message = str(caught.exception)
        self.assertIn("dropped before the last kept section", message)
        self.assertIn("0.5", message)
        self.assertNotIn("slice_reaches_end", message)
        self.assertEqual(native_orthotic.sections_of(insole, 0.0)[-1]["c"], sections[-1]["c"])

    def _ends(self, triangles):
        rows = _plane_areas(triangles)
        kept = [row for row in rows if row[2] > 0.0]
        self.assertGreaterEqual(len(kept), 1, rows)
        first_kept = kept[0][0]
        last_kept = kept[-1][0]
        leading = [row for row in rows if row[0] < first_kept and row[2] == 0.0 and row[3] > 0.0]
        interior = [row for row in rows if first_kept < row[0] < last_kept and row[2] == 0.0 and row[3] > 0.0]
        trailing = [row for row in rows if row[0] > last_kept and row[2] == 0.0 and row[3] > 0.0]
        return first_kept, last_kept, leading, interior, trailing

    def test_tapered_leading_and_trailing_grazes_slice(self):
        for modifier in (_tapered_modifier(), _short_leading_modifier()):
            first_kept, last_kept, leading, interior, trailing = self._ends(modifier)
            self.assertEqual(interior, [])
            self.assertGreaterEqual(len(leading), 1, leading)
            self.assertGreaterEqual(len(trailing), 1, trailing)
            self.assertLessEqual(len(leading), 2, leading)
            self.assertLessEqual(len(trailing), 2, trailing)
            self.assertEqual(
                [row[0] for row in leading],
                list(range(first_kept - len(leading), first_kept)),
            )
            for row in leading + trailing:
                self.assertGreater(row[3], 0.0)
                self.assertLess(row[3], MIN_AREA)
            self.assertLess(sum(row[3] for row in leading), MIN_AREA)
            self.assertLess(sum(row[3] for row in trailing), MIN_AREA)

            sections = native_orthotic.sections_of(modifier, 0.0, physical_endpoint=False)
            self.assertEqual(sections[0]["index"], first_kept)
            self.assertEqual(sections[-1]["index"], last_kept)
            dropped = {row[0] for row in leading + trailing}
            self.assertTrue(all(section["index"] not in dropped for section in sections))

        insole = _insole()
        modifier = _tapered_modifier()
        insole_sections = native_orthotic.sections_of(insole, 0.0)
        insole_last = insole_sections[-1]["c"]
        alone, alone_report = native_orthotic.build_gcode(insole, density_percent=26)
        text, report = native_orthotic.build_gcode(
            insole, density_percent=26, regions=[_region(modifier, percent=20)]
        )
        self.assertTrue(report["ok"])
        self.assertTrue(alone_report["ok"])
        self.assertEqual(report["layers"], len(insole_sections))
        self.assertEqual(_last_z(text), f"{insole_last:.3f}")
        self.assertEqual(_last_z(alone), f"{insole_last:.3f}")
        self.assertEqual(_first_extrusion(text), _first_extrusion(alone))

    def test_long_leading_taper_still_refuses(self):
        modifier = _long_leading_taper()
        _first, _last, leading, interior, _trailing = self._ends(modifier)
        self.assertEqual(interior, [])
        self.assertGreaterEqual(len(leading), 3, leading)
        self.assertGreaterEqual(sum(row[3] for row in leading), MIN_AREA)
        for row in leading:
            self.assertLess(row[3], MIN_AREA)

        insole = _insole()
        sections = native_orthotic.sections_of(insole, 0.0)
        with self.assertRaises(NativeUnsupported) as caught:
            native_orthotic._modifier_layers(sections, [_region(modifier)], 0.0)
        message = str(caught.exception)
        self.assertIn("dropped leading run is", message)
        self.assertIn(f"more than {TIP_GRAZE_MAX_PLANES}", message)
        self.assertIn("slivers on the terminal planes sum to", message)
        self.assertIn("each is under the 0.5 mm^2 minimum", message)
        self.assertNotIn("meets the", message)
        self.assertNotIn("dropped before the last kept section", message)
        self.assertNotIn("slice_reaches_end", message)

    def test_detached_speck_before_the_body_still_refuses(self):
        modifier = _detached_speck()
        first_kept, _last, leading, interior, trailing = self._ends(modifier)
        self.assertEqual(interior, [])
        self.assertEqual(trailing, [])
        self.assertEqual(len(leading), 1, leading)
        self.assertLess(leading[0][3], MIN_AREA)
        self.assertLess(leading[0][0], first_kept - 1)

        insole = _insole()
        sections = native_orthotic.sections_of(insole, 0.0)
        with self.assertRaises(NativeUnsupported) as caught:
            native_orthotic._modifier_layers(sections, [_region(modifier)], 0.0)
        message = str(caught.exception)
        self.assertIn("dropped before the last kept section", message)
        self.assertIn(f"{leading[0][1]:.3f}", message)
        self.assertIn("0.5", message)
        self.assertNotIn("dropped leading span", message)
        self.assertNotIn("slice_reaches_end", message)

    def test_leading_graze_does_not_excuse_an_interior_drop(self):
        modifier = _leading_graze_with_interior_gap()
        _first, _last, leading, interior, _trailing = self._ends(modifier)
        self.assertEqual(len(leading), 1, leading)
        self.assertGreater(leading[0][3], 0.0)
        self.assertLess(leading[0][3], MIN_AREA)
        self.assertEqual(len(interior), 1, interior)
        self.assertLess(interior[0][3], MIN_AREA)
        self.assertLess(sum(row[3] for row in leading), MIN_AREA)

        insole = _insole()
        sections = native_orthotic.sections_of(insole, 0.0)
        with self.assertRaises(NativeUnsupported) as caught:
            native_orthotic._modifier_layers(sections, [_region(modifier)], 0.0)
        message = str(caught.exception)
        self.assertIn("dropped before the last kept section", message)
        self.assertIn(f"{interior[0][1]:.3f}", message)
        self.assertNotIn(f"{leading[0][1]:.3f}", message)
        self.assertNotIn("slice_reaches_end", message)

    def test_undersized_modifier_still_refuses(self):
        insole = _insole()
        sections = native_orthotic.sections_of(insole, 0.0)
        with self.assertRaises(NativeUnsupported) as caught:
            native_orthotic._modifier_layers(sections, [_region(_undersized_modifier())], 0.0)
        message = str(caught.exception)
        self.assertIn("does not meet a slice plane", message)
        self.assertNotIn("dropped before the last kept section", message)
        self.assertNotIn("slice_reaches_end", message)

    def _omit(self, index, loop_areas):
        return {
            "index": index,
            "c": plane_z(index),
            "area": sum(loop_areas),
            "loop_areas": list(loop_areas),
            "open_n": 0,
            "open_mm": 0.0,
        }

    def test_reed_trailing_slivers_are_a_tip_graze(self):
        """Reed's right met pad, measured 2026-12-13. Each loop is under 0.5 mm².

        The first terminal plane is 0.4953 + 0.0310 + 0.0057, then 0.0092.
        Two planes sum to 0.5412, under the 1.0 mm² tip bound, so both tips pass.
        """
        first = (0.4953, 0.0310, 0.0057)
        second = (0.0092,)
        for area in first + second:
            self.assertLess(area, MIN_AREA)
        total = sum(first) + sum(second)
        self.assertAlmostEqual(total, 0.5412, places=4)
        self.assertLess(total, TIP_GRAZE_MAX_AREA)
        kept = 274
        trailing = [
            self._omit(kept + 1, first),
            self._omit(kept + 2, second),
        ]
        native_orthotic._refuse_modifier_drops(
            [{"index": kept, "c": plane_z(kept)}],
            trailing,
            "clear",
            plane_z(kept + 2),
        )
        leading = [
            self._omit(kept - 2, second),
            self._omit(kept - 1, first),
        ]
        native_orthotic._refuse_modifier_drops(
            [{"index": kept, "c": plane_z(kept)}],
            leading,
            "clear",
            plane_z(kept),
        )

    def test_terminal_sum_of_one_mm_refuses(self):
        kept = 40
        body = [{"index": kept, "c": plane_z(kept)}]
        at_bound = [
            self._omit(kept + 1, (0.4, 0.4)),
            self._omit(kept + 2, (0.2,)),
        ]
        self.assertAlmostEqual(sum(item["area"] for item in at_bound), TIP_GRAZE_MAX_AREA)
        for item in at_bound:
            for area in item["loop_areas"]:
                self.assertLess(area, MIN_AREA)
        with self.assertRaises(NativeUnsupported) as caught:
            native_orthotic._refuse_modifier_drops(body, at_bound, "clear", plane_z(kept + 2))
        message = str(caught.exception)
        self.assertIn("sum to 1.000 mm^2", message)
        self.assertIn("each is under the 0.5 mm^2 minimum", message)
        self.assertNotIn("meets the", message)
        under = [
            self._omit(kept + 1, (0.4, 0.4)),
            self._omit(kept + 2, (0.199,)),
        ]
        self.assertLess(sum(item["area"] for item in under), TIP_GRAZE_MAX_AREA)
        native_orthotic._refuse_modifier_drops(body, under, "clear", plane_z(kept + 2))

    def test_three_plane_terminal_run_refuses(self):
        kept = 40
        omitted = [
            self._omit(kept + 1, (0.1,)),
            self._omit(kept + 2, (0.1,)),
            self._omit(kept + 3, (0.1,)),
        ]
        self.assertEqual(len(omitted), TIP_GRAZE_MAX_PLANES + 1)
        self.assertLess(sum(item["area"] for item in omitted), TIP_GRAZE_MAX_AREA)
        with self.assertRaises(NativeUnsupported) as caught:
            native_orthotic._refuse_modifier_drops(
                [{"index": kept, "c": plane_z(kept)}],
                omitted,
                "clear",
                plane_z(kept + 3),
            )
        message = str(caught.exception)
        self.assertIn("dropped trailing run is 3 planes, more than 2", message)
        self.assertIn("sum to 0.300 mm^2", message)
        self.assertIn("each is under the 0.5 mm^2 minimum", message)

    def test_interior_drop_between_kept_planes_refuses(self):
        sections = [
            {"index": 10, "c": plane_z(10)},
            {"index": 12, "c": plane_z(12)},
        ]
        omitted = [self._omit(11, (0.2,))]
        self.assertLess(omitted[0]["area"], MIN_AREA)
        with self.assertRaises(NativeUnsupported) as caught:
            native_orthotic._refuse_modifier_drops(sections, omitted, "clear", plane_z(12))
        message = str(caught.exception)
        self.assertIn("dropped before the last kept section", message)
        self.assertIn(f"{plane_z(11):.3f}", message)
        self.assertNotIn("terminal planes", message)

    def test_terminal_loop_at_the_section_minimum_refuses(self):
        kept = 40
        omitted = [self._omit(kept + 1, (MIN_AREA,))]
        with self.assertRaises(NativeUnsupported) as caught:
            native_orthotic._refuse_modifier_drops(
                [{"index": kept, "c": plane_z(kept)}],
                omitted,
                "clear",
                plane_z(kept + 1),
            )
        message = str(caught.exception)
        self.assertIn("meets the 0.5 mm^2 minimum and was not sliced", message)
        self.assertIn("dropped trailing loop", message)


if __name__ == "__main__":
    unittest.main()
