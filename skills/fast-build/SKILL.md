---
name: fast-build
description: 改进版自动搭积木（fastbuild）。按布局一块一块抓、放、复检；框和像素点由颜色分割自动给，PhysBrain 做后备，只有视觉拿不准、失败或结果未知时才停下来交给你。开始时 B 在弹窗里放行一次。
whenToUse: 用户要按布局自动搭积木、要比 harness 逐步调用更快时加载。auto 返回 need_input 要补框或像素点、返回 failed 或 unknown 要处理时也用它。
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

## 按 auto 的 status 处理

- `done`：这块搭好、复检 PASS 了。还有没搭的就再 `auto --max-blocks 1`；`next` 里有 `report`、`down` 说明全部搭完。
- `need_input`：视觉拿不准。`need.why` 是原因，`need.image` 是要看的图，`need.annotated` 是程序画了候选框的图。
  - `need.kind == "bbox"`：在**头部图**的**取料区**里框出**一块** `need.hint` 说的颜色的积木，运行
    `python3 -m fastbuild.cli pick <id> --bbox '[x0,y0,x1,y1]'`。
  - `need.kind == "uv"`：在**腕部图**上点目标积木**顶面中心**，运行 `python3 -m fastbuild.cli pick <id> --uv '[u,v]'`。
    图里有两块同色时，选离图像中心（夹爪正下方）更近、并且和头部图里那块位置对得上的。
  - `pick` 返回 `done` 后再运行 `auto` 接着搭（放行保留，不会再弹窗）。`pick` 又返回 `need_input` 就照样再补。
- `failed`：已经自动收手。把 `message` 告诉用户，问 B 积木是不是被碰歪了、取料区摆得对不对；然后可以再 `auto`（会重新弹窗放行）。
- `unknown`：**不要重发任何动作命令**。运行 `status --text`，把情况告诉用户，请 B 到现场看实际情况后运行 `python3 -m fastbuild.cli resolve`（B 在弹窗里选）。
- `refused`：规则不允许或 B 没放行。把 `message` 原样告诉用户，不要换个命令绕过去。

## 不要做的

- 不要直接调 `run_grab_flow.sh`、`grab_flow.py`、`ros2` 或机械臂接口；不要手动起 `motion_server`。
- 不要改 `fastbuild/`、`harness/` 的代码来"让它能跑"；参数只改 `config/fastbuild.yaml`、`config/tuning.yaml`，改之前读 `fastbuild/README.md`。
- 不要替 B 点弹窗，不要设 `HARNESS_APPROVAL=tty` 然后自己回答。

## 成功的样子

```json
{"ok": true, "status": "done", "message": "这次搭好了 1 块（上限 1），放行保留；再运行 auto 接着搭。", "next": ["auto", "status"]}
```

## 停下要输入的样子

```json
{"ok": false, "status": "need_input",
 "message": "自动搭建停下，等输入：自动给不出（有两块 red 都说得通（离预估点 150 px 和 210 px，同色配对也分不出），分不清是哪块）。需要像素点：在腕部图像（demo 位）上点目标积木顶面的中心。看图后运行 pick red-1 --uv '[u,v]' 补完后运行 auto 接着搭（放行保留）。",
 "need": {"kind": "uv", "image": ".../wrist_demo_3.jpg", "annotated": ".../vision/008_tri_red_none.png", "hint": "..."},
 "next": ["pick red-1 --uv '[u,v]'", "retreat", "auto"]}
```
