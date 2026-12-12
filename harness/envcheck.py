"""doctor 用的环境检查：运动学（pinocchio + 官方 URDF）和视觉库。

为什么要查 pinocchio：官方 lite-grasp 的 Kin 用它做逆解（可达性"只用 pinocchio"），
我们的转腕放置（place_with_yaw）也要复用 Kin。主控上没有它，官方抓取本身就跑不了。

检查内容：
1. 能 import pinocchio，版本多少；
2. 找到官方 URDF（和官方 paths.urdf_path() 同样的找法），pinocchio 能读出来；
3. 读出来的模型里有官方 Kin 要用的 14 个臂关节和两个夹爪尖端坐标系；
4. 能 import cv2、numpy（第三期视觉要用）。
"""
from __future__ import annotations

import importlib
import os
from pathlib import Path
from typing import Any, Dict, List, Optional

# 官方 perception.py 里的关节名和 Kin 用的尖端坐标系
ARM_JOINTS = [f"{side}_{j}" for side in ("right", "left") for j in
              ("shoulder_pitch", "shoulder_roll", "shoulder_yaw", "elbow_pitch",
               "wrist_yaw", "wrist_roll", "wrist_pitch")]
TIP_FRAMES = ["right_gripper_tip_middle_link", "left_gripper_tip_middle_link"]
# 官方 paths.py 的 URDF 候选位置（相对工作区）
URDF_REL = ("src/Lite_IK_node/config/model/lite_000_asm.urdf",
            "src/lite_move_controller/lite_ik_node/config/model/lite_000_asm.urdf")


def _find_ws(start: Path) -> Optional[Path]:
    for d in (start, *start.parents):
        if (d / "src").is_dir() and (d / "install").is_dir():
            return d
    return None


def find_urdf(skill: Optional[Path]) -> Optional[Path]:
    env = os.environ.get("LITE_URDF")
    if env:
        p = Path(env).expanduser()
        return p if p.is_file() else None
    if skill is None:
        return None
    ws = Path(os.environ["LITE_WS"]).expanduser() if os.environ.get("LITE_WS") else _find_ws(skill)
    if ws is None:
        return None
    for rel in URDF_REL:
        if (ws / rel).is_file():
            return ws / rel
    for hit in sorted((ws / "src").glob("**/lite_000_asm.urdf")):
        return hit
    return None


def _import(name: str) -> Any:
    return importlib.import_module(name)


def check_kinematics(skill: Optional[Path]) -> List[Dict[str, Any]]:
    """返回 doctor 的检查条目。ok：True 通过 / False 有问题 / None 只是提示。"""
    on_robot = os.name == "posix" and skill is not None     # 像是主控：缺了就是问题
    out: List[Dict[str, Any]] = []
    try:
        pin = _import("pinocchio")
    except ImportError:
        out.append({"check": "pinocchio", "ok": False if on_robot else None,
                    "detail": ("没装。官方抓取的逆解要用它，主控上没有说明环境没装好（按官方 install_deps.sh 装）"
                               if on_robot else "没装（这台机器只跑模拟就不需要；转腕放置的离线计算要用）")})
        return out
    out.append({"check": "pinocchio", "ok": True, "detail": f"版本 {getattr(pin, '__version__', '?')}"})
    urdf = find_urdf(skill)
    if urdf is None:
        out.append({"check": "官方 URDF", "ok": False if on_robot else None,
                    "detail": "没找到 lite_000_asm.urdf（可用环境变量 LITE_URDF 指定）"})
        return out
    try:
        model = pin.buildModelFromUrdf(str(urdf))
    except Exception as exc:  # noqa: BLE001 - pinocchio 抛的异常类型不固定
        out.append({"check": "官方 URDF", "ok": False, "detail": f"{urdf} 读不出来：{exc}"})
        return out
    names = set(model.names)
    missing = [j for j in ARM_JOINTS if j not in names]
    missing_tip = [f for f in TIP_FRAMES if not model.existFrame(f)]
    ok = not missing and not missing_tip
    detail = f"{urdf}：{model.njoints - 1} 个关节，nq={model.nq}"
    if missing:
        detail += "；缺关节 " + "、".join(missing)
    if missing_tip:
        detail += "；缺尖端坐标系 " + "、".join(missing_tip)
    if ok:
        detail += "；官方 Kin 要用的 14 个臂关节和两个夹爪尖端都在"
    out.append({"check": "官方 URDF", "ok": ok, "detail": detail})
    return out


def check_vision_libs() -> List[Dict[str, Any]]:
    out = []
    for mod, why in (("numpy", "几何和视觉"), ("cv2", "第三期视觉（颜色识别、复检）")):
        try:
            m = _import(mod)
            out.append({"check": mod, "ok": True, "detail": f"版本 {getattr(m, '__version__', '?')}"})
        except ImportError:
            out.append({"check": mod, "ok": None, "detail": f"没装（{why}要用；主控上官方抓取已经在用，应该有）"})
    return out
