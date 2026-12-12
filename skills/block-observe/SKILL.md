---
name: block-observe
description: 看取料区里有哪些积木、每种颜色够不够；有观测时，抓取会自动挑同色里最合适的一块。
whenToUse: 开始搭之前、把积木摆进或拿出取料区之后、pick 报"取料区没有某色积木"、问"积木够不够"时加载。
---

# block-observe：看取料区（不动机器人）

```bash
python3 -m harness.cli observe                 # 模拟：自动生成观测
python3 -m harness.cli observe --file obs.json # 真机：给一个观测文件（team-observation/1 格式）
```

**现状**：真机上用头部相机和 PhysBrain 自动识别是第三期，还没做。现在真机上有两种做法：
- 不运行 observe，抓的时候由看图的人或模型给框（见 block-pick）；
- 人工写一个观测文件，用 `--file` 登记。格式见 `harness/supply.py` 开头。

## 结果

- `supply`：取料区每色几块；`needs`：还要几块；`shortages`：不够的颜色。
- 离底板太近的积木不算取料区的（可能是已经搭上去的），在 `excluded` 里写了原因。
- 底板没标定时分不清哪些在底板上，会提示。

有不够的颜色时返回 `status: failed`。请 B 把积木摆进取料区：**平放、互不接触、间隔至少一个边长，边和底板格子线平行**；摆好后再 observe。

## 失败样例

```json
{"ok": false, "status": "failed", "message": "观测到 2 块，取料区里 2 块。不够：red 需要 1 有 0。",
 "shortages": {"red": {"need": 1, "have": 0}}}
```
