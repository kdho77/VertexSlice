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
from avoid_walls import path_crossing_count, route_avoiding_walls, wall_hits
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

    def test_side_crossing_walks_the_wall(self):
        from avoid_walls import path_crossing_count

        chains = [[(5.0, 2.0), (8.0, 2.0)]]
        outer = [(0.0, 0.09), (10.0, 0.09), (10.0, 4.0), (0.0, 4.0)]
        planned = order_chains(chains, 16.0, 0.09, 0.7, 0.0, 10.0, 4.0)
        path = planned[0][0]
        self.assertGreater(len(path), 2)
        self.assertEqual(path[0], (16.0, 0.09))
        self.assertEqual(path[-1], (8.0, 2.0))
        self.assertEqual(path_crossing_count(path, [outer]), 0)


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

    def test_chord_inside_the_outline_still_fails_if_it_cuts_a_wall(self):
        # A notch. Both ends are inside the outline. The straight chord cuts the notch.
        ring = [(0, 0), (10, 0), (10, 4), (6, 4), (6, 1), (4, 1), (4, 4), (0, 4)]
        start, end = (1, 2), (9, 2)
        self.assertGreater(len(wall_hits(start, end, [ring])), 0)
        path = route_avoiding_walls(start, end, [ring])
        self.assertEqual(path_crossing_count(path, [ring]), 0)
        self.assertEqual(path[0], start)
        self.assertEqual(path[-1], end)
        self.assertGreater(len(path), 2)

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
