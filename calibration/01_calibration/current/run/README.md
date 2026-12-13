# 标定 dsh_calib_5（头相机 world 标定）

- 创建: 2026-12-13 10:10:58
- 范围: 头相机 world 标定，10 组三路位姿（头/左腕/右腕同时拍），变位后等 15 s
- 判定: 两条腕链板位置互差 ≤120 mm；`T_world_head` 平移 std 毫米级
- 结果: 平均 `T_world_head` t = [0.0451, -0.0773, 1.0018] m，
  与 URDF 标称差 55.3 mm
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
