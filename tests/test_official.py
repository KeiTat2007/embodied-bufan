"""官方流程包装（harness/official.py）：用模拟器和小脚本检查结果判断。"""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

from harness import simflow
from harness.official import OfficialFlow, is_recording, parse_stdout
from harness.runner import REPO_ROOT


def sim_flow(tmp: Path, faults=()) -> OfficialFlow:
    blocks = [{"key": "s1", "color": "red", "x": 0.0, "y": -0.15, "z": 0.53, "yaw": 0.0}]
    w = simflow.make_world(0.04, 0.53, blocks, camera_center_xy=(0.0, -0.35), faults=list(faults))
    wpath = tmp / "sim_world.json"
    simflow.save_world(wpath, w)
    env = dict(os.environ)
    env["PYTHONPATH"] = str(REPO_ROOT)
    env["PYTHONIOENCODING"] = "utf-8"
    return OfficialFlow([sys.executable, "-m", "harness.simflow", "--world", str(wpath)],
                        tmp / ".grab_state.json", tmp / "calls", env=env, label="sim")


def red_bbox(tmp: Path) -> str:
    w = json.loads((tmp / "sim_world.json").read_text(encoding="utf-8"))
    return json.dumps(simflow.block_bbox(w, w["blocks"][0]))


class OfficialTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="harness_off_"))

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_recording_rules(self):
        self.assertFalse(is_recording("detect", ["t"]))
        self.assertTrue(is_recording("detect", ["t", "[1,2,3,4]"]))
        self.assertFalse(is_recording("place_block", ["{}", "0.5", "--hover-only"]))
        self.assertTrue(is_recording("place_block", ["{}", "0.5", "--gap", "0.004"]))

    def test_happy_chain_reads_state(self):
        f = sim_flow(self.tmp)
        up = f.run("up", [], 30)
        self.assertEqual(up.status, "ok")
        self.assertIn("detect", up.next_allowed)
        frame = f.run("detect", ["t1"], 30)
        self.assertEqual(frame.status, "ok")          # 不记录的调用
        self.assertIsNone(frame.record)
        self.assertTrue(frame.images())
        det = f.run("detect", ["t1", red_bbox(self.tmp)], 30)
        self.assertEqual(det.status, "ok")
        self.assertEqual(det.record["n_clusters"], 1)
        self.assertEqual(det.state["target"]["key"], "s1")
        self.assertTrue(Path(det.stdout_path).is_file())

    def test_gate_refused_is_refused(self):
        f = sim_flow(self.tmp)
        out = f.run("pre", [], 30)
        self.assertEqual(out.status, "refused")
        self.assertEqual(out.exit_code, 7)
        self.assertIn("闸门", out.reason)

    def test_failed_step_is_failed(self):
        f = sim_flow(self.tmp)
        f.run("up", [], 30)
        out = f.run("detect", ["t", "[0,0,5,5]"], 30)          # 框里没东西
        self.assertEqual(out.status, "failed")
        self.assertEqual(out.next_allowed, ["detect", "retreat", "down"])

    def test_crash_non_motion_is_failed_motion_is_unknown(self):
        f = sim_flow(self.tmp, faults=[{"phase": "plan", "nth": 1, "effect": "crash"}])
        f.run("up", [], 30)
        f.run("detect", ["t", red_bbox(self.tmp)], 30)
        self.assertEqual(f.run("plan", [], 30).status, "failed")
        other = self.tmp / "b"
        other.mkdir()
        f2 = sim_flow(other, faults=[{"phase": "retreat", "nth": 1, "effect": "crash"}])
        out = f2.run("retreat", [], 30)
        self.assertEqual(out.status, "unknown")
        self.assertEqual(out.exit_code, 1)

    def test_timeout_is_unknown_and_process_left_running(self):
        f = sim_flow(self.tmp, faults=[{"phase": "up", "nth": 1, "effect": "hang", "hang_s": 3}])
        out = f.run("up", [], 0.5)
        try:
            self.assertEqual(out.status, "unknown")
            self.assertTrue(out.timed_out)
            self.assertIsNone(f.last_proc.poll())          # 没有杀进程
            self.assertIn("不会重发", out.reason)
        finally:
            f.last_proc.wait(20)

    def test_hang_after_record_is_still_unknown(self):
        f = sim_flow(self.tmp, faults=[{"phase": "up", "nth": 1, "effect": "hang_after", "hang_s": 3}])
        out = f.run("up", [], 1.0)
        try:
            self.assertEqual(out.status, "unknown")       # 记录写了，但进程没结束，保守处理
        finally:
            f.last_proc.wait(20)

    def test_preflight_exit_codes_are_refused(self):
        for rc, word in ((5, "标定"), (6, "CAN"), (4, "开工检查")):
            f = OfficialFlow([sys.executable, "-c", f"import sys; sys.exit({rc})"], self.tmp / "st.json",
                             self.tmp / f"calls{rc}")
            out = f.run("detect", ["t", "[1,1,2,2]"], 30)
            self.assertEqual(out.status, "refused", rc)
            self.assertIn(word, out.reason)

    def test_truncated_json_lines_counted(self):
        msgs, broken = parse_stdout('{"a": 1}\n[run] log\n{"b": "x\n{"c": 3}\n')
        self.assertEqual([m.get("a") or m.get("c") for m in msgs], [1, 3])
        self.assertEqual(broken, 1)

    def test_no_record_for_recording_motion_step_is_unknown(self):
        script = "print('{\"ok\": true}')"
        f = OfficialFlow([sys.executable, "-c", script], self.tmp / "st.json", self.tmp / "calls")
        out = f.run("demo", [], 30)
        self.assertEqual(out.status, "unknown")


if __name__ == "__main__":
    unittest.main()
