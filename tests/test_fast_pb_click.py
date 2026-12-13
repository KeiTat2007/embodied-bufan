"""PhysBrain 认块 + 颜色分割出几何（pb_mode=2）、问 PhysBrain 的话可配置、B 点选（pick --click）。"""
from __future__ import annotations

import io
import json
import math
import os
import shutil
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

import yaml

from fastbuild import clicker, flow, simcam
from fastbuild import cli as FCLI
from fastbuild import vision as V
from fastbuild.config import DEFAULT_FAST, ConfigError, parse_fast
from fastbuild.physbrain import Located
from fastbuild.pixels import Pixels
from harness import simflow

from test_fast_flow import ONE_GREEN, AutoBuild, FastSimCase, supply
from test_fast_vision import FakePB, _world

NEED_PNG = not V.backend()["read"].startswith("numpy")


def _raw():
    return yaml.safe_load(DEFAULT_FAST.read_text(encoding="utf-8"))


class RecordingPB(FakePB):
    def __init__(self, point=None, raise_exc=None):
        super().__init__(point)
        self.targets = []
        self.raise_exc = raise_exc

    def locate(self, image, target):
        self.targets.append(target)
        if self.raise_exc:
            self.calls += 1
            raise self.raise_exc
        return super().locate(image, target)


class Phrases(unittest.TestCase):
    def test_default_and_custom(self):
        f = parse_fast(_raw())
        self.assertEqual(f.phrase("head", "red"), "the red cube")
        raw = _raw()
        raw["phrases"]["wrist"] = "the {color} block nearest the image center"
        f = parse_fast(raw)
        self.assertEqual(f.phrase("wrist", "black"), "the black block nearest the image center")
        self.assertEqual(f.with_overrides({"fast.pb_mode": 1}).phrase("wrist", "red"),
                         "the red block nearest the image center", "覆盖数字参数不能丢掉文字参数")

    def test_bad_phrases_rejected(self):
        for bad in ({"head": "a cube", "wrist": "the {color} cube"},          # 没有 {color}
                    {"head": "the {color} cube"},                               # 缺 wrist
                    {"head": "the {color} cube", "wrist": "x {color}", "side": "the {color}"},   # 多出一项
                    {"head": "the {color} {size} cube", "wrist": "the {color} cube"}):           # 多余花括号
            raw = _raw()
            raw["phrases"] = bad
            with self.assertRaises(ConfigError):
                parse_fast(raw)
        raw = _raw()
        del raw["phrases"]
        with self.assertRaises(ConfigError):
            parse_fast(raw)


@unittest.skipUnless(NEED_PNG, "没有 cv2 或 PIL，存不了 png（PhysBrain 不收 .npy）")
class HeadWithPB(unittest.TestCase):
    """头部图：两块红色、一块黄色。"""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="fast_pbh_"))
        self.w = _world([("a", "red", -0.06, -0.30, 0), ("b", "red", 0.10, -0.30, 0), ("y", "yellow", 0.02, -0.30, 0)])
        self.img = V.save_image(str(self.tmp / "head.png"), simcam.render_head(self.w, seed=1))
        self.uv_b = simflow.project(self.w, 0.10, -0.30)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def px(self, pb, **ov):
        f = parse_fast(_raw()).with_overrides(ov)
        return Pixels(f, self.tmp / "v", pb=pb)

    def test_mode2_agree_puts_pb_block_first_keeps_others(self):
        pb = RecordingPB(self.uv_b)
        hc = self.px(pb).head_candidates(self.img, "red")
        self.assertEqual(pb.targets, ["the red cube"])
        self.assertEqual(len(hc["cands"]), 2, "另一块红色留着，detect 不过时换它、腕部配对也要用")
        self.assertEqual(hc["cands"][0]["source"], "color+physbrain")
        self.assertTrue(V.point_in_bbox(self.uv_b, hc["cands"][0]["bbox"]))

    def test_mode2_disagree_stops(self):
        far = simflow.project(self.w, 0.02, -0.30)          # 指到黄色积木上
        hc = self.px(RecordingPB(far)).head_candidates(self.img, "red")
        self.assertEqual(hc["cands"], [])
        self.assertIn("对不上", hc["note"])
        self.assertTrue(hc["pb"]["disagree"])

    def test_mode2_pb_down_means_color_only(self):
        for pb in (RecordingPB(None), RecordingPB(raise_exc=OSError("连不上"))):
            hc = self.px(pb).head_candidates(self.img, "red")
            self.assertEqual(len(hc["cands"]), 2)
            self.assertTrue(hc["pb"]["no_opinion"])
            self.assertEqual(pb.calls, 1)

    def test_mode1_does_not_ask_when_color_finds_blocks(self):
        pb = RecordingPB(self.uv_b)
        hc = self.px(pb, **{"fast.pb_mode": 1}).head_candidates(self.img, "red")
        self.assertEqual(pb.calls, 0)
        self.assertEqual(len(hc["cands"]), 2)

    def test_pb_alone_only_when_allowed(self):
        pt = self.uv_b
        hc = self.px(RecordingPB(pt)).head_candidates(self.img, "green")        # 图里没有绿色
        self.assertEqual(hc["cands"], [])
        self.assertIn("不单独用", hc["note"])
        hc = self.px(RecordingPB(pt), **{"pb.accept_alone": 1, "vision.head_block_px": 40.0}
                     ).head_candidates(self.img, "green")
        self.assertEqual(len(hc["cands"]), 1)
        self.assertEqual(hc["cands"][0]["source"], "physbrain")


    def test_pb_command_reports_on_blob_and_disagreement(self):
        def run(point, *extra):
            buf = io.StringIO()
            with mock.patch.object(FCLI.PhysBrain, "from_env", lambda *a, **k: RecordingPB(point)), \
                    redirect_stdout(buf):
                code = FCLI.main(["pb", self.img, "--color", "red", "--out", str(self.tmp / "a_pb.png"), *extra])
            return code, json.loads(buf.getvalue())

        code, r = run(self.uv_b)
        self.assertEqual(code, 0)
        self.assertIsNotNone(r["on_blob"])
        self.assertLess(r["dist_to_top_px"], 20)
        self.assertEqual(r["phrase"], "the red cube")
        code, r = run(simflow.project(self.w, 0.02, -0.30), "--phrase", "the red block on the left")
        self.assertIsNone(r["on_blob"])
        self.assertIn("不在任何 red 色块上", r["message"])
        self.assertEqual(r["phrase"], "the red block on the left")
        with mock.patch.object(FCLI.PhysBrain, "from_env", lambda *a, **k: None):
            buf = io.StringIO()
            with redirect_stdout(buf):
                code = FCLI.main(["pb", self.img, "--color", "red"])
        self.assertEqual(code, 2)


@unittest.skipUnless(NEED_PNG, "没有 cv2 或 PIL，存不了 png（PhysBrain 不收 .npy）")
class WristWithPB(unittest.TestCase):
    """腕部图：目标 red-a，同色 red-b 在旁边；头部相机偏 +5 cm，投影配对能认出 red-a。"""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="fast_pbw_"))
        blocks = [("a", "red", 0.10, -0.30, 0), ("b", "red", 0.17, -0.30, 0), ("y", "yellow", 0.03, -0.30, 0)]
        w = _world(blocks)
        center = (0.15, -0.30)
        self.meta = {"kind": "wrist", "phase": "demo", "center_xy": list(center), "k": simcam.WRIST_K,
                     "expected_uv": [640, 360]}
        self.img = V.save_image(str(self.tmp / "demo.png"), simcam.render_wrist(w, center, seed=2))
        uv = lambda x, y: list(simcam.wrist_uv_of(self.meta, x, y))  # noqa: E731
        self.exp = [uv(0.15, -0.30), uv(0.22, -0.30)]
        self.a, self.b, self.y = uv(0.10, -0.30), uv(0.17, -0.30), uv(0.03, -0.30)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def pick(self, pb, **ov):
        f = parse_fast(_raw()).with_overrides(ov)
        return Pixels(f, self.tmp / "v", pb=pb).wrist_point(self.img, "red", self.exp, "tri")

    def near_a(self, pk):
        return math.hypot(pk.value[0] - self.a[0], pk.value[1] - self.a[1]) < 3.0

    def test_mode2_confirms_paired_block(self):
        pb = RecordingPB(self.a)
        pk = self.pick(pb)
        self.assertTrue(pk.ok, pk.why)
        self.assertEqual(pk.source, "color+physbrain")
        self.assertTrue(self.near_a(pk))
        self.assertEqual(pb.targets, ["the top face of the red cube"])

    def test_pb_on_other_same_color_block_keeps_pairing(self):
        pk = self.pick(RecordingPB(self.b))
        self.assertTrue(pk.ok, pk.why)
        self.assertTrue(self.near_a(pk), "PhysBrain 不知道哪块是 tri 过的那块，按配对选")
        self.assertTrue(pk.detail["pb"]["other_same_color"])

    def test_pb_off_any_red_block_stops(self):
        pk = self.pick(RecordingPB(self.y))
        self.assertFalse(pk.ok)
        self.assertIn("对不上", pk.why)

    def test_pb_down_keeps_color_choice(self):
        pk = self.pick(RecordingPB(None))
        self.assertTrue(pk.ok, pk.why)
        self.assertTrue(self.near_a(pk))
        self.assertEqual(pk.source, "color")

    def test_mode1_not_asked_when_pairing_is_confident(self):
        pb = RecordingPB(self.y)
        pk = self.pick(pb, **{"fast.pb_mode": 1})
        self.assertTrue(pk.ok)
        self.assertEqual(pb.calls, 0)

    def test_pb_alone_needs_accept_alone(self):
        f = parse_fast(_raw())
        px = Pixels(f, self.tmp / "v", pb=RecordingPB([640, 360]))
        pk = px.wrist_point(self.img, "green", [[640, 360]], "tri")          # 图里没有绿色
        self.assertFalse(pk.ok)
        self.assertIn("不单独用", pk.why)
        px = Pixels(f.with_overrides({"pb.accept_alone": 1}), self.tmp / "v", pb=RecordingPB([640, 360]))
        pk = px.wrist_point(self.img, "green", [[640, 360]], "tri")
        self.assertTrue(pk.ok)
        self.assertEqual(pk.source, "physbrain")


class ClickCommand(FastSimCase):
    """auto 停下要点（不投影时腕部图两块绿色分不清）→ pick --click → B 点 → 接着搭。"""

    def setUp(self):
        super().setUp()
        raw = _raw()
        raw["fast"]["projector"] = 0
        self.fast_cfg = self.tmp / "fast.yaml"
        self.fast_cfg.write_text(yaml.safe_dump(raw, allow_unicode=True), encoding="utf-8")
        self.env = mock.patch.dict(os.environ, {"FASTBUILD_RUN_DIR": str(self.root)})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        super().tearDown()

    true_uv = AutoBuild.true_uv

    def cli(self, *argv):
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = FCLI.main([*argv, "--fast-config", str(self.fast_cfg)])
        return code, json.loads(buf.getvalue())

    def test_click_resumes_build_and_records_who(self):
        self.start(ONE_GREEN, {"supply": supply(("white", -0.18), ("green", -0.03), ("green", 0.03), ("red", 0.18))})
        code, r = self.cli("auto")
        self.assertEqual(r["status"], "need_input", r["message"])
        self.assertEqual(r["next"][0], "pick green-1 --click")
        self.assertIn("请 B 运行 pick green-1 --click", r["message"])
        self.assertEqual(r["need"]["by"], "B")
        seen = []

        def fake_click(kind, image, hint, annotated=None):
            seen.append((kind, image, annotated))
            return self.true_uv(image)

        guard = 0
        with mock.patch.object(clicker, "CLICKER", fake_click):
            while r["status"] == "need_input":
                guard += 1
                self.assertLess(guard, 6)
                code, r = self.cli("pick", "green-1", "--click")
                self.assertIn(r["status"], ("done", "need_input"), r["message"])
        self.assertTrue(seen and seen[0][0] == "uv" and seen[0][1])
        code, r = self.cli("auto")
        self.assertEqual(r["status"], "done", r["message"])
        self.assert_all_verified()
        ev = [e for e in self.events() if e["kind"] == "manual_input"]
        self.assertTrue(ev and all(e["by"] == "B_click" for e in ev))

    def test_click_cancel_and_no_desktop_do_nothing(self):
        self.start(ONE_GREEN, {"supply": supply(("white", -0.18), ("green", -0.03), ("green", 0.03), ("red", 0.18))})
        code, r = self.cli("auto")
        self.assertEqual(r["status"], "need_input")
        n0 = len([e for e in self.events() if e["kind"] == "official"])
        with mock.patch.object(clicker, "CLICKER", lambda *a, **k: None):
            code, r = self.cli("pick", "green-1", "--click")
        self.assertEqual(r["status"], "refused")
        self.assertIn("取消", r["message"])

        def no_desktop(*a, **k):
            raise clicker.ClickError("没有桌面（DISPLAY 没设）")

        with mock.patch.object(clicker, "CLICKER", no_desktop):
            code, r = self.cli("pick", "green-1", "--click")
        self.assertEqual(r["status"], "refused")
        self.assertIn("--uv", r["message"])
        self.assertEqual(len([e for e in self.events() if e["kind"] == "official"]), n0, "取消、弹不出都不能动机械臂")
        self.assertEqual(self.build()["action"]["stage"], "need_uv_tri", "还停在要点的阶段")

    def test_click_refused_when_nothing_is_needed(self):
        self.start(ONE_GREEN)
        with mock.patch.object(clicker, "CLICKER", lambda *a, **k: self.fail("不该弹窗")):
            code, r = self.cli("pick", "green-1", "--click")
        self.assertEqual(r["status"], "refused")
        code, r = self.cli("pick", "green-1", "--click", "--uv", "[1,2]")
        self.assertEqual(r["status"], "error")


if __name__ == "__main__":
    unittest.main()
