# 仿真通过视频

布局：`team-repo/block-lab/block-layout.v3.demo.json`（双块搭桥 + 同色叠放，7 块，3 层）。
代码：team-repo `f00fdbc`（工作区另有未提交的 reach 改动，和 fastbuild 无关）。
测试：同一份代码 `python -m unittest discover -s tests`，**262 项全部通过**（日志 `tests_20261212_2135.log`）。

## run_20261212_225054（最新：搭桥 + 角度摆放，含 3D 版）

布局：`layouts/bridge_yaw.json`（在演示布局上给 4 块加角度：white-1 30°、yellow-1 −20°、yellow-2 45°、red-2 45°；
red-1 仍是横跨 green-1 和 black-1 的桥面）。代码：team-repo `354c2f0`（转腕放置 `fastbuild/yawplace.py`，模拟里走 `simflow --yaw`）。
`fastbuild auto` 全自动搭完，**7/7 复检 PASS**，转角的 4 块最终角度误差 ≤ 1.1°。

| 文件 | 内容 |
|---|---|
| `sim_pass_3d.mp4` | 3D 动画（1920×1080，71.5 s）：转腕放置时，夹爪在目标块上方原地转动，积木跟着一起转，底板上画出角度弧和目标角度 |
| `sim_pass.mp4` / `sim_pass.gif` | 平面版 |
| `states.jsonl`、`run_log.jsonl`、`runs/` | 快照（含每块目标角度）、步骤日志、搭建记录 |

转腕的高度和时长按 `yawplace` 的做法画：积木底面高出下方顶面一个边长 + 1 cm，在目标正上方原地转，转完再竖直下落。
转多少度取模拟器实际转的角度（Δ 或 Δ±90°）。

## run_20261212_221324（不带角度，含 3D 版）

`fastbuild auto` 模拟全程自动搭完，**7/7 块复检 PASS**，零人工输入。

| 文件 | 内容 |
|---|---|
| `sim_pass_3d.mp4` | **3D 动画版**（1920×1080，30 fps）：环绕镜头、双臂机器人、阴影，逐步演示识别 → 腕部三角化 → 抓取 → 悬停确认 → 放置 → 复检 PASS |
| `sim_pass.mp4` / `sim_pass.gif` | 平面版：模拟头部相机俯视图 + 腕部图 + 每块状态，每调一步官方流程一帧 |
| `final.png`、`frames/` | 平面版的最后一帧和逐帧 PNG |
| `states.jsonl` | 每一步之后的场景快照（积木位置、手里的块、每块状态），3D 版由它生成 |
| `run_log.jsonl` | 每步的阶段、成败、目标块，以及每条 CLI 命令的返回 |
| `runs/` | fastbuild 的搭建记录（build.json、events、模拟世界和腕部图） |

3D 版里**积木的位置、抓的是哪块、每块状态都来自模拟器的真实结果**；机器人外形、手臂姿态和动作快慢是示意画的，
不是真机运动学，时间也不代表真机。琥珀色框 = 给同色邻块测位置（供腕部图配对），青色框 = 当前目标。

## run_20261212_215000（较早一次，同样 7/7 PASS）

只有平面版：`sim_pass.mp4`、`sim_pass.gif`、`final.png`、`frames/`、`run_log.jsonl`、`runs/`。

## 脚本

| 脚本 | 用法 |
|---|---|
| `record_sim.py` | 跑一次模拟搭建并录平面版和快照：`python record_sim.py [布局.json]`，输出 `run_<时间>/` |
| `make_mp4.py` | 平面版逐帧 PNG 合成 MP4（帧时长和 GIF 一致）：`python make_mp4.py <run 目录>` |
| `render3d.py` | 由 `states.jsonl` 渲染 3D 版：`python render3d.py <run 目录> [--size 1920x1080] [--speed 1.5] [--workers 12]`；`--preview 10,20` 只出这几秒的 PNG |

编码用 `imageio-ffmpeg`（pip 装，自带 ffmpeg 9.0.2）。3D 版是 numpy + Pillow 软件渲染，1080p 每帧约 1.3 s，默认 12 个进程并行。
