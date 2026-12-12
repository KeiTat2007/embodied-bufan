"""测试用：在临时目录里开一次模拟搭建，逐条跑命令。"""
from __future__ import annotations

import json
import shutil
import tempfile
import unittest
from pathlib import Path
from typing import Any, Dict, Iterable, Optional

from harness import runner
from harness.approval import Approver

from _util import Spec, v3

# 两块地面 + 一块叠在白块上（都不转角度）
SIMPLE = [("white-1", -1, 0, 1, 0, []), ("green-1", 1, 0, 1, 0, []), ("red-1", -1, 0, 2, 0, ["white-1"])]


class SimCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="harness_test_"))
        self.root = self.tmp / "runs"

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def start(self, blocks: Iterable[Spec] = SIMPLE, scenario: Optional[Dict[str, Any]] = None,
              force: bool = False):
        lp = self.tmp / "layout.json"
        lp.write_text(json.dumps(v3(blocks, name="测试布局")), encoding="utf-8")
        sp = None
        if scenario is not None:
            sp = self.tmp / "scenario.json"
            sp.write_text(json.dumps({"format": runner.SCENARIO_FORMAT, **scenario}), encoding="utf-8")
        return runner.start_build(str(lp), "sim", scenario=None if sp is None else str(sp), root=self.root,
                                  force=force)

    def run_cmd(self, fn, *args, approver: Optional[Approver] = None, auto_pixels: Optional[bool] = None):
        ctx = runner.open_ctx("test", approver=approver, root=self.root)
        ctx.auto_pixels = auto_pixels
        try:
            return fn(ctx, *args)
        finally:
            ctx.session.close()

    def build(self) -> Dict[str, Any]:
        ctx = runner.open_ctx("test-read", root=self.root)
        try:
            return json.loads(json.dumps(ctx.build.d))
        finally:
            ctx.session.close()

    def world(self) -> Dict[str, Any]:
        b = self.build()
        return json.loads(Path(b["sim"]["world"]).read_text(encoding="utf-8"))
