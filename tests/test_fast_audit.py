"""2026-12-13 代码审计报告的回归测试（fast-build-代码审计报告-2026-12-13.md，P0/P1/P2 各项）。

都在临时目录里跑：官方流程用小脚本回放官方的输出格式，或用模拟器；不连真机。
"""
from __future__ import annotations

import io
import json
import math
import os
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stdout, redirect_stderr
from pathlib import Path
from unittest import mock

import yaml

from fastbuild import cli as FCLI
from fastbuild import flow, runtime, simcam, timing
from fastbuild import vision as V
from fastbuild.config import DEFAULT_FAST, parse_fast
from fastbuild.physbrain import PhysBrain
from fastbuild.pixels import Pixels
from harness import actions as A
from harness import runner, store
from harness.approval import ScriptedApprover
from harness.config import ConfigError, DEFAULT_TUNING
from harness.official import OfficialFlow, Outcome

from test_fast_flow import ONE_GREEN, STACK, TWO_RED, FastSimCase, supply
from test_fast_pb_click import NEED_PNG, RecordingPB
from test_fast_vision import _world

from _util import v3

# ---------------------------------------------------------------- 官方输出回放

FAKE = r'''
import json, os, sys
spec = json.loads(os.environ["FAKE_SPEC"])
img = spec.get("write_image")
if img:
    open(img, "wb").write(b"\xff\xd8fakejpeg")
for line in spec["lines"]:
    if isinstance(line, str):
        print(line)
    else:
        print(json.dumps(line, ensure_ascii=False))
sys.exit(spec.get("rc", 0))
'''


class Replay(unittest.TestCase):
    """官方 0be6999 的输出格式，直接喂给 harness 的结果判断。"""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="audit_replay_"))
        self.script = self.tmp / "fake_grab_flow.py"
        self.script.write_text(FAKE, encoding="utf-8")

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_fake(self, phase, args, lines, rc=0, write_image=None):
        env = dict(os.environ, FAKE_SPEC=json.dumps({"lines": lines, "rc": rc, "write_image": write_image}))
        f = OfficialFlow([sys.executable, str(self.script)], self.tmp / ".grab_state.json", self.tmp / "calls",
                         env=env, label="live")
        return f.run(phase, args, 30)

    def need_bbox(self, img):
        return {"ok": False, "source": "dsh", "frame": {"ok": True, "image": img}, "image": img,
                "frame_shape": [720, 1280, 3], "K": [[1, 0, 0], [0, 1, 0], [0, 0, 1]], "need": "bbox",
                "hint": "请 dsh 看这张冻结帧，给出目标的像素框"}

    # P0-1
    def test_detect_without_bbox_need_bbox_is_ok(self):
        img = str(self.tmp / "head.jpg")
        out = self.run_fake("detect", ["t1"], [self.need_bbox(img)], write_image=img)
        self.assertEqual(out.status, "ok", out.reason)
        self.assertEqual(out.images(), [img])

    def test_detect_need_bbox_without_image_file_is_failed(self):
        img = str(self.tmp / "missing.jpg")
        out = self.run_fake("detect", ["t1"], [self.need_bbox(img)])
        self.assertEqual(out.status, "failed")
        self.assertIn("不存在", out.reason)

    def test_detect_need_bbox_with_error_is_failed(self):
        img = str(self.tmp / "head.jpg")
        out = self.run_fake("detect", ["t1"], [self.need_bbox(img), {"error": "相机掉线"}], write_image=img)
        self.assertEqual(out.status, "failed")

    def test_detect_need_bbox_nonzero_exit_is_failed(self):
        img = str(self.tmp / "head.jpg")
        out = self.run_fake("detect", ["t1"], [self.need_bbox(img)], rc=1, write_image=img)
        self.assertEqual(out.status, "failed")

    def test_detect_other_ok_false_still_failed(self):
        out = self.run_fake("detect", ["t1"], [{"ok": False, "reason": "需要 img_dir 才能把冻结帧落盘"}])
        self.assertEqual(out.status, "failed")
        self.assertIn("img_dir", out.reason)

    # P0-7
    def test_hover_main_line_ok(self):
        main = {"ok": True, "reason": None, "base_xy": {"x": 0.1, "y": -0.3}, "steps": [{"label": "lower"}]}
        out = self.run_fake("place_block", ['{"x":0.1,"y":-0.3}', "0.53", "--hover-only"],
                            [main, {"offset_source": "x"}, {"next_allowed": ["place_block"]}])
        self.assertEqual(out.status, "ok", out.reason)

    def test_hover_truncated_main_line_is_unknown(self):
        trunc = json.dumps({"ok": True, "steps": [{"label": "lower", "tip": [0.1] * 1200}]})[:3990]
        out = self.run_fake("place_block", ['{"x":0.1,"y":-0.3}', "0.53", "--hover-only"],
                            [trunc, {"offset_source": "x", "offset_m": 0.02}, {"next_allowed": ["place_block"]}])
        self.assertEqual(out.status, "unknown", out.reason)

    def test_hover_aux_lines_only_is_unknown(self):
        out = self.run_fake("place_block", ['{"x":0.1,"y":-0.3}', "0.53", "--hover-only"],
                            [{"offset_source": "x"}, {"next_allowed": ["place_block"]}])
        self.assertEqual(out.status, "unknown")


# ---------------------------------------------------------------- P0-5 开度证据

class _Ctx:
    def __init__(self, state_path, tol=8.0):
        self.flow = type("F", (), {"state_path": state_path})()
        self.cfg = {"pick.held_tol_mm": tol}


class GraspEvidence(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="audit_grasp_"))
        self.ctx = _Ctx(self.tmp / ".grab_state.json")

    def out(self, record=None, messages=(), started=None):
        return Outcome("grasp", [], "ok", "", 0, False, 1, 1.0, messages=list(messages), record=record,
                       started_at=time.time() - 1 if started is None else started)

    def last_grasp(self, data):
        (self.tmp / "last_grasp.json").write_text(json.dumps(data), encoding="utf-8")

    def test_side_held_mm(self):
        held, src, prob = A.grasp_evidence(self.ctx, self.out({"held_mm": 39.4}))
        self.assertIsNone(prob)
        self.assertEqual(held, 39.4)

    def test_top_grasp_reads_grip_hold_from_last_grasp(self):
        self.last_grasp({"route": "top", "close": {"opening_mm": 40.2}, "grip_hold": {"opening_now_mm": 39.8}})
        held, src, prob = A.grasp_evidence(self.ctx, self.out({"held_mm": None}))
        self.assertIsNone(prob, prob)
        self.assertEqual(held, 39.8)
        self.assertIn("grip_hold", src)

    def test_top_grasp_without_any_opening_is_problem(self):
        held, src, prob = A.grasp_evidence(self.ctx, self.out({"held_mm": None}, [{"ok": True, "held_mm": None}]))
        self.assertIsNone(held)
        self.assertIn("没给出", prob)

    def test_stale_last_grasp_not_used(self):
        self.last_grasp({"grip_hold": {"opening_now_mm": 39.8}})
        old = time.time() - 3600
        os.utime(self.tmp / "last_grasp.json", (old, old))
        held, _, prob = A.grasp_evidence(self.ctx, self.out({"held_mm": None}))
        self.assertIsNotNone(prob, "上一轮的 last_grasp.json 不能当这一轮的证据")

    def test_nan_and_conflict(self):
        _, _, prob = A.grasp_evidence(self.ctx, self.out({"held_mm": float("nan")}))
        self.assertIsNotNone(prob)
        self.last_grasp({"held_mm": 20.0})
        _, _, prob = A.grasp_evidence(self.ctx, self.out({"held_mm": 40.0}))
        self.assertIn("对不上", prob)


# ---------------------------------------------------------------- 模拟器里的流程

def _approver_log(ap):
    return list(ap.asked)


class Flow(FastSimCase):
    def bdir(self) -> Path:
        return self.root / store.current_build_id(self.root)

    def official(self, phase=None):
        ev = [e for e in self.events() if e["kind"] == "official"]
        return [e for e in ev if phase is None or e.get("phase") == phase]

    # ---------- P0-1 ----------
    def test_frame_changed_between_bbox_and_detect_stops_recognition(self):
        self.start(ONE_GREEN)
        w = Path(self.build()["sim"]["world"])
        d = json.loads(w.read_text(encoding="utf-8"))
        d["fast_head_change_m"] = [0.03, 0.0]
        w.write_text(json.dumps(d), encoding="utf-8")
        r = self.run_fn(flow.cmd_auto)
        self.assertNotEqual(r["status"], "done")
        self.assertTrue([e for e in self.events() if e["kind"] == "frame_mismatch"])
        self.assertEqual(self.official("plan"), [], "帧对不上时不能接着规划")

    def test_static_scene_frame_check_passes(self):
        self.start(ONE_GREEN)
        r = self.run_fn(flow.cmd_auto)
        self.assertEqual(r["status"], "done", r["message"])
        b = self.build()
        self.assertFalse([e for e in self.events() if e["kind"] == "frame_mismatch"])

    # ---------- P0-2 ----------
    def _interrupt_after(self, phase, when="start"):
        """在调官方 phase 时注入 KeyboardInterrupt：start = 子进程启动后、等待中；return = 返回后、落盘前。"""
        if when == "start":
            orig = runtime.TrackedFlow._after_start

            def boom(self_, proc):
                orig(self_, proc)
                if self_._calls() and self_._calls()[-1]["phase"] == phase:
                    proc.wait()                 # 让模拟器把这一步做完（真机上它会继续跑）
                    raise KeyboardInterrupt
            return mock.patch.object(runtime.TrackedFlow, "_after_start", boom)
        orig_call = A.call

        def call(ctx, ph, *args):
            out = orig_call(ctx, ph, *args)
            if ph == phase:
                raise KeyboardInterrupt
            return out
        return mock.patch.object(flow.A, "call", call)

    def _assert_locked_after_reopen(self):
        ctx = runtime.open_ctx("status-like", root=self.root)
        try:
            self.assertTrue(ctx.build.blocked, "重开时必须锁住")
            self.assertIn("被打断", ctx.build.blocked["reason"])
        finally:
            ctx.session.close()

    def test_interrupt_while_waiting_keeps_marker_and_locks(self):
        self.start(ONE_GREEN)
        with self._interrupt_after("tri", "start"):
            with self.assertRaises(KeyboardInterrupt):
                self.run_fn(flow.cmd_auto)
        self.assertTrue((self.bdir() / runtime.INFLIGHT).exists(), "被打断时标记要留着")
        self._assert_locked_after_reopen()

    def test_interrupt_after_grasp_returned_before_ledger_locks(self):
        self.start(ONE_GREEN)
        with self._interrupt_after("grasp", "return"):
            with self.assertRaises(KeyboardInterrupt):
                self.run_fn(flow.cmd_auto)
        b = self.build()
        self.assertIsNone(b["holding"], "账本还没记抓到")
        self.assertTrue((self.bdir() / runtime.INFLIGHT).exists())
        self._assert_locked_after_reopen()

    def test_save_failure_after_grasp_locks(self):
        self.start(ONE_GREEN)
        orig_save = runtime.FastCtx.save
        state = {"armed": False}
        orig_call = A.call

        def call(ctx, ph, *args):
            out = orig_call(ctx, ph, *args)
            if ph == "grasp":
                state["armed"] = True
            return out

        def save(self_):
            if state["armed"]:
                raise OSError("磁盘满（注入）")
            orig_save(self_)
        with mock.patch.object(flow.A, "call", call), mock.patch.object(runtime.FastCtx, "save", save):
            with self.assertRaises(OSError):
                self.run_fn(flow.cmd_auto)
        self.assertTrue((self.bdir() / runtime.INFLIGHT).exists())
        self._assert_locked_after_reopen()

    # ---------- P0-3 ----------
    def test_down_revokes_grant_and_next_auto_asks_again(self):
        self.start(STACK)
        r = self.run_fn(flow.cmd_auto, max_blocks=1)
        self.assertEqual(r["status"], "done", r["message"])
        self.assertTrue(self.build()["fast"]["grant"], "正常分块：放行保留")
        r = self.run_fn(A.cmd_down)
        self.assertEqual(r["status"], "done", r["message"])
        self.assertIsNone(self.build()["fast"]["grant"], "收工后放行要收回")
        n0 = len(self.official())
        ap = ScriptedApprover([False])
        r = self.run_fn(flow.cmd_auto, approver=ap)
        self.assertEqual(r["status"], "refused")
        self.assertEqual(ap.asked, ["放行：自动搭建"], "收工后再 auto 要重新问放行")
        self.assertEqual(len(self.official()), n0, "没放行就不能有任何官方调用（包括 up）")

    def test_failed_manual_pick_revokes_grant(self):
        sc = {"supply": supply(("white", -0.18), ("green", -0.03), ("green", 0.03), ("red", 0.18)),
              "faults": [{"phase": "grasp", "nth": 1, "effect": "empty"}]}
        self.start(ONE_GREEN, sc)
        fast = {"fast.projector": 0}
        r = self.run_fn(flow.cmd_auto, fast=fast)
        self.assertEqual(r["status"], "need_input", r["message"])
        self.assertTrue(self.build()["fast"]["grant"], "等补点：放行保留")
        guard = 0
        while r["status"] == "need_input":
            guard += 1
            self.assertLess(guard, 6)
            meta = json.loads(Path(r["need"]["image"]).with_suffix(".json").read_text(encoding="utf-8"))
            w = json.loads(Path(self.build()["sim"]["world"]).read_text(encoding="utf-8"))
            st = json.loads((Path(self.build()["official"]["state"])).read_text(encoding="utf-8"))
            key = (st.get("target") or {}).get("key")
            blk = next(b for b in w["blocks"] if b["key"] == key)
            uv = list(simcam.wrist_uv_of(meta, blk["x"], blk["y"]))
            r = self.run_fn(flow.cmd_pick, "green-1", None, uv, fast=fast)
        self.assertEqual(r["status"], "failed", r["message"])     # 注入的空夹
        self.assertIsNone(self.build()["fast"]["grant"], "补点后续抓失败：放行要收回")

    def test_interrupted_command_revokes_grant(self):
        self.start(STACK)
        self.run_fn(flow.cmd_auto, max_blocks=1)
        self.assertTrue(self.build()["fast"]["grant"])
        ctx = runtime.open_ctx("auto", root=self.root)
        ctx.session.close()               # 模拟被杀：没有正常收尾
        ctx = runtime.open_ctx("status", root=self.root)
        try:
            self.assertIsNone(ctx.build.d["fast"]["grant"], "上一条命令没正常结束：放行收回")
        finally:
            runtime.finish_ctx(ctx)
        self.assertTrue([e for e in self.events() if e["kind"] == "interrupted_command"])

    def test_resolve_revokes_grant(self):
        sc = {"faults": [{"phase": "place_block", "nth": 2, "effect": "drop"}]}
        self.start(STACK, sc)
        r = self.run_fn(flow.cmd_auto, fast={"fast.hover_confirm_first": 0})
        self.assertTrue(r["blocked"], r["message"])
        self.assertEqual(r["next"], ["status", "resolve"])
        self.assertIsNone(self.build()["fast"]["grant"])
        r = self.run_fn(A.cmd_resolve)
        self.assertEqual(r["status"], "done", r["message"])
        self.assertIsNone(self.build()["fast"]["grant"], "解锁只确认现场，不恢复放行")

    def test_cli_keep_grant_policy(self):
        self.assertTrue(FCLI.keep_grant("pick red-1", {"status": "need_input"}))
        self.assertFalse(FCLI.keep_grant("pick red-1", {"status": "failed"}))
        self.assertFalse(FCLI.keep_grant("down", {"status": "done"}))
        self.assertFalse(FCLI.keep_grant("retreat", {"status": "done"}))
        self.assertFalse(FCLI.keep_grant("verify red-1", {"status": "failed"}))
        self.assertFalse(FCLI.keep_grant("place red-1", {"status": "failed", "blocked": True}))

    # ---------- P0-4 ----------
    def test_start_refused_while_old_build_command_running(self):
        self.start(ONE_GREEN)
        old = store.current_build_id(self.root)
        lk = store.BuildLock(self.root / old)
        lk.acquire("auto（另一个进程）")
        try:
            with self.assertRaises(runner.StartError):
                self.start(ONE_GREEN)
            with self.assertRaises(runner.StartError):
                runtime.start_build(str(self.tmp / "layout.json"), "sim", root=self.root, force=True)
        finally:
            lk.release()
        self.assertEqual(store.current_build_id(self.root), old, "CURRENT 不能被切走")

    def test_start_refused_with_inflight(self):
        self.start(ONE_GREEN)
        store.write_json_atomic(self.bdir() / store.INFLIGHT_FILE, {"pid": None, "phase": "tri"})
        with self.assertRaises(runner.StartError):
            runtime.start_build(str(self.tmp / "layout.json"), "sim", root=self.root, force=True)

    def test_robot_lock_blocks_second_process_but_status_works(self):
        self.start(ONE_GREEN)
        state = self.build()["official"]["state"]
        env = dict(os.environ, PYTHONPATH=str(runner.REPO_ROOT),
                   TEAM_ROBOT_LOCK_DIR=os.environ.get("TEAM_ROBOT_LOCK_DIR", ""))
        code = ("import sys,time; from harness import store; "
                "lk=store.RobotLock(sys.argv[1]); lk.acquire('harness auto'); print('held', flush=True); time.sleep(30)")
        p = subprocess.Popen([sys.executable, "-c", code, state], stdout=subprocess.PIPE, env=env, text=True,
                             encoding="utf-8")
        try:
            self.assertEqual(p.stdout.readline().strip(), "held")
            with self.assertRaises(store.StoreError) as cm:
                runtime.open_ctx("auto", root=self.root)
            self.assertIn(store.ROBOT_BUSY, str(cm.exception))
            ctx, _ = runtime.read_only_ctx(root=self.root)
            ctx.session.close()
            buf = io.StringIO()
            with redirect_stdout(buf), mock.patch.object(runtime, "fast_root", lambda: self.root):
                self.assertEqual(FCLI.main(["status"]), 0)
        finally:
            p.kill()
            p.wait()
            p.stdout.close()

    # ---------- P0-5 ----------
    def test_unconfirmed_hold_is_unknown_and_not_holding(self):
        self.start(ONE_GREEN)
        with mock.patch.object(A, "grasp_evidence", lambda ctx, out: (None, "", "没给出开度（注入）")):
            r = self.run_fn(flow.cmd_auto)
        self.assertEqual(r["status"], "unknown", r["message"])
        b = self.build()
        self.assertIsNone(b["holding"])
        self.assertTrue(b["blocked"])
        self.assertEqual(self.official("place_block"), [])
        phases = [e.get("phase") for e in self.official()]
        self.assertEqual(phases[-1], "grasp", "确认不了持物时不再动臂（不 retreat）")

    def test_nan_surface_z_refused(self):
        lp = self.tmp / "layout.json"
        lp.write_text(json.dumps(v3(ONE_GREEN)), encoding="utf-8")
        with self.assertRaises(runner.StartError) as cm:
            runtime.start_build(str(lp), "sim", root=self.root, surface_z=float("nan"))
        self.assertIn("SURFACE_Z_BAD", json.dumps(cm.exception.detail["plan"]["issues"], ensure_ascii=False))
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            FCLI.build_parser().parse_args(["start", str(lp), "--sim", "--surface-z", "nan"])

    # ---------- P0-7 ----------
    def test_hover_then_confirm_then_place_order(self):
        self.start(ONE_GREEN)
        ap = ScriptedApprover([True, True])
        r = self.run_fn(flow.cmd_auto, approver=ap)
        self.assertEqual(r["status"], "done", r["message"])
        seq = []
        for e in self.events():
            if e["kind"] == "official" and e.get("phase") == "place_block":
                seq.append("hover" if "--hover-only" in e["args"] else "place")
            elif e["kind"] == "approval" and "悬停确认" in str(e.get("what")):
                seq.append("confirm")
        self.assertEqual(seq, ["hover", "confirm", "place"])

    # ---------- P0-8 ----------
    def _fast_file(self, **ov):
        raw = yaml.safe_load(DEFAULT_FAST.read_text(encoding="utf-8"))
        for k, v in ov.items():
            sec, key = k.split(".")
            raw[sec][key] = v
        p = self.tmp / f"fast_{len(list(self.tmp.glob('fast_*.yaml')))}.yaml"
        p.write_text(yaml.safe_dump(raw, allow_unicode=True), encoding="utf-8")
        return str(p)

    def test_fast_config_snapshot_persists_across_commands(self):
        lp = self.tmp / "layout.json"
        lp.write_text(json.dumps(v3(ONE_GREEN)), encoding="utf-8")
        runtime.start_build(str(lp), "sim", root=self.root, fast_path=self._fast_file(**{"fast.allow_side": 0}))
        ctx = runtime.open_ctx("status", root=self.root)
        try:
            self.assertEqual(ctx.fcfg["fast.allow_side"], 0, "后面的命令不传文件也要用 start 时的参数")
        finally:
            runtime.finish_ctx(ctx)

    def test_changed_fast_config_via_env_revokes_grant(self):
        self.start(STACK)
        self.run_fn(flow.cmd_auto, max_blocks=1)
        self.assertTrue(self.build()["fast"]["grant"])
        with mock.patch.dict(os.environ, {"FASTBUILD_CONFIG": self._fast_file(**{"fast.hover_confirm_first": 3})}):
            ctx = runtime.open_ctx("auto", root=self.root)
            try:
                self.assertEqual(ctx.fcfg["fast.hover_confirm_first"], 3)
                self.assertIsNone(ctx.build.d["fast"]["grant"], "参数变了：放行收回")
            finally:
                runtime.finish_ctx(ctx)
        self.assertTrue([e for e in self.events() if e["kind"] == "config_changed"])

    def test_changed_harness_config_refused(self):
        self.start(ONE_GREEN)
        raw = yaml.safe_load(DEFAULT_TUNING.read_text(encoding="utf-8"))
        raw["pick"]["max_attempts"] = 1 if raw["pick"]["max_attempts"] != 1 else 2
        p = self.tmp / "tuning2.yaml"
        p.write_text(yaml.safe_dump(raw, allow_unicode=True), encoding="utf-8")
        with self.assertRaises(ConfigError):
            runtime.open_ctx("auto", root=self.root, config_path=str(p))

    # ---------- P1 ----------
    def test_retreat_at_need_uv_persists_abandon(self):
        sc = {"supply": supply(("white", -0.18), ("green", -0.03), ("green", 0.03), ("red", 0.18))}
        self.start(ONE_GREEN, sc)
        r = self.run_fn(flow.cmd_auto, fast={"fast.projector": 0})
        self.assertEqual(r["status"], "need_input")
        self.assertIn("why", r["need"])
        r = self.run_fn(A.cmd_retreat)
        self.assertEqual(r["status"], "done", r["message"])
        b = self.build()
        self.assertIsNone(b["action"], "放弃要落盘")
        self.assertIsNone(b["fast"]["grant"], "主动放弃：放行收回")
        ctx = runtime.open_ctx("x", root=self.root)
        try:
            self.assertIsNone(flow.pending_need(ctx), "重开后不能再提示补旧图坐标")
        finally:
            runtime.finish_ctx(ctx)

    def test_rotation_layout_refused_before_grant_and_up(self):
        # 转腕放置关掉（yaw.mode 0）时：要转角的布局在放行和起栈之前就拒绝。默认会转腕，见 test_fast_yaw
        self.start([("green-1", 0, 0, 1, 30, [])])
        ap = ScriptedApprover([True])
        r = self.run_fn(flow.cmd_auto, approver=ap, fast={"yaw.mode": 0})
        self.assertEqual(r["status"], "refused")
        self.assertEqual(r["code"], "ROTATION_NOT_SUPPORTED")
        self.assertEqual(ap.asked, [])
        self.assertEqual(self.official(), [])

    def test_finished_layout_auto_does_not_up(self):
        self.start(ONE_GREEN)
        self.assertEqual(self.run_fn(flow.cmd_auto)["status"], "done")
        self.run_fn(A.cmd_down)
        n0 = len(self.official())
        ap = ScriptedApprover([True])
        r = self.run_fn(flow.cmd_auto, approver=ap)
        self.assertEqual(r["status"], "done", r["message"])
        self.assertEqual(ap.asked, [])
        self.assertEqual(len(self.official()), n0, "没有活就不起栈")

    def test_missing_wrist_image_is_structured_failure(self):
        self.start(ONE_GREEN)
        orig = flow._last_image

        def no_demo(out):
            return None if out.phase == "demo" else orig(out)
        with mock.patch.object(flow, "_last_image", no_demo):
            r = self.run_fn(flow.cmd_auto, fast={"fast.stop_on_fail": 1})
        self.assertIn(r["status"], ("failed", "done"))
        fails = [e for e in self.events() if e["kind"] == "pick_failed"]
        self.assertTrue(fails and "腕部图" in fails[0]["why"])
        self.assertFalse([e for e in self.events() if e["kind"] == "need_input"], "不能让人在不存在的图上补点")

    def test_status_with_inflight_only_offers_verification(self):
        self.start(ONE_GREEN)
        store.write_json_atomic(self.bdir() / store.INFLIGHT_FILE, {"pid": None, "phase": "grasp", "at": "x"})
        buf = io.StringIO()
        with redirect_stdout(buf), mock.patch.object(runtime, "fast_root", lambda: self.root):
            FCLI.main(["status"])
        view = json.loads(buf.getvalue())
        self.assertEqual(view["next"], ["status", "resolve"])

    # ---------- P2 ----------
    def test_timing_attributes_up_and_down_to_global(self):
        bdir, _ = self.start(STACK)
        self.run_fn(flow.cmd_auto, max_blocks=1)
        self.run_fn(A.cmd_down)
        self.run_fn(flow.cmd_auto)
        rep = timing.report(bdir)
        rows = {x["id"]: x for x in rep["blocks"]}
        self.assertNotIn("up", rows["white-1"]["phases_s"])
        self.assertNotIn("down", rows["white-1"]["phases_s"])
        self.assertIn("up", rep["global"]["phases_s"])
        self.assertIn("down", rep["global"]["phases_s"])
        self.assertIsNotNone(rep["median_wall_s"])

    def test_vision_evidence_names_unique_across_commands(self):
        self.start(TWO_RED)
        self.run_fn(flow.cmd_auto, max_blocks=1)
        self.run_fn(flow.cmd_auto, max_blocks=1)
        pngs = sorted(p.name for p in (self.bdir() / "vision").glob("*.png"))
        self.assertEqual(len(pngs), len(set(pngs)))
        self.assertTrue(any("red-1_a1" in n for n in pngs) and any("red-2_a1" in n for n in pngs), pngs)
        ann = [e.get("annotated") for e in self.events() if e["kind"] == "vision" and e.get("annotated")]
        self.assertEqual(len(ann), len(set(ann)), "每条视觉事件指向自己的图")

    def test_sim_grasp_off_target_pixel_is_empty(self):
        self.start(ONE_GREEN)
        orig = Pixels.wrist_point

        def off(self_, image, color, expected, phase, gripper_px=None):
            pk = orig(self_, image, color, expected, phase, gripper_px)
            if phase == "grasp" and pk.ok:
                pk.value = [pk.value[0] + 300, pk.value[1]]          # 空白处
            return pk
        with mock.patch.object(Pixels, "wrist_point", off):
            self.run_fn(flow.cmd_auto, fast={"fast.stop_on_fail": 1})
        grasps = self.official("grasp")
        self.assertTrue(grasps)
        self.assertEqual(grasps[0]["status"], "failed", "点不在目标上，模拟器也不能抓成功")


# ---------------------------------------------------------------- P0-6 同色身份

@unittest.skipUnless(NEED_PNG, "没有 cv2 或 PIL，存不了 png（PhysBrain 不收 .npy）")
class SameColorIdentity(unittest.TestCase):
    """目标中心约 (490, 360)，邻块约 (700, 360)；PhysBrain 始终指邻块。"""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="audit_id_"))
        blocks = [("a", "red", 0.10, -0.30, 0), ("b", "red", 0.17, -0.30, 0)]
        w = _world(blocks)
        center = (0.15, -0.30)
        self.meta = {"center_xy": list(center), "k": simcam.WRIST_K}
        self.img = V.save_image(str(self.tmp / "demo.png"), simcam.render_wrist(w, center, seed=2))
        uv = lambda x, y: list(simcam.wrist_uv_of(self.meta, x, y))  # noqa: E731
        self.a, self.b = uv(0.10, -0.30), uv(0.17, -0.30)
        self.f = parse_fast(yaml.safe_load(DEFAULT_FAST.read_text(encoding="utf-8")))

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def pick(self, expected, pb_point):
        pb = None if pb_point is None else RecordingPB(pb_point)
        return Pixels(self.f, self.tmp / "v", pb=pb).wrist_point(self.img, "red", expected, "tri")

    def near_a(self, pk):
        return pk.ok and math.hypot(pk.value[0] - self.a[0], pk.value[1] - self.a[1]) < 3.0

    def test_table(self):
        full = [self.a, self.b]
        only_target = [self.a]
        for exp, pb, want in ((full, None, "a"), (full, self.b, "a"),
                              (only_target, None, "need"), (only_target, self.b, "need"),
                              (None, None, "need"), (None, self.b, "need")):
            with self.subTest(exp=None if exp is None else len(exp), pb=pb is not None):
                pk = self.pick(exp, pb)
                if want == "a":
                    self.assertTrue(self.near_a(pk), pk.why)
                else:
                    self.assertFalse(pk.ok, f"不能选邻块：{pk.value}")

    def test_cli_pb_uses_runtime_rule(self):
        px = Pixels(self.f, self.tmp / "v")
        rgb = V.load_image(self.img)
        blobs = px._blobs(rgb, "wrist", "red")
        H, W = rgb.shape[:2]
        i = px.pb_owner("wrist", self.b, blobs, W, H)
        self.assertIsNotNone(i)
        self.assertIsNone(px.pb_owner("wrist", [self.b[0] + 150, self.b[1]], blobs, W, H))


# ---------------------------------------------------------------- P2 PhysBrain 预算

class PBBudget(unittest.TestCase):
    def test_zero_retry_after_does_not_spin(self):
        tmp = Path(tempfile.mkdtemp(prefix="audit_pb_"))
        try:
            img = tmp / "x.png"
            img.write_bytes(b"x")
            pb = PhysBrain("http://127.0.0.1:1/mcp", None, timeout_s=0.2, busy_wait_max_s=0.0)
            calls = []
            pb.init = lambda: pb
            pb._call = lambda tool, args: calls.append(1) or {"ok": False, "reason": "server busy", "retry_after_s": 0}
            loc = pb.locate(str(img), "the red cube")
            self.assertFalse(loc.ok)
            self.assertEqual(len(calls), 1, "预算为零时不能反复问")
            pb2 = PhysBrain("http://127.0.0.1:1/mcp", None, timeout_s=0.2, busy_wait_max_s=60.0)
            calls.clear()
            pb2.init = lambda: pb2
            pb2._call = lambda tool, args: calls.append(1) or {"ok": False, "retry_after_s": 0}
            with mock.patch("fastbuild.physbrain.time.sleep", lambda s: None):
                pb2.locate(str(img), "the red cube")
            self.assertLessEqual(len(calls), 5, "次数有上限")
        finally:
            import shutil
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
