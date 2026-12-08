"""Old (372ceee0) and new regional measurements agree, including rejections.

Synthetic box only. No patient geometry. The old verifier is loaded from git
so this tree can run both.
"""
from __future__ import annotations

import importlib.util
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("VERTEXSLICE_SLICE_WORKERS", "1")
os.environ.setdefault("VERTEXSLICE_SLICE_EXECUTOR", "thread")

REPO = Path(__file__).resolve().parents[1]


def _load_old():
    source = subprocess.check_output(
        ["git", "show", "372ceee0dffd5346af9242071f040ec2053939fd:server/region_infill.py"],
        cwd=str(REPO),
    )
    path = Path(tempfile.gettempdir()) / "region_infill_372ceee0.py"
    path.write_bytes(source)
    spec = importlib.util.spec_from_file_location("region_infill_372ceee0", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _double_e(gcode: str, xs_inside: set[float] | None, xs_outside: set[float] | None, drop_layer: float | None):
    """Scale E on selected X lines, or drop one gantry-Z layer's extrusions."""
    out = []
    for raw in gcode.splitlines():
        head = raw.split(";", 1)[0].strip()
        if not head.startswith("G1"):
            out.append(raw)
            continue
        words = {word[0]: word[1:] for word in head.split() if len(word) > 1 and word[0] in "XYZE"}
        try:
            x = round(float(words.get("X", "nan")), 3)
            z = float(words["Z"]) if "Z" in words else None
            e = float(words["E"]) if "E" in words else None
        except ValueError:
            out.append(raw)
            continue
        if drop_layer is not None and z is not None and abs(z - drop_layer) < 0.05 and (xs_inside is None or x in xs_inside):
            continue
        scale = 1.0
        if e is not None and xs_inside is not None and x in xs_inside:
            scale = 2.0
        if e is not None and xs_outside is not None and x in xs_outside:
            scale = 0.5
        if scale != 1.0 and e is not None:
            raw = raw.replace(f"E{e:.2f}", f"E{e * scale:.2f}")
        out.append(raw)
    return "\n".join(out) + "\n"


class OldNewVerifierTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.old = _load_old()

    def _fixture(self, tmp: Path, inside_step: float, outside_step: float):
        from server.region_infill import CORE_Y_MACH_OFFSET_MM, SPARSE_INSET_MM, load_stl_triangles
        from server.threemf_modifiers import prepare_belt_3mf
        from tests.test_region_infill import _PART, _MODIFIER, _fill_xs, parallel_gcode
        from tests.test_threemf_modifiers import write_modifier_3mf

        src = tmp / "model.3mf"
        write_modifier_3mf(src, main=_PART, modifier=_MODIFIER, density="20%")
        _dest, meta = prepare_belt_3mf(src, dest_dir=tmp / "out")
        part = meta["placed_main_bounds"]
        region = meta["placed_modifiers"][0]
        inside = _fill_xs(region["xmin"], region["xmax"], inside_step)
        outside = _fill_xs(part["xmin"] + SPARSE_INSET_MM, region["xmin"], outside_step) + _fill_xs(
            region["xmax"], part["xmax"] - SPARSE_INSET_MM, outside_step
        )
        gcode = parallel_gcode(
            y_off=CORE_Y_MACH_OFFSET_MM,
            xs=outside + inside,
            mz0=4,
            mz1=12,
            model_y=12,
        )
        tris = load_stl_triangles(meta["placed_main_stl"])
        return src, gcode, part, region, tris, inside, outside, CORE_Y_MACH_OFFSET_MM

    def _both(self, gcode, part, region, tris, y_off):
        kwargs = dict(
            regions=[region],
            part_bounds=part,
            global_density_pct=26,
            y_off=y_off,
            part_tris=tris,
        )
        from server.region_infill import analyze_regions

        new = analyze_regions(gcode, **kwargs)
        old = self.old.analyze_regions(gcode, **kwargs)
        return old, new

    def test_measurements_match_on_good_and_defective_gcode(self):
        with tempfile.TemporaryDirectory() as tmp:
            src, gcode, part, region, tris, inside, outside, y_off = self._fixture(Path(tmp), 5.2, 4.0)
            del src
            inside_set = {round(x, 3) for x in inside}
            outside_set = {round(x, 3) for x in outside}
            # First extrusion layer's gantry Z from parallel_gcode: model_y + mid.
            drop_z = 12 + (4 + 12) / 2
            cases = {
                "good": gcode,
                "wrong_hardness_inside": _double_e(gcode, inside_set, None, None),
                "wrong_hardness_outside": _double_e(gcode, None, outside_set, None),
                "missing_region_layer": _double_e(gcode, inside_set, None, drop_z),
            }
            for name, text in cases.items():
                with self.subTest(name=name):
                    old, new = self._both(text, part, region, tris, y_off)
                    self.assertEqual(old, new)
                    self.assertGreaterEqual(len(new["regions"]), 1)
                    region_row = new["regions"][0]
                    for key in (
                        "measured_pct",
                        "length_mm",
                        "base_length_mm",
                        "area_in_mm2",
                        "area_out_mm2",
                        "overlap_mm3",
                        "overlap_fraction",
                        "layers",
                        "z_min_mm",
                        "z_max_mm",
                        "segments",
                        "verified",
                        "reason",
                    ):
                        self.assertIn(key, region_row)
                    if name == "good":
                        self.assertTrue(region_row["verified"], region_row)
                    else:
                        self.assertFalse(region_row["verified"], region_row)
                        self.assertTrue(region_row["reason"])


if __name__ == "__main__":
    unittest.main()
