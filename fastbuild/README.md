# fastbuild：改进版搭建流程（和 harness 平行）

`harness/` 是基线版本：每块积木要看图的模型（或人）给 3 次像素输入、B 点 4 次弹窗。
`fastbuild/` 是改进版本：**PhysBrain 认块、颜色分割出几何（框、顶面中心、轮廓），DeepSeek 只做决策，两者对不上时由 B 在图上点选，放行合并**。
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
| PhysBrain | 没接 | 默认 `pb_mode=2`：头部图、腕部图每次都问它（一句话加图，给一个点），点要落在同色色块上才用那个色块；对不上就停下等 B 点选。它连不上或超时，只用颜色分割。`pb_mode=1`：只在颜色分割认不出时问 |
| 停下要输入时谁给坐标 | 看图的模型或人 | **只由 B**：`pick <id> --click` 弹出那张图，B 用鼠标框或点；没有桌面时 B 口头给坐标。DeepSeek 不读图给坐标 |
| 弹窗 | 每块 4 次（抓、放、悬停确认、复检） | 自动搭建开始时放行 1 次（含 up）；前 `hover_confirm_first` 块悬停确认；每块复检 1 次。出错就收回放行 |
| 自动搭建 | 只在模拟里 | 模拟和真机都能用；真机默认一失败就停（`stop_on_fail`） |
| tri 后换臂、改侧抓 | — | 官方 tri 过了会重选臂和抓法；fastbuild 跟着用新的臂做 pre 图投影、记"哪条臂拿着"。侧抓默认照常抓（`fast.allow_side`） |
| 命令被中途杀掉 | — | 调官方时把子进程 pid 记在 `inflight.json`；fastbuild 被打断（比如 DSH 命令超时）后，下一条命令发现它还在，就锁住搭建，等官方进程结束、B 看过后 `resolve`。`status` 里的 `inflight` 能看到 |
| tri 开头等 15 s | 官方固定 | 可选改短（`tri_settle_s`，默认不改；改之前要做重复性验收） |
| 耗时 | 看官方 `flow_trace.jsonl` 自己算 | `report` 直接出每块、每步的时间 |
| 放置角度 | 要转角的块不抓（官方 place_block 不能指定角度） | 转腕放置（`yawplace.py`）：到目标上方原地转腕再下落，见下面「转腕放置」 |

规则和 harness 一样，一条没少：结果未知就锁住、支撑块没复检 PASS 不能抓、有放好没复检的不能抓、要转角度又不能转腕放置（`yaw.mode: 0`）的不抓、离底板太近的不抓、高度和合爪开度要和边长对上、失败自动收手、官方收手后不认手里的积木。

## 命令

在仓库根目录运行（主控 Ubuntu 用 `python3`，Windows 用 `python`）：

```bash
python3 -m fastbuild.cli check-config                      # 检查 config/fastbuild.yaml
python3 -m fastbuild.cli doctor                            # 环境自检（不动机器人）
python3 -m fastbuild.cli vision <图片> --kind head          # 在一张图上跑颜色分割，存标注图（不动机器人）
python3 -m fastbuild.cli pb <图片> --color red              # 问一次 PhysBrain，看是否落在同色色块上（不动机器人）

# 模拟（不连真机）
python3 -m fastbuild.cli start block-lab/block-layout.v3.demo.json --sim     # 全部 0°，可全程自动搭
# block-lab/block-layout.v3.example.json 里 yellow-2 要转 30°：放之前转腕（yaw.mode: 0 时 auto 拒绝）
python3 -m fastbuild.cli auto
python3 -m fastbuild.cli report --text

# 真机（主控电脑）
python3 -m fastbuild.cli start <布局> --live --board ~/.team_calib/board_frame.json   # board-fit 的产物，不是测点文件
python3 -m fastbuild.cli auto --max-blocks 1               # 一次搭一块，每块回报一次
python3 -m fastbuild.cli status --text
python3 -m fastbuild.cli pick <id> --click                 # auto 停下要输入时：B 在弹出的图上框或点
```

`auto` 停下来时看返回的 `status`：

| status | 意思 | 怎么办 |
|---|---|---|
| `done` | 搭完了，或者搭够了 `--max-blocks` 块 | 再 `auto` 接着搭；全部搭完就 `report`、`down` |
| `need_input` | 视觉拿不准：PhysBrain 和颜色分割对不上，或都给不出（`need.why` 写了原因，`need.annotated` 是标注图） | B 运行 `pick <id> --click`，在弹出的图上框出积木或点顶面中心、回车；没有桌面时 B 看图口头给坐标，填 `pick <id> --bbox ...` / `--uv ...`。然后再 `auto`（放行保留） |
| `failed`（`blocked: false`） | 抓空、tri 不过等，已经自动收手 | 看 `message`；取料区摆得对不对、积木是否被碰歪。然后再 `auto`（会重新弹窗放行） |
| `failed`（`blocked: true`） | 比如放置时积木掉了，已锁住 | 同 `unknown`：**不要 auto**，`status`，请 B 看现场后 `resolve` |
| `unknown` | 官方结果不确定，已锁住 | **不要重发**，`status`，请 B 看现场后 `resolve` |
| `refused` | 规则不允许，或 B 没放行 | 看 `message` |

其他命令（`up`、`down`、`retreat`、`resolve`、`reset`、`observe`、`verify`、`place`）和 harness 同名同用法。

## 现场第一次用（按顺序）

0. **标定和现场数据**：官方标定检查、`doctor`、积木和手指尺寸、底板 `board-fit`，按 [docs/真机运行与标定导入.md](../docs/真机运行与标定导入.md) 做完。
1. **先让官方流程跑通**：按 `docs/最小验证.md`「上真机：走官方流程」抓放一块。抓放偏了先按 `docs/抓放误差排查与修正.md` 修，fastbuild 解决不了标定问题。
2. **调颜色阈值**（不动机器人）：
   - 头部图：官方 `detect` 每次都存在 `grasp_runs/sessions/<会话>/dsh_detect/<tag>.jpg`；
   - 腕部图：同一会话目录里 `demo`、`pre` 存的图。
   - 对每张图运行 `python3 -m fastbuild.cli vision <图片> --kind head`（腕部图用 `--kind wrist`），打开 `*_fast.png` 看每块积木是不是被框对、十字是不是在顶面中心。
   - 不对就改 `config/fastbuild.yaml` 的 `vision.colors`（H 是色相 0–360，S、V 是 0–1）。白色和黑色最容易出问题：白色看 `s_max`、`v_min`；黑色看 `v_max`，黑色积木顶面和侧面常连成一片，十字会偏，`tri` 不过时会停下要人点。
   - 场馆灯光下多拍几张（不同位置、有阴影的）都要框对。
3. **测 PhysBrain**（不动机器人）：主控 `~/local_env.sh` 设好 `PB_URL`、`PB_TOKEN`，`doctor` 里 PhysBrain 那项要是 ok。拿第 2 步的几张真图各问几次：`python3 -m fastbuild.cli pb <图片> --color red`（腕部图加 `--kind wrist`；想试别的说法加 `--phrase "..."`），看输出里点是不是落在同色色块上、离顶面中心多少 px、每次多少秒，再打开 `*_pb.png` 看一眼。**又准又快就保持 `pb_mode: 2`；不准或常超时改成 1**（只在颜色分割认不出时问），不然会频繁停下等 B 点。
4. **试一次点选窗口**：搭建前在主控桌面上确认 `python3 -c "import cv2"` 能用；auto 第一次停下要输入时就用 `pick <id> --click`。
5. **摆取料区**：同色两块之间**至少隔 10 cm**，最好 15 cm，不要贴着别的积木。配对能分清同色，但隔得越开越稳。
6. **模拟演练一遍**：`start <布局> --sim` → `auto`，确认 `report` 里 `要输入` 全是 0。
7. **真机先一块**：`start <布局> --live` → `auto --max-blocks 1`。B 在弹窗里放行；第一块会先下落到放置高度上方几毫米停住（官方 hover-only 实际会执行下落段，可能已轻触），B 看位置对不对再确认松爪——这是**松爪前**的确认，不是下探前。搭好后复检。看 `report --text` 和 `~/.team_runs_fast/<编号>/vision/` 下的标注图。
8. 顺利再 `auto` 搭剩下的；想更快再考虑 `tri_settle_s`（见下）。

## 用 DSH 跑（模型只做决策）

最上层用 DSH（接主办方 API）按 [skills/fast-build/SKILL.md](../skills/fast-build/SKILL.md) 操作：循环 `auto --max-blocks 1`；停下要输入时请 B 用 `pick <id> --click` 点选（**模型不自己读图给坐标**）；失败和结果未知时转告用户。fastbuild 的 Python 代码本身不调大模型。

- **搭建时 DSH 只放 fast-build 这一个 skill**：不要同时加载官方 lite-grasp 的 `SKILL.md`（触发词和 fast-build 重叠，模型若直接调官方步骤，会改掉官方 `.grab_state.json`，fastbuild 的账本就跟不上，比如不知道手里拿着积木），也不要同时放 harness 的 6 个 `block-*`。
- 标定和第一次官方抓放，用 DSH 打开官方工作区 `lite_ws`（官方 skill 在 `lite_ws/.dsh/skills/`）；搭建时用 DSH 打开 team-repo，并确认 `~/.dsh/skills/` 下没有 lite-grasp。
- DSH 能执行任意命令，"只许调 `fastbuild.cli`"只靠 SKILL.md 约束；如果 DSH 能限制可执行的命令，只放行 `python3 -m fastbuild.cli`。

## 参数（`config/fastbuild.yaml`）

改完运行 `check-config`。范围写在 `fastbuild/config.py` 的 SPEC 里，超出范围程序拒绝运行。

- `fast.hover_confirm_first`：前几块悬停确认（默认 1）。
- `fast.frame_diff_max`：给框用的头部图和官方带框 detect 重拍的帧，框内平均灰度差上限（默认 12）；超过就停下这次识别。
- `fast.max_head_cands`：头部图同色候选超过几个就直接请 B 框（默认 4）。
- `fast.stop_on_fail`：真机一失败就停（默认 1）。
- `fast.max_blocks_per_call`：一次 `auto` 最多搭几块（默认 0 = 搭完）。
- `fast.tri_settle_s`：`tri` 开头的等待秒数，`null` = 官方的 15 s。设了数字后，fastbuild 调官方脚本时会把 `fastbuild/sitepatch/` 放到 `PYTHONPATH` 最前面，Python 启动时把官方 `refine_target_by_tri` 的 `settle_s` 默认值换掉；**不改官方文件**。改之前必须按 `docs/抓放误差排查与修正.md` 第 5 步，用同一块积木 `tri` 三次，两两相差不超过 5 mm。
- `fast.pb_mode`：0 不用 PhysBrain；1 颜色分割认不出或同色分不清时才问；2 头部图和腕部图每次都问（默认），对不上就停下等 B 点选。PhysBrain 的地址和 token 从环境变量 `PB_URL`、`PB_TOKEN` 读（写在主控的 `~/local_env.sh`，**不要写进仓库**）。没设 `PB_URL` 时只用颜色分割。
  - 腕部图里有几块同色积木时，"是哪一块"由投影配对决定；PhysBrain 指到另一块同色积木不算对不上（它不知道哪块是刚才 tri 的那块），只记在事件里。
- `pb.accept_alone`：颜色分割一块都没找到时，是否直接用 PhysBrain 的点（默认 0：不用，停下等 B；头部图还要 `vision.head_block_px` 才能画框）。
- `phrases.head`、`phrases.wrist`：问 PhysBrain 的话，`{color}` 换成英文颜色名。默认 `the {color} cube`、`the top face of the {color} cube`。
- `fast.allow_side`：官方 tri 后选了侧抓时，1 = 照常抓（默认），0 = 收手不抓。官方在同侧臂侧抓余量 ≥0.15 时直接选侧抓、不再试顶抓，40 mm 积木可能常走侧抓；侧抓脚本要的也是顶面上的点，所以照常自动给点。真机上侧抓放置常偏或碰到邻块时改成 0。
- `fast.projector`、`fast.detect_others`：同色配对用的投影和"先 detect 其他同色积木"。关掉以后，腕部图里只有一块同色积木才会自动选。
- `vision.*`：颜色阈值、面积范围、配对容差等，每项的意思见注释。
- `yaw.*`：转腕放置，见下一节。

## 转腕放置（`yawplace.py`）

官方 `place_block` 全程保持抓取时的夹爪姿态，放下的角度约等于积木在取料区时的角度。要转角的块由我们自己转，**不改官方文件**：

1. 手里积木的角度 = 夹爪开口轴的水平方向（官方让开口轴严格水平，夹紧后积木两面贴住手指）。
2. 要转的角度 Δ = 目标角度 − 手里角度，按 90° 对称取 (−45°, 45°]；逆解不行再试 Δ±90°（不超过 `yaw.max_rot_deg`）。
3. 竖直升到转腕高度 → 同高平移到目标上方 → **原地分小步转腕**（每步 ≤ `yaw.step_deg`，转动中心是指尖点）
   → 竖直下落（官方的分段直线和接触判断）→ 松爪 → 竖直抬高 → 同高后撤 → 回观察位（后三步照抄官方）。
   转腕高度保证积木底面高出"下方顶面 + 一个边长 + `yaw.rot_clear_mm`"，转的时候扫不到同一层旁边的积木。
4. **动之前**把整条路的逆解都算一遍（位置 ≤ 15 mm、姿态 ≤ `yaw.ori_tol_deg`、每小步关节不突跳）。
   都不行就一步不动，返回 `refused`、`code: YAW_UNREACHABLE`，积木还在手里，官方状态没变；
   消息里会建议 B 在取料区先把这块转多少度，`down` 放回后重新抓。
5. 转完按关节角实测开口轴方向，和目标差超过 `yaw.tol_deg` 就停下、不松爪（这时官方记录失败，按 `failed`/`blocked` 处理）。
6. Δ ≤ `yaw.skip_deg` 时不转，直接调官方 `place_on_block`，和官方 `place_block` 完全一样。

它和官方 `place_block` 用同一个状态文件和闸门（把官方 `grab_flow.py` 当库导入），命令行也一样，只多了 `--yaw` 等。
真机上 fastbuild 通过 `fastbuild/run_yawplace.sh` 调它（和 `run_grab_flow.sh` 一样准备 ROS、工作区、preflight、绑核）。
悬停确认（前 `hover_confirm_first` 块）时已经转好角度，B 看位置也看角度；之后的正式放置按开口轴算出不用再转，交给官方。

`yaw.mode`：0 = 不用（要转角的布局 `auto` 直接拒绝）；1 = 只给布局要转角的块用（默认）；2 = 每块都转到目标角度
（顺带纠正取料区摆歪和底板转角；真机先用 1 验证）。harness 没有转腕放置，仍然拒绝要转角的块。

只算不动（手里拿着积木时）：

```bash
bash fastbuild/run_yawplace.sh place_block '{"x":0.05,"y":-0.40}' 0.4825 --yaw 30 --edge 0.040 --dry
```

## 各文件

| 文件 | 作用 |
|---|---|
| `vision.py` | 颜色分割（只用 numpy；有 cv2 或 scipy 时连通域更快）：色块、外框、顶面中心、轮廓 |
| `pixels.py` | 决定给官方流程的框和点：PhysBrain 认块、颜色分割出几何、头部候选排序、腕部同色配对 |
| `physbrain.py` | PhysBrain MCP 客户端（只用标准库）：`pb_locate`、忙时按 `retry_after_s` 等 |
| `wristproj.py` | 用官方运动学把世界点投影到腕部图（只读一次关节角，不发运动指令） |
| `flow.py` | 抓（自动给像素、换候选、tri 重试）、放（悬停只在前几块）、自动搭建（合并放行） |
| `runtime.py` | 开始和打开一次搭建（运行记录目录、官方流程或模拟器、tri 等待补丁） |
| `simcam.py` | 模拟器的相机：在 harness 模拟器外面包一层，渲染真的头部图和腕部图（含头部相机 5 cm 偏差、夹爪手指） |
| `sitepatch/sitecustomize.py` | 可选的 tri 等待时间补丁（只有设了 `tri_settle_s` 才生效） |
| `timing.py` | 耗时报表；harness 的搭建也能看：`report <编号> --root ~/.team_runs` |
| `clicker.py` | `pick <id> --click` 的点选窗口（OpenCV）：B 拖框或点一下、回车确认、Esc 取消 |
| `yawplace.py` | 转腕放置：在官方环境里跑，复用官方 `grab_flow` 的状态和闸门、`pipeline` 的运动学和下落、松爪、收手 |
| `run_yawplace.sh` | 真机调 `yawplace.py` 的入口（环境准备照 `run_grab_flow.sh`） |
| `cli.py` | 命令行 |

## 还没验证的

- 颜色阈值是按合成图定的，场馆灯光下一定要用真图重调（上面第 2 步）。
- 腕部投影（`wristproj.py`）的坐标约定按官方 `tri` 的代码核对过（射线 = `Rc @ 去畸变像素`），但没在真机上跑过；跑不起来时会退回"只有一块同色才自动选"，不会乱选。
- PhysBrain 客户端只对本地假服务测过，没连过场馆的 PhysBrain；`pb_mode=2` 的"认块 + 对不上就停"只在合成图和假服务上测过。
- 点选窗口（`clicker.py`）只用假点选测过流程，没在主控桌面上真弹过。
- tri 后换臂和侧抓只在模拟器里注入过（`sim_world.json` 的 `fast_replan`）；侧抓放置的效果没在真机上看过。
- `tri_settle_s` 补丁只对假模块测过。
- 转腕放置（`yawplace.py`）只在假运动学、假 pipeline 和模拟器上测过，**没在真机上跑过，也没用真实 URDF 算过逆解**。
  要现场确认：夹紧后积木朝向是否真的等于开口轴（不等时会转错角度）；指尖点和积木中心在水平方向是否重合
  （不重合时转腕会把偏差转一个角度，放偏）；腕部关节能转多大角度；`run_yawplace.sh` 的环境准备和官方
  `run_grab_flow.sh` 是否一致（官方版本更新后要对一遍）。
