"""Routes stay inside a wall and off its centerline. Not the full Phase 1 suite."""

import math
import unittest

from continuous_walls import WallInteriorRouter, rewrite_text, rotate_closed, seam_vertex


def _rectangle():
    return [(0.0, 0.0), (40.0, 0.0), (40.0, 16.0), (0.0, 16.0)]


def _annulus():
    outer_r, inner_r, n = 20.0, 12.0, 36
    points = []
    for i in range(n):
        angle = math.pi * i / (n - 1)
        points.append((outer_r * math.cos(angle), outer_r * math.sin(angle)))
    for i in range(n):
        angle = math.pi * (n - 1 - i) / (n - 1)
        points.append((inner_r * math.cos(angle), inner_r * math.sin(angle)))
    return points


class RouterTest(unittest.TestCase):
    def test_bottom_hug_is_lifted_into_the_interior(self):
        wall = _rectangle()
        router = WallInteriorRouter(wall, [wall], step=0.5)
        path = router.route((2.0, 0.3), (38.0, 0.3))
        self.assertIsNotNone(path)
        self.assertEqual(router.violates(path), "")
        mid = min(path, key=lambda point: abs(point[0] - 20.0))
        self.assertGreater(mid[1], 1.5)
        straight = router.violates([(2.0, 0.3), (38.0, 0.3)])
        self.assertEqual(straight, "ride")

    def test_annulus_chord_does_not_cross_the_opening(self):
        wall = _annulus()
        router = WallInteriorRouter(wall, [wall], step=0.55)
        start = (16.0, 1.2)
        end = (-16.0, 1.2)
        self.assertNotEqual(router.violates([start, end]), "")
        path = router.route(start, end)
        self.assertIsNotNone(path)
        self.assertEqual(router.violates(path), "")
        # The opening of the annulus is the origin. The trunk stays out on the arc.
        trunk = [point for point in path if abs(point[0]) < 6.0]
        self.assertTrue(trunk)
        self.assertGreater(min(point[1] for point in trunk), 10.0)

    def test_entry_from_outside_is_radial(self):
        wall = _rectangle()
        router = WallInteriorRouter(wall, [wall], step=0.5)
        path = router.route((-1.0, 8.0), (20.0, 8.0))
        self.assertIsNotNone(path)
        self.assertEqual(router.violates(path), "")
        self.assertEqual(router.measure(path)["cross"], 0)
        self.assertLess(router.measure(path)["outside_mm"], 0.5)

    def test_rotate_closed_loop_to_the_seam(self):
        loop = [(10.0, 5.0), (10.0, 0.0), (0.0, 0.0), (0.0, 5.0), (10.0, 5.0)]
        rotated = rotate_closed(loop, (5.0, -1.0))
        self.assertEqual(rotated[0], (0.0, 0.0))
        self.assertEqual(rotated[-1], rotated[0])
        self.assertEqual(seam_vertex(loop, (5.0, -1.0)), 2)
        already = rotate_closed(rotated, (5.0, -1.0))
        self.assertEqual(already[0], (0.0, 0.0))

    def test_rewrite_keeps_extrusion_and_the_seam_move(self):
        wall = [
            "G1 X0.000 Y0.000 E0.10000 F2100",
            "G1 X40.000 Y0.000 E1.00000 F2100",
            "G1 X40.000 Y16.000 E0.40000 F2100",
            "G1 X0.000 Y16.000 E1.00000 F2100",
            "G1 X0.000 Y0.000 E0.40000 F2100",
        ]
        text = "\n".join(
            [
                ";LAYER_CHANGE",
                ";Z:1.000",
                "G92 E0",
                "G1 E-0.5 F1800",
                "G1 Z1.000 F600",
                "G1 X0.000 Y0.000 F12000 ;underside seam adjustment",
                "G1 E0.50 F1800",
                "G1 X2.000 Y0.300 F12000",
                ";TYPE:Outer wall",
                ";WIDTH:1.00000",
                *wall,
                "G1 X38.000 Y0.300 F12000",
                ";TYPE:Gap infill",
                ";WIDTH:0.50000",
                "G1 X38.200 Y0.500 E0.02000 F3600",
                "",
            ]
        )
        rewritten, report = rewrite_text(text)
        self.assertEqual(report["wall_rotations"], [])
        self.assertEqual(report["split_contours"], [])
        for line in wall:
            self.assertIn(line, rewritten.splitlines())
        self.assertIn("G1 X0.000 Y0.000 F12000 ;underside seam adjustment", rewritten.splitlines())
        self.assertIn("G1 E-0.5 F1800", rewritten.splitlines())
        self.assertIn("G1 E0.50 F1800", rewritten.splitlines())
        self.assertIn("G1 Z1.000 F600", rewritten.splitlines())
        self.assertGreater(report["rerouted"], 0)
        self.assertEqual(report["unrouted"], [])
        travels = [
            line
            for line in rewritten.splitlines()
            if line.startswith("G1 X") and "E" not in line.split(";")[0] and "underside" not in line
        ]
        self.assertNotIn("G1 X38.000 Y0.300 F12000", travels)


if __name__ == "__main__":
    unittest.main()
