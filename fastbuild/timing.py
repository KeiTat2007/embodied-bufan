"""耗时报表：从一次搭建的 events.jsonl 汇总每块积木、每个官方步骤花了多久。

harness 和 fastbuild 的搭建都能看（两边记录格式一样；fastbuild 另外记了视觉耗时和等人点弹窗的时间）。
用它对比改进前后：同一个布局，harness 走一遍、fastbuild 走一遍，看每块平均多少秒、时间花在哪。
"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

ID_RE = re.compile(r"\b([a-z]+-\d+)\b")


def _ts(e: Dict[str, Any]) -> Optional[float]:
    if isinstance(e.get("t"), (int, float)):
        return float(e["t"])
    try:
        return time.mktime(time.strptime(str(e.get("at")), "%Y-%m-%d %H:%M:%S"))
    except (TypeError, ValueError):
        return None


def _target_of(e: Dict[str, Any]) -> Optional[str]:
    if isinstance(e.get("target"), str):
        return e["target"]
    m = ID_RE.search(str(e.get("what") or ""))
    return m.group(1) if m else None


def report(build_dir: Path) -> Dict[str, Any]:
    p = Path(build_dir) / "events.jsonl"
    events: List[Dict[str, Any]] = []
    with open(p, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line:
                try:
                    events.append(json.loads(line))
                except json.JSONDecodeError:
                    pass
    per: Dict[str, Dict[str, Any]] = {}
    phases: Dict[str, float] = {}
    cur: Optional[str] = None
    for e in events:
        tid = _target_of(e)
        if tid:
            cur = tid
        if cur is None:
            continue
        r = per.setdefault(cur, {"official_s": 0.0, "vision_s": 0.0, "approval_wait_s": 0.0, "calls": 0,
                                 "attempts": 0, "need_input": 0, "first": None, "last": None, "verified": None,
                                 "phases": {}})
        ts = _ts(e)
        if ts is not None:
            r["first"] = ts if r["first"] is None else min(r["first"], ts)
            r["last"] = ts if r["last"] is None else max(r["last"], ts)
        k = e.get("kind")
        if k == "official":
            dur = float(e.get("duration_s") or 0.0)
            ph = str(e.get("phase"))
            r["official_s"] += dur
            r["calls"] += 1
            r["phases"][ph] = r["phases"].get(ph, 0.0) + dur
            phases[ph] = phases.get(ph, 0.0) + dur
        elif k == "vision":
            r["vision_s"] += float(e.get("seconds") or 0.0)
        elif k == "approval":
            r["approval_wait_s"] += float(e.get("wait_s") or 0.0)
            if str(e.get("what", "")).startswith("pick "):
                r["attempts"] += 1
        elif k == "pick_start":
            r["attempts"] += 1
        elif k == "need_input":
            r["need_input"] += 1
        elif k == "verified":
            r["verified"] = e.get("result")
    rows = []
    for tid, r in per.items():
        wall = None if r["first"] is None else round(r["last"] - r["first"], 1)
        rows.append({"id": tid, "wall_s": wall, "official_s": round(r["official_s"], 1),
                     "vision_s": round(r["vision_s"], 2), "approval_wait_s": round(r["approval_wait_s"], 1),
                     "calls": r["calls"], "need_input": r["need_input"], "verified": r["verified"],
                     "phases_s": {k: round(v, 1) for k, v in sorted(r["phases"].items(), key=lambda kv: -kv[1])}})
    done = [x for x in rows if x["verified"] == "PASS" and x["wall_s"] is not None]
    avg = round(sum(x["wall_s"] for x in done) / len(done), 1) if done else None
    return {"build_dir": str(build_dir), "blocks": rows, "verified_blocks": len(done), "avg_wall_s_per_block": avg,
            "official_s_by_phase": {k: round(v, 1) for k, v in sorted(phases.items(), key=lambda kv: -kv[1])}}


def render(r: Dict[str, Any]) -> str:
    lines = [f"搭建目录：{r['build_dir']}",
             f"复检 PASS {r['verified_blocks']} 块；平均每块（从开始抓到复检）{r['avg_wall_s_per_block']} 秒", "",
             " 编号       总耗时  官方步骤  视觉   等弹窗  调用  要输入  复检"]
    for x in r["blocks"]:
        lines.append(f" {x['id']:<10} {x['wall_s'] if x['wall_s'] is not None else '-':>6}  {x['official_s']:>7}  "
                     f"{x['vision_s']:>5}  {x['approval_wait_s']:>6}  {x['calls']:>4}  {x['need_input']:>5}  "
                     f"{x['verified'] or '-'}")
    lines.append("")
    lines.append("官方步骤合计（秒）：" + "，".join(f"{k} {v}" for k, v in r["official_s_by_phase"].items()))
    return "\n".join(lines)
