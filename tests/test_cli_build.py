"""第二期命令行：start → observe → build --auto → status，走一遍真的 python -m harness.cli。"""
from __future__ import annotations

import io
import json
import os
import shutil
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from harness import cli

from _sim import SIMPLE
from _util import v3


def run(*argv):
    buf = io.StringIO()
    with redirect_stdout(buf):
        code = cli.main(list(argv))
    text = buf.getvalue()
    try:
        return code, json.loads(text)
    except json.JSONDecodeError:
        return code, text


class CliBuildTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="harness_cli_"))
        self.env = mock.patch.dict(os.environ, {"TEAM_RUN_DIR": str(self.tmp / "runs")})
        self.env.start()
        self.layout = self.tmp / "layout.json"
        self.layout.write_text(json.dumps(v3(SIMPLE, name="命令行测试")), encoding="utf-8")

    def tearDown(self) -> None:
        self.env.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_start_needs_mode(self):
        code, out = run("start", str(self.layout))
        self.assertEqual(code, 2)
        self.assertIn("二选一", out["error"])

    def test_status_without_build(self):
        code, out = run("status")
        self.assertEqual(code, 2)
        self.assertIn("start", out["error"])

    def test_full_sim_run(self):
        code, out = run("start", str(self.layout), "--sim")
        self.assertEqual(code, 0, out)
        code, out = run("observe")
        self.assertEqual((code, out["supply"]["red"]), (0, 1))
        code, out = run("build", "--auto")
        self.assertEqual(code, 0, out)
        code, out = run("status")
        self.assertTrue(out["complete"])
        self.assertEqual(out["next"], ["down"])
        code, text = run("status", "--text")
        self.assertIn("搭完了", text)
        code, out = run("down")
        self.assertEqual(code, 0, out)

    def test_doctor_lists_kinematics_checks(self):
        code, out = run("doctor")
        names = [c["check"] for c in out["checks"]]
        self.assertIn("pinocchio", names)
        self.assertIn("numpy", names)

    def test_bad_pixels_are_input_errors(self):
        run("start", str(self.layout), "--sim")
        code, out = run("pick", "white-1", "--bbox", "[1,2,3]")
        self.assertEqual(code, 2)
        self.assertIn("--bbox", out["error"])


if __name__ == "__main__":
    unittest.main()
