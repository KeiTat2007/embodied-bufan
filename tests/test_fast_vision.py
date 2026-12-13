"""fastbuild 视觉：颜色分割的精度、连通域两种实现一致、腕部图同色配对、PhysBrain 后备。"""
from __future__ import annotations

import math
import shutil
import tempfile
import unittest
from pathlib import Path

import numpy as np

from fastbuild import simcam
from fastbuild import vision as V
from fastbuild.config import load_fast
from fastbuild.physbrain import Located
from fastbuild.pixels import Pixels
from harness import simflow

EDGE = 0.04


def _world(blocks, bias=(0.05, 0.0)):
    bl = [{"key": k, "color": c, "x": x, "y": y, "z": 0.53, "yaw": yaw} for k, c, x, y, yaw in blocks]
    return simflow.make_world(EDGE, 0.53, bl, camera_center_xy=(0.0, -0.45), head_bias_m=bias)


FIVE = [("w", "white", -0.16, -0.30, 0), ("y", "yellow", -0.08, -0.30, 10), ("r", "red", 0.0, -0.30, 0),
        ("g", "green", 0.08, -0.30, -15), ("k", "black", 0.16, -0.30, 0),
        ("r2", "red", 0.0, -0.55, 30), ("w2", "white", -0.10, -0.55, 0)]


def _blobs(f, rgb, kind, colors=None, prefer=None):
    lo, hi = ((f["vision.head_area_min_px"], f["vision.head_area_max_px"]) if kind == "head"
              else (f["vision.wrist_area_min_px"], f["vision.wrist_area_max_px"]))
    return V.find_blobs(rgb, {c: f.color(c) for c in V.COLORS}, kind, lo, hi, f["vision.open_iter"],
                        f["vision.top_split_dv"], f["vision.border_margin_px"], colors=colors, label_backend=prefer)


class HeadSegmentation(unittest.TestCase):
    def setUp(self):
        self.f = load_fast()
        self.world = _world(FIVE)
        self.rgb = simcam.render_head(self.world, seed=3)

    def test_counts_and_top_center(self):
        found = _blobs(self.f, self.rgb, "head")
        want = {"white": 2, "yellow": 1, "red": 2, "green": 1, "black": 1}
        self.assertEqual({c: len(v) for c, v in found.items()}, want)
        for b in self.world["blocks"]:
            u, v = simflow.project(self.world, b["x"], b["y"])
            d = min(math.hypot(x.top[0] - u, x.top[1] - v) for x in found[b["color"]])
            tol = 20.0 if b["color"] == "black" else 3.0      # 黑色顶面和侧面连成一片，已知偏大
            self.assertLess(d, tol, f"{b['key']} 顶面中心偏 {d:.1f} px")

    def test_bbox_contains_block_and_is_padded(self):
        found = _blobs(self.f, self.rgb, "head", colors=["red"])
        H, W = self.rgb.shape[:2]
        for blob in found["red"]:
            bb = blob.padded_bbox(self.f["vision.bbox_pad_px"], W, H)
            self.assertTrue(V.point_in_bbox(blob.top, bb))
            self.assertLessEqual(bb[0], blob.bbox[0])
            self.assertGreaterEqual(bb[2], blob.bbox[2])

    def test_python_and_fast_labelers_agree(self):
        h, s_, v = V.rgb_to_hsv(self.rgb)
        m = V.color_mask(h, s_, v, self.f.color("white"))
        a, na = V.label(m, prefer="python")
        b, nb = V.label(m)
        self.assertEqual(na, nb)
        # 同一个像素集合被分成同样的块（编号可以不同）
        sa = sorted(int((a == i).sum()) for i in range(1, na + 1))
        sb = sorted(int((b == i).sum()) for i in range(1, nb + 1))
        self.assertEqual(sa, sb)

    def test_empty_image_has_no_blobs(self):
        rgb = simcam.render_head(_world([]), seed=1)
        found = _blobs(self.f, rgb, "head")
        self.assertTrue(all(not v for v in found.values()))

    def test_image_roundtrip(self):
        tmp = Path(tempfile.mkdtemp(prefix="fast_img_"))
        try:
            p = V.save_image(str(tmp / "a.npy"), self.rgb)
            self.assertTrue(np.array_equal(V.load_image(p), self.rgb))
            with self.assertRaises(V.ImageError):
                V.load_image(str(tmp / "nope.npy"))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class FakePB:
    def __init__(self, point=None):
        self.point = point
        self.calls = 0

    def locate(self, image, target):
        self.calls += 1
        if self.point is None:
            return Located(False, None, "没找到", 0.1, {})
        return Located(True, list(self.point), "", 0.1, {})


class WristPairing(unittest.TestCase):
    """腕部图：模拟 demo 位，画面中心对着头部相机估的位置（有 5 cm 偏差）。"""

    def setUp(self):
        self.f = load_fast()
        self.tmp = Path(tempfile.mkdtemp(prefix="fast_wrist_"))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _scene(self, blocks, center):
        w = _world(blocks)
        rgb = simcam.render_wrist(w, center, seed=2)
        meta = {"kind": "wrist", "phase": "demo", "center_xy": list(center), "k": simcam.WRIST_K,
                "expected_uv": [640, 360]}
        p = V.save_image(str(self.tmp / "demo.npy"), rgb)
        return w, p, meta

    def _uv(self, meta, x, y):
        return list(simcam.wrist_uv_of(meta, x, y))

    def test_pairing_picks_true_target_when_bias_points_at_neighbour(self):
        # 目标 red-a 在 x=0.10，同色 red-b 在 x=0.17；头部相机偏 +5 cm：估计目标在 0.15，离 red-b 更近
        blocks = [("a", "red", 0.10, -0.30, 0), ("b", "red", 0.17, -0.30, 0), ("y", "yellow", 0.03, -0.30, 0)]
        w, img, meta = self._scene(blocks, (0.15, -0.30))
        px = Pixels(self.f, self.tmp / "v", sim=True)
        exp = [self._uv(meta, 0.15, -0.30), self._uv(meta, 0.22, -0.30)]
        pk = px.wrist_point(img, "red", exp, "tri")
        self.assertTrue(pk.ok, pk.why)
        tu, tv = self._uv(meta, 0.10, -0.30)
        self.assertLess(math.hypot(pk.value[0] - tu, pk.value[1] - tv), 3.0)
        self.assertTrue(pk.mask and len(pk.mask) >= 4)
        # 不知道另一块同色积木在哪时（只有目标预估点），离预估点最近的是错的那块 → 必须停下来问，不能选
        pk2 = px.wrist_point(img, "red", exp[:1], "tri")
        self.assertFalse(pk2.ok, f"选了 {pk2.value}，真目标在 {[tu, tv]}")
        self.assertIn("分不清", pk2.why)

    def test_unique_block_without_projection(self):
        blocks = [("a", "green", 0.0, -0.30, 0), ("y", "yellow", 0.06, -0.30, 0)]
        w, img, meta = self._scene(blocks, (0.03, -0.31))
        pk = Pixels(self.f, self.tmp / "v").wrist_point(img, "green", None, "tri")
        self.assertTrue(pk.ok, pk.why)

    def test_two_same_color_without_projection_needs_input(self):
        blocks = [("a", "green", 0.0, -0.30, 0), ("b", "green", 0.08, -0.30, 0)]
        w, img, meta = self._scene(blocks, (0.04, -0.30))
        pk = Pixels(self.f, self.tmp / "v").wrist_point(img, "green", None, "tri")
        self.assertFalse(pk.ok)
        self.assertIn("分不清", pk.why)

    def test_fingers_touching_border_are_ignored_for_black(self):
        blocks = [("k", "black", 0.0, -0.30, 0)]
        w, img, meta = self._scene(blocks, (0.0, -0.30))
        pk = Pixels(self.f, self.tmp / "v", sim=True).wrist_point(img, "black", [[640, 360]], "tri")
        self.assertTrue(pk.ok, pk.why)
        self.assertLess(math.hypot(pk.value[0] - 640, pk.value[1] - 360), 3.0)

    def test_too_far_from_expected(self):
        blocks = [("a", "red", 0.0, -0.30, 0)]
        w, img, meta = self._scene(blocks, (0.12, -0.30))      # 目标离预估点 12 cm ≈ 360 px
        pk = Pixels(self.f, self.tmp / "v").wrist_point(img, "red", [[640, 360]], "grasp")
        self.assertFalse(pk.ok)
        self.assertIn("超过", pk.why)

    def test_physbrain_fallback_when_color_finds_nothing(self):
        blocks = [("y", "yellow", 0.0, -0.30, 0)]
        w, img, meta = self._scene(blocks, (0.0, -0.30))
        # 用 png，PhysBrain 不收 .npy
        png = V.save_image(str(self.tmp / "demo.png"), V.load_image(img))
        if V.backend()["read"].startswith("numpy"):
            self.skipTest("没有 cv2 或 PIL，存不了 png")
        pb = FakePB((641, 359))
        f = self.f.with_overrides({"pb.accept_alone": 1})      # 默认不单独用 PhysBrain 的点
        pk = Pixels(f, self.tmp / "v", pb=pb).wrist_point(png, "red", [[640, 360]], "tri")
        self.assertEqual(pb.calls, 1)
        self.assertTrue(pk.ok)
        self.assertEqual(pk.source, "physbrain")

    def test_physbrain_cannot_break_same_color_tie(self):
        # 两块同色、没有投影：PhysBrain 指哪块都不能替我们定"哪块是刚才那块"，要停下等 B（审计 P0-6）
        blocks = [("a", "green", 0.0, -0.30, 0), ("b", "green", 0.08, -0.30, 0)]
        w, img, meta = self._scene(blocks, (0.04, -0.30))
        if V.backend()["read"].startswith("numpy"):
            self.skipTest("没有 cv2 或 PIL，存不了 png")
        png = V.save_image(str(self.tmp / "demo.png"), V.load_image(img))
        tu, tv = self._uv(meta, 0.0, -0.30)
        pk = Pixels(self.f, self.tmp / "v", pb=FakePB((tu + 2, tv - 1))).wrist_point(png, "green", None, "tri")
        self.assertFalse(pk.ok)
        self.assertIn("同色身份要 B 确认", pk.why)
        self.assertTrue(pk.detail["pb"]["not_identity"])


class HeadCandidates(unittest.TestCase):
    def test_prefer_point_orders_candidates_and_pb_agreement(self):
        f = load_fast()
        tmp = Path(tempfile.mkdtemp(prefix="fast_head_"))
        try:
            w = _world(FIVE)
            p = V.save_image(str(tmp / "head.npy"), simcam.render_head(w, seed=1))
            px = Pixels(f, tmp / "v")
            far = simflow.project(w, 0.0, -0.55)
            hc = px.head_candidates(p, "red", prefer=list(far))
            self.assertEqual(len(hc["cands"]), 2)
            self.assertTrue(V.point_in_bbox(far, hc["cands"][0]["bbox"]))
            hc = px.head_candidates(p, "blue" if False else "yellow")
            self.assertEqual(len(hc["cands"]), 1)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
