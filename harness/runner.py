"""开始一次搭建（start），以及每条命令打开搭建、准备上下文。

两种模式，start 时二选一，之后不能换：

- sim（replay）：不连真机。官方流程换成 harness.simflow，世界由场景文件（或默认场景）生成；
  放行自动给；框和像素点由模拟器给。用来让大模型完整走一遍、并注入故障。
- live：主控电脑（Ubuntu）上调真的官方 run_grab_flow.sh。必须显式加 --live，
  而且 plan 必须 ready_for_robot（实测数据、底板标定都齐）。放行由 B 在弹窗里点。

模拟场景文件（team-sim-scenario/1，字段都可省略，省略就用默认值）：

    {"format": "team-sim-scenario/1",
     "edge_mm": 40, "finger_width_mm": 20, "finger_thickness_mm": 8, "surface_z_m": 0.53,
     "board": {"origin_xy_m": [0.0, -0.35], "angle_deg": 0},
     "supply": [{"color": "red", "xy_m": [0.1, -0.10], "yaw_deg": 0}, ...],   // 省略 = 按布局需要自动摆一排
     "extra_supply": {"red": 1},          // 自动摆时每色多放几块（干扰）
     "faults": [{"phase": "grasp", "nth": 1, "effect": "empty"}],
     "seed": 1, "head_bias_m": [0.05, 0.0], "place_noise_mm": 2.0}

模拟里的数值（手指尺寸等）只用于模拟，不是实测值。
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import shutil
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from . import simflow, store
from .actions import Ctx
from .approval import Approver, HumanApprover, SimApprover
from .board import BoardFrame, BoardError, default_frame_path, load_frame
from .config import ENV_TUNING, Config, ConfigError, load_config
from .layout import COLORS, HALF_BOARD, load_layout
from .ledger import Build, Session, make_build
from .official import OfficialError, OfficialFlow
from .plan import make_plan
from .structure import Structure, StructureParams

SCENARIO_FORMAT = "team-sim-scenario/1"
REPO_ROOT = Path(__file__).resolve().parent.parent
SIM_DEFAULTS = {"edge_mm": 40.0, "finger_width_mm": 20.0, "finger_thickness_mm": 8.0, "surface_z_m": 0.53,
                "board": {"origin_xy_m": [0.0, -0.35], "angle_deg": 0.0}, "seed": 1,
                "head_bias_m": [0.05, 0.0], "place_noise_mm": 2.0, "place_yaw_noise_deg": 1.5}


class StartError(Exception):
    """start 不能进行。problems 是逐条原因。"""

    def __init__(self, message: str, **detail: Any):
        self.detail = detail
        super().__init__(message)


# ---------------- 模拟场景 ----------------

def sim_frame(sc: Dict[str, Any]) -> BoardFrame:
    a = math.radians(float(sc["board"].get("angle_deg", 0.0)))
    ox, oy = sc["board"]["origin_xy_m"]
    ex = (math.cos(a), math.sin(a))
    ey = (math.sin(a), -math.cos(a))          # 保持网页的手性：cross(ex, ey) = -1
    return BoardFrame((float(ox), float(oy)), ex, ey, sc["edge_mm"] / 1000.0, float(sc["surface_z_m"]),
                      {"source": "sim"})


def load_scenario(path: Optional[str]) -> Dict[str, Any]:
    sc: Dict[str, Any] = {k: (dict(v) if isinstance(v, dict) else v) for k, v in SIM_DEFAULTS.items()}
    if path:
        data = store.read_json(Path(path))
        if not isinstance(data, dict) or data.get("format") != SCENARIO_FORMAT:
            raise StartError(f"{path} 不是 {SCENARIO_FORMAT} 格式的模拟场景")
        for k, v in data.items():
            if k == "board" and isinstance(v, dict):
                sc["board"].update(v)
            elif k != "format":
                sc[k] = v
    if not (20 <= float(sc["edge_mm"]) <= 72):
        raise StartError("模拟场景的 edge_mm 应在 20–72 之间")
    return sc


def sim_supply(sc: Dict[str, Any], frame: BoardFrame, needs: Dict[str, int]) -> List[Dict[str, Any]]:
    """取料区：场景给了就用场景的；没给就按需要在底板 +Y 一侧外面摆一排（边和格子线平行）。"""
    yaw_world = math.degrees(math.atan2(frame.ex[1], frame.ex[0]))
    blocks = []
    if sc.get("supply"):
        for i, s in enumerate(sc["supply"]):
            if s.get("color") not in COLORS:
                raise StartError(f"模拟场景 supply[{i}].color 不对")
            x, y = s["xy_m"]
            blocks.append({"key": f"s{i + 1}", "color": s["color"], "x": float(x), "y": float(y),
                           "z": float(sc["surface_z_m"]), "yaw": float(s.get("yaw_deg", yaw_world)),
                           "home": [float(x), float(y)]})
        return blocks
    colors: List[str] = []
    extra = sc.get("extra_supply") or {}
    for c in COLORS:
        colors += [c] * (int(needs.get(c, 0)) + int(extra.get(c, 0)))
    n = len(colors)
    row_y = HALF_BOARD + 0.08 / frame.edge_m           # 底板 +Y 边外 8 cm（底板坐标，单位是边长）
    for i, c in enumerate(colors):
        bx = (i - (n - 1) / 2.0) * 1.5
        x, y, _ = frame.to_world(bx, row_y)
        blocks.append({"key": f"s{i + 1}", "color": c, "x": round(x, 5), "y": round(y, 5),
                       "z": float(sc["surface_z_m"]), "yaw": round(yaw_world, 3),
                       "home": [round(x, 5), round(y, 5)]})
    return blocks


# ---------------- start ----------------

def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def check_can_switch(r: Path, force: bool) -> None:
    """切换 CURRENT 之前：旧搭建不能有正在跑的命令、没记进账本的官方调用；真机的旧搭建不能有未决动作。"""
    cur = store.current_build_id(r)
    if not cur or not (r / cur / "build.json").is_file():
        return
    odir = r / cur
    other = store.lock_held_by_other(odir)
    if other is not None:
        raise StartError(f"当前搭建 {cur} 有命令正在运行（{other.get('command', '?')}，pid {other.get('pid', '?')}）。"
                         f"等它结束再 start；--force 也不能跳过这一条。")
    if (odir / store.INFLIGHT_FILE).is_file():
        raise StartError(f"当前搭建 {cur} 有一次官方调用的结果还没记进账本（{store.INFLIGHT_FILE}）。"
                         f"先对它运行 status，再由 B 核实后 resolve；--force 也不能跳过这一条。")
    try:
        old = Build(store.read_json(odir / "build.json"))
    except store.StoreError:
        return
    pending = old.holding or old.action or old.blocked
    if not pending:
        return
    if old.mode == "live":
        raise StartError(f"当前搭建 {cur}（真机）还没收尾（手里有积木、动作做到一半或被锁住）。真机的状态是共用的，"
                         f"新建搭建不能替它解除；先在它里面处理完（resolve / place / down）。")
    if not force:
        raise StartError(f"当前搭建 {cur} 还没收尾（手里有积木、动作做到一半或被锁住）。先处理完它；"
                         f"确定要丢下它重新开始（只限模拟），加 --force。")


# ---------------- 参数快照 ----------------

def config_digest(values: Dict[str, Any], extra: Any = None) -> str:
    text = json.dumps({"v": values, "x": extra}, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def snapshot_config(cfg: Config) -> Dict[str, Any]:
    vals = cfg.as_dict()
    return {"source": cfg.source, "values": vals, "digest": config_digest(vals)}


def config_for_build(b: Build, config_path: Optional[str] = None) -> Config:
    """这次搭建用的参数：默认就是 start 时的快照（之后改了参数文件或环境变量也不影响）。
    显式给了 --config（或设了 HARNESS_TUNING）且和快照不同，就拒绝：结构、可达、放行都是按快照算的，
    要用新参数请收尾后重新 start。旧的搭建记录没有快照时，照旧读参数文件。"""
    overrides = b.d.get("config_overrides") or {}
    snap = b.d.get("config_snapshot")
    if not snap:
        return load_config(config_path).with_overrides(overrides)
    vals = dict(snap["values"])
    from .config import SPEC_BY_KEY
    missing = [k for k in SPEC_BY_KEY if k not in vals]
    if missing:      # 代码更新后新加的参数：快照里没有，只能读文件
        cur = load_config(config_path).as_dict()
        vals.update({k: cur[k] for k in missing})
    vals = {k: v for k, v in vals.items() if k in SPEC_BY_KEY}
    base = Config(vals, f"{snap.get('source')}（start 时的快照）")
    if config_path or os.environ.get(ENV_TUNING):
        now = load_config(config_path)
        changed = sorted(k for k in SPEC_BY_KEY if k in snap["values"] and now[k] != snap["values"][k])
        if changed:
            raise ConfigError(now.source, [f"参数和这次搭建 start 时的快照不一样：{', '.join(changed)}。"
                                           f"计划、放行和动作检查都按快照算过；要用新参数，先把这次搭建收尾，再重新 start"])
    return base.with_overrides(overrides)


def start_build(layout_path: str, mode: str, scenario: Optional[str] = None, config_path: Optional[str] = None,
                board_path: Optional[str] = None, surface_z: Optional[float] = None, keep_order: bool = False,
                root: Optional[Path] = None, force: bool = False, skill_dir: Optional[Path] = None
                ) -> Tuple[Path, Dict[str, Any]]:
    """新建一次搭建，设为当前搭建。返回 (搭建目录, 计划)。"""
    if mode not in ("sim", "live"):
        raise StartError("模式只能是 sim 或 live")
    r = root or store.run_root()
    check_can_switch(r, force)
    lp = Path(layout_path)
    layout = load_layout(lp)
    cfg = load_config(config_path)
    overrides: Dict[str, Any] = {}
    sc: Optional[Dict[str, Any]] = None
    frame: Optional[BoardFrame]
    if mode == "sim":
        sc = load_scenario(scenario)
        overrides = {"block.edge_mm": float(sc["edge_mm"]), "gripper.finger_width_mm": float(sc["finger_width_mm"]),
                     "gripper.finger_thickness_mm": float(sc["finger_thickness_mm"])}
        cfg = cfg.with_overrides(overrides)
        frame = sim_frame(sc)
    else:
        if os.name != "posix":
            raise StartError("真机模式只能在主控电脑（Ubuntu）上开。Windows 上用 --sim。")
        try:
            frame = load_frame(Path(board_path) if board_path else default_frame_path())
        except BoardError as exc:
            raise StartError(f"真机模式需要底板标定：{exc}") from exc
    plan = make_plan(layout, cfg, board=frame, surface_z=surface_z, keep_order=keep_order)
    if not plan["ok"]:
        raise StartError("布局检查有错误，不能开始。先用 plan 看问题并改布局。", plan=plan)
    if mode == "live" and not plan["ready_for_robot"]:
        raise StartError(f"真机还缺实测数据：{', '.join(plan['blocking_unknowns'])}。补齐后再开始。", plan=plan)
    if mode == "sim" and plan["ready_for_robot"] is False:
        # 模拟用场景里的数值，理论上都齐；不齐说明场景有问题
        raise StartError(f"模拟场景缺数据：{', '.join(plan['blocking_unknowns'])}", plan=plan)
    bid = store.new_build_id()
    bdir = r / bid
    k = 1
    while bdir.exists():
        k += 1
        bdir = r / f"{bid}_{k}"
    bid = bdir.name
    bdir.mkdir(parents=True)
    shutil.copyfile(lp, bdir / "layout.json")          # 拷一份：之后改原文件不影响这次搭建
    sim_info = None
    if mode == "sim":
        assert sc is not None and frame is not None
        sdir = bdir / "sim"
        sdir.mkdir()
        world = simflow.make_world(frame.edge_m, float(sc["surface_z_m"]),
                                   sim_supply(sc, frame, plan["layout"]["needs"]),
                                   camera_center_xy=frame.origin, faults=sc.get("faults") or [],
                                   seed=int(sc.get("seed", 1)), head_bias_m=sc["head_bias_m"],
                                   place_noise_mm=float(sc["place_noise_mm"]),
                                   place_yaw_noise_deg=float(sc.get("place_yaw_noise_deg", 1.5)))
        wpath = sdir / "sim_world.json"
        simflow.save_world(wpath, world)
        sim_info = {"world": str(wpath), "scenario": scenario, "scenario_values": sc}
        official = {"label": "sim", "world": str(wpath), "state": str(sdir / ".grab_state.json")}
    else:
        try:
            of = OfficialFlow.live(bdir / "calls", skill_dir)
        except OfficialError as exc:
            shutil.rmtree(bdir, ignore_errors=True)
            raise StartError(str(exc)) from exc
        official = {"label": "live", "command": of.argv_prefix, "state": str(of.state_path)}
    data = make_build(bid, mode, layout, str(lp.resolve()), _sha256(lp), plan, overrides,
                      None if frame is None else frame.to_dict(), official, sim_info,
                      float(cfg["layout.yaw_ignore_deg"]))
    data["config_snapshot"] = snapshot_config(load_config(config_path))
    store.write_json_atomic(bdir / "build.json", data)
    store.append_jsonl(bdir / "events.jsonl", {"at": store.now_text(), "command": "start", "kind": "started",
                                               "mode": mode, "layout": str(lp)})
    store.set_current_build(bid, r)
    return bdir, plan


# ---------------- 打开 ----------------

def official_for(build: Build, bdir: Path) -> OfficialFlow:
    o = build.d["official"]
    if o["label"] == "sim":
        env = dict(os.environ)
        env["PYTHONPATH"] = str(REPO_ROOT) + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
        env["PYTHONIOENCODING"] = "utf-8"
        return OfficialFlow([sys.executable, "-m", "harness.simflow", "--world", o["world"]], Path(o["state"]),
                            bdir / "calls", env=env, label="sim")
    return OfficialFlow(o["command"], Path(o["state"]), bdir / "calls", label="live")


def open_ctx(command: str, approver: Optional[Approver] = None, root: Optional[Path] = None,
             config_path: Optional[str] = None, robot_lock: bool = True) -> Ctx:
    s = Session.open(command, root=root)
    try:
        b = s.build
        if robot_lock:
            s.add_lock(store.RobotLock(b.d["official"]["state"]))
        cfg: Config = config_for_build(b, config_path)
        layout = load_layout(s.build_dir / "layout.json")
        structure = Structure(layout.blocks, StructureParams.from_config(cfg))
        frame = None if not b.d.get("board") else BoardFrame.from_dict(b.d["board"])
        flow = official_for(b, s.build_dir)
        if approver is None:
            approver = SimApprover() if b.mode == "sim" else HumanApprover(float(cfg["approval.timeout_s"]))
        return Ctx(s, cfg, flow, approver, structure, frame)
    except Exception:
        s.close()
        raise


def read_only_ctx(root: Optional[Path] = None, config_path: Optional[str] = None) -> Tuple[Ctx, bool]:
    """status 用：不拿锁也能看（另一条命令正在跑时也能查）。返回 (ctx, 是否拿到了锁)。"""
    try:
        return open_ctx("status", root=root, config_path=config_path, robot_lock=False), True
    except store.StoreError as exc:
        if "另一个 harness 命令正在运行" not in str(exc):
            raise
    r = root or store.run_root()
    bid = store.current_build_id(r)
    bdir = r / str(bid)
    build = Build(store.read_json(bdir / "build.json"))
    lock = store.BuildLock(bdir)          # 没拿到，不会释放别人的锁
    s = Session(bdir, build, lock, "status")
    cfg = config_for_build(build, config_path)
    layout = load_layout(bdir / "layout.json")
    structure = Structure(layout.blocks, StructureParams.from_config(cfg))
    frame = None if not build.d.get("board") else BoardFrame.from_dict(build.d["board"])
    return Ctx(s, cfg, official_for(build, bdir), SimApprover(), structure, frame), False
