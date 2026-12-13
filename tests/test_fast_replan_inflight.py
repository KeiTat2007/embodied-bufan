"""官方 tri 后换臂、改侧抓；fastbuild 在等官方进程时被打断（比如智能体软件的命令超时把它杀了）。"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import unittest
from pathlib import Path

from fastbuild import flow, runtime
from harness import actions as A
from harness import store

from test_fast_flow import ONE_GREEN, FastSimCase, supply

SUPPLY = supply(("white", -0.18), ("green", 0.06), ("red", 0.18))     # 绿色在 x>0：模拟器 plan 选右臂


class TriReplan(FastSimCase):
    def set_replan(self, **rp):
        w = Path(self.build()["sim"]["world"])
        d = json.loads(w.read_text(encoding="utf-8"))
        d["fast_replan"] = rp
        w.write_text(json.dumps(d), encoding="utf-8")

    def test_arm_switch_after_tri_is_followed(self):
        self.start(ONE_GREEN, {"supply": SUPPLY})
        self.set_replan(arm="left", strategy="side")
        r = self.run_fn(flow.cmd_auto)
        self.assertEqual(r["status"], "done", r["message"])
        self.assert_all_verified()
        ev = self.events()
        sw = [e for e in ev if e["kind"] == "arm_switched"]
        self.assertEqual(len(sw), 1)
        self.assertEqual((sw[0]["before"], sw[0]["after"], sw[0]["strategy"]), ("right", "left", "side"))
        placed = [e for e in ev if e["kind"] == "picked"]
        self.assertTrue(placed)

    def test_side_grasp_refused_when_not_allowed(self):
        self.start(ONE_GREEN, {"supply": SUPPLY})
        self.set_replan(arm="right", strategy="side")
        r = self.run_fn(flow.cmd_auto, fast={"fast.allow_side": 0, "fast.stop_on_fail": 1})
        # 模拟里 stop_on_fail 不生效，会按次数上限重试，最后这块记为失败
        self.assertIn(r["status"], ("failed", "done"), r["message"])
        fails = [e for e in self.events() if e["kind"] == "pick_failed"]
        self.assertTrue(fails and "侧抓" in fails[0]["why"])
        grasps = [e for e in self.events() if e["kind"] == "official" and e.get("phase") == "grasp"]
        self.assertEqual(grasps, [], "不允许侧抓时一次都不该下探")


def _sleeper() -> subprocess.Popen:
    # 命令行里带上 grab_flow，主控（Linux）上按 /proc/<pid>/cmdline 认得出是"官方进程"
    return subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)", "grab_flow"])


class Inflight(FastSimCase):
    def bdir(self) -> Path:
        return self.root / store.current_build_id(self.root)

    def test_normal_call_writes_then_removes_inflight(self):
        self.start(ONE_GREEN)
        ip = self.bdir() / runtime.INFLIGHT
        script = ("import json,os,sys; p=os.environ['FB_IP']; "
                  "print(json.dumps({'ok': True, 'seen': os.path.isfile(p), "
                  "'pid_ok': json.load(open(p))['pid'] == os.getpid()}))")
        env = dict(os.environ, FB_IP=str(ip))
        tf = runtime.TrackedFlow([sys.executable, "-c", script], self.bdir() / "state.json", self.bdir() / "calls_t",
                                 env=env, label="sim", inflight=ip)
        out = tf.run("detect", ["t1"], 30)
        self.assertEqual(out.status, "ok", out.reason)
        self.assertTrue(out.value("seen"), "调用期间要能看到 inflight.json")
        self.assertTrue(out.value("pid_ok"), "记的 pid 就是官方子进程")
        self.assertTrue(ip.exists(), "子进程返回后、结果记进账本之前，标记要留着")
        tf.committed()
        self.assertFalse(ip.exists(), "记进账本后才删")

    def write_inflight(self, pid: int, phase: str = "grasp") -> None:
        store.write_json_atomic(self.bdir() / runtime.INFLIGHT,
                                {"pid": pid, "phase": phase, "argv": ["bash", "run_grab_flow.sh", phase],
                                 "at": store.now_text(), "t": 0})

    def test_interrupted_while_official_still_running_locks_build(self):
        self.start(ONE_GREEN)
        p = _sleeper()
        try:
            self.write_inflight(p.pid)
            r = self.run_fn(flow.cmd_auto)
            self.assertEqual(r["status"], "refused", r["message"])
            b = self.build()
            self.assertTrue(b["blocked"])
            self.assertIn("被打断", b["blocked"]["reason"])
            self.assertIn("还在运行", b["blocked"]["reason"])
            self.assertEqual(b["blocked"]["pid"], p.pid, "进程还在跑：记下 pid，resolve 要等它结束")
            self.assertFalse((self.bdir() / runtime.INFLIGHT).exists())
            if os.name == "posix":
                r = self.run_fn(A.cmd_resolve)
                self.assertEqual(r["status"], "refused", "官方进程还在跑时不能解锁")
            self.assertFalse([e for e in self.events() if e["kind"] == "official"], "锁住后不能再调官方")
        finally:
            p.kill()
            p.wait()

    def test_interrupted_and_official_finished_still_locks(self):
        self.start(ONE_GREEN)
        p = subprocess.Popen([sys.executable, "-c", "pass"])
        p.wait()
        self.write_inflight(p.pid, "place_block")
        ctx = runtime.open_ctx("test", root=self.root)
        try:
            blk = ctx.build.blocked
            self.assertTrue(blk)
            self.assertIn("已经结束", blk["reason"])
            self.assertIsNone(blk["pid"])
        finally:
            ctx.session.close()
        self.assertTrue([e for e in self.events() if e["kind"] == "inflight_found"])

    def test_status_shows_inflight(self):
        self.start(ONE_GREEN)
        self.write_inflight(os.getpid(), "tri")
        ctx, _ = runtime.read_only_ctx(root=self.root)
        try:
            info = runtime.inflight_info(ctx.session.build_dir)
        finally:
            ctx.session.close()
        self.assertEqual(info["phase"], "tri")
        self.assertIn("alive", info)


if __name__ == "__main__":
    unittest.main()
