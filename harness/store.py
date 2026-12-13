"""运行记录放在哪、怎么安全地写。

一次"搭建"（build）的全部记录放在一个目录里：

    ~/.team_runs/                 环境变量 TEAM_RUN_DIR 可改
      CURRENT                     当前搭建的编号（一行文字）
      <编号>/
        build.json                搭建状态：每块积木到了哪一步、手里拿着什么、有没有被锁住
        events.jsonl              事件流水：每个命令、每次放行、每次官方调用，一行一条，只追加
        calls/                    每次调官方脚本的完整输出（stdout / stderr）
        lock                      有命令正在运行时存在

这些文件不进 git（不在 team-repo 里）。
"""
from __future__ import annotations

import hashlib
import json
import os
import time
from pathlib import Path
from typing import Any, Dict, Optional

ENV_RUN_DIR = "TEAM_RUN_DIR"
ENV_ROBOT_LOCK_DIR = "TEAM_ROBOT_LOCK_DIR"
CURRENT_FILE = "CURRENT"
INFLIGHT_FILE = "inflight.json"      # fastbuild 记"正在调用官方流程、结果还没记进账本"
ROBOT_BUSY = "另一个搭建或另一套程序正在用这台机器人"
STALE_LOCK_S = 1800          # 非 POSIX 系统上，锁超过 30 分钟视为残留


class StoreError(Exception):
    """运行记录读写出错。"""


def run_root() -> Path:
    env = os.environ.get(ENV_RUN_DIR)
    return Path(env).expanduser() if env else Path.home() / ".team_runs"


def now_text() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def new_build_id() -> str:
    return time.strftime("%Y%m%d_%H%M%S")


def write_json_atomic(path: Path, data: Any) -> None:
    """先写临时文件再改名：断电或被杀也不会留下写了一半的 JSON。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f".tmp{os.getpid()}")
    with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


def read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except OSError as exc:
        raise StoreError(f"读不了 {path}：{exc}") from exc
    except json.JSONDecodeError as exc:
        raise StoreError(f"{path} 不是合法的 JSON：第 {exc.lineno} 行，{exc.msg}") from exc


def append_jsonl(path: Path, record: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(record, ensure_ascii=False, default=str)
    with open(path, "a", encoding="utf-8", newline="\n") as fh:
        fh.write(line + "\n")


def current_build_id(root: Optional[Path] = None) -> Optional[str]:
    p = (root or run_root()) / CURRENT_FILE
    try:
        text = p.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return text or None


def set_current_build(build_id: str, root: Optional[Path] = None) -> None:
    r = root or run_root()
    r.mkdir(parents=True, exist_ok=True)
    tmp = r / (CURRENT_FILE + f".tmp{os.getpid()}")
    tmp.write_text(build_id + "\n", encoding="utf-8")
    os.replace(tmp, r / CURRENT_FILE)


def _pid_alive(pid: int) -> Optional[bool]:
    """POSIX 上判断进程是否还在；其他系统返回 None（不知道）。"""
    if os.name != "posix":
        return None
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return None
    return True


class BuildLock:
    """同一时间只允许一个 harness 命令改同一次搭建。

    智能体软件可能并行发两条命令；两条命令同时发动作会出事，所以第二条直接拒绝。
    """

    def __init__(self, build_dir: Path):
        self.path = build_dir / "lock"
        self._held = False

    def acquire(self, command: str) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        info = {"pid": os.getpid(), "command": command, "at": now_text(), "t": time.time()}
        for _ in range(2):
            try:
                fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            except FileExistsError:
                if self._stale():
                    try:
                        self.path.unlink()
                    except OSError:
                        pass
                    continue
                other = self._read()
                raise StoreError(
                    f"另一个 harness 命令正在运行（{other.get('command', '?')}，pid {other.get('pid', '?')}，"
                    f"开始于 {other.get('at', '?')}）。等它结束再发；不要并行发动作命令。")
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(info, fh, ensure_ascii=False)
            self._held = True
            return
        raise StoreError(f"拿不到锁 {self.path}")

    def release(self) -> None:
        if self._held:
            try:
                self.path.unlink()
            except OSError:
                pass
            self._held = False

    def _read(self) -> Dict[str, Any]:
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}

    def _stale(self) -> bool:
        info = self._read()
        pid = info.get("pid")
        if isinstance(pid, int):
            alive = _pid_alive(pid)
            if alive is False:
                return True
            if alive is True:
                return False
        t = info.get("t")
        if isinstance(t, (int, float)):
            return time.time() - t > STALE_LOCK_S
        try:
            return time.time() - self.path.stat().st_mtime > STALE_LOCK_S
        except OSError:
            return True

    def __enter__(self) -> "BuildLock":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.release()


def pid_alive(pid: int) -> Optional[bool]:
    return _pid_alive(pid)


def robot_lock_path(state_path: os.PathLike) -> Path:
    """同一个官方状态文件（= 同一台机器人的官方流程）对应同一把锁，不管从 harness 还是 fastbuild、哪次搭建进来。"""
    key = hashlib.sha1(str(Path(state_path).expanduser().resolve()).encode("utf-8")).hexdigest()[:16]
    env = os.environ.get(ENV_ROBOT_LOCK_DIR)
    d = Path(env).expanduser() if env else Path.home() / ".team_robot_locks"
    return d / f"{key}.lock"


class RobotLock(BuildLock):
    """跨搭建、跨入口的互斥：同一时间只有一条会发动作的命令能用这台机器人（只看状态的 status 不拿）。"""

    def __init__(self, state_path: os.PathLike):
        self.path = robot_lock_path(state_path)
        self.state_path = str(state_path)
        self._held = False

    def acquire(self, command: str) -> None:
        try:
            super().acquire(command)
        except StoreError as exc:
            other = self._read()
            if not self.path.exists():
                raise
            raise StoreError(f"{ROBOT_BUSY}（{other.get('command', '?')}，pid {other.get('pid', '?')}，"
                             f"开始于 {other.get('at', '?')}；官方状态 {self.state_path}）。等它结束再发动作命令；"
                             f"status 仍可用。") from exc

    def held_by_other(self) -> Optional[Dict[str, Any]]:
        """锁被别的活着的进程拿着时返回它的信息。"""
        if not self.path.exists() or self._stale():
            return None
        return self._read() or {"pid": "?"}


def lock_held_by_other(build_dir: Path) -> Optional[Dict[str, Any]]:
    """这次搭建的锁是不是被一个还活着的命令拿着（start 切换 CURRENT 前用）。"""
    lk = BuildLock(build_dir)
    if not lk.path.exists() or lk._stale():
        return None
    return lk._read() or {"pid": "?"}
