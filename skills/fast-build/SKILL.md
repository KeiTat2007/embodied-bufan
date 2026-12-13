---
name: fast-build
description: 改进版自动搭积木（fastbuild）。按布局一块一块抓、放、复检；PhysBrain 认块、颜色分割给框和像素点，你只做决策（搭下一块、停下、叫 B），不读图给坐标。开始时 B 在弹窗里放行一次。
whenToUse: 用户要按布局自动搭积木、要比 harness 逐步调用更快时加载。auto 返回 need_input、failed、unknown 要处理时也用它。
---

# fast-build：改进版自动搭建（会动）

程序在仓库根目录：`python3 -m fastbuild.cli <命令>`。说明见 `fastbuild/README.md`。
它和 `harness` 是两套平行的程序，运行记录分开放：**同一次搭建只用一套命令**，不要混着用 `harness.cli` 和 `fastbuild.cli`。

## 什么时候用哪个命令

```bash
python3 -m fastbuild.cli start <布局> --live --board <底板测点.json>   # 开始（只做一次）
python3 -m fastbuild.cli auto --max-blocks 1                          # 搭一块；B 会在弹窗里放行
python3 -m fastbuild.cli status --text                                # 随时看状态（不动机器人）
python3 -m fastbuild.cli report --text                                # 耗时
```

推荐每次 `auto --max-blocks 1`，每块回报一次用户。

**一块要几分钟，命令不要设短超时。** `auto` 和 `pick` 要等机械臂做完（每块估计 2–3 分钟，`pick --click` 还要等 B 点）。
如果你的执行工具有超时，设成至少 15 分钟，或者不设。命令被中途杀掉时，官方动作不会跟着停，
下一条 fastbuild 命令会发现并把搭建锁住（返回 `refused`，原因写着"被打断"）：这时按下面 `unknown` 的做法处理，不要重发。

## 按 auto 的 status 处理

- `done`：这块搭好、复检 PASS 了。还有没搭的就再 `auto --max-blocks 1`；`next` 里有 `report`、`down` 说明全部搭完。
- `need_input`：视觉拿不准（PhysBrain 和颜色分割对不上，或都给不出）。`need.why` 是原因，`need.image` 是要标的图，`need.annotated` 是程序画了候选框的图。
  - **你不要自己看图给坐标。** 坐标只由 B 给。告诉用户 `need.why`，请 B 到主控电脑前，然后运行
    `python3 -m fastbuild.cli pick <id> --click`：会弹出那张图，B 用鼠标框出积木（`need.kind == "bbox"`）或点积木顶面中心（`need.kind == "uv"`），回车确认。
  - 返回"弹不出点选窗口"（没有桌面）时：请 B 看 `need.image` 后在对话里说出坐标，你**原样照抄**进
    `pick <id> --bbox '[x0,y0,x1,y1]'` 或 `pick <id> --uv '[u,v]'`。B 没给坐标就不要填。
  - B 取消了点选：问用户要不要重来（再 `--click`）还是放弃这块（`retreat`）。
  - `pick` 返回 `done` 后再运行 `auto` 接着搭（放行保留，不会再弹窗）。`pick` 又返回 `need_input` 就照样再请 B 点。
- `failed`：已经自动收手。把 `message` 告诉用户，问 B 积木是不是被碰歪了、取料区摆得对不对；然后可以再 `auto`（会重新弹窗放行）。
- `unknown`，或 `refused` 且原因是"搭建被锁住"：**不要重发任何动作命令**。运行 `status --text`，把情况告诉用户，请 B 到现场看实际情况后运行 `python3 -m fastbuild.cli resolve`（B 在弹窗里选）。
- `refused`：规则不允许或 B 没放行。把 `message` 原样告诉用户，不要换个命令绕过去。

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

```json
{"ok": false, "status": "need_input",
 "message": "自动搭建停下，等输入：自动给不出（PhysBrain 指的点 [702, 388] 不在任何 red 色块上，和颜色分割对不上（可能阈值不对，或它指错了））。需要像素点：在腕部图像（demo 位）上点目标积木顶面的中心。请 B 运行 pick red-1 --click，在弹出的图上点积木顶面中心（回车确认）；……",
 "need": {"kind": "uv", "image": ".../wrist_demo_3.jpg", "annotated": ".../vision/008_tri_red_none.png", "hint": "...", "by": "B"},
 "next": ["pick red-1 --click", "pick red-1 --uv '[u,v]'（坐标由 B 给）", "retreat", "auto"]}
```
