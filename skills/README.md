# Skill 总览：官方已有的，和我们要写的

> 状态（2026-12-12）：官方 skill 已核实（主办方仓库 `lite_hackthon_repo` 的 `0be6999`）。我们的 6 个 skill 的 `SKILL.md` 已写，
> 背后的程序见 [harness/README.md](../harness/README.md)。**只在模拟器上测过，还没上真机。** block-observe 的自动识别、block-verify 的视觉复检、
> 转腕放置是第三期，现在真机上由人或模型看图给框、由 B 判复检。整体方案见 [docs/积木复现方案.md](../docs/积木复现方案.md)。

智能体软件（DSH、Qoder 等，接主办方模型）读取这些 skill，决定下一步调哪个。我们的 skill 放在本目录 `skills/<名称>/SKILL.md`；用哪个智能体软件，就把它们链接或复制到该软件的 skill 目录。官方 skill 在主控电脑主办方仓库的 `lite_ws/.dsh/skills/` 下，**不复制进本仓库**。

## 一、官方已有（2 个）

### `lite-grasp`：抓取与放置

唯一入口是 `scripts/run_grab_flow.sh <步骤>`。它自带流程闸门：步骤顺序不对会被拒绝（退出码 7），并返回 `next_allowed`，告诉你下一步允许做什么。

合法顺序：`up → detect → plan → demo → tri → pre → grasp → place | place_block → detect …`

| 步骤 | 做什么 | 我们怎么用 |
|---|---|---|
| `preflight.sh ensure` | 检查 DDS 域、CAN、标定 | 每次开工先跑 |
| `up` / `down` | 拉起 / 收起控制栈和机械臂 | 开工、收工时用 |
| `detect <tag> '[x0,y0,x1,y1]'` | 在头部图像的框内测目标，拟合桌面 | **框由我们的 `block-observe` 给出** |
| `plan` | 选左臂还是右臂 | 原样用 |
| `demo` | 机械臂移到观察位 | 原样用 |
| `tri '[u,v]' 60` | 用腕部相机从两个视角三角测量，修正 xy | 原样用 |
| `pre` | 移到抓取前位置 | 原样用 |
| `grasp '[u,v]'` | 带接触检测下探、合爪、抬起验证 | 原样用 |
| `place_block '{"x":..,"y":..}' <下方顶面z>` | 移到 (x, y) 上方，接触下探，低力松爪 | 放到桌面或另一块上。**不带角度** |
| `place` | 扔进容器 | 不用 |
| `retreat` | 安全撤回 | 任何一步失败后都可以用 |

辅助工具：`third_view_measure.py` 用另一条臂的腕部相机测一个点；`place_block --hover-only` 移到目标上方就停。两者都可以用来核对放置点。

### `lite-camera-calibration`：相机标定

腕部相机手眼标定，以及头部、手部相机到世界坐标的标定，工具有 `calib_env_check`、`calib_capture`、`calib_solve`、`calib_verify`、`calib_apply`。B 在现场跑一次，产物存在 `~/.calib`。它**不提供**底板的原点和轴向，这部分要 B 另外实测。

## 二、我们要写的（6 个）

每个 skill 背后都是同一个程序 `python -m harness.cli <命令>`。安全规则（支撑先行、一步一放行、结果未知不重发）都写在这个程序里，不靠模型自觉。

| 文件夹 | 做什么 | 依赖官方 | 会不会动 | 状态 |
|---|---|---|---|---|
| `skills/block-plan/` | 读布局 JSON，校验越界、重叠、支撑关系，排顺序，换算成米；超出支持范围时在动手前指出具体是哪一步 | 无 | 不会 | 程序和 `SKILL.md` 已写（`plan`、`board-fit`、`check-config`） |
| `skills/block-observe/` | 拍一帧头部图像，五种颜色各问一次 PhysBrain，用 OpenCV 复核颜色和轮廓，再取深度，输出位置、朝向和**给 `detect` 用的像素框** | 无（直接用主控 MCP 和 PhysBrain） | 不会 | `observe` 已写：模拟自动生成观测，真机用 `--file` 登记观测文件；头部相机 + PhysBrain 自动识别是第三期 |
| `skills/block-pick/` | 抓起指定颜色的那块：按官方顺序调 `detect → plan → demo → tri → pre → grasp`，每步检查返回结果 | `lite-grasp` | 会 | 已写（`pick`）：按官方顺序逐步调用，真机上框和像素点由看图的人或模型给 |
| `skills/block-place/` | 把第 N 步的目标换算成 `place_block` 的 (x, y) 和下方顶面高度（第一层取桌面，第二层取下层块顶面）；要角度时改走我们的 `place_with_yaw()`（到放置点上方后转腕） | `lite-grasp` | 会 | 已写（`place`）：先悬停、B 确认再放；转腕放置是第三期 |
| `skills/block-verify/` | 放完后重新拍照定位，和目标比较位置、高度和角度（按 90° 对称），返回 PASS / FAIL / UNKNOWN | 无 | 不会 | 已写（`verify`）：真机由 B 在弹窗判 PASS / FAIL，模拟按真实位置判；视觉复检是第三期 |
| `skills/block-status/` | 查已完成的步骤、各步复检结果、放行记录、当前允许的下一步，给模型做决策用 | 无 | 不会 | 已写（`start`、`status`、`up`、`down`、`retreat`、`resolve`、`reset`、`build --auto`） |

兜底：`python -m harness.cli build --auto` 不经大模型，按固定顺序调用上面这些命令。

改进版：[`skills/fast-build/`](fast-build/SKILL.md) 背后是 `python -m fastbuild.cli`（见 [fastbuild/README.md](../fastbuild/README.md)）。框和像素点由颜色分割自动给，模型只在视觉拿不准、失败或结果未知时介入；和上面 6 个 skill 是两套，同一次搭建只用一套。

每个 `SKILL.md` 都要写清：什么时候用、输入、允许的命令、成功的证据、失败时返回什么，并附一个失败样例。格式照官方 `lite-grasp/SKILL.md` 的开头写（`name`、`description`、`whenToUse`）。

## 三、和官方规则的两处冲突（要 B 现场确认）

1. 官方要求 `place_block` 的 xy **来自腕部相机测量**，而我们的放置点来自布局加底板标定。解决办法：放之前用 `place_block --hover-only` 移到目标上方，再用 `third_view_measure.py` 核对；偏差超出容差就停，不硬放。
2. 官方的 `detect` 每抓一块都要先在头部图像上框出目标，原本是人或模型看图手动框。我们改由 `block-observe` 从 PhysBrain 的点和 OpenCV 轮廓算出框，要在真机上确认这个框符合 `detect` 的要求。
