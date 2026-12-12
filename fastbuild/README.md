# fastbuild：改进版搭建流程（和 harness 平行）

`harness/` 是基线版本：每块积木要看图的模型（或人）给 3 次像素输入、B 点 4 次弹窗。
`fastbuild/` 是改进版本：**像素输入由颜色分割自动给，PhysBrain 做后备和核对，模型只在出错和拿不准时介入，放行合并**。
两套代码互不影响：fastbuild 复用 harness 的布局、账本、规则检查、官方流程调用和模拟器，**没有改 harness 的任何文件**；运行记录也分开放（`~/.team_runs_fast/`）。
同一个布局可以两边各跑一遍，用 `report` 对比耗时。

> 现状（2026-12-12）：**只在模拟器上验证过**（测试见 `tests/test_fast_*.py`）。颜色阈值、腕部投影、PhysBrain 都还没在真机和场馆网络上试过。
> 上真机之前按下面「现场第一次用」做。

## 和 harness 的区别

| | harness（基线） | fastbuild（改进） |
|---|---|---|
| detect 的框 | 模型或人看头部图给 | 颜色分割自动给；有多个同色候选时，detect 不过（高度不对、离底板太近）就换下一个，不结束这次抓取 |
| tri 的点 | 模型或人看腕部图给 | 颜色分割取顶面中心，另外带上 `--mask` 轮廓；没过就去掉轮廓重试一次，再不行才要人给 |
| 腕部图里有两块同色 | 靠人分辨 | 用官方运动学把头部相机估的位置投影进腕部图，**同色几块一起整体平移配对**（头部相机的偏差对同一帧里的几块基本一样） |
| grasp 的点 | 模型或人给 | 颜色分割自动给（预估点用 tri 的结果，误差几毫米） |
| PhysBrain | 没接 | `pb_mode=1`：颜色分割找不到或拿不准时问它；`pb_mode=2`：头部图每次都问，和颜色分割交叉核对 |
| 弹窗 | 每块 4 次（抓、放、悬停确认、复检） | 自动搭建开始时放行 1 次（含 up）；前 `hover_confirm_first` 块悬停确认；每块复检 1 次。出错就收回放行 |
| 自动搭建 | 只在模拟里 | 模拟和真机都能用；真机默认一失败就停（`stop_on_fail`） |
| tri 开头等 15 s | 官方固定 | 可选改短（`tri_settle_s`，默认不改；改之前要做重复性验收） |
| 耗时 | 看官方 `flow_trace.jsonl` 自己算 | `report` 直接出每块、每步的时间 |

规则和 harness 一样，一条没少：结果未知就锁住、支撑块没复检 PASS 不能抓、有放好没复检的不能抓、要转角度的不抓、离底板太近的不抓、高度和合爪开度要和边长对上、失败自动收手、官方收手后不认手里的积木。

## 命令

在仓库根目录运行（主控 Ubuntu 用 `python3`，Windows 用 `python`）：

```bash
python3 -m fastbuild.cli check-config                      # 检查 config/fastbuild.yaml
python3 -m fastbuild.cli doctor                            # 环境自检（不动机器人）
python3 -m fastbuild.cli vision <图片> --kind head          # 在一张图上跑颜色分割，存标注图（不动机器人）

# 模拟（不连真机）
python3 -m fastbuild.cli start block-lab/block-layout.v3.example.json --sim
python3 -m fastbuild.cli auto
python3 -m fastbuild.cli report --text

# 真机（主控电脑）
python3 -m fastbuild.cli start <布局> --live --board <底板测点.json>
python3 -m fastbuild.cli auto --max-blocks 1               # 一次搭一块，每块回报一次
python3 -m fastbuild.cli status --text
```

`auto` 停下来时看返回的 `status`：

| status | 意思 | 怎么办 |
|---|---|---|
| `done` | 搭完了，或者搭够了 `--max-blocks` 块 | 再 `auto` 接着搭；全部搭完就 `report`、`down` |
| `need_input` | 视觉拿不准（`need.why` 写了原因，`need.annotated` 是标注图） | 看 `need.image`，按提示 `pick <id> --bbox ...` 或 `pick <id> --uv ...` 补一次，然后再 `auto`（放行保留） |
| `failed` | 抓空、tri 不过等，已经自动收手 | 看 `message`；取料区摆得对不对、积木是否被碰歪。然后再 `auto`（会重新弹窗放行） |
| `unknown` | 官方结果不确定，已锁住 | **不要重发**，`status`，请 B 看现场后 `resolve` |
| `refused` | 规则不允许，或 B 没放行 | 看 `message` |

其他命令（`up`、`down`、`retreat`、`resolve`、`reset`、`observe`、`verify`、`place`）和 harness 同名同用法。

## 现场第一次用（按顺序）

1. **先让官方流程跑通**：按 `docs/最小验证.md`「上真机：走官方流程」抓放一块。抓放偏了先按 `docs/抓放误差排查与修正.md` 修，fastbuild 解决不了标定问题。
2. **调颜色阈值**（不动机器人）：
   - 头部图：官方 `detect` 每次都存在 `grasp_runs/sessions/<会话>/dsh_detect/<tag>.jpg`；
   - 腕部图：同一会话目录里 `demo`、`pre` 存的图。
   - 对每张图运行 `python3 -m fastbuild.cli vision <图片> --kind head`（腕部图用 `--kind wrist`），打开 `*_fast.png` 看每块积木是不是被框对、十字是不是在顶面中心。
   - 不对就改 `config/fastbuild.yaml` 的 `vision.colors`（H 是色相 0–360，S、V 是 0–1）。白色和黑色最容易出问题：白色看 `s_max`、`v_min`；黑色看 `v_max`，黑色积木顶面和侧面常连成一片，十字会偏，`tri` 不过时会停下要人点。
   - 场馆灯光下多拍几张（不同位置、有阴影的）都要框对。
3. **摆取料区**：同色两块之间**至少隔 10 cm**，最好 15 cm，不要贴着别的积木。配对能分清同色，但隔得越开越稳。
4. **模拟演练一遍**：`start <布局> --sim` → `auto`，确认 `report` 里 `要输入` 全是 0。
5. **真机先一块**：`start <布局> --live` → `auto --max-blocks 1`。B 在弹窗里放行；第一块会悬停，B 看位置对不对再确认。搭好后复检。看 `report --text` 和 `~/.team_runs_fast/<编号>/vision/` 下的标注图。
6. 顺利再 `auto` 搭剩下的；想更快再考虑 `tri_settle_s`（见下）。

## 用 DSH 跑（模型只做决策）

最上层用 DSH（接主办方 API）按 [skills/fast-build/SKILL.md](../skills/fast-build/SKILL.md) 操作：循环 `auto --max-blocks 1`，停下来时看图补框或点，失败和结果未知时转告用户。fastbuild 的 Python 代码本身不调大模型。

- **搭建时 DSH 只放 fast-build 这一个 skill**：不要同时加载官方 lite-grasp 的 `SKILL.md`（触发词和 fast-build 重叠，模型若直接调官方步骤，会改掉官方 `.grab_state.json`，fastbuild 的账本就跟不上，比如不知道手里拿着积木），也不要同时放 harness 的 6 个 `block-*`。
- 标定和第一次官方抓放，用 DSH 打开官方工作区 `lite_ws`（官方 skill 在 `lite_ws/.dsh/skills/`）；搭建时用 DSH 打开 team-repo，并确认 `~/.dsh/skills/` 下没有 lite-grasp。
- DSH 能执行任意命令，"只许调 `fastbuild.cli`"只靠 SKILL.md 约束；如果 DSH 能限制可执行的命令，只放行 `python3 -m fastbuild.cli`。

## 参数（`config/fastbuild.yaml`）

改完运行 `check-config`。范围写在 `fastbuild/config.py` 的 SPEC 里，超出范围程序拒绝运行。

- `fast.hover_confirm_first`：前几块悬停确认（默认 1）。
- `fast.stop_on_fail`：真机一失败就停（默认 1）。
- `fast.max_blocks_per_call`：一次 `auto` 最多搭几块（默认 0 = 搭完）。
- `fast.tri_settle_s`：`tri` 开头的等待秒数，`null` = 官方的 15 s。设了数字后，fastbuild 调官方脚本时会把 `fastbuild/sitepatch/` 放到 `PYTHONPATH` 最前面，Python 启动时把官方 `refine_target_by_tri` 的 `settle_s` 默认值换掉；**不改官方文件**。改之前必须按 `docs/抓放误差排查与修正.md` 第 5 步，用同一块积木 `tri` 三次，两两相差不超过 5 mm。
- `fast.pb_mode`：0 不用 PhysBrain；1 拿不准时才问（默认）；2 头部图每次都问。PhysBrain 的地址和 token 从环境变量 `PB_URL`、`PB_TOKEN` 读（写在主控的 `~/local_env.sh`，**不要写进仓库**）。
- `fast.projector`、`fast.detect_others`：同色配对用的投影和"先 detect 其他同色积木"。关掉以后，腕部图里只有一块同色积木才会自动选。
- `vision.*`：颜色阈值、面积范围、配对容差等，每项的意思见注释。

## 各文件

| 文件 | 作用 |
|---|---|
| `vision.py` | 颜色分割（只用 numpy；有 cv2 或 scipy 时连通域更快）：色块、外框、顶面中心、轮廓 |
| `pixels.py` | 决定给官方流程的框和点：头部候选排序、腕部同色配对、PhysBrain 后备 |
| `physbrain.py` | PhysBrain MCP 客户端（只用标准库）：`pb_locate`、忙时按 `retry_after_s` 等 |
| `wristproj.py` | 用官方运动学把世界点投影到腕部图（只读一次关节角，不发运动指令） |
| `flow.py` | 抓（自动给像素、换候选、tri 重试）、放（悬停只在前几块）、自动搭建（合并放行） |
| `runtime.py` | 开始和打开一次搭建（运行记录目录、官方流程或模拟器、tri 等待补丁） |
| `simcam.py` | 模拟器的相机：在 harness 模拟器外面包一层，渲染真的头部图和腕部图（含头部相机 5 cm 偏差、夹爪手指） |
| `sitepatch/sitecustomize.py` | 可选的 tri 等待时间补丁（只有设了 `tri_settle_s` 才生效） |
| `timing.py` | 耗时报表；harness 的搭建也能看：`report <编号> --root ~/.team_runs` |
| `cli.py` | 命令行 |

## 还没验证的

- 颜色阈值是按合成图定的，场馆灯光下一定要用真图重调（上面第 2 步）。
- 腕部投影（`wristproj.py`）的坐标约定按官方 `tri` 的代码核对过（射线 = `Rc @ 去畸变像素`），但没在真机上跑过；跑不起来时会退回"只有一块同色才自动选"，不会乱选。
- PhysBrain 客户端只对本地假服务测过，没连过场馆的 PhysBrain。
- `tri_settle_s` 补丁只对假模块测过。
