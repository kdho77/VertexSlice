"""Targeted checks for the Phase 1 engine. Not the independent grader."""

import hashlib
import importlib.util
import math
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ENGINE = Path(__file__).resolve().parent
REPO = ENGINE.parents[2]
sys.path.insert(0, str(ENGINE))

from advance import along_belt_half, chord_contact, legacy_lift_path, pure_z_contact  # noqa: E402
from v3_layer_compare import compare_transitions, top_surface_travel_hits, side_travel_hits  # noqa: E402
from constants import FLOW_ABS_MAX, FLOW_RAMP_MAX, H, plane_z  # noqa: E402
from extrusion import FlowCeiling, NarrowBead, bead_area, volumetric_flow  # noqa: E402
from gcode import build_gcode  # noqa: E402
from meshio import ramp_solid_triangles, write_binary_stl  # noqa: E402
from slice import slice_mesh  # noqa: E402


def _gate():
    path = REPO / "validation" / "belt_gcode_gate.py"
    spec = importlib.util.spec_from_file_location("belt_gcode_gate", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Phase1Test(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.sections = slice_mesh(ramp_solid_triangles())
        cls.text, cls.report = build_gcode(cls.sections, ramp_flow=True)
        cls.text2, _ = build_gcode(cls.sections, ramp_flow=True)

    def test_formula_and_ceilings(self):
        self.assertAlmostEqual(bead_area(1.0), 0.414590, places=4)
        q140 = volumetric_flow(1.4, 60)
        self.assertAlmostEqual(q140, 35.915, places=2)
        self.assertGreater(q140, FLOW_ABS_MAX)
        with self.assertRaises(FlowCeiling):
            from extrusion import check_flow
            check_flow(1.4, 60, ramp=True)
        with self.assertRaises(NarrowBead):
            bead_area(0.30)
        self.assertLessEqual(self.report["peak_flow_mm3_s"], FLOW_RAMP_MAX + 1e-6)
        self.assertGreater(self.report["peak_flow_mm3_s"], 27.0)

    def test_ramp_sections(self):
        self.assertEqual(len(self.sections), 146)
        self.assertEqual(self.sections[0].c, 0.651)
        self.assertEqual(self.sections[-1].c, 94.979)
        self.assertTrue(all(s.rectangular for s in self.sections))
        by = {s.index: s for s in self.sections}
        self.assertAlmostEqual(by[1].thickness, 0.651, places=3)
        self.assertAlmostEqual(by[1].station, 0.0, places=3)
        self.assertAlmostEqual(by[3].station, 0.411, places=3)
        self.assertAlmostEqual(by[28].thickness, 3.020, places=3)
        self.assertAlmostEqual(by[146].station, 84.981, places=3)
        self.assertAlmostEqual(by[146].thickness, 9.998, places=3)
        self.assertAlmostEqual(plane_z(146), 94.979, places=3)
        span = by[1].machine_xmax - by[1].machine_xmin
        self.assertAlmostEqual(span, 36.0, places=3)

    def test_schedule_widths_and_overlap(self):
        plans = self.report["plans"]
        self.assertEqual(plans[0].n_beads, 1)
        self.assertEqual(plans[5].n_beads, 4)   # layer 6
        self.assertEqual(plans[21].n_beads, 6)  # layer 22
        self.assertEqual(plans[26].kind, "solid")
        self.assertAlmostEqual(plans[26].thickness, 2.960, places=3)
        self.assertEqual(plans[27].kind, "sparse")
        self.assertAlmostEqual(plans[27].gyroid_width, 0.70, places=2)
        self.assertAlmostEqual(plans[35].gyroid_width, 1.00, places=2)
        for plan in plans:
            ys = sorted({round(y, 5) for y, _w in plan.horizontal_beads})
            width = plan.width
            for a, b in zip(ys, ys[1:]):
                if b - a < 1.2:
                    overlap = width - (b - a)
                    self.assertAlmostEqual(overlap, 0.230, delta=0.02)

    def test_determinism_and_header(self):
        self.assertEqual(self.text, self.text2)
        head = "\n".join(self.text.splitlines()[:30]).lower()
        self.assertIn("unauthorized for printer execution", head)
        self.assertNotIn("orcaslicer", head)
        self.assertNotIn("orca slicer", head)
        self.assertNotIn("orcabelt", head)
        self.assertNotIn("--upload", self.text)
        self.assertNotIn("PHASE1_CLEARANCE", self.text.splitlines()[2])

    def test_v3_layer_advance(self):
        z_only = []
        y_on_z = []
        for line in self.text.splitlines():
            cmd = line.split(";")[0].strip()
            if not cmd.startswith("G1") or "Z" not in cmd:
                continue
            if "X" in cmd or "Y" in cmd:
                y_on_z.append(cmd)
            elif "E" not in cmd:
                z_only.append(cmd)
        self.assertEqual(len(y_on_z), 0)
        self.assertEqual(len(z_only), 146)
        beaded = [r for r in self.report["advances"] if r.get("prior_bead")]
        self.assertEqual(len(beaded), 145)
        self.assertTrue(all(abs(r["y_seam_after"] - 0.09) < 1e-6 for r in beaded))
        cmp = compare_transitions(self.text)
        self.assertEqual(cmp["exact_v3_matches"], 145)
        top = top_surface_travel_hits(self.text, self.report["plans"])
        side = side_travel_hits(self.text, self.report["plans"])
        self.assertEqual(top["count"], 0)
        self.assertEqual(side["count"], 0)
        w = 1.0
        self.assertAlmostEqual(pure_z_contact(w, math.sqrt(2) * H), along_belt_half(w), places=6)
        self.assertGreater(chord_contact(1.0, math.sqrt(2) * H), pure_z_contact(1.0, math.sqrt(2) * H))
        path, y_lift, _ = legacy_lift_path(140.0, 0.09, 1.301, 1.952, 0.895)
        self.assertGreater(y_lift, 0.4)
        self.assertEqual(len(path), 3)

    def test_seams_flow_and_efix(self):
        x = y = None
        feat = None
        width = None
        layers = []
        cur = None
        ratios = {"X": [], "Y": []}
        narrow = over = 0
        peak = 0.0
        for line in self.text.splitlines():
            if line.startswith(";LAYER_CHANGE"):
                cur = []
                layers.append(cur)
                continue
            if line.startswith(";TYPE:"):
                feat = line.split(":", 1)[1].strip()
                continue
            if line.startswith(";WIDTH:"):
                width = float(line.split(":")[1])
                continue
            if line.startswith("; filament end gcode"):
                cur = None
                continue
            cmd = line.split(";")[0].strip()
            if not cmd.startswith("G1") or cur is None:
                continue
            words = {m.group(1): float(m.group(2)) for m in re.finditer(r"([XYZEF])(-?(?:\d+\.?\d*|\.\d+))", cmd)}
            nx, ny = words.get("X", x), words.get("Y", y)
            e = words.get("E")
            if x is not None and e and e > 0 and feat == "Outer wall":
                cur.append((x, y, nx, ny))
            if x is not None and e and e > 0.05 and width and "Z" not in words:
                length = math.hypot(nx - x, ny - y)
                if length > 1 and abs(width - 1.0) < 1e-6:
                    if abs(ny - y) < 1e-6:
                        ratios["X"].append(e / length)
                    elif abs(nx - x) < 1e-6:
                        ratios["Y"].append(e / length)
            if e and e > 0 and width:
                fm = re.search(r"F(\d+)", cmd)
                speed = int(fm.group(1)) / 60.0
                if width < H:
                    narrow += 1
                q = volumetric_flow(width, speed)
                peak = max(peak, q)
                if q > FLOW_RAMP_MAX + 1e-6:
                    over += 1
            if nx is not None:
                x, y = nx, ny
        self.assertEqual(narrow, 0)
        self.assertEqual(over, 0)
        self.assertLessEqual(peak, FLOW_RAMP_MAX + 1e-6)
        self.assertEqual(len(layers), 146)
        for seq in layers:
            self.assertGreater(len(seq), 0)
            self.assertAlmostEqual(seq[0][0], 140.0, delta=0.02)
            self.assertAlmostEqual(seq[0][1], 0.09, delta=0.02)
            self.assertAlmostEqual(seq[-1][2], 140.0, delta=0.02)
            self.assertAlmostEqual(seq[-1][3], 0.09, delta=0.02)
            top = max(p for seg in seq for p in (seg[1], seg[3]))
            if top > 0.25:
                self.assertGreater(abs(seq[0][1] - top), 0.05)
        rx = sorted(ratios["X"])[len(ratios["X"]) // 2]
        ry = sorted(ratios["Y"])[len(ratios["Y"]) // 2]
        self.assertLess(abs(rx - ry) / ry, 0.001)

    def test_gyroid_characteristics(self):
        overlaps = self.report["anchor_overlaps"]
        self.assertGreater(len(overlaps), 100)
        self.assertTrue(all(abs(v - 0.230) <= 0.02 for v in overlaps))
        from metrics import BASE_FRACTION, emitted_adjacent, required_positive

        emitted = emitted_adjacent(self.text)
        self.assertGreaterEqual(emitted["positive"], required_positive(emitted["samples"]))
        self.assertGreaterEqual(emitted["fraction"], BASE_FRACTION)
        self.assertGreaterEqual(emitted["median_mm"], 0.717238)
        self.assertEqual(required_positive(14495), 14406)
        self.assertLess(14405, required_positive(14495))
        self.assertLess(14405 / 14495, BASE_FRACTION)
        overlaps = self.report["anchor_overlaps"]
        self.assertGreaterEqual(min(overlaps), 0.2290)
        self.assertLessEqual(max(overlaps), 0.23081)

    def test_gate_skip_and_forced_rules(self):
        gate = _gate()
        cli = gate.GcodeValidator("<memory>", text=self.text)
        cli.validate()
        self.assertEqual(cli.results[0][1], "SLICER-SKIP")
        forced = gate.GcodeValidator("<memory>", text=self.text)
        forced.slicer = "orcaslicer"
        forced.parse()
        forced.check_no_z_only()
        forced.check_first_layer_y()
        forced.check_zmach()
        by = {row[1]: row for row in forced.results}
        self.assertEqual(by["R3-NO-Z-ONLY"][0], "FAIL")
        self.assertEqual(by["R7-1ST-Y"][0], "OK")
        self.assertEqual(by["R11-GANTRY"][0], "OK")
        self.assertIn("0.090", by["R7-1ST-Y"][2])

    def test_reference_gcode_untouched(self):
        digest = hashlib.sha256(
            (REPO / "experiments/native_slicer_handoff/references/approved_ramp_v3.gcode").read_bytes()
        ).hexdigest()
        self.assertEqual(digest, "3425054763c89875b60770da70ac0e2c704153c1aa58c7520adf7e8aee562afa")

    def test_caller_stl(self):
        # A belt-aligned block, not the ramp and not an insole.
        profile = [(0, 0), (8, 0), (8, 2), (0, 2)]
        tris = []
        x0, x1 = -5.0, 5.0
        n = len(profile)
        import numpy as np
        for i in range(n):
            y0, z0 = profile[i]
            y1, z1 = profile[(i + 1) % n]
            a, b = np.array([x0, y0, z0]), np.array([x0, y1, z1])
            c, d = np.array([x1, y1, z1]), np.array([x1, y0, z0])
            tris.append([a, d, c])
            tris.append([a, c, b])
        for x, order in ((x0, True), (x1, False)):
            p0 = np.array([x, profile[0][0], profile[0][1]])
            for i in range(1, n - 1):
                p1 = np.array([x, profile[i][0], profile[i][1]])
                p2 = np.array([x, profile[i + 1][0], profile[i + 1][1]])
                tris.append([p0, p2, p1] if order else [p0, p1, p2])
        sections = slice_mesh(np.asarray(tris, dtype=float))
        text, report = build_gcode(sections, ramp_flow=True)
        self.assertGreaterEqual(len(sections), 3)
        self.assertIn("UNAUTHORIZED FOR PRINTER EXECUTION", text)
        self.assertGreater(report["extrusions"], 0)
        self.assertEqual(self.report["rejected_narrow"], [])

    def test_cli_cold_runs(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            stl = tmp / "ramp.stl"
            write_binary_stl(stl, ramp_solid_triangles(), "phase1 analytic ramp; experimental; not patient geometry")
            g1, g2 = tmp / "a.gcode", tmp / "b.gcode"
            cmd = [sys.executable, str(ENGINE / "cli.py"), "slice", "--stl", str(stl), "--gcode"]
            r1 = subprocess.run(cmd + [str(g1)], check=False, capture_output=True, text=True)
            r2 = subprocess.run(cmd + [str(g2)], check=False, capture_output=True, text=True)
            self.assertEqual(r1.returncode, 0, r1.stdout[-2000:] + r1.stderr[-500:])
            self.assertEqual(r2.returncode, 0, r2.stdout[-2000:] + r2.stderr[-500:])
            self.assertEqual(g1.read_bytes(), g2.read_bytes())
            self.assertEqual(hashlib.sha256(g1.read_bytes()).hexdigest(), hashlib.sha256(self.text.encode()).hexdigest())

    def test_travel_router_does_not_cross_outer_surface(self):
        from travel_route import crosses_top_or_side

        self.assertTrue(crosses_top_or_side(0, 1, 10, 5, 0, 10, 3))
        self.assertFalse(crosses_top_or_side(1, 1, 2, 1.2, 0, 10, 3))
        plans = {p.index: p for p in self.report["plans"]}
        layer = 0
        x = y = None
        feature = None
        for line in self.text.splitlines():
            if line.startswith(";LAYER_CHANGE"):
                layer += 1
                feature = None
                continue
            if line.startswith(";TYPE:"):
                feature = line.split(":", 1)[1].strip()
                continue
            if feature != "Sparse infill":
                continue
            cmd = line.split(";")[0].strip()
            if not cmd.startswith("G1"):
                continue
            axes = {
                m.group(1): float(m.group(2))
                for m in re.finditer(r"([XYE])(-?(?:\d+\.?\d*|\.\d+))", cmd)
            }
            if x is None:
                x, y = axes.get("X", x), axes.get("Y", y)
                continue
            x1, y1 = axes.get("X", x), axes.get("Y", y)
            if (axes.get("E") or 0) <= 0.01 and "gyroid" in line:
                plan = plans[layer]
                self.assertFalse(
                    crosses_top_or_side(x, y, x1, y1, plan.outer_xmin, plan.outer_xmax, plan.outer_top_y)
                )
            x, y = x1, y1

    def test_native_validation_does_not_pass_on_skip(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "cand.gcode"
            path.write_text(self.text, encoding="utf-8")
            proc = subprocess.run(
                [sys.executable, str(ENGINE / "native_validate.py"), str(path)],
                check=False,
                capture_output=True,
                text=True,
            )
        self.assertEqual(proc.returncode, 1)
        self.assertIn("NATIVE VALIDATION", proc.stdout)
        self.assertIn("does not treat SLICER-SKIP as a pass", proc.stdout)
        self.assertIn("R3 CONFLICT", proc.stdout)
        self.assertIn("R3-NO-Z-ONLY", proc.stdout)
        self.assertNotIn("Safe to print", proc.stdout)
        self.assertNotIn("0.993770", proc.stdout)


if __name__ == "__main__":
    unittest.main()
