# 标定 dsh_calib_4

- 创建: 2026-12-13 09:18:02
- 范围: 双臂 eye-in-hand 手眼标定（各 16 视角）+ 头相机 world 标定
- 数据: `result_left.json` / `result_right.json`（两臂各 16 视角原始观测）、`result.json`（合并）、`solved.json`（fx 扫掠对比）、`apply_source.json`（实际应用的方法）
- 照片: `left_XX.jpg` / `right_XX.jpg`（每个姿态一张）、`head_board.jpg`
- 证据: `board_check/`（板模型残差+深度闭合）、`camid/`（左右腕相机判定）、`survey/`（两臂姿态普查）、`precheck/`（体检）
- 产物: `final_extrinsics.json`、`world_calib_summary.json`

> 所有标定数据只存 ~/.calib。
