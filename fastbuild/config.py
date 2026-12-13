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
    Param("fast.pb_mode", "int", 0, 2, False, "",
          "0 不用 PhysBrain；1 颜色分割认不出或分不清时问；2 头部图和腕部图每次都问，和颜色分割对不上就停下等 B 点选"),
    Param("fast.projector", "int", 0, 1, False, "", "1 = 用官方运动学投影到腕部图"),
    Param("fast.detect_others", "int", 0, 1, False, "", "头部图有同色其他积木时，先对它们各 detect 一次（配对用）"),
    Param("fast.projector_timeout_s", "float", 5, 120, False, "s", "投影辅助程序超时"),
    Param("fast.allow_side", "int", 0, 1, False, "", "1 = 官方 tri 后选了侧抓也照常抓；0 = 收手不抓"),
    Param("fast.frame_diff_max", "float", 1, 80, False, "灰度",
          "给框用的头部图和 detect 实际用的帧，框内平均灰度差的上限；超过就认为不是同一个场景，停下这次识别"),
    Param("fast.max_head_cands", "int", 1, 10, False, "个", "头部图同色候选超过这么多个就交给 B 框，不逐一 detect"),
    Param("yaw.mode", "int", 0, 2, False, "",
          "转腕放置：0 不用（要转角的布局拒绝）；1 只给布局要转角的块用；2 每块都按目标角度转（顺带纠正取料区摆歪）"),
    Param("yaw.skip_deg", "float", 0, 10, False, "度", "要转的角度不超过它就不转，直接走官方 place_block"),
    Param("yaw.max_rot_deg", "float", 45, 135, False, "度", "腕部最多转多少度（候选 Δ、Δ±90° 里超过它的不试）"),
    Param("yaw.step_deg", "float", 2, 20, False, "度", "转腕分小步，每步最多转多少度"),
    Param("yaw.rot_clear_mm", "float", 0, 40, False, "mm", "转腕时积木底面至少高出旁边积木顶面多少"),
    Param("yaw.ori_tol_deg", "float", 0.5, 10, False, "度", "规划时逆解的姿态误差上限"),
    Param("yaw.tol_deg", "float", 1, 15, False, "度", "转完实测角度和目标最多差多少，超过就停下不松爪"),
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
    Param("pb.accept_alone", "int", 0, 1, False, "",
          "1 = 颜色分割一块都没找到时，直接用 PhysBrain 的点（头部图还要 head_block_px 才能画框）；0 = 停下等 B 点选"),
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


# 问 PhysBrain 的话（文字参数，不在 SPEC 里，单独检查）：必须含 {color}，会换成英文颜色名（red、white…）。
PHRASE_KEYS = ("head", "wrist")
DEFAULT_PHRASES = {"head": "the {color} cube", "wrist": "the top face of the {color} cube"}
PHRASE_MAX_LEN = 200


def check_phrases(raw: Any, problems: List[str]) -> Dict[str, str]:
    out = dict(DEFAULT_PHRASES)
    if raw is None:
        problems.append("缺少 phrases（问 PhysBrain 的话：head、wrist）")
        return out
    if not isinstance(raw, dict):
        problems.append("phrases 应该是 head、wrist 两项")
        return out
    for k in raw:
        if k not in PHRASE_KEYS:
            problems.append(f"未知参数 phrases.{k}（只有 head、wrist）")
    for k in PHRASE_KEYS:
        v = raw.get(k)
        if not isinstance(v, str) or not v.strip():
            problems.append(f"phrases.{k} 应该是一句非空的话")
        elif "{color}" not in v:
            problems.append(f"phrases.{k} 里要有 {{color}}（会换成颜色名）")
        elif len(v) > PHRASE_MAX_LEN or any(t in v.replace("{color}", "") for t in ("{", "}")):
            problems.append(f"phrases.{k} 太长（>{PHRASE_MAX_LEN} 字）或有多余的花括号")
        else:
            out[k] = v.strip()
    return out


class FastConfig:
    def __init__(self, values: Dict[str, Any], source: str, phrases: Optional[Dict[str, str]] = None):
        self._v = dict(values)
        self.source = source
        self.phrases = dict(phrases or DEFAULT_PHRASES)

    def phrase(self, kind: str, color: str) -> str:
        """问 PhysBrain 的话：kind 是 head 或 wrist。"""
        return self.phrases[kind].replace("{color}", color)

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
        return FastConfig(v, self.source, self.phrases)


def parse_fast(data: Any, source: str = "<内存>") -> FastConfig:
    problems: List[str] = []
    flat: Dict[str, Any] = {}
    phrases = dict(DEFAULT_PHRASES)
    if data is None:
        problems.append("文件是空的")
    else:
        if isinstance(data, dict):
            data = dict(data)
            phrases = check_phrases(data.pop("phrases", None), problems)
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
    return FastConfig({p.key: flat[p.key] for p in SPEC}, source, phrases)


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
