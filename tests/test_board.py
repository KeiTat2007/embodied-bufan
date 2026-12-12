import json
import math
import random
import tempfile
import unittest
from pathlib import Path

from harness import board as B

from _util import codes

GRIDS = [("P0", (0, 0)), ("P1", (2, 0)), ("P2", (0, 2)), ("P3", (-2, -2))]
KW = dict(max_residual_mm=10, scale_tol_pct=5, ortho_tol_deg=3)


def truth(phi_deg=30.0, origin=(0.10, -0.35), edge=0.04, surface=0.53):
    c, s = math.cos(math.radians(phi_deg)), math.sin(math.radians(phi_deg))
    # 手性 -1：ey = (s, -c)
    return B.BoardFrame(origin, (c, s), (s, -c), edge, surface)


def points_from(frame, noise_m=0.0, cell=None, z_top=None, seed=1):
    rnd = random.Random(seed)
    pts = []
    for name, (gx, gy) in GRIDS:
        k = (cell or frame.edge_m) / frame.edge_m
        wx, wy, _ = frame.to_world(gx * k, gy * k)
        pts.append(B.MeasuredPoint(name, (gx, gy), (wx + rnd.gauss(0, noise_m), wy + rnd.gauss(0, noise_m)), z_top))
    return pts


class FrameTest(unittest.TestCase):
    def test_roundtrip_and_yaw(self):
        f = truth()
        self.assertEqual(f.handedness, -1)
        wx, wy, wz = f.to_world(1.3, -0.7, 1.5)
        bx, by = f.to_board(wx, wy)
        self.assertAlmostEqual(bx, 1.3)
        self.assertAlmostEqual(by, -0.7)
        self.assertAlmostEqual(wz, 0.53 + 1.5 * 0.04)
        self.assertAlmostEqual(f.yaw_to_world(0), 30.0)
        self.assertAlmostEqual(f.yaw_to_world(90), math.degrees(math.atan2(f.ey[1], f.ey[0])))

    def test_save_load_backup(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "sub" / "board_frame.json"
            path, backup = B.save_frame(truth(), p)
            self.assertIsNone(backup)
            path2, backup2 = B.save_frame(truth(phi_deg=10), p)
            self.assertTrue(backup2.exists())
            loaded = B.load_frame(p)
            self.assertAlmostEqual(loaded.ex[0], math.cos(math.radians(10)), places=6)

    def test_from_dict_rejects_bad(self):
        d = truth().to_dict()
        d["ex"] = [2.0, 0.0]
        with self.assertRaises(B.BoardError):
            B.BoardFrame.from_dict(d)
        with self.assertRaises(B.BoardError):
            B.BoardFrame.from_dict({"format": "other"})


class FitTest(unittest.TestCase):
    def test_exact_recovery(self):
        t = truth()
        fit = B.fit_board(points_from(t), t.edge_m, surface_z=0.53, **KW)
        self.assertIsNotNone(fit.frame)
        self.assertEqual([i for i in fit.issues if i.severity == "error"], [])
        for a, b in zip(fit.frame.origin + fit.frame.ex + fit.frame.ey, t.origin + t.ex + t.ey):
            self.assertAlmostEqual(a, b, places=9)
        self.assertLess(fit.report["residual_rms_mm"], 1e-6)

    def test_noise_tolerated(self):
        t = truth(phi_deg=-120)
        fit = B.fit_board(points_from(t, noise_m=0.002), t.edge_m, **KW)
        self.assertIsNotNone(fit.frame)
        self.assertLess(fit.report["residual_rms_mm"], 10)
        self.assertIn("SURFACE_UNKNOWN", codes(fit.issues))

    def test_outlier_named(self):
        t = truth()
        pts = points_from(t)
        p2 = pts[2]
        pts[2] = B.MeasuredPoint(p2.name, p2.grid, (p2.world[0] + 0.03, p2.world[1]), None)
        fit = B.fit_board(pts, t.edge_m, **KW)
        self.assertIsNone(fit.frame)
        bad = [i for i in fit.issues if i.code == "RESIDUAL"][0]
        self.assertEqual(bad.detail["point"], "P2")

    def test_mirrored(self):
        t = truth()
        pts = [B.MeasuredPoint(p.name, (p.grid[0], -p.grid[1]), p.world) for p in points_from(t)]
        fit = B.fit_board(pts, t.edge_m, **KW)
        self.assertIsNone(fit.frame)
        self.assertIn("HANDEDNESS", codes(fit.issues))

    def test_collinear_and_too_few(self):
        line = [B.MeasuredPoint(f"L{i}", (i, 0), (0.04 * i, 0.0)) for i in range(-1, 2)]
        self.assertIn("COLLINEAR", codes(B.fit_board(line, 0.04, **KW).issues))
        self.assertIn("TOO_FEW_POINTS", codes(B.fit_board(line[:2], 0.04, **KW).issues))

    def test_scale_mismatch(self):
        t = truth()
        fit = B.fit_board(points_from(t, cell=0.045), t.edge_m, max_residual_mm=30, scale_tol_pct=5, ortho_tol_deg=3)
        self.assertIn("SCALE_MISMATCH", codes(fit.issues))
        self.assertAlmostEqual(fit.report["free_cell_mm"], 45.0, places=3)

    def test_surface_from_head_camera(self):
        t = truth()
        fit = B.fit_board(points_from(t, z_top=0.57), t.edge_m, **KW)
        self.assertIn("SURFACE_FROM_HEAD", codes(fit.issues))
        self.assertAlmostEqual(fit.frame.surface_z, 0.53)

    def test_parse_points_example(self):
        ex = Path(__file__).resolve().parent.parent / "config" / "board_points.example.json"
        pts, edge_mm, surface = B.parse_points(json.loads(ex.read_text(encoding="utf-8")))
        self.assertEqual(len(pts), 4)
        self.assertEqual(edge_mm, 40.0)
        self.assertIsNone(surface)
        fit = B.fit_board(pts, edge_mm / 1000, **KW)
        self.assertIsNotNone(fit.frame)

    def test_parse_points_errors(self):
        with self.assertRaises(B.BoardError):
            B.parse_points({"format": B.POINTS_FORMAT, "points": [{"name": "A", "grid": [9, 0], "world": [0, 0]}]})
        with self.assertRaises(B.BoardError):
            B.parse_points({"points": []})


if __name__ == "__main__":
    unittest.main()
