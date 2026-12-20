"""ApexVylon: ApexForge settings, four walls, 255 C, AFO belt start.

The meshes here are synthetic. Existing production materials stay on their
own wall counts, and their sample-insole G-code hashes are the ones measured
on main before this profile existed.
"""
from __future__ import annotations

import hashlib
import os
import struct
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "validation"))
sys.path.insert(0, str(REPO / "experiments" / "native_slicer_handoff" / "engine"))
sys.path.insert(0, str(REPO / "scripts" / "g2b_heelmod"))

from apex_insole_densities import shell_wall_loops  # noqa: E402
from check_travel_wall_crossings import analyze, apply_production_flags  # noqa: E402
from server.chains.apex_core import _core_emit  # noqa: E402
from server.profile_registry import resolve_material  # noqa: E402
from stl_preprocess import prepare_orthocad_insole_stl  # noqa: E402

apply_production_flags()

# Full-file SHA-256 of validation/test_models/orthocad_sample_top_insole.stl
# after OrthoCAD toe-first placement, native 26% slice, Apex V2 export.
# Measured on main ab425938 before ApexVylon landed.
INSOLE_SHA256 = {
    "apex_core": "34b1602461c6a6ca8333ccf4796bf044cf3b6f7d332cc0648db1c45aa73769a1",
    "apex_comfort": "34b1602461c6a6ca8333ccf4796bf044cf3b6f7d332cc0648db1c45aa73769a1",
    "apex_forge": "a1947de694729c579ea75fc9c52b7e24d73d7f6f60e27f45cab7c5b217638c4a",
    "apex_bounce": "928f7d723649762a539c87000623b5fedc66c3ba77f7acd5205534f6b96f1321",
    "apex_light": "88762d2c90086fbe287a674e06d097fc8b6f13b00bfba5edcf5c46f8bf6d52da",
}

INSOLE = REPO / "validation" / "test_models" / "orthocad_sample_top_insole.stl"


def _quad(a, b, c, d):
    return [(a, b, c), (a, c, d)]


def _write_stl(path: Path, tris) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("wb") as handle:
        handle.write(b"synthetic apex vylon".ljust(80, b"\0"))
        handle.write(struct.pack("<I", len(tris)))
        for tri in tris:
            flat = [0.0, 0.0, 1.0]
            for vert in tri:
                flat.extend(float(v) for v in vert)
            handle.write(struct.pack("<12fH", *flat, 0))


def _wedge(x0, x1, y0, y1, z0, z_at_y0, z_at_y1):
    """Toe-first pad: thinner at y0, taller at y1, after belt placement."""

    def top(y):
        return z_at_y0 + (z_at_y1 - z_at_y0) * ((y - y0) / (y1 - y0))

    corners = {
        "000": (x0, y0, z0),
        "100": (x1, y0, z0),
        "010": (x0, y1, z0),
        "110": (x1, y1, z0),
        "001": (x0, y0, top(y0)),
        "101": (x1, y0, top(y0)),
        "011": (x0, y1, top(y1)),
        "111": (x1, y1, top(y1)),
    }
    faces = (
        ("000", "100", "110", "010"),
        ("001", "011", "111", "101"),
        ("000", "010", "011", "001"),
        ("100", "101", "111", "110"),
        ("000", "001", "101", "100"),
        ("010", "110", "111", "011"),
    )
    tris = []
    for a, b, c, d in faces:
        tris.extend(_quad(corners[a], corners[b], corners[c], corners[d]))
    return tris


def _scan_from_placed(tris):
    """Inverse of toe-first belt prep when X is already centered and Y/Z mins are 0."""

    def inv(point):
        x, y, z = point
        return (-y, -x, z)

    return [tuple(inv(point) for point in reversed(tri)) for tri in tris]


def _layer_min_y(text: str):
    """Per printed layer, the lowest extrusion Y. Travel moves are ignored."""
    layers = []
    current = None
    y = 0.0
    for line in text.splitlines():
        if ";LAYER_CHANGE" in line:
            if current:
                layers.append(min(current))
            current = []
            continue
        if current is None:
            continue
        body = line.split(";", 1)[0].strip()
        if not body.startswith(("G0", "G1")):
            continue
        e = None
        for word in body.split():
            if word.startswith("Y"):
                y = float(word[1:])
            elif word.startswith("E"):
                e = float(word[1:])
        if e is not None and e > 0:
            current.append(y)
    if current:
        layers.append(min(current))
    return layers


def _first_layer_y(text: str):
    ys = []
    in_layer = False
    y = 0.0
    for line in text.splitlines():
        if ";LAYER_CHANGE" in line:
            if ys:
                break
            in_layer = True
            continue
        if not in_layer:
            continue
        body = line.split(";", 1)[0].strip()
        if not body.startswith(("G0", "G1")):
            continue
        e = None
        for word in body.split():
            if word.startswith("Y"):
                y = float(word[1:])
            elif word.startswith("E"):
                e = float(word[1:])
        if e is not None and e > 0:
            ys.append(y)
    if not ys:
        return None, None
    return min(ys), max(ys)


def _temps(text: str):
    nozzle = []
    bed = []
    for line in text.splitlines():
        body = line.split(";", 1)[0].strip()
        if body.startswith(("M104", "M109")) and "S" in body:
            nozzle.append(int(float(body.split("S", 1)[1].split()[0])))
        if body.startswith(("M140", "M190")) and "S" in body:
            bed.append(int(float(body.split("S", 1)[1].split()[0])))
    return nozzle, bed


class ApexVylonProfileTest(unittest.TestCase):
    def test_forge_settings_plus_two_walls_and_255(self):
        spec = resolve_material("apex_vylon")
        forge = resolve_material("apex_forge")
        self.assertEqual(spec.nozzle_c, 255)
        self.assertEqual(spec.bed_c, 0)
        self.assertEqual(spec.default_wall_loops, 4)
        self.assertEqual(spec.process_overrides, forge.process_overrides)
        self.assertEqual(shell_wall_loops("apex_vylon", 26), 4)
        self.assertEqual(shell_wall_loops("apex_forge", 26), 2)
        import native_orthotic

        self.assertFalse(hasattr(native_orthotic, "VYLON_BELT_DROP_MM"))
        self.assertFalse(hasattr(native_orthotic, "_drop_vylon_below_belt"))
        self.assertFalse(hasattr(native_orthotic, "_clip_triangle_above_z"))
        emit = _core_emit("apex_vylon")
        self.assertEqual(emit["temp_c"], 255)
        self.assertEqual(emit["bed_c"], 0)
        self.assertEqual(emit["feed_scale"], 1.0)


class ApexVylonSliceTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import native_orthotic

        cls.engine = native_orthotic
        cls.tmp = tempfile.TemporaryDirectory(prefix="apex_vylon_")
        work = Path(cls.tmp.name)
        # Toe-first wedge. Both ends stay thick enough for four walls, and
        # the height difference is what print_direction measures.
        pad = _wedge(110.0, 170.0, 0.0, 80.0, 0.0, 6.0, 14.0)
        raw = work / "pad.stl"
        _write_stl(raw, _scan_from_placed(pad))
        placed, _meta = prepare_orthocad_insole_stl(raw, x_center_mm=140, print_direction="toe_first")
        cls.pad_text, cls.pad_report = native_orthotic.slice_stl(
            placed,
            density_percent=26,
            material="apex_vylon",
            emit=_core_emit("apex_vylon"),
            printer="apex_v2",
        )
        # Tall symmetric shell. The sole is the low face, and the first
        # contacting plane rises well past Y 2.0. Seating must keep that
        # sole on the belt instead of tipping the shell into a floating edge.
        # The walls are the same height on X- and X+, so the arch test is inconclusive.
        outer = _wedge(110.0, 170.0, 0.0, 90.0, 0.0, 16.0, 36.0)
        raw_shell = work / "shell.stl"
        _write_stl(raw_shell, _scan_from_placed(outer))
        placed_shell, _meta = prepare_orthocad_insole_stl(
            raw_shell, x_center_mm=140, print_direction="toe_first"
        )
        cls.shell_text, cls.shell_report = native_orthotic.slice_stl(
            placed_shell,
            density_percent=26,
            material="apex_vylon",
            emit=_core_emit("apex_vylon"),
            printer="apex_v2",
        )

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_four_walls_zero_crossings_and_255(self):
        self.assertEqual(self.pad_report["wall_loops"], 4)
        self.assertEqual(self.pad_report["material"], "apex_vylon")
        # The report does not list per-layer walls. Count TYPE tags instead.
        self.assertIn(";TYPE:Outer wall", self.pad_text)
        self.assertGreaterEqual(self.pad_text.count(";TYPE:Inner wall"), 3)
        crossings = analyze(self.pad_text)["totals"]
        self.assertEqual(crossings["perimeter_crossings"], 0)
        self.assertEqual(crossings["inner_crossings"], 0)
        nozzle, bed = _temps(self.pad_text)
        heated = [value for value in nozzle if value > 0]
        self.assertTrue(heated)
        self.assertTrue(all(value == 255 for value in heated))
        self.assertIn(255, nozzle)
        self.assertFalse(any(value == 245 for value in nozzle))
        self.assertTrue(all(value == 0 for value in bed) or not bed)
        y_min, y_max = _first_layer_y(self.pad_text)
        self.assertIsNotNone(y_min)
        self.assertLessEqual(y_max, 2.0)
        self.assertGreaterEqual(y_min, 0.0)
        self._assert_belt_contact(self.pad_text)

    def _assert_belt_contact(self, text: str):
        # A bonded belt print rides at Y 0.090. 0.15 mm is the contact band.
        # A sole that stays above 0.15 mm never reaches the belt.
        layers = _layer_min_y(text)
        self.assertTrue(layers)
        self.assertLessEqual(min(layers), 0.15, f"global min Y {min(layers):.3f}")
        contact = [value <= 0.15 for value in layers]
        run = 0
        best = 0
        for hit in contact:
            run = run + 1 if hit else 0
            best = max(best, run)
        self.assertGreaterEqual(
            best,
            8,
            f"belt contact run {best} of {sum(contact)} / {len(layers)} layers",
        )

    def test_off_belt_leading_shell_starts_on_the_belt(self):
        self._assert_belt_contact(self.shell_text)
        crossings = analyze(self.shell_text)["totals"]
        self.assertEqual(crossings["perimeter_crossings"], 0)
        self.assertEqual(crossings["inner_crossings"], 0)
        handed = next(item for item in self.shell_report["checks"] if item["check"] == "handedness")
        direction = next(item for item in self.shell_report["checks"] if item["check"] == "print_direction")
        self.assertTrue(direction["ok"], direction)
        self.assertTrue(handed["ok"], handed)
        self.assertEqual(self.shell_report["foot"], "INCONCLUSIVE")

    def test_inconclusive_handedness_does_not_fail_closed(self):
        # Symmetric shells report INCONCLUSIVE. ApexVylon keeps that
        # classification and still requires print_direction.
        handed = next(item for item in self.pad_report["checks"] if item["check"] == "handedness")
        direction = next(item for item in self.pad_report["checks"] if item["check"] == "print_direction")
        self.assertEqual(self.pad_report["foot"], "INCONCLUSIVE")
        self.assertTrue(handed["ok"], handed)
        self.assertTrue(direction["ok"], direction)
        self.assertTrue(self.pad_report["ok"])


class ProductionMaterialShaTest(unittest.TestCase):
    def test_existing_materials_keep_sample_insole_bytes(self):
        import native_orthotic

        placed, _meta = prepare_orthocad_insole_stl(INSOLE, x_center_mm=140, print_direction="toe_first")
        for material, expect in INSOLE_SHA256.items():
            emit = None if material in ("apex_core", "apex_light") else _core_emit(material)
            text, _report = native_orthotic.slice_stl(
                placed,
                density_percent=26,
                material=material,
                emit=emit,
                printer="apex_v2",
            )
            digest = hashlib.sha256(text.encode()).hexdigest()
            self.assertEqual(digest, expect, material)


if __name__ == "__main__":
    unittest.main()
