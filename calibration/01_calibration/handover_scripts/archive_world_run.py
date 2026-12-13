"""归档 world 标定这一轮（dsh_calib_5）：写 final_extrinsics.json / README.md，更新 INDEX.md。

手眼外参沿用 dsh_calib_4 已应用的那一份（URDF + wrist_camera_handeye.json），
本轮新增的是头相机 world 标定（10 组）与 §6.4 深度+IMU 校验。
"""
import json
import os
import time

import numpy as np

RUN = os.path.expanduser("~/.calib/dsh_calib_5")
WS = os.environ["LITE_WS"]
HE = os.path.join(WS, ".dsh/skills/lite-grasp/config/wrist_camera_handeye.json")

cfg = json.load(open(HE))
world = json.load(open(os.path.join(RUN, "world", "world_calib.json")))
summ = world.get("summary") or {}
depth = json.load(open(os.path.join(RUN, "head_depth_imu.json")))

wrist = {}
for arm in ("left", "right"):
    n = cfg[arm]
    wrist[arm] = {
        "frame": n.get("frame"),
        "translation_m": n["translation_m"],
        "quaternion_xyzw": n.get("quaternion_xyzw"),
        "rpy_rad": n["rpy_rad"],
        "intrinsics": n.get("intrinsics"),
        "board_spread_mm": n.get("board_spread_mm"),
        "source": "dsh_calib_4（双臂 eye-in-hand，PARK，各 16 视角）",
    }

out = {
    "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    "scope": "头相机 world 标定（10 组三路位姿）+ §6.4 深度/IMU 校验；手眼沿用 dsh_calib_4",
    "wrist": wrist,
    "head_world": {
        "n_placements": len(world.get("placements") or []),
        "n_samples": summ.get("n_samples"),
        "T_world_head_avg": summ.get("T_world_head_avg"),
        "delta_vs_urdf_mm": summ.get("delta_vs_urdf_mm"),
        "source": os.path.join(RUN, "world", "world_calib.json"),
        "note": "只归档，未写入 head_camera_joint（需用户另行确认）",
    },
    "head_depth_imu": {
        "source": os.path.join(RUN, "head_depth_imu.json"),
        "floor_inliers": depth.get("floor", {}).get("inliers"),
        "cam_height_mm": depth.get("floor", {}).get("h_mm"),
        "angle_accel_floor_deg": depth.get("angle_accel_floor_deg"),
        "candidates": depth.get("candidates"),
    },
    "board": "ChArUco 12x9 square 30mm marker 22.5mm DICT_5X5_100 (ids 0-53)",
    "resolution": [1280, 720],
}
json.dump(out, open(os.path.join(RUN, "final_extrinsics.json"), "w"),
          indent=2, ensure_ascii=False)

readme = f"""# 标定 dsh_calib_5（头相机 world 标定）

- 创建: {out['created_at']}
- 范围: 头相机 world 标定，10 组三路位姿（头/左腕/右腕同时拍），变位后等 15 s
- 判定: 两条腕链板位置互差 ≤120 mm；`T_world_head` 平移 std 毫米级
- 结果: 平均 `T_world_head` t = {[round((summ.get('T_world_head_avg') or [[0]*4]*3)[i][3], 4) for i in range(3)]} m，
  与 URDF 标称差 {round(float(summ.get('delta_vs_urdf_mm') or 0), 1)} mm
- §6.4 深度+IMU: 地面 rms 与重力夹角见 `head_depth_imu.json`

## 文件

- `world/world_calib.json`：10 组位姿的逐组 `T_world_head_left/right`、三路 marker 数、PnP rms、关节值
- `world/head_XX.jpg` / `left_XX.jpg` / `right_XX.jpg`：每组三路照片（0–3 组沿用 dsh_calib_4）
- `world_calib_summary.json`：汇总
- `head_depth_imu.json` + `head_check.jpg`：§6.4 头部安装独立校验
- `final_extrinsics.json`：本轮归档（含沿用的手眼外参）

## 注意

- 头相机外参**未写入** URDF（skill 要求 ≥10 组 + §6.4 通过 + 用户确认；本轮仅归档）。
- 左右两条腕链算出的 `T_world_head` 在 x 方向差约 70 mm，说明其中一条链有系统误差
  （最可能是左臂已知的 `shoulder_roll` 运动学误差）；按 skill 只记录，不用 world 结果反改手眼。

> 所有标定数据只存 ~/.calib。
"""
open(os.path.join(RUN, "README.md"), "w", encoding="utf-8").write(readme)

with open(os.path.expanduser("~/.calib/INDEX.md"), "a", encoding="utf-8") as fh:
    fh.write(
        f"- {time.strftime('%Y-%m-%d %H:%M')} `dsh_calib_5`：头相机 world 标定（10 组三路位姿，"
        f"平均 T_world_head 与 URDF 差 {round(float(summ.get('delta_vs_urdf_mm') or 0), 1)} mm）"
        f"+ §6.4 深度/IMU 校验；手眼沿用 dsh_calib_4\n"
        f"  - 产物：`dsh_calib_5/final_extrinsics.json`、`dsh_calib_5/world/world_calib.json`、"
        f"`dsh_calib_5/world_calib_summary.json`、`dsh_calib_5/head_depth_imu.json`\n"
        f"  - 头相机外参**未写入** URDF（仅归档）\n")

print("已写:", os.path.join(RUN, "final_extrinsics.json"))
print("已写:", os.path.join(RUN, "README.md"))
print("已追加: ~/.calib/INDEX.md")
