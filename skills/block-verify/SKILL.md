---
name: block-verify
description: 复检刚放好的积木位置和角度对不对，结果 PASS 或 FAIL。PASS 之后才能抓下一块；FAIL 的积木上面不能再放。
whenToUse: place 成功之后、status 的 next 里有 verify <id>、pick 报"放好了还没复检"时加载。
---

# block-verify：复检（不动机器人）

```bash
python3 -m harness.cli verify <id>
```

- **真机**：现在由 B 在弹窗里判 PASS 或 FAIL（视觉自动复检是第三期）。弹窗会写目标位置和允许误差
  （`verify.pos_tol_mm`、`verify.yaw_tol_deg`）。
- **模拟**：程序按模拟器里积木的真实位置判。

只有状态是 placed（放好待复检）的积木才能复检。

## 结果

- PASS：这块记为 verified，可以继续。
- FAIL：这块记为 verify_failed。**压在它上面的积木都不能再放**（`message` 里会列出来）。
  要不要拿掉重放由人决定，你不要自己去抓已经在底板上的积木。

## 失败样例

```json
{"ok": false, "status": "failed",
 "message": "white-1 复检 FAIL（{'key': 's1', 'dist_mm': 31.2, 'dyaw_deg': 2.0, 'dz_mm': 0.0}）。压在它上面的 red-1 都不能再放。要不要拿掉重放由人决定。"}
```

处理：告诉 B 哪块 FAIL、偏了多少，问 B 怎么办。其他不依赖它的积木可以继续搭（看 status 的 next）。
