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
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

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

def official_for(build: Build, bdir: Path, fcfg: FastConfig) -> OfficialFlow:
    o = build.d["official"]
    if o["label"] == "sim":
        env = dict(os.environ)
        env["PYTHONPATH"] = str(REPO_ROOT) + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
        env["PYTHONIOENCODING"] = "utf-8"
        return OfficialFlow([sys.executable, "-m", "fastbuild.simcam", "--world", o["world"]], Path(o["state"]),
                            bdir / "calls", env=env, label="sim")
    env = dict(os.environ)
    settle = fcfg["fast.tri_settle_s"]
    if settle is not None:
        env["FAST_TRI_SETTLE_S"] = f"{float(settle):g}"
        env["PYTHONPATH"] = str(SITEPATCH) + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    else:
        env.pop("FAST_TRI_SETTLE_S", None)
    return OfficialFlow(o["command"], Path(o["state"]), bdir / "calls", env=env, label="live")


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
        return FastCtx(s, cfg, flow, approver, structure, frame, fcfg=fcfg, pixels=pixels)
    except Exception:
        s.close()
        raise


def read_only_ctx(root: Optional[Path] = None, config_path: Optional[str] = None):
    """status 用：不拿锁也能看。"""
    return runner.read_only_ctx(root=root or fast_root(), config_path=config_path)
