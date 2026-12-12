"""取料区（harness/supply.py）、放行（harness/approval.py）、找官方目录（harness/official.py）。"""
from __future__ import annotations

import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from harness.approval import HumanApprover
from harness.board import BoardFrame
from harness.official import OfficialFlow
from harness.supply import (ObservationError, board_distance_m, choose, count_by_color, parse_observation,
                            shortages, supply_candidates)

FRAME = BoardFrame((0.0, -0.35), (1.0, 0.0), (0.0, -1.0), 0.04, 0.53)


def obs(*blocks):
    return parse_observation({"format": "team-observation/1", "source": "test", "blocks": list(blocks)})


class SupplyTest(unittest.TestCase):
    def test_board_distance(self):
        self.assertAlmostEqual(board_distance_m(FRAME, 0.0, -0.35), -0.1)          # 中心：在底板内 2.5 格
        self.assertAlmostEqual(board_distance_m(FRAME, 0.0, -0.35 - 0.15), 0.05)   # +Y 边外 5 cm
        self.assertAlmostEqual(board_distance_m(FRAME, 0.13, -0.22), 0.03 * 2 ** 0.5)   # 角外

    def test_candidates_exclude_board_and_used(self):
        o = obs({"color": "red", "center_world": [0.0, -0.35, 0.55]},          # 底板中心
                {"color": "red", "center_world": [0.0, -0.55, 0.55]},          # 取料区
                {"color": "red", "center_world": [0.1, -0.55, 0.55]},          # 取料区，但抓走过
                {"color": "green", "center_world": [-0.1, -0.55, 0.55]})
        cands, dropped = supply_candidates(o, FRAME, 0.06, used=[{"head_xy": [0.101, -0.551]}])
        self.assertEqual(count_by_color(cands)["red"], 1)
        self.assertEqual(len(dropped), 2)
        self.assertEqual(shortages({"red": 2, "green": 1}, count_by_color(cands)),
                         {"red": {"need": 2, "have": 1}})

    def test_used_by_identity(self):
        o = obs({"color": "red", "center_world": [0.0, -0.55, 0.55]},
                {"color": "red", "center_world": [0.06, -0.55, 0.55]})
        cands, dropped = supply_candidates(o, FRAME, 0.06, used=[{"obs": "a.json", "index": 1}], obs_path="a.json")
        self.assertEqual([c.seen.index for c in cands], [0])
        cands, _ = supply_candidates(o, FRAME, 0.06, used=[{"obs": "a.json", "index": 1}], obs_path="b.json")
        self.assertEqual(len(cands), 2)                       # 别的观测里的第 1 个不是同一块

    def test_choose_nearest_to_target(self):
        o = obs({"color": "red", "center_world": [0.2, -0.55, 0.55], "confidence": 0.99},
                {"color": "red", "center_world": [-0.05, -0.55, 0.55], "confidence": 0.5})
        cands, _ = supply_candidates(o, FRAME, 0.06)
        c = choose(cands, "red", (-0.04, -0.35))
        self.assertEqual(c.seen.index, 1)
        self.assertIsNone(choose(cands, "white"))

    def test_bad_observation(self):
        with self.assertRaises(ObservationError):
            obs({"color": "blue"})
        with self.assertRaises(ObservationError):
            obs({"color": "red", "bbox_px": [10, 10, 5, 20]})


class ApprovalTest(unittest.TestCase):
    def test_no_gui_means_no(self):
        env = {k: v for k, v in os.environ.items() if k not in ("DISPLAY", "WAYLAND_DISPLAY", "HARNESS_APPROVAL")}
        with mock.patch.dict(os.environ, env, clear=True):
            d = HumanApprover(10).ask("t", "x")
            self.assertFalse(d.granted)
            self.assertEqual(d.by, "none")
            self.assertFalse(HumanApprover(10).choose("t", "x", ["a", "b"]).granted)


class FindLiveTest(unittest.TestCase):
    def test_live_paths(self):
        tmp = Path(tempfile.mkdtemp())
        try:
            ws = tmp / "lite_ws"
            skill = ws / ".dsh" / "skills" / "lite-grasp"
            (skill / "scripts").mkdir(parents=True)
            (skill / "scripts" / "run_grab_flow.sh").write_text("#!/bin/bash\n", encoding="utf-8")
            (ws / "src").mkdir()
            (ws / "install").mkdir()
            env = {k: v for k, v in os.environ.items() if k not in ("LITE_WS", "LITE_FLOW_STATE")}
            with mock.patch.dict(os.environ, env, clear=True):
                f = OfficialFlow.live(tmp / "calls", skill)
            self.assertEqual(f.state_path, ws / ".grab_state.json")
            self.assertEqual(f.argv_prefix[-1], str(skill / "scripts" / "run_grab_flow.sh"))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
