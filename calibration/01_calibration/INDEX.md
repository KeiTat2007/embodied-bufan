# 标定索引

- 2026-12-12 `dsh_calib_1`：左臂 eye-in-hand（9 视角，内参 RMS 2.873 px，方法 PARK）+ 头相机 world（6 位姿，平移 std 2.3/5.5/5.0 mm）
  - 产物：`dsh_calib_1/final_extrinsics.json`、`dsh_calib_1/result.json`、`dsh_calib_1/world/world_calib.json`
  - 右臂未标定：21/22 号电机力矩不足，肩 pitch 到不了标定基准位
  - 板：ChArUco 12x9 / 30 mm / 22.5 mm / DICT_5X5_100
- 2026-12-13 09:18 `dsh_calib_4`：双臂 eye-in-hand（各 16 视角，内参 RMS 2.754 / 2.771 px，方法 PARK）；含头相机 world 标定
  - 产物：`dsh_calib_4/final_extrinsics.json`、`dsh_calib_4/result.json`、`dsh_calib_4/solved.json`、`dsh_calib_4/world/world_calib.json`
  - 已写入 URDF `left/right_wrist_camera_joint` 与 `lite-grasp/config/wrist_camera_handeye.json`
- 2026-12-13 10:10 `dsh_calib_5`：头相机 world 标定（10 组三路位姿，平均 T_world_head 与 URDF 差 55.3 mm）+ §6.4 深度/IMU 校验；手眼沿用 dsh_calib_4
  - 产物：`dsh_calib_5/final_extrinsics.json`、`dsh_calib_5/world/world_calib.json`、`dsh_calib_5/world_calib_summary.json`、`dsh_calib_5/head_depth_imu.json`
  - 头相机外参**未写入** URDF（仅归档）
| 2026-12-13 10:11 | dsh_calib_5 | $HOME/.calib/dsh_calib_5 | snapshot |
