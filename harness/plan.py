"""把布局、参数、底板标定合在一起，生成搭建计划（plan 命令的输出）。

输出是一个 dict（会被打印成 JSON）：
- ok：没有 error。
- ready_for_robot：ok，且真机需要的实测数据都齐了（没有阻碍执行的 unknown）。
- order：放置顺序（可能被自动重排）。
- steps：每一步放哪块、在哪、什么角度、夹爪方向、高度够不够得到。
- issues：所有问题，按 error / warn / unknown / info 排序。
"""
from __future__ import annotations

import math
from typing import Any, Dict, List, Optional

from . import geometry
from .board import BoardFrame
from .config import Config
from .issues import SEVERITIES, Issue, count
from .layout import COLORS, Layout
from .structure import Structure, StructureParams

# 这些 unknown 不解决就不能上真机
SURFACE_Z_RANGE = (0.2, 1.5)      # 底板表面的世界 z（米）只做合理性检查：官方桌面默认 0.4425
BLOCKING_UNKNOWN = ("EDGE_UNKNOWN", "FINGERS_UNKNOWN", "BOARD_MISSING", "REACH_UNKNOWN")


def make_plan(layout: Layout, cfg: Config, board: Optional[BoardFrame] = None,
              surface_z: Optional[float] = None, keep_order: bool = False) -> Dict[str, Any]:
    params = StructureParams.from_config(cfg)
    st = Structure(layout.blocks, params)
    issues: List[Issue] = list(st.static_issues())
    res = st.decide_order(keep_order)
    issues.extend(res.issues)
    n = len(layout.blocks)

    edge_mm = cfg["block.edge_mm"]
    if n:
        if edge_mm is None:
            issues.append(Issue("unknown", "EDGE_UNKNOWN", "积木边长还没实测（block.edge_mm），换算成米和高度检查都做不了"))
        elif edge_mm + cfg["gripper.open_margin_mm"] > cfg["gripper.max_open_mm"]:
            issues.append(Issue("error", "BLOCK_TOO_BIG",
                                f"积木边长 {edge_mm:g} mm + 余量 {cfg['gripper.open_margin_mm']:g} mm "
                                f"超过夹爪最大开度 {cfg['gripper.max_open_mm']:g} mm，官方流程抓不了"))
        if params.finger_zone() is None:
            issues.append(Issue("unknown", "FINGERS_UNKNOWN",
                                "夹爪手指尺寸或积木边长还没实测，放置时手指有没有空间没法判断"))
        if board is None:
            issues.append(Issue("unknown", "BOARD_MISSING",
                                "没有底板标定（board_frame.json），只能给出底板坐标，给不出机器人坐标"))

    edge_m: Optional[float] = None
    if board is not None:
        edge_m = board.edge_m
        if edge_mm is not None and abs(board.edge_m * 1000 - edge_mm) > 0.5:
            issues.append(Issue("warn", "EDGE_MISMATCH",
                                f"底板标定时用的边长 {board.edge_m * 1000:.1f} mm 和参数文件里的 {edge_mm:g} mm 不一致；"
                                f"按底板标定的算，确认后重做 board-fit"))
    elif edge_mm is not None:
        edge_m = edge_mm / 1000.0
    z_surface = surface_z if surface_z is not None else (board.surface_z if board is not None else None)
    if z_surface is not None and not (isinstance(z_surface, (int, float)) and not isinstance(z_surface, bool)
                                      and math.isfinite(z_surface) and SURFACE_Z_RANGE[0] <= z_surface <= SURFACE_Z_RANGE[1]):
        issues.append(Issue("error", "SURFACE_Z_BAD",
                            f"底板表面高度 {z_surface!r} 不是 {SURFACE_Z_RANGE[0]}–{SURFACE_Z_RANGE[1]} m 之间的有限数，"
                            f"不能用来算放置高度"))
        z_surface = None

    reach_known = edge_m is not None and z_surface is not None
    if n and not reach_known:
        issues.append(Issue("unknown", "REACH_UNKNOWN",
                            "缺底板表面高度或积木边长，高度够不够得到没法判断"))

    steps_out = []
    for rep in res.steps:
        b = rep.block
        yaw_eq = geometry.yaw_equivalent(b.yaw_deg)
        item: Dict[str, Any] = {
            "order": rep.index,
            "layout_step": b.step,
            "id": b.id,
            "color": b.color,
            "layer": b.layer,
            "center": [round(b.x, 4), round(b.y, 4), b.z],
            "yaw_deg": b.yaw_deg,
            "yaw_equiv_deg": round(yaw_eq, 2),
            "rotate": abs(yaw_eq) > params.yaw_ignore_deg + 1e-9,
            "kinds": st.kinds(b),
            "supports": list(b.supports),
            "fingers": [f.to_dict() for f in rep.fingers],
            "world": None,
            "z_base_m": None,
            "transport_min_tip_z_m": None,
            "reach": "unknown",
            "codes": list(rep.codes),
        }
        if board is not None:
            wx, wy, _ = board.to_world(b.x, b.y)
            item["world"] = {"x_m": round(wx, 4), "y_m": round(wy, 4),
                             "yaw_deg": round(board.yaw_to_world(b.yaw_deg), 2)}
        if reach_known:
            z_base = z_surface + (b.layer - 1) * edge_m          # 下方顶面：第 1 层是底板表面
            tip_min = z_base + cfg["reach.grip_offset_ratio"] * edge_m + cfg["reach.transport_clear_m"]
            item["z_base_m"] = round(z_base, 4)
            item["transport_min_tip_z_m"] = round(tip_min, 4)
            if tip_min > cfg["reach.max_tip_z_m"]:
                item["reach"] = "too_high"
                item["codes"].append("TOO_HIGH")
                issues.append(Issue("error", "TOO_HIGH",
                                    f"第 {rep.index} 个放 {b.id}（第 {b.layer} 层）：转运时末端至少要到 {tip_min:.3f} m，"
                                    f"超过能稳定到达的 {cfg['reach.max_tip_z_m']:.2f} m",
                                    step=b.step, ids=(b.id,),
                                    detail={"tip_min_m": round(tip_min, 4), "limit_m": cfg["reach.max_tip_z_m"]}))
            else:
                item["reach"] = "ok"
        steps_out.append(item)

    order_rank = {s: i for i, s in enumerate(SEVERITIES)}
    issues.sort(key=lambda i: (order_rank[i.severity], i.step if i.step is not None else 0))
    errors = count(issues, "error")
    blocking = sorted({i.code for i in issues if i.severity == "unknown" and i.code in BLOCKING_UNKNOWN})
    sec = cfg["timing.seconds_per_block"]
    return {
        "ok": errors == 0,
        "ready_for_robot": errors == 0 and not blocking,
        "blocking_unknowns": blocking,
        "layout": {"format": layout.format, "name": layout.name, "n_blocks": n,
                   "needs": {c: layout.needs()[c] for c in COLORS}},
        "order": {"source": res.source, "ids": res.order},
        "steps": steps_out,
        "summary": {
            "errors": errors,
            "warnings": count(issues, "warn"),
            "unknown": count(issues, "unknown"),
            "max_layer": max((b.layer for b in layout.blocks), default=0),
            "rotate_ids": [s["id"] for s in steps_out if s["rotate"]],
            "bridge_ids": [s["id"] for s in steps_out if "bridge" in s["kinds"]],
            "estimated_seconds": None if sec is None else round(sec * n),
        },
        "issues": [i.to_dict() for i in issues],
        "inputs": {"config": cfg.source, "edge_mm": edge_mm,
                   "board": None if board is None else board.meta.get("path", "loaded"),
                   "surface_z_m": z_surface},
    }
