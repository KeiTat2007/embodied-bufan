---
name: block-plan
description: 检查积木布局能不能搭、按什么顺序搭、每块放到机器人坐标的哪里；拟合底板位置；检查参数文件。都不动机器人。
whenToUse: 拿到或改了布局文件（block-lab 网页导出的 JSON）、问"这个能不能搭""先放哪块""够不够得到"、B 测完底板 4 个点要算底板位置、改了参数文件时加载。
---

# block-plan：布局检查和搭建计划（不动机器人）

在 team-repo 根目录运行。只读，随时可以跑。

## 命令

```bash
python3 -m harness.cli plan <布局.json> --text      # 给人看
python3 -m harness.cli plan <布局.json>             # JSON：ok、ready_for_robot、order、steps、issues
python3 -m harness.cli board-fit ~/.team_calib/board_points.json   # B 测完底板 4 个点后
python3 -m harness.cli check-config                 # 改了 config/tuning.yaml 后
```

## 怎么读 plan 的结果

- `ok: false`：布局有错误（`issues` 里 severity 为 `error` 的），**不能搭**，要改布局。
- `ready_for_robot: false`：真机还缺实测数据，缺什么看 `blocking_unknowns`。模拟不受影响。
- `order.ids`：放置顺序。布局顺序放不了时会自动重排，并有一条 `REORDERED` 警告。
- `steps[i].rotate: true`：要转腕，现在还做不了（第三期）。
- `steps[i].reach: "too_high"`：太高，机械臂够不到。
- `layout.needs`：每种颜色要几块，取料区要摆够。

`unknown` 不是"通过"，是缺数据没法判断。

## 失败样例

```json
{"ok": false, "issues": [{"severity": "error", "code": "TOO_HIGH",
  "message": "第 7 个放 red-2（第 4 层）：转运时末端至少要到 0.672 m，超过能稳定到达的 0.66 m"}]}
```

处理：改布局，把这块放低。不要改 `reach.max_tip_z_m`，那是官方实测的上限。
