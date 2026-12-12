import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from harness.cli import main

from _util import v3

REPO = Path(__file__).resolve().parent.parent
EX_V3 = str(REPO / "block-lab" / "block-layout.v3.example.json")
EX_POINTS = str(REPO / "config" / "board_points.example.json")


def run(*argv):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        code = main(list(argv))
    return code, buf.getvalue()


class CliTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        # 不读真机的 ~/.team_calib
        patcher = mock.patch.dict(os.environ, {"TEAM_CALIB_DIR": self.tmp.name})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_plan_json(self):
        code, out = run("plan", EX_V3)
        self.assertEqual(code, 0)
        r = json.loads(out)
        self.assertTrue(r["ok"])
        self.assertEqual(len(r["steps"]), 7)
        self.assertIn("BOARD_MISSING", r["blocking_unknowns"])

    def test_plan_text(self):
        code, out = run("plan", EX_V3, "--text", "--edge-mm", "40", "--surface-z", "0.53")
        self.assertEqual(code, 0)
        self.assertIn("结论：可以搭", out)
        self.assertIn("red-2", out)

    def test_plan_missing_file(self):
        code, out = run("plan", str(Path(self.tmp.name) / "nope.json"))
        self.assertEqual(code, 2)
        self.assertFalse(json.loads(out)["ok"])

    def test_plan_format_error(self):
        p = Path(self.tmp.name) / "bad.json"
        data = v3([("red-1", 0, 0, 1, 0, [])])
        data["steps"][0]["id"] = "red-2"
        p.write_text(json.dumps(data), encoding="utf-8")
        code, out = run("plan", str(p))
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(out)["stage"], "format")
        code, out = run("plan", str(p), "--text")
        self.assertIn("格式不对", out)

    def test_plan_layout_error_exit_1(self):
        p = Path(self.tmp.name) / "overlap.json"
        p.write_text(json.dumps(v3([("red-1", 0, 0, 1, 0, []), ("green-1", 0.3, 0, 1, 0, [])])), encoding="utf-8")
        code, out = run("plan", str(p))
        self.assertEqual(code, 1)
        self.assertIn("OVERLAP", [i["code"] for i in json.loads(out)["issues"]])

    def test_bad_edge_arg(self):
        code, _ = run("plan", EX_V3, "--edge-mm", "200")
        self.assertEqual(code, 2)

    def test_check_config(self):
        code, out = run("check-config")
        self.assertEqual(code, 0)
        self.assertIn("block.edge_mm", json.loads(out)["unmeasured"])
        bad = Path(self.tmp.name) / "t.yaml"
        bad.write_text("block:\n  edge_mm: 500\n", encoding="utf-8")
        code, out = run("check-config", "--config", str(bad))
        self.assertEqual(code, 2)
        self.assertFalse(json.loads(out)["ok"])

    def test_board_fit_then_plan_uses_it(self):
        code, out = run("board-fit", EX_POINTS, "--dry-run")
        self.assertEqual(code, 0)
        self.assertIsNone(json.loads(out)["saved"])
        self.assertFalse((Path(self.tmp.name) / "board_frame.json").exists())

        code, out = run("board-fit", EX_POINTS)
        self.assertEqual(code, 0)
        saved = Path(json.loads(out)["saved"])
        self.assertTrue(saved.exists())
        code, out = run("board-fit", EX_POINTS)     # 再存一次，旧的要备份
        self.assertIsNotNone(json.loads(out)["backup"])

        code, out = run("plan", EX_V3, "--edge-mm", "40")
        r = json.loads(out)
        self.assertNotIn("BOARD_MISSING", r["blocking_unknowns"])
        self.assertIsNotNone(r["steps"][0]["world"])

    def test_board_fit_rejects_outlier(self):
        data = json.loads(Path(EX_POINTS).read_text(encoding="utf-8"))
        data["points"][1]["world"][0] += 0.05
        p = Path(self.tmp.name) / "pts.json"
        p.write_text(json.dumps(data), encoding="utf-8")
        code, out = run("board-fit", str(p))
        self.assertEqual(code, 1)
        r = json.loads(out)
        self.assertIsNone(r["saved"])
        self.assertIn("RESIDUAL", [i["code"] for i in r["issues"]])


if __name__ == "__main__":
    unittest.main()
