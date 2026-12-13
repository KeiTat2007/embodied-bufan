"""放行：真机上每个动作都要人（B）在现场点头。

规则（Python 强制，不靠模型自觉）：
- 放行**只能由人给**：主控屏幕上弹窗（zenity），B 点"放行"。命令行参数给不了放行，
  所以智能体软件（大模型）没法替人放行。
- 没有图形界面时默认拒绝。B 坐在终端前、确实要用终端确认时，才设环境变量
  HARNESS_APPROVAL=tty（从 /dev/tty 读输入）。
- 弹窗超时（approval.timeout_s）没人点，算不放行。
- 模拟模式（replay）自动放行，记为 by="sim"，只在模拟搭建里有效。
"""
from __future__ import annotations

import os
import shutil
import subprocess
from dataclasses import dataclass
from typing import List, Optional, Sequence

ENV_MODE = "HARNESS_APPROVAL"


@dataclass(frozen=True)
class Decision:
    granted: bool
    by: str                 # gui / tty / sim / none
    choice: Optional[str]   # 选择题的答案
    note: str

    def to_dict(self) -> dict:
        return {"granted": self.granted, "by": self.by, "choice": self.choice, "note": self.note}


class Approver:
    """问人。ask = 放行/不放行；choose = 从几个选项里选一个。"""

    def ask(self, title: str, text: str) -> Decision:
        raise NotImplementedError

    def choose(self, title: str, text: str, options: Sequence[str]) -> Decision:
        raise NotImplementedError


class SimApprover(Approver):
    """模拟模式：自动放行；choose 选 preferred（没有就选第一个）。"""

    def __init__(self, preferred: Optional[str] = None):
        self.preferred = preferred

    def ask(self, title: str, text: str) -> Decision:
        return Decision(True, "sim", None, "模拟模式自动放行")

    def choose(self, title: str, text: str, options: Sequence[str]) -> Decision:
        pick = self.preferred if self.preferred in options else options[0]
        return Decision(True, "sim", pick, "模拟模式自动选择")


class ScriptedApprover(Approver):
    """测试用：按给定顺序回答。"""

    def __init__(self, answers: Sequence[object]):
        self.answers: List[object] = list(answers)
        self.asked: List[str] = []

    def _next(self) -> object:
        return self.answers.pop(0) if self.answers else False

    def ask(self, title: str, text: str) -> Decision:
        self.asked.append(title)
        a = self._next()
        return Decision(bool(a), "test", None, "测试脚本")

    def choose(self, title: str, text: str, options: Sequence[str]) -> Decision:
        self.asked.append(title)
        a = self._next()
        if isinstance(a, str) and a in options:
            return Decision(True, "test", a, "测试脚本")
        return Decision(False, "test", None, "测试脚本：没选")


class HumanApprover(Approver):
    """真机模式：优先 zenity 弹窗；设了 HARNESS_APPROVAL=tty 才用终端。"""

    def __init__(self, timeout_s: float):
        self.timeout_s = timeout_s

    # ---- 通道选择 ----
    def _channel(self) -> str:
        mode = (os.environ.get(ENV_MODE) or "gui").strip().lower()
        if mode == "tty":
            return "tty"
        if (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")) and shutil.which("zenity"):
            return "gui"
        return "none"

    def _none(self) -> Decision:
        return Decision(False, "none", None,
                        "没有图形界面（或没装 zenity），无法弹窗问人，按不放行处理。"
                        "B 在主控桌面的终端里运行，或设 HARNESS_APPROVAL=tty 用终端确认")

    # ---- 放行 ----
    def ask(self, title: str, text: str) -> Decision:
        ch = self._channel()
        if ch == "gui":
            try:
                r = subprocess.run(["zenity", "--question", "--title", title, "--text", text, "--width", "520",
                                    "--ok-label", "放行", "--cancel-label", "不放行",
                                    "--timeout", str(int(self.timeout_s))],
                                   timeout=self.timeout_s + 15, stdin=subprocess.DEVNULL,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except (OSError, subprocess.TimeoutExpired) as exc:
                return Decision(False, "gui", None, f"弹窗失败：{exc}")
            if r.returncode == 0:
                return Decision(True, "gui", None, "B 在弹窗里点了放行")
            return Decision(False, "gui", None, "超时没人点" if r.returncode == 5 else "B 点了不放行")
        if ch == "tty":
            ans = self._tty(f"{title}\n{text}\n输入 yes 放行，其他任何输入都算不放行：")
            if ans is None:
                return Decision(False, "tty", None, "读不了终端 /dev/tty")
            ok = ans.strip().lower() == "yes"
            return Decision(ok, "tty", None, "终端输入 yes" if ok else f"终端输入 {ans.strip()!r}")
        return self._none()

    def choose(self, title: str, text: str, options: Sequence[str]) -> Decision:
        ch = self._channel()
        if ch == "gui":
            args = ["zenity", "--list", "--radiolist", "--title", title, "--text", text, "--width", "560",
                    "--height", str(200 + 40 * len(options)), "--column", "选", "--column", "结果",
                    "--timeout", str(int(self.timeout_s))]
            for i, o in enumerate(options):
                args += ["FALSE", o]
            try:
                r = subprocess.run(args, timeout=self.timeout_s + 15, stdin=subprocess.DEVNULL,
                                   capture_output=True, text=True, encoding="utf-8", errors="replace")
            except (OSError, subprocess.TimeoutExpired) as exc:
                return Decision(False, "gui", None, f"弹窗失败：{exc}")
            pick = (r.stdout or "").strip()
            if r.returncode == 0 and pick in options:
                return Decision(True, "gui", pick, "B 在弹窗里选择")
            return Decision(False, "gui", None, "超时没人选" if r.returncode == 5 else "B 取消了")
        if ch == "tty":
            menu = "\n".join(f"  {i + 1}. {o}" for i, o in enumerate(options))
            ans = self._tty(f"{title}\n{text}\n{menu}\n输入编号（其他输入算取消）：")
            if ans is None:
                return Decision(False, "tty", None, "读不了终端 /dev/tty")
            s = ans.strip()
            if s.isdigit() and 1 <= int(s) <= len(options):
                return Decision(True, "tty", options[int(s) - 1], "终端选择")
            return Decision(False, "tty", None, f"终端输入 {s!r}，算取消")
        return self._none()

    @staticmethod
    def _tty(prompt: str) -> Optional[str]:
        try:
            with open("/dev/tty", "r+", encoding="utf-8") as tty:
                tty.write(prompt)
                tty.flush()
                return tty.readline()
        except OSError:
            return None
