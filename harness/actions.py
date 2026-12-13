"""动作：抓（pick）、放（place）、复检（verify）、收手（retreat）、起栈（up）、收工（down）、
解锁（resolve）、看取料区（observe）、模拟里自动搭（auto）。

每个动作都返回一个 dict，字段固定：

    ok        status == "done"
    status    done        做完了
              need_input  做到一半，等输入（框或像素点），按 need 里说的再调一次同一个命令
              failed      没成功，已经收手；看 message，按 next 走
              refused     被规则、人或官方闸门拒绝，什么都没做（或已安全停下）
              unknown     结果未知，搭建已锁住；只能 status，然后由 B 核实后 resolve
    message   给人和模型看的中文说明
    next      建议的下一条命令
    calls     这次调了哪些官方步骤（摘要）

抓取要按官方顺序走：detect（先拍、再给框）→ plan → demo → tri（给腕部图像上的像素点）
→ pre → grasp（再给一次像素点）。真机上框和像素点由看图的人或模型给（第三期由视觉自动给）；
模拟模式下由模拟器自动给。
"""
from __future__ import annotations

import json
import math
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from . import geometry, simflow, store
from .approval import Approver
from .board import BoardFrame
from .config import Config
from .ledger import PRESENT, Build, RuleError, Session, short_list
from .official import TIMEOUT_KEY, OfficialFlow, Outcome
from .structure import Structure
from .supply import (Observation, ObservationError, board_distance_m, choose, count_by_color, parse_observation,
                     shortages, supply_candidates)

DONE, NEED, FAILED, REFUSED, UNKNOWN = "done", "need_input", "failed", "refused", "unknown"
MAX_PIXEL = 8192


@dataclass
class Ctx:
    session: Session
    cfg: Config
    flow: OfficialFlow
    approver: Approver
    structure: Structure
    frame: Optional[BoardFrame]
    calls: List[Dict[str, Any]] = field(default_factory=list)
    auto_pixels: Optional[bool] = None      # None = 模拟模式自动给框和像素点，真机不给

    @property
    def build(self) -> Build:
        return self.session.build

    @property
    def sim(self) -> bool:
        return self.build.mode == "sim"

    @property
    def pixels_auto(self) -> bool:
        return self.sim if self.auto_pixels is None else (self.auto_pixels and self.sim)

    def save(self) -> None:
        self.session.save()


# ---------------- 通用 ----------------

def result(ctx: Optional[Ctx], status: str, message: str, **kw: Any) -> Dict[str, Any]:
    out: Dict[str, Any] = {"ok": status == DONE, "status": status, "message": message}
    out.update(kw)
    if ctx is not None:
        out.setdefault("next", suggest_next(ctx))
        out["calls"] = list(ctx.calls)
        blk = ctx.build.blocked
        out["blocked"] = bool(blk)
        if blk:
            # 锁住时只许 status / resolve：不管 status 是 failed 还是 unknown，都不能再 auto 或重发
            out["blocked_reason"] = blk.get("reason")
            out["next"] = ["status", "resolve"]
    return out


def refused(ctx: Ctx, err: RuleError) -> Dict[str, Any]:
    ctx.session.event("refused", code=err.code, message=str(err))
    return result(ctx, REFUSED, str(err), code=err.code, detail=err.detail)


def call(ctx: Ctx, phase: str, *args: Any, flow: Optional[OfficialFlow] = None) -> Outcome:
    """调官方流程的一步。flow 不给就用 ctx.flow；fastbuild 的转腕放置传自己的入口（同一个状态文件和闸门）。"""
    timeout = float(ctx.cfg[TIMEOUT_KEY[phase]])
    out = (flow or ctx.flow).run(phase, [str(a) for a in args], timeout)
    brief = out.to_dict(brief=True)
    ctx.calls.append(brief)
    a = ctx.build.action
    h = ctx.build.holding
    tid = (a or {}).get("target") or (h or {}).get("target")
    ctx.session.event("official", **brief, target=tid, stage=(a or {}).get("stage"),
                      attempt=(ctx.build.targets.get(tid) or {}).get("attempts") if tid else None)
    if out.status == UNKNOWN:
        block(ctx, out.reason, call_brief=brief, pid=out.pid if out.timed_out else None)
    return out


def block(ctx: Ctx, reason: str, call_brief: Optional[Dict[str, Any]] = None, pid: Optional[int] = None) -> None:
    b = ctx.build
    b.d["blocked"] = {"reason": reason, "at": store.now_text(), "call": call_brief, "pid": pid,
                      "action": None if b.action is None else dict(b.action),
                      "holding": None if b.holding is None else dict(b.holding)}
    ctx.session.event("blocked", reason=reason, pid=pid)
    ctx.save()


def unknown_result(ctx: Ctx, out: Outcome) -> Dict[str, Any]:
    return result(ctx, UNKNOWN, f"{out.reason}。搭建已锁住：不要重发，先 status，再请 B 到现场核实后运行 resolve。",
                  next=["status", "resolve"])


def official_refused(ctx: Ctx, out: Outcome) -> Dict[str, Any]:
    return result(ctx, REFUSED, out.reason + "。什么都没做。", official_next_allowed=out.next_allowed)


def _bbox_ok(v: Any) -> bool:
    return (isinstance(v, list) and len(v) == 4 and all(isinstance(x, (int, float)) and not isinstance(x, bool)
                                                         and math.isfinite(x) for x in v)
            and 0 <= v[0] < v[2] <= MAX_PIXEL and 0 <= v[1] < v[3] <= MAX_PIXEL)


def _uv_ok(v: Any) -> bool:
    return (isinstance(v, list) and len(v) == 2 and all(isinstance(x, (int, float)) and not isinstance(x, bool)
                                                         and math.isfinite(x) and 0 <= x <= MAX_PIXEL for x in v))


def parse_pixels(text: Optional[str], kind: str) -> Optional[List[float]]:
    """命令行给的框 '[x0,y0,x1,y1]' 或像素点 '[u,v]'。格式不对抛 ValueError。"""
    if text is None:
        return None
    try:
        v = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"--{kind} 不是合法的 JSON：{text!r}") from exc
    if kind == "bbox" and not _bbox_ok(v):
        raise ValueError("--bbox 应为 [x0, y0, x1, y1]，像素，x0<x1、y0<y1、不为负")
    if kind == "uv" and not _uv_ok(v):
        raise ValueError("--uv 应为 [u, v]，像素，不为负")
    return [float(x) for x in v]


def _fmt_px(v: Sequence[float]) -> str:
    return json.dumps([int(round(x)) for x in v])


def finite(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def xy_ok(cw: Any) -> bool:
    return isinstance(cw, list) and len(cw) >= 2 and finite(cw[0]) and finite(cw[1])


def grasp_evidence(ctx: Ctx, out: Outcome):
    """抓取成功后，这一轮的合爪开度：返回 (开度 mm 或 None, 来源, 问题 或 None)。

    侧抓官方记 held_mm（流程记录和输出）；顶抓官方不记 held_mm，开度在工作区 last_grasp.json 的
    grip_hold.opening_now_mm（抬升后）或 close.opening_mm（合爪时）。last_grasp.json 要是这次调用写的。
    一个有效开度都没有、或几个来源对不上，就是"抓取后无法确认持物"。不用固定值补。"""
    found: List[Any] = []
    rec = out.record or {}
    if finite(rec.get("held_mm")):
        found.append(("官方流程记录 held_mm", float(rec["held_mm"])))
    else:
        for m in reversed(out.messages):
            if "held_mm" in m:
                if finite(m["held_mm"]):
                    found.append(("官方输出 held_mm", float(m["held_mm"])))
                break
    from .official import fresh_file
    import os as _os
    cands = [Path(ctx.flow.state_path).parent / "last_grasp.json"]
    if _os.environ.get("LITE_WS"):
        cands.append(Path(_os.environ["LITE_WS"]).expanduser() / "last_grasp.json")
    for p in cands:
        if not fresh_file(str(p), out.started_at):
            continue
        try:
            lg = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            break
        if not isinstance(lg, dict):
            break
        gh = lg.get("grip_hold") if isinstance(lg.get("grip_hold"), dict) else {}
        cl = lg.get("close") if isinstance(lg.get("close"), dict) else {}
        if finite(lg.get("held_mm")):
            found.append(("last_grasp.json held_mm", float(lg["held_mm"])))
        elif finite(gh.get("opening_now_mm")):
            found.append(("last_grasp.json grip_hold.opening_now_mm（顶抓抬升后）", float(gh["opening_now_mm"])))
        elif finite(cl.get("opening_mm")):
            found.append(("last_grasp.json close.opening_mm（顶抓合爪时）", float(cl["opening_mm"])))
        break
    if not found:
        return None, "", "官方没给出这一轮有效的合爪开度（held_mm、grip_hold、close.opening_mm 都没有或不是有限数）"
    vals = [v for _, v in found]
    tol = float(ctx.cfg["pick.held_tol_mm"])
    if max(vals) - min(vals) > tol:
        desc = "；".join(f"{k} {v:.1f} mm" for k, v in found)
        return None, "", f"几个来源的开度对不上（{desc}）"
    return found[0][1], found[0][0], None


# ---------------- 模拟器的真值 ----------------

def _sim_world(ctx: Ctx) -> Dict[str, Any]:
    return simflow.load_world(Path(ctx.build.d["sim"]["world"]))


def _sim_auto_bbox(ctx: Ctx, color: str, source: Optional[Dict[str, Any]]) -> Optional[List[float]]:
    if source and source.get("bbox_px"):
        return [float(v) for v in source["bbox_px"]]
    w = _sim_world(ctx)
    margin = ctx.cfg["supply.board_margin_fine_mm"] / 1000.0
    used = [u["tri_xy"] for u in (ctx.build.d.get("used_sources") or []) if u.get("tri_xy")]
    for blk in w["blocks"]:
        if blk["color"] != color or blk["key"] == w.get("held"):
            continue
        if ctx.frame is not None and board_distance_m(ctx.frame, blk["x"], blk["y"]) < margin:
            continue
        if any(math.hypot(blk["x"] - u[0], blk["y"] - u[1]) < 0.03 for u in used):
            continue
        bb = simflow.block_bbox(w, blk)
        if bb is None:
            continue
        return [float(v) for v in bb]
    return None


def _sim_find_near(ctx: Ctx, tid: str) -> Optional[Dict[str, Any]]:
    t = ctx.build.target(tid)
    if not t["world"]:
        return None
    w = _sim_world(ctx)
    best, bd = None, math.inf
    for blk in w["blocks"]:
        if blk["color"] != t["color"] or blk["key"] == w.get("held"):
            continue
        d = math.hypot(blk["x"] - t["world"]["x_m"], blk["y"] - t["world"]["y_m"])
        if d < bd:
            best, bd = blk, d
    if best is None:
        return None
    dyaw = geometry.yaw_equivalent(best.get("yaw", 0.0) - t["world"]["yaw_deg"])
    dz = None if t["z_base_m"] is None else best["z"] - t["z_base_m"]
    return {"key": best["key"], "dist_mm": round(bd * 1000, 1), "dyaw_deg": round(dyaw, 1),
            "dz_mm": None if dz is None else round(dz * 1000, 1)}


# ---------------- 状态与建议 ----------------

def suggest_next(ctx: Ctx) -> List[str]:
    b = ctx.build
    if b.blocked:
        return ["status", "resolve"]
    a = b.action
    if a:
        tid = a["target"]
        if a["kind"] == "pick":
            if a["stage"] == "need_bbox":
                return [f"pick {tid} --bbox '[x0,y0,x1,y1]'", "retreat"]
            if a["stage"] in ("need_uv_tri", "need_uv_grasp"):
                return [f"pick {tid} --uv '[u,v]'", "retreat"]
            return [f"pick {tid}", "retreat"]
        return [f"place {tid}", "retreat"]
    if b.holding:
        return [f"place {b.holding['target']}"]
    placed = b.ids_with("placed")
    if placed:
        return [f"verify {i}" for i in placed]
    nxt = b.next_pickable(ctx.structure, ctx.cfg["pick.max_attempts"])
    if nxt:
        return [f"pick {i}" for i in nxt[:3]]
    if all(t["status"] == "verified" for t in b.targets.values()):
        return ["down"]
    bad = b.ids_with("failed", "verify_failed")
    if bad:
        return [f"reset {i}（要 B 先处理积木并确认）" for i in bad[:2]] + ["down"]
    return ["status"]


def status_view(ctx: Ctx) -> Dict[str, Any]:
    b = ctx.build
    counts: Dict[str, int] = {}
    for t in b.targets.values():
        counts[t["status"]] = counts.get(t["status"], 0) + 1
    rows = []
    for tid in b.order:
        t = b.targets[tid]
        rows.append({"id": tid, "order": t["order"], "color": t["color"], "layer": t["layer"],
                     "supports": t["supports"], "status": t["status"], "attempts": t["attempts"],
                     "rotate": t["rotate"], "world": t["world"], "z_base_m": t["z_base_m"],
                     "verify": t["verify"]})
    done = all(t["status"] == "verified" for t in b.targets.values())
    waiting = []
    if not b.blocked and not b.action and not b.holding:
        for tid in b.ids_with("pending"):
            try:
                b.check_pickable(tid, ctx.structure, ctx.cfg["pick.max_attempts"])
            except RuleError as e:
                waiting.append({"id": tid, "code": e.code, "why": str(e)})
    stuck = []
    for tid in b.ids_with("verify_failed", "failed"):
        dep = b.dependents(tid)
        stuck.append({"id": tid, "status": b.targets[tid]["status"], "blocks": dep})
    msg = "全部复检 PASS，搭完了。" if done and b.targets else ""
    if b.blocked:
        msg = f"搭建被锁住：{b.blocked['reason']}"
    return {
        "build_id": b.d["build_id"], "mode": b.mode, "layout": b.d["layout"]["name"] or b.d["layout"]["path"],
        "counts": counts, "complete": done, "holding": b.holding, "action": b.action, "blocked": b.blocked,
        "stuck": stuck, "waiting": waiting, "targets": rows, "official_flow": {k: ctx.flow.flow().get(k) for k in
                                                            ("step", "ok", "next_allowed", "at")},
        "observation": b.d.get("observation"), "message": msg,
    }


# ---------------- 取料区 ----------------

def load_observation(ctx: Ctx) -> Optional[Observation]:
    p = ctx.build.d.get("observation")
    if not p:
        return None
    try:
        return parse_observation(store.read_json(Path(p)))
    except (store.StoreError, ObservationError):
        return None


def _candidates(ctx: Ctx, obs: Observation):
    margin = ctx.cfg["supply.board_margin_coarse_mm"] / 1000.0
    return supply_candidates(obs, ctx.frame, margin, ctx.build.d.get("used_sources") or [],
                             obs_path=ctx.build.d.get("observation"))


def remaining_needs(b: Build) -> Dict[str, int]:
    out: Dict[str, int] = {}
    for t in b.targets.values():
        if t["status"] == "pending":
            out[t["color"]] = out.get(t["color"], 0) + 1
    return out


def choose_source(ctx: Ctx, tid: str) -> Optional[Dict[str, Any]]:
    """有观测时，从取料区挑这一块；没有观测返回 None（真机上由给框的人决定抓哪块）。"""
    obs = load_observation(ctx)
    if obs is None:
        return None
    t = ctx.build.target(tid)
    cands, _ = _candidates(ctx, obs)
    txy = None if not t["world"] else (t["world"]["x_m"], t["world"]["y_m"])
    c = choose(cands, t["color"], txy)
    if c is None:
        raise RuleError(f"最近一次观测里，取料区没有 {t['color']} 的积木。先把积木摆进取料区，再 observe。",
                        "NO_SUPPLY", color=t["color"])
    return {**c.to_dict(), "obs": ctx.build.d.get("observation")}


# ---------------- pick ----------------

def cmd_pick(ctx: Ctx, tid: str, bbox: Optional[List[float]] = None, uv: Optional[List[float]] = None
             ) -> Dict[str, Any]:
    b = ctx.build
    try:
        b.require_not_blocked()
        a = b.action
        if a and not (a["kind"] == "pick" and a["target"] == tid):
            b.require_no_action()
        if not a:
            b.check_pickable(tid, ctx.structure, ctx.cfg["pick.max_attempts"])
            source = choose_source(ctx, tid)
    except RuleError as e:
        return refused(ctx, e)
    if not a:
        t = b.target(tid)
        text = (f"抓第 {t['order']} 块：{tid}（{t['color']}，第 {t['layer']} 层）。\n"
                f"取料区：{'按观测挑的那块' if source else '由给框的人决定抓哪块'}。\n"
                f"这是第 {t['attempts'] + 1} 次尝试。机械臂会动：detect → plan → demo → tri → pre → grasp。")
        dec = ctx.approver.ask(f"放行：抓 {tid}", text)
        ctx.session.event("approval", what=f"pick {tid}", **dec.to_dict())
        if not dec.granted:
            return result(ctx, REFUSED, f"B 没有放行抓 {tid}（{dec.note}）。什么都没做。", approval=dec.to_dict())
        t["attempts"] += 1
        a = {"kind": "pick", "target": tid, "stage": "detect_frame", "started_at": store.now_text(),
             "data": {"tag": f"{tid}_{t['attempts']}", "source": source, "approval": dec.to_dict(),
                      "detect_tries": 0, "tri_tries": 0}}
        b.d["action"] = a
        ctx.save()
    stage = a["stage"]
    if bbox is not None and stage != "need_bbox":
        return result(ctx, REFUSED, f"现在（阶段 {stage}）不需要框，没有使用 --bbox。按 next 走。")
    if uv is not None and stage not in ("need_uv_tri", "need_uv_grasp"):
        return result(ctx, REFUSED, f"现在（阶段 {stage}）不需要像素点，没有使用 --uv。按 next 走。")
    return _run_pick(ctx, a, {"bbox": bbox, "uv": uv})


def _take(given: Dict[str, Any], key: str) -> Any:
    v = given.get(key)
    given[key] = None
    return v


def _need(ctx: Ctx, a: Dict[str, Any], kind: str, image: Optional[str], hint: str,
          suggested: Optional[List[float]] = None, extra: str = "") -> Dict[str, Any]:
    tid = a["target"]
    arg = "--bbox '[x0,y0,x1,y1]'" if kind == "bbox" else "--uv '[u,v]'"
    msg = f"{extra}需要{'框' if kind == 'bbox' else '像素点'}：{hint}。看图后运行 pick {tid} {arg}"
    return result(ctx, NEED, msg, need={"kind": kind, "image": image, "hint": hint, "suggested": suggested},
                  stage=a["stage"], next=[f"pick {tid} {arg}", "retreat"])


def hold_unknown(ctx: Ctx, out: Outcome, problem: str) -> Dict[str, Any]:
    """官方说抓到了，但确认不了手里有没有、拿的是什么：按结果未知锁住，不再动臂（不 retreat）。"""
    block(ctx, f"抓取后无法确认持物：{problem}", call_brief=out.to_dict(brief=True))
    return result(ctx, UNKNOWN, f"官方说抓到了，但{problem}。按结果未知处理：没有记成抓到，机械臂停在原处，搭建已锁住；"
                                f"请 B 看夹爪里是什么，取下放回取料区后 resolve。", next=["status", "resolve"])


def _abort_pick(ctx: Ctx, a: Dict[str, Any], why: str, motion: bool) -> Dict[str, Any]:
    """抓取做不下去：先收手（官方规定 ok=false 后只能 retreat/down），再清掉这次动作。"""
    b = ctx.build
    t = b.target(a["target"])
    if motion:
        r = call(ctx, "retreat")
        if r.status == UNKNOWN:
            return unknown_result(ctx, r)
        if not r.ok:
            block(ctx, f"{why}；收手（retreat）也没成功：{r.reason}", call_brief=r.to_dict(brief=True))
            return result(ctx, UNKNOWN, f"{why}。收手也失败了，搭建已锁住，请 B 到现场处理后 resolve。",
                          next=["status", "resolve"])
    b.d["action"] = None
    exhausted = t["attempts"] >= ctx.cfg["pick.max_attempts"]
    t["status"] = "failed" if exhausted else "pending"
    ctx.session.event("pick_failed", target=a["target"], why=why, attempts=t["attempts"])
    ctx.save()
    tail = (f"{a['target']} 已经试了 {t['attempts']} 次，记为 failed，交给人处理。" if exhausted
            else f"可以再试一次 pick {a['target']}（还剩 {ctx.cfg['pick.max_attempts'] - t['attempts']} 次）。")
    return result(ctx, FAILED, f"抓 {a['target']} 没成功：{why}。{'已收手。' if motion else ''}{tail}")


def _run_pick(ctx: Ctx, a: Dict[str, Any], given: Dict[str, Any]) -> Dict[str, Any]:
    b = ctx.build
    t = b.target(a["target"])
    d = a["data"]
    edge_mm = ctx.cfg["block.edge_mm"]
    retries = int(ctx.cfg["pick.tri_retries"])
    while True:
        st = a["stage"]
        if st == "detect_frame":
            allowed = ctx.flow.flow().get("next_allowed")
            if allowed and "detect" not in allowed:
                # 官方流程停在半路（比如上次结果未知后解锁了）：先按官方规定收手，让它回到能 detect 的状态
                if "retreat" not in allowed:
                    return result(ctx, REFUSED, f"官方流程现在只允许 {allowed}，不能开始抓。先按官方说明处理"
                                                f"（通常是 up 或 down）。")
                r = call(ctx, "retreat")
                if r.status == UNKNOWN:
                    return unknown_result(ctx, r)
                if not r.ok:
                    return _abort_pick(ctx, a, f"开始前要先收手对齐官方流程，但 retreat 没成功：{r.reason}", motion=False)
            out = call(ctx, "detect", d["tag"])
            if out.status == UNKNOWN:
                return unknown_result(ctx, out)
            if out.status == REFUSED:
                return official_refused(ctx, out)
            if not out.ok:
                return _abort_pick(ctx, a, f"头部相机拍不到图：{out.reason}", motion=False)
            d["head_image"] = (out.images() or [None])[0]
            a["stage"] = "need_bbox"
            ctx.save()
            continue
        if st == "need_bbox":
            bx = _take(given, "bbox")
            if bx is None and ctx.pixels_auto:
                bx = _sim_auto_bbox(ctx, t["color"], d.get("source"))
            if bx is None:
                sug = (d.get("source") or {}).get("bbox_px")
                return _need(ctx, a, "bbox", d.get("head_image"),
                             f"在头部图像上框出取料区里一块 {t['color']} 积木（只框一块，不要框底板上的）", sug)
            out = call(ctx, "detect", d["tag"], _fmt_px(bx))
            if out.status == UNKNOWN:
                return unknown_result(ctx, out)
            if out.status == REFUSED:
                return official_refused(ctx, out)
            if not out.ok:
                d["detect_tries"] += 1
                ctx.save()
                if d["detect_tries"] <= retries and not ctx.pixels_auto:
                    return _need(ctx, a, "bbox", d.get("head_image"), f"框出一块 {t['color']} 积木",
                                 extra=f"{out.reason}。换个框再试。")
                return _abort_pick(ctx, a, out.reason, motion=False)
            tgt = out.state.get("target") or {}
            h = tgt.get("height_m")
            if edge_mm and not finite(h):
                return _abort_pick(ctx, a, f"官方 detect 没给出有效的物体高度（{h!r}），核对不了边长，不抓", motion=False)
            if ctx.frame is not None and not xy_ok(tgt.get("center_world")):
                return _abort_pick(ctx, a, f"官方 detect 没给出有效的位置（{tgt.get('center_world')!r}），"
                                           f"判断不了是不是底板上的积木，不抓", motion=False)
            if edge_mm and isinstance(h, (int, float)):
                tol = ctx.cfg["pick.height_tol_pct"] / 100.0
                if abs(h * 1000 - edge_mm) > tol * edge_mm:
                    return _abort_pick(ctx, a, f"框里物体高 {h * 1000:.0f} mm，和积木边长 {edge_mm:g} mm 差太多"
                                               f"（允许 ±{tol * 100:.0f}%），可能框到了别的东西或叠着的两块", motion=False)
            cw = tgt.get("center_world")
            if ctx.frame is not None and isinstance(cw, list) and len(cw) >= 2:
                bd = board_distance_m(ctx.frame, float(cw[0]), float(cw[1]))
                if bd < ctx.cfg["supply.board_margin_coarse_mm"] / 1000.0:
                    return _abort_pick(ctx, a, f"框里的积木离底板边缘只有 {bd * 1000:.0f} mm（头部相机估计），"
                                               f"可能是已经搭上去的，不抓", motion=False)
            d["detect"] = {"bbox": bx, "center_world": cw, "z_top": tgt.get("z_top"), "height_m": h}
            a["stage"] = "plan"
            ctx.save()
            continue
        if st == "plan":
            out = call(ctx, "plan")
            if out.status == UNKNOWN:
                return unknown_result(ctx, out)
            if out.status == REFUSED:
                return official_refused(ctx, out)
            if not out.ok:
                return _abort_pick(ctx, a, f"选不出臂（可能够不到）。{out.reason}", motion=True)
            d["arm"] = out.state.get("arm")
            a["stage"] = "demo"
            ctx.save()
            continue
        if st == "demo":
            out = call(ctx, "demo")
            if out.status == UNKNOWN:
                return unknown_result(ctx, out)
            if out.status == REFUSED:
                return official_refused(ctx, out)
            if not out.ok:
                return _abort_pick(ctx, a, out.reason, motion=True)
            d["demo_image"] = (out.images() or [None])[0]
            a["stage"] = "need_uv_tri"
            ctx.save()
            continue
        if st == "need_uv_tri":
            u = _take(given, "uv")
            if u is None and ctx.pixels_auto:
                u = simflow.wrist_uv()
            if u is None:
                return _need(ctx, a, "uv", d.get("demo_image"), "在腕部图像（demo 位）上点目标积木顶面的中心")
            out = call(ctx, "tri", _fmt_px(u), "60")
            if out.status == UNKNOWN:
                return unknown_result(ctx, out)
            if out.status == REFUSED:
                return official_refused(ctx, out)
            if not out.ok:
                d["tri_tries"] += 1
                ctx.save()
                if d["tri_tries"] <= retries and not ctx.pixels_auto:
                    return _need(ctx, a, "uv", d.get("demo_image"), "在腕部图像上点目标积木顶面的中心",
                                 extra=f"{out.reason}。换一个点再试（第 {d['tri_tries']}/{retries} 次重试）。")
                return _abort_pick(ctx, a, out.reason, motion=True)
            tgt = out.state.get("target") or {}
            cw = tgt.get("center_world")
            if ctx.frame is not None and not xy_ok(cw):
                return _abort_pick(ctx, a, f"tri 过了但官方没给出有效的位置（{cw!r}），判断不了是不是底板上的积木，不抓",
                                   motion=True)
            if ctx.frame is not None and isinstance(cw, list) and len(cw) >= 2:
                bd = board_distance_m(ctx.frame, float(cw[0]), float(cw[1]))
                if bd < ctx.cfg["supply.board_margin_fine_mm"] / 1000.0:
                    return _abort_pick(ctx, a, f"tri 实测这块离底板边缘只有 {bd * 1000:.0f} mm，"
                                               f"是底板上的积木，不抓", motion=True)
            d["tri_xy"] = None if not isinstance(cw, list) else [cw[0], cw[1]]
            a["stage"] = "pre"
            ctx.save()
            continue
        if st == "pre":
            out = call(ctx, "pre")
            if out.status == UNKNOWN:
                return unknown_result(ctx, out)
            if out.status == REFUSED:
                return official_refused(ctx, out)
            if not out.ok:
                return _abort_pick(ctx, a, out.reason, motion=True)
            d["pre_image"] = (out.images() or [None])[0]
            a["stage"] = "need_uv_grasp"
            ctx.save()
            continue
        if st == "need_uv_grasp":
            u = _take(given, "uv")
            if u is None and ctx.pixels_auto:
                u = simflow.wrist_uv()
            if u is None:
                return _need(ctx, a, "uv", d.get("pre_image"), "在腕部图像（pre 位）上点目标积木顶面的中心")
            out = call(ctx, "grasp", _fmt_px(u))
            if out.status == UNKNOWN:
                return unknown_result(ctx, out)
            if out.status == REFUSED:
                return official_refused(ctx, out)
            if not out.ok:
                return _abort_pick(ctx, a, out.reason, motion=True)
            held, held_src, problem = grasp_evidence(ctx, out)
            if problem:
                return hold_unknown(ctx, out, problem)
            if edge_mm and abs(held - edge_mm) > ctx.cfg["pick.held_tol_mm"]:
                r = call(ctx, "retreat")
                if r.status == UNKNOWN:
                    return unknown_result(ctx, r)
                block(ctx, f"合爪后开度 {held:.1f} mm，和积木边长 {edge_mm:g} mm 差太多（允许 ±"
                           f"{ctx.cfg['pick.held_tol_mm']:g} mm）：可能夹歪了或夹了两块。已收手，手里可能有东西",
                      call_brief=out.to_dict(brief=True))
                return result(ctx, UNKNOWN, "抓到的东西尺寸不对，已收手并锁住搭建；请 B 看夹爪里是什么，然后 resolve。",
                              next=["status", "resolve"])
            b.d["holding"] = {"target": a["target"], "color": t["color"], "since": store.now_text(),
                              "held_mm": held, "held_source": held_src, "arm": d.get("arm"), "tri_xy": d.get("tri_xy")}
            t["status"] = "holding"
            t["source"] = {"tri_xy": d.get("tri_xy"), "detect": d.get("detect"), "seen": d.get("source")}
            src = d.get("source") or {}
            head = (d.get("detect") or {}).get("center_world")
            b.d.setdefault("used_sources", []).append({
                "target": a["target"], "obs": src.get("obs"), "index": src.get("index"),
                "head_xy": None if not isinstance(head, list) else head[:2], "tri_xy": d.get("tri_xy")})
            b.d["action"] = None
            ctx.session.event("picked", target=a["target"], held_mm=held)
            ctx.save()
            return result(ctx, DONE, f"抓到了 {a['target']}（开度 {held} mm）。下一步：place {a['target']}。")
        raise RuntimeError(f"未知阶段 {st}")


# ---------------- place ----------------

def cmd_place(ctx: Ctx, tid: str) -> Dict[str, Any]:
    b = ctx.build
    try:
        b.check_placeable(tid, ctx.structure)
    except RuleError as e:
        return refused(ctx, e)
    t = b.target(tid)
    a = b.action
    if not a:
        allowed = ctx.flow.flow().get("next_allowed") or []
        if "place_block" not in allowed:
            return result(ctx, REFUSED, f"官方流程现在只允许 {allowed}，不认手里这块积木（官方没有记下这次抓取，"
                                        f"所以也算不出抓持偏移）。运行 down（会请 B 确认，积木会随卸力掉下），"
                                        f"B 把积木放回取料区，然后重新 pick {tid}。", next=["down"])
        w = t["world"]
        text = (f"放第 {t['order']} 块：{tid}（{t['color']}，第 {t['layer']} 层"
                + (f"，压在 {short_list(t['supports'])} 上" if t["supports"] else "，放在底板上") + "）。\n"
                f"目标：x={w['x_m']:.4f} m，y={w['y_m']:.4f} m，下方顶面 z={t['z_base_m']:.4f} m。\n"
                + ("会先下落到放置高度上方几毫米停住（官方 hover-only 会执行下落段），再弹窗让你确认位置、决定是否松爪。"
                   if ctx.cfg["placement.hover_confirm"] else "会直接放下。"))
        dec = ctx.approver.ask(f"放行：放 {tid}", text)
        ctx.session.event("approval", what=f"place {tid}", **dec.to_dict())
        if not dec.granted:
            return result(ctx, REFUSED, f"B 没有放行放 {tid}（{dec.note}）。积木还在手里。", approval=dec.to_dict())
        a = {"kind": "place", "target": tid, "started_at": store.now_text(),
             "stage": "hover" if ctx.cfg["placement.hover_confirm"] else "place",
             "data": {"approval": dec.to_dict()}}
        b.d["action"] = a
        ctx.save()
    return _run_place(ctx, a)


def _place_args(t: Dict[str, Any]) -> List[str]:
    xy = json.dumps({"x": round(t["world"]["x_m"], 4), "y": round(t["world"]["y_m"], 4)})
    return [xy, f"{t['z_base_m']:.4f}"]


def _retreat_keep_holding(ctx: Ctx, a: Dict[str, Any], why: str, status: str) -> Dict[str, Any]:
    r = call(ctx, "retreat")
    if r.status == UNKNOWN:
        return unknown_result(ctx, r)
    if not r.ok:
        block(ctx, f"{why}；收手也没成功：{r.reason}", call_brief=r.to_dict(brief=True))
        return result(ctx, UNKNOWN, f"{why}。收手也失败了，搭建已锁住，请 B 处理后 resolve。", next=["status", "resolve"])
    ctx.build.d["action"] = None
    ctx.save()
    tid = a["target"]
    return result(ctx, status, f"{why}。已收手，积木还在手里。官方收手后不再认这块（放不了），"
                               f"接下来 down（B 确认后卸力），B 把积木放回取料区，再重新 pick {tid}。",
                  next=["down"])


def _run_place(ctx: Ctx, a: Dict[str, Any], extra: Sequence[str] = (), flow: Optional[OfficialFlow] = None,
               hover_note: str = "") -> Dict[str, Any]:
    """extra/flow/hover_note 给 fastbuild 的转腕放置用：多带的参数（--yaw 等）、换用的入口、悬停弹窗多说的话。"""
    b = ctx.build
    tid = a["target"]
    t = b.target(tid)
    while True:
        st = a["stage"]
        if st == "hover":
            out = call(ctx, "place_block", *_place_args(t), "--hover-only", *extra, flow=flow)
            if out.status == UNKNOWN:
                return unknown_result(ctx, out)
            if out.status == REFUSED:
                return official_refused(ctx, out)
            if not out.ok:
                return _retreat_keep_holding(ctx, a, f"悬停到 {tid} 上方没成功：{out.reason}", FAILED)
            steps = next((m.get("steps") for m in reversed(out.messages) if isinstance(m.get("steps"), list)), None) or []
            touched = [st_.get("label") for st_ in steps if isinstance(st_, dict) and st_.get("contact")]
            ctx.session.event("hover_done", target=tid, contact=touched, steps=[st_.get("label") for st_ in steps
                                                                                if isinstance(st_, dict)])
            t_wait = time.monotonic()
            dec = ctx.approver.ask(f"确认放下 {tid}",
                                   f"机械臂已经执行了下落段，停在 {tid} 放置高度上方几毫米处（还没松爪）。"
                                   + (f"下落时检测到接触（{'、'.join(map(str, touched))}），已回退约 8 mm。" if touched else "")
                                   + hover_note
                                   + "这一步确认的是「松爪前的位置」，不是「下探前」。从侧面和上方看一眼：位置对吗？"
                                   "点「放行」就按 --gap 放下、松爪。")
            ctx.session.event("approval", what=f"place {tid} 悬停确认", wait_s=round(time.monotonic() - t_wait, 2),
                              **dec.to_dict())
            if not dec.granted:
                # 不收手：悬停不改官方流程状态，官方仍认手里这块，之后还能 place；
                # 而官方 retreat 之后就不认了，只能 down。
                ctx.build.d["action"] = None
                ctx.save()
                return result(ctx, REFUSED,
                              f"B 看了悬停位置，没有放行放下 {tid}（{dec.note}）。机械臂停在目标上方，积木还在手里。"
                              f"位置问题解决后再 place {tid}（会重新悬停、再问一次）；不放了就 down（B 确认后卸力，"
                              f"积木掉下，放回取料区）。不要 retreat：官方收手后就不认手里这块了。",
                              next=[f"place {tid}", "down"])
            a["stage"] = "place"
            ctx.save()
            continue
        if st == "place":
            gap_m = ctx.cfg["placement.gap_mm"] / 1000.0
            out = call(ctx, "place_block", *_place_args(t), "--gap", f"{gap_m:.4f}", *extra, flow=flow)
            if out.status == UNKNOWN:
                return unknown_result(ctx, out)
            if out.status == REFUSED:
                return official_refused(ctx, out)
            if not out.ok:
                r = call(ctx, "retreat")
                if r.status == UNKNOWN:
                    return unknown_result(ctx, r)
                block(ctx, f"放 {tid} 失败（{out.reason}），积木可能掉了或放歪了"
                           + ("" if r.ok else f"；收手也没成功：{r.reason}"),
                      call_brief=out.to_dict(brief=True))
                return result(ctx, FAILED, f"放 {tid} 失败：{out.reason}。积木下落不明，搭建已锁住；"
                                           f"请 B 看现场，然后 resolve。", next=["status", "resolve"])
            t["status"] = "placed"
            t["placed"] = {"at": store.now_text(), "offset_m": out.value("offset_m"),
                           "z_base": out.value("z_base"), "lifted_tip": out.value("lifted_tip")}
            if out.value("yaw") is not None:
                t["placed"]["yaw"] = out.value("yaw")
            b.d["holding"] = None
            b.d["action"] = None
            ctx.session.event("placed", target=tid)
            ctx.save()
            return result(ctx, DONE, f"{tid} 放下了。下一步：verify {tid}（复检通过前不能抓下一块）。")
        raise RuntimeError(f"未知阶段 {st}")


# ---------------- verify ----------------

VERIFY_OPTIONS = ("PASS：位置和角度都对", "FAIL：不对（偏了、转了、倒了或没压稳）")


def cmd_verify(ctx: Ctx, tid: str) -> Dict[str, Any]:
    b = ctx.build
    try:
        b.require_not_blocked()
        b.require_no_action()
        t = b.target(tid)
        if t["status"] != "placed":
            raise RuleError(f"{tid} 的状态是 {t['status']}，只有 placed（放好待复检）的才能复检。", "BAD_STATUS")
    except RuleError as e:
        return refused(ctx, e)
    if ctx.sim:
        near = _sim_find_near(ctx, tid)
        ok = (near is not None and near["dist_mm"] <= ctx.cfg["verify.pos_tol_mm"]
              and abs(near["dyaw_deg"]) <= ctx.cfg["verify.yaw_tol_deg"]
              and (near["dz_mm"] is None or abs(near["dz_mm"]) <= 5.0))
        verdict, by, detail = ("PASS" if ok else "FAIL"), "sim", near
    else:
        w = t["world"]
        text = (f"复检 {tid}（{t['color']}，第 {t['layer']} 层）。\n目标：x={w['x_m']:.4f}，y={w['y_m']:.4f}，"
                f"底面 z={t['z_base_m']:.4f}，角度 {t['yaw_deg']:g}°（网页坐标）。\n"
                f"位置误差 {ctx.cfg['verify.pos_tol_mm']:g} mm、角度误差 {ctx.cfg['verify.yaw_tol_deg']:g}° 以内算 PASS。"
                f"（视觉自动复检是第三期，现在由人看。）")
        dec = ctx.approver.choose(f"复检 {tid}", text, list(VERIFY_OPTIONS))
        ctx.session.event("approval", what=f"verify {tid}", **dec.to_dict())
        if not dec.granted:
            return result(ctx, REFUSED, f"没有得到复检结果（{dec.note}），{tid} 仍是 placed。")
        verdict = "PASS" if dec.choice == VERIFY_OPTIONS[0] else "FAIL"
        by, detail = dec.by, None
    t["verify"] = {"result": verdict, "by": by, "at": store.now_text(), "detail": detail}
    t["status"] = "verified" if verdict == "PASS" else "verify_failed"
    ctx.session.event("verified", target=tid, result=verdict, by=by, detail=detail)
    ctx.save()
    if verdict == "PASS":
        return result(ctx, DONE, f"{tid} 复检 PASS。")
    dep = b.dependents(tid)
    return result(ctx, FAILED, f"{tid} 复检 FAIL" + (f"（{detail}）" if detail else "") +
                  (f"。压在它上面的 {short_list(dep)} 都不能再放。" if dep else "。") +
                  "要不要拿掉重放由人决定。")


# ---------------- retreat / up / down ----------------

def cmd_retreat(ctx: Ctx) -> Dict[str, Any]:
    b = ctx.build
    try:
        b.require_not_blocked()
    except RuleError as e:
        return refused(ctx, e)
    out = call(ctx, "retreat")
    if out.status == UNKNOWN:
        return unknown_result(ctx, out)
    if out.status == REFUSED:
        return official_refused(ctx, out)
    if not out.ok:
        block(ctx, f"收手（retreat）没成功：{out.reason}", call_brief=out.to_dict(brief=True))
        return result(ctx, UNKNOWN, f"收手没成功：{out.reason}。搭建已锁住，请 B 处理后 resolve。",
                      next=["status", "resolve"])
    msg = "已收手。"
    a = b.action
    if a:
        t = b.target(a["target"])
        b.d["action"] = None
        if a["kind"] == "pick":
            t["status"] = "failed" if t["attempts"] >= ctx.cfg["pick.max_attempts"] else "pending"
            msg += f"放弃了这次抓 {a['target']}（已用 {t['attempts']} 次）。"
        else:
            msg += f"放弃了这次放 {a['target']}，积木还在手里。"
    if b.holding:
        msg += (f"注意：官方收手后不再认手里给 {b.holding['target']} 的积木，接下来 down（B 确认后卸力），"
                f"B 把积木放回取料区，再重新 pick。")
    if a or b.holding:
        ctx.session.event("action_abandoned", action=a)
    ctx.save()          # 放弃的动作一定要落盘：否则重开后还停在原阶段，会提示补旧图的坐标
    return result(ctx, DONE, msg)


def cmd_up(ctx: Ctx) -> Dict[str, Any]:
    try:
        ctx.build.require_not_blocked()
    except RuleError as e:
        return refused(ctx, e)
    dec = ctx.approver.ask("放行：起栈（up）", "官方 up 会拉起控制栈、相机和运动服务，机械臂会上电。周围清空了吗？")
    ctx.session.event("approval", what="up", **dec.to_dict())
    if not dec.granted:
        return result(ctx, REFUSED, f"B 没有放行 up（{dec.note}）。")
    out = call(ctx, "up")
    if out.status == UNKNOWN:
        return unknown_result(ctx, out)
    if out.status == REFUSED:
        return official_refused(ctx, out)
    if not out.ok:
        return result(ctx, FAILED, f"up 没成功：{out.reason}")
    return result(ctx, DONE, "控制栈起来了。")


def cmd_down(ctx: Ctx) -> Dict[str, Any]:
    b = ctx.build
    try:
        b.require_not_blocked()
        b.require_no_action()
    except RuleError as e:
        return refused(ctx, e)
    h = b.holding
    if h:
        dec = ctx.approver.ask("放行：带着积木收工",
                               f"手里还拿着给 {h['target']} 的积木。官方 down 会卸力，积木会掉下来。确定吗？")
        ctx.session.event("approval", what="down（手里有积木）", **dec.to_dict())
        if not dec.granted:
            return result(ctx, REFUSED, f"B 没有放行（{dec.note}）。先 place {h['target']} 再收工。")
    out = call(ctx, "down")
    if out.status == UNKNOWN:
        return unknown_result(ctx, out)
    if out.status == REFUSED:
        return official_refused(ctx, out)
    if not out.ok:
        return result(ctx, FAILED, f"down 没成功：{out.reason}。按官方说明处理（不要 Ctrl-C 运动服务）。")
    msg = "收工了。"
    if h:
        t = b.target(h["target"])
        t["status"] = "pending"
        _forget_source(b, h["target"])
        b.d["holding"] = None
        ctx.session.event("down_with_block", target=h["target"])
        ctx.save()
        msg += f"{h['target']} 的积木随卸力掉了，请 B 把它放回取料区（之后要重新 observe）。"
    return result(ctx, DONE, msg)


# ---------------- resolve ----------------

# 抓取结果未知时只有一个"解锁"选项：官方没记下这次抓取，就算夹着积木也放不了（算不出抓持偏移），
# 所以要 B 先把积木从夹爪取下放回取料区，再记为作废。
RESOLVE_PICK = ("手里没有积木（夹着的已经取下、放回取料区），机械臂在安全位置：这次抓取作废",)
RESOLVE_PLACE = ("积木已经放在目标位置：当作放下了，接着复检",
                 "积木还在夹爪里：当作没放",
                 "积木掉了或不在目标位置，已经拿开放回取料区：这次放置作废")
RESOLVE_KEEP = "还不清楚，先不解锁"


def _resolve_options(b: Build) -> List[str]:
    blk = b.blocked or {}
    act = blk.get("action") or b.action
    hold = blk.get("holding") or b.holding
    if (act and act.get("kind") == "place") or (not act and hold):
        return [*RESOLVE_PLACE, RESOLVE_KEEP]
    return [*RESOLVE_PICK, RESOLVE_KEEP]


def _sim_resolve_choice(ctx: Ctx, options: Sequence[str]) -> str:
    w = _sim_world(ctx)
    b = ctx.build
    blk = b.blocked or {}
    act = blk.get("action") or b.action or {}
    tid = act.get("target") or (blk.get("holding") or {}).get("target")
    if options[0] == RESOLVE_PLACE[0]:
        if w.get("held"):
            return RESOLVE_PLACE[1]
        near = _sim_find_near(ctx, tid) if tid else None
        if near and near["dist_mm"] <= ctx.cfg["verify.pos_tol_mm"] * 2:
            return RESOLVE_PLACE[0]
        return RESOLVE_PLACE[2]
    if w.get("held"):
        _sim_put_back(ctx, w)           # 模拟 B：把夹爪里的积木取下放回取料区
    return RESOLVE_PICK[0]


def _sim_put_back(ctx: Ctx, w: Dict[str, Any]) -> None:
    key = w.get("held")
    for blk in w["blocks"]:
        if blk["key"] == key and blk.get("home"):
            blk["x"], blk["y"] = blk["home"]
            blk["z"] = w["surface_z"]
    w["held"] = None
    w.setdefault("log", []).append({"at": store.now_text(), "event": "sim_human_put_back", "key": key})
    simflow.save_world(Path(ctx.build.d["sim"]["world"]), w)


def cmd_resolve(ctx: Ctx) -> Dict[str, Any]:
    b = ctx.build
    blk = b.blocked
    if not blk:
        return result(ctx, REFUSED, "搭建没有被锁住，不需要 resolve。")
    pid = blk.get("pid")
    if isinstance(pid, int) and store.pid_alive(pid):
        return result(ctx, REFUSED, f"上次超时的官方进程（pid {pid}）还在运行。等它结束，或由 B 按官方说明处理，"
                                    f"之后再 resolve。")
    options = _resolve_options(b)
    text = f"搭建被锁住的原因：{blk['reason']}\n请到现场看清楚，选实际情况："
    if ctx.sim:
        from .approval import SimApprover
        dec = SimApprover(_sim_resolve_choice(ctx, options)).choose("resolve", text, options)
    else:
        dec = ctx.approver.choose("核实并解锁", text, options)
    ctx.session.event("approval", what="resolve", **dec.to_dict())
    if not dec.granted or dec.choice == RESOLVE_KEEP:
        return result(ctx, REFUSED, f"没有解锁（{dec.note}）。", next=["status", "resolve"])
    act = blk.get("action") or b.action or {}
    hold = blk.get("holding") or b.holding
    tid = act.get("target") or (hold or {}).get("target")
    t = b.targets.get(tid) if tid else None
    choice = dec.choice
    msg = ""
    if choice == RESOLVE_PICK[0]:
        if t is not None:
            t["status"] = "failed" if t["attempts"] >= ctx.cfg["pick.max_attempts"] else "pending"
            _forget_source(b, tid)
        b.d["holding"] = None
        msg = f"记为：这次抓 {tid} 作废。"
    elif choice == RESOLVE_PLACE[0]:
        if t is not None:
            t["status"] = "placed"
            t["placed"] = {"at": store.now_text(), "resolved": True}
        b.d["holding"] = None
        msg = f"记为：{tid} 放下了，接着 verify {tid}。"
    elif choice == RESOLVE_PLACE[1]:
        if t is not None:
            t["status"] = "holding"
        b.d["holding"] = hold or {"target": tid, "color": t["color"] if t else None, "since": store.now_text()}
        msg = (f"记为：{tid} 还在手里。接着 place {tid}；如果被官方闸门拒绝，就 down（会请 B 确认），"
               f"B 把积木放回取料区后重新 pick。")
    elif choice == RESOLVE_PLACE[2]:
        if t is not None:
            t["status"] = "failed" if t["attempts"] >= ctx.cfg["pick.max_attempts"] else "pending"
            _forget_source(b, tid)
        b.d["holding"] = None
        msg = f"记为：这次放 {tid} 作废，积木已放回取料区。"
    b.d["action"] = None
    b.d["blocked"] = None
    ctx.session.event("resolved", choice=choice, target=tid)
    ctx.save()
    return result(ctx, DONE, msg + "已解锁。官方流程的状态可能还停在半路：下一个动作被官方闸门拒绝时，先运行 retreat。",
                  choice=choice)


# ---------------- reset ----------------

def _forget_source(b: Build, tid: str) -> None:
    """积木放回取料区后，不再把它当"抓走过的"。"""
    b.d["used_sources"] = [u for u in (b.d.get("used_sources") or []) if u.get("target") != tid]


def cmd_reset(ctx: Ctx, tid: str) -> Dict[str, Any]:
    """failed / verify_failed 的积木重新计为待抓。要 B 先把积木拿走放回取料区，并在弹窗里确认。"""
    b = ctx.build
    try:
        b.require_not_blocked()
        b.require_no_action()
        if b.holding:
            raise RuleError(f"手里还拿着给 {b.holding['target']} 的积木，先处理它。", "HOLDING")
        t = b.target(tid)
        if t["status"] not in ("failed", "verify_failed"):
            raise RuleError(f"{tid} 的状态是 {t['status']}，只有 failed 或 verify_failed 的才能 reset。", "BAD_STATUS")
        above = [i for i in b.dependents(tid) if b.targets[i]["status"] in PRESENT]
        if above:
            raise RuleError(f"{tid} 上面还压着 {short_list(above)}，要先把它们也拿掉并 reset。", "BLOCKS_ABOVE",
                            ids=above)
    except RuleError as e:
        return refused(ctx, e)
    where = "从底板上拿走" if t["status"] == "verify_failed" else "找到"
    dec = ctx.approver.ask(f"确认：重置 {tid}",
                           f"{tid}（{t['color']}）的积木已经{where}、平放回取料区了吗？确认后它重新计为待抓，抓取次数清零。")
    ctx.session.event("approval", what=f"reset {tid}", **dec.to_dict())
    if not dec.granted:
        return result(ctx, REFUSED, f"B 没有确认（{dec.note}），{tid} 保持 {t['status']}。")
    t.update(status="pending", attempts=0, verify=None, placed=None, source=None)
    _forget_source(b, tid)
    ctx.session.event("reset", target=tid)
    ctx.save()
    return result(ctx, DONE, f"{tid} 重新计为待抓。取料区变了，最好先 observe 再 pick。")


# ---------------- observe ----------------

def cmd_observe(ctx: Ctx, file: Optional[str]) -> Dict[str, Any]:
    b = ctx.build
    obs_dir = ctx.session.build_dir / "observations"
    n = len(list(obs_dir.glob("*.json"))) + 1 if obs_dir.is_dir() else 1
    if file:
        try:
            data = store.read_json(Path(file))
            obs = parse_observation(data)
        except (store.StoreError, ObservationError) as exc:
            return result(ctx, REFUSED, f"观测文件不能用：{exc}")
    elif ctx.sim:
        w = _sim_world(ctx)
        import random
        rng = random.Random(int(w.get("seed", 1)) + 7919 * n)
        bias = w.get("head_bias_m", [0.0, 0.0])
        blocks = []
        for blk in w["blocks"]:
            if blk["key"] == w.get("held"):
                continue
            blocks.append({"color": blk["color"],
                           "center_world": [round(blk["x"] + bias[0] + rng.gauss(0, 0.005), 4),
                                            round(blk["y"] + bias[1] + rng.gauss(0, 0.005), 4),
                                            round(blk["z"] + w["edge_m"] / 2, 4)],
                           "bbox_px": simflow.block_bbox(w, blk), "confidence": 0.95})
        data = {"format": "team-observation/1", "source": "sim", "at": store.now_text(), "image": None,
                "blocks": blocks}
        obs = parse_observation(data)
    else:
        return result(ctx, REFUSED, "真机上自动看取料区（block-observe 视觉）是第三期。现在可以用 --file 给一个"
                                    "观测文件（team-observation/1 格式），或者不 observe，抓的时候由人给框。")
    path = obs_dir / f"{n:03d}.json"
    store.write_json_atomic(path, data)
    b.d["observation"] = str(path)
    ctx.save()
    cands, dropped = _candidates(ctx, obs)
    have = count_by_color(cands)
    need = remaining_needs(b)
    short = shortages(need, have)
    msg = f"观测到 {len(obs.blocks)} 块，取料区里 {len(cands)} 块。"
    if short:
        msg += "不够：" + "，".join(f"{c} 需要 {v['need']} 有 {v['have']}" for c, v in short.items()) + "。"
    if ctx.frame is None:
        msg += "底板没标定，分不清哪些在底板上。"
    ctx.session.event("observed", path=str(path), supply=have, short=short)
    return result(ctx, DONE if not short else FAILED, msg, observation=str(path), supply=have, needs=need,
                  shortages=short, candidates=[c.to_dict() for c in cands], excluded=dropped)


# ---------------- auto（只在模拟里）----------------

def cmd_auto(ctx: Ctx, max_steps: int = 300) -> Dict[str, Any]:
    if not ctx.sim:
        return result(ctx, REFUSED, "build --auto 现在只能在模拟模式里用：真机上框和像素点要等第三期视觉自动给。")
    log: List[Dict[str, Any]] = []

    def run(name: str, fn, *args) -> Dict[str, Any]:
        ctx.calls = []
        r = fn(ctx, *args)
        log.append({"command": name, "status": r["status"], "message": r["message"]})
        return r

    flow_step = ctx.flow.flow().get("step")
    if flow_step in (None, "down"):
        r = run("up", cmd_up)
        if r["status"] != DONE:
            return result(ctx, r["status"], f"自动搭建停在 up：{r['message']}", log=log)
    for _ in range(max_steps):
        b = ctx.build
        if b.blocked:
            return result(ctx, UNKNOWN, f"自动搭建停下：{b.blocked['reason']}", log=log, next=["status", "resolve"])
        if b.action:
            a = b.action
            r = run(f"{a['kind']} {a['target']}", cmd_pick if a["kind"] == "pick" else cmd_place, a["target"])
        elif b.holding:
            r = run(f"place {b.holding['target']}", cmd_place, b.holding["target"])
        elif b.ids_with("placed"):
            tid = b.ids_with("placed")[0]
            r = run(f"verify {tid}", cmd_verify, tid)
        else:
            nxt = b.next_pickable(ctx.structure, ctx.cfg["pick.max_attempts"])
            if not nxt:
                done = all(t["status"] == "verified" for t in b.targets.values())
                msg = "全部搭完，复检都 PASS。" if done else "没有能继续放的积木了（看 status 里的 stuck）。"
                return result(ctx, DONE if done else FAILED, f"自动搭建结束：{msg}", log=log)
            r = run(f"pick {nxt[0]}", cmd_pick, nxt[0])
        if r["status"] == UNKNOWN:
            return result(ctx, UNKNOWN, f"自动搭建停下：{r['message']}", log=log, next=["status", "resolve"])
        if r["status"] == NEED:
            return result(ctx, NEED, f"自动搭建停下（模拟器给不出输入，比如取料区没有合适的积木）：{r['message']}",
                          log=log)
        if r["status"] == REFUSED and not b.blocked:
            return result(ctx, REFUSED, f"自动搭建停下：{r['message']}", log=log)
    return result(ctx, FAILED, f"自动搭建走了 {max_steps} 步还没完，停下。", log=log)
