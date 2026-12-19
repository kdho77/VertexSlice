"""Class 1 handedness recovery. Synthetic meshes only.

INCONCLUSIVE anatomy does not reject a file that already passed the other
checks. Authoritative foot_side / side metadata may name that file. A
confident anatomical side that disagrees with the metadata still fails.
Recovery is on the slice report. It is not written into the G-code.
"""
from __future__ import annotations

import subprocess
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

import native_orthotic  # noqa: E402
from check_travel_wall_crossings import apply_production_flags  # noqa: E402
from meshio import write_binary_stl  # noqa: E402
from native_orthotic import (  # noqa: E402
    NativeValidationError,
    authoritative_foot_side,
    foot_side_claims_from_stl,
    foot_side_claims_from_xml,
    resolve_handedness,
)
from server.chains.apex_core import _authority_for_slice, _native_percent  # noqa: E402
from server.final_gcode import inspect_final_gcode, validate_final_gcode  # noqa: E402
from server.printers import PrinterLimitError  # noqa: E402

_RECOVERY_MARKERS = (
    "handedness_recovery",
    "inconclusive_allowed",
    "authoritative_metadata",
    "recovered=",
    "conflict=confirmed",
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


def _rect(x0, x1, height):
    return [(x0, 0.0), (x1, 0.0), (x1, height), (x0, height)]


def _arch(x0, x1, z_left, z_right, frac=0.62):
    knee = x0 + (x1 - x0) * frac
    shelf = min(x1 - 1.0, knee + 10.0)
    return [(x0, 0.0), (x1, 0.0), (x1, z_right), (shelf, z_right), (knee, z_left), (x0, z_left)]


def _symmetric_sole():
    """Flat arch, narrow sidewalls, taller heel. The silhouette cannot name a foot."""
    specs = (
        (0, 120.0, 155.0, 3.0),
        (40, 118.0, 158.0, 4.0),
        (80, 116.0, 160.0, 8.0),
        (120, 118.0, 158.0, 14.0),
    )
    return _loft([(y, _rect(x0, x1, height)) for y, x0, x1, height in specs])


def _arched_sole():
    """Taller on +X so the frozen classifier can name the foot."""
    specs = (
        (0, 110, 165, 2.2, 8.0),
        (40, 105, 170, 3.0, 10.5),
        (80, 108, 168, 6.0, 14.0),
        (120, 118, 158, 10.0, 18.0),
    )
    return _loft([(y, _arch(x0, x1, z_left, z_right)) for y, x0, x1, z_left, z_right in specs])


def _heel_first_sole():
    """Same symmetric shell with the tall end at low belt Z."""
    specs = (
        (0, 120.0, 155.0, 14.0),
        (40, 118.0, 158.0, 8.0),
        (80, 116.0, 160.0, 4.0),
        (120, 118.0, 158.0, 3.0),
    )
    return _loft([(y, _rect(x0, x1, height)) for y, x0, x1, height in specs])


def _checks(report):
    return {item["check"]: item for item in report["checks"]}


def _assert_gcode_has_no_recovery(test, text: str) -> None:
    for marker in _RECOVERY_MARKERS:
        test.assertNotIn(marker, text)


class HandednessPolicyTests(unittest.TestCase):
    def test_inconclusive_without_metadata_is_not_a_failure(self):
        decision = resolve_handedness({"foot": "INCONCLUSIVE", "reason": "arch side not distinct"})
        self.assertTrue(decision["ok"])
        self.assertEqual(decision["foot"], "INCONCLUSIVE")
        self.assertEqual(decision["recovery"]["kind"], "inconclusive_allowed")
        self.assertTrue(decision["recovery"]["activated"])
        self.assertIsNone(decision["recovery"]["authoritative_foot"])
        self.assertIsNone(decision["recovery"]["resolved_foot"])
        self.assertEqual(decision["recovery"]["anatomical_reason"], "arch side not distinct")

    def test_authoritative_side_names_an_inconclusive_toolpath(self):
        authority = authoritative_foot_side([("request", "left")])
        decision = resolve_handedness(
            {"foot": "INCONCLUSIVE", "reason": "arch side not distinct"},
            authority,
        )
        self.assertTrue(decision["ok"])
        self.assertEqual(decision["foot"], "LEFT")
        self.assertEqual(decision["recovery"]["kind"], "authoritative_metadata")
        self.assertEqual(decision["recovery"]["resolved_foot"], "LEFT")
        self.assertEqual(decision["recovery"]["authoritative_sources"], ["request"])

    def test_confident_agreement_is_not_recovery(self):
        decision = resolve_handedness({"foot": "LEFT"}, authoritative_foot_side([("stl_header", "LEFT")]))
        self.assertTrue(decision["ok"])
        self.assertEqual(decision["detail"], "foot=LEFT")
        self.assertIsNone(decision["recovery"])

    def test_confident_conflict_fails_closed(self):
        decision = resolve_handedness({"foot": "RIGHT"}, "LEFT")
        self.assertFalse(decision["ok"])
        self.assertIn("conflict=confirmed", decision["detail"])
        self.assertIn("authoritative_foot=LEFT", decision["detail"])
        self.assertIsNone(decision["recovery"])
        self.assertEqual(decision["foot"], "RIGHT")

    def test_metadata_sources_that_disagree_fail_before_anatomy(self):
        record = authoritative_foot_side([("request", "LEFT"), ("3mf", "RIGHT")])
        decision = resolve_handedness({"foot": "INCONCLUSIVE", "reason": "arch side not distinct"}, record)
        self.assertFalse(decision["ok"])
        self.assertIn("conflict=confirmed", decision["detail"])
        self.assertIsNone(decision["recovery"])

    def test_unrecognized_side_is_invalid(self):
        record = authoritative_foot_side([("request", "BOTH")])
        decision = resolve_handedness({"foot": "LEFT"}, record)
        self.assertFalse(decision["ok"])
        self.assertIn("authoritative_foot=invalid", decision["detail"])
        self.assertIsNone(decision["recovery"])

    def test_classifier_error_still_fails(self):
        decision = resolve_handedness({"foot": "ERROR boom"}, "LEFT")
        self.assertFalse(decision["ok"])
        self.assertIn("foot=ERROR boom", decision["detail"])
        self.assertIsNone(decision["recovery"])

    def test_blank_claims_are_absent(self):
        record = authoritative_foot_side([("request", "  "), ("stl_header", "")])
        self.assertIsNone(record["foot_side"])
        self.assertIsNone(record["conflict"])
        self.assertIsNone(record["invalid"])

    def test_stl_and_3mf_read_explicit_keys_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            plain = directory / "plain.stl"
            tagged = directory / "tagged.stl"
            box = np.array(
                [
                    [[0, 0, 0], [1, 0, 0], [0, 1, 0]],
                    [[0, 0, 0], [0, 1, 0], [0, 0, 1]],
                ],
                dtype=np.float64,
            )
            write_binary_stl(plain, box, "synthetic insole")
            write_binary_stl(tagged, box, "foot_side=RIGHT; side=RIGHT")
            self.assertEqual(foot_side_claims_from_stl(plain), [])
            self.assertEqual(foot_side_claims_from_stl(tagged), ["RIGHT", "RIGHT"])
            ascii_path = directory / "ascii.stl"
            ascii_path.write_text("solid side=LEFT name\nfacet normal 0 0 0\nendsolid\n", encoding="utf-8")
            self.assertEqual(foot_side_claims_from_stl(ascii_path), ["LEFT"])
            self.assertEqual(foot_side_claims_from_stl(directory / "missing.stl"), [])
        xml = (
            '<metadata name="Application">OrthoCAD</metadata>'
            '<metadata name="foot_side">Left</metadata>'
            '<metadata key="name" value="shell"/>'
            '<metadata key="side" value="LEFT"/>'
        )
        self.assertEqual(foot_side_claims_from_xml(xml), ["LEFT", "Left"])
        self.assertEqual(foot_side_claims_from_xml("<metadata key=\"sparse_infill_density\" value=\"26%\"/>"), [])

    def test_placement_keeps_the_stl_and_records_the_header(self):
        from validation.stl_preprocess import prepare_orthocad_insole_stl

        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            box = np.array(
                [
                    [[0.0, 0.0, 0.0], [30.0, 0.0, 0.0], [0.0, 80.0, 0.0]],
                    [[30.0, 0.0, 0.0], [30.0, 80.0, 0.0], [0.0, 80.0, 0.0]],
                    [[0.0, 0.0, 0.0], [0.0, 80.0, 0.0], [0.0, 0.0, 8.0]],
                    [[0.0, 80.0, 0.0], [0.0, 80.0, 8.0], [0.0, 0.0, 8.0]],
                    [[30.0, 0.0, 0.0], [30.0, 0.0, 8.0], [30.0, 80.0, 0.0]],
                    [[30.0, 80.0, 0.0], [30.0, 0.0, 8.0], [30.0, 80.0, 8.0]],
                    [[0.0, 0.0, 0.0], [0.0, 0.0, 8.0], [30.0, 0.0, 0.0]],
                    [[30.0, 0.0, 0.0], [0.0, 0.0, 8.0], [30.0, 0.0, 8.0]],
                    [[0.0, 80.0, 0.0], [30.0, 80.0, 0.0], [0.0, 80.0, 8.0]],
                    [[30.0, 80.0, 0.0], [30.0, 80.0, 8.0], [0.0, 80.0, 8.0]],
                    [[0.0, 0.0, 8.0], [0.0, 80.0, 8.0], [30.0, 0.0, 8.0]],
                    [[30.0, 0.0, 8.0], [0.0, 80.0, 8.0], [30.0, 80.0, 8.0]],
                ],
                dtype=np.float64,
            )
            plain = directory / "plain.stl"
            tagged = directory / "tagged.stl"
            write_binary_stl(plain, box, "synthetic insole")
            write_binary_stl(tagged, box, "side=LEFT")
            _plain_path, plain_meta = prepare_orthocad_insole_stl(plain)
            tagged_path, tagged_meta = prepare_orthocad_insole_stl(tagged)
            self.assertNotIn("foot_side_claims", plain_meta)
            self.assertEqual(tagged_meta["foot_side_claims"], ["LEFT"])
            self.assertEqual(tagged_meta["foot_side_source"], "stl_header")
            self.assertEqual(Path(plain_meta["preprocessed_stl"]).read_bytes(), tagged_path.read_bytes())
            self.assertEqual(tagged_meta["foot_side_claims"], foot_side_claims_from_stl(tagged))

    def test_placement_reads_the_header_without_the_native_engine(self):
        """The handedness gate overlays placement files onto an image whose engine is unchanged."""
        script = r"""
import sys
from pathlib import Path
repo = Path(sys.argv[1])
sys.path[:0] = [str(repo), str(repo / "validation")]
assert "native_orthotic" not in sys.modules
from stl_preprocess import prepare_orthocad_insole_stl
from server.threemf_modifiers import _foot_side_claims
stl = Path(sys.argv[2])
_out, meta = prepare_orthocad_insole_stl(stl)
assert meta.get("foot_side_claims") == ["LEFT"], meta
assert meta.get("foot_side_source") == "stl_header"
claims = _foot_side_claims('<metadata name="side">RIGHT</metadata>', "")
assert claims == ["RIGHT"], claims
assert "native_orthotic" not in sys.modules
print("ok")
"""
        with tempfile.TemporaryDirectory() as tmp:
            tagged = Path(tmp) / "tagged.stl"
            box = np.array(
                [
                    [[0.0, 0.0, 0.0], [30.0, 0.0, 0.0], [0.0, 80.0, 0.0]],
                    [[30.0, 0.0, 0.0], [30.0, 80.0, 0.0], [0.0, 80.0, 0.0]],
                    [[0.0, 0.0, 0.0], [0.0, 80.0, 0.0], [0.0, 0.0, 8.0]],
                    [[0.0, 80.0, 0.0], [0.0, 80.0, 8.0], [0.0, 0.0, 8.0]],
                    [[30.0, 0.0, 0.0], [30.0, 0.0, 8.0], [30.0, 80.0, 0.0]],
                    [[30.0, 80.0, 0.0], [30.0, 0.0, 8.0], [30.0, 80.0, 8.0]],
                    [[0.0, 0.0, 0.0], [0.0, 0.0, 8.0], [30.0, 0.0, 0.0]],
                    [[30.0, 0.0, 0.0], [0.0, 0.0, 8.0], [30.0, 0.0, 8.0]],
                    [[0.0, 80.0, 0.0], [30.0, 80.0, 0.0], [0.0, 80.0, 8.0]],
                    [[30.0, 80.0, 0.0], [30.0, 80.0, 8.0], [0.0, 80.0, 8.0]],
                    [[0.0, 0.0, 8.0], [0.0, 80.0, 8.0], [30.0, 0.0, 8.0]],
                    [[30.0, 0.0, 8.0], [0.0, 80.0, 8.0], [30.0, 80.0, 8.0]],
                ],
                dtype=np.float64,
            )
            write_binary_stl(tagged, box, "side=LEFT")
            proc = subprocess.run(
                [sys.executable, "-c", script, str(REPO), str(tagged)],
                cwd=str(REPO),
                capture_output=True,
                text=True,
                check=False,
            )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("ok", proc.stdout)

    def test_request_and_file_claims_merge_without_a_process_change(self):
        self.assertEqual(_native_percent({"foot_side": "LEFT", "sparse_infill_density": "26%"}), 26)
        merged = _authority_for_slice(
            {"side": "RIGHT"},
            {"foot_side_claims": ["RIGHT"], "foot_side_source": "3mf"},
        )
        self.assertEqual(merged["foot_side"], "RIGHT")
        self.assertEqual(merged["sources"], ["request", "3mf"])
        conflict = _authority_for_slice({"foot_side": "LEFT"}, {"foot_side_claims": ["RIGHT"], "foot_side_source": "stl_header"})
        self.assertIn("conflict", conflict["conflict"])
        self.assertIsNone(_authority_for_slice({}, {}))

    def test_form_sides_normalize_and_reject_a_disagreement(self):
        from server.app import _form_foot_side

        self.assertIsNone(_form_foot_side(None, None))
        self.assertIsNone(_form_foot_side("  ", ""))
        self.assertEqual(_form_foot_side("left", None), "LEFT")
        self.assertEqual(_form_foot_side(None, "Right"), "RIGHT")
        self.assertEqual(_form_foot_side("LEFT", "left"), "LEFT")
        with self.assertRaises(ValueError):
            _form_foot_side("LEFT", "RIGHT")
        with self.assertRaises(ValueError):
            _form_foot_side("BOTH", None)


class HandednessSliceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        apply_production_flags()
        cls.sym_text, cls.sym_report = native_orthotic.build_gcode(_symmetric_sole(), density_percent=26)
        cls.left_text, cls.left_report = native_orthotic.build_gcode(
            _symmetric_sole(), density_percent=26, foot_side="LEFT"
        )
        cls.right_text, cls.right_report = native_orthotic.build_gcode(
            _symmetric_sole(), density_percent=26, foot_side="right"
        )
        cls.arch_text, cls.arch_report = native_orthotic.build_gcode(_arched_sole(), density_percent=26)
        foot = cls.arch_report["foot"]
        opposite = "RIGHT" if foot == "LEFT" else "LEFT"
        cls.same_text, cls.same_report = native_orthotic.build_gcode(
            _arched_sole(), density_percent=26, foot_side=foot
        )
        cls.opposite = opposite
        try:
            native_orthotic.build_gcode(_arched_sole(), density_percent=26, foot_side=opposite)
            cls.conflict = None
        except NativeValidationError as exc:
            cls.conflict = exc
        try:
            native_orthotic.build_gcode(_heel_first_sole(), density_percent=26, foot_side="LEFT")
            cls.heel = None
        except NativeValidationError as exc:
            cls.heel = exc

    def test_symmetric_inconclusive_recovers_with_valid_gcode(self):
        report = self.sym_report
        checks = _checks(report)
        self.assertTrue(report["ok"], report)
        self.assertEqual(report["foot"], "INCONCLUSIVE")
        self.assertTrue(checks["handedness"]["ok"], checks["handedness"])
        self.assertIn("recovered=inconclusive_allowed", checks["handedness"]["detail"])
        recovery = report["handedness_recovery"]
        self.assertTrue(recovery["activated"])
        self.assertEqual(recovery["kind"], "inconclusive_allowed")
        self.assertEqual(recovery["anatomical_foot"], "INCONCLUSIVE")
        self.assertTrue(recovery["anatomical_reason"])
        self.assertIsNone(recovery["resolved_foot"])
        for name in ("belt_start", "travel_inside", "print_direction", "e_sanity", "skin_bond", "wall_continuity"):
            self.assertTrue(checks[name]["ok"], checks[name])
        self.assertGreater(report["layers"], 50)
        self.assertIn("G1", self.sym_text)
        self.assertTrue(self.sym_text.endswith("\n"))
        _assert_gcode_has_no_recovery(self, self.sym_text)

    def test_authoritative_metadata_resolves_without_moving_bytes(self):
        self.assertEqual(self.left_text, self.sym_text)
        self.assertEqual(self.right_text, self.sym_text)
        self.assertEqual(self.left_report["foot"], "LEFT")
        self.assertEqual(self.right_report["foot"], "RIGHT")
        self.assertEqual(self.left_report["handedness_recovery"]["kind"], "authoritative_metadata")
        self.assertEqual(self.left_report["handedness_recovery"]["resolved_foot"], "LEFT")
        self.assertEqual(self.left_report["handedness_recovery"]["anatomical_foot"], "INCONCLUSIVE")
        _assert_gcode_has_no_recovery(self, self.left_text)
        checks = _checks(self.left_report)
        self.assertTrue(checks["print_direction"]["ok"], checks["print_direction"])
        self.assertTrue(checks["travel_inside"]["ok"], checks["travel_inside"])

    def test_confirmed_anatomical_conflict_is_rejected(self):
        self.assertIn(self.arch_report["foot"], ("LEFT", "RIGHT"))
        self.assertNotIn("handedness_recovery", self.arch_report)
        self.assertEqual(_checks(self.arch_report)["handedness"]["detail"], f"foot={self.arch_report['foot']}")
        self.assertEqual(self.same_text, self.arch_text)
        self.assertNotIn("handedness_recovery", self.same_report)
        self.assertIsNotNone(self.conflict, "opposite metadata was accepted")
        self.assertIn("handedness", str(self.conflict))
        self.assertIn("conflict=confirmed", str(self.conflict))
        failed = [item["check"] for item in self.conflict.report["checks"] if not item["ok"]]
        self.assertEqual(failed, ["handedness"])
        self.assertNotIn("handedness_recovery", self.conflict.report)
        _assert_gcode_has_no_recovery(self, self.arch_text)

    def test_heel_forward_still_fails_when_handedness_would_recover(self):
        self.assertIsNotNone(self.heel, "heel-first slice was accepted")
        checks = _checks(self.heel.report)
        self.assertIn("print_direction", str(self.heel))
        self.assertFalse(checks["print_direction"]["ok"], checks["print_direction"])
        self.assertTrue(checks["handedness"]["ok"], checks["handedness"])
        self.assertNotIn("handedness_recovery", self.heel.report)
        self.assertFalse(self.heel.report["ok"])

    def test_final_gcode_check_still_rejects_an_envelope_move(self):
        base = inspect_final_gcode(self.sym_text, "apex_v2")
        mutated = self.sym_text + "G1 X400.000 Y1.000 F1000\n"
        bad = inspect_final_gcode(mutated, "apex_v2")
        self.assertGreater(bad["x_limit"], base["x_limit"])
        with self.assertRaises(PrinterLimitError) as caught:
            validate_final_gcode(mutated, "apex_v2")
        self.assertIn("x_limit", str(caught.exception))
        self.assertEqual(mutated[: len(self.sym_text)], self.sym_text)

    def test_stl_header_side_reaches_slice_stl_and_matches_bytes(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            plain = directory / "plain.stl"
            tagged = directory / "tagged.stl"
            mesh = _symmetric_sole()
            write_binary_stl(plain, mesh, "synthetic insole")
            write_binary_stl(tagged, mesh, "foot_side=LEFT")
            plain_text, plain_report = native_orthotic.slice_stl(plain, density_percent=26)
            tagged_text, tagged_report = native_orthotic.slice_stl(tagged, density_percent=26)
        self.assertEqual(tagged_text, plain_text)
        self.assertEqual(plain_report["foot"], "INCONCLUSIVE")
        self.assertEqual(plain_report["handedness_recovery"]["kind"], "inconclusive_allowed")
        self.assertEqual(tagged_report["foot"], "LEFT")
        self.assertEqual(tagged_report["handedness_recovery"]["kind"], "authoritative_metadata")
        self.assertEqual(tagged_report["handedness_recovery"]["authoritative_sources"], ["stl_header"])
        _assert_gcode_has_no_recovery(self, tagged_text)
        _assert_gcode_has_no_recovery(self, plain_text)

    def test_3mf_metadata_is_a_claim(self):
        from server.threemf_modifiers import _foot_side_claims

        xml = '<model><metadata name="side">RIGHT</metadata></model>'
        settings = '<config><metadata key="foot_side" value="RIGHT"/></config>'
        self.assertEqual(_foot_side_claims(xml, settings), ["RIGHT", "RIGHT"])
        self.assertEqual(_foot_side_claims("<metadata name=\"Application\">OrthoCAD</metadata>", ""), [])
        record = authoritative_foot_side([("3mf", value) for value in _foot_side_claims(xml, settings)])
        self.assertEqual(record["foot_side"], "RIGHT")
        self.assertIsNone(record["conflict"])
        conflict = authoritative_foot_side([("3mf", value) for value in _foot_side_claims(xml, '<metadata key="side" value="LEFT"/>')])
        self.assertIn("RIGHT", conflict["conflict"])
        self.assertIn("LEFT", conflict["conflict"])


if __name__ == "__main__":
    unittest.main()
