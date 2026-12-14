"""A heel cup that lifts the whole belt face in one layer.

The previous seam stays on Y 0.090. The next outline starts more than 0.6 mm
above that face, so the straight entry is outside the new section. Parking
only when both ends sit on the belt leaves the chord on the new layer, and
travel_inside fails for every native material. The move has to be walked
while the nozzle is still inside the previous outline.

Without that park the same mesh fails with one outside segment of about
1.25 mm on the lifted layer. ApexCore, Comfort, Forge, and Bounce share the
planner. ApexLight uses the same entry. The sole is synthetic: no name, no
leader, no patient geometry.
"""
from __future__ import annotations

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

# Mirror the sole about its own midline so both feet occupy the same belt span.
_MIRROR_X = 296.0


def _part_point(mx, my, plane):
    from constants import SQRT2

    return (float(mx), float(plane - my / SQRT2), float(my / SQRT2))


def _foot(y0, y1, arch):
    """Convex section. The arch peak sits on +X, clear of the centre line."""
    return [
        (122.0, y0),
        (174.0, y0),
        (174.0, y1),
        (170.0, y1 + arch),
        (122.0, y1),
    ]


def _stations():
    from constants import plane_z

    rows = []
    for index in range(4, 190):
        if index < 36:
            y1 = 3.2
        elif index < 150:
            y1 = 3.2 + 8.0 * (index - 36) / 114.0
        else:
            y1 = 11.2 + 10.0 * (index - 150) / 39.0
        # One slice plane sees the whole face leave the belt.
        y0 = 2.8 if index >= 155 else 0.0
        arch = 14.0 if 70 <= index <= 105 else 0.0
        # 0.20 mm past the slice plane, so the plane cuts faces.
        rows.append((plane_z(index) + 0.20, _foot(y0, y1, arch)))
    return rows


def _heel_lift_tris(mirror: bool) -> np.ndarray:
    rows = _stations()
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
        out = out.copy()
        out[:, :, 0] = _MIRROR_X - out[:, :, 0]
        out = out[:, [0, 2, 1], :]
    return out


def _lifted_entries(text: str, sections) -> list:
    """Z-lead travels from the belt face into a section that has already lifted."""
    from shapely.ops import unary_union

    import native_validate as nv

    by_z = {}
    for section in sections:
        polys = [poly for poly in section["polys"] if poly is not None and not poly.is_empty]
        if not polys:
            continue
        zone = unary_union(polys)
        by_z[round(float(section["c"]), 3)] = float(zone.bounds[1])
    scan = nv._scan_gcode(text, hand=False)
    # motion layers follow ;LAYER_CHANGE, which lines up with the emitted sections.
    z_order = []
    for line in text.splitlines():
        if line.startswith(";Z:"):
            z_order.append(round(float(line.split(":", 1)[1]), 3))
    bad = []
    for index, moves in enumerate(scan["motion_layers"]):
        if index >= len(z_order):
            break
        ymin = by_z.get(z_order[index])
        if ymin is None or ymin < 1.0:
            continue
        for x0, y0, x1, y1, _extruding, was_z in moves:
            if not was_z:
                continue
            if y0 <= 0.12 and y1 >= 1.5:
                bad.append((z_order[index], round(x0, 3), round(y0, 3), round(x1, 3), round(y1, 3)))
    return bad


class HeelLiftEntryTest(unittest.TestCase):
    """Both feet and every native material, under the live production flags."""

    def test_lifted_seam_entry_stays_inside(self):
        from check_travel_wall_crossings import PRODUCTION_FLAGS, apply_production_flags

        saved_flags = {key: os.environ.get(key) for key in PRODUCTION_FLAGS}
        apply_production_flags()
        try:
            self._lifted_seam_entry_stays_inside()
        finally:
            for key, value in saved_flags.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value

    def _lifted_seam_entry_stays_inside(self):
        from check_travel_wall_crossings import analyze
        from meshio import write_binary_stl
        import native_orthotic

        self.assertEqual(os.environ.get("VERTEXSLICE_WALL_SIMPLIFY"), "1")
        cases = (
            ("apex_core", False, "LEFT"),
            ("apex_core", True, "RIGHT"),
            ("apex_comfort", False, "LEFT"),
            ("apex_comfort", True, "RIGHT"),
            ("apex_forge", False, "LEFT"),
            ("apex_forge", True, "RIGHT"),
            ("apex_bounce", False, "LEFT"),
            ("apex_bounce", True, "RIGHT"),
            ("apex_light", False, "LEFT"),
            ("apex_light", True, "RIGHT"),
        )
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            for material, mirror, foot in cases:
                path = tmp / f"{material}_{'R' if mirror else 'L'}.stl"
                write_binary_stl(path, _heel_lift_tris(mirror), "synthetic heel lift")
                started = time.perf_counter()
                text, report = native_orthotic.slice_stl(path, material=material, density_percent=20)
                elapsed = time.perf_counter() - started
                sections = native_orthotic.sections_of(native_orthotic.read_stl(path), 0.0)
                leaked = _lifted_entries(text, sections)
                wall = analyze(text)
                print(
                    f"heel-lift {material} {'R' if mirror else 'L'} "
                    f"foot={report['foot']} outside={report['outside_segments']} "
                    f"slice={elapsed:.2f}s",
                    flush=True,
                )
                self.assertTrue(report["ok"], report)
                self.assertEqual(report["outside_segments"], 0)
                self.assertEqual(report["extruding_lead_ins"], 0)
                self.assertEqual(report["foot"], foot)
                self.assertEqual(leaked, [], leaked)
                self.assertEqual(wall["totals"]["perimeter_crossings"], 0)
                self.assertEqual(wall["totals"]["inner_crossings"], 0)
                self.assertLess(elapsed, 15.0)


if __name__ == "__main__":
    unittest.main()
