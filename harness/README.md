# harness：积木搭建的检查与编排程序

> 状态（2026-12-12）：
> - 第一期（不动机器人）：布局检查、放置顺序、底板坐标换算、参数文件。
> - 第二期：搭建流程。调官方抓放流程、进度与放行记录、取料区、模拟模式（replay）和故障注入、`build --auto`（只在模拟里）。
>   **只在模拟器上测过，还没上真机。**
> - 第三期（没做）：头部相机和 PhysBrain 自动识别（block-observe）、视觉复检（block-verify）、转腕放置（place_with_yaw）。
>
> 整体方案见 [docs/积木复现方案.md](../docs/积木复现方案.md)；给改代码的 AI 看 [AGENTS.md](../AGENTS.md)；调参看 [docs/现场调参指南.md](../docs/现场调参指南.md)。

只用系统 Python（3.10 及以上）和 PyYAML（Ubuntu 上随 ROS 2 装好，`python3-yaml`）。在 team-repo 根目录运行。

## 命令

```bash
python -m harness.cli plan block-lab/block-layout.v3.example.json --text   # 给人看
python -m harness.cli plan block-lab/block-layout.v3.example.json          # 给程序和模型看（JSON）
python -m harness.cli board-fit ~/.team_calib/board_points.json            # 拟合底板位置并保存
python -m harness.cli check-config                                         # 检查参数文件
python3 -m harness.cli reach --board ~/.team_calib/board_frame.json --text   # 放置可达表（要 pinocchio 和官方 lite-grasp）
python -m unittest discover -s tests                                       # 跑全部测试
```

Windows 上把 `python3` 换成 `python`，命令相同。

退出码：0 = 没有错误；1 = 检查发现错误（看输出里的 `issues`）；2 = 输入读不了或参数文件有问题。

### `plan`：检查布局，给出搭建计划

读 `block-lab/3-8x8`（8×8）和 `block-lab/3`（5×5），也兼容旧的 `block-lab/2`（格式见 [block-lab/layout-v3.md](../block-lab/layout-v3.md)），输出：

- `ok`：没有错误。`ready_for_robot`：没有错误，而且真机需要的实测数据都齐了；缺哪些列在 `blocking_unknowns`。
- `layout.needs`：每种颜色需要几块（开工前对着取料区点数用）。
- `order`：放置顺序。布局给的顺序放不了时会自动重排（`source: "reordered"`，并有一条 `REORDERED` 警告）；加 `--keep-order` 则不重排、直接报错。
- `steps`：每一步放哪块，底板坐标、角度（`rotate: true` 表示要转腕）、类型（`ground` 地面 / `stack` 叠放 / `bridge` 搭桥 / `offset` 错位 / `rotated` 有角度）、两个夹持方向的手指空间、世界坐标、下方顶面高度 `z_base_m`、高度够不够得到。
- `issues`：所有问题，按严重程度排序。

| 严重程度 | 含义 |
|---|---|
| `error` | 不能执行，先改布局或输入 |
| `warn` | 能执行但有风险，人要看一眼 |
| `unknown` | 缺实测数据，这项检查没法做——**不是"通过"** |
| `info` | 说明 |

检查项：

| 代码 | 检查什么 |
|---|---|
| `FORMAT*`、`COLOR_COUNT` | 文件格式、每色最多 2 块、编号规则 |
| `OUT_OF_BOARD` | 转过角度后的轮廓是否出了 8×8 实体底板（布局可以是 `block-lab/3-8x8`，也可以是摆在中央的 5×5） |
| `OVERLAP` | 同层两块重叠 |
| `TIGHT_GAP` | 同层间隙小于预计放置误差（需要边长） |
| `FLOATING`、`SUPPORT_NO_CONTACT`、`SUPPORT_LAYER`、`UNDECLARED_CONTACT` | 支撑关系和几何是否一致 |
| `UNSTABLE` | 成品里某块（连同只靠它撑着的上方积木）的重心离支撑区边缘太近或在外面 |
| `SUPPORT_LATER`、`BLOCKED_ABOVE`、`FINGERS_BLOCKED`、`UNSTABLE_DURING_BUILD` | 按顺序一块块放：支撑是否已放、上方是否已被挡住、两个夹持方向的手指是否都被挡、搭到一半是否稳 |
| `NO_FEASIBLE_ORDER` | 换任何顺序都放不了 |
| `SAME_COLOR_CONTACT` | 同色积木相接（视觉复检难） |
| `TOO_HIGH` | 转运时末端要到的高度超过官方能稳定到达的 0.66 m |
| `BLOCK_TOO_BIG` | 积木太大，官方夹爪抓不了 |

手指空间的算法：手指占的区域 = 手指厚度 + 松爪时向外张开的距离 + 放置误差 + 余量，宽度 = 手指宽 + 两侧放置误差；已放好的、同层或更高层的积木碰到这个区域就算挡住。

稳定性是近似：搭桥的积木（同时压在两块上）不计入任何一块的独占负载。

### `board-fit`：用实测点定底板位置

B 按 [docs/B现场数据清单.md](../docs/B现场数据清单.md) 第 7 项用官方 `tri` 测 4 个格子，照 [config/board_points.example.json](../config/board_points.example.json) 的格式写成 `~/.team_calib/board_points.json`，然后运行 `board-fit`。

- 比例固定用积木实测边长，只拟合原点和转角。
- 拒绝保存的情况：测点少于 3 个或共线；+X、+Y 有一个标反了（`HANDEDNESS`）；某个点残差超过 `board_fit.max_residual_mm`（指出是哪个点）。
- 警告：格子尺寸和边长不一致、两轴不垂直、底板高度是用头部相机估的。
- 保存到 `~/.team_calib/board_frame.json`（可用环境变量 `TEAM_CALIB_DIR` 改目录），旧文件先改名成 `.bak.<时间>`。`plan` 默认会读它。

### `reach`：放置可达表

为什么要算：官方 `place_block` 不换臂、保持抓取时的姿态；而用哪条臂，是官方在 `tri` 之后按**抓取点**选的（`choose_arm_strategy`），
没看放置点。所以积木从哪边取，决定了它能放到底板哪些格子。抓起来才发现放不到时，`retreat` 之后官方不再认手里的块，只能 `down` 让它掉下。

这个命令照官方 `place_on_block` 的步骤，用官方 `Kin`（pinocchio + 官方 URDF）离线逐格算一遍：
抓取点上方升到转运高度 → 平移到目标上方 → 下落到放置高度 → 松爪后竖直抬高 → 同高后撤。每步的 IK 容差、
转运高度和抬高高度的搜索方式、后撤的几个方向，都和官方代码一致。
**不发任何指令**：载入官方模块后，先把发指令的函数（`call`、`state` 等）换成报错。

```bash
source ~/lite_ws/tools/env.sh            # 主控上：让 pinocchio 和官方 lite-grasp 可用（路径按实际）
# 底板标定之后：8×8 格子 × 3 层，默认取料点是底板左右边缘外 2 格的前、中、后各一个
python3 -m harness.cli reach --board ~/.team_calib/board_frame.json --text
python3 -m harness.cli reach --board ~/.team_calib/board_frame.json --supply=-6,-2 --supply=6,-2 --layers 3 --out ~/reach.json
# 还没标定底板：在世界坐标里扫网格，决定底板和取料区摆哪（单位米；+x 是左臂一侧，+y 朝机器人）
# --surface-z = 官方默认桌面 0.4425 + 底板厚度（这里按 5 mm 写的，现场量）；官方自测的物体大多在 y = -0.46 ~ -0.68
python3 -m harness.cli reach --world-grid=-0.30,0.30,-0.70,-0.30,0.04 --surface-z 0.4475 --edge-mm 40 \
    --supply-world=0.25,-0.42 --supply-world=-0.25,-0.42 --text
```

怎么看结果：

- 开头的「按臂汇总」：`b` 两边取的块都能放，`l` 只有左臂取的能放，`r` 只有右臂，`x` 都放不到。布局里放在 `l` 格的块，要从左边取料区拿。
- 每个取料点一张表：先写官方会用哪条臂、顶抓还是侧抓、倾角多少（40 mm 积木可能被官方选成侧抓）、抓持偏移；
  格子里 `o` 是够得到，字母是失败在哪一步（`M` 目标上方、`T` 抓取点上方、`L` 下落、`U` 抬高、`C` 后撤）。
- 「参照 左臂/右臂竖直顶抓」两张表和取料点无关，看这条臂本身的范围。
- 只算运动学：不含碰撞、关节速度、阻抗误差。`o` 是必要条件，不是充分条件；边缘格子上真机前先用 `place_block --hover-only` 试。

需要：官方 lite-grasp（`--skill`，或环境变量 `LITE_GRASP_PKG`，或常见位置）、官方 URDF（`--urdf`、`LITE_URDF`，或按官方的找法）、numpy、pinocchio。
没有 cv2 时自动放一个空的占位模块（只为能导入官方代码，计算用不到）。

## 第二期：搭建流程

模型（智能体软件）按 [skills/](../skills/) 里的说明调这些命令。每条命令打印一个 JSON：`status` 是
`done`（完成）/ `need_input`（等框或像素点）/ `failed`（没成功，已收手）/ `refused`（被拒绝，什么都没做）/
`unknown`（结果未知，已锁住），`next` 是建议的下一条命令。

```bash
python3 -m harness.cli doctor                                  # 环境自检（含 pinocchio、官方 URDF、cv2）
python3 -m harness.cli start <布局.json> --sim [场景.json]       # 模拟（replay），Windows 上也能跑
python3 -m harness.cli start <布局.json> --live                 # 真机，只在主控电脑上
python3 -m harness.cli observe [--file 观测.json]                # 看取料区
python3 -m harness.cli up                                      # 官方起栈（要放行）
python3 -m harness.cli pick red-1 [--bbox '[x0,y0,x1,y1]'] [--uv '[u,v]']
python3 -m harness.cli place red-1
python3 -m harness.cli verify red-1
python3 -m harness.cli status [--text]
python3 -m harness.cli retreat | down | resolve | reset red-1
python3 -m harness.cli build --auto                            # 只在模拟里：自动搭完
```

退出码：0 完成；1 没成功或被拒绝；2 输入或环境有问题；3 等输入；4 结果未知、已锁住。

### 两种模式

| | 模拟（`--sim`） | 真机（`--live`） |
|---|---|---|
| 官方流程 | `harness/simflow.py`：命令行、状态文件、退出码、流程闸门都和官方一样 | 官方 `run_grab_flow.sh`（自动在 `~/ws/lite_hackthon_repo/...` 等位置找，或用环境变量 `HARNESS_LITE_GRASP` 指定 lite-grasp 目录） |
| 放行 | 自动 | B 在主控屏幕的 zenity 弹窗里点；没有图形界面就拒绝（B 坐在终端前时可设 `HARNESS_APPROVAL=tty`） |
| 框和像素点 | 模拟器自动给 | 看图的人或模型用 `--bbox`、`--uv` 给（第三期由视觉给） |
| 复检 | 按模拟器里的真实位置判 | B 在弹窗里判 PASS / FAIL |
| 前提 | 无 | 布局没错误、实测数据和底板标定齐（plan 的 `ready_for_robot`） |

模拟场景（`team-sim-scenario/1`）可以设积木尺寸、底板位置、取料区、噪声，以及故障，例如
`{"faults": [{"phase": "grasp", "nth": 1, "effect": "empty"}]}`。故障有 `fail`、`gate_fail`（tri）、`empty`（grasp）、
`drop`（place_block）、`hang`、`hang_after`、`crash`，详见 `runner.py` 和 `simflow.py` 开头。

### 程序强制的规则

| 规则 | 怎么做到的 |
|---|---|
| 只有一个动作发送者 | 动作只经过 `harness.cli`；同一次搭建同一时间只允许一条命令（锁文件） |
| 一步一放行 | 真机上 up、pick、place（含悬停确认）、带积木 down、reset 都要 B 在弹窗里点；命令行参数给不了放行 |
| 结果未知不重发 | 超时、崩溃、状态文件对不上 → 不杀进程、不重发，整个搭建锁住，只能 status 和 resolve（B 在弹窗里选实际情况） |
| 失败就收手 | 官方某步 ok=false 后，按官方规定自动 retreat |
| 支撑先行、先复检再继续 | 支撑块没 PASS 不能抓；有放好未复检的不能抓下一块；复检 FAIL 的上面不能再放 |
| 不拆已搭好的 | detect 和 tri 测出的位置离底板太近就不抓 |
| 抓到的东西要对 | detect 测的高度、合爪后的开度都要和积木边长对得上 |
| 顺序安全 | 按已放好的积木检查：上方被挡、手指伸不进、搭到一半不稳的不放 |
| 做不了的不做 | 要转角度的块不抓（转腕放置是第三期） |

官方流程的结果以官方状态文件 `.grab_state.json` 的 `flow` 为准（官方每步由代码写下判据）；stdout 会被截断，只取图片路径等辅助信息。

### 搭建记录

`~/.team_runs/<编号>/`（环境变量 `TEAM_RUN_DIR` 可改）：`build.json` 状态、`events.jsonl` 事件流水、`calls/` 每次官方调用的完整输出、
`layout.json` 开始时拷的布局、`observations/` 观测、`sim/` 模拟世界。不进 git。

## 文件

| 文件 | 内容 |
|---|---|
| `cli.py` | 命令行入口 |
| `layout.py` | 读布局文件，检查格式，`block-lab/2` 转成统一格式 |
| `structure.py` | 几何和物理检查、放置顺序 |
| `plan.py` | 合成 `plan` 的输出：世界坐标、高度、是否就绪 |
| `board.py` | 底板坐标 ↔ 世界坐标，测点拟合 |
| `geometry.py` | 平面几何（只用标准库） |
| `config.py` | 读参数文件 `config/tuning.yaml`，每项都有允许范围 |
| `issues.py` | 问题条目的格式 |
| `cli_build.py` | 第二期命令 |
| `runner.py` | start（新建搭建、模拟场景）和每条命令的准备 |
| `ledger.py` | 搭建状态（build.json）和规则 |
| `actions.py` | pick、place、verify、retreat、up、down、resolve、reset、observe、auto |
| `official.py` | 调官方 run_grab_flow.sh，判断这一步到底成没成 |
| `simflow.py` | 模拟的官方流程（和官方同样的命令行、状态文件、闸门），可注入故障 |
| `approval.py` | 放行：zenity 弹窗、终端、模拟 |
| `supply.py` | 观测格式、取料区候选、挑哪一块 |
| `store.py` | 搭建记录目录、原子写、锁 |
| `reach.py`、`cli_reach.py` | 放置可达表：照官方 `place_on_block` 的步骤，用官方运动学离线逐格算 |

改参数只改 [config/tuning.yaml](../config/tuning.yaml)；还没实测的写 `null`，相关检查会报 `unknown`。
