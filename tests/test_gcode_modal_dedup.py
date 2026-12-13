"""Modal M106, F, and relative E0 dedupe. Decoded motion stays identical.

The mesh is a synthetic tapered wedge. No patient name, order id, or scanned STL.
"""

from __future__ import annotations

import sys
import unittest
from decimal import Decimal
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
ENGINE = REPO / "experiments" / "native_slicer_handoff" / "engine"
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(ENGINE))

from gcode_modal_dedup import (  # noqa: E402
    decode_motions,
    dedupe_modal_commands,
    measure_gcode,
)

MATERIALS = ("apex_core", "apex_comfort", "apex_forge", "apex_bounce", "apex_light")
PRESETS = (14, 20, 26, 32, 38)


def _assert_same_motion(test: unittest.TestCase, before: str, after: str) -> None:
    left = decode_motions(before)
    right = decode_motions(after)
    test.assertEqual(len(left), len(right), f"motion count {len(left)} vs {len(right)}")
    for index, (old, new) in enumerate(zip(left, right)):
        test.assertEqual(old.x, new.x, f"motion {index} X")
        test.assertEqual(old.y, new.y, f"motion {index} Y")
        test.assertEqual(old.z, new.z, f"motion {index} Z")
        test.assertEqual(old.e, new.e, f"motion {index} E")
        test.assertEqual(old.e_delta, new.e_delta, f"motion {index} E delta")
        test.assertEqual(old.f, new.f, f"motion {index} F {old.f} vs {new.f}")
        test.assertEqual(old.fans, new.fans, f"motion {index} fans {old.fans} vs {new.fans}")


class ModalWordTests(unittest.TestCase):
    def test_feed_is_shared_by_travel_extrude_retract_and_zhop(self):
        raw = "\n".join(
            [
                "M83",
                "G1 X0.000 Y0.000 F12720",
                "G1 X10.000 Y0.000 E1.00000 F2100",
                "G1 X20.000 Y0.000 E1.00000 F2100",
                "G1 E-1.5 F1800",
                "G1 X30.000 Y1.000 F12720",
                "G1 X40.000 Y1.000 F12720",
                "G1 E1.50 F1800",
                "G1 Z0.651 F12720",
                "G1 Z1.301 F12720",
                "",
            ]
        )
        out = dedupe_modal_commands(raw)
        self.assertIn("G1 X0.000 Y0.000 F12720", out)
        self.assertIn("G1 X10.000 Y0.000 E1.00000 F2100", out)
        self.assertIn("G1 X20.000 Y0.000 E1.00000\n", out)
        self.assertIn("G1 E-1.5 F1800", out)
        self.assertIn("G1 X30.000 Y1.000 F12720", out)
        self.assertIn("G1 X40.000 Y1.000\n", out)
        self.assertIn("G1 E1.50 F1800", out)
        self.assertIn("G1 Z0.651 F12720", out)
        self.assertIn("G1 Z1.301\n", out)
        _assert_same_motion(self, raw, out)
        self.assertEqual(dedupe_modal_commands(out), out)

    def test_feed_is_restated_after_a_macro_g28_and_a_unit_change(self):
        raw = "\n".join(
            [
                "G1 X0 Y0 F500",
                "PRINT_START",
                "G1 X1 Y0 F500",
                "G28 X",
                "G1 X2 Y0 F500",
                "G20",
                "G1 X3 Y0 F500",
                "UNKNOWN_MACRO",
                "G1 X4 Y0 F500",
                "",
            ]
        )
        out = dedupe_modal_commands(raw)
        for line in (
            "G1 X0 Y0 F500",
            "G1 X1 Y0 F500",
            "G1 X2 Y0 F500",
            "G1 X3 Y0 F500",
            "G1 X4 Y0 F500",
        ):
            self.assertIn(line, out)
        _assert_same_motion(self, raw, out)

    def test_safe_macros_do_not_force_the_next_feed_or_fan(self):
        raw = "\n".join(
            [
                "M83",
                "G1 X0 Y0 F2100",
                "SET_PRESSURE_ADVANCE ADVANCE=0.05",
                "G1 X1 Y0 F2100",
                "M106 S89.2",
                "M106 P1 S45",
                "SET_PRINT_STATS_INFO CURRENT_LAYER=2",
                "M106 S89.2",
                "M106 P1 S45",
                "G1 X2 Y0 F2100",
                "",
            ]
        )
        out = dedupe_modal_commands(raw)
        self.assertEqual(out.count("M106 S89.2"), 1)
        self.assertEqual(out.count("M106 P1 S45"), 1)
        self.assertIn("G1 X1 Y0\n", out)
        self.assertIn("G1 X2 Y0\n", out)
        _assert_same_motion(self, raw, out)

    def test_fan_channels_are_independent_and_m107_is_kept(self):
        raw = "\n".join(
            [
                "M106 S127",
                "M106 P0 S127",
                "M106 P1 S63",
                "M106 P2 S10",
                "M106 S127",
                "M106 P1 S63",
                "M106 P2 S11",
                "G1 X1 Y1 F100",
                "M106 S0",
                "M106 P1 S0",
                "M107",
                "M107 P2",
                "G1 X2 Y1 F100",
                "",
            ]
        )
        out = dedupe_modal_commands(raw)
        self.assertEqual(sum(1 for line in out.splitlines() if line == "M106 S127"), 1)
        self.assertNotIn("M106 P0 S127", out)
        self.assertEqual(out.count("M106 P1 S63"), 1)
        self.assertIn("M106 P2 S10", out)
        self.assertIn("M106 P2 S11", out)
        self.assertIn("M106 S0", out)
        self.assertIn("M106 P1 S0", out)
        self.assertIn("M107\n", out)
        self.assertIn("M107 P2", out)
        _assert_same_motion(self, raw, out)
        fans = decode_motions(out)[0].fans
        self.assertEqual(fans, ((0, Decimal(127)), (1, Decimal(63)), (2, Decimal(11))))

    def test_relative_e0_is_removed_and_absolute_e0_is_kept(self):
        relative = "\n".join(
            [
                "M83 ;relative extrusion mode",
                "G92 E0",
                "G1 X0.000 Y0.000 E1.00000 F600",
                "G1 X1.000 Y0.000 E0.00000 F360",
                "G1 X1.000 Y0.500 E0.00000 F360",
                "G1 E-1.5 F1800",
                "G1 E0.50 F1800",
                "",
            ]
        )
        absolute = "\n".join(
            [
                "M82 ;absolute extrusion mode",
                "G92 E0",
                "G1 X0.000 Y0.000 E1.00000 F600",
                "G1 X1.000 Y0.000 E0.00000 F360",
                "",
            ]
        )
        unknown = "\n".join(
            [
                "G1 X1.000 Y0.000 E0.00000 F360",
                "",
            ]
        )
        rel_out = dedupe_modal_commands(relative)
        abs_out = dedupe_modal_commands(absolute)
        unk_out = dedupe_modal_commands(unknown)
        self.assertNotIn("E0.00000", rel_out)
        self.assertIn("G1 X1.000 Y0.000 F360", rel_out)
        self.assertIn("G1 X1.000 Y0.500\n", rel_out)
        self.assertIn("G1 E-1.5 F1800", rel_out)
        # The prime repeats the retract feed, so the F word is omitted.
        self.assertIn("G1 E0.50\n", rel_out)
        self.assertIn("E0.00000", abs_out)
        self.assertIn("E0.00000", unk_out)
        _assert_same_motion(self, relative, rel_out)
        _assert_same_motion(self, absolute, abs_out)
        _assert_same_motion(self, unknown, unk_out)
        rel_moves = decode_motions(rel_out)
        self.assertEqual(rel_moves[1].e_delta, 0)
        self.assertEqual(rel_moves[1].e, rel_moves[0].e)
        abs_moves = decode_motions(abs_out)
        self.assertEqual(abs_moves[1].e, 0)
        self.assertNotEqual(abs_moves[0].e, abs_moves[1].e)

    def test_m82_after_a_macro_blocks_e0_removal_until_m83(self):
        raw = "\n".join(
            [
                "M83",
                "G1 X0 Y0 E0.00000 F100",
                "PRINT_START",
                "G1 X1 Y0 E0.00000 F100",
                "M83",
                "G1 X2 Y0 E0.00000 F100",
                "",
            ]
        )
        out = dedupe_modal_commands(raw)
        self.assertNotIn("G1 X0 Y0 E0.00000", out)
        self.assertIn("G1 X1 Y0 E0.00000 F100", out)
        self.assertNotIn("G1 X2 Y0 E0.00000", out)
        _assert_same_motion(self, raw, out)

    def test_acceleration_lines_are_not_rewritten(self):
        raw = "\n".join(
            [
                "M201 X5000 Y5000 Z100 E5000",
                "M203 X500 Y500 Z20 E60",
                "M204 P10000 R1000 T10000",
                "M205 X10.00 Y10.00 Z0.40 E2.50 ; sets the jerk limits, mm/sec",
                "M83",
                "G1 X1 Y1 E0.10000 F2100",
                "G1 X2 Y1 E0.10000 F2100",
                "",
            ]
        )
        out = dedupe_modal_commands(raw)
        for line in raw.splitlines():
            if line.startswith(("M201", "M203", "M204", "M205")):
                self.assertIn(line, out.splitlines())
        _assert_same_motion(self, raw, out)

    def test_commented_m106_and_the_end_retract_stay(self):
        raw = "\n".join(
            [
                "M83",
                "M106 S127",
                ";M106 P3 S0",
                "G1 X1 Y1 F12720",
                "G1 E-1 ; Retract 1mm",
                "",
            ]
        )
        out = dedupe_modal_commands(raw)
        self.assertIn(";M106 P3 S0", out)
        self.assertIn("G1 E-1 ; Retract 1mm", out)
        self.assertIn("M106 S127", out)
        _assert_same_motion(self, raw, out)


def _wedge_tris():
    """Tapered synthetic wedge. Not a foot, and not a scan."""
    import numpy as np

    x_near = (100.0, 160.0)
    x_far = (125.0, 145.0)
    y0, y1, z0, z1 = 0.0, 18.0, 0.0, 5.0
    verts = [
        (x_near[0], y0, z0),
        (x_near[1], y0, z0),
        (x_far[1], y1, z0),
        (x_far[0], y1, z0),
        (x_near[0], y0, z1),
        (x_near[1], y0, z1),
        (x_far[1], y1, z1),
        (x_far[0], y1, z1),
    ]
    faces = (
        (0, 2, 1),
        (0, 3, 2),
        (4, 5, 6),
        (4, 6, 7),
        (0, 1, 5),
        (0, 5, 4),
        (2, 3, 7),
        (2, 7, 6),
        (1, 2, 6),
        (1, 6, 5),
        (0, 4, 7),
        (0, 7, 3),
    )
    return np.asarray([[verts[i], verts[j], verts[k]] for i, j, k in faces], dtype=float)


# Foot classifiers. The wedge is not a foot, so these two fail closed.
# Every toolpath gate, including travel_inside after E0 is stripped, must pass.
_ORIENTATION_CHECKS = frozenset({"handedness", "print_direction"})


def _failed_checks(report) -> set[str]:
    return {item["check"] for item in report["checks"] if not item["ok"]}


class SliceEquivalenceTest(unittest.TestCase):
    """Verbose emitter output versus production dedupe, every material and preset."""

    @classmethod
    def setUpClass(cls):
        import native_orthotic
        from server.chains.apex_core import _core_emit

        cls.engine = native_orthotic
        cls._saved_validate = native_orthotic._validate

        def _return_report(sections, plans, moves, text):
            try:
                return cls._saved_validate(sections, plans, moves, text)
            except native_orthotic.NativeValidationError as exc:
                return exc.report

        native_orthotic._validate = _return_report
        cls.tris = _wedge_tris()
        cls.rows = {}
        for material in MATERIALS:
            for percent in PRESETS:
                kwargs = {"material": material, "density_percent": percent}
                if material != "apex_light":
                    kwargs["emit"] = _core_emit(material)
                verbose, report = native_orthotic.build_gcode(cls.tris, dedupe=False, **kwargs)
                cls.rows[(material, percent)] = (verbose, report)

    @classmethod
    def tearDownClass(cls):
        cls.engine._validate = cls._saved_validate

    def test_decoded_motion_matches_and_default_slice_is_the_deduped_text(self):
        import native_orthotic
        from server.chains.apex_core import _core_emit

        print(
            "material preset m106_before m106_after f_before f_after "
            "e0_before e0_after lines_before lines_after bytes_before bytes_after",
            flush=True,
        )
        for (material, percent), (verbose, report) in self.rows.items():
            self.assertGreater(report["layers"], 10, f"{material} {percent}")
            self.assertLessEqual(
                _failed_checks(report),
                _ORIENTATION_CHECKS,
                f"{material} {percent} verbose toolpath",
            )
            deduped = dedupe_modal_commands(verbose)
            produced, produced_report = native_orthotic.build_gcode(
                self.tris,
                dedupe=True,
                material=material,
                density_percent=percent,
                emit=None if material == "apex_light" else _core_emit(material),
            )
            self.assertEqual(produced, deduped, f"{material} {percent} production text")
            self.assertLessEqual(
                _failed_checks(produced_report),
                _ORIENTATION_CHECKS,
                f"{material} {percent} deduped toolpath",
            )
            _assert_same_motion(self, verbose, deduped)
            self.assertEqual(dedupe_modal_commands(deduped), deduped)
            before = measure_gcode(verbose)
            after = measure_gcode(deduped)
            self.assertLessEqual(after["m106"], before["m106"])
            self.assertLess(after["f_tokens"], before["f_tokens"])
            self.assertEqual(after["e0_moves"], 0)
            self.assertGreater(before["e0_moves"], 0)
            self.assertLess(after["bytes"], before["bytes"])
            accel = ("M201 ", "M203 ", "M204 ", "M205 ")
            self.assertEqual(
                [line for line in verbose.splitlines() if line.startswith(accel)],
                [line for line in deduped.splitlines() if line.startswith(accel)],
            )
            print(
                f"{material} {percent} {before['m106']} {after['m106']} "
                f"{before['f_tokens']} {after['f_tokens']} {before['e0_moves']} {after['e0_moves']} "
                f"{before['lines']} {after['lines']} {before['bytes']} {after['bytes']}",
                flush=True,
            )

    def test_light_fan_ramp_drops_only_the_flat_tail(self):
        verbose, _report = self.rows[("apex_light", 26)]
        deduped = dedupe_modal_commands(verbose)
        before = measure_gcode(verbose)
        after = measure_gcode(deduped)
        self.assertLess(after["m106"], before["m106"])
        self.assertGreaterEqual(before["m106"] - after["m106"], 2)
        # Layer 0 is off. The plateau after the six-layer ramp is one command.
        self.assertIn("M106 S0\n", deduped)
        self.assertEqual(deduped.count("M106 S89.2"), 1)
        self.assertEqual(deduped.count("M106 P1 S45"), 1)


if __name__ == "__main__":
    unittest.main()
