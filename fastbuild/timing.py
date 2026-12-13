"""耗时报表：从一次搭建的 events.jsonl 汇总每块积木、每个官方步骤花了多久。

harness 和 fastbuild 的搭建都能看（两边记录格式一样；fastbuild 另外记了视觉、投影、PhysBrain 和等人的时间）。

归属规则（只按事件里显式写的编号，不再用"最近一个编号"顺延）：
- 官方调用事件带 target（调用时手里的动作或持有的积木）；没有 target 的（up、down、空手 retreat）算"起停和其他"。
- 视觉事件、等输入、手动给坐标、复检都带 target；弹窗按 what 里的编号归属，"auto"（自动搭建放行）算起停和其他。
- 每块的墙钟时间：第一次 pick_start 到复检事件（verify_done / verified）为止；没复检的到它最后一条事件。

用它对比改进前后：同一个布局、同样的取料条件，harness 走一遍、fastbuild 走一遍，看成功块耗时的中位数和
第 95 百分位，以及每块人工介入、重抓次数。失败和中断的块单独列，不混进成功块的统计。
"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

ID_RE = re.compile(r"\b([a-z]+-\d+)\b")
GLOBAL = "(起停和其他)"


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
    if e.get("kind") == "approval":
        m = ID_RE.search(str(e.get("what") or ""))
        return m.group(1) if m else None
    return None


def _pct(xs: List[float], q: float) -> Optional[float]:
    if not xs:
        return None
    ys = sorted(xs)
    k = (len(ys) - 1) * q
    lo, hi = int(k), min(int(k) + 1, len(ys) - 1)
    return round(ys[lo] + (ys[hi] - ys[lo]) * (k - lo), 1)


def _row() -> Dict[str, Any]:
    return {"official_s": 0.0, "vision_s": 0.0, "projector_s": 0.0, "pb_s": 0.0, "grant_wait_s": 0.0,
            "hover_wait_s": 0.0, "input_wait_s": 0.0, "verify_wait_s": 0.0, "calls": 0, "attempts": 0,
            "need_input": 0, "manual_inputs": 0, "start": None, "end": None, "last": None, "verified": None,
            "failed": 0, "blocked": 0, "phases": {}, "_need_t": None}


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
    for e in events:
        tid = _target_of(e) or GLOBAL
        r = per.setdefault(tid, _row())
        ts = _ts(e)
        k = e.get("kind")
        if ts is not None:
            r["last"] = ts if r["last"] is None else max(r["last"], ts)
        if k == "pick_start" and ts is not None and r["start"] is None:
            r["start"] = ts
        if k == "official":
            dur = float(e.get("duration_s") or 0.0)
            ph = str(e.get("phase"))
            r["official_s"] += dur
            r["calls"] += 1
            r["phases"][ph] = r["phases"].get(ph, 0.0) + dur
            phases[ph] = phases.get(ph, 0.0) + dur
        elif k == "vision":
            r["vision_s"] += float(e.get("seconds") or 0.0)
            r["projector_s"] += float(e.get("projector_s") or 0.0)
            pb = e.get("pb")
            if isinstance(pb, dict):
                r["pb_s"] += float(pb.get("latency_s") or 0.0)
        elif k == "approval":
            w = float(e.get("wait_s") or 0.0)
            what = str(e.get("what", ""))
            if "悬停" in what:
                r["hover_wait_s"] += w
            elif what.startswith("verify"):
                pass                    # 复检用 verify_done 的 wait_s（含弹窗），不重复算
            else:
                r["grant_wait_s"] += w
        elif k == "pick_start":
            r["attempts"] += 1
        elif k == "need_input":
            r["need_input"] += 1
            r["_need_t"] = ts
        elif k == "manual_input":
            r["manual_inputs"] += 1
            if r["_need_t"] is not None and ts is not None:
                r["input_wait_s"] += max(0.0, ts - r["_need_t"])
            r["_need_t"] = None
        elif k == "verify_done":
            r["verify_wait_s"] += float(e.get("wait_s") or 0.0)
            if ts is not None:
                r["end"] = ts
        elif k == "verified":
            r["verified"] = e.get("result")
            if ts is not None and r["end"] is None:
                r["end"] = ts
        elif k in ("pick_failed",):
            r["failed"] += 1
        elif k == "blocked":
            r["blocked"] += 1
    rows = []
    glob = per.pop(GLOBAL, None)
    for tid, r in per.items():
        start = r["start"]
        end = r["end"] if r["end"] is not None else r["last"]
        wall = None if start is None or end is None else round(end - start, 1)
        rows.append({"id": tid, "wall_s": wall, "official_s": round(r["official_s"], 1),
                     "vision_s": round(r["vision_s"], 2), "projector_s": round(r["projector_s"], 2),
                     "pb_s": round(r["pb_s"], 2), "approval_wait_s": round(r["grant_wait_s"], 1),
                     "hover_wait_s": round(r["hover_wait_s"], 1), "input_wait_s": round(r["input_wait_s"], 1),
                     "verify_wait_s": round(r["verify_wait_s"], 1), "calls": r["calls"], "attempts": r["attempts"],
                     "retries": max(0, r["attempts"] - 1), "need_input": r["need_input"],
                     "manual_inputs": r["manual_inputs"], "failed_picks": r["failed"], "blocked": r["blocked"],
                     "verified": r["verified"],
                     "phases_s": {k: round(v, 1) for k, v in sorted(r["phases"].items(), key=lambda kv: -kv[1])}})
    done = [x for x in rows if x["verified"] == "PASS" and x["wall_s"] is not None]
    other = [x for x in rows if x not in done]
    walls = [x["wall_s"] for x in done]
    avg = round(sum(walls) / len(walls), 1) if walls else None
    g = None
    if glob is not None:
        g = {"official_s": round(glob["official_s"], 1), "calls": glob["calls"],
             "approval_wait_s": round(glob["grant_wait_s"], 1),
             "phases_s": {k: round(v, 1) for k, v in glob["phases"].items()}}
    return {"build_dir": str(build_dir), "blocks": rows, "verified_blocks": len(done), "avg_wall_s_per_block": avg,
            "median_wall_s": _pct(walls, 0.5), "p95_wall_s": _pct(walls, 0.95),
            "not_verified": [x["id"] for x in other], "global": g,
            "interventions": sum(x["manual_inputs"] for x in rows),
            "official_s_by_phase": {k: round(v, 1) for k, v in sorted(phases.items(), key=lambda kv: -kv[1])}}


def render(r: Dict[str, Any]) -> str:
    lines = [f"搭建目录：{r['build_dir']}",
             f"复检 PASS {r['verified_blocks']} 块；成功块（从开始抓到复检）平均 {r['avg_wall_s_per_block']} 秒，"
             f"中位数 {r.get('median_wall_s')} 秒，第 95 百分位 {r.get('p95_wall_s')} 秒",
             f"没复检通过的（单列，不进上面的统计）：{'、'.join(r.get('not_verified') or []) or '无'}", "",
             " 编号       总耗时  官方步骤  视觉   投影   PB    等放行  等悬停  等补点  等复检  调用  尝试  补点  复检"]
    for x in r["blocks"]:
        lines.append(f" {x['id']:<10} {x['wall_s'] if x['wall_s'] is not None else '-':>6}  {x['official_s']:>7}  "
                     f"{x['vision_s']:>5}  {x['projector_s']:>5}  {x['pb_s']:>4}  {x['approval_wait_s']:>6}  "
                     f"{x['hover_wait_s']:>6}  {x['input_wait_s']:>6}  {x['verify_wait_s']:>6}  {x['calls']:>4}  "
                     f"{x['attempts']:>4}  {x['manual_inputs']:>4}  {x['verified'] or '-'}")
    g = r.get("global")
    if g:
        lines.append("")
        lines.append(f"起停和其他：官方 {g['official_s']} 秒（{g['calls']} 次调用：" +
                     "，".join(f"{k} {v}" for k, v in g["phases_s"].items()) + f"），等自动搭建放行 {g['approval_wait_s']} 秒")
    lines.append("")
    lines.append("官方步骤合计（秒）：" + "，".join(f"{k} {v}" for k, v in r["official_s_by_phase"].items()))
    return "\n".join(lines)
