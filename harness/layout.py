"""读取布局文件（block-lab/3-8x8、block-lab/3，兼容 block-lab/2），检查格式，转成统一的 Block 列表。

这里只管"文件写得对不对"。几何和物理检查（出界、重叠、支撑、稳定、顺序、夹爪空间）
在 structure.py。格式说明见 block-lab/layout-v3.md。
"""
from __future__ import annotations

import json
import math
import os
import re
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence, Tuple

from . import geometry
from .issues import Issue

COLORS = ("white", "yellow", "red", "green", "black")
MAX_PER_COLOR = 2
MAX_BLOCKS = 10
MAX_LAYER = 5
BOARD_CELLS = 8                # 实体底板 8×8 格；5×5 的布局（block-lab/2、block-lab/3）摆在同一块底板的中央
HALF_BOARD = BOARD_CELLS / 2.0
FORMAT_8X8 = "block-lab/3-8x8"
# 每种格式文件里 board 必须写的值
BOARD_OF = {"block-lab/2": [5, 5], "block-lab/3": [5, 5], FORMAT_8X8: [BOARD_CELLS, BOARD_CELLS]}

HEADER = {
    "units": "cube-side",
    "origin": "board center at surface",
    "axes": ["right in default top view", "down in default top view", "up"],
    "angle": "clockwise from +x toward +y in degrees",
    "board": [BOARD_CELLS, BOARD_CELLS],
}
STEP_KEYS_V2 = ("step", "color", "center", "yawDeg", "layer", "supports")
STEP_KEYS_V3 = ("step", "id", "color", "center", "yawDeg", "layer", "supports")
ID_RE = re.compile(r"^(white|yellow|red|green|black)-([12])$")


@dataclass(frozen=True)
class Block:
    """布局里的一块积木。坐标单位是积木边长，原点在底板表面中心。"""
    id: str
    color: str
    step: int                 # 布局文件里的步骤号（从 1 开始）
    x: float
    y: float
    layer: int                # 从 1 开始
    yaw_deg: float            # 默认俯视图中从 +X 朝 +Y 顺时针
    supports: Tuple[str, ...]  # 声明的支撑块编号

    @property
    def z(self) -> float:
        return self.layer - 0.5

    @property
    def footprint(self) -> geometry.Polygon:
        return geometry.square(self.x, self.y, self.yaw_deg)


@dataclass(frozen=True)
class Layout:
    format: str
    name: Optional[str]
    blocks: Tuple[Block, ...]   # 按布局文件的步骤顺序

    def needs(self) -> Dict[str, int]:
        """每种颜色需要几块（五种颜色都列出，没用到的为 0）。"""
        out = {c: 0 for c in COLORS}
        for b in self.blocks:
            out[b.color] += 1
        return out

    def by_id(self) -> Dict[str, Block]:
        return {b.id: b for b in self.blocks}


class LayoutReadError(Exception):
    """文件读不了或不是 JSON（输入问题，不是布局内容问题）。"""


class LayoutFormatError(Exception):
    """布局内容不符合格式。issues 是逐条问题。"""

    def __init__(self, issues: Sequence[Issue]):
        self.issues = list(issues)
        super().__init__(f"布局格式有 {len(self.issues)} 处问题")


def load_layout(path: os.PathLike) -> Layout:
    try:
        with open(path, "r", encoding="utf-8-sig") as f:   # utf-8-sig：容忍 Windows 记事本加的 BOM
            text = f.read()
    except OSError as exc:
        raise LayoutReadError(f"读不了布局文件 {path}：{exc}") from exc
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise LayoutReadError(f"布局文件 {path} 不是合法的 JSON：第 {exc.lineno} 行第 {exc.colno} 列，{exc.msg}") from exc
    return parse_layout(data)


def parse_layout(data: Any) -> Layout:
    if not isinstance(data, dict):
        raise LayoutFormatError([_err("FORMAT", "布局文件顶层应该是一个 JSON 对象")])
    fmt = data.get("format")
    if fmt in (FORMAT_8X8, "block-lab/3"):
        return _parse(data, version=3, fmt=fmt)
    if fmt == "block-lab/2":
        return _parse(data, version=2, fmt=fmt)
    raise LayoutFormatError([_err("FORMAT", f"不认识的 format：{fmt!r}，只支持 {FORMAT_8X8}、block-lab/3 和 block-lab/2")])


def _err(code: str, message: str, step: Optional[int] = None, ids: Tuple[str, ...] = (), **detail: Any) -> Issue:
    return Issue("error", code, message, step=step, ids=ids, detail=detail)


def _is_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _is_num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(float(v))


def _parse(data: Dict[str, Any], version: int, fmt: str) -> Layout:
    problems: List[Issue] = []
    allowed = {"format", "steps", *HEADER}
    if version == 3:
        allowed.add("name")
    for key in data:
        if key not in allowed:
            problems.append(_err("FORMAT", f"顶层有多余字段 {key!r}"))
    for key, want in HEADER.items():
        if key not in data:
            problems.append(_err("FORMAT", f"顶层缺少字段 {key!r}"))
        elif key == "board":
            if data[key] != BOARD_OF[fmt]:
                problems.append(_err("FORMAT", f"{fmt} 的 board 应为 {json.dumps(BOARD_OF[fmt])}，"
                                               f"现在是 {json.dumps(data[key], ensure_ascii=False)}"))
        elif data[key] != want:
            problems.append(_err("FORMAT", f"顶层字段 {key} 应为 {json.dumps(want, ensure_ascii=False)}，"
                                           f"现在是 {json.dumps(data[key], ensure_ascii=False)}"))
    name = data.get("name")
    if name is not None and (not isinstance(name, str) or len(name) > 80):
        problems.append(_err("FORMAT", "name 应为不超过 80 字的字符串"))
        name = None

    steps = data.get("steps")
    if not isinstance(steps, list):
        problems.append(_err("FORMAT", "缺少 steps，或 steps 不是数组"))
        raise LayoutFormatError(problems)
    if version == 2 and len(steps) != 5:
        problems.append(_err("FORMAT", f"block-lab/2 必须恰好 5 块，现在 {len(steps)} 块"))
    if version == 3 and len(steps) > MAX_BLOCKS:
        problems.append(_err("FORMAT", f"最多 {MAX_BLOCKS} 块，现在 {len(steps)} 块"))

    keys = STEP_KEYS_V3 if version == 3 else STEP_KEYS_V2
    raw_blocks: List[Dict[str, Any]] = []
    seen_per_color: Dict[str, int] = {c: 0 for c in COLORS}
    for idx, s in enumerate(steps):
        n = idx + 1
        if not isinstance(s, dict):
            problems.append(_err("FORMAT_STEP", f"第 {n} 项不是对象", step=n))
            continue
        for k in s:
            if k not in keys:
                problems.append(_err("FORMAT_STEP", f"第 {n} 项有多余字段 {k!r}", step=n))
        missing = [k for k in keys if k not in s]
        if missing:
            problems.append(_err("FORMAT_STEP", f"第 {n} 项缺少字段 {', '.join(missing)}", step=n))
            continue
        before = len(problems)
        if not _is_int(s["step"]) or s["step"] != n:
            problems.append(_err("FORMAT_STEP", f"第 {n} 项的 step 应为 {n}（从 1 连续编号），现在是 {s['step']!r}", step=n))
        color = s["color"]
        if color not in COLORS:
            problems.append(_err("FORMAT_STEP", f"第 {n} 项的颜色 {color!r} 不在 {', '.join(COLORS)} 里", step=n))
            color = None
        center = s["center"]
        if not (isinstance(center, list) and len(center) == 3 and all(_is_num(v) for v in center)):
            problems.append(_err("FORMAT_STEP", f"第 {n} 项的 center 应为 3 个数字", step=n))
            center = None
        layer = s["layer"]
        if not _is_int(layer) or not (1 <= layer <= MAX_LAYER):
            problems.append(_err("FORMAT_STEP", f"第 {n} 项的 layer 应为 1–{MAX_LAYER} 的整数，现在是 {layer!r}", step=n))
            layer = None
        yaw = s["yawDeg"]
        if not _is_int(yaw) or not (-180 <= yaw <= 179):
            problems.append(_err("FORMAT_STEP", f"第 {n} 项的 yawDeg 应为 -180–179 的整数，现在是 {yaw!r}", step=n))
        if center is not None:
            lim = 2.0 if version == 2 else BOARD_OF[fmt][0] / 2.0
            if not (-lim <= center[0] <= lim and -lim <= center[1] <= lim):
                problems.append(_err("FORMAT_STEP", f"第 {n} 项的 center x、y 应在 [-{lim}, {lim}] 内", step=n))
            if layer is not None and abs(center[2] - (layer - 0.5)) > 1e-6:
                problems.append(_err("FORMAT_STEP",
                                     f"第 {n} 项的 center z 应为 layer - 0.5 = {layer - 0.5}，现在是 {center[2]}", step=n))
        sup = s["supports"]
        if not (isinstance(sup, list) and all(isinstance(v, str) for v in sup)):
            problems.append(_err("FORMAT_STEP", f"第 {n} 项的 supports 应为字符串数组", step=n))
            sup = None
        else:
            if len(set(sup)) != len(sup):
                problems.append(_err("FORMAT_STEP", f"第 {n} 项的 supports 有重复", step=n))
            if len(sup) > 4:
                problems.append(_err("FORMAT_STEP", f"第 {n} 项的 supports 最多 4 个", step=n))
            if layer == 1 and sup:
                problems.append(_err("FORMAT_STEP", f"第 {n} 项在第 1 层，supports 应为空", step=n))
            if layer is not None and layer >= 2 and not sup:
                problems.append(_err("FORMAT_STEP", f"第 {n} 项在第 {layer} 层，supports 不能为空", step=n))

        # 编号
        bid = None
        if color is not None:
            seen_per_color[color] += 1
            expect = f"{color}-{seen_per_color[color]}"
            if version == 3:
                bid = s["id"]
                if not isinstance(bid, str) or not ID_RE.match(bid):
                    problems.append(_err("FORMAT_ID", f"第 {n} 项的 id {bid!r} 应形如 <颜色>-1 或 <颜色>-2", step=n))
                    bid = None
                elif not bid.startswith(color + "-"):
                    problems.append(_err("FORMAT_ID", f"第 {n} 项的 id {bid} 和颜色 {color} 不一致", step=n))
                elif seen_per_color[color] <= MAX_PER_COLOR and bid != expect:
                    problems.append(_err("FORMAT_ID", f"第 {n} 项的 id 应为 {expect}（同色按步骤先后编号 1、2），"
                                                      f"现在是 {bid}", step=n))
            else:
                bid = expect
        if len(problems) == before and bid is not None:
            raw_blocks.append({"id": bid, "color": color, "step": n, "x": float(center[0]),
                               "y": float(center[1]), "layer": layer, "yaw": float(yaw), "supports": sup})

    for color, k in seen_per_color.items():
        if version == 3 and k > MAX_PER_COLOR:
            problems.append(_err("COLOR_COUNT", f"{color} 有 {k} 块，每种颜色最多 {MAX_PER_COLOR} 块"))
        if version == 2 and k != 1:
            problems.append(_err("COLOR_COUNT", f"block-lab/2 每种颜色恰好 1 块，{color} 有 {k} 块"))

    # 支撑引用：v2 写颜色，换成 <颜色>-1；v3 写编号，检查是否存在
    ids = {rb["id"] for rb in raw_blocks}
    for rb in raw_blocks:
        mapped = []
        for ref in rb["supports"]:
            target = ref
            if version == 2:
                if ref not in COLORS:
                    problems.append(_err("FORMAT_REF", f"第 {rb['step']} 项的 supports 里 {ref!r} 不是颜色", step=rb["step"]))
                    continue
                target = f"{ref}-1"
            if target == rb["id"]:
                problems.append(_err("FORMAT_REF", f"第 {rb['step']} 项把自己写进了 supports", step=rb["step"]))
            elif target not in ids:
                problems.append(_err("FORMAT_REF", f"第 {rb['step']} 项的 supports 引用了不存在的编号 {target}",
                                     step=rb["step"]))
            mapped.append(target)
        rb["supports"] = tuple(mapped)

    if problems:
        raise LayoutFormatError(problems)
    blocks = tuple(Block(id=rb["id"], color=rb["color"], step=rb["step"], x=rb["x"], y=rb["y"],
                         layer=rb["layer"], yaw_deg=rb["yaw"], supports=rb["supports"]) for rb in raw_blocks)
    return Layout(format=fmt, name=name, blocks=blocks)
