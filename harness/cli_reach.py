"""`python -m harness.cli reach`：离线算放置可达表（调用官方运动学，不发任何指令）。

两种用法：
  有底板标定（board-fit 之后）：按 8×8 格子 × 层数算，取料点用板坐标给（默认底板左右两侧 6 个点）
    python3 -m harness.cli reach --board ~/.team_calib/board_frame.json --text
    python3 -m harness.cli reach --board <文件> --supply=-6,0 --supply=6,0 --layers 3 --out reach.json
  还没标定底板：在世界坐标里扫一片网格，用来决定底板和取料区摆在哪
    python3 -m harness.cli reach --world-grid=-0.30,0.30,-0.70,-0.30,0.04 --surface-z 0.4475 --edge-mm 40 \
        --supply-world=0.25,-0.42 --supply-world=-0.25,-0.42 --text

需要官方 lite-grasp（--skill，或环境变量 LITE_GRASP_PKG）和 pinocchio。主控上先 source 官方 tools/env.sh。
"""
from __future__ import annotations

import argparse
import dataclasses
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from . import board as board_mod
from . import envcheck, official, reach
from .config import ConfigError, load_config

EXIT_OK, EXIT_CHECK_FAILED, EXIT_INPUT = 0, 1, 2

# 没给取料点时的默认值（板坐标，单位边长）：底板左右边缘外 2 格，前、中、后各一个
DEFAULT_SUPPLY_BOARD = [(-6.0, -2.5), (-6.0, 0.0), (-6.0, 2.5), (6.0, -2.5), (6.0, 0.0), (6.0, 2.5)]


def _pair(text: str, what: str) -> Tuple[float, float]:
    try:
        a, b = (float(v) for v in text.split(","))
    except ValueError as exc:
        raise reach.ReachError(f"{what} 要写成 x,y（两个数，逗号隔开），现在是 {text!r}") from exc
    return a, b


def _search_urdf(skill: Path) -> Optional[Path]:
    """envcheck.find_urdf 要求工作区里有 install/；只拷了源码的机器（比如 Windows 克隆）就往上找 src/。"""
    for d in (skill, *skill.parents):
        if (d / "src").is_dir():
            for hit in sorted((d / "src").glob("**/lite_000_asm.urdf")):
                return hit
    return None


def _find_skill(arg: Optional[str]) -> Path:
    if arg:
        p = Path(arg).expanduser()
        if not (p / "lite_grasp_agent").is_dir():
            raise reach.ReachError(f"--skill {p} 下没有 lite_grasp_agent/（应指向官方 lite-grasp 目录）")
        return p
    p, tried = official.find_live_skill()
    if p is None:
        raise reach.ReachError("找不到官方 lite-grasp。找过：" + "；".join(tried) + "。用 --skill 指定")
    return p


def cmd_reach(args: argparse.Namespace) -> Tuple[int, Dict[str, Any]]:
    try:
        cfg = load_config(args.config)
    except ConfigError as exc:
        return EXIT_INPUT, {"ok": False, "error": f"参数文件 {exc.source} 有问题", "problems": exc.problems}
    try:
        frame = None
        if args.board:
            try:
                frame = board_mod.load_frame(args.board)
            except board_mod.BoardError as exc:
                raise reach.ReachError(f"底板标定文件读不了：{exc}") from exc
        if frame is None and not args.world_grid:
            raise reach.ReachError("要么给 --board（底板标定文件），要么给 --world-grid（世界坐标网格）")
        edge_mm = args.edge_mm or (frame.edge_m * 1000 if frame else None) or cfg["block.edge_mm"]
        if edge_mm is None:
            raise reach.ReachError("需要积木边长：--edge-mm，或 tuning.yaml 的 block.edge_mm")
        edge_m = edge_mm / 1000.0
        surface = args.surface_z if args.surface_z is not None else (frame.surface_z if frame else None)
        if surface is None:
            raise reach.ReachError("需要底板表面的世界 z：--surface-z，或底板标定里的 surface_z_m")
        if frame is not None and args.surface_z is not None:
            frame = dataclasses.replace(frame, surface_z=args.surface_z)
        if not (1 <= args.layers <= 6):
            raise reach.ReachError("--layers 应在 1–6 之间")
        # harness 调 place_block 时不传 --hover（官方默认 5 cm），--gap 取 placement.gap_mm
        hover = reach.HOVER_DEFAULT_M
        gap = cfg["placement.gap_mm"] / 1000.0

        if frame is not None:
            targets = reach.make_targets_board(frame, args.layers, board_mod.HALF_BOARD)
        else:
            parts = [float(v) for v in args.world_grid.split(",")]
            if len(parts) != 5:
                raise reach.ReachError("--world-grid 要写成 x0,x1,y0,y1,step（米）")
            targets = reach.make_targets_grid(*parts, surface_z=surface, edge_m=edge_m, layers=args.layers)

        supplies: List[Dict[str, Any]] = []
        axis = (frame.ex[0], frame.ex[1]) if frame is not None else (1.0, 0.0)
        board_pts = [_pair(s, "--supply") for s in (args.supply or [])]
        if board_pts and frame is None:
            raise reach.ReachError("--supply 是板坐标，要配 --board；没有底板标定时用 --supply-world")
        if frame is not None and not board_pts and not args.supply_world:
            board_pts = list(DEFAULT_SUPPLY_BOARD)
        for i, (bx, by) in enumerate(board_pts, 1):
            wx, wy, _ = frame.to_world(bx, by)
            supplies.append({"name": f"S{i}", "board": [bx, by], "world": [wx, wy], "axis": axis})
        for j, s in enumerate(args.supply_world or [], len(supplies) + 1):
            wx, wy = _pair(s, "--supply-world")
            supplies.append({"name": f"S{j}", "board": None, "world": [wx, wy], "axis": axis})

        skill = _find_skill(args.skill)
        urdf = Path(args.urdf).expanduser() if args.urdf else (envcheck.find_urdf(skill) or _search_urdf(skill))
        if urdf is None or not urdf.is_file():
            raise reach.ReachError("找不到官方 URDF（lite_000_asm.urdf）。用 --urdf 或环境变量 LITE_URDF 指定")
        kin = reach.OfficialKinematics(skill, urdf)
    except reach.ReachError as exc:
        return EXIT_INPUT, {"ok": False, "error": str(exc)}

    def progress(msg: str) -> None:
        print(msg, file=sys.stderr, flush=True)

    res = reach.compute(kin, targets, supplies, surface_z=surface, edge_m=edge_m, hover_m=hover, gap_m=gap,
                        include_canonical=not args.no_canonical, progress=progress)
    res.update(ok=True, skill=str(skill), urdf=str(urdf), cv2_stubbed=kin.stubbed_cv2,
               blocked_calls=kin.blocked, avoid=kin.avoid_note,
               board=None if frame is None else frame.to_dict(),
               note="只算运动学（官方 Kin），不含碰撞和动力学；够得到是必要条件，不是充分条件。")
    if args.out:
        Path(args.out).expanduser().write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
        res_short = dict(res)
        res_short["saved"] = str(Path(args.out).expanduser())
        return EXIT_OK, res_short
    return EXIT_OK, res


def register(sub: Any) -> None:
    p = sub.add_parser("reach", help="离线算放置可达表（官方运动学，不发指令）")
    p.add_argument("--config", help="参数文件，默认 config/tuning.yaml")
    p.add_argument("--board", help="底板标定文件（board-fit 的输出）")
    p.add_argument("--world-grid", help="没有底板标定时：x0,x1,y0,y1,step（米，世界坐标）")
    p.add_argument("--surface-z", type=float, help="底板表面的世界 z（米），覆盖标定里的值")
    p.add_argument("--edge-mm", type=float, help="积木边长（毫米）")
    p.add_argument("--layers", type=int, default=3, help="算到第几层（默认 3）")
    p.add_argument("--supply", action="append", help="取料点，板坐标 x,y（边长单位），可多次；默认底板左右各 3 个")
    p.add_argument("--supply-world", action="append", help="取料点，世界坐标 x,y（米），可多次")
    p.add_argument("--no-canonical", action="store_true", help="不算两条臂竖直顶抓的参照行")
    p.add_argument("--skill", help="官方 lite-grasp 目录（默认按 LITE_GRASP_PKG 和常见位置找）")
    p.add_argument("--urdf", help="官方 URDF（默认按官方 paths.py 的找法）")
    p.add_argument("--out", help="把完整结果写到这个 JSON 文件")
    p.add_argument("--text", action="store_true", help="打印给人看的格子图")
    p.set_defaults(func=cmd_reach)
