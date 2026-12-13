"""放置可达表（harness/reach.py）：用假的运动学测判断逻辑，不需要 pinocchio 和官方代码。"""
from __future__ import annotations

import contextlib
import io
import json
import math
import types
import unittest

from harness import cli, reach
from harness.board import BoardFrame


class FakeKin:
    """假运动学：每条臂一个"可达球"，再加一个高度上限和可选的禁区。

    q 就是 [x, y, z, 0, 0, 0, 0]，所以 tip(q) 直接取前三个数。
    ik 够得到时残差 1 mm，够不到时残差 = 50 mm + 超出的距离。
    """

    def __init__(self, z_max=0.70, radius=0.62, forbid=None, side=False):
        self.z_max = z_max
        self.radius = radius
        self.forbid = forbid or (lambda arm, p: False)
        self.side = side
        self.safe_travel_z = 0.68
        self.clear_dy = 0.10
        self.calls = []

    @staticmethod
    def shoulder(arm):
        return (0.20 if arm == "left" else -0.20, -0.10, 0.95)

    def _excess(self, arm, p):
        sx, sy, sz = self.shoulder(arm)
        d = math.dist((sx, sy, sz), p)
        ex = max(0.0, d - self.radius) + max(0.0, p[2] - self.z_max)
        if self.forbid(arm, p):
            ex = max(ex, 0.01)
        return ex

    def ik(self, arm, p, R, seed, iters):
        self.calls.append(("ik", arm, tuple(round(v, 4) for v in p)))
        ex = self._excess(arm, p)
        ep = 0.001 if ex == 0 else 0.05 + ex
        return [float(p[0]), float(p[1]), float(p[2]), 0, 0, 0, 0], ep, 0.0

    def tip(self, arm, q):
        return [float(q[0]), float(q[1]), float(q[2])]

    def saturated(self, arm, q):
        return []

    def demo_q(self, arm):
        return [0.15 if arm == "left" else -0.15, -0.30, 0.65, 0, 0, 0, 0]

    def legacy_demo_q(self, arm):
        return None

    def vertical_R(self):
        return "R_vertical"

    def grasp_bite(self, target):
        return 0.0117

    def pick_arm_for_demo(self, target):
        return {"arm": "left" if target["center_world"][0] >= 0 else "right"}

    def choose_arm_strategy(self, target):
        x, y, _ = target["center_world"]
        arm = "left" if x >= 0 else "right"
        if self._excess(arm, (x, y, target["z_top"] + 0.1)) > 0:
            return {"best": None, "options": [{"arm": arm, "strategy": "top", "ok": False, "why": "够不到"}]}
        return {"best": {"arm": arm, "strategy": "side" if self.side else "top", "tilt_deg": 70 if self.side else 0},
                "options": []}

    def top_plan(self, target, arm):
        zt = target["z_top"]
        return {"ok": True, "pre_R": "R_top", "tilt_deg": 0,
                "pre_pose": [target["center_world"][0], target["center_world"][1], zt + 0.10],
                "grasp_tip_z": zt - self.grasp_bite(target)}

    def side_solutions(self, target, arm):
        x, y, _ = target["center_world"]
        gz = target["z_top"] - self.grasp_bite(target)
        return [{"R": "R_side", "q_grasp": [x, y, gz, 0, 0, 0, 0], "grasp": [x, y, gz], "tilt_deg": 70}]


SURF, EDGE = 0.456, 0.040


def frame():
    # 底板中心在机器人正前方 0.42 m；板 +X 指向世界 -x（右臂一侧），板 +Y 指向世界 -y（离机器人更远）
    return BoardFrame(origin=(0.0, -0.42), ex=(-1.0, 0.0), ey=(0.0, -1.0), edge_m=EDGE, surface_z=SURF)


class PlaceCheckTest(unittest.TestCase):
    def test_reachable_uses_highest_transit(self):
        k = FakeKin()
        r = reach.place_check(k, "left", "R", k.demo_q("left"), [0.1, -0.35, 0.6], 0.05, -0.40, SURF, 0.028)
        self.assertTrue(r["ok"], r)
        self.assertAlmostEqual(r["z_move"], SURF + 0.028 + 0.05, places=3)
        self.assertEqual([s["label"] for s in r["steps"]], ["set_transit_z", "move_above", "lower"])
        self.assertEqual(r["lift_z"], 0.68)
        self.assertTrue(r["clear"].startswith("+y") or r["clear"].startswith("demo"))

    def test_transit_steps_down_when_high_is_out_of_reach(self):
        k = FakeKin(z_max=SURF + 0.028 + 0.025)       # 只够得到 +2.5 cm
        r = reach.place_check(k, "left", "R", k.demo_q("left"), [0.05, -0.40, 0.5], 0.05, -0.40, SURF, 0.028)
        self.assertEqual(r["z_move"], round(SURF + 0.028 + 0.02, 3))

    def test_move_above_fails_when_no_transit_height(self):
        k = FakeKin(z_max=SURF + 0.028 + 0.005)       # 连 +1 cm 都够不到
        r = reach.place_check(k, "left", "R", k.demo_q("left"), [0.05, -0.40, 0.5], 0.05, -0.40, SURF, 0.028)
        self.assertFalse(r["ok"])
        self.assertEqual(r["fail"], "move_above")

    def test_far_side_target_fails(self):
        k = FakeKin(radius=0.45)
        r = reach.place_check(k, "left", "R", k.demo_q("left"), [0.1, -0.35, 0.6], -0.35, -0.55, SURF, 0.028)
        self.assertFalse(r["ok"])
        self.assertEqual(r["fail"], "move_above")

    def test_transit_fails_at_pick_point(self):
        # 抓取点上方不让走（比如抓取点在另一侧），放置点本身够得到
        k = FakeKin(forbid=lambda arm, p: p[0] > 0.30)
        r = reach.place_check(k, "left", "R", k.demo_q("left"), [0.35, -0.35, 0.6], 0.05, -0.40, SURF, 0.028)
        self.assertEqual(r["fail"], "set_transit_z")

    def test_lift_falls_back_and_fails(self):
        k = FakeKin(z_max=0.60)
        r = reach.place_check(k, "left", "R", k.demo_q("left"), [0.05, -0.40, 0.55], 0.05, -0.40, SURF, 0.028)
        self.assertTrue(r["ok"], r)
        self.assertLessEqual(r["lift_z"], 0.60)
        # 抬高的下限是 max(当前 + 3 cm, 0.55)；上限 0.52 时一个都不行
        k2 = FakeKin(z_max=0.52)
        r2 = reach.place_check(k2, "left", "R", k2.demo_q("left"), [0.05, -0.40, 0.50], 0.05, -0.40, SURF, 0.028)
        self.assertEqual(r2["fail"], "lift")

    def test_clear_fails_when_all_directions_blocked(self):
        def forbid(arm, p):          # 只禁止在抬高高度上离开目标 xy
            return p[2] > 0.6 and math.hypot(p[0] - 0.05, p[1] + 0.40) > 1e-6
        k = FakeKin(forbid=forbid)
        r = reach.place_check(k, "left", "R", k.demo_q("left"), [0.05, -0.40, 0.55], 0.05, -0.40, SURF, 0.028)
        self.assertEqual(r["fail"], "clear")


class GraspPoseTest(unittest.TestCase):
    def test_top_grasp(self):
        k = FakeKin()
        g = reach.grasp_pose(k, 0.20, -0.40, SURF, EDGE)
        self.assertTrue(g["ok"], g)
        self.assertEqual((g["arm"], g["strategy"], g["demo_arm"]), ("left", "top", "left"))
        self.assertAlmostEqual(g["offset_m"], round(EDGE - 0.0117, 4))
        self.assertAlmostEqual(g["tip_lift"][2], SURF + EDGE - 0.0117 + 0.09, places=4)

    def test_side_grasp_uses_side_solution(self):
        k = FakeKin(side=True)
        g = reach.grasp_pose(k, -0.20, -0.40, SURF, EDGE)
        self.assertTrue(g["ok"], g)
        self.assertEqual((g["arm"], g["strategy"], g["tilt_deg"]), ("right", "side", 70))
        self.assertEqual(g["R"], "R_side")

    def test_unreachable_supply(self):
        k = FakeKin(radius=0.40)
        g = reach.grasp_pose(k, 0.60, -0.70, SURF, EDGE)
        self.assertFalse(g["ok"])
        self.assertIn("抓不了", g["reason"])


class ComputeTest(unittest.TestCase):
    def test_board_table_and_text(self):
        # 半径 0.58：左取料点抓取点离左肩约 0.567 m（够得到），板 (+3.5,-3.5) 放置点离左肩约 0.60 m（够不到）
        k = FakeKin(radius=0.58)
        f = frame()
        targets = reach.make_targets_board(f, 2, 4.0)
        self.assertEqual(len(targets), 128)
        self.assertEqual(targets[0]["board"], [-3.5, -3.5])
        # 板 (-3.5,-3.5) → 世界 x = +0.14（左臂一侧），y = -0.42 + 0.14 = -0.28
        self.assertAlmostEqual(targets[0]["world"][0], 0.14)
        self.assertAlmostEqual(targets[0]["world"][1], -0.28)
        sup = []
        for i, (bx, by) in enumerate([(-6, 0), (6, 0)], 1):
            wx, wy, _ = f.to_world(bx, by)
            sup.append({"name": f"S{i}", "board": [bx, by], "world": [wx, wy]})
        res = reach.compute(k, targets, sup, surface_z=SURF, edge_m=EDGE)
        self.assertEqual(len(res["rows"]), 4)              # 2 个取料点 + 2 条参照
        for r in res["rows"]:
            self.assertTrue(r["ok"], r)
            self.assertEqual(len(r["cells"]), 128)
        left = res["rows"][0]
        self.assertEqual(left["arm"], "left")
        # 左臂从左边取料：板 +X 方向（世界 -x，右臂一侧）远端应当放不到
        self.assertTrue(left["cells"][0]["ok"])
        self.assertFalse(left["cells"][7]["ok"])
        self.assertIsNotNone(res["summary"]["n_unreachable"])
        arms = res["summary"]["arms_from"]
        self.assertEqual(arms[0], ["left"])               # 板 (-3.5,-3.5)：只有左臂
        self.assertEqual(arms[3], ["left", "right"])      # 板 (-0.5,-3.5)：两边都行
        self.assertEqual(arms[7], ["right"])              # 板 (+3.5,-3.5)：只有右臂
        self.assertEqual(arms[63], [])                    # 板 (+3.5,+3.5) 第 1 层：都不行
        json.dumps(res)                                   # 结果能写成 JSON（没有 numpy 和姿态矩阵）
        text = reach.render_text(res)
        self.assertIn("第 1 层", text)
        self.assertIn("按臂汇总", text)
        self.assertIn("     -3.5    l    b    b    b    b    b    b    r", text)
        self.assertIn("官方会用 左臂顶抓", text)
        self.assertIn("参照 左臂竖直顶抓", text)

    def test_world_grid(self):
        t = reach.make_targets_grid(-0.1, 0.1, -0.5, -0.3, 0.1, surface_z=SURF, edge_m=EDGE, layers=1)
        self.assertEqual(len(t), 9)
        res = reach.compute(FakeKin(), t, [], surface_z=SURF, edge_m=EDGE)
        self.assertIsNone(res["summary"]["n_unreachable"])
        self.assertIn("y\\x(cm)", reach.render_text(res))
        with self.assertRaises(reach.ReachError):
            reach.make_targets_grid(0.1, -0.1, -0.5, -0.3, 0.1, surface_z=SURF, edge_m=EDGE, layers=1)


class SafetyTest(unittest.TestCase):
    def test_block_commands(self):
        mod = types.SimpleNamespace(call=lambda *a: "sent", state=lambda: {"left": []}, other=lambda: 1)
        done = reach.block_commands(mod)
        self.assertEqual(sorted(done), ["call", "state"])
        with self.assertRaises(reach.OfflineOnly):
            mod.call({"cmd": "goto"})
        with self.assertRaises(reach.OfflineOnly):
            mod.state()
        self.assertEqual(mod.other(), 1)


class CliInputTest(unittest.TestCase):
    def run_cli(self, *argv):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = cli.main(["reach", *argv])
        return code, json.loads(buf.getvalue())

    def test_needs_board_or_grid(self):
        code, out = self.run_cli("--edge-mm", "40", "--surface-z", "0.456")
        self.assertEqual(code, 2)
        self.assertIn("--board", out["error"])

    def test_grid_needs_surface(self):
        code, out = self.run_cli("--world-grid=-0.1,0.1,-0.5,-0.3,0.05", "--edge-mm", "40")
        self.assertEqual(code, 2)
        self.assertIn("surface", out["error"])

    def test_supply_board_coords_need_board(self):
        code, out = self.run_cli("--world-grid=-0.1,0.1,-0.5,-0.3,0.05", "--edge-mm", "40", "--surface-z", "0.456",
                                 "--supply=-6,0")
        self.assertEqual(code, 2)
        self.assertIn("--supply-world", out["error"])

    def run_with_fake_kin(self, *argv):
        import tempfile
        from pathlib import Path
        from unittest import mock
        from harness import board as board_mod

        def fake_official(skill, urdf):
            k = FakeKin(radius=0.58)
            k.stubbed_cv2, k.blocked, k.avoid_note = False, ["call", "state"], "测试"
            return k

        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "skill" / "lite_grasp_agent").mkdir(parents=True)
            urdf = Path(d) / "lite_000_asm.urdf"
            urdf.write_text("<robot/>", encoding="utf-8")
            board_mod.save_frame(frame(), Path(d) / "board.json")
            argv = [a.replace("{d}", d) for a in argv]
            with mock.patch.object(reach, "OfficialKinematics", fake_official):
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(io.StringIO()):
                    code = cli.main(["reach", "--skill", f"{d}/skill", "--urdf", str(urdf), *argv])
            return code, buf.getvalue(), d

    def test_board_mode_end_to_end(self):
        code, out, _ = self.run_with_fake_kin("--board", "{d}/board.json", "--layers", "1")
        self.assertEqual(code, 0)
        res = json.loads(out)
        self.assertTrue(res["ok"])
        self.assertEqual(len(res["rows"]), 8)              # 默认 6 个取料点 + 2 条参照
        self.assertEqual(res["rows"][0]["board"], [-6.0, -2.5])
        self.assertEqual(res["blocked_calls"], ["call", "state"])

    def test_grid_mode_text_and_out(self):
        code, out, d = self.run_with_fake_kin("--world-grid=-0.1,0.1,-0.5,-0.3,0.1", "--edge-mm", "40",
                                              "--surface-z", "0.456", "--supply-world=0.25,-0.42",
                                              "--no-canonical", "--text")
        self.assertEqual(code, 0)
        self.assertIn("第 1 层", out)
        self.assertNotIn("参照 左臂", out)

    def test_missing_skill(self):
        code, out = self.run_cli("--world-grid=-0.1,0.1,-0.5,-0.3,0.05", "--edge-mm", "40", "--surface-z", "0.456",
                                 "--skill", "/nonexistent/lite-grasp")
        self.assertEqual(code, 2)
        self.assertIn("lite_grasp_agent", out["error"])


if __name__ == "__main__":
    unittest.main()
