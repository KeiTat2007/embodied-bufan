"""测试用的小工具。"""
from __future__ import annotations

import os as _os
import tempfile as _tempfile

# 机器人锁默认在 ~/.team_robot_locks：测试一律放到临时目录，不碰真机用的锁
_os.environ.setdefault("TEAM_ROBOT_LOCK_DIR", _tempfile.mkdtemp(prefix="team_robot_locks_test_"))

from typing import Any, Dict, Iterable, Optional, Sequence, Tuple

from harness.config import load_config
from harness.layout import parse_layout
from harness.structure import Structure, StructureParams

HEADER = {
    "units": "cube-side",
    "origin": "board center at surface",
    "axes": ["right in default top view", "down in default top view", "up"],
    "angle": "clockwise from +x toward +y in degrees",
    "board": [5, 5],
}

# (id, x, y, layer, yaw, supports)
Spec = Tuple[str, float, float, int, int, Sequence[str]]


def v3(blocks: Iterable[Spec], name: Optional[str] = None, wide: bool = False) -> Dict[str, Any]:
    """wide=True：8×8 格式 block-lab/3-8x8；否则 5×5 的 block-lab/3。"""
    steps = []
    for n, (bid, x, y, layer, yaw, sup) in enumerate(blocks, start=1):
        steps.append({"step": n, "id": bid, "color": bid.split("-")[0], "center": [x, y, layer - 0.5],
                      "yawDeg": yaw, "layer": layer, "supports": list(sup)})
    d = {"format": "block-lab/3", **HEADER, "steps": steps}
    if wide:
        d.update(format="block-lab/3-8x8", board=[8, 8])
    if name:
        d["name"] = name
    return d


def cfg(**overrides):
    """默认参数文件 + 覆盖（键用下划线代替点，如 block__edge_mm=40）。"""
    c = load_config()
    return c.with_overrides({k.replace("__", "."): v for k, v in overrides.items()})


MEASURED = dict(block__edge_mm=40, gripper__finger_width_mm=20, gripper__finger_thickness_mm=8)


def structure(blocks: Iterable[Spec], **overrides) -> Structure:
    layout = parse_layout(v3(blocks, wide=True))   # 实体底板 8×8
    return Structure(layout.blocks, StructureParams.from_config(cfg(**overrides)))


def codes(issues) -> list:
    return [i.code for i in issues]
