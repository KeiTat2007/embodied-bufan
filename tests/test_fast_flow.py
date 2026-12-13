"""fastbuild 全流程（模拟器 + 渲染的相机图）：自动搭完、弹窗次数、同色配对、要输入后接着搭、故障处理、耗时报表。"""
from __future__ import annotations

import io
import json
import shutil
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

from fastbuild import cli as FCLI
from fastbuild import flow, runtime, simcam, timing
from harness import runner, store  # noqa: F401
from harness.approval import Approver, ScriptedApprover
from harness.ledger import Build

from _util import Spec, v3

# 模拟每次调官方流程是一个子进程（约 1 s），一块积木约 10 次调用：布局尽量小。
STACK = [("white-1", -1, 0, 1, 0, []), ("red-1", -1, 0, 2, 0, ["white-1"])]     # 地面一块 + 叠一块
TWO_RED = [("red-1", -1, 0, 1, 0, []), ("red-2", 1, 0, 1, 0, [])]               # 默认取料区里两块红色只隔 6 cm
ONE_GREEN = [("green-1", 0, 0, 1, 0, [])]


def supply(*items):
    return [{"color": c, "xy_m": [x, -0.59], "yaw_deg": 0} for c, x in items]


class FastSimCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="fast_test_"))
        self.root = self.tmp / "runs"

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def start(self, blocks: Iterable[Spec] = STACK, scenario: Optional[Dict[str, Any]] = None):
        lp = self.tmp / "layout.json"
        lp.write_text(json.dumps(v3(blocks, name="测试布局")), encoding="utf-8")
        sp = None
        if scenario is not None:
            sp = self.tmp / "scenario.json"
            sp.write_text(json.dumps({"format": runner.SCENARIO_FORMAT, **scenario}), encoding="utf-8")
        return runtime.start_build(str(lp), "sim", scenario=None if sp is None else str(sp), root=self.root)

    def run_fn(self, fn, *args, approver: Optional[Approver] = None, fast: Optional[Dict[str, Any]] = None, **kw):
        name = {flow.cmd_auto: "auto", flow.cmd_pick: "pick", flow.cmd_place: "place"}.get(fn, getattr(fn, "__name__", "x"))
        name = name[4:] if name.startswith("cmd_") else name
        ctx = runtime.open_ctx(name, approver=approver, root=self.root)
        if fast:
            ctx.fcfg = ctx.fcfg.with_overrides(fast)
            ctx.pixels.f = ctx.fcfg
        try:
            r = fn(ctx, *args, **kw)
        except BaseException:
            ctx.session.close()          # 像被打断一样：不做正常收尾
            raise
        runtime.finish_ctx(ctx, keep_grant=FCLI.keep_grant(name, r))
        return r

    def build(self) -> Dict[str, Any]:
        bid = store.current_build_id(self.root)
        return store.read_json(self.root / bid / "build.json")

    def events(self) -> List[Dict[str, Any]]:
        bid = store.current_build_id(self.root)
        p = self.root / bid / "events.jsonl"
        return [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines() if l.strip()]

    def statuses(self) -> Dict[str, str]:
        return {k: t["status"] for k, t in self.build()["targets"].items()}

    def assert_all_verified(self):
        self.assertTrue(all(s == "verified" for s in self.statuses().values()), self.statuses())


class AutoBuild(FastSimCase):
    def test_stack_one_grant_hover_only_first_and_report(self):
        bdir, _ = self.start(STACK)
        ap = ScriptedApprover([True, True])
        r = self.run_fn(flow.cmd_auto, approver=ap)
        self.assertEqual(r["status"], "done", r["message"])
        self.assert_all_verified()
        # 模拟里复检由模拟器按真实位置判，不弹窗；真机每块复检弹一次
        self.assertEqual(ap.asked, ["放行：自动搭建", "确认放下 white-1"])
        self.assertFalse([e for e in self.events() if e["kind"] == "need_input"])
        b = self.build()
        self.assertIsNone(b["fast"]["grant"], "搭完以后放行要收回")
        self.assertEqual(b["fast"]["placed_count"], 2)
        rep = timing.report(bdir)
        self.assertEqual(rep["verified_blocks"], 2)
        self.assertIsNotNone(rep["avg_wall_s_per_block"])
        self.assertIn("tri", rep["official_s_by_phase"])
        self.assertTrue(all(x["need_input"] == 0 for x in rep["blocks"]))
        self.assertIn("复检 PASS 2 块", timing.render(rep))

    def test_two_same_color_blocks_in_default_supply(self):
        self.start(TWO_RED)
        r = self.run_fn(flow.cmd_auto)
        self.assertEqual(r["status"], "done", r["message"])
        self.assert_all_verified()
        self.assertFalse([e for e in self.events() if e["kind"] == "need_input"])

    def test_pairing_resolves_bias_toward_same_color_neighbour(self):
        # 三块绿色相隔 6 cm，头部相机偏 +5 cm：只看"离预估点最近"会选到邻居
        sc = {"supply": supply(("white", -0.18), ("green", -0.06), ("green", 0.0), ("green", 0.06), ("red", 0.18)),
              "head_bias_m": [0.05, 0.0]}
        self.start(ONE_GREEN, sc)
        r = self.run_fn(flow.cmd_auto)
        self.assertEqual(r["status"], "done", r["message"])
        self.assert_all_verified()
        ev = self.events()
        self.assertFalse([e for e in ev if e["kind"] == "need_input"])
        tri = [e for e in ev if e["kind"] == "vision" and e.get("what") == "tri" and e.get("target") == "green-1"]
        self.assertTrue(tri and len(tri[-1]["expected"]["uvs"]) >= 3, "其他两块绿色应该也投影进来配对")
        self.assertEqual(len([e for e in ev if e["kind"] == "detect_other" and e.get("target") == "green-1"]), 2)

    def test_need_input_then_resume(self):
        # 不投影（projector=0）时，腕部图里两块绿色分不清 → 停下要点；补点后接着搭
        sc = {"supply": supply(("white", -0.18), ("green", -0.03), ("green", 0.03), ("red", 0.18))}
        self.start(ONE_GREEN, sc)
        fast = {"fast.projector": 0}
        r = self.run_fn(flow.cmd_auto, fast=fast)
        guard = 0
        while r["status"] == "need_input":
            guard += 1
            self.assertLess(guard, 6)
            need = r["need"]
            self.assertEqual(need["kind"], "uv")
            self.assertIn("分不清", r["message"])
            self.assertTrue(need.get("annotated"))
            uv = self.true_uv(need["image"])
            tid = self.build()["action"]["target"]
            r = self.run_fn(flow.cmd_pick, tid, None, uv, fast=fast)
            self.assertIn(r["status"], ("done", "need_input"), r["message"])
            if r["status"] == "done":
                self.assertTrue(self.build()["fast"]["grant"], "补输入时放行要保留")
                r = self.run_fn(flow.cmd_auto, fast=fast)
        self.assertEqual(r["status"], "done", r["message"])
        self.assertGreaterEqual(guard, 1)
        self.assert_all_verified()

    def true_uv(self, image: str) -> List[float]:
        b = self.build()
        meta = json.loads(Path(image).with_suffix(".json").read_text(encoding="utf-8"))
        st = json.loads(Path(b["official"]["state"]).read_text(encoding="utf-8"))
        world = json.loads(Path(b["sim"]["world"]).read_text(encoding="utf-8"))
        key = st["target"]["key"]
        blk = next(x for x in world["blocks"] if x["key"] == key)
        return [round(c, 1) for c in simcam.wrist_uv_of(meta, blk["x"], blk["y"])]

    def test_grant_refused_does_nothing(self):
        self.start(ONE_GREEN)
        r = self.run_fn(flow.cmd_auto, approver=ScriptedApprover([False]))
        self.assertEqual(r["status"], "refused")
        self.assertFalse([e for e in self.events() if e["kind"] == "official"])

    def test_max_blocks_keeps_grant(self):
        self.start(STACK)
        ap = ScriptedApprover([True, True])
        r = self.run_fn(flow.cmd_auto, max_blocks=1, approver=ap)
        self.assertEqual(r["status"], "done")
        self.assertEqual(list(self.statuses().values()).count("verified"), 1)
        self.assertTrue(self.build()["fast"]["grant"])
        ap2 = ScriptedApprover([])
        r = self.run_fn(flow.cmd_auto, approver=ap2)
        self.assertEqual(r["status"], "done", r["message"])
        self.assertEqual(ap2.asked, [], "第二次不该再问放行，也不该再悬停")
        self.assert_all_verified()


class Faults(FastSimCase):
    def test_empty_grasp_retries_in_sim(self):
        self.start(ONE_GREEN, {"faults": [{"phase": "grasp", "nth": 1, "effect": "empty"}]})
        r = self.run_fn(flow.cmd_auto)
        self.assertEqual(r["status"], "done", r["message"])
        self.assert_all_verified()
        self.assertEqual(self.build()["targets"]["green-1"]["attempts"], 2)

    def test_crash_locks_build_and_revokes_grant(self):
        self.start(ONE_GREEN, {"faults": [{"phase": "grasp", "nth": 1, "effect": "crash"}]})
        r = self.run_fn(flow.cmd_auto)
        self.assertEqual(r["status"], "unknown", r["message"])
        b = self.build()
        self.assertTrue(b["blocked"])
        self.assertIsNone(b["fast"]["grant"])
        r = self.run_fn(flow.cmd_auto)
        self.assertEqual(r["status"], "refused", "锁住以后 auto 不能接着动")

    def test_tri_gate_fail_retries_without_mask(self):
        self.start(ONE_GREEN, {"faults": [{"phase": "tri", "nth": 1, "effect": "gate_fail"}]})
        r = self.run_fn(flow.cmd_auto)
        self.assertEqual(r["status"], "done", r["message"])
        self.assert_all_verified()
        tri = [e for e in self.events() if e["kind"] == "official" and e.get("phase") == "tri"]
        self.assertEqual(len(tri), 2)
        self.assertIn("--mask", tri[0]["args"])
        self.assertNotIn("--mask", tri[1]["args"], "第二次去掉轮廓、同一个点重试")
        self.assertEqual(tri[0]["args"][0], tri[1]["args"][0])


class ReportAndCli(FastSimCase):
    def test_live_official_env_gets_settle_patch_only_when_set(self):
        bdir, _ = self.start(ONE_GREEN)
        b = Build(store.read_json(bdir / "build.json"))
        b.d["official"] = {"label": "live", "command": ["bash", "/x/lite-grasp/scripts/run_grab_flow.sh"],
                           "state": str(self.tmp / ".grab_state.json")}
        f = runtime.load_fast()
        fl = runtime.official_for(b, bdir, f)
        self.assertNotIn("FAST_TRI_SETTLE_S", fl.env)
        fl = runtime.official_for(b, bdir, f.with_overrides({"fast.tri_settle_s": 6}))
        self.assertEqual(fl.env["FAST_TRI_SETTLE_S"], "6")
        self.assertTrue(fl.env["PYTHONPATH"].startswith(str(runtime.SITEPATCH)))
        self.assertEqual(runtime.skill_dir_of(b), Path("/x/lite-grasp").resolve())

    def test_cli_vision_and_check_config(self):
        from harness import simflow
        from fastbuild import vision as V
        w = simflow.make_world(0.04, 0.53, [{"key": "a", "color": "red", "x": 0.0, "y": -0.3, "z": 0.53, "yaw": 0},
                                            {"key": "b", "color": "white", "x": 0.1, "y": -0.3, "z": 0.53, "yaw": 0}],
                               camera_center_xy=(0.0, -0.35))
        img = V.save_image(str(self.tmp / "head.npy"), simcam.render_head(w))
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = FCLI.main(["vision", img, "--kind", "head", "--out", str(self.tmp / "ann.npy")])
        out = json.loads(buf.getvalue())
        self.assertEqual(code, 0)
        self.assertEqual(out["counts"], {"white": 1, "yellow": 0, "red": 1, "green": 0, "black": 0})
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(FCLI.main(["check-config"]), 0)


if __name__ == "__main__":
    unittest.main()
