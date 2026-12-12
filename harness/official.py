"""调用官方 lite-grasp 流程（run_grab_flow.sh），并判断这一步到底成没成。

不改官方代码，只当子进程调用。判断依据按可靠程度排：

1. 官方状态文件 `.grab_state.json` 的 `flow` 字段：官方每一步结束都由**代码**写下判据
   （ok、next_allowed、各步细节）。这是最可靠的结果，优先用它。
2. 退出码：7 = 被官方流程闸门拒绝；3/4/5/6 = 开工检查（preflight）没过；这两类都表示**没动**。
3. stdout：官方每行打印一个 JSON，但单行会被截断到 4000 字，所以只拿来取图片路径等辅助信息。

结果分五种（Outcome.status）：

- ok：官方记录这一步通过。
- failed：官方记录这一步没过，或者不动臂的步骤出错。机械臂状态是清楚的。
- refused：被官方闸门或开工检查拒绝，什么都没做。
- unknown：超时、脚本崩溃、状态文件对不上。**机械臂可能做了一半**。
  这时不杀进程、不重发，由上层锁住搭建，等人核实。
- 另外，不记录流程的调用（detect 不带框、place_block --hover-only/--dry）成功时也是 ok。
"""
from __future__ import annotations

import json
import os
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

# 会让机械臂动的步骤
MOTION_PHASES = frozenset({"up", "demo", "tri", "pre", "grasp", "place_block", "retreat", "down"})
# 每步的超时用哪个参数
TIMEOUT_KEY = {
    "detect": "official.timeout_quick_s",
    "plan": "official.timeout_quick_s",
    "demo": "official.timeout_motion_s",
    "tri": "official.timeout_motion_s",
    "pre": "official.timeout_motion_s",
    "retreat": "official.timeout_motion_s",
    "grasp": "official.timeout_grasp_s",
    "place_block": "official.timeout_place_s",
    "up": "official.timeout_stack_s",
    "down": "official.timeout_stack_s",
}
# run_grab_flow.sh 在开工检查没过时的退出码（都发生在调 grab_flow.py 之前，没动臂）
PREFLIGHT_EXIT = {
    3: "ROS 域没有确认（preflight domain）。先在主控上确认 ROS_DOMAIN_ID",
    4: "开工检查没过（ROS 域或标定数据）。先跑官方 preflight.sh ensure 看原因",
    5: "需要先标定：按官方 lite-camera-calibration 标定，再重跑",
    6: "CAN 总线没就绪（can0/can1）。按官方提示拉起 CAN",
}
GATE_EXIT = 7
STATUSES = ("ok", "failed", "refused", "unknown")

ENV_SKILL = "HARNESS_LITE_GRASP"
SKILL_CANDIDATES = (
    "~/ws/lite_hackthon_repo/lite_ws/.dsh/skills/lite-grasp",
    "~/lite_hackthon_repo/lite_ws/.dsh/skills/lite-grasp",
    "~/ws/lite_ws/.dsh/skills/lite-grasp",
    "~/lite_ws/.dsh/skills/lite-grasp",
    "/root/lite_ws/.dsh/skills/lite-grasp",
)


class OfficialError(Exception):
    """找不到官方流程，或调用前就出了问题。"""


def is_recording(phase: str, args: Sequence[str]) -> bool:
    """这次调用会不会在官方状态文件里记一步。"""
    if phase == "detect":
        return len(args) >= 2                       # detect <tag> [bbox]：带框才记录
    if phase == "place_block":
        return not ("--hover-only" in args or "--dry" in args)
    return phase in ("up", "plan", "demo", "tri", "pre", "grasp", "retreat", "down")


def is_motion(phase: str, args: Sequence[str]) -> bool:
    if phase == "place_block" and "--dry" in args:
        return False
    return phase in MOTION_PHASES


@dataclass
class Outcome:
    phase: str
    args: List[str]
    status: str
    reason: str
    exit_code: Optional[int]
    timed_out: bool
    pid: Optional[int]
    duration_s: float
    messages: List[Dict[str, Any]] = field(default_factory=list)
    broken_lines: int = 0
    stderr_tail: str = ""
    record: Optional[Dict[str, Any]] = None        # 官方这一步写下的判据（flow.steps[phase]）
    next_allowed: List[str] = field(default_factory=list)
    state: Dict[str, Any] = field(default_factory=dict)   # 调用后的官方状态文件（整个）
    stdout_path: Optional[str] = None
    stderr_path: Optional[str] = None

    @property
    def ok(self) -> bool:
        return self.status == "ok"

    def value(self, key: str) -> Any:
        """从输出里取某个键：先看官方记录，再从后往前看 stdout 的 JSON。"""
        if self.record and key in self.record:
            return self.record[key]
        for m in reversed(self.messages):
            if key in m:
                return m[key]
        return None

    def images(self) -> List[str]:
        out = []
        for m in self.messages:
            v = m.get("image")
            if isinstance(v, str) and v:
                out.append(v)
        return out

    def to_dict(self, brief: bool = False) -> Dict[str, Any]:
        d: Dict[str, Any] = {
            "phase": self.phase, "args": self.args, "status": self.status, "reason": self.reason,
            "exit_code": self.exit_code, "timed_out": self.timed_out, "duration_s": round(self.duration_s, 2),
            "record": self.record, "next_allowed": self.next_allowed, "images": self.images(),
            "stdout": self.stdout_path, "stderr": self.stderr_path,
        }
        if self.timed_out:
            d["pid"] = self.pid
        if not brief:
            d["messages"] = self.messages
            d["broken_lines"] = self.broken_lines
            d["stderr_tail"] = self.stderr_tail
        return d


def _find_ws(start: Path) -> Optional[Path]:
    for d in (start, *start.parents):
        if (d / "src").is_dir() and (d / "install").is_dir():
            return d
    return None


def find_live_skill() -> Tuple[Optional[Path], List[str]]:
    """找官方 lite-grasp 目录。返回 (路径或 None, 找过的位置)。"""
    tried = []
    env = os.environ.get(ENV_SKILL) or os.environ.get("LITE_GRASP_PKG")
    cands = [env] if env else []
    cands += list(SKILL_CANDIDATES)
    for c in cands:
        p = Path(c).expanduser()
        tried.append(str(p))
        if (p / "scripts" / "run_grab_flow.sh").is_file():
            return p, tried
    return None, tried


def _read_state(path: Path) -> Tuple[Optional[int], Dict[str, Any]]:
    try:
        st = path.stat()
    except OSError:
        return None, {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        data = {}
    return st.st_mtime_ns, data if isinstance(data, dict) else {}


def _flow(state: Dict[str, Any]) -> Dict[str, Any]:
    f = state.get("flow")
    return f if isinstance(f, dict) else {}


def parse_stdout(text: str) -> Tuple[List[Dict[str, Any]], int]:
    """官方每行打印一个 JSON；被截断的行解析失败，只计数。"""
    msgs: List[Dict[str, Any]] = []
    broken = 0
    for line in text.splitlines():
        s = line.strip()
        if not s.startswith("{"):
            continue
        try:
            obj = json.loads(s)
        except json.JSONDecodeError:
            broken += 1
            continue
        if isinstance(obj, dict):
            msgs.append(obj)
    return msgs, broken


def _tail(path: Path, n: int = 2000) -> str:
    try:
        data = path.read_bytes()
    except OSError:
        return ""
    return data[-n:].decode("utf-8", errors="replace")


def _reason_from(msgs: List[Dict[str, Any]], record: Optional[Dict[str, Any]]) -> Optional[str]:
    if record and record.get("reason"):
        return str(record["reason"])
    for m in reversed(msgs):
        for k in ("reason", "error", "warn"):
            if m.get(k):
                return str(m[k])
    return None


class OfficialFlow:
    """官方流程的调用器。live 用真脚本，sim 用 harness.simflow（同样的命令行和状态文件约定）。"""

    def __init__(self, argv_prefix: Sequence[str], state_path: Path, call_dir: Path,
                 env: Optional[Dict[str, str]] = None, label: str = "live"):
        self.argv_prefix = list(argv_prefix)
        self.state_path = Path(state_path)
        self.call_dir = Path(call_dir)
        self.env = env
        self.label = label
        self.last_proc: Optional[subprocess.Popen] = None   # 最近一次启动的进程（超时后它可能还在跑）

    # ---------- 构造 ----------
    @classmethod
    def live(cls, call_dir: Path, skill_dir: Optional[Path] = None) -> "OfficialFlow":
        skill = skill_dir
        if skill is None:
            skill, tried = find_live_skill()
            if skill is None:
                raise OfficialError("找不到官方 lite-grasp（scripts/run_grab_flow.sh）。找过：" + "；".join(tried)
                                    + f"。用环境变量 {ENV_SKILL}=<lite-grasp 目录> 指定")
        script = skill / "scripts" / "run_grab_flow.sh"
        if not script.is_file():
            raise OfficialError(f"{script} 不存在")
        state = os.environ.get("LITE_FLOW_STATE")
        if state:
            state_path = Path(state).expanduser()
        else:
            ws = Path(os.environ["LITE_WS"]).expanduser() if os.environ.get("LITE_WS") else _find_ws(skill)
            if ws is None:
                raise OfficialError(f"从 {skill} 往上找不到含 src/ 和 install/ 的工作区；用环境变量 LITE_WS 指定")
            state_path = ws / ".grab_state.json"
        return cls(["bash", str(script)], state_path, call_dir, label="live")

    def describe(self) -> Dict[str, Any]:
        return {"label": self.label, "command": self.argv_prefix, "state": str(self.state_path)}

    # ---------- 读状态 ----------
    def state(self) -> Dict[str, Any]:
        return _read_state(self.state_path)[1]

    def flow(self) -> Dict[str, Any]:
        return _flow(self.state())

    # ---------- 调用 ----------
    def _next_call_paths(self, phase: str) -> Tuple[Path, Path]:
        self.call_dir.mkdir(parents=True, exist_ok=True)
        n = sum(1 for p in self.call_dir.glob("*.out")) + 1
        stem = f"{n:03d}_{phase}"
        return self.call_dir / f"{stem}.out", self.call_dir / f"{stem}.err"

    def run(self, phase: str, args: Sequence[str] = (), timeout_s: float = 300.0) -> Outcome:
        args = [str(a) for a in args]
        recording = is_recording(phase, args)
        motion = is_motion(phase, args)
        mtime0, st0 = _read_state(self.state_path)
        flow0 = _flow(st0)
        out_path, err_path = self._next_call_paths(phase)
        argv = [*self.argv_prefix, phase, *args]
        t0 = time.monotonic()
        popen_kw: Dict[str, Any] = {}
        if os.name == "posix":
            popen_kw["start_new_session"] = True     # 我们被打断时不连带打断官方进程
        with open(out_path, "wb") as out, open(err_path, "wb") as err:
            try:
                proc = subprocess.Popen(argv, stdout=out, stderr=err, stdin=subprocess.DEVNULL,
                                        env=self.env, **popen_kw)
            except OSError as exc:
                raise OfficialError(f"启动不了官方流程 {argv[0]}：{exc}") from exc
            self.last_proc = proc
            try:
                rc: Optional[int] = proc.wait(timeout=timeout_s)
                timed_out = False
            except subprocess.TimeoutExpired:
                rc, timed_out = None, True
        dur = time.monotonic() - t0
        text = out_path.read_text(encoding="utf-8", errors="replace")
        msgs, broken = parse_stdout(text)
        mtime1, st1 = _read_state(self.state_path)
        flow1 = _flow(st1)
        changed = (mtime1 != mtime0) or (json.dumps(flow1, sort_keys=True, default=str)
                                          != json.dumps(flow0, sort_keys=True, default=str))
        status, reason, record = self._classify(phase, recording, motion, rc, timed_out, changed, flow1, msgs, dur,
                                                timeout_s, err_path)
        return Outcome(phase=phase, args=args, status=status, reason=reason, exit_code=rc, timed_out=timed_out,
                       pid=proc.pid, duration_s=dur, messages=msgs, broken_lines=broken,
                       stderr_tail=_tail(err_path), record=record,
                       next_allowed=list(flow1.get("next_allowed") or []), state=st1,
                       stdout_path=str(out_path), stderr_path=str(err_path))

    @staticmethod
    def _classify(phase: str, recording: bool, motion: bool, rc: Optional[int], timed_out: bool, changed: bool,
                  flow1: Dict[str, Any], msgs: List[Dict[str, Any]], dur: float, timeout_s: float,
                  err_path: Path) -> Tuple[str, str, Optional[Dict[str, Any]]]:
        if timed_out:
            return ("unknown",
                    f"{phase} 超过 {timeout_s:g} 秒还没结束。没有杀进程，也不会重发；机械臂可能停在半路，"
                    f"要人到现场核实", None)
        if rc == GATE_EXIT:
            g = next((m for m in msgs if m.get("gate_refused")), {})
            return ("refused", f"官方流程闸门拒绝了 {phase}：{g.get('reason', '顺序不对')}；"
                               f"现在只允许 {g.get('next_allowed', flow1.get('next_allowed'))}", None)
        if rc in PREFLIGHT_EXIT:
            return "refused", f"{phase} 没有执行：{PREFLIGHT_EXIT[rc]}", None
        record = None
        if recording:
            if changed and flow1.get("step") == phase:
                steps = flow1.get("steps") if isinstance(flow1.get("steps"), dict) else {}
                record = steps.get(phase) if isinstance(steps.get(phase), dict) else {}
                if flow1.get("ok") is True:
                    return "ok", f"{phase} 通过（官方记录）", record
                why = _reason_from(msgs, record) or "官方判据没过"
                return "failed", f"{phase} 没过：{why}", record
            if changed:
                return ("unknown", f"调用 {phase} 后官方状态变成了 {flow1.get('step')!r}，对不上，"
                                   f"可能有别的程序在同时调官方流程", None)
            if rc not in (0, None) and not motion:
                return "failed", f"{phase} 出错退出（退出码 {rc}），没有记录；见 {err_path}", None
            if rc not in (0, None):
                return ("unknown", f"{phase} 出错退出（退出码 {rc}），官方没有记录这一步，"
                                   f"机械臂可能动了一半；见 {err_path}", None)
            if not motion:
                return "failed", f"{phase} 结束了但官方没有记录（不正常）；见 {err_path}", None
            return "unknown", f"{phase} 结束了但官方没有记录这一步（不正常），不知道动没动", None
        # 不记录流程的调用
        if rc not in (0, None):
            if motion:
                return "unknown", f"{phase} 出错退出（退出码 {rc}），可能动了一半；见 {err_path}", None
            return "failed", f"{phase} 出错退出（退出码 {rc}）；见 {err_path}", None
        oks = [m["ok"] for m in msgs if isinstance(m.get("ok"), bool)]
        if oks and oks[-1] is False:
            return "failed", f"{phase} 没成功：{_reason_from(msgs, None) or '见输出'}", None
        if not msgs:
            return "failed", f"{phase} 没有任何输出；见 {err_path}", None
        return "ok", f"{phase} 完成（这一步官方不记录流程）", None
