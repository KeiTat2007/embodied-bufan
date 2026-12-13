# 给 AI 助手的说明（改代码或调参数之前先读完）

这个仓库是黑客松队伍的积木搭建程序：读网页设计的积木布局，调主办方的官方机械臂流程（lite-grasp），一块一块抓起来、放到位、复检。
**它会让真的机械臂动。** 改错了可能撞坏机器人或积木，所以下面的规则必须遵守。

## 你可以改的

1. **参数**：只改 `config/tuning.yaml`（和改进版的 `config/fastbuild.yaml`）里的数字。每项的单位、含义写在注释里；允许范围在 `harness/config.py` 的 `SPEC` 里。
   - 改之前先读 [docs/现场调参指南.md](docs/现场调参指南.md)，按"现象 → 改哪个参数 → 每次改多少"来，一次只改一项。
   - `null` 表示还没实测。实测后换成数字，不要编一个数填进去。
2. **文档**：`docs/`、`skills/*/SKILL.md` 里写错的地方。
3. **布局文件**：`block-lab/` 网页导出的 JSON。

## 你不能改的

- `harness/config.py` 的 `SPEC` 范围：不要为了"能跑"放宽它。超范围说明参数错了，或者现场情况需要人来判断。
- 安全规则：`harness/ledger.py`（谁能抓、谁能放、锁住）、`harness/actions.py`（每一步的检查、失败后收手、结果未知就锁住）、
  `harness/approval.py`（放行只能由人在弹窗里给）、`harness/official.py`（怎么判断官方流程成没成）。
  这些地方的检查一条都不能删、不能绕。
- 主办方的官方代码（`lite_hackthon_repo`，不在本仓库）。
- 改进版 `fastbuild/` 的同类代码：`fastbuild/flow.py`（检查、收手、锁住、放行收回）、`fastbuild/runtime.py`（怎么调官方流程）、
  `fastbuild/sitepatch/`（只许改 tri 的等待时间）。规则同上，一条都不能删。
- 不要新增直接调 `run_grab_flow.sh`、`grab_flow.py`、`ros2` 或机械臂接口的代码。动作只能经过 `python3 -m harness.cli` 或 `python3 -m fastbuild.cli`
  （`fastbuild/wristproj.py` 只读一次关节角做投影，不发运动指令）。
- 不要加"自动重试被锁住的动作""跳过复检""跳过放行"之类的选项。

如果你觉得某条规则挡住了正常工作，**停下来把理由告诉人**，不要自己改。

## 在主控上接真机

官方相机标定已经在主控上做完。检查标定、导入我们的现场数据（积木边长、手指尺寸、底板 `board_frame.json`）、真机搭建，
按 [docs/真机运行与标定导入.md](docs/真机运行与标定导入.md) 一步步做。要点：不重新标定、不改 `~/.calib/` 和官方文件；
`--board` 给 `~/.team_calib/board_frame.json`；会动机器人的步骤先告诉用户、等用户同意。

## 改完怎么验证

在仓库根目录运行（主控 Ubuntu 用 `python3`，Windows 用 `python`）：

```bash
python3 -m harness.cli check-config                 # 参数文件合法吗
python3 -m fastbuild.cli check-config               # 改进版的参数文件
python3 -m unittest discover -s tests               # 全部测试（约 2–3 分钟）
python3 -m harness.cli plan block-lab/block-layout.v3.example.json --text
```

改了参数，还要在模拟里走一遍（不连真机）：

```bash
TEAM_RUN_DIR=/tmp/harness_try python3 -m harness.cli start block-lab/block-layout.v3.example.json --sim
TEAM_RUN_DIR=/tmp/harness_try python3 -m harness.cli build --auto
TEAM_RUN_DIR=/tmp/harness_try python3 -m harness.cli status --text
```

测试不全过，就不要提交。

## 出了问题去哪看

- 每次搭建的记录：`~/.team_runs/<编号>/`（改进版在 `~/.team_runs_fast/<编号>/`，另有 `vision/` 标注图，`python3 -m fastbuild.cli report --text` 看耗时）
  - `build.json`：每块积木的状态、手里拿着什么、是否被锁住；
  - `events.jsonl`：每条命令、每次放行、每次官方调用，一行一条；
  - `calls/NNN_<步骤>.out`、`.err`：每次调官方脚本的完整输出。
- 官方流程自己的记录：官方工作区的 `.grab_state.json` 和 `grasp_runs/sessions/<会话>/flow_trace.jsonl`。

把这些文件的相关几行发给队友（A），比描述现象更有用。

## 提交

这个仓库是**公开的**。提交前确认没有 key、token、内网 IP、接入卡信息、标定文件（`~/.team_calib/`、`~/.calib/` 都不进仓库）。
只提交你改过并验证过的文件；`git status` 里别人没提交的改动不要带上。
