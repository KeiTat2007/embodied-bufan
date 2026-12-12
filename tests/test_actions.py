"""搭建流程（start / pick / place / verify / retreat / resolve / auto）在模拟器上的行为和规则。"""
from __future__ import annotations

import json
import unittest

from harness import actions, runner, store
from harness.approval import ScriptedApprover
from harness.ledger import Session

from _sim import SIMPLE, SimCase


def statuses(case: SimCase):
    return {k: v["status"] for k, v in case.build()["targets"].items()}


class AutoBuildTest(SimCase):
    def test_auto_builds_everything(self):
        self.start()
        r = self.run_cmd(actions.cmd_auto)
        self.assertEqual(r["status"], "done", r["message"])
        self.assertEqual(set(statuses(self).values()), {"verified"})
        w = self.world()
        red = next(b for b in w["blocks"] if b["color"] == "red")
        self.assertAlmostEqual(red["z"], 0.53 + 0.04, places=4)        # 叠在白块上

    def test_bridge_lands_on_both_supports(self):
        blocks = [("green-1", 0, 0, 1, 0, []), ("black-1", 1.5, 0, 1, 0, []),
                  ("red-1", 0.75, 0, 2, 0, ["green-1", "black-1"])]
        self.start(blocks)
        r = self.run_cmd(actions.cmd_auto)
        self.assertEqual(r["status"], "done", r["message"])

    def test_rotated_target_is_never_picked(self):
        blocks = [("white-1", -1, 0, 1, 0, []), ("green-1", 1, 0, 1, 30, [])]
        self.start(blocks)
        r = self.run_cmd(actions.cmd_auto)
        self.assertEqual(r["status"], "failed")
        st = statuses(self)
        self.assertEqual(st["white-1"], "verified")
        self.assertEqual(st["green-1"], "pending")
        refused = self.run_cmd(actions.cmd_pick, "green-1")
        self.assertEqual(refused["code"], "ROTATION_NOT_SUPPORTED")


class RuleTest(SimCase):
    def test_support_first_and_verify_first(self):
        self.start()
        self.run_cmd(actions.cmd_up)
        r = self.run_cmd(actions.cmd_pick, "red-1")
        self.assertEqual(r["status"], "refused")
        self.assertEqual(r["code"], "SUPPORT_NOT_VERIFIED")
        self.assertEqual(self.run_cmd(actions.cmd_pick, "white-1")["status"], "done")
        self.assertEqual(self.run_cmd(actions.cmd_pick, "green-1")["code"], "HOLDING")
        self.assertEqual(self.run_cmd(actions.cmd_place, "green-1")["code"], "HOLDING_OTHER")
        self.assertEqual(self.run_cmd(actions.cmd_place, "white-1")["status"], "done")
        self.assertEqual(self.run_cmd(actions.cmd_pick, "green-1")["code"], "VERIFY_FIRST")
        self.assertEqual(self.run_cmd(actions.cmd_verify, "white-1")["status"], "done")
        self.assertEqual(self.run_cmd(actions.cmd_pick, "red-1")["status"], "done")

    def test_unknown_target_id(self):
        self.start()
        self.assertEqual(self.run_cmd(actions.cmd_pick, "blue-1")["code"], "NO_SUCH_TARGET")

    def test_approval_denied_changes_nothing(self):
        self.start()
        self.run_cmd(actions.cmd_up)
        r = self.run_cmd(actions.cmd_pick, "white-1", approver=ScriptedApprover([False]))
        self.assertEqual(r["status"], "refused")
        b = self.build()
        self.assertIsNone(b["action"])
        self.assertEqual(b["targets"]["white-1"]["attempts"], 0)
        self.assertEqual(r["calls"], [])

    def test_lock_blocks_second_command(self):
        self.start()
        s = Session.open("first", root=self.root)
        try:
            with self.assertRaises(store.StoreError) as ctx:
                Session.open("second", root=self.root)
            self.assertIn("另一个 harness 命令正在运行", str(ctx.exception))
        finally:
            s.close()

    def test_start_refuses_when_unfinished(self):
        self.start()
        self.run_cmd(actions.cmd_up)
        self.run_cmd(actions.cmd_pick, "white-1")
        with self.assertRaises(runner.StartError):
            self.start()
        self.start(force=True)                       # 明确丢下才行


class PixelInputTest(SimCase):
    """真机那样：框和像素点由人或模型一步步给。"""

    def test_step_by_step_inputs(self):
        self.start()
        self.run_cmd(actions.cmd_up)
        r = self.run_cmd(actions.cmd_pick, "white-1", auto_pixels=False)
        self.assertEqual(r["status"], "need_input")
        self.assertEqual(r["need"]["kind"], "bbox")
        self.assertTrue(r["need"]["image"])
        wrong = self.run_cmd(actions.cmd_pick, "white-1", None, [640, 360], auto_pixels=False)
        self.assertEqual(wrong["status"], "refused")            # 现在要框，不要像素点
        w = self.world()
        white = next(b for b in w["blocks"] if b["color"] == "white")
        from harness import simflow
        bbox = [float(v) for v in simflow.block_bbox(w, white)]
        r = self.run_cmd(actions.cmd_pick, "white-1", bbox, None, auto_pixels=False)
        self.assertEqual((r["status"], r["need"]["kind"], r["stage"]), ("need_input", "uv", "need_uv_tri"))
        r = self.run_cmd(actions.cmd_pick, "white-1", None, [640, 360], auto_pixels=False)
        self.assertEqual((r["status"], r["stage"]), ("need_input", "need_uv_grasp"))
        r = self.run_cmd(actions.cmd_pick, "white-1", None, [641, 358], auto_pixels=False)
        self.assertEqual(r["status"], "done", r["message"])
        self.assertEqual(self.build()["holding"]["target"], "white-1")

    def test_tri_retry_then_give_up(self):
        self.start()
        self.run_cmd(actions.cmd_up)
        self.run_cmd(actions.cmd_pick, "white-1", auto_pixels=False)
        w = self.world()
        white = next(b for b in w["blocks"] if b["color"] == "white")
        from harness import simflow
        bbox = [float(v) for v in simflow.block_bbox(w, white)]
        self.run_cmd(actions.cmd_pick, "white-1", bbox, None, auto_pixels=False)
        far = [10, 10]                                   # 模拟器里离目标太远，tri 门限不过
        r1 = self.run_cmd(actions.cmd_pick, "white-1", None, far, auto_pixels=False)
        self.assertEqual(r1["status"], "need_input")
        r2 = self.run_cmd(actions.cmd_pick, "white-1", None, far, auto_pixels=False)
        self.assertEqual(r2["status"], "need_input")
        r3 = self.run_cmd(actions.cmd_pick, "white-1", None, far, auto_pixels=False)
        self.assertEqual(r3["status"], "failed")       # 重试 2 次后放弃并收手
        self.assertEqual([c["phase"] for c in r3["calls"]][-1], "retreat")
        b = self.build()
        self.assertIsNone(b["action"])
        self.assertEqual(b["targets"]["white-1"]["status"], "pending")

    def test_box_on_board_block_is_refused(self):
        self.start()
        self.run_cmd(actions.cmd_up)
        for cmd in (actions.cmd_pick, actions.cmd_place, actions.cmd_verify):
            self.assertEqual(self.run_cmd(cmd, "white-1")["status"], "done")
        self.run_cmd(actions.cmd_pick, "green-1", auto_pixels=False)
        w = self.world()
        placed_white = next(b for b in w["blocks"] if b["color"] == "white")
        from harness import simflow
        bbox = [float(v) for v in simflow.block_bbox(w, placed_white)]
        r = self.run_cmd(actions.cmd_pick, "green-1", bbox, None, auto_pixels=False)
        self.assertEqual(r["status"], "failed")
        self.assertIn("底板", r["message"])
        self.assertNotIn("plan", [c["phase"] for c in r["calls"]])     # 没往下走


class FaultTest(SimCase):
    def test_empty_grasp_retries_then_gives_up(self):
        self.start(scenario={"faults": [{"phase": "grasp", "nth": 1, "effect": "empty"},
                                        {"phase": "grasp", "nth": 2, "effect": "empty"}]})
        self.run_cmd(actions.cmd_up)
        r1 = self.run_cmd(actions.cmd_pick, "white-1")
        self.assertEqual(r1["status"], "failed")
        self.assertEqual(statuses(self)["white-1"], "pending")
        r2 = self.run_cmd(actions.cmd_pick, "white-1")
        self.assertEqual(r2["status"], "failed")
        self.assertEqual(statuses(self)["white-1"], "failed")
        self.assertEqual(self.run_cmd(actions.cmd_pick, "white-1")["code"], "BAD_STATUS")

    def test_crash_during_grasp_blocks_until_resolve(self):
        self.start(scenario={"faults": [{"phase": "grasp", "nth": 1, "effect": "crash"}]})
        self.run_cmd(actions.cmd_up)
        r = self.run_cmd(actions.cmd_pick, "white-1")
        self.assertEqual(r["status"], "unknown")
        self.assertEqual(r["next"], ["status", "resolve"])
        self.assertEqual(self.run_cmd(actions.cmd_pick, "white-1")["code"], "BLOCKED")
        self.assertEqual(self.run_cmd(actions.cmd_retreat)["code"], "BLOCKED")
        self.assertTrue(self.world()["held"])           # 模拟器真值：崩溃前已合爪
        res = self.run_cmd(actions.cmd_resolve)
        self.assertEqual(res["status"], "done")
        self.assertIn("作废", res["choice"])            # 官方没记下这次抓取，只能取下放回、作废
        b = self.build()
        self.assertIsNone(b["blocked"])
        self.assertIsNone(b["holding"])
        self.assertIsNone(self.world()["held"])
        r = self.run_cmd(actions.cmd_pick, "white-1")    # 官方流程停在 pre：先自动 retreat 再 detect
        self.assertEqual(r["status"], "done", r["message"])
        self.assertEqual(r["calls"][0]["phase"], "retreat")
        r = self.run_cmd(actions.cmd_auto)
        self.assertEqual(r["status"], "done", r["message"])

    def test_drop_on_place_blocks_and_resolve_marks_dropped(self):
        self.start(scenario={"faults": [{"phase": "place_block", "nth": 1, "effect": "drop"}],
                             "extra_supply": {"white": 1}})
        self.run_cmd(actions.cmd_up)
        self.run_cmd(actions.cmd_pick, "white-1")
        r = self.run_cmd(actions.cmd_place, "white-1")
        self.assertEqual(r["status"], "failed")
        self.assertTrue(self.build()["blocked"])
        res = self.run_cmd(actions.cmd_resolve)
        self.assertIn("作废", res["choice"])
        self.assertEqual(statuses(self)["white-1"], "pending")

    def test_reset_after_failures(self):
        self.start(scenario={"faults": [{"phase": "grasp", "nth": 1, "effect": "empty"},
                                        {"phase": "grasp", "nth": 2, "effect": "empty"}]})
        self.run_cmd(actions.cmd_up)
        self.run_cmd(actions.cmd_pick, "white-1")
        self.run_cmd(actions.cmd_pick, "white-1")
        self.assertEqual(statuses(self)["white-1"], "failed")
        ctx = runner.open_ctx("t", root=self.root)
        try:
            self.assertEqual(actions.suggest_next(ctx), ["pick green-1"])     # 能搭的先搭
        finally:
            ctx.session.close()
        r = self.run_cmd(actions.cmd_reset, "white-1", approver=ScriptedApprover([False]))
        self.assertEqual(r["status"], "refused")
        r = self.run_cmd(actions.cmd_reset, "white-1", approver=ScriptedApprover([True]))
        self.assertEqual(r["status"], "done")
        b = self.build()["targets"]["white-1"]
        self.assertEqual((b["status"], b["attempts"]), ("pending", 0))
        self.assertEqual(self.run_cmd(actions.cmd_auto)["status"], "done")

    def test_reset_refused_with_block_on_top(self):
        self.start(scenario={"place_noise_mm": 0.0, "place_yaw_noise_deg": 0.0})
        self.run_cmd(actions.cmd_up)
        for tid in ("white-1", "red-1"):
            for cmd in (actions.cmd_pick, actions.cmd_place, actions.cmd_verify):
                self.run_cmd(cmd, tid)
        ctx = runner.open_ctx("t", root=self.root)
        try:                                            # 假装白块复检 FAIL（红块已经压在上面）
            ctx.build.targets["white-1"]["status"] = "verify_failed"
            ctx.save()
        finally:
            ctx.session.close()
        r = self.run_cmd(actions.cmd_reset, "white-1", approver=ScriptedApprover([True]))
        self.assertEqual(r["code"], "BLOCKS_ABOVE")

    def test_verify_fail_blocks_dependents(self):
        self.start(scenario={"place_noise_mm": 40.0})
        self.run_cmd(actions.cmd_up)
        self.run_cmd(actions.cmd_pick, "white-1")
        self.run_cmd(actions.cmd_place, "white-1")
        r = self.run_cmd(actions.cmd_verify, "white-1")
        self.assertEqual(r["status"], "failed")
        self.assertIn("red-1", r["message"])
        self.assertEqual(self.run_cmd(actions.cmd_pick, "red-1")["code"], "SUPPORT_NOT_VERIFIED")

    def test_hover_denied_keeps_block_in_hand(self):
        self.start()
        self.run_cmd(actions.cmd_up)
        self.run_cmd(actions.cmd_pick, "white-1")
        r = self.run_cmd(actions.cmd_place, "white-1", approver=ScriptedApprover([True, False]))
        self.assertEqual(r["status"], "refused")
        b = self.build()
        self.assertEqual(b["holding"]["target"], "white-1")
        self.assertIsNone(b["action"])
        self.assertEqual([c["phase"] for c in r["calls"]], ["place_block"])     # 不收手
        self.assertEqual(r["next"], ["place white-1", "down"])
        r = self.run_cmd(actions.cmd_place, "white-1")                         # 再放一次就能放
        self.assertEqual(r["status"], "done", r["message"])

    def test_down_with_block_needs_approval(self):
        self.start()
        self.run_cmd(actions.cmd_up)
        self.run_cmd(actions.cmd_pick, "white-1")
        r = self.run_cmd(actions.cmd_down, approver=ScriptedApprover([False]))
        self.assertEqual(r["status"], "refused")
        r = self.run_cmd(actions.cmd_down, approver=ScriptedApprover([True]))
        self.assertEqual(r["status"], "done")
        self.assertEqual(statuses(self)["white-1"], "pending")


class ObserveTest(SimCase):
    def test_observe_counts_and_shortage(self):
        self.start(scenario={"supply": [{"color": "white", "xy_m": [-0.1, -0.10]},
                                        {"color": "green", "xy_m": [0.1, -0.10]}]})
        r = self.run_cmd(actions.cmd_observe, None)
        self.assertEqual(r["status"], "failed")
        self.assertEqual(r["shortages"], {"red": {"need": 1, "have": 0}})
        self.run_cmd(actions.cmd_up)
        self.assertEqual(self.run_cmd(actions.cmd_pick, "white-1")["status"], "done")
        self.run_cmd(actions.cmd_place, "white-1")
        self.run_cmd(actions.cmd_verify, "white-1")
        self.assertEqual(self.run_cmd(actions.cmd_pick, "red-1")["code"], "NO_SUPPLY")

    def test_observe_excludes_board_blocks(self):
        self.start()
        self.run_cmd(actions.cmd_up)
        for cmd in (actions.cmd_pick, actions.cmd_place, actions.cmd_verify):
            self.run_cmd(cmd, "white-1")
        r = self.run_cmd(actions.cmd_observe, None)
        self.assertEqual(r["supply"]["white"], 0)
        self.assertTrue(any("底板" in e["why"] for e in r["excluded"]))


class StatusTest(SimCase):
    def test_status_view_and_next(self):
        self.start()
        ctx = runner.open_ctx("status", root=self.root)
        try:
            v = actions.status_view(ctx)
            self.assertEqual(v["counts"], {"pending": 3})
            self.assertEqual(actions.suggest_next(ctx), ["pick white-1", "pick green-1"])
            self.assertEqual([w["id"] for w in v["waiting"]], ["red-1"])
        finally:
            ctx.session.close()


if __name__ == "__main__":
    unittest.main()
