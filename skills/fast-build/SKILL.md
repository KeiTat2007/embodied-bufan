---
name: fast-build
description: 改进版自动搭积木（fastbuild）。按布局一块一块抓、放、复检；PhysBrain 认块、颜色分割给框和像素点，你只做决策（搭下一块、停下、叫 B），不读图给坐标。开始时 B 在弹窗里放行一次。
whenToUse: 用户要按布局自动搭积木、要比 harness 逐步调用更快时加载。auto 返回 need_input、failed、unknown 要处理时也用它。
---

# fast-build：改进版自动搭建（会动）

程序在仓库根目录：`python3 -m fastbuild.cli <命令>`。说明见 `fastbuild/README.md`。
它和 `harness` 是两套平行的程序，运行记录分开放：**同一次搭建只用一套命令**，不要混着用 `harness.cli` 和 `fastbuild.cli`。

## 开工前

第一次上真机、或者重新标定过，先按 `docs/真机运行与标定导入.md` 第 1–3 步做完：官方标定检查通过、`doctor` 没有 fail、
`~/.team_calib/board_frame.json` 已经由 `board-fit` 生成、`plan` 的 `ready_for_robot` 为 `true`。
这些没做完不要 `start --live`。

## 什么时候用哪个命令

```bash
python3 -m fastbuild.cli start <布局> --live --board ~/.team_calib/board_frame.json   # 开始（只做一次）
python3 -m fastbuild.cli auto --max-blocks 1                          # 搭一块；B 会在弹窗里放行
python3 -m fastbuild.cli status --text                                # 随时看状态（不动机器人）
python3 -m fastbuild.cli report --text                                # 耗时
```

推荐每次 `auto --max-blocks 1`，每块回报一次用户。

`--board` 要的是 `board-fit` 拟合出的底板文件（`board_frame.json`，格式 `team-board-frame/1`），
**不是**原始测点 `board_points.json`（那只是 `python3 -m harness.cli board-fit` 的输入）。

`start` 会把这时生效的参数（`config/tuning.yaml`、`config/fastbuild.yaml`）存成快照，之后每条命令都按快照走，
不传参数文件也不会回到默认值。`start` 时用了专门的参数文件，之后不用再传。

布局里有要转角的积木（`start` 返回 `rotate_ids` 不为空）时，放这几块之前会在目标上方原地转腕（`fastbuild/yawplace.py`），
不用你做什么。只有 `config/fastbuild.yaml` 的 `yaw.mode` 是 0（或找不到官方 lite-grasp）时，`auto` 才会直接拒绝
（`code: ROTATION_NOT_SUPPORTED`，不起栈、不搭一部分）：把原因告诉用户，不要自己改参数文件。

**一块要几分钟，命令不要设短超时。** `auto` 和 `pick` 要等机械臂做完（每块估计 2–3 分钟，`pick --click` 还要等 B 点）。
如果你的执行工具有超时，设成至少 15 分钟，或者不设。命令被中途杀掉时，官方动作不会跟着停，
下一条 fastbuild 命令会发现并把搭建锁住（返回 `refused`，原因写着"被打断"）：这时按下面 `unknown` 的做法处理，不要重发。

## 按 auto 的 status 处理

**先看 `blocked`。** 每个返回里都有 `blocked`：为 `true` 时不管 `status` 是什么（`failed` 也一样），
都已经锁住，只能 `status` 和请 B `resolve`，**不要再 auto、不要重发**。`next` 会是 `["status", "resolve"]`，照它走。

- `done`：这块搭好、复检 PASS 了。还有没搭的就再 `auto --max-blocks 1`；`next` 里有 `report`、`down` 说明全部搭完。
- `need_input`：视觉拿不准（PhysBrain 和颜色分割对不上，或都给不出）。`need.why` 是原因，`need.image` 是要标的图，`need.annotated` 是程序画了候选框的图。
  - **你不要自己看图给坐标。** 坐标只由 B 给。告诉用户 `need.why`，请 B 到主控电脑前，然后运行
    `python3 -m fastbuild.cli pick <id> --click`：会弹出那张图，B 用鼠标框出积木（`need.kind == "bbox"`）或点积木顶面中心（`need.kind == "uv"`），回车确认。
  - 返回"弹不出点选窗口"（没有桌面）时：请 B 看 `need.image` 后在对话里说出坐标，你**原样照抄**进
    `pick <id> --bbox '[x0,y0,x1,y1]'` 或 `pick <id> --uv '[u,v]'`。B 没给坐标就不要填。
  - B 取消了点选：问用户要不要重来（再 `--click`）还是放弃这块（`retreat`）。
  - `pick` 返回 `done` 后再运行 `auto` 接着搭（放行保留，不会再弹窗）。`pick` 又返回 `need_input` 就照样再请 B 点。
- `failed` 且 `blocked` 为 `false`：已经自动收手。把 `message` 告诉用户，问 B 积木是不是被碰歪了、取料区摆得对不对；
  然后可以再 `auto`（放行已收回，会重新弹窗）。
- `failed` 且 `blocked` 为 `true`（比如放置时积木掉了）：按下面 `unknown` 处理。
- `unknown`，或 `refused` 且原因是"搭建被锁住"，或 `status` 里有 `inflight`：**不要重发任何动作命令**。运行 `status --text`，把情况告诉用户，请 B 到现场看实际情况后运行 `python3 -m fastbuild.cli resolve`（B 在弹窗里选）。
- `refused` 且 `code` 是 `YAW_UNREACHABLE`：要转的角度机械臂转不过去，**一步没动**，积木还在手里。把 `message` 告诉用户
  （里面有建议 B 在取料区先把这块转多少度），用户同意后运行 `down`（B 在弹窗里确认，积木会随卸力掉下），
  B 把积木放回取料区、按建议转好，再 `auto`。不要 `retreat`，也不要改布局角度绕过去。
- `refused`：规则不允许或 B 没放行。把 `message` 原样告诉用户，不要换个命令绕过去。

## 放行什么时候要重新给

`auto` 开始时 B 放行一次。只有两种情况放行会保留到下一次 `auto`：正常分块（`--max-blocks` 搭够了）和停下等 B 补点。
`down`、`retreat`、`resolve`、`reset`、`up`、任何失败或结果未知、命令被打断、改了参数之后，放行都会收回，下次 `auto` 再问 B。
`resolve` 只是确认现场情况，不恢复放行。

## 悬停确认到底确认什么

前几块（`fast.hover_confirm_first`）放之前会弹"确认放下"。官方 `place_block --hover-only` 实际会执行下落段，
停在放置高度上方几毫米处（可能已经轻触下面的积木）才弹窗。所以 B 确认的是**松爪前的位置**，不是"下探前"。

## 不要做的

- 不要直接调 `run_grab_flow.sh`、`grab_flow.py`、`ros2` 或机械臂接口；不要手动起 `motion_server`。
- 不要改 `fastbuild/`、`harness/` 的代码来"让它能跑"；参数只改 `config/fastbuild.yaml`、`config/tuning.yaml`，改之前读 `fastbuild/README.md`。
- 不要替 B 点弹窗，不要设 `HARNESS_APPROVAL=tty` 然后自己回答。
- 不要自己读图估坐标填 `--bbox`/`--uv`；坐标只来自 B（`--click`，或 B 在对话里说出的数字）。

## 成功的样子

```json
{"ok": true, "status": "done", "message": "这次搭好了 1 块（上限 1），放行保留；再运行 auto 接着搭。", "next": ["auto", "status"]}
```

## 停下要输入的样子

`need.why` 是停下的原因（原样告诉用户）。

```json
{"ok": false, "status": "need_input",
 "message": "自动搭建停下，等输入：自动给不出（PhysBrain 指的点 [702, 388] 不在任何 red 色块上，和颜色分割对不上（可能阈值不对，或它指错了））。需要像素点：在腕部图像（demo 位）上点目标积木顶面的中心。请 B 运行 pick red-1 --click，在弹出的图上点积木顶面中心（回车确认）；……",
 "need": {"kind": "uv", "why": "PhysBrain 指的点 [702, 388] 不在任何 red 色块上……", "image": ".../wrist_demo_3.jpg", "annotated": ".../vision/0008_red-1_a1_tri_red_none.png", "hint": "...", "by": "B"},
 "next": ["pick red-1 --click", "pick red-1 --uv '[u,v]'（坐标由 B 给）", "retreat", "auto"]}
```
