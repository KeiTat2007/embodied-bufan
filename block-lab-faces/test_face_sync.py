"""Python 标准库单元测试，不依赖机器人或外部进程。"""
import os
import json
import tempfile
import unittest
from pathlib import Path

from face_sync import Watcher, classify, last_event, running_face


def sample(bid="demo", status="pending"):
    target = {"status": status, "verify": {"result": "PASS"} if status == "verified" else None}
    return {"format": "team-build/1", "build_id": bid, "targets": {"a": target},
            "action": None, "holding": None, "blocked": None, "plan": {"order": ["a"]}}


class Mapping(unittest.TestCase):
    def test_stage_and_manual_input(self):
        b = sample()
        self.assertEqual(classify(b, {}), "think")
        for stage in ("detect_frame", "need_bbox", "plan", "demo", "need_uv_tri", "pre", "need_uv_grasp"):
            b["action"] = {"kind": "pick", "stage": stage, "target": "a"}
            expected = "search" if stage in ("detect_frame", "need_bbox") else "focus"
            self.assertEqual(classify(b, {}), expected)
            if stage.startswith("need_"):
                self.assertEqual(classify(b, {"kind": "need_input", "target": "a"}), "help")
                self.assertEqual(classify(b, {"kind": "manual_input"}), expected)
        b["action"] = {"kind": "place", "stage": "hover"}
        self.assertEqual(classify(b, {}), "focus")

    def test_partial_and_held(self):
        for stage in ["holding", "placed"]:
            self.assertEqual(classify(sample(status=stage), {}), "focus")
        b = sample(status="verified")
        b["targets"]["b"] = {"status": "pending"}
        b["plan"]["order"].append("b")
        self.assertEqual(classify(b, {"kind": "verify_done", "status": "done"}), "think")
        self.assertEqual(classify(b, {"kind": "grant_revoked"}), "pause")

    def test_never_celebrate_unknown_results(self):
        for status in ("failed", "verify_failed", "invalid"):
            self.assertEqual(classify(sample(status=status), {}), "pause")
        b = sample(status="verified")
        self.assertEqual(classify(b, {"kind": "grant_revoked"}), "done")
        self.assertEqual(classify(b, {}, orphan=True), "pause")
        for key, val in [("blocked", {"reason": "unknown"}), ("holding", {"target": "a"}),
                         ("plan", {"order": ["a", "b"]}), ("action", {"kind": "place"})]:
            self.assertEqual(classify({**b, key: val}, {}), "pause")
        b["targets"]["a"]["verify"] = None
        self.assertEqual(classify(b, {}), "pause")
        self.assertNotEqual(classify({"targets": {}}, {}), "done")

    def test_refusal_and_failure(self):
        for e in [{"kind": "approval", "granted": False}, {"kind": "refused"},
                  {"kind": "pick_failed"}, {"kind": "official", "status": "unknown"}]:
            self.assertEqual(classify(sample(), e), "pause")


class Playback(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.w = Watcher(self.root)

    def write(self, b):
        d = self.root / b["build_id"]
        d.mkdir(exist_ok=True)
        (d / "build.json").write_text(json.dumps(b), encoding="utf-8")
        (self.root / "CURRENT").write_text(d.name, encoding="utf-8")
        return d

    def test_exact_sequence(self):
        self.assertEqual(self.w.update(0), "idle")
        b = sample()
        self.write(b)
        self.assertEqual(self.w.update(1), "think")
        b["action"] = {"kind": "pick", "stage": "need_bbox"}
        self.write(b)
        self.assertEqual(self.w.update(2), "search")
        self.write(sample(status="placed"))
        self.assertEqual(self.w.update(3), "focus")
        self.assertEqual(self.w.update(100), "focus")
        self.write(sample(status="verified"))
        for t, expected in [(101, "done"), (103.39, "done"), (103.41, "love"),
                            (105.81, "sleep"), (4000, "sleep")]:
            self.assertEqual(self.w.update(t), expected)
        self.write(sample("new"))
        self.assertEqual(self.w.update(4001), "think")

    def test_old_completion_and_interruption(self):
        self.write(sample(status="verified"))
        self.assertEqual(self.w.update(0), "sleep")
        self.write(sample("next"))
        self.assertEqual(self.w.update(1), "think")
        self.write(sample("next", "verified"))
        self.assertEqual(self.w.update(2), "done")
        self.write(sample("third"))
        self.assertEqual(self.w.update(3), "think")
        self.assertEqual(self.w.update(9), "think")

    def test_log_tail_and_no_writes(self):
        b = sample()
        b["action"] = {"kind": "pick", "stage": "need_bbox", "target": "a"}
        d = self.write(b)
        log = d / "events.jsonl"
        log.write_bytes(b'{"kind":"need_input","target":"a"}' + b'\n{"kin')
        prior = {p: p.read_bytes() for p in d.iterdir()}
        self.assertEqual(last_event(log)["kind"], "need_input")
        self.assertEqual(self.w.update(0), "help")
        self.assertEqual(prior, {p: p.read_bytes() for p in d.iterdir()})
        (d / "inflight.json").write_text("{}", encoding="utf-8")
        self.assertEqual(self.w.update(1), "pause")

    def test_unreadable_and_recovery(self):
        d = self.write(sample())
        (d / "build.json").write_text("{", encoding="utf-8")
        self.assertEqual(self.w.update(1), "pause")
        self.write(sample())
        self.assertEqual(self.w.update(2), "think")

    def test_running_does_not_celebrate_from_log(self):
        for kind in ["placed", "verified", "verify_done", "grant_revoked"]:
            self.assertEqual(running_face({"kind": kind, "status": "done"}, "focus"), "focus")
        self.assertEqual(running_face({"kind": "need_input"}, "focus"), "help")
        self.assertEqual(running_face({"kind": "blocked"}, "focus"), "pause")

    @unittest.skipUnless(os.name == "nt", "仅 Windows 需要持锁时避开账本")
    def test_windows_writer_has_exclusive_use_of_ledger(self):
        d = self.write(sample())
        (d / "lock").write_text("{}", encoding="utf-8")
        ledger = d / "build.json"
        ledger.write_text("不可读取", encoding="utf-8")
        for i, (event, expected) in enumerate([
            ({"kind": "pick_start"}, "search"),
            ({"kind": "official", "phase": "plan"}, "focus"),
            ({"kind": "verify_done", "status": "done"}, "focus"),
        ]):
            with (d / "events.jsonl").open("a", encoding="utf-8") as stream:
                print(json.dumps(event), file=stream)
            self.assertEqual(self.w.update(i), expected)
            tmp = ledger.with_suffix(".new")
            tmp.write_text("不可读取" + str(i))
            tmp.replace(ledger)
        self.write(sample(status="verified"))
        (d / "lock").unlink()
        self.assertEqual(self.w.update(4), "done")


if __name__ == "__main__":
    unittest.main()
