import math
import unittest

from harness import geometry as g


class GeometryTest(unittest.TestCase):
    def test_square_area_any_yaw(self):
        for yaw in (0, 17, 45, -30, 90, 179):
            self.assertAlmostEqual(g.area(g.square(0.3, -0.7, yaw)), 1.0, places=9)

    def test_identical_squares_overlap_fully(self):
        self.assertAlmostEqual(g.intersection_area(g.square(0, 0, 10), g.square(0, 0, 10)), 1.0, places=9)

    def test_rotated_45_overlap_is_octagon(self):
        self.assertAlmostEqual(g.intersection_area(g.square(0, 0, 0), g.square(0, 0, 45)),
                               2 * (math.sqrt(2) - 1), places=9)

    def test_touching_squares(self):
        a, b = g.square(0, 0, 0), g.square(1, 0, 0)
        self.assertLess(g.intersection_area(a, b), 1e-9)
        self.assertEqual(g.gap(a, b), 0.0)

    def test_gap_separated(self):
        self.assertAlmostEqual(g.gap(g.square(0, 0, 0), g.square(1.3, 0, 0)), 0.3, places=9)
        # 转 45° 的那块，最近的是它的角：x = 2 - √2/2，到 x = 0.5 的边
        self.assertAlmostEqual(g.gap(g.square(0, 0, 0), g.square(2, 0, 45)), 1.5 - math.sqrt(2) / 2, places=9)

    def test_gap_overlapping_and_contained(self):
        self.assertEqual(g.gap(g.square(0, 0, 0), g.square(0.4, 0.1, 20)), 0.0)
        self.assertEqual(g.gap(g.square(0, 0, 0, half=2), g.square(0, 0, 0, half=0.5)), 0.0)

    def test_clip_disjoint_is_empty(self):
        self.assertEqual(g.clip_convex(g.square(0, 0, 0), g.square(3, 0, 0)), [])

    def test_convex_hull_drops_interior(self):
        pts = g.square(0, 0, 0) + [(0.0, 0.0), (0.1, 0.2)]
        self.assertEqual(len(g.convex_hull(pts)), 4)

    def test_inside_margin(self):
        sq = g.square(0, 0, 0)
        self.assertAlmostEqual(g.inside_margin((0, 0), sq), 0.5)
        self.assertAlmostEqual(g.inside_margin((0.4, 0), sq), 0.1)
        self.assertAlmostEqual(g.inside_margin((1.0, 0), sq), -0.5)
        # 退化成线段的支撑区：重心在线上也不算稳
        self.assertLessEqual(g.inside_margin((0, 0), [(-1, 0), (1, 0)]), 0.0)

    def test_yaw_equivalent(self):
        cases = {0: 0, 100: 10, -50: 40, 45: 45, -45: 45, 135: 45, -135: 45, 90: 0, -180: 0, 179: -1, 44: 44}
        for yaw, want in cases.items():
            self.assertAlmostEqual(g.yaw_equivalent(yaw), want, msg=f"yaw={yaw}")

    def test_rect_orientation(self):
        r = g.rect((0, 0), g.unit(0), 1.0, 0.25)
        xs, ys = [p[0] for p in r], [p[1] for p in r]
        self.assertAlmostEqual(max(xs), 1.0)
        self.assertAlmostEqual(max(ys), 0.25)
        self.assertGreater(g.signed_area(r), 0)


if __name__ == "__main__":
    unittest.main()
