"""Regional hardness partitions. Native VertexSlice only.

Overlapping, nested, touching, and sliver modifier sections become disjoint
polygons. The shared area follows the prescription priority or OrthoCAD
order. A smaller pad does not win by area. Disjoint sections stay on the
polygons the sectioner built, and the G-code text does not carry telemetry.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "validation"))
sys.path.insert(0, str(REPO / "experiments" / "native_slicer_handoff" / "engine"))

from shapely.geometry import Point, box  # noqa: E402

from server.region_partition import (  # noqa: E402
    RULE_ORTHOCAD,
    RULE_ORDER,
    RULE_PRIORITY,
    partition_modifier_polygons,
    priority_rank,
)


def _regions(*specs):
    rows = []
    for spec in specs:
        row = {"percent": spec["percent"], "pattern": "gyroid"}
        for key in ("priority", "prescription_priority", "order", "prescription_order", "modifier_order"):
            if key in spec:
                row[key] = spec[key]
        rows.append(row)
    return rows


def _covered(poly, x, y) -> bool:
    if poly is None or poly.is_empty:
        return False
    return bool(poly.buffer(1e-7).covers(Point(x, y)))


class PartitionGeometryTest(unittest.TestCase):
    def test_partial_overlap_keeps_earlier_modifier(self):
        left = box(0, 0, 20, 10)
        right = box(10, 0, 30, 10)
        regions = _regions({"percent": 20}, {"percent": 38})
        out, stats = partition_modifier_polygons([left, right], regions)
        self.assertEqual(stats["overlap_count"], 1)
        self.assertEqual(stats["sliver_count"], 0)
        self.assertEqual(stats["priority_rule"], RULE_ORTHOCAD)
        self.assertGreaterEqual(stats["elapsed_ms"], 0.0)
        self.assertIs(out[0], left)
        self.assertLess(out[0].intersection(out[1]).area, 1e-6)
        self.assertTrue(_covered(out[0], 15, 5))
        self.assertFalse(_covered(out[1], 15, 5))
        self.assertTrue(_covered(out[1], 25, 5))
        self.assertTrue(out[0].is_valid and out[1].is_valid)

    def test_nested_smaller_pad_does_not_override_earlier_modifier(self):
        outer = box(0, 0, 30, 20)
        inner = box(10, 5, 14, 9)
        self.assertLess(inner.area, outer.area)
        out, stats = partition_modifier_polygons(
            [outer, inner],
            _regions({"percent": 38}, {"percent": 20}),
        )
        self.assertEqual(stats["priority_rule"], RULE_ORTHOCAD)
        self.assertGreater(stats["overlap_count"], 0)
        self.assertTrue(_covered(out[0], 12, 7))
        self.assertFalse(_covered(out[1], 12, 7))
        self.assertLess(out[0].intersection(out[1]).area, 1e-6)

    def test_explicit_priority_beats_list_order_and_area(self):
        """The small pad is listed first. A higher priority on the large pad wins."""
        small = box(10, 5, 14, 9)
        large = box(0, 0, 30, 20)
        self.assertLess(small.area, large.area)
        out, stats = partition_modifier_polygons(
            [small, large],
            _regions({"percent": 20, "priority": 1}, {"percent": 38, "priority": 5}),
        )
        self.assertEqual(stats["priority_rule"], RULE_PRIORITY)
        self.assertTrue(_covered(out[1], 12, 7))
        self.assertFalse(_covered(out[0], 12, 7))
        self.assertLess(priority_rank({"priority": 5}, 1), priority_rank({"priority": 1}, 0))

    def test_explicit_priority_lets_a_later_small_pad_win(self):
        outer = box(0, 0, 30, 20)
        inner = box(10, 5, 14, 9)
        out, stats = partition_modifier_polygons(
            [outer, inner],
            _regions({"percent": 38, "priority": 1}, {"percent": 20, "prescription_priority": 9}),
        )
        self.assertEqual(stats["priority_rule"], RULE_PRIORITY)
        self.assertTrue(_covered(out[1], 12, 7))
        self.assertFalse(_covered(out[0], 12, 7))
        self.assertTrue(_covered(out[0], 2, 2))

    def test_prescription_order_beats_list_position(self):
        first = box(0, 0, 15, 10)
        second = box(5, 0, 20, 10)
        out, stats = partition_modifier_polygons(
            [first, second],
            _regions({"percent": 20, "order": 4}, {"percent": 32, "prescription_order": 1}),
        )
        self.assertEqual(stats["priority_rule"], RULE_ORDER)
        self.assertTrue(_covered(out[1], 10, 5))
        self.assertFalse(_covered(out[0], 10, 5))
        self.assertTrue(_covered(out[0], 2, 5))
        self.assertTrue(_covered(out[1], 18, 5))

    def test_touching_edges_stay_on_the_original_polygons(self):
        left = box(0, 0, 10, 10)
        right = box(10, 0, 20, 10)
        polys = [left, right]
        out, stats = partition_modifier_polygons(polys, _regions({"percent": 20}, {"percent": 38}))
        self.assertEqual(stats["sliver_count"], 1)
        self.assertEqual(stats["overlap_count"], 0)
        self.assertIs(out[0], left)
        self.assertIs(out[1], right)
        self.assertEqual(left.intersection(right).area, 0.0)

    def test_micro_sliver_is_assigned_by_priority_not_area(self):
        wide = box(0, 0, 10, 10)
        sliver = box(9.98, 0, 20, 10)
        self.assertLess(wide.intersection(sliver).area, 1.0)
        self.assertGreater(wide.intersection(sliver).area, 0.0)
        out, stats = partition_modifier_polygons(
            [wide, sliver],
            _regions({"percent": 14}, {"percent": 38}),
        )
        self.assertEqual(stats["overlap_count"], 0)
        self.assertEqual(stats["sliver_count"], 1)
        self.assertTrue(_covered(out[0], 9.99, 5))
        self.assertFalse(_covered(out[1], 9.99, 5))
        self.assertTrue(_covered(out[1], 15, 5))
        self.assertLess(out[0].intersection(out[1]).area, 1e-6)
        # Reversed prescription: the later, larger-overlap owner is the sliver pad.
        flipped, flipped_stats = partition_modifier_polygons(
            [wide, sliver],
            _regions({"percent": 14, "priority": 1}, {"percent": 38, "priority": 3}),
        )
        self.assertEqual(flipped_stats["priority_rule"], RULE_PRIORITY)
        self.assertTrue(_covered(flipped[1], 9.99, 5))
        self.assertFalse(_covered(flipped[0], 9.99, 5))

    def test_three_mutually_overlapping_pads(self):
        pads = [box(0, 0, 12, 10), box(6, 0, 18, 10), box(10, 0, 24, 10)]
        out, stats = partition_modifier_polygons(
            pads,
            _regions({"percent": 20}, {"percent": 32}, {"percent": 38}),
        )
        self.assertGreaterEqual(stats["overlap_count"], 3)
        self.assertEqual(stats["priority_rule"], RULE_ORTHOCAD)
        for left in range(3):
            for right in range(left + 1, 3):
                self.assertLess(out[left].intersection(out[right]).area, 1e-6, (left, right))
        self.assertTrue(_covered(out[0], 11, 5))
        self.assertFalse(_covered(out[1], 11, 5))
        self.assertFalse(_covered(out[2], 11, 5))
        self.assertTrue(_covered(out[1], 16, 5))
        self.assertFalse(_covered(out[2], 16, 5))
        self.assertTrue(_covered(out[2], 22, 5))
        again, again_stats = partition_modifier_polygons(
            pads,
            _regions({"percent": 20}, {"percent": 32}, {"percent": 38}),
        )
        self.assertEqual(again_stats["overlap_count"], stats["overlap_count"])
        for left, right in zip(out, again):
            self.assertEqual(left.wkb, right.wkb)

    def test_disjoint_and_same_hardness_skip_partition(self):
        left = box(0, 0, 10, 10)
        right = box(12, 0, 22, 10)
        polys = [left, right]
        out, stats = partition_modifier_polygons(polys, _regions({"percent": 20}, {"percent": 38}))
        self.assertIsNone(stats)
        self.assertIs(out, polys)
        same = [box(0, 0, 15, 10), box(5, 0, 20, 10)]
        same_out, same_stats = partition_modifier_polygons(same, _regions({"percent": 26}, {"percent": 26}))
        self.assertIsNone(same_stats)
        self.assertIs(same_out, same)

    def test_modifier_order_field_is_a_prescription_order(self):
        first = box(0, 0, 10, 8)
        second = box(4, 0, 16, 8)
        out, stats = partition_modifier_polygons(
            [first, second],
            _regions({"percent": 20, "modifier_order": 2}, {"percent": 38, "modifier_order": 0}),
        )
        self.assertEqual(stats["priority_rule"], RULE_ORDER)
        self.assertTrue(_covered(out[1], 7, 4))
        self.assertFalse(_covered(out[0], 7, 4))


class ModifierMetadataTest(unittest.TestCase):
    def test_priority_metadata_is_optional_on_the_part(self):
        from server.threemf_modifiers import _parse_settings

        with_fields = """
        <config><object id="1">
          <part id="3" subtype="modifier_part">
            <metadata key="sparse_infill_density" value="20%"/>
            <metadata key="priority" value="4"/>
            <metadata key="prescription_order" value="2"/>
          </part>
        </object></config>
        """
        plain = """
        <config><object id="1">
          <part id="3" subtype="modifier_part">
            <metadata key="sparse_infill_density" value="38%"/>
          </part>
        </object></config>
        """
        ranked, _ids = _parse_settings(with_fields)
        bare, _ids = _parse_settings(plain)
        self.assertEqual(ranked[0]["priority"], 4.0)
        self.assertEqual(ranked[0]["order"], 2.0)
        self.assertNotIn("priority", bare[0])
        self.assertNotIn("order", bare[0])

    def test_native_regions_copy_priority_only_when_present(self):
        from server.chains.apex_core import _native_regions

        triangle = [((0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (0.0, 1.0, 0.0))]
        ranked = _native_regions(
            {
                "volume_subtypes": ["modifier_part"],
                "regions_applied": 1,
                "placed_modifiers": [
                    {
                        "triangles": triangle,
                        "density": 20,
                        "pattern": "gyroid",
                        "priority": 3,
                        "order": 1,
                    }
                ],
            },
            26,
        )
        bare = _native_regions(
            {
                "volume_subtypes": ["modifier_part"],
                "regions_applied": 1,
                "placed_modifiers": [{"triangles": triangle, "density": 20, "pattern": "gyroid"}],
            },
            26,
        )
        self.assertEqual(ranked[0]["priority"], 3)
        self.assertEqual(ranked[0]["order"], 1)
        self.assertNotIn("priority", bare[0])
        self.assertNotIn("order", bare[0])


_SAMPLE = REPO / "validation" / "test_models" / "orthocad_sample_top_insole.stl"
_TELEMETRY_TOKENS = (
    "region_partition",
    "prescription_priority",
    "prescription_order",
    "orthocad_modifier_order",
    "sliver_count",
    "elapsed_ms",
)


def _assert_clean(test, text: str) -> None:
    for token in _TELEMETRY_TOKENS:
        test.assertNotIn(token, text)


def _write_regions_3mf(path: Path, main_tris, modifiers: list[dict]) -> None:
    """Sample insole plus modifier boxes. Extra metadata is written only when set."""
    import zipfile

    from tests.test_apexcore_native import _box_tris, _mesh_xml

    bodies = [_mesh_xml(1, main_tris)]
    parts = [
        '    <part id="1" subtype="normal_part">\n      <metadata key="name" value="insole"/>\n    </part>'
    ]
    components = [
        '    <component p:path="/3D/Objects/slab.model" objectid="1" transform="1 0 0 0 1 0 0 0 1 0 0 0"/>'
    ]
    for index, modifier in enumerate(modifiers, start=2):
        bodies.append(_mesh_xml(index, _box_tris(*modifier["box"])))
        extra = ""
        for key, value in modifier.get("meta", {}).items():
            extra += f'      <metadata key="{key}" value="{value}"/>\n'
        parts.append(
            f'    <part id="{index}" subtype="modifier_part">\n'
            f'      <metadata key="name" value="{modifier["name"]}"/>\n'
            f'      <metadata key="sparse_infill_density" value="{modifier["percent"]}%"/>\n'
            '      <metadata key="sparse_infill_pattern" value="gyroid"/>\n'
            f"{extra}"
            "    </part>"
        )
        components.append(
            f'    <component p:path="/3D/Objects/slab.model" objectid="{index}" '
            'transform="1 0 0 0 1 0 0 0 1 0 0 0"/>'
        )
    sub = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<model unit="millimeter" xml:lang="en-US" '
        'xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02" '
        'xmlns:p="http://schemas.microsoft.com/3dmanufacturing/production/2015/06">\n'
        " <resources>\n" + "\n".join(bodies) + "\n </resources>\n <build/>\n</model>\n"
    )
    root = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<model unit="millimeter" xml:lang="en-US" '
        'xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02" '
        'xmlns:p="http://schemas.microsoft.com/3dmanufacturing/production/2015/06" '
        'requiredextensions="p">\n'
        ' <metadata name="Application">OrcaSlicer-2.3.0</metadata>\n'
        " <resources>\n  <object id=\"10\" type=\"model\">\n   <components>\n"
        + "\n".join(components)
        + "\n   </components>\n  </object>\n </resources>\n"
        ' <build>\n  <item objectid="10" transform="1 0 0 0 1 0 0 0 1 0 0 0" printable="1"/>\n </build>\n</model>\n'
    )
    settings = (
        '<?xml version="1.0" encoding="UTF-8"?>\n<config>\n  <object id="10">\n'
        + "\n".join(parts)
        + "\n  </object>\n</config>\n"
    )
    rels = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">\n'
        ' <Relationship Target="/3D/3dmodel.model" Id="rel-1" '
        'Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/>\n'
        "</Relationships>\n"
    )
    model_rels = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">\n'
        ' <Relationship Target="/3D/Objects/slab.model" Id="rel-1" '
        'Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/>\n'
        "</Relationships>\n"
    )
    types = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">\n'
        ' <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>\n'
        ' <Default Extension="model" ContentType="application/vnd.ms-package.3dmanufacturing-3dmodel+xml"/>\n'
        "</Types>\n"
    )
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zout:
        zout.writestr("[Content_Types].xml", types)
        zout.writestr("_rels/.rels", rels)
        zout.writestr("3D/3dmodel.model", root)
        zout.writestr("3D/_rels/3dmodel.model.rels", model_rels)
        zout.writestr("3D/Objects/slab.model", sub)
        zout.writestr("Metadata/model_settings.config", settings)


def _winner_of_shared(raw, partitioned):
    """Representative point of the raw shared area, and which result covers it."""
    from shapely.ops import unary_union

    shared = raw[0]
    for poly in raw[1:]:
        shared = shared.intersection(poly)
    if shared.is_empty or shared.area <= 1e-8:
        return None, None
    point = shared.representative_point()
    owners = [
        index
        for index, poly in enumerate(partitioned)
        if poly is not None and not poly.is_empty and poly.buffer(1e-5).covers(point)
    ]
    return point, owners


class NativePartitionSliceTest(unittest.TestCase):
    def _run(self, modifiers):
        import tempfile

        import native_orthotic
        from meshio import read_stl

        from server.chains.apex_core import _native_regions
        from server.region_infill import verify_sliced_regions
        from server.threemf_modifiers import prepare_belt_3mf

        tris = [tuple(map(tuple, tri)) for tri in read_stl(_SAMPLE)]
        work = Path(tempfile.mkdtemp(prefix="region_partition_"))
        self.addCleanup(lambda: __import__("shutil").rmtree(work, ignore_errors=True))
        src = work / "model.3mf"
        _write_regions_3mf(src, tris, modifiers)
        _dest, meta = prepare_belt_3mf(
            src, dest_dir=work / "prep", x_center_mm=140, print_direction="toe_first"
        )
        regions = _native_regions(meta, 26)
        text, report = native_orthotic.slice_stl(
            meta["placed_main_stl"],
            density_percent=26,
            regions=regions,
            printer="apex_v2",
        )
        measured = verify_sliced_regions(
            src, text, material="apex_core", global_density_pct=26, engine="native", placement=meta
        )
        return text, report, meta, regions, measured

    def test_partial_overlap_preserves_hardness_and_validates(self):
        text, report, _meta, regions, measured = self._run(
            [
                {"name": "heel", "box": (110, -40, 2.4, 128, 40, 6.8), "percent": 38},
                {"name": "fore", "box": (120, -40, 2.4, 142, 40, 6.8), "percent": 20},
            ]
        )
        _assert_clean(self, text)
        self.assertIn("regions 20%, 38%.", text)
        stats = report["region_partition"]
        self.assertGreater(stats["overlap_count"], 0)
        self.assertEqual(stats["priority_rule"], RULE_ORTHOCAD)
        self.assertGreaterEqual(stats["elapsed_ms"], 0.0)
        by_id = {item["id"]: item for item in measured["regions"]}
        self.assertTrue(by_id["2"]["verified"], by_id["2"])
        self.assertTrue(by_id["3"]["verified"], by_id["3"])
        self.assertLessEqual(abs(by_id["2"]["measured_pct"] - 38.0), 3.5)
        self.assertLessEqual(abs(by_id["3"]["measured_pct"] - 20.0), 3.5)
        owned = self._ownership(regions)
        self.assertEqual(owned, 0)

    def test_nested_small_pad_loses_to_explicit_priority(self):
        text, report, meta, regions, measured = self._run(
            [
                {
                    "name": "small",
                    "box": (118, -18, 3.0, 128, 18, 5.6),
                    "percent": 20,
                    "meta": {"priority": "1"},
                },
                {
                    "name": "large",
                    "box": (110, -40, 2.4, 140, 40, 6.8),
                    "percent": 38,
                    "meta": {"priority": "6"},
                },
            ]
        )
        _assert_clean(self, text)
        self.assertEqual(meta["placed_modifiers"][0]["priority"], 1.0)
        self.assertEqual(meta["placed_modifiers"][1]["priority"], 6.0)
        self.assertEqual(regions[1]["priority"], 6.0)
        self.assertEqual(report["region_partition"]["priority_rule"], RULE_PRIORITY)
        by_id = {item["id"]: item for item in measured["regions"]}
        self.assertTrue(by_id["3"]["verified"], by_id["3"])
        self.assertLessEqual(abs(by_id["3"]["measured_pct"] - 38.0), 3.5)
        self.assertTrue(by_id["2"]["verified"], by_id["2"])
        self.assertEqual(by_id["2"]["reason"], "exclusive area assigned to a higher-priority modifier")
        self.assertEqual(self._ownership(regions), 1)

    def test_touch_sliver_and_triple_overlap_slice(self):
        touch_text, touch_report, _meta, touch_regions, _measured = self._run(
            [
                {"name": "left", "box": (110, -40, 2.4, 124, 40, 6.8), "percent": 32},
                {"name": "right", "box": (124, -40, 2.4, 140, 40, 6.8), "percent": 20},
            ]
        )
        _assert_clean(self, touch_text)
        self._assert_disjoint(touch_regions)
        if touch_report.get("region_partition"):
            self.assertEqual(touch_report["region_partition"]["priority_rule"], RULE_ORTHOCAD)
        sliver_text, sliver_report, _meta, sliver_regions, sliver_measured = self._run(
            [
                {"name": "wide", "box": (110, -40, 2.4, 126, 40, 6.8), "percent": 14},
                {"name": "sliver", "box": (125.85, -40, 2.4, 142, 40, 6.8), "percent": 38},
            ]
        )
        _assert_clean(self, sliver_text)
        stats = sliver_report["region_partition"]
        self.assertGreater(stats["sliver_count"] + stats["overlap_count"], 0)
        self.assertEqual(stats["priority_rule"], RULE_ORTHOCAD)
        self._assert_disjoint(sliver_regions)
        self.assertEqual(self._ownership(sliver_regions), 0)
        by_id = {item["id"]: item for item in sliver_measured["regions"]}
        self.assertTrue(by_id["2"]["verified"], by_id["2"])
        self.assertTrue(by_id["3"]["verified"], by_id["3"])
        triple_text, triple_report, _meta, triple_regions, _triple_measured = self._run(
            [
                {"name": "a", "box": (108, -40, 2.4, 128, 40, 6.8), "percent": 20},
                {"name": "b", "box": (116, -40, 2.4, 136, 40, 6.8), "percent": 32},
                {"name": "c", "box": (124, -40, 2.4, 142, 40, 6.8), "percent": 38},
            ]
        )
        _assert_clean(self, triple_text)
        self.assertGreater(triple_report["region_partition"]["overlap_count"], 0)
        self.assertEqual(triple_report["region_partition"]["priority_rule"], RULE_ORTHOCAD)
        self._assert_disjoint(triple_regions)
        # The common overlap belongs to the earliest OrthoCAD modifier. The
        # middle pad still beats the later one on their own overlap, which is
        # the wider of those two pads.
        self.assertEqual(self._ownership(triple_regions), 0)
        self.assertEqual(self._pair_owner(triple_regions, 1, 2), 1)

    def test_disjoint_pads_match_byte_for_byte_and_skip_partition(self):
        modifiers = [
            {"name": "heel", "box": (108, -40, 2.4, 118, 40, 6.8), "percent": 38},
            {"name": "fore", "box": (132, -40, 2.4, 144, 40, 6.8), "percent": 20},
        ]
        first, first_report, _meta, regions, measured = self._run(modifiers)
        second, second_report, _meta2, _regions2, _measured2 = self._run(modifiers)
        self.assertEqual(first, second)
        self.assertNotIn("region_partition", first_report)
        self.assertNotIn("region_partition", second_report)
        _assert_clean(self, first)
        self.assertIn("regions 20%, 38%.", first)
        for item in measured["regions"]:
            self.assertTrue(item["verified"], item)
        import native_orthotic
        from shapely.ops import unary_union

        groups = [
            native_orthotic.sections_of(self._as_tris(region), 0.0, physical_endpoint=False) for region in regions
        ]
        # Rebuild the layer list the slicer used and require the original polygons.
        planes = {}
        for index, group in enumerate(groups):
            for item in group:
                planes.setdefault(item["c"], {})[index] = unary_union(item["polys"])
        dummy_sections = [{"c": c} for c in sorted(planes)]
        # _modifier_layers sections the triangles again. Compare its output to these unions.
        layers, telemetry = native_orthotic._modifier_layers(dummy_sections, regions, 0.0)
        self.assertIsNone(telemetry)
        compared = 0
        for section, mods in zip(dummy_sections, layers):
            expected = []
            for group in groups:
                match = next((item for item in group if abs(item["c"] - section["c"]) < 1e-6), None)
                if match is None:
                    continue
                expected.append(unary_union(match["polys"]))
            self.assertEqual(len(mods), len(expected))
            for (poly, _percent, _scale), want in zip(mods, expected):
                self.assertLess(want.symmetric_difference(poly).area, 1e-6)
                compared += 1
        self.assertGreater(compared, 0)

    def _as_tris(self, region):
        import numpy as np

        return np.asarray(region["triangles"], dtype=np.float64)

    def _assert_disjoint(self, regions):
        import native_orthotic

        layers, _telemetry = native_orthotic._modifier_layers(
            [
                {"c": item["c"]}
                for item in native_orthotic.sections_of(self._as_tris(regions[0]), 0.0, physical_endpoint=False)
            ],
            regions,
            0.0,
        )
        checked = 0
        for mods in layers:
            if len(mods) < 2:
                continue
            for left in range(len(mods)):
                for right in range(left + 1, len(mods)):
                    self.assertLess(mods[left][0].intersection(mods[right][0]).area, 1e-3)
                    checked += 1
        self.assertGreater(checked, 0)

    def _ownership(self, regions) -> int:
        """Index of the partitioned polygon that owns the raw shared area."""
        import native_orthotic
        from shapely.ops import unary_union

        groups = [
            native_orthotic.sections_of(self._as_tris(region), 0.0, physical_endpoint=False) for region in regions
        ]
        planes = {}
        for index, group in enumerate(groups):
            for item in group:
                planes.setdefault(item["c"], {})[index] = unary_union(item["polys"])
        dummy = [{"c": c} for c in sorted(planes) if len(planes[c]) == len(regions)]
        layers, _telemetry = native_orthotic._modifier_layers(dummy, regions, 0.0)
        for section, mods in zip(dummy, layers):
            raw_map = planes[section["c"]]
            if len(raw_map) != len(regions) or len(mods) != len(regions):
                continue
            raw = [raw_map[index] for index in range(len(regions))]
            _point, owners = _winner_of_shared(raw, [poly for poly, _p, _s in mods])
            if not owners:
                continue
            if len(owners) == 1:
                return owners[0]
            self.fail(f"shared point owned by {owners}")
        self.fail("no shared modifier section")

    def _pair_owner(self, regions, left: int, right: int) -> int:
        """Which of two modifiers keeps their positive shared area."""
        import native_orthotic
        from shapely.ops import unary_union

        groups = [
            native_orthotic.sections_of(self._as_tris(regions[index]), 0.0, physical_endpoint=False)
            for index in (left, right)
        ]
        planes = {}
        for slot, group in enumerate(groups):
            for item in group:
                planes.setdefault(item["c"], {})[slot] = unary_union(item["polys"])
        present = [c for c, raw_map in planes.items() if len(raw_map) == 2]
        dummy = [{"c": c} for c in sorted(present)]
        layers, _telemetry = native_orthotic._modifier_layers(dummy, [regions[left], regions[right]], 0.0)
        for section, mods in zip(dummy, layers):
            raw_map = planes[section["c"]]
            if len(raw_map) != 2 or len(mods) != 2:
                continue
            raw = [raw_map[0], raw_map[1]]
            _point, owners = _winner_of_shared(raw, [poly for poly, _p, _s in mods])
            if not owners:
                continue
            if len(owners) == 1:
                return (left, right)[owners[0]]
            self.fail(f"shared point owned by {owners}")
        self.fail(f"no shared section between modifiers {left} and {right}")


if __name__ == "__main__":
    unittest.main()
