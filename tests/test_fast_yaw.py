"""转腕放置（fastbuild/yawplace.py）：角度换算、规划、动作顺序（假的官方 pipeline）、命令行约定、模拟全流程。"""
from __future__ import annotations

import json
import math
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List, Optional

import numpy as np

from fastbuild import flow, runtime, yawplace as Y
from harness.approval import ScriptedApprover

from test_fast_flow import FastSimCase, supply

R_DOWN = np.array([[1.0, 0.0, 0.0], [0.0, -1.0, 0.0], [0.0, 0.0, -1.0]])   # 开口轴 = 世界 +x，朝下


# ---------------- 假的官方运动学和 pipeline ----------------

class FakeKin:
    """q = [x, y, z, 腕部转角(rad), 0, 0, 0]；指尖位姿 = (x, y, z)、Rz(转角) @ R_base。
    腕部转角超出 [lo, hi] 时逆解"位置到了、姿态没到"（er 大），模拟腕部关节限位。"""

    def __init__(self, arm: str = "left", lo_deg: float = -170.0, hi_deg: float = 170.0, z_max: float = 0.70,
                 base_yaw_deg: float = 0.0):
        self.arm = arm
        self.lo, self.hi = math.radians(lo_deg), math.radians(hi_deg)
        self.z_max = z_max
        self.R_base = Y.rot_z(base_yaw_deg) @ R_DOWN
        self.ik_calls = 0

    def fk(self, q, frame=None):
        q = np.asarray(q, float)
        return q[:3].copy(), Y.rot_z(math.degrees(q[3])) @ R_DOWN

    def ik(self, p, R, seed, iters=300):
        self.ik_calls += 1
        p = np.asarray(p, float)
        R = np.asarray(R, float)
        want = math.atan2(R[1, 0], R[0, 0])
        seed_a = float(np.asarray(seed, float)[3])
        want = seed_a + math.atan2(math.sin(want - seed_a), math.cos(want - seed_a))   # 离种子最近的分支
        got = min(max(want, self.lo), self.hi)
        q = np.array([p[0], p[1], min(p[2], self.z_max), got, 0.0, 0.0, 0.0])
        ep = max(0.0, float(p[2]) - self.z_max)
        return q, ep, abs(want - got)


class FakeP:
    """官方 lite_grasp_agent.pipeline 的替身：记下每条运动指令，不动任何东西。"""
    SAFE_TRAVEL_Z = 0.68
    DEFAULT_CLEAR_DY = 0.10
    ARM_GRIP_KEY = {"right": "gripper_mm", "left": "left_gripper_mm"}

    def __init__(self, q0, held_mm: float = 39.4, kin_kw: Optional[Dict[str, Any]] = None, jam_wrist: bool = False):
        self.q = np.asarray(q0, float)
        self.grip = held_mm
        self.kin_kw = kin_kw or {}
        self.jam = jam_wrist
        self.calls: List[Dict[str, Any]] = []
        self.labels: List[str] = []
        self._LAST_DESCEND = {"contact": False}
        self.delegated: Optional[Dict[str, Any]] = None
        self.contact_on: Optional[str] = None

    def Kin(self, arm="left"):
        return FakeKin(arm, **self.kin_kw)

    def ensure_running(self):
        pass

    def state(self):
        return {"left": self.q.tolist(), "right": self.q.tolist(), "left_gripper_mm": self.grip,
                "gripper_mm": self.grip}

    def call(self, req):
        self.calls.append(req)
        self.labels.append(req.get("label", req.get("cmd")))
        if req.get("cmd") == "jpath":
            q = np.asarray(req["q"], float)
            if self.jam and str(req.get("label", "")).startswith("yaw_rot"):
                q = q.copy()
                q[3:] = self.q[3:]           # 腕部顶住，不转
            self.q = q
        return {"ok": True}

    def _jpath_until(self, kin, R, arm, q, p, chunks=1, rounds=3):
        self.labels.append(f"jpath_until:{len(self.labels)}")
        self._LAST_DESCEND["contact"] = False
        self.q = np.asarray(q, float)
        if self.contact_on and abs(float(p[2]) - self.contact_on_z) < 1e-6:
            self._LAST_DESCEND["contact"] = True
        return q, np.asarray(p, float), 0.0, 0.0

    def open_gripper(self, u, arm="left"):
        self.labels.append("open_gripper")
        self.grip = 78.0
        return {"ok": True}

    def _clear_back(self, kin, arm, dy=0.1, label=""):
        self.labels.append("clear_back")
        return True, {"move": "clear_y100"}

    def home(self, hang=False, arms=("left",)):
        self.labels.append("home")
        return {"goto_demo": {arms[0]: {"ok": True}}}

    def place_on_block(self, base_xy, z_base, offset_m, **kw):
        self.delegated = {"base_xy": base_xy, "z_base": z_base, **kw}
        return {"ok": True, "steps": [{"label": "lower"}], "base_xy": base_xy, "held_after_mm": 78.0}


Q0 = [0.10, -0.55, 0.60, 0.0, 0.0, 0.0, 0.0]          # 取料区上方，开口轴朝世界 +x（手里积木 0°）
BASE = (0.0, -0.40)
Z_BASE = 0.53
OFF = 0.022


def place(P: FakeP, target: float, **kw):
    return Y.place_with_yaw(P, BASE, Z_BASE, OFF, target, arm="left", **kw)


# ---------------- 纯计算 ----------------

class YawMath(unittest.TestCase):
    def test_equiv90(self):
        for d, e in ((0, 0), (30, 30), (45, 45), (46, -44), (-45, 45), (90, 0), (-100, -10), (135, 45), (179, -1)):
            self.assertAlmostEqual(Y.equiv90(d), e, places=6, msg=d)

    def test_candidates_sorted_and_limited(self):
        self.assertEqual(Y.candidates(30, 100), [30.0, -60.0])
        self.assertEqual(Y.candidates(-30, 100), [-30.0, 60.0])
        self.assertEqual(Y.candidates(45, 135), [-45.0, 45.0, -135.0, 135.0])     # 同样大小时先试负的
        self.assertEqual(Y.candidates(10, 45), [10.0])

    def test_held_yaw_from_opening_axis(self):
        self.assertAlmostEqual(Y.held_yaw_deg(Y.rot_z(25) @ R_DOWN), 25.0, places=6)
        tilted = np.array([[0.2, 0, 0.98], [0, 1, 0], [-0.98, 0, 0.2]])     # 开口轴差不多竖直
        self.assertIsNone(Y.held_yaw_deg(tilted))


# ---------------- 动作（假 pipeline）----------------

class PlaceWithYaw(unittest.TestCase):
    def test_rotates_in_small_steps_above_target_then_lowers_and_releases(self):
        P = FakeP(Q0)
        r = place(P, 30.0)
        self.assertTrue(r["ok"], r)
        y = r["yaw"]
        self.assertEqual(y["rotate_deg"], 30.0)
        self.assertAlmostEqual(y["resid_deg"], 0.0, places=3)
        rot = [c for c in P.calls if str(c.get("label", "")).startswith("yaw_rot")]
        self.assertEqual(len(rot), 3, "30° 按每步 10° 分 3 步")
        for c in rot:                       # 原地转：指尖 xy 一直在目标上方
            self.assertAlmostEqual(c["q"][0], BASE[0])
            self.assertAlmostEqual(c["q"][1], BASE[1])
        self.assertAlmostEqual(math.degrees(P.q[3]), 30.0, places=3)
        labels = [s["label"] for s in r["steps"]]
        self.assertEqual(labels, ["set_transit_z", "move_above", "rotate", "lower"])
        # 转腕高度：积木底面高出"下方顶面 + 边长 + rot_clear"
        self.assertGreaterEqual(y["z_rot"], Z_BASE + OFF + 0.040 + 0.010 - 1e-9)
        self.assertIn("open_gripper", P.labels)
        self.assertLess(P.labels.index("open_gripper"), P.labels.index("clear_back"))
        self.assertLess(P.labels.index("clear_back"), P.labels.index("home"))

    def test_prefers_smallest_rotation_and_falls_back_to_90_equivalent(self):
        P = FakeP(Q0, kin_kw={"lo_deg": -70, "hi_deg": 20})
        r = place(P, 30.0)                  # 30° 超出腕部上限，−60° 可以
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["yaw"]["rotate_deg"], -60.0)

    def test_unreachable_does_not_move(self):
        P = FakeP(Q0, kin_kw={"lo_deg": -20, "hi_deg": 20})
        r = place(P, 30.0)                  # 30° 和 −60° 都超出
        self.assertFalse(r["ok"])
        self.assertTrue(r["no_motion"])
        self.assertTrue(r["yaw_unreachable"])
        self.assertEqual(P.calls, [], "做不到时一条运动指令都不能发")
        self.assertEqual(r["yaw"]["suggest_supply_turn_deg"], 30.0)

    def test_small_angle_delegates_to_official(self):
        P = FakeP(Q0)
        r = place(P, 1.5)
        self.assertIsNotNone(P.delegated)
        self.assertTrue(r["yaw"]["delegated"])
        self.assertEqual(P.calls, [])

    def test_90_degree_symmetry_needs_no_turn(self):
        P = FakeP(Q0)
        place(P, 90.0)
        self.assertIsNotNone(P.delegated, "转 90° 的正方体和 0° 一样，不用转")

    def test_empty_hand_does_not_move(self):
        P = FakeP(Q0, held_mm=0.4)
        r = place(P, 30.0)
        self.assertTrue(r["no_motion"])
        self.assertEqual(P.calls, [])

    def test_wrist_jammed_stops_without_release(self):
        P = FakeP(Q0, jam_wrist=True)
        r = place(P, 30.0)
        self.assertFalse(r["ok"])
        self.assertNotIn("no_motion", r)
        self.assertNotIn("open_gripper", P.labels)
        self.assertNotIn("lower", [s["label"] for s in r["steps"]])

    def test_hover_only_stops_after_lowering(self):
        P = FakeP(Q0)
        r = place(P, 30.0, hover_only=True)
        self.assertTrue(r["ok"])
        self.assertTrue(r["hover_only"])
        self.assertNotIn("open_gripper", P.labels)
        # 悬停后再放：已经转到位，按开口轴算出来不用再转，交给官方
        r2 = place(P, 30.0)
        self.assertIsNotNone(P.delegated)
        self.assertTrue(r2["yaw"]["delegated"])

    def test_dry_run_plans_only(self):
        P = FakeP(Q0)
        r = place(P, -25.0, dry_run=True)
        self.assertTrue(r["ok"])
        self.assertTrue(r["dry"])
        self.assertEqual(P.calls, [])
        self.assertEqual([s["label"] for s in r["steps"]], ["set_transit_z", "move_above", "rotate", "lower"])

    def test_contact_before_rotation_aborts_without_release(self):
        P = FakeP(Q0)
        P.contact_on, P.contact_on_z = "move_above", None
        # 在转腕高度平移时就碰到东西
        pl = Y.plan_yaw(FakeKin(), np.array(Q0), np.array(Q0[:3]), R_DOWN, BASE, Z_BASE, OFF, 0.004, 0.05, 30.0,
                        dict(Y.DEFAULTS))
        P.contact_on_z = pl["z_rot"]
        r = place(P, 30.0)
        self.assertFalse(r["ok"])
        self.assertNotIn("open_gripper", P.labels)
        self.assertFalse([c for c in P.calls if str(c.get("label", "")).startswith("yaw_rot")])


# ---------------- 命令行约定（假 grab_flow）----------------

class GateRefused(Exception):
    def as_dict(self):
        return {"ok": False, "gate_refused": True, "reason": "顺序不对"}


class FakeGF:
    def __init__(self, P: FakeP, allowed=("place_block", "down", "retreat"), offset_ok: bool = True):
        self.P = P
        self.st: Dict[str, Any] = {"arm": "left", "target": {"height_m": 0.04}}
        self.allowed = list(allowed)
        self.out: List[Dict[str, Any]] = []
        self.finished: List[Any] = []
        self.flow_gate = SimpleNamespace(GateRefused=GateRefused)
        gf = self

        class G:
            @staticmethod
            def require(phase, st):
                if phase not in gf.allowed:
                    raise GateRefused()

        self.G = G
        self.place_offset = SimpleNamespace(place_offset=lambda st, g: (
            {"ok": True, "offset_m": OFF, "source": "grasp_check"} if offset_ok
            else {"ok": False, "reason": "缺少实测", "source": None}))

    def load(self):
        return self.st

    def ws_file(self, name):
        return str(Path(tempfile.gettempdir()) / "no_such_dir_yaw_test" / name)

    def j(self, x, n=4000):
        self.out.append(json.loads(json.dumps(x, default=str)))

    def finish(self, phase, ok, st, **extra):
        self.finished.append((phase, ok, extra))

    def next_allowed(self, st):
        return self.allowed


ARGS = ["place_block", json.dumps({"x": BASE[0], "y": BASE[1]}), str(Z_BASE), "--yaw", "30"]


class YawCli(unittest.TestCase):
    def test_success_records_place_block_with_yaw(self):
        gf = FakeGF(FakeP(Q0))
        self.assertEqual(Y.main(ARGS, gf=gf), 0)
        self.assertEqual(len(gf.finished), 1)
        phase, ok, extra = gf.finished[0]
        self.assertEqual(phase, "place_block")
        self.assertTrue(ok)
        self.assertEqual(extra["yaw"]["rotate_deg"], 30.0)
        self.assertEqual(extra["by"], "fastbuild.yawplace")
        main = gf.out[0]
        self.assertTrue(main["ok"])
        self.assertIn("steps", main)
        self.assertIn("base_xy", main)

    def test_gate_refused_exit_7_nothing_done(self):
        P = FakeP(Q0)
        gf = FakeGF(P, allowed=("detect", "down", "retreat"))
        self.assertEqual(Y.main(ARGS, gf=gf), Y.EXIT_REFUSED)
        self.assertEqual(gf.finished, [])
        self.assertEqual(P.calls, [])

    def test_unreachable_exit_8_not_recorded(self):
        P = FakeP(Q0, kin_kw={"lo_deg": -20, "hi_deg": 20})
        gf = FakeGF(P)
        self.assertEqual(Y.main(ARGS, gf=gf), Y.EXIT_NO_MOTION)
        self.assertEqual(gf.finished, [], "没动就不能写官方流程状态（官方要继续认手里这块）")
        self.assertTrue(gf.out[0]["no_motion"])
        self.assertEqual(P.calls, [])

    def test_hover_and_dry_not_recorded(self):
        for extra in (["--hover-only"], ["--dry"]):
            gf = FakeGF(FakeP(Q0))
            self.assertEqual(Y.main(ARGS + extra, gf=gf), 0)
            self.assertEqual(gf.finished, [], extra)
            self.assertTrue(gf.out[0]["ok"])

    def test_missing_offset_recorded_as_failure(self):
        gf = FakeGF(FakeP(Q0), offset_ok=False)
        Y.main(ARGS, gf=gf)
        self.assertEqual(gf.finished[0][:2], ("place_block", False))

    def test_bad_arguments(self):
        gf = FakeGF(FakeP(Q0))
        self.assertEqual(Y.main(["place_block", "{}", "0.5", "--yaw", "30"], gf=gf), Y.EXIT_USAGE)
        self.assertEqual(Y.main(ARGS[:3], gf=gf), Y.EXIT_USAGE)          # 没给 --yaw
        self.assertEqual(Y.main(ARGS[:4] + ["nan"], gf=gf), Y.EXIT_USAGE)


class YawFlowClassify(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="yawflow_"))
        self.f = runtime.YawFlow(["x"], self.tmp / ".grab_state.json", self.tmp / "calls")

    def classify(self, rc, msgs, changed=False):
        return self.f._classify("place_block", True, True, rc, False, changed, {}, msgs, 1.0, 60.0,
                                self.tmp / "e.err", args=(), broken=0, started_at=0.0)

    def test_exit_8_with_no_motion_line_is_refused(self):
        st, reason, _ = self.classify(8, [{"ok": False, "no_motion": True, "reason": "转不过去"}])
        self.assertEqual(st, "refused")
        self.assertIn("一步没动", reason)

    def test_exit_8_without_no_motion_line_is_unknown(self):
        self.assertEqual(self.classify(8, [{"ok": False}])[0], "unknown")

    def test_exit_8_but_state_changed_is_unknown(self):
        self.assertEqual(self.classify(8, [{"ok": False, "no_motion": True}], changed=True)[0], "unknown")


# ---------------- 模拟全流程 ----------------

ROT30 = [("green-1", 0, 0, 1, 30, [])]
ROT_STACK = [("white-1", -1, 0, 1, 0, []), ("red-1", -1, 0, 2, 20, ["white-1"])]


class YawSim(FastSimCase):
    def set_world(self, **kv):
        w = Path(self.build()["sim"]["world"])
        d = json.loads(w.read_text(encoding="utf-8"))
        d.update(kv)
        w.write_text(json.dumps(d), encoding="utf-8")

    def test_rotated_block_is_built_and_verified(self):
        self.start(ROT30)
        self.assertTrue(self.build()["yaw_place"])
        r = self.run_fn(flow.cmd_auto)
        self.assertEqual(r["status"], "done", r["message"])
        self.assertTrue(r["ok"] if "ok" in r else True)
        self.assert_all_verified()
        t = self.build()["targets"]["green-1"]
        self.assertAlmostEqual(abs(t["placed"]["yaw"]["rotate_deg"]), 30.0, places=3)
        place_calls = [e for e in self.events() if e["kind"] == "official" and e.get("phase") == "place_block"]
        self.assertTrue(all("--yaw" in e["args"] for e in place_calls), place_calls)

    def test_rotated_stack_with_hover_confirmation(self):
        self.start(ROT_STACK)
        ap = ScriptedApprover([True, True])
        r = self.run_fn(flow.cmd_auto, approver=ap)
        self.assertEqual(r["status"], "done", r["message"])
        self.assert_all_verified()
        # white-1 不转（悬停确认那块），red-1 要转 20°
        ev = {e["target"]: e for e in self.events() if e["kind"] == "place_start"}
        self.assertIsNone(ev["white-1"]["yaw"])
        self.assertIsNotNone(ev["red-1"]["yaw"])

    def test_mode_0_refuses_rotated_layout_without_up(self):
        self.start(ROT30)
        r = self.run_fn(flow.cmd_auto, fast={"yaw.mode": 0})
        self.assertEqual(r["status"], "refused")
        self.assertEqual(r["code"], "ROTATION_NOT_SUPPORTED")
        self.assertFalse([e for e in self.events() if e["kind"] == "official"], "不能起栈")

    def test_mode_2_corrects_unrotated_block_from_skewed_supply(self):
        self.start([("green-1", 0, 0, 1, 0, [])],
                   {"supply": [{"color": "green", "xy_m": [0.06, -0.59], "yaw_deg": 15}]})
        r = self.run_fn(flow.cmd_auto, fast={"yaw.mode": 2})
        self.assertEqual(r["status"], "done", r["message"])
        self.assert_all_verified()
        self.assertAlmostEqual(abs(self.build()["targets"]["green-1"]["placed"]["yaw"]["rotate_deg"]), 15.0, places=3)

    def test_mode_1_leaves_skewed_unrotated_block_alone(self):
        self.start([("green-1", 0, 0, 1, 0, [])],
                   {"supply": [{"color": "green", "xy_m": [0.06, -0.59], "yaw_deg": 15}]})
        r = self.run_fn(flow.cmd_auto)
        self.assertNotIn("yaw", self.build()["targets"]["green-1"].get("placed") or {})
        self.assertEqual(self.statuses()["green-1"], "verify_failed", r["message"])   # 角度差 15° 复检不过

    def test_unreachable_keeps_block_in_hand_and_stops(self):
        self.start(ROT30)
        self.set_world(yaw_reach_deg=10)
        r = self.run_fn(flow.cmd_auto)
        self.assertEqual(r["status"], "refused", r["message"])
        self.assertEqual(r["code"], "YAW_UNREACHABLE")
        self.assertIn("down", r["next"])
        b = self.build()
        self.assertIsNone(b["blocked"])
        self.assertIsNone(b["action"])
        self.assertEqual(b["holding"]["target"], "green-1")
        self.assertIsNone(b["fast"]["grant"], "停下就收回放行")
        st = json.loads(Path(b["official"]["state"]).read_text(encoding="utf-8"))
        self.assertEqual(st["flow"]["step"], "grasp", "没动就不能改官方流程状态")
        self.assertIn("place_block", st["flow"]["next_allowed"])
        self.assertTrue([e for e in self.events() if e["kind"] == "yaw_unreachable"])
        # 处理：down（B 确认），积木放回取料区，回到 pending
        from harness import actions as A
        r2 = self.run_fn(A.cmd_down, approver=ScriptedApprover([True]))
        self.assertEqual(r2["status"], "done", r2["message"])
        self.assertEqual(self.statuses()["green-1"], "pending")


class HarnessStillRefusesRotation(unittest.TestCase):
    def test_harness_build_has_no_yaw_place(self):
        from harness.ledger import Build
        d = {"format": "team-build/1", "yaw_place": False}
        self.assertFalse(Build.__dict__["allow_rotate"].fget(SimpleNamespace(d=d)))
        self.assertTrue(Build.__dict__["allow_rotate"].fget(SimpleNamespace(d={"yaw_place": True})))


if __name__ == "__main__":
    unittest.main()
