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
    cfg_digest: Optional[str] = None        # 这次搭建生效参数（harness + fastbuild）的摘要，放行要和它对得上
    yaw_flow: Optional["YawFlow"] = None    # 转腕放置的入口（同一个官方状态文件和闸门）；None = 用不了
    yaw_problem: Optional[str] = None       # 用不了转腕放置的原因

    def save(self) -> None:
        """账本落盘。落盘之后，之前调官方流程留下的"正在调用"标记才可以清掉（结果已经记进账本）。"""
        super().save()
        committed = getattr(self.flow, "committed", None)
        if committed is not None:
            committed()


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
                root: Optional[Path] = None, force: bool = False, fast_path: Optional[str] = None
                ) -> Tuple[Path, Dict[str, Any]]:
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
    f = load_fast(fast_path)
    b.d["fast"] = {"version": 1, "grant": None, "placed_count": 0, "running": None,
                   "config_snapshot": snapshot_fast(f)}
    b.d["yaw_place"] = yaw_flow_for(b, bdir, f)[0] is not None
    store.write_json_atomic(bdir / "build.json", b.d)
    return bdir, plan


def snapshot_fast(f: FastConfig) -> Dict[str, Any]:
    vals = f.as_dict()
    return {"source": f.source, "values": vals, "phrases": dict(f.phrases),
            "digest": runner.config_digest(vals, f.phrases)}


def fast_config_for_build(ctx_build: Build, fast_path: Optional[str] = None) -> Tuple[FastConfig, List[str]]:
    """这次搭建的 fastbuild 参数：默认是 start 时的快照。显式给了 --fast-config（或设了 FASTBUILD_CONFIG）
    且和快照不同：fastbuild 参数只影响视觉和放行合并，不影响计划，所以接受，但更新快照、收回放行（返回改了哪些项）。"""
    from .config import ENV_FAST, SPEC_BY_KEY
    fd = ctx_build.d.setdefault("fast", {"version": 1, "grant": None, "placed_count": 0})
    snap = fd.get("config_snapshot")
    if not snap:
        f = load_fast(fast_path)
        fd["config_snapshot"] = snapshot_fast(f)
        return f, []
    vals = {k: v for k, v in snap["values"].items() if k in SPEC_BY_KEY}
    missing = [k for k in SPEC_BY_KEY if k not in vals]
    if missing:
        cur = load_fast(fast_path).as_dict()
        vals.update({k: cur[k] for k in missing})
    base = FastConfig(vals, f"{snap.get('source')}（start 时的快照）", snap.get("phrases"))
    if not (fast_path or os.environ.get(ENV_FAST)):
        return base, []
    now = load_fast(fast_path)
    changed = sorted(k for k in SPEC_BY_KEY if now[k] != base[k])
    if now.phrases != base.phrases:
        changed.append("phrases")
    if not changed:
        return base, []
    fd["config_snapshot"] = snapshot_fast(now)
    return now, changed


# ---------------- 官方流程 ----------------

INFLIGHT = store.INFLIGHT_FILE
# 认得出是官方流程（或模拟器）的进程：run_grab_flow.sh 会 exec 成 grab_flow.py，pid 不变
_OFFICIAL_MARKS = ("grab_flow", "fastbuild.simcam", "fastbuild.yawplace")


class TrackedFlow(OfficialFlow):
    """调官方流程时在搭建目录的 inflight.json 里记"正在调用、结果还没记进账本"。

    - 启动子进程**之前**就写下这次调用（步骤、命令行），启动后补上 pid；
    - 子进程返回后**不删**：要等调用方把结果记进账本（ctx.save()）或命令正常结束，才由 committed() 删；
    - 同一条命令里连着调了几次、中间没落盘，就都留在 calls 里。

    官方进程是单独会话启动的（start_new_session）：fastbuild 在等它、或拿到结果还没落盘时被打断
    （比如智能体软件的命令超时把它杀了），官方进程不会跟着停，搭建锁却随 fastbuild 进程失效。
    下一条 fastbuild 命令打开搭建时看到这个文件还在，就知道"有官方调用的结果没记进账本"，见 check_inflight。"""

    def __init__(self, *a: Any, inflight: Optional[Path] = None, **kw: Any):
        self._inflight = inflight
        super().__init__(*a, **kw)

    def _calls(self) -> List[Dict[str, Any]]:
        if self._inflight is None or not self._inflight.is_file():
            return []
        try:
            d = store.read_json(self._inflight)
        except store.StoreError:
            return []
        calls = d.get("calls")
        if isinstance(calls, list):
            return [c for c in calls if isinstance(c, dict)]
        return [d] if d.get("phase") else []

    def _write(self, calls: List[Dict[str, Any]]) -> None:
        assert self._inflight is not None
        if not calls:
            self.committed()
            return
        last = calls[-1]
        store.write_json_atomic(self._inflight, {**{k: last.get(k) for k in ("pid", "phase", "argv", "at", "t")},
                                                 "calls": calls})

    def _before_start(self, phase: str, argv) -> None:
        if self._inflight is None:
            return
        calls = self._calls()
        calls.append({"pid": None, "phase": phase, "argv": [str(x) for x in argv][-6:], "at": store.now_text(),
                      "t": time.time()})
        self._write(calls)

    def _after_start(self, proc) -> None:
        if self._inflight is None:
            return
        calls = self._calls() or [{"phase": None, "argv": [], "at": store.now_text(), "t": time.time()}]
        calls[-1]["pid"] = proc.pid
        self._write(calls)

    def _start_failed(self) -> None:
        if self._inflight is None:
            return
        calls = self._calls()
        if calls:
            calls.pop()
        self._write(calls)

    def committed(self) -> None:
        """调用的结果已经记进账本：清掉标记。"""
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
    phases = [str(c.get("phase")) for c in info.get("calls") or []] or [phase]
    if not ctx.build.blocked:
        A.block(ctx, f"上一条 fastbuild 命令调用官方 {'、'.join(phases)} 后被打断了（最后一个 pid {pid}，"
                     f"开始于 {info.get('at', '?')}），那个官方进程{state}，结果没记进账本。不要重发动作；先 status，"
                     f"等官方进程结束、B 到现场看清实际情况后 resolve",
                pid=pid if info.get("alive") is not False else None)
        ctx.session.event("inflight_found", **{k: info.get(k) for k in ("pid", "phase", "at", "alive")},
                          phases=phases)
    else:
        ctx.save()      # 已经锁住：block 里记下的东西不动，只是标记已经并进锁里了
    # 先锁住、落盘（上面），再收回放行：顺序反过来的话，收回放行时的落盘会先把标记清掉
    revoke_grant(ctx, "上一条命令在调用官方流程时被打断")


def revoke_grant(ctx: "FastCtx", why: str) -> None:
    """收回自动搭建的放行（下次 auto 要 B 重新放行）。"""
    f = ctx.build.d.setdefault("fast", {"version": 1, "grant": None, "placed_count": 0})
    if f.get("grant"):
        f["grant"] = None
        ctx.session.event("grant_revoked", why=why, t=round(time.time(), 3))
        ctx.save()


def check_interrupted(ctx: "FastCtx") -> None:
    """上一条命令没有正常结束（被杀、异常），就算没在调官方流程，放行也收回。"""
    f = ctx.build.d.setdefault("fast", {"version": 1, "grant": None, "placed_count": 0})
    prev = f.get("running")
    if prev:
        ctx.session.event("interrupted_command", previous=prev)
        revoke_grant(ctx, f"上一条命令 {prev.get('command')} 没有正常结束")
    f["running"] = {"command": ctx.session.command, "pid": os.getpid(), "at": store.now_text()}
    ctx.save()


def finish_ctx(ctx: "FastCtx", keep_grant: bool = True, why: str = "") -> None:
    """命令正常结束：按需收回放行、清掉"正在运行"、把账本落盘（同时清掉已经记进账本的调用标记），放锁。"""
    try:
        if not keep_grant:
            revoke_grant(ctx, why or f"{ctx.session.command} 之后")
        f = ctx.build.d.setdefault("fast", {})
        f["running"] = None
        ctx.save()
    finally:
        ctx.session.close()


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


YAW_NO_MOTION_EXIT = 8        # fastbuild.yawplace：角度做不到，一步没动、没写官方状态
YAW_SCRIPT = Path(__file__).resolve().parent / "run_yawplace.sh"


class YawFlow(TrackedFlow):
    """转腕放置的入口：命令行和官方 place_block 一样（多了 --yaw 等），写的是同一个 .grab_state.json。

    多认一个退出码 8：算出来转不过去，一步没动、没记录 → refused（官方仍认手里这块积木）。
    last_unreachable 留着那次的主结果（原因、建议取料区先转多少度）。"""

    def __init__(self, *a: Any, **kw: Any):
        super().__init__(*a, **kw)
        self.last_unreachable: Optional[Dict[str, Any]] = None

    def run(self, phase: str, args=(), timeout_s: float = 300.0):
        self.last_unreachable = None
        out = super().run(phase, args, timeout_s)
        if out.status == "refused" and out.exit_code == YAW_NO_MOTION_EXIT:
            self.last_unreachable = next((m for m in out.messages if m.get("no_motion")), {})
        return out

    def _classify(self, phase, recording, motion, rc, timed_out, changed, flow1, msgs, dur, timeout_s, err_path,
                  **kw):
        if rc == YAW_NO_MOTION_EXIT and not timed_out and not changed:
            m = next((m for m in msgs if m.get("no_motion") and m.get("ok") is False), None)
            if m is not None:
                return "refused", f"转腕放置没有执行（一步没动）：{m.get('reason') or '做不到'}", None
        return OfficialFlow._classify(phase, recording, motion, rc, timed_out, changed, flow1, msgs, dur, timeout_s,
                                      err_path, **kw)


def yaw_flow_for(build: Build, bdir: Path, fcfg: FastConfig) -> Tuple[Optional[YawFlow], Optional[str]]:
    """转腕放置的入口；用不了时返回 (None, 原因)。"""
    if int(fcfg["yaw.mode"]) == 0:
        return None, "fastbuild.yaml 的 yaw.mode 是 0（不用转腕放置）"
    o = build.d["official"]
    if o["label"] == "sim":
        env = dict(os.environ)
        env["PYTHONPATH"] = str(REPO_ROOT) + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
        env["PYTHONIOENCODING"] = "utf-8"
        return YawFlow([sys.executable, "-m", "fastbuild.simcam", "--world", o["world"]], Path(o["state"]),
                       bdir / "calls", env=env, label="sim", inflight=bdir / INFLIGHT), None
    skill = skill_dir_of(build)
    if skill is None:
        return None, "搭建记录里的官方命令不是 run_grab_flow.sh，找不到官方 lite-grasp 目录"
    if not YAW_SCRIPT.is_file():
        return None, f"缺少 {YAW_SCRIPT}"
    env = dict(os.environ)
    env["LITE_GRASP_PKG"] = str(skill)
    env["LITE_FLOW_STATE"] = str(o["state"])      # 和官方调用写同一个状态文件
    return YawFlow(["bash", str(YAW_SCRIPT)], Path(o["state"]), bdir / "calls", env=env, label="live-yaw",
                   inflight=bdir / INFLIGHT), None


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
        s.add_lock(store.RobotLock(b.d["official"]["state"]))
        cfg: Config = runner.config_for_build(b, config_path)
        fcfg, fchanged = fast_config_for_build(b, fast_path)
        layout = load_layout(s.build_dir / "layout.json")
        structure = Structure(layout.blocks, StructureParams.from_config(cfg))
        frame = None if not b.d.get("board") else BoardFrame.from_dict(b.d["board"])
        flow = official_for(b, s.build_dir, fcfg)
        yflow, yproblem = yaw_flow_for(b, s.build_dir, fcfg)
        b.d["yaw_place"] = yflow is not None       # 账本规则（要转角的块能不能抓、能不能放）按它判断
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
        digest = runner.config_digest({"harness": cfg.as_dict(),
                                       "fast": (b.d["fast"].get("config_snapshot") or {}).get("digest")})
        ctx = FastCtx(s, cfg, flow, approver, structure, frame, fcfg=fcfg, pixels=pixels, cfg_digest=digest,
                      yaw_flow=yflow, yaw_problem=yproblem)
        check_inflight(ctx)
        if fchanged:
            s.event("config_changed", keys=fchanged, source=fcfg.source)
            revoke_grant(ctx, f"fastbuild 参数改了：{', '.join(fchanged)}")
        check_interrupted(ctx)
        return ctx
    except Exception:
        s.close()
        raise


def read_only_ctx(root: Optional[Path] = None, config_path: Optional[str] = None):
    """status 用：不拿锁也能看。"""
    return runner.read_only_ctx(root=root or fast_root(), config_path=config_path)
