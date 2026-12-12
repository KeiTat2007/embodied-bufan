---
name: block-status
description: 积木搭建的总控：开始一次搭建、查看进度和下一步、起栈收工、收手、结果未知后解锁。
whenToUse: 开始搭积木、不知道下一步做什么、命令返回 unknown 或被锁住、要起栈（up）、收工（down）、收手（retreat）、问"搭到哪了"时加载。每做完一个动作都可以先看这里的 status。
---

# block-status：搭建总控

所有命令都在 team-repo 根目录运行：`python3 -m harness.cli <命令>`。每条命令打印一个 JSON。

## 必须遵守（程序也会强制）

1. **只用 `python3 -m harness.cli` 发动作。** 不要直接运行官方 `run_grab_flow.sh`、`ros2`、`grab_flow.py`，也不要改坐标去"凑"。
2. **看 `status` 和 `next` 决定下一步。** `next` 是程序算好的建议命令。
3. **`status` 是 `unknown` 时立刻停。** 不要重发刚才的命令。只能运行 `status`，然后请 B 到现场看，再运行 `resolve`（由 B 在弹窗里选实际情况）。
4. **`refused` 表示被拒绝、什么都没做。** 按 `message` 说的原因处理；B 没放行就停下来问 B。
5. 放行弹窗只有 B 能点，你不能替 B 放行。

## 命令

| 命令 | 做什么 | 会不会动 |
|---|---|---|
| `start <布局.json> --sim [场景.json]` | 开始模拟搭建（不连真机） | 不会 |
| `start <布局.json> --live` | 开始真机搭建（只在主控电脑上；布局检查要没错误、实测数据要齐） | 不会 |
| `status`（加 `--text` 给人看） | 当前进度、手里有什么、做到一半的动作、是否被锁住、下一步建议 | 不会 |
| `doctor` | 环境自检：参数文件、底板标定、官方 lite-grasp 在哪、pinocchio 能否读出官方 URDF、cv2、放行弹窗能不能用 | 不会 |
| `up` | 官方起栈（要 B 放行） | 会 |
| `retreat` | 官方收手：竖直抬高后撤；放弃做到一半的抓/放 | 会 |
| `down` | 官方收工；手里有积木时要 B 放行（积木会随卸力掉下） | 会 |
| `resolve` | 被锁住后解锁：B 在弹窗里选实际情况 | 不会 |
| `reset <id>` | 抓失败满次数（failed）或复检 FAIL（verify_failed）的积木，B 拿走放回取料区后，在弹窗里确认，重新计为待抓 | 不会 |
| `build --auto` | 只在模拟里：按计划自动搭完，用来演练 | 模拟 |

## 一次搭建的顺序

```
start → (observe) → up → pick A → place A → verify A → pick B → … → down
```

- 一块没复检 PASS，不能抓下一块。
- 一块的支撑块没复检 PASS，不能抓它。
- 要转角度的块（`rotate: true`）现在不能做，`status` 的 `waiting` 会说明。

## 成功的样子

```json
{"ok": true, "status": "done", "complete": true, "next": ["down"], "message": "全部复检 PASS，搭完了。"}
```

## 失败样例：结果未知

```json
{"ok": false, "status": "unknown",
 "message": "place_block 超过 420 秒还没结束。没有杀进程，也不会重发；机械臂可能停在半路，要人到现场核实。搭建已锁住：…",
 "next": ["status", "resolve"]}
```

这时：运行 `status` 把情况告诉 B；B 看完现场后运行 `resolve`，B 在弹窗里选"已放下 / 还在夹爪里 / 掉了"。之后如果下一个动作被官方闸门拒绝，先 `retreat`。

## 退出码

0 完成；1 没成功或被拒绝；2 输入或环境有问题；3 等输入（框或像素点）；4 结果未知、已锁住。
