---
name: block-pick
description: 从取料区抓起布局里编号为 id 的那块积木（例如 red-1）。内部按官方顺序 detect → plan → demo → tri → pre → grasp，每步检查结果；需要框或像素点时停下来要。
whenToUse: status 的 next 里有 pick <id>、要抓下一块积木、pick 返回 need_input 要补框或像素点时加载。
---

# block-pick：抓一块积木（会动）

```bash
python3 -m harness.cli pick <id>                       # 开始，或继续做到一半的抓取
python3 -m harness.cli pick <id> --bbox '[x0,y0,x1,y1]' # 补头部图像上的框
python3 -m harness.cli pick <id> --uv '[u,v]'           # 补腕部图像上的像素点
```

## 规则（程序强制）

- 开始前 B 要在弹窗里放行。没放行返回 `refused`，什么都没做。
- 手里已有积木、有积木放好没复检、支撑块没复检 PASS、这块要转角度、已抓满次数：都会拒绝。
- 框到底板上的积木（离底板太近）会拒绝，防止拆掉已经搭好的。
- 物体高度和积木边长差太多、合爪后开度和边长差太多：判失败。
- 失败后程序会自动按官方规定收手（retreat），然后可以再试，最多 `pick.max_attempts` 次。

## 真机上：分几次调用，每次补一个输入

1. `pick red-1`：拍头部图像，返回 `status: need_input`、`need.kind: "bbox"`、`need.image`（图片路径）。
2. 看图，在**取料区**里框出**一块**红色积木（不要框底板上的，不要一次框两块），然后运行 `pick red-1 --bbox '[x0,y0,x1,y1]'`。机械臂会选臂、到观察位，返回 `need.kind: "uv"` 和腕部图像。
3. 看腕部图像，点目标积木顶面中心，运行 `pick red-1 --uv '[u,v]'`。三角测量过了以后机械臂移到抓取前位置，再返回一张腕部图像，还要一次 `--uv`。
4. 再点一次顶面中心，运行 `pick red-1 --uv '[u,v]'`，抓取完成后返回 `status: done`。

只补当前要的那个输入：要框的时候给 `--uv` 会被拒绝，反过来也一样。tri 没过会让你换一个点重试（最多 `pick.tri_retries` 次）。

模拟模式下框和像素点由模拟器自动给，一次 `pick <id>` 就能抓完。

## 成功的样子

```json
{"ok": true, "status": "done", "message": "抓到了 red-1（开度 39.4 mm）。下一步：place red-1。", "next": ["place red-1"]}
```

## 失败样例

```json
{"ok": false, "status": "failed",
 "message": "抓 red-1 没成功：grasp 没过：空夹（开度 0.4 mm）。已收手。可以再试一次 pick red-1（还剩 1 次）。",
 "next": ["pick red-1", "pick green-1"]}
```

处理：可以再 `pick red-1` 一次；连续失败就停下来请 B 看看（积木是不是被碰歪了、取料区摆得对不对）。
如果返回 `status: unknown`，**不要重发**，看 block-status 的处理方法。
