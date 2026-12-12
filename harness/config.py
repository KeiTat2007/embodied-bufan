"""读取并检查参数文件 config/tuning.yaml。

规则（给修改代码的人和 AI）：
- 参数的数值只改 tuning.yaml；这里的 SPEC 定义每个参数允许的范围，不要为了"能跑"放宽它。
- 参数文件里多出、缺少、类型不对、超出范围的项，都会一次性全部报出来，程序拒绝运行。
- null 只允许出现在标了 nullable 的参数上，表示"还没实测"。
"""
from __future__ import annotations

import math
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Tuple

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_TUNING = REPO_ROOT / "config" / "tuning.yaml"
ENV_TUNING = "HARNESS_TUNING"


@dataclass(frozen=True)
class Param:
    key: str            # 点分路径，如 "block.edge_mm"
    kind: str           # "float" 或 "int"
    lo: float           # 允许的最小值（含）
    hi: float           # 允许的最大值（含）
    nullable: bool      # 是否允许 null（还没实测）
    unit: str
    note: str


SPEC: Tuple[Param, ...] = (
    Param("block.edge_mm", "float", 20, 72, True, "mm", "积木边长；超过 72 mm 官方夹爪抓不了"),
    Param("gripper.max_open_mm", "float", 60, 90, False, "mm", "官方夹爪开度上限"),
    Param("gripper.open_margin_mm", "float", 2, 20, False, "mm", "下探前开度比物体宽出的量"),
    Param("gripper.release_open_mm", "float", 30, 90, False, "mm", "松爪后的开度"),
    Param("gripper.finger_width_mm", "float", 3, 80, True, "mm", "手指沿积木面方向的宽度"),
    Param("gripper.finger_thickness_mm", "float", 1, 40, True, "mm", "手指在开合方向的厚度"),
    Param("layout.overlap_tol", "float", 0, 0.05, False, "边长²", "同层允许的重叠面积"),
    Param("layout.support_min_area", "float", 0.01, 0.5, False, "边长²", "支撑块最小接触面积"),
    Param("layout.contact_gap_tol", "float", 0, 0.1, False, "边长", "算作挨着的最大间距"),
    Param("layout.stability_margin", "float", 0, 0.4, False, "边长", "重心离支撑区边缘的最小距离"),
    Param("layout.yaw_ignore_deg", "float", 0, 20, False, "度", "小于等于它按 0° 放"),
    Param("layout.offset_stack_tol", "float", 0, 0.5, False, "边长", "算作错位叠放的中心偏移"),
    Param("placement.error_mm", "float", 0, 30, False, "mm", "预计放置误差"),
    Param("placement.finger_clearance_mm", "float", 0, 20, False, "mm", "手指外侧余量"),
    Param("reach.max_tip_z_m", "float", 0.4, 0.8, False, "m", "末端最高稳定高度"),
    Param("reach.transport_clear_m", "float", 0.005, 0.05, False, "m", "转运时块底离下方顶面的最小高度"),
    Param("reach.grip_offset_ratio", "float", 0.2, 1.0, False, "", "抓持偏移 / 边长 的估计"),
    Param("board_fit.max_residual_mm", "float", 1, 30, False, "mm", "底板拟合每点残差上限"),
    Param("board_fit.scale_tol_pct", "float", 0.5, 20, False, "%", "格子尺寸与边长的允许偏差"),
    Param("board_fit.ortho_tol_deg", "float", 0.5, 10, False, "度", "两轴偏离垂直的允许值"),
    Param("timing.seconds_per_block", "float", 10, 1800, True, "s", "每块耗时"),
    # ---- 第二期：调用官方流程、抓放、复检、放行 ----
    Param("official.timeout_quick_s", "float", 20, 600, False, "s", "detect、plan 的超时"),
    Param("official.timeout_motion_s", "float", 30, 900, False, "s", "demo、tri、pre、retreat 的超时"),
    Param("official.timeout_grasp_s", "float", 60, 1200, False, "s", "grasp 的超时"),
    Param("official.timeout_place_s", "float", 60, 1200, False, "s", "place_block 的超时"),
    Param("official.timeout_stack_s", "float", 60, 1200, False, "s", "up、down 的超时"),
    Param("pick.height_tol_pct", "float", 5, 80, False, "%", "detect 测的高度和边长允许差多少"),
    Param("pick.held_tol_mm", "float", 2, 30, False, "mm", "合爪后开度和边长允许差多少"),
    Param("pick.tri_retries", "int", 0, 5, False, "次", "tri 门限不过时最多重拍几次"),
    Param("pick.max_attempts", "int", 1, 5, False, "次", "同一个目标最多抓几次"),
    Param("supply.board_margin_coarse_mm", "float", 0, 200, False, "mm", "按头部相机估计，取料点离底板边缘至少多远"),
    Param("supply.board_margin_fine_mm", "float", 0, 100, False, "mm", "按 tri 实测，取料点离底板边缘至少多远"),
    Param("placement.gap_mm", "float", -10, 15, False, "mm", "place_block 的释放间隙（--gap）"),
    Param("placement.hover_confirm", "int", 0, 1, False, "", "1 = 放之前先悬停，人确认位置再放"),
    Param("verify.pos_tol_mm", "float", 2, 40, False, "mm", "复检位置允许误差"),
    Param("verify.yaw_tol_deg", "float", 1, 45, False, "度", "复检角度允许误差（按 90° 对称）"),
    Param("approval.timeout_s", "float", 10, 3600, False, "s", "放行弹窗等多久没人点就算不放行"),
)
SPEC_BY_KEY: Dict[str, Param] = {p.key: p for p in SPEC}


class ConfigError(Exception):
    """参数文件有问题。problems 是逐条的中文说明。"""

    def __init__(self, source: str, problems: List[str]):
        self.source = source
        self.problems = list(problems)
        super().__init__(f"参数文件 {source} 有 {len(problems)} 处问题：" + "；".join(problems))


def _flatten(node: Any, prefix: str, out: Dict[str, Any], problems: List[str]) -> None:
    if isinstance(node, Mapping):
        for k, v in node.items():
            if not isinstance(k, str):
                problems.append(f"{prefix or '顶层'} 下有非字符串的键 {k!r}")
                continue
            key = f"{prefix}.{k}" if prefix else k
            if isinstance(v, Mapping):
                _flatten(v, key, out, problems)
            else:
                out[key] = v
    else:
        problems.append(f"{prefix or '顶层'} 应该是一个映射（key: value）")


def check_value(param: Param, value: Any) -> Optional[str]:
    """检查单个值，合格返回 None，否则返回中文说明。"""
    if value is None:
        return None if param.nullable else f"{param.key} 不能是 null（{param.note}）"
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return f"{param.key} 应该是数字，现在是 {value!r}"
    if param.kind == "int" and not isinstance(value, int):
        return f"{param.key} 应该是整数，现在是 {value!r}"
    if not math.isfinite(float(value)):
        return f"{param.key} 不是有限的数：{value!r}"
    if not (param.lo <= float(value) <= param.hi):
        return (f"{param.key} = {value} 超出允许范围 [{param.lo}, {param.hi}] {param.unit}"
                f"（{param.note}）")
    return None


class Config:
    """检查通过的参数。用 cfg["block.edge_mm"] 取值；值可能是 None（还没实测）。"""

    def __init__(self, values: Mapping[str, Any], source: str):
        self._values = dict(values)
        self.source = source

    def __getitem__(self, key: str) -> Any:
        if key not in SPEC_BY_KEY:
            raise KeyError(f"没有参数 {key}")
        return self._values[key]

    def as_dict(self) -> Dict[str, Any]:
        return dict(self._values)

    def with_overrides(self, overrides: Mapping[str, Any]) -> "Config":
        """返回改了部分参数的新 Config（例如命令行 --edge-mm），同样做范围检查。"""
        problems = []
        values = dict(self._values)
        for key, value in overrides.items():
            if value is None:
                continue
            param = SPEC_BY_KEY.get(key)
            if param is None:
                problems.append(f"没有参数 {key}")
                continue
            err = check_value(param, value)
            if err:
                problems.append(err)
            else:
                values[key] = value
        if problems:
            raise ConfigError("命令行参数", problems)
        return Config(values, self.source)


def resolve_path(path: Optional[os.PathLike] = None) -> Path:
    if path:
        return Path(path)
    env = os.environ.get(ENV_TUNING)
    return Path(env) if env else DEFAULT_TUNING


def parse_config(data: Any, source: str = "<内存>") -> Config:
    problems: List[str] = []
    flat: Dict[str, Any] = {}
    if data is None:
        problems.append("文件是空的")
    else:
        _flatten(data, "", flat, problems)
    for key in flat:
        if key not in SPEC_BY_KEY:
            problems.append(f"未知参数 {key}（拼错了？允许的参数见 harness/config.py 的 SPEC）")
    for param in SPEC:
        if param.key not in flat:
            problems.append(f"缺少参数 {param.key}（{param.note}）")
            continue
        err = check_value(param, flat[param.key])
        if err:
            problems.append(err)
    if problems:
        raise ConfigError(source, problems)
    return Config({p.key: flat[p.key] for p in SPEC}, source)


def load_config(path: Optional[os.PathLike] = None) -> Config:
    """读取参数文件。路径优先级：参数 > 环境变量 HARNESS_TUNING > config/tuning.yaml。"""
    p = resolve_path(path)
    try:
        import yaml  # Ubuntu 上随 ROS 2 安装（python3-yaml）
    except ImportError as exc:  # pragma: no cover - 取决于环境
        raise ConfigError(str(p), ["缺少 PyYAML：Ubuntu 上运行 sudo apt install python3-yaml"]) from exc
    try:
        text = p.read_text(encoding="utf-8")
    except OSError as exc:
        raise ConfigError(str(p), [f"读不了文件：{exc}"]) from exc
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise ConfigError(str(p), [f"不是合法的 YAML：{exc}"]) from exc
    return parse_config(data, str(p))
