"""Travel routing, density accounting, and the precision cutoff. Not the grader."""

import math
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from extrusion import bead_area
from metrics import (
    BASE_FRACTION,
    extrusion_keys,
    feature_account,
    required_positive,
    same_layer_interior_contact,
    sparse_chain_count,
)
from interior_route import make_region
from travel_route import crosses_top_or_side, interior_contact_length, order_chains


class TravelRouterTest(unittest.TestCase):
    def test_direct_hop_when_clear(self):
        chains = [[(10.0, 2.0), (12.0, 2.0)], [(20.0, 4.0), (22.0, 4.0)]]
        planned = order_chains(chains, 15.0, 0.09, 0.7, 0.0, 30.0, 8.0)
        planned2 = order_chains(list(chains), 15.0, 0.09, 0.7, 0.0, 30.0, 8.0)
        self.assertEqual(planned, planned2)
        extruded = []
        for _path, chain in planned:
            if chain is None:
                continue
            for a, b in zip(chain, chain[1:]):
                extruded.append(tuple(sorted((tuple(a), tuple(b)))))
        original = []
        for chain in chains:
            for a, b in zip(chain, chain[1:]):
                original.append(tuple(sorted((tuple(a), tuple(b)))))
        self.assertCountEqual(extruded, original)
        for path, chain in planned:
            for a, b in zip(path, path[1:]):
                self.assertFalse(crosses_top_or_side(a[0], a[1], b[0], b[1], 0.0, 30.0, 8.0))
        self.assertEqual(planned[-1][1], None)
        self.assertEqual(planned[-1][0][-1], (15.0, 0.09))

    def test_contact_counts_a_departure_inside_the_bead(self):
        beads = [(0.0, 2.0, 10.0, 2.0, 0.70)]
        self.assertGreater(interior_contact_length(10.0, 2.0, 10.0, 4.0, beads), 0.05)
        self.assertEqual(interior_contact_length(0.0, 6.0, 4.0, 6.0, beads), 0.0)

    def test_concave_crossing_uses_the_inset_not_the_outer_wall(self):
        # Notch opens upward. Both ends are inside. The chord crosses the notch.
        notch = [(0, 0), (10, 0), (10, 6), (6, 6), (6, 2), (4, 2), (4, 6), (0, 6)]
        region = make_region([notch], wall_width=0.4)
        path = region.route((1, 4), (9, 4))
        self.assertIsNotNone(path)
        self.assertGreater(len(path), 2)
        self.assertEqual(path[0], (1, 4))
        self.assertEqual(path[-1], (9, 4))
        self.assertFalse(region.straight_inside((1, 4), (9, 4)))
        for a, b in zip(path, path[1:]):
            self.assertGreater(region.signed(((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)), 0.0)
            # The outer top and the notch mouth are not a travel corridor.
            self.assertLess(max(a[1], b[1]), 5.2)


class DensityAndPrecisionTest(unittest.TestCase):
    def test_feature_account_matches_bead_area(self):
        text = "\n".join(
            [
                "G1 X0 Y0 F12000",
                ";TYPE:Sparse infill",
                ";WIDTH:1.00",
                "G1 X10.000 Y0.000 E1.700 F3600",
                ";TYPE:Travel",
                "G1 X10.000 Y5.000 F12000",
            ]
        )
        account = feature_account(text)
        row = account["features"]["Sparse infill"]
        self.assertAlmostEqual(row["length_mm"], 10.0, places=6)
        self.assertAlmostEqual(row["filament_mm"], 1.7, places=6)
        self.assertAlmostEqual(row["volume_mm3"], 10.0 * bead_area(1.0), places=6)
        self.assertAlmostEqual(account["travel_mm"], 5.0, places=6)
        self.assertGreater(account["move_time_s"], 0.0)

    def test_chord_across_a_notch_is_not_kept(self):
        ring = [(0, 0), (10, 0), (10, 4), (6, 4), (6, 1), (4, 1), (4, 4), (0, 4)]
        region = make_region([ring], wall_width=0.2)
        start, end = (1, 2), (9, 2)
        self.assertFalse(region.straight_inside(start, end))
        path = region.route(start, end)
        self.assertIsNotNone(path)
        self.assertEqual(path[0], start)
        self.assertEqual(path[-1], end)
        self.assertGreater(len(path), 2)
        # The whole replacement stays off the notch mouth and the outer wall.
        for point in path[1:-1]:
            self.assertGreater(region.signed(point), region.required)

    def test_parallel_wall_hug_is_not_emitted(self):
        square = [(0, 0), (10, 0), (10, 10), (0, 10)]
        region = make_region([square], wall_width=0.4)
        path = region.route((1, 0.05), (9, 0.05))
        self.assertIsNotNone(path)
        horizontal = [a for a, b in zip(path, path[1:]) if abs(a[1] - b[1]) < 1e-6]
        self.assertTrue(horizontal)
        for point in horizontal:
            self.assertGreater(point[1], 0.4)

    def test_gap_between_regions_has_no_route(self):
        islands = [[(0, 0), (2, 0), (2, 2), (0, 2)], [(5, 0), (7, 0), (7, 2), (5, 2)]]
        region = make_region(islands, wall_width=0.2)
        self.assertIsNone(region.route((1, 1), (6, 1)))

    def test_one_end_in_the_band_still_reaches_the_inset(self):
        square = [(0, 0), (20, 0), (20, 10), (0, 10)]
        region = make_region([square], wall_width=0.4)
        path = region.route((5, 5), (10, 0.2))
        self.assertIsNotNone(path)
        self.assertGreater(len(path), 2)
        self.assertGreater(region.signed(path[1]), region.required)
        self.assertEqual(path[-1], (10, 0.2))

    def test_straight_inside_the_inset_is_kept(self):
        square = [(0, 0), (20, 0), (20, 10), (0, 10)]
        region = make_region([square], wall_width=0.4)
        path = region.route((4, 4), (12, 6))
        self.assertEqual(path, [(4, 4), (12, 6)])

    def test_exact_lock_is_not_the_rounded_cutoff(self):
        root = Path(__file__).resolve().parent
        for name in ("cli.py", "metrics.py", "gyroid.py"):
            text = (root / name).read_text(encoding="utf-8")
            self.assertNotIn("GYROID_POS_MIN", text)

    def test_cutoff_is_the_exact_baseline(self):
        self.assertEqual(required_positive(14495), 14406)
        self.assertAlmostEqual(BASE_FRACTION, 14406 / 14495, places=16)
        self.assertLess(14405 / 14495, BASE_FRACTION)
        self.assertNotAlmostEqual(BASE_FRACTION, 0.993770, places=6)
        self.assertFalse(math.isclose(BASE_FRACTION, 0.993860, rel_tol=0, abs_tol=1e-9))

    def test_contact_and_extrusion_identity(self):
        text = "\n".join(
            [
                "G1 X0.000 Y2.000 F12000",
                ";TYPE:Sparse infill",
                ";WIDTH:0.70",
                "G1 X10.000 Y2.000 E1.00000 F3600",
                "G1 X10.000 Y6.000 F12000",
                "G1 X12.000 Y6.000 E0.20000 F3600",
                ";TYPE:Outer wall",
                ";WIDTH:1.00",
                "G1 X12.000 Y0.090 E0.50000 F2100",
            ]
        )
        contact = same_layer_interior_contact(text)
        self.assertEqual(contact["count"], 1)
        self.assertGreater(contact["longest_mm"], 0.05)
        self.assertEqual(sparse_chain_count(text), 2)
        keys = extrusion_keys(text)
        self.assertEqual(len(keys), 3)
        self.assertCountEqual(keys, extrusion_keys(text))

    def test_v3_interior_contact_matches_the_independent_count(self):
        from pathlib import Path

        v3 = Path(__file__).resolve().parents[1] / "references" / "approved_ramp_v3.gcode"
        contact = same_layer_interior_contact(v3.read_text(encoding="utf-8", errors="replace"))
        self.assertEqual(contact["count"], 1197)
        self.assertAlmostEqual(contact["longest_mm"], 11.892481, places=4)


if __name__ == "__main__":
    unittest.main()
