---
name: block-place
description: 把手里的积木放到布局里编号为 id 的目标位置（官方 place_block：竖直下探、接触即停、低力松爪）。先悬停让 B 确认位置。
whenToUse: 刚 pick 成功、status 的 next 里有 place <id>、手里拿着积木时加载。
---

# block-place：放下手里的积木（会动）

```bash
python3 -m harness.cli place <id>
```

`id` 必须是刚才 pick 的那个。目标坐标和"下方顶面高度"由程序按布局和底板标定算好，**你不用也不能自己给坐标**。

## 过程

1. B 在弹窗里放行。
2. 机械臂悬停在目标上方（`placement.hover_confirm: 1` 时），再弹窗请 B 确认位置。
3. B 点放行后竖直放下、松爪、抬起。成功后这块状态是 placed（待复检）。

## 规则（程序强制）

- 手里没有积木、手里的不是给这个 id 的、支撑块没复检 PASS、要转角度、底板没标定：拒绝。
- 官方流程不认手里这块（例如之前 retreat 过）：拒绝，并让你 `down`（B 确认后卸力），B 把积木放回取料区，再重新 pick。

## 成功的样子

```json
{"ok": true, "status": "done", "message": "red-1 放下了。下一步：verify red-1（复检通过前不能抓下一块）。", "next": ["verify red-1"]}
```

## 失败样例 1：B 看了悬停位置不放行

```json
{"ok": false, "status": "refused", "message": "B 看了悬停位置，没有放行放下 red-1（B 点了不放行）。机械臂停在目标上方，积木还在手里。…不要 retreat：官方收手后就不认手里这块了。",
 "next": ["place red-1", "down"]}
```

处理：问 B 位置哪里不对。通常是底板标定偏了，要 B 重测底板测点并运行 `board-fit`，**不要自己改坐标**。

## 失败样例 2：放置失败

```json
{"ok": false, "status": "failed", "message": "放 red-1 失败：松爪时积木滑落。积木下落不明，搭建已锁住；请 B 看现场，然后 resolve。",
 "next": ["status", "resolve"]}
```

处理：停下，请 B 看现场，B 运行 `resolve` 选实际情况。
