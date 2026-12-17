"""Regional verification stays exact, and the G-code bytes stay exact.

Synthetic curved foot only. No patient mesh. The leader box and the engraved
loop are part of the input triangles; VertexSlice does not build either one.
The unmirrored mesh places as a right foot. The Y mirror places as a left foot.
"""
from __future__ import annotations

import hashlib
import os
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "experiments" / "native_slicer_handoff" / "engine"))

from server.chains.apex_core import run_apex_core  # noqa: E402
from server.chains.apex_light import run_apex_light  # noqa: E402
from server.region_infill import (  # noqa: E402
    _bottom_shell_zs,
    _index_sparse,
    _layer_heights,
    _segments_on,
    verify_sliced_regions,
)
from tests.test_apexcore_native import (  # noqa: E402
    _box_tris,
    _curved_forefoot_tris,
    _forefoot_pad_box,
    _l_cavity,
    _mesh_xml,
    _mirror_y,
    _write_stl,
)
from tests.test_region_infill import parallel_gcode  # noqa: E402

# sha256 of the G-code this fixture slices to on current main, except the three
# Extra Soft / Soft base rows. Those three are one outer wall and their infill
# reaches the outer wall, so their bytes differ on purpose. Every other row
# was re-locked to the bytes current main emits for the same mesh. built =
# unmirrored mesh (places RIGHT). mirrored = Y mirror (places LEFT).
_EXPECT = {
    "core_stl_built": ("a2e8f9520fd707ce8d7141fc247bfc816482a60ac5f83cfcc2d17b82695ff85f", "RIGHT", 0, None),
    "core_stl_mirrored": ("b80166d02f6001e2e83a8ee103e1cf2390c2cad87f265986c07aec51a4efded8", "LEFT", 0, None),
    "light_stl_built": ("d63c95c73fa862db01b9dfedaad95290bd4acf74a4b6a0da58d3afb095242b9c", "RIGHT", 0, None),
    "light_stl_mirrored": ("8b7ccbbad3e2a9b1731785b8294ff4c5d878da4f22221af12242b97c18adbbc6", "LEFT", 0, None),
    "core_3mf_built_26_20": ("0fa2878aed907a6a8c0da1e2d4cadbabd633ec943f6327bfa60dc0e5095c3002", "RIGHT", 0, [17.8]),
    "core_3mf_mirrored_26_20": ("0d9f033981a26d551b8d9f76fadb56638f69dc19a959e1f7e2631b90728d30fe", "LEFT", 0, [17.81]),
    "light_3mf_built_26_20": ("90bbca7b8176cc0ad07e0b031a8b36ca68183d765b04193be3bbf114248c6ede", "RIGHT", 0, [20.74]),
    "light_3mf_mirrored_26_20": ("ba8465a1e7f2265877060612df6849b32311633630dd198258e18fd74182dc96", "LEFT", 0, [20.61]),
    "diag_14_built_narrow": ("e559ca1c2c7332707fbcc3badf3aef4df2a5c489d25b2cc409c8f3a909539e3b", "RIGHT", 0, [14.34]),
    "diag_20_mirrored_wide": ("f1f70c7210c426bca64191ca26358efbaf536599b7959ee99cf04b4e717daeed", "LEFT", 0, [22.33]),
    "diag_26_built_engrave_narrow": ("4f7950dd54c6f86124d1e663d8c7689409adac9d80b0a7ec4eedfc340e1920ef", "RIGHT", 0, [26.45]),
    "diag_32_mirrored_leader_wide": ("6f4e5ab79afe81ce9b48b752055206cfe2a45ab4e8f6d4d233db3c65df30c25c", "LEFT", 30, [32.12]),
    "diag_38_built_wide": ("f37731ef530d87b3a13eb235e2a8ea0d32f3ff7fcf9787e3fb2af31c1c35b1df", "RIGHT", 0, [36.3]),
    "off_26_14_mirrored_narrow": ("ad9c2fb35b2a4a406764ca52ee17dfa6017e382c1a71eafa087c9307e628b6f3", "LEFT", 0, [14.56]),
    "off_26_32_built_wide": ("e89dabcb1d2ce39b659f7dae785e883037d6c38900fb8a02e6fffce02520c80c", "RIGHT", 0, [32.61]),
    "off_38_20_built_narrow": ("0c0c15d40cb891e4dca0c607c2c09c31450164a647dfdf08ae0847c91490752b", "RIGHT", 0, [18.94]),
    "off_20_38_mirrored_multi": ("04bcdaa5171a9512e015ca9a2cfb892dfb0691284703d78c47591f11a6255f85", "LEFT", 0, [36.84, 15.49]),
}


def _write_regions(path: Path, main, mods) -> None:
    import zipfile

    bodies = [_mesh_xml(2, main)]
    parts = ['  <part id="2" subtype="normal_part"><metadata key="name" value="shell"/></part>']
    comps = ['    <component objectid="2" transform="1 0 0 0 1 0 0 0 1 0 0 0"/>']
    for index, (box, density, name) in enumerate(mods, start=3):
        bodies.append(_mesh_xml(index, _box_tris(*box)))
        comps.append(f'    <component objectid="{index}" transform="1 0 0 0 1 0 0 0 1 0 0 0"/>')
        parts.append(
            f'  <part id="{index}" subtype="modifier_part">\n'
            f'   <metadata key="name" value="{name}"/>\n'
            f'   <metadata key="sparse_infill_density" value="{density}"/>\n'
            '   <metadata key="sparse_infill_pattern" value="gyroid"/>\n'
            "  </part>"
        )
    root = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<model unit="millimeter" xml:lang="en-US" '
        'xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02">\n'
        ' <metadata name="Application">OrthoCAD</metadata>\n'
        " <resources>\n" + "\n".join(bodies) + "\n"
        '  <object id="1" type="model">\n   <components>\n'
        + "\n".join(comps)
        + "\n   </components>\n  </object>\n </resources>\n"
        ' <build><item objectid="1" transform="1 0 0 0 1 0 0 0 1 0 0 0" printable="1"/></build>\n'
        "</model>\n"
    )
    settings = (
        '<?xml version="1.0" encoding="UTF-8"?>\n<config>\n <object id="1">\n'
        + "\n".join(parts)
        + "\n </object>\n</config>\n"
    )
    rels = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">\n'
        ' <Relationship Target="/3D/3dmodel.model" Id="rel-model" '
        'Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/>\n'
        "</Relationships>\n"
    )
    types = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">\n'
        ' <Default Extension="model" ContentType="application/vnd.ms-package.3dmanufacturing-3dmodel+xml"/>\n'
        "</Types>\n"
    )
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zout:
        zout.writestr("[Content_Types].xml", types)
        zout.writestr("_rels/.rels", rels)
        zout.writestr("3D/3dmodel.model", root)
        zout.writestr("Metadata/model_settings.config", settings)


def _first_extrude(gcode: str) -> str:
    for raw in gcode.splitlines():
        head = raw.split(";", 1)[0].strip()
        if head.startswith("G1") and " E" in head and " F" in head:
            return head
    return ""


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class RegionSpeedIdentityTest(unittest.TestCase):
    def test_grouped_segments_match_the_layer_scan(self):
        gcode = parallel_gcode(y_off=0.0, xs=[10.0, 20.0, 30.0], mz0=2.0, mz1=8.0, model_y=6.0, layers=4)
        gcode = ";Z:6.000\n" + gcode + ";Z:8.000\n;Z:8.000\n;Z:10\n"
        segments, grouped, heights, shells = _index_sparse(gcode, 0.0)
        self.assertEqual(heights, _layer_heights(gcode, segments))
        self.assertEqual(shells, _bottom_shell_zs(gcode))
        for height in heights:
            self.assertEqual(grouped.get(height, []), _segments_on(segments, height))

    def test_matrix_matches_the_pre_speedup_bytes_and_verdicts(self):
        old_core = os.environ.get("VS_APEX_CORE_NATIVE")
        old_light = os.environ.get("VERTEXSLICE_APEXLIGHT_NATIVE")
        os.environ["VS_APEX_CORE_NATIVE"] = "1"
        os.environ["VERTEXSLICE_APEXLIGHT_NATIVE"] = "1"
        try:
            self._matrix_matches_the_pre_speedup_bytes_and_verdicts()
        finally:
            if old_core is None:
                os.environ.pop("VS_APEX_CORE_NATIVE", None)
            else:
                os.environ["VS_APEX_CORE_NATIVE"] = old_core
            if old_light is None:
                os.environ.pop("VERTEXSLICE_APEXLIGHT_NATIVE", None)
            else:
                os.environ["VERTEXSLICE_APEXLIGHT_NATIVE"] = old_light

    def _matrix_matches_the_pre_speedup_bytes_and_verdicts(self):
        base = _curved_forefoot_tris()
        xs = [point[0] for tri in base for point in tri]
        ys = [point[1] for tri in base for point in tri]
        cx = (min(xs) + max(xs)) / 2.0
        leader = _box_tris(min(xs) + 30, max(ys) + 3, 0.4, min(xs) + 48, max(ys) + 16, 2.4)
        engraved = list(base) + _l_cavity(cx, 1.0, 3.4)
        with_leader = list(base) + leader
        mirrored = _mirror_y(base)
        mirrored_leader = _mirror_y(with_leader)
        narrow = _forefoot_pad_box(90.0, 130.0, 125.0, 145.0)
        wide = _forefoot_pad_box(70.0, 150.0, 100.0, 180.0)
        solid = _forefoot_pad_box(80.0, 110.0, 115.0, 165.0)
        fore = _forefoot_pad_box(60.0, 100.0, 110.0, 170.0)
        heel = _forefoot_pad_box(150.0, 200.0, 110.0, 170.0)
        # name, material, mesh, mods or None, base percent
        cases = [
            ("core_stl_built", "apex_core", base, None, 26),
            ("core_stl_mirrored", "apex_core", mirrored, None, 26),
            ("light_stl_built", "apex_light", base, None, 26),
            ("light_stl_mirrored", "apex_light", mirrored, None, 26),
            ("core_3mf_built_26_20", "apex_core", base, [(solid, "20%", "pad")], 26),
            ("core_3mf_mirrored_26_20", "apex_core", mirrored, [(solid, "20%", "pad")], 26),
            ("light_3mf_built_26_20", "apex_light", base, [(solid, "20%", "pad")], 26),
            ("light_3mf_mirrored_26_20", "apex_light", mirrored, [(solid, "20%", "pad")], 26),
            ("diag_14_built_narrow", "apex_core", base, [(narrow, "14%", "pad")], 14),
            ("diag_20_mirrored_wide", "apex_core", mirrored, [(wide, "20%", "pad")], 20),
            ("diag_26_built_engrave_narrow", "apex_core", engraved, [(narrow, "26%", "pad")], 26),
            ("diag_32_mirrored_leader_wide", "apex_core", mirrored_leader, [(wide, "32%", "pad")], 32),
            ("diag_38_built_wide", "apex_core", base, [(wide, "38%", "pad")], 38),
            ("off_26_14_mirrored_narrow", "apex_core", mirrored, [(narrow, "14%", "pad")], 26),
            ("off_26_32_built_wide", "apex_core", base, [(wide, "32%", "pad")], 26),
            ("off_38_20_built_narrow", "apex_core", base, [(narrow, "20%", "pad")], 38),
            ("off_20_38_mirrored_multi", "apex_core", mirrored, [(fore, "38%", "fore"), (heel, "14%", "heel")], 20),
        ]
        saved = {}
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name, material, mesh, mods, base_pct in cases:
                with self.subTest(name=name):
                    work = root / name
                    work.mkdir()
                    if mods is None:
                        src = work / "model.stl"
                        _write_stl(src, mesh)
                    else:
                        src = work / "model.3mf"
                        _write_regions(src, mesh, mods)
                    overrides = {"sparse_infill_density": f"{base_pct}%"}
                    if material == "apex_core":
                        path, stats = run_apex_core(src, work_dir=work / "out", process_overrides=overrides)
                    else:
                        path, stats = run_apex_light(src, work_dir=work / "out", process_overrides=overrides)
                    text = path.read_text(encoding="utf-8")
                    expect_sha, expect_foot, expect_leaders, expect_measured = _EXPECT[name]
                    pinned = text
                    if material == "apex_core":
                        from tests.approved_wall_feeds import assert_only_approved_wall_delta, revert_approved_wall_feeds

                        pinned = revert_approved_wall_feeds(text)
                        if pinned != text:
                            assert_only_approved_wall_delta(self, text, pinned, name)
                    else:
                        self.assertNotIn("Wall speeds up to 70/80 mm/s.", text)
                    self.assertEqual(_sha(pinned), expect_sha, name)
                    self.assertEqual(stats.get("native_foot"), expect_foot)
                    self.assertEqual(stats.get("native_leaders"), expect_leaders)
                    self.assertIn("; print_direction = toe_first", text)
                    first = _first_extrude(text)
                    self.assertIn("Y0.090", first)
                    self.assertTrue(first.endswith("F600"), first)
                    self.assertNotIn("\nM562", "\n" + text)
                    self.assertNotIn("\nM567", "\n" + text)
                    saved[name] = (src, text, stats)
                    if expect_measured is None:
                        self.assertNotIn("_region_placement", stats)
                        continue
                    fresh = verify_sliced_regions(
                        src, text, material=material, global_density_pct=base_pct, engine="native"
                    )
                    self.assertEqual(fresh["verified"], fresh["prepared"])
                    self.assertEqual([item["measured_pct"] for item in fresh["regions"]], expect_measured)
                    self.assertTrue(all(item["verified"] for item in fresh["regions"]))
                    placement = stats.get("_region_placement")
                    self.assertIsNotNone(placement)
                    reused = verify_sliced_regions(
                        src,
                        text,
                        material=material,
                        global_density_pct=base_pct,
                        engine="native",
                        placement=placement,
                    )
                    self.assertEqual(reused, fresh)
            plain, pad = saved["core_stl_built"], saved["core_3mf_built_26_20"]
            rejected = verify_sliced_regions(
                pad[0], plain[1], material="apex_core", global_density_pct=26, engine="native"
            )
            self.assertEqual(rejected["verified"], 0)
            self.assertFalse(rejected["regions"][0]["verified"])
            self.assertEqual(rejected["regions"][0]["measured_pct"], 25.85)
            self.assertIn("measured", rejected["regions"][0]["reason"])


if __name__ == "__main__":
    unittest.main()
