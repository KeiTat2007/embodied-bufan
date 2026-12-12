"""读取并检查 config/fastbuild.yaml（改进版专用参数）。规则和 harness/config.py 一样：
多出、缺少、类型不对、超出范围的项一次性全部报出来，程序拒绝运行；范围写在 SPEC 里，不要为了"能跑"放宽。
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from harness.config import ConfigError, Param, _flatten, check_value

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_FAST = REPO_ROOT / "config" / "fastbuild.yaml"
ENV_FAST = "FASTBUILD_CONFIG"
COLORS = ("white", "yellow", "red", "green", "black")

_BASE: Tuple[Param, ...] = (
    Param("fast.hover_confirm_first", "int", 0, 20, False, "块", "前几块放之前悬停确认"),
    Param("fast.stop_on_fail", "int", 0, 1, False, "", "1 = 真机失败就停下"),
    Param("fast.max_blocks_per_call", "int", 0, 50, False, "块", "自动搭建一次最多搭几块，0 = 全部"),
    Param("fast.tri_settle_s", "float", 1, 15, True, "s", "tri 开头的等待；null = 官方 15 s"),
    Param("fast.pb_mode", "int", 0, 2, False, "", "0 不用 PhysBrain；1 拿不准时问；2 头部图每次核对"),
    Param("fast.projector", "int", 0, 1, False, "", "1 = 用官方运动学投影到腕部图"),
    Param("fast.detect_others", "int", 0, 1, False, "", "头部图有同色其他积木时，先对它们各 detect 一次（配对用）"),
    Param("fast.projector_timeout_s", "float", 5, 120, False, "s", "投影辅助程序超时"),
    Param("vision.open_iter", "int", 0, 4, False, "次", "开运算次数"),
    Param("vision.bbox_pad_px", "int", 0, 40, False, "px", "detect 框外扩"),
    Param("vision.mask_pad_px", "int", 0, 40, False, "px", "tri 轮廓外扩"),
    Param("vision.head_area_min_px", "int", 20, 20000, False, "px", "头部图色块最小面积"),
    Param("vision.head_area_max_px", "int", 100, 300000, False, "px", "头部图色块最大面积"),
    Param("vision.wrist_area_min_px", "int", 50, 200000, False, "px", "腕部图色块最小面积"),
    Param("vision.wrist_area_max_px", "int", 500, 900000, False, "px", "腕部图色块最大面积"),
    Param("vision.border_margin_px", "int", 0, 100, False, "px", "腕部图碰边判定"),
    Param("vision.top_split_dv", "float", 0.02, 0.5, False, "V", "顶面和侧面亮度差"),
    Param("vision.wrist_match_px_tri", "float", 20, 900, False, "px", "demo 位离预估点最远"),
    Param("vision.wrist_match_px_grasp", "float", 10, 600, False, "px", "pre 位离预估点最远"),
    Param("vision.ambiguity_ratio", "float", 1.0, 5.0, False, "倍", "同色第二近 / 最近 的最小比值"),
    Param("vision.wrist_pair_tol_px", "float", 5, 400, False, "px", "同色配对：预估点和色块差多少以内算对上"),
    Param("vision.pb_agree_px", "float", 2, 200, False, "px", "PhysBrain 和色块一致的距离"),
    Param("vision.head_block_px", "float", 10, 400, True, "px", "头部图积木边长；null = 没量"),
    Param("pb.timeout_s", "float", 2, 120, False, "s", "pb_locate 超时"),
    Param("pb.busy_wait_max_s", "float", 0, 120, False, "s", "服务忙时最多等多久"),
)
_COLOR_PARAMS: Tuple[Param, ...] = tuple(
    p for c in COLORS for p in (
        Param(f"vision.colors.{c}.h_lo", "float", 0, 360, False, "度", f"{c} 色相下限"),
        Param(f"vision.colors.{c}.h_hi", "float", 0, 360, False, "度", f"{c} 色相上限"),
        Param(f"vision.colors.{c}.s_min", "float", 0, 1, False, "", f"{c} 饱和度下限"),
        Param(f"vision.colors.{c}.s_max", "float", 0, 1, False, "", f"{c} 饱和度上限"),
        Param(f"vision.colors.{c}.v_min", "float", 0, 1, False, "", f"{c} 亮度下限"),
        Param(f"vision.colors.{c}.v_max", "float", 0, 1, False, "", f"{c} 亮度上限"),
    ))
SPEC: Tuple[Param, ...] = _BASE + _COLOR_PARAMS
SPEC_BY_KEY: Dict[str, Param] = {p.key: p for p in SPEC}


class FastConfig:
    def __init__(self, values: Dict[str, Any], source: str):
        self._v = dict(values)
        self.source = source

    def __getitem__(self, key: str) -> Any:
        if key not in SPEC_BY_KEY:
            raise KeyError(f"没有参数 {key}")
        return self._v[key]

    def as_dict(self) -> Dict[str, Any]:
        return dict(self._v)

    def color(self, c: str) -> Dict[str, float]:
        return {k: float(self._v[f"vision.colors.{c}.{k}"]) for k in ("h_lo", "h_hi", "s_min", "s_max", "v_min", "v_max")}

    def with_overrides(self, overrides: Dict[str, Any]) -> "FastConfig":
        problems: List[str] = []
        v = dict(self._v)
        for key, val in overrides.items():
            p = SPEC_BY_KEY.get(key)
            if p is None:
                problems.append(f"没有参数 {key}")
                continue
            err = check_value(p, val)
            if err:
                problems.append(err)
            else:
                v[key] = val
        if problems:
            raise ConfigError("覆盖参数", problems)
        return FastConfig(v, self.source)


def parse_fast(data: Any, source: str = "<内存>") -> FastConfig:
    problems: List[str] = []
    flat: Dict[str, Any] = {}
    if data is None:
        problems.append("文件是空的")
    else:
        _flatten(data, "", flat, problems)
    for key in flat:
        if key not in SPEC_BY_KEY:
            problems.append(f"未知参数 {key}（拼错了？允许的参数见 fastbuild/config.py 的 SPEC）")
    for p in SPEC:
        if p.key not in flat:
            problems.append(f"缺少参数 {p.key}（{p.note}）")
            continue
        err = check_value(p, flat[p.key])
        if err:
            problems.append(err)
    if not problems:
        if flat["vision.head_area_min_px"] >= flat["vision.head_area_max_px"]:
            problems.append("vision.head_area_min_px 要小于 head_area_max_px")
        if flat["vision.wrist_area_min_px"] >= flat["vision.wrist_area_max_px"]:
            problems.append("vision.wrist_area_min_px 要小于 wrist_area_max_px")
        for c in COLORS:
            for lo, hi in (("s_min", "s_max"), ("v_min", "v_max")):
                if flat[f"vision.colors.{c}.{lo}"] > flat[f"vision.colors.{c}.{hi}"]:
                    problems.append(f"vision.colors.{c}.{lo} 不能大于 {hi}")
    if problems:
        raise ConfigError(source, problems)
    return FastConfig({p.key: flat[p.key] for p in SPEC}, source)


def load_fast(path: Optional[os.PathLike] = None) -> FastConfig:
    """路径优先级：参数 > 环境变量 FASTBUILD_CONFIG > config/fastbuild.yaml。"""
    p = Path(path) if path else Path(os.environ.get(ENV_FAST) or DEFAULT_FAST)
    try:
        import yaml
    except ImportError as exc:  # pragma: no cover
        raise ConfigError(str(p), ["缺少 PyYAML：Ubuntu 上运行 sudo apt install python3-yaml"]) from exc
    try:
        data = yaml.safe_load(p.read_text(encoding="utf-8"))
    except OSError as exc:
        raise ConfigError(str(p), [f"读不了文件：{exc}"]) from exc
    except yaml.YAMLError as exc:
        raise ConfigError(str(p), [f"不是合法的 YAML：{exc}"]) from exc
    return parse_fast(data, str(p))
