"""开始一次搭建、打开搭建：和 harness/runner.py 一样，区别是

- 运行记录放在单独的目录（默认 ~/.team_runs_fast，环境变量 FASTBUILD_RUN_DIR 可改），不和 harness 的混；
- 模拟时官方流程换成 fastbuild.simcam（会渲染真的像素图）；
- 模拟的取料区默认把同色的两块隔开摆（先每色一块，再每色第二块）：和现场要求一致，
  否则头部相机 5–6 cm 的偏差下，腕部图里分不清两块同色积木；
- 真机调官方 run_grab_flow.sh 时，按 fast.tri_settle_s 决定要不要带上 tri 等待时间的补丁；
- 上下文里多了改进版的参数（fcfg）和自动给像素的 Pixels。
"""
from __future__ import annotations

import math
import os
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from harness import actions as A
from harness import runner, store
from harness.actions import Ctx
from harness.approval import Approver, HumanApprover, SimApprover
from harness.board import BoardFrame
from harness.config import Config, load_config
from harness.layout import COLORS, HALF_BOARD, load_layout
from harness.ledger import Build, Session
from harness.official import OfficialFlow
from harness.structure import Structure, StructureParams

from .config import FastConfig, load_fast
from .physbrain import PhysBrain
from .pixels import Pixels
from .wristproj import run_projector

ENV_ROOT = "FASTBUILD_RUN_DIR"
REPO_ROOT = Path(__file__).resolve().parent.parent
SITEPATCH = Path(__file__).resolve().parent / "sitepatch"


def fast_root() -> Path:
    env = os.environ.get(ENV_ROOT)
    return Path(env).expanduser() if env else Path.home() / ".team_runs_fast"


@dataclass
class FastCtx(Ctx):
    fcfg: Optional[FastConfig] = None
    pixels: Optional[Pixels] = None


# ---------------- 模拟取料区 ----------------

def spread_supply(sc: Dict[str, Any], frame: BoardFrame, needs: Dict[str, int]) -> List[Dict[str, Any]]:
    """场景给了 supply 就用场景的；否则在底板 +Y 边外摆一排，同色的两块隔开（先每色一块，再每色第二块）。"""
    if sc.get("supply"):
        return runner_sim_supply_original(sc, frame, needs)
    yaw_world = math.degrees(math.atan2(frame.ex[1], frame.ex[0]))
    extra = sc.get("extra_supply") or {}
    counts = {c: int(needs.get(c, 0)) + int(extra.get(c, 0)) for c in COLORS}
    colors: List[str] = []
    k = 0
    while any(v > k for v in counts.values()):
        colors += [c for c in COLORS if counts[c] > k]
        k += 1
    n = len(colors)
    row_y = HALF_BOARD + 0.08 / frame.edge_m
    blocks = []
    for i, c in enumerate(colors):
        bx = (i - (n - 1) / 2.0) * 1.5
        x, y, _ = frame.to_world(bx, row_y)
        blocks.append({"key": f"s{i + 1}", "color": c, "x": round(x, 5), "y": round(y, 5),
                       "z": float(sc["surface_z_m"]), "yaw": round(yaw_world, 3), "home": [round(x, 5), round(y, 5)]})
    return blocks


runner_sim_supply_original = runner.sim_supply


def start_build(layout_path: str, mode: str, scenario: Optional[str] = None, config_path: Optional[str] = None,
                board_path: Optional[str] = None, surface_z: Optional[float] = None, keep_order: bool = False,
                root: Optional[Path] = None, force: bool = False) -> Tuple[Path, Dict[str, Any]]:
    """用 harness 的 start（同样的检查和记录格式），只换掉模拟取料区的摆法和运行目录。"""
    old = runner.sim_supply
    runner.sim_supply = spread_supply
    try:
        bdir, plan = runner.start_build(layout_path, mode, scenario=scenario, config_path=config_path,
                                        board_path=board_path, surface_z=surface_z, keep_order=keep_order,
                                        root=root or fast_root(), force=force)
    finally:
        runner.sim_supply = old
    b = Build(store.read_json(bdir / "build.json"))
    b.d["fast"] = {"version": 1, "grant": None, "placed_count": 0}
    store.write_json_atomic(bdir / "build.json", b.d)
    return bdir, plan


# ---------------- 官方流程 ----------------

INFLIGHT = "inflight.json"
# 认得出是官方流程（或模拟器）的进程：run_grab_flow.sh 会 exec 成 grab_flow.py，pid 不变
_OFFICIAL_MARKS = ("grab_flow", "fastbuild.simcam")


class TrackedFlow(OfficialFlow):
    """调官方流程时，把子进程的 pid 记进搭建目录的 inflight.json，正常返回（含超时）后删掉。

    官方进程是单独会话启动的（start_new_session）：fastbuild 被打断（比如智能体软件的命令超时把它杀了）
    时官方进程不会跟着停，而搭建的锁随 fastbuild 进程一起失效。下一条 fastbuild 命令打开搭建时
    看到这个文件还在，就知道"上一条官方命令的结果没记进账本"，见 check_inflight。"""

    def __init__(self, *a: Any, inflight: Optional[Path] = None, **kw: Any):
        self._inflight = inflight
        self._phase: Optional[str] = None
        self._lp = None
        super().__init__(*a, **kw)

    @property
    def last_proc(self):  # type: ignore[override]
        return self._lp

    @last_proc.setter
    def last_proc(self, proc) -> None:
        self._lp = proc
        if proc is not None and self._inflight is not None:
            store.write_json_atomic(self._inflight, {
                "pid": proc.pid, "phase": self._phase, "argv": [str(x) for x in (proc.args or [])][-6:],
                "at": store.now_text(), "t": time.time()})

    def run(self, phase: str, args=(), timeout_s: float = 300.0):  # type: ignore[override]
        self._phase = phase
        try:
            return super().run(phase, args, timeout_s)
        finally:
            # 正常返回（包括超时）都由 harness 自己处理：超时会锁住搭建并记下 pid
            if self._inflight is not None:
                try:
                    self._inflight.unlink()
                except OSError:
                    pass


def _proc_alive(pid: int) -> Optional[bool]:
    """进程还在不在（Windows 上也能判断，测试用）。不知道返回 None。"""
    if os.name == "posix":
        return store.pid_alive(pid)
    try:
        import ctypes
        k = ctypes.windll.kernel32  # type: ignore[attr-defined]
        h = k.OpenProcess(0x1000, False, int(pid))         # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return False
        code = ctypes.c_ulong()
        ok = k.GetExitCodeProcess(h, ctypes.byref(code))
        k.CloseHandle(h)
        return bool(ok) and code.value == 259               # STILL_ACTIVE
    except Exception:  # noqa: BLE001
        return None


def _looks_official(pid: int) -> Optional[bool]:
    """pid 还是不是那个官方进程（防 pid 被别的进程复用）。读不到 /proc 时返回 None（不知道）。"""
    try:
        raw = Path(f"/proc/{pid}/cmdline").read_bytes()
    except OSError:
        return None
    text = raw.replace(b"\0", b" ").decode("utf-8", "replace")
    return any(m in text for m in _OFFICIAL_MARKS)


def inflight_info(bdir: Path) -> Optional[Dict[str, Any]]:
    """inflight.json 的内容加上 alive（进程是否还在）；没有这个文件返回 None。"""
    p = Path(bdir) / INFLIGHT
    if not p.is_file():
        return None
    try:
        info = store.read_json(p)
    except Exception:  # noqa: BLE001
        info = {}
    pid = info.get("pid")
    alive: Optional[bool] = None
    if isinstance(pid, int):
        alive = _proc_alive(pid)
        if alive and _looks_official(pid) is False:
            alive = False
    info["alive"] = alive
    return info


def check_inflight(ctx: "FastCtx") -> None:
    """打开搭建时调用：上一条 fastbuild 命令在等官方进程时被打断了。

    不管那个官方进程还在不在跑，它的结果都没记进账本（比如官方已经抓起积木，账本还以为没抓）。
    所以一律锁住搭建（结果未知）：进程还在跑时 resolve 会拒绝，等它结束、B 到现场看过再解锁。"""
    bdir = ctx.session.build_dir
    info = inflight_info(bdir)
    if info is None:
        return
    phase = info.get("phase") or "?"
    pid = info.get("pid") if isinstance(info.get("pid"), int) else None
    state = {True: "还在运行", False: "已经结束", None: "不知道还在不在运行"}[info.get("alive")]
    if not ctx.build.blocked:
        A.block(ctx, f"上一条 fastbuild 命令在等官方 {phase}（pid {pid}，开始于 {info.get('at', '?')}）时被打断了，"
                     f"那个官方进程{state}，它的结果没记进账本。不要重发动作；先 status，"
                     f"等官方进程结束、B 到现场看清实际情况后 resolve",
                pid=pid if info.get("alive") is not False else None)
        ctx.session.event("inflight_found", **{k: info.get(k) for k in ("pid", "phase", "at", "alive")})
    try:
        (Path(bdir) / INFLIGHT).unlink()
    except OSError:
        pass


def official_for(build: Build, bdir: Path, fcfg: FastConfig) -> OfficialFlow:
    o = build.d["official"]
    if o["label"] == "sim":
        env = dict(os.environ)
        env["PYTHONPATH"] = str(REPO_ROOT) + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
        env["PYTHONIOENCODING"] = "utf-8"
        return TrackedFlow([sys.executable, "-m", "fastbuild.simcam", "--world", o["world"]], Path(o["state"]),
                           bdir / "calls", env=env, label="sim", inflight=bdir / INFLIGHT)
    env = dict(os.environ)
    settle = fcfg["fast.tri_settle_s"]
    if settle is not None:
        env["FAST_TRI_SETTLE_S"] = f"{float(settle):g}"
        env["PYTHONPATH"] = str(SITEPATCH) + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    else:
        env.pop("FAST_TRI_SETTLE_S", None)
    return TrackedFlow(o["command"], Path(o["state"]), bdir / "calls", env=env, label="live", inflight=bdir / INFLIGHT)


def skill_dir_of(build: Build) -> Optional[Path]:
    cmd = build.d["official"].get("command") or []
    if len(cmd) >= 2 and str(cmd[-1]).endswith("run_grab_flow.sh"):
        return Path(cmd[-1]).resolve().parent.parent
    return None


# ---------------- 打开 ----------------

def open_ctx(command: str, approver: Optional[Approver] = None, root: Optional[Path] = None,
             config_path: Optional[str] = None, fast_path: Optional[str] = None) -> FastCtx:
    s = Session.open(command, root=root or fast_root())
    try:
        b = s.build
        cfg: Config = load_config(config_path).with_overrides(b.d.get("config_overrides") or {})
        fcfg = load_fast(fast_path)
        layout = load_layout(s.build_dir / "layout.json")
        structure = Structure(layout.blocks, StructureParams.from_config(cfg))
        frame = None if not b.d.get("board") else BoardFrame.from_dict(b.d["board"])
        flow = official_for(b, s.build_dir, fcfg)
        sim = b.mode == "sim"
        if approver is None:
            approver = SimApprover() if sim else HumanApprover(float(cfg["approval.timeout_s"]))
        pb = None if sim else PhysBrain.from_env(fcfg["pb.timeout_s"], fcfg["pb.busy_wait_max_s"])
        projector = None
        if not sim:
            skill = skill_dir_of(b)
            tmo = float(fcfg["fast.projector_timeout_s"])
            projector = lambda arm, xyz: run_projector(skill, arm, xyz, tmo)  # noqa: E731
        pixels = Pixels(fcfg, s.build_dir / "vision", pb=pb, projector=projector, sim=sim)
        b.d.setdefault("fast", {"version": 1, "grant": None, "placed_count": 0})
        ctx = FastCtx(s, cfg, flow, approver, structure, frame, fcfg=fcfg, pixels=pixels)
        check_inflight(ctx)
        return ctx
    except Exception:
        s.close()
        raise


def read_only_ctx(root: Optional[Path] = None, config_path: Optional[str] = None):
    """status 用：不拿锁也能看。"""
    return runner.read_only_ctx(root=root or fast_root(), config_path=config_path)
