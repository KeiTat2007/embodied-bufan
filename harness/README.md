# harness：积木搭建的检查与编排程序

> 状态（2026-12-12）：第一期已写完，**都不动机器人**：布局检查、放置顺序、底板坐标换算、参数文件。
> 调用官方抓放流程、进度与放行记录、模拟模式、视觉复检在后面几期。整体方案见 [docs/积木复现方案.md](../docs/积木复现方案.md)。

只用系统 Python（3.10 及以上）和 PyYAML（Ubuntu 上随 ROS 2 装好，`python3-yaml`）。在 team-repo 根目录运行。

## 命令

```bash
python -m harness.cli plan block-lab/block-layout.v3.example.json --text   # 给人看
python -m harness.cli plan block-lab/block-layout.v3.example.json          # 给程序和模型看（JSON）
python -m harness.cli board-fit ~/.team_calib/board_points.json            # 拟合底板位置并保存
python -m harness.cli check-config                                         # 检查参数文件
python -m unittest discover -s tests                                       # 跑全部测试
```

Windows 上把 `python3` 换成 `python`，命令相同。

退出码：0 = 没有错误；1 = 检查发现错误（看输出里的 `issues`）；2 = 输入读不了或参数文件有问题。

### `plan`：检查布局，给出搭建计划

读 `block-lab/3`（也兼容旧的 `block-lab/2`，格式见 [block-lab/layout-v3.md](../block-lab/layout-v3.md)），输出：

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
| `OUT_OF_BOARD` | 转过角度后的轮廓是否出了 5×5 底板 |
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

改参数只改 [config/tuning.yaml](../config/tuning.yaml)；还没实测的写 `null`，相关检查会报 `unknown`。
