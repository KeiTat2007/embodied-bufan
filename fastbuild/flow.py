"""改进版的抓、放和自动搭建。和 harness/actions.py 的区别：

1. 像素输入自动给：detect 的框、tri 的点和轮廓、grasp 的点都由颜色分割（+ PhysBrain 后备）给出；
   给不出时才停下（need_input），由模型或人用 --bbox/--uv 补，补完再 auto 接着走。
2. 头部图里有多个候选时，detect 不过（框里高度不对、离底板太近、官方判失败）就换下一个候选，
   不结束这次抓取；detect 不动机械臂，换候选只花几秒。
3. tri 自动给的点没过门限时，先去掉 --mask 用同一个点重试一次，再不行才要人给点。
4. 放行合并：auto 开始时 B 放行一次（含 up），之后抓和放不再逐个弹窗；前 fast.hover_confirm_first 块
   放之前悬停确认；复检仍每块一次（规则：没复检的不能接着抓）。出错（failed/unknown/refused）
   就收回放行，下次 auto 重新问。
5. 真机上 auto 也能用；fast.stop_on_fail=1 时一失败就停下，把判断交给模型或人。
6. 每块记时间：官方每步耗时、视觉耗时、等人点弹窗的时间，用 report 汇总。

规则（结果未知就锁住、支撑没 PASS 不能抓、官方收手后不认手里的积木等）全部沿用 harness 的账本和检查。
"""
from __future__ import annotations

import json
import shutil
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from harness import actions as A
from harness import store
from harness.ledger import RuleError

from . import runtime
from . import vision as V
from .runtime import FastCtx

DONE, NEED, FAILED, REFUSED, UNKNOWN = A.DONE, A.NEED, A.FAILED, A.REFUSED, A.UNKNOWN


def _ev(ctx: FastCtx, ev_kind: str, **data: Any) -> None:
    ctx.session.event(ev_kind, t=round(time.time(), 3), **data)


def _ask(ctx: FastCtx, title: str, text: str, what: str) -> Dict[str, Any]:
    t0 = time.monotonic()
    dec = ctx.approver.ask(title, text)
    d = dec.to_dict()
    _ev(ctx, "approval", what=what, wait_s=round(time.monotonic() - t0, 2), **d)
    return d


def _last_image(out) -> Optional[str]:
    imgs = out.images()
    return imgs[-1] if imgs else None


def _fast(ctx: FastCtx) -> Dict[str, Any]:
    return ctx.build.d.setdefault("fast", {"version": 1, "grant": None, "placed_count": 0})


def _revoke(ctx: FastCtx, why: str) -> None:
    runtime.revoke_grant(ctx, why)


def _fresh_image(path: Optional[str], out) -> Optional[str]:
    """这次调用写出的、存在且非空的图片；不是就返回 None。"""
    from harness.official import fresh_file
    return path if fresh_file(path, out.started_at) else None


def _frame_problem(ctx: FastCtx, d: Dict[str, Any], bbox: List[float]) -> Optional[str]:
    """官方 detect 带框时会重拍一帧、写回同一个文件。拿它和给框用的那一帧比：框内平均灰度差超过
    fast.frame_diff_max 就认为不是同一个场景（框和深度不同帧），返回问题；对得上返回 None。"""
    ref, cur = d.get("head_frame0"), d.get("head_image")
    if not ref or not cur:
        return "没有给框用的那一帧的副本，核对不了 detect 用的是不是同一帧"
    try:
        a = V.load_image(ref)
        b = V.load_image(cur)
    except Exception as exc:  # noqa: BLE001
        return f"读不了头部图做帧核对：{type(exc).__name__}: {exc}"
    if a.shape != b.shape:
        return f"detect 用的帧尺寸 {list(b.shape[:2])} 和给框的图 {list(a.shape[:2])} 不同"
    Hh, Ww = a.shape[:2]
    x0, y0 = max(0, int(bbox[0])), max(0, int(bbox[1]))
    x1, y1 = min(Ww, int(round(bbox[2])) + 1), min(Hh, int(round(bbox[3])) + 1)
    if x1 <= x0 or y1 <= y0:
        return "框不在图内"
    ga = a[y0:y1, x0:x1].astype("float32").mean(axis=-1)
    gb = b[y0:y1, x0:x1].astype("float32").mean(axis=-1)
    diff = float(abs(ga - gb).mean())
    d.setdefault("frame_diffs", []).append(round(diff, 2))
    lim = float(ctx.fcfg["fast.frame_diff_max"])
    if diff > lim:
        return (f"给框用的头部图和 detect 实际用的帧在框内平均差 {diff:.1f}（上限 {lim:g}）：场景变了，"
                f"框和深度可能不是同一帧")
    return None


# ---------------- pick ----------------

def cmd_pick(ctx: FastCtx, tid: str, bbox: Optional[List[float]] = None, uv: Optional[List[float]] = None,
             preapproved: bool = False, by: Optional[str] = None) -> Dict[str, Any]:
    b = ctx.build
    if by and (bbox is not None or uv is not None):
        _ev(ctx, "manual_input", target=tid, by=by, bbox=bbox, uv=uv)
    source = None
    try:
        b.require_not_blocked()
        a = b.action
        if a and not (a["kind"] == "pick" and a["target"] == tid):
            b.require_no_action()
        if not a:
            b.check_pickable(tid, ctx.structure, ctx.cfg["pick.max_attempts"])
            source = A.choose_source(ctx, tid)
    except RuleError as e:
        return A.refused(ctx, e)
    if not a:
        t = b.target(tid)
        if preapproved:
            dec = {"granted": True, "by": "auto_grant", "choice": None, "note": "自动搭建开始时已放行"}
        else:
            dec = _ask(ctx, f"放行：抓 {tid}",
                       f"抓第 {t['order']} 块：{tid}（{t['color']}，第 {t['layer']} 层）。第 {t['attempts'] + 1} 次尝试。\n"
                       f"框和像素点由颜色分割自动给。机械臂会动：detect → plan → demo → tri → pre → grasp。",
                       f"pick {tid}")
            if not dec["granted"]:
                return A.result(ctx, REFUSED, f"B 没有放行抓 {tid}（{dec['note']}）。什么都没做。", approval=dec)
        t["attempts"] += 1
        a = {"kind": "pick", "target": tid, "stage": "detect_frame", "started_at": store.now_text(),
             "data": {"tag": f"{tid}_{t['attempts']}", "source": source, "approval": dec, "detect_tries": 0,
                      "tri_tries": 0, "head_cands": None, "cand_i": 0, "t0": round(time.time(), 3)}}
        b.d["action"] = a
        _ev(ctx, "pick_start", target=tid, attempt=t["attempts"])
        ctx.save()
    stage = a["stage"]
    if bbox is not None and stage != "need_bbox":
        return A.result(ctx, REFUSED, f"现在（阶段 {stage}）不需要框，没有使用 --bbox。按 next 走。")
    if uv is not None and stage not in ("need_uv_tri", "need_uv_grasp"):
        return A.result(ctx, REFUSED, f"现在（阶段 {stage}）不需要像素点，没有使用 --uv。按 next 走。")
    return _run_pick(ctx, a, {"bbox": bbox, "uv": uv})


def _need(ctx: FastCtx, a: Dict[str, Any], kind: str, image: Optional[str], hint: str, why: str,
          annotated: Optional[str] = None, suggested: Any = None) -> Dict[str, Any]:
    """停下等输入。坐标只由 B 给：pick <id> --click 弹出这张图让 B 框或点；没有桌面时 B 看图口头给，
    再用 --bbox / --uv 原样填。模型（DeepSeek）不自己读图给坐标。"""
    r = A._need(ctx, a, kind, image, hint, suggested, extra=f"自动给不出（{why}）。")
    tid = a["target"]
    arg = "--bbox '[x0,y0,x1,y1]'" if kind == "bbox" else "--uv '[u,v]'"
    act = "框出一块积木" if kind == "bbox" else "点积木顶面中心"
    r["message"] = (f"自动给不出（{why}）。需要{'框' if kind == 'bbox' else '像素点'}：{hint}。"
                    f"请 B 运行 pick {tid} --click，在弹出的图上{act}（回车确认）；"
                    f"没有桌面时由 B 看图给坐标，原样填进 pick {tid} {arg}。")
    r["next"] = [f"pick {tid} --click", f"pick {tid} {arg}（坐标由 B 给）", "retreat"]
    r["need"]["annotated"] = annotated
    r["need"]["by"] = "B"
    r["need"]["why"] = why
    _ev(ctx, "need_input", target=tid, need_kind=kind, why=why)
    return r


def pending_need(ctx: FastCtx) -> Optional[Dict[str, Any]]:
    """当前抓取停在哪个要输入的阶段：{"target", "kind", "image", "annotated", "hint"}；没有返回 None。"""
    a = ctx.build.action
    if not a or a.get("kind") != "pick":
        return None
    d = a.get("data") or {}
    color = ctx.build.target(a["target"])["color"]
    st = a.get("stage")
    if st == "need_bbox":
        return {"target": a["target"], "kind": "bbox", "image": d.get("head_image"),
                "annotated": d.get("head_annotated"), "hint": f"头部图：框出取料区里一块 {color} 积木"}
    if st == "need_uv_tri":
        return {"target": a["target"], "kind": "uv", "image": d.get("demo_image"),
                "annotated": (d.get("tri_auto") or {}).get("annotated"), "hint": f"腕部图：点 {color} 积木顶面中心"}
    if st == "need_uv_grasp":
        return {"target": a["target"], "kind": "uv", "image": d.get("pre_image"),
                "annotated": (d.get("grasp_auto") or {}).get("annotated"), "hint": f"腕部图：点 {color} 积木顶面中心"}
    return None


def _world_of(cw: Any, z_top: Any, edge_m: Optional[float]) -> Optional[List[float]]:
    if not isinstance(cw, list) or len(cw) < 2:
        return None
    z = cw[2] if len(cw) >= 3 and isinstance(cw[2], (int, float)) else None
    if z is None and isinstance(z_top, (int, float)):
        z = z_top - (edge_m or 0.04) / 2
    if z is None:
        return None
    return [float(cw[0]), float(cw[1]), float(z)]


def _points(d: Dict[str, Any], edge_m: Optional[float], use_tri: bool) -> List[Optional[List[float]]]:
    """[目标, 同色其他积木...] 的世界坐标。用了 tri 之后目标换成 tri 的 xy，其他积木按同样的差值平移
    （头部相机的偏差对同一帧里的几块基本一样）。"""
    det = d.get("detect") or {}
    tgt = _world_of(det.get("center_world"), det.get("z_top"), edge_m)
    if tgt is None:
        return [None]
    shift = (0.0, 0.0)
    if use_tri and d.get("tri_xy"):
        shift = (float(d["tri_xy"][0]) - tgt[0], float(d["tri_xy"][1]) - tgt[1])
        tgt = [float(d["tri_xy"][0]), float(d["tri_xy"][1]), tgt[2]]
    out: List[Optional[List[float]]] = [tgt]
    for o in d.get("others") or []:
        w = _world_of(o.get("center_world"), o.get("z_top"), edge_m)
        if w is not None:
            out.append([w[0] + shift[0], w[1] + shift[1], w[2]])
    return out


def _same_bbox(a: Any, b: Any) -> bool:
    return isinstance(a, list) and isinstance(b, list) and [round(x) for x in a] == [round(x) for x in b]


def _detect_others(ctx: FastCtx, a: Dict[str, Any], target_bbox: List[float]) -> Optional[Dict[str, Any]]:
    """对头部图里同色的其他候选各 detect 一次（不动机械臂），记下位置给腕部图配对用。
    目标最后再 detect，所以官方流程里的目标仍是它。出错（结果未知、被拒）就返回要交出去的结果。"""
    d = a["data"]
    seen = d.setdefault("seen", [])
    tried = d.setdefault("others_tried", [])
    for c in d.get("head_cands") or []:
        bb = c["bbox"]
        if _same_bbox(bb, target_bbox) or any(_same_bbox(bb, t) for t in tried):
            continue
        tried.append(bb)
        out = A.call(ctx, "detect", d["tag"], A._fmt_px(bb))
        if out.status == UNKNOWN:
            return A.unknown_result(ctx, out)
        if out.status == REFUSED:
            return A.official_refused(ctx, out)
        fp = _frame_problem(ctx, d, bb)
        if fp:
            return A._abort_pick(ctx, a, f"测同色其他积木时，{fp}。停下这次识别", motion=False)
        tg = out.state.get("target") or {}
        if out.ok and A.xy_ok(tg.get("center_world")):
            seen.append({"bbox": bb, "center_world": tg["center_world"], "z_top": tg.get("z_top")})
        _ev(ctx, "detect_other", target=a["target"], bbox=bb, ok=out.ok, center_world=tg.get("center_world"))
        ctx.save()
    return None


def _run_pick(ctx: FastCtx, a: Dict[str, Any], given: Dict[str, Any]) -> Dict[str, Any]:
    b = ctx.build
    t = b.target(a["target"])
    d = a["data"]
    color = t["color"]
    edge_mm = ctx.cfg["block.edge_mm"]
    edge_m = None if not edge_mm else edge_mm / 1000.0
    retries = int(ctx.cfg["pick.tri_retries"])
    px = ctx.pixels
    px.prefix = f"{a['target']}_a{t['attempts']}"        # 标注图按 编号_第几次 命名，日志指向当时的图
    while True:
        st = a["stage"]
        if st == "detect_frame":
            allowed = ctx.flow.flow().get("next_allowed")
            if allowed and "detect" not in allowed:
                if "retreat" not in allowed:
                    return A.result(ctx, REFUSED, f"官方流程现在只允许 {allowed}，不能开始抓。先按官方说明处理"
                                                  f"（通常是 up 或 down）。")
                r = A.call(ctx, "retreat")
                if r.status == UNKNOWN:
                    return A.unknown_result(ctx, r)
                if not r.ok:
                    return A._abort_pick(ctx, a, f"开始前要先收手对齐官方流程，但 retreat 没成功：{r.reason}", motion=False)
            out = A.call(ctx, "detect", d["tag"])
            if out.status == UNKNOWN:
                return A.unknown_result(ctx, out)
            if out.status == REFUSED:
                return A.official_refused(ctx, out)
            if not out.ok:
                return A._abort_pick(ctx, a, f"头部相机拍不到图：{out.reason}", motion=False)
            img = _fresh_image(_last_image(out), out)
            if img is None:
                return A._abort_pick(ctx, a, f"detect 取图后没有这次拍的有效图片（{_last_image(out)!r}）", motion=False)
            d["head_image"] = img
            # 留一份给框用的这一帧：之后官方带框 detect 会重拍并写回同一个文件，要拿它核对是不是同一个场景
            try:
                ctx.pixels.out_dir.mkdir(parents=True, exist_ok=True)
                f0 = ctx.pixels.out_dir / f"{d['tag']}_frame0{Path(img).suffix}"
                shutil.copyfile(img, f0)
                d["head_frame0"] = str(f0)
            except OSError:
                d["head_frame0"] = None
            d["head_cands"], d["cand_i"] = None, 0
            d["seen"], d["others_tried"] = [], []
            a["stage"] = "need_bbox"
            ctx.save()
            continue
        if st == "need_bbox":
            bx = A._take(given, "bbox")
            manual = bx is not None
            if bx is None:
                if d.get("head_cands") is None:
                    src = d.get("source") or {}
                    sb = src.get("bbox_px")
                    prefer = None if not sb else [(sb[0] + sb[2]) / 2.0, (sb[1] + sb[3]) / 2.0]
                    try:
                        hc = px.head_candidates(d["head_image"], color, prefer)
                    except Exception as exc:  # noqa: BLE001 - 读图或分割出错就交给人
                        hc = {"cands": [], "note": f"{type(exc).__name__}: {exc}", "annotated": None, "seconds": 0}
                    d["head_cands"] = hc["cands"]
                    d["head_note"] = hc.get("note")
                    d["head_annotated"] = hc.get("annotated")
                    _ev(ctx, "vision", target=a["target"], what="head", n=len(hc["cands"]), note=hc.get("note"),
                        pb=hc.get("pb"), seconds=hc.get("seconds"), annotated=hc.get("annotated"))
                    ctx.save()
                cands = d["head_cands"]
                if len(cands) > int(ctx.fcfg["fast.max_head_cands"]):
                    return _need(ctx, a, "bbox", d.get("head_image"),
                                 f"在头部图像上框出取料区里一块 {color} 积木（只框一块，不要框底板上的）",
                                 f"头部图里有 {len(cands)} 个 {color} 候选，超过 {ctx.fcfg['fast.max_head_cands']} 个，"
                                 f"不逐一试", d.get("head_annotated"), (d.get("source") or {}).get("bbox_px"))
                if d["cand_i"] >= len(cands):
                    why = d.get("head_note") or (f"{len(cands)} 个候选都被 detect 或检查否掉了" if cands else "没有候选")
                    return _need(ctx, a, "bbox", d.get("head_image"),
                                 f"在头部图像上框出取料区里一块 {color} 积木（只框一块，不要框底板上的）", why,
                                 d.get("head_annotated"), (d.get("source") or {}).get("bbox_px"))
                bx = cands[d["cand_i"]]["bbox"]
                # 同色配对要靠投影；投影关着时测邻块没有用，只会多花几次 detect
                if (int(ctx.fcfg["fast.detect_others"]) == 1 and int(ctx.fcfg["fast.projector"]) == 1
                        and len(cands) > 1):
                    r = _detect_others(ctx, a, bx)
                    if r is not None:
                        return r
            out = A.call(ctx, "detect", d["tag"], A._fmt_px(bx))
            if out.status == UNKNOWN:
                return A.unknown_result(ctx, out)
            if out.status == REFUSED:
                return A.official_refused(ctx, out)
            fp = _frame_problem(ctx, d, bx)
            if fp:
                _ev(ctx, "frame_mismatch", target=a["target"], bbox=bx, why=fp)
                return A._abort_pick(ctx, a, f"{fp}。停下这次识别（不换候选）", motion=False)
            reject = None if out.ok else out.reason
            tgt = out.state.get("target") or {}
            if reject is None:
                h = tgt.get("height_m")
                if edge_mm and not A.finite(h):
                    reject = f"官方 detect 没给出有效的物体高度（{h!r}），核对不了边长"
                elif ctx.frame is not None and not A.xy_ok(tgt.get("center_world")):
                    reject = f"官方 detect 没给出有效的位置（{tgt.get('center_world')!r}），判断不了是不是底板上的积木"
                elif edge_mm and isinstance(h, (int, float)):
                    tol = ctx.cfg["pick.height_tol_pct"] / 100.0
                    if abs(h * 1000 - edge_mm) > tol * edge_mm:
                        reject = (f"框里物体高 {h * 1000:.0f} mm，和积木边长 {edge_mm:g} mm 差太多"
                                  f"（允许 ±{tol * 100:.0f}%）")
            cw = tgt.get("center_world")
            if reject is None and ctx.frame is not None and isinstance(cw, list) and len(cw) >= 2:
                bd = A.board_distance_m(ctx.frame, float(cw[0]), float(cw[1]))
                if bd < ctx.cfg["supply.board_margin_coarse_mm"] / 1000.0:
                    reject = f"离底板边缘只有 {bd * 1000:.0f} mm（头部相机估计），可能是已经搭上去的"
            if out.ok and A.xy_ok(cw):
                d.setdefault("seen", []).append({"bbox": bx, "center_world": cw, "z_top": tgt.get("z_top")})
            if reject is not None:
                d["detect_tries"] += 1
                _ev(ctx, "candidate_rejected", target=a["target"], bbox=bx, why=reject, manual=manual)
                ctx.save()
                if manual:
                    if d["detect_tries"] <= retries:
                        return _need(ctx, a, "bbox", d.get("head_image"), f"框出一块 {color} 积木", reject)
                    return A._abort_pick(ctx, a, reject, motion=False)
                d["cand_i"] += 1
                ctx.save()
                continue
            d["detect"] = {"bbox": bx, "center_world": cw, "z_top": tgt.get("z_top"), "height_m": tgt.get("height_m")}
            d["others"] = [o for o in (d.get("seen") or []) if not _same_bbox(o.get("bbox"), bx)]
            a["stage"] = "plan"
            ctx.save()
            continue
        if st == "plan":
            out = A.call(ctx, "plan")
            if out.status == UNKNOWN:
                return A.unknown_result(ctx, out)
            if out.status == REFUSED:
                return A.official_refused(ctx, out)
            if not out.ok:
                return A._abort_pick(ctx, a, f"选不出臂（可能够不到）。{out.reason}", motion=True)
            d["arm"] = out.state.get("arm")
            a["stage"] = "demo"
            ctx.save()
            continue
        if st == "demo":
            out = A.call(ctx, "demo")
            if out.status == UNKNOWN:
                return A.unknown_result(ctx, out)
            if out.status == REFUSED:
                return A.official_refused(ctx, out)
            if not out.ok:
                return A._abort_pick(ctx, a, out.reason, motion=True)
            d["demo_image"] = _fresh_image(_last_image(out), out)
            if d["demo_image"] is None:
                return A._abort_pick(ctx, a, f"demo 成功但没有这次拍的腕部图（{_last_image(out)!r}），"
                                             f"不能让人在不存在的图上补点", motion=True)
            gp = out.value("gripper_px")
            d["gripper_px"] = gp if isinstance(gp, list) and len(gp) == 2 else None
            d["tri_nomask"] = False
            a["stage"] = "need_uv_tri"
            ctx.save()
            continue
        if st == "need_uv_tri":
            u = A._take(given, "uv")
            manual = u is not None
            mask = None
            if u is None:
                if d.get("tri_auto") is None:
                    px.prefix = f"{a['target']}_a{t['attempts']}"
                    t_p = time.monotonic()
                    try:
                        exp = px.expected_uvs(d["demo_image"], d.get("arm"), _points(d, edge_m, use_tri=False))
                    except Exception as exc:  # noqa: BLE001
                        exp = {"ok": False, "uvs": [], "reason": f"{type(exc).__name__}: {exc}"}
                    proj_s = round(time.monotonic() - t_p, 3)
                    try:
                        pk = px.wrist_point(d["demo_image"], color, exp["uvs"] if exp.get("ok") else None, "tri",
                                            d.get("gripper_px"))
                        pkd = pk.to_dict()
                        pkd["mask"] = pk.mask
                    except Exception as exc:  # noqa: BLE001
                        pkd = {"ok": False, "why": f"{type(exc).__name__}: {exc}"}
                    pkd["expected_info"] = {k: exp.get(k) for k in ("ok", "uvs", "source", "reason")}
                    d["tri_auto"] = pkd
                    _ev(ctx, "vision", target=a["target"], what="tri", ok=pkd["ok"], uv=pkd.get("value"),
                        why=pkd.get("why"), source=pkd.get("source"), expected=pkd["expected_info"],
                        seconds=pkd.get("seconds"), projector_s=proj_s, pb=pkd.get("pb"),
                        annotated=pkd.get("annotated"))
                    ctx.save()
                pkd = d["tri_auto"]
                if not pkd["ok"]:
                    return _need(ctx, a, "uv", d.get("demo_image"), "在腕部图像（demo 位）上点目标积木顶面的中心",
                                 pkd.get("why") or "没选出来", pkd.get("annotated"))
                u = pkd["value"]
                mask = None if d.get("tri_nomask") else pkd.get("mask")
            args = [A._fmt_px(u), "60"]
            if mask:
                args += ["--mask", json.dumps([[int(round(x)), int(round(y))] for x, y in mask])]
            out = A.call(ctx, "tri", *args)
            if out.status == UNKNOWN:
                return A.unknown_result(ctx, out)
            if out.status == REFUSED:
                return A.official_refused(ctx, out)
            if not out.ok:
                d["tri_tries"] += 1
                ctx.save()
                if not manual and mask and not d.get("tri_nomask"):
                    d["tri_nomask"] = True             # 先去掉轮廓用同一个点再试一次
                    ctx.save()
                    continue
                if d["tri_tries"] <= retries:
                    d["tri_auto"] = {"ok": False, "why": f"tri 没过：{out.reason}", "annotated":
                                     (d.get("tri_auto") or {}).get("annotated")}
                    ctx.save()
                    return _need(ctx, a, "uv", d.get("demo_image"), "在腕部图像上点目标积木顶面的中心",
                                 f"{out.reason}；换一个点再试（第 {d['tri_tries']}/{retries} 次重试）",
                                 (d.get("tri_auto") or {}).get("annotated"))
                return A._abort_pick(ctx, a, out.reason, motion=True)
            tgt = out.state.get("target") or {}
            cw = tgt.get("center_world")
            if ctx.frame is not None and not A.xy_ok(cw):
                return A._abort_pick(ctx, a, f"tri 过了但官方没给出有效的位置（{cw!r}），判断不了是不是底板上的积木，不抓",
                                     motion=True)
            if ctx.frame is not None and isinstance(cw, list) and len(cw) >= 2:
                bd = A.board_distance_m(ctx.frame, float(cw[0]), float(cw[1]))
                if bd < ctx.cfg["supply.board_margin_fine_mm"] / 1000.0:
                    return A._abort_pick(ctx, a, f"tri 实测这块离底板边缘只有 {bd * 1000:.0f} mm，是底板上的积木，不抓",
                                         motion=True)
            d["tri_xy"] = None if not isinstance(cw, list) else [cw[0], cw[1]]
            # tri 过了以后官方会按校正后的位置重选臂和抓法（choose_arm_strategy）：
            # 之后 pre 图的投影、记下的"哪条臂拿着"都要用新的臂。
            arm1, strat1 = out.state.get("arm"), out.state.get("strategy")
            if arm1 in ("left", "right") and arm1 != d.get("arm"):
                _ev(ctx, "arm_switched", target=a["target"], before=d.get("arm"), after=arm1, strategy=strat1)
                d["arm"] = arm1
            d["strategy"] = strat1 if isinstance(strat1, str) else None
            if d["strategy"] == "side" and int(ctx.fcfg["fast.allow_side"]) == 0:
                return A._abort_pick(ctx, a, f"官方 tri 后选了侧抓（{d.get('arm')} 臂），fast.allow_side=0 不抓。"
                                             f"把这块在取料区挪个位置再试，或把 fast.allow_side 改成 1", motion=True)
            a["stage"] = "pre"
            ctx.save()
            continue
        if st == "pre":
            out = A.call(ctx, "pre")
            if out.status == UNKNOWN:
                return A.unknown_result(ctx, out)
            if out.status == REFUSED:
                return A.official_refused(ctx, out)
            if not out.ok:
                return A._abort_pick(ctx, a, out.reason, motion=True)
            d["pre_image"] = _fresh_image(_last_image(out), out)
            if d["pre_image"] is None:
                return A._abort_pick(ctx, a, f"pre 成功但没有这次拍的腕部图（{_last_image(out)!r}），"
                                             f"不能让人在不存在的图上补点", motion=True)
            d["grasp_auto"] = None
            a["stage"] = "need_uv_grasp"
            ctx.save()
            continue
        if st == "need_uv_grasp":
            u = A._take(given, "uv")
            if u is None:
                if d.get("grasp_auto") is None:
                    px.prefix = f"{a['target']}_a{t['attempts']}"
                    t_p = time.monotonic()
                    try:
                        exp = px.expected_uvs(d["pre_image"], d.get("arm"), _points(d, edge_m, use_tri=True))
                    except Exception as exc:  # noqa: BLE001
                        exp = {"ok": False, "uvs": [], "reason": f"{type(exc).__name__}: {exc}"}
                    proj_s = round(time.monotonic() - t_p, 3)
                    try:
                        pk = px.wrist_point(d["pre_image"], color, exp["uvs"] if exp.get("ok") else None, "grasp",
                                            None)
                        pkd = pk.to_dict()
                    except Exception as exc:  # noqa: BLE001
                        pkd = {"ok": False, "why": f"{type(exc).__name__}: {exc}"}
                    d["grasp_auto"] = pkd
                    _ev(ctx, "vision", target=a["target"], what="grasp", ok=pkd["ok"], uv=pkd.get("value"),
                        why=pkd.get("why"), source=pkd.get("source"), seconds=pkd.get("seconds"),
                        projector_s=proj_s, pb=pkd.get("pb"), annotated=pkd.get("annotated"))
                    ctx.save()
                pkd = d["grasp_auto"]
                if not pkd["ok"]:
                    return _need(ctx, a, "uv", d.get("pre_image"), "在腕部图像（pre 位）上点目标积木顶面的中心",
                                 pkd.get("why") or "没选出来", pkd.get("annotated"))
                u = pkd["value"]
            out = A.call(ctx, "grasp", A._fmt_px(u))
            if out.status == UNKNOWN:
                return A.unknown_result(ctx, out)
            if out.status == REFUSED:
                return A.official_refused(ctx, out)
            if not out.ok:
                return A._abort_pick(ctx, a, out.reason, motion=True)
            held, held_src, problem = A.grasp_evidence(ctx, out)
            if problem:
                _ev(ctx, "hold_unconfirmed", target=a["target"], why=problem, strategy=d.get("strategy"))
                return A.hold_unknown(ctx, out, problem)
            if edge_mm and abs(held - edge_mm) > ctx.cfg["pick.held_tol_mm"]:
                r = A.call(ctx, "retreat")
                if r.status == UNKNOWN:
                    return A.unknown_result(ctx, r)
                A.block(ctx, f"合爪后开度 {held:.1f} mm，和积木边长 {edge_mm:g} mm 差太多（允许 ±"
                             f"{ctx.cfg['pick.held_tol_mm']:g} mm）：可能夹歪了或夹了两块。已收手，手里可能有东西",
                        call_brief=out.to_dict(brief=True))
                return A.result(ctx, UNKNOWN, "抓到的东西尺寸不对，已收手并锁住搭建；请 B 看夹爪里是什么，然后 resolve。",
                                next=["status", "resolve"])
            b.d["holding"] = {"target": a["target"], "color": color, "since": store.now_text(),
                              "held_mm": held, "held_source": held_src, "arm": out.state.get("arm") or d.get("arm"),
                              "strategy": d.get("strategy"), "tri_xy": d.get("tri_xy")}
            t["status"] = "holding"
            t["source"] = {"tri_xy": d.get("tri_xy"), "detect": d.get("detect"), "seen": d.get("source")}
            src = d.get("source") or {}
            head = (d.get("detect") or {}).get("center_world")
            b.d.setdefault("used_sources", []).append({
                "target": a["target"], "obs": src.get("obs"), "index": src.get("index"),
                "head_xy": None if not isinstance(head, list) else head[:2], "tri_xy": d.get("tri_xy")})
            b.d["action"] = None
            _ev(ctx, "picked", target=a["target"], held_mm=held, seconds=round(time.time() - float(d.get("t0") or time.time()), 1))
            ctx.save()
            return A.result(ctx, DONE, f"抓到了 {a['target']}（开度 {held:.1f} mm，来自{held_src}）。"
                                       f"下一步：place {a['target']}。")
        raise RuntimeError(f"未知阶段 {st}")


# ---------------- place ----------------

# 官方 place_block --hover-only 实际会走"转运高度 → 目标上方 → 下落"，降到放置高度上方约 gap（默认 4 mm）才停，
# 中途碰到东西会回退 8 mm。所以 B 的悬停确认发生在下落之后、松爪之前，不是"下探前"。
HOVER_NOTE = ("会先下落到放置高度上方几毫米停住（官方 hover-only 会执行下落段，可能已经轻触下面的积木），"
              "再弹窗让你确认位置、决定是否松爪。")

def yaw_args(ctx: FastCtx, t: Dict[str, Any]) -> Tuple[Optional[List[str]], Optional[str]]:
    """这块要不要转腕放置。返回 (给 yawplace 的参数, None)；不转返回 (None, None)；要转却转不了返回 (None, 原因)。

    yaw.mode 1：只有布局要转角的块（t["rotate"]）转；2：每块都按目标角度转（转不了的不要求转角的块照常放）。"""
    mode = int(ctx.fcfg["yaw.mode"])
    if mode == 0:
        return None, ("fastbuild.yaml 的 yaw.mode 是 0（不用转腕放置）" if t["rotate"] else None)
    if mode == 1 and not t["rotate"]:
        return None, None
    problem = None
    w = t.get("world") or {}
    yaw = w.get("yaw_deg")
    edge_mm = ctx.cfg["block.edge_mm"]
    if ctx.yaw_flow is None:
        problem = ctx.yaw_problem or "转腕放置用不了"
    elif not A.finite(yaw):
        problem = "没有目标在世界坐标里的角度（底板没标定？）"
    elif edge_mm is None and not ctx.sim:
        problem = "缺积木边长 block.edge_mm（转腕高度要用它）"
    if problem:
        return None, (problem if t["rotate"] else None)
    f = ctx.fcfg
    return ["--yaw", f"{float(yaw):.3f}", "--edge", f"{(edge_mm or 40.0) / 1000.0:.4f}",
            "--max-rot", f"{f['yaw.max_rot_deg']:g}", "--step", f"{f['yaw.step_deg']:g}",
            "--skip", f"{f['yaw.skip_deg']:g}", "--rot-clear", f"{f['yaw.rot_clear_mm'] / 1000.0:.4f}",
            "--ori-tol", f"{f['yaw.ori_tol_deg']:g}", "--yaw-tol", f"{f['yaw.tol_deg']:g}"], None


def _yaw_text(t: Dict[str, Any], yargs: Optional[List[str]]) -> str:
    if not yargs:
        return ""
    return (f"放之前会在目标上方原地转腕，把积木转到 {t['yaw_deg']:g}°（网页角度；世界坐标 {yargs[1]}°），"
            f"实际转多少按夹爪开口轴算、按 90° 对称取最少的。")


def cmd_place(ctx: FastCtx, tid: str, preapproved: bool = False) -> Dict[str, Any]:
    b = ctx.build
    try:
        b.check_placeable(tid, ctx.structure)
    except RuleError as e:
        return A.refused(ctx, e)
    t = b.target(tid)
    yargs, yproblem = yaw_args(ctx, t)
    if yproblem:
        return A.result(ctx, REFUSED, f"{tid} 要转 {t['yaw_equiv_deg']:g}°，但转腕放置用不了：{yproblem}。"
                                      f"积木还在手里；不放了就 down（B 确认后卸力），B 把积木放回取料区。",
                        code="ROTATION_NOT_SUPPORTED", next=["down", "status"])
    a = b.action
    if not a:
        allowed = ctx.flow.flow().get("next_allowed") or []
        if "place_block" not in allowed:
            return A.result(ctx, REFUSED, f"官方流程现在只允许 {allowed}，不认手里这块积木。运行 down（会请 B 确认，"
                                          f"积木会随卸力掉下），B 把积木放回取料区，然后重新 pick {tid}。", next=["down"])
        f = _fast(ctx)
        hover = int(f.get("placed_count", 0)) < int(ctx.fcfg["fast.hover_confirm_first"])
        if preapproved:
            dec = {"granted": True, "by": "auto_grant", "choice": None, "note": "自动搭建开始时已放行"}
        else:
            w = t["world"]
            dec = _ask(ctx, f"放行：放 {tid}",
                       f"放第 {t['order']} 块：{tid}（{t['color']}，第 {t['layer']} 层）。\n"
                       f"目标：x={w['x_m']:.4f} m，y={w['y_m']:.4f} m，下方顶面 z={t['z_base_m']:.4f} m。\n"
                       + _yaw_text(t, yargs)
                       + (HOVER_NOTE if hover else "会直接放下。"), f"place {tid}")
            if not dec["granted"]:
                return A.result(ctx, REFUSED, f"B 没有放行放 {tid}（{dec['note']}）。积木还在手里。", approval=dec)
        a = {"kind": "place", "target": tid, "started_at": store.now_text(), "stage": "hover" if hover else "place",
             "data": {"approval": dec}}
        b.d["action"] = a
        _ev(ctx, "place_start", target=tid, hover=hover, yaw=None if not yargs else float(yargs[1]))
        ctx.save()
    if yargs:
        r = A._run_place(ctx, a, extra=yargs, flow=ctx.yaw_flow,
                         hover_note=f"（已经转腕到目标角度 {t['yaw_deg']:g}°，看角度对不对。）")
        miss = ctx.yaw_flow.last_unreachable if ctx.yaw_flow is not None else None
        if r["status"] == REFUSED and miss is not None:
            return _yaw_unreachable(ctx, tid, miss)
    else:
        r = A._run_place(ctx, a)
    if r["status"] == DONE:
        f = _fast(ctx)
        f["placed_count"] = int(f.get("placed_count", 0)) + 1
        ctx.save()
    return r


def _yaw_unreachable(ctx: FastCtx, tid: str, miss: Dict[str, Any]) -> Dict[str, Any]:
    """转腕放置算出来做不到：一步没动、官方没记录，积木还在手里，官方仍认它。"""
    b = ctx.build
    b.d["action"] = None
    y = miss.get("yaw") or {}
    turn = y.get("suggest_supply_turn_deg")
    _ev(ctx, "yaw_unreachable", target=tid, reason=miss.get("reason"), yaw=y)
    ctx.save()
    hint = (f"B 放回时先把它在取料区转大约 {turn:g}°（俯视，从世界 +x 转向 +y 为正，即机器人坐标的逆时针），"
            f"这样抓起来后基本不用再转。" if A.finite(turn) else "")
    return A.result(ctx, REFUSED, f"{tid} 的转腕放置做不到，机械臂一步没动，积木还在手里：{miss.get('reason')}。"
                                  f"处理：down（B 确认后卸力，积木会掉下），B 把积木放回取料区，再 pick {tid}。{hint}",
                    code="YAW_UNREACHABLE", yaw=y, next=["down", "status"])


# ---------------- auto ----------------

def _grant_text(ctx: FastCtx, need_up: bool) -> str:
    b = ctx.build
    pend = [i for i in b.order if b.targets[i]["status"] in ("pending", "holding", "placed")]
    k = int(ctx.fcfg["fast.hover_confirm_first"])
    return (f"自动搭建 {b.d['build_id']}：还剩 {len(pend)} 块（{'、'.join(pend[:10])}{'…' if len(pend) > 10 else ''}）。\n"
            + ("会先 up（拉起控制栈、相机和运动服务，机械臂上电）。\n" if need_up else "")
            + "放行后机械臂会连续自动抓放，框和像素点由视觉自动给，不再逐个弹窗。\n"
            + (f"前 {k} 块放之前会悬停，等你确认位置；" if k else "")
            + ("要转角度的块放之前会在目标上方原地转腕；" if any(
                yaw_args(ctx, b.targets[i])[0] for i in pend) else "")
            + "每块放好后请复检（PASS/FAIL）。\n出现失败、结果未知或视觉拿不准时会停下。周围清空了吗？")


def cmd_auto(ctx: FastCtx, max_blocks: Optional[int] = None, max_steps: int = 300) -> Dict[str, Any]:
    b = ctx.build
    f = _fast(ctx)
    log: List[Dict[str, Any]] = []
    limit = int(ctx.fcfg["fast.max_blocks_per_call"] if max_blocks is None else max_blocks)
    stop_on_fail = (not ctx.sim) and int(ctx.fcfg["fast.stop_on_fail"]) == 1
    try:
        b.require_not_blocked()
    except RuleError as e:
        return A.refused(ctx, e)
    flow_step = ctx.flow.flow().get("step")
    need_up = flow_step in (None, "down")
    # 先看有没有活可干、全布局能不能做完：都不行就不放行、不起栈
    if not (b.action or b.holding or b.ids_with("placed")):
        rot = [i for i in b.ids_with("pending") if b.targets[i]["rotate"]]
        bad = [i for i in rot if yaw_args(ctx, b.targets[i])[1]]
        if bad:
            why = yaw_args(ctx, b.targets[bad[0]])[1]
            return A.result(ctx, REFUSED, f"布局里 {'、'.join(bad)} 要转腕放置，但转腕放置用不了（{why}），自动搭建做不完"
                                          f"全布局，不开始（也不会起栈）。把 yaw.mode 设为 1 或 2，或者改布局把这几块的角度"
                                          f"改到允许范围内，重新 start。",
                            code="ROTATION_NOT_SUPPORTED", ids=bad, next=["status"])
        if not b.next_pickable(ctx.structure, ctx.cfg["pick.max_attempts"]):
            done = all(t["status"] == "verified" for t in b.targets.values())
            if done:
                return A.result(ctx, DONE, "没有要搭的了（全部复检 PASS 或布局是空的），不起栈。", next=["report", "status"])
            waiting = A.status_view(ctx)["waiting"]
            why = "；".join(f"{w['id']}：{w['why']}" for w in waiting[:4]) or "看 status 里的 stuck"
            return A.result(ctx, FAILED, f"没有能抓的积木，不开始（也不会起栈）：{why}", waiting=waiting, next=["status"])
    g = f.get("grant")
    if g and need_up:
        _revoke(ctx, "官方流程已收工（down 或还没 up），重新起栈要重新放行")
    elif g and g.get("cfg") != ctx.cfg_digest:
        _revoke(ctx, "参数和放行时不一样")
    if not f.get("grant"):
        dec = _ask(ctx, "放行：自动搭建", _grant_text(ctx, need_up), "auto")
        if not dec["granted"]:
            return A.result(ctx, REFUSED, f"B 没有放行自动搭建（{dec['note']}）。什么都没做。")
        f["grant"] = {"at": store.now_text(), "by": dec["by"], "cfg": ctx.cfg_digest, "build": b.d["build_id"]}
        ctx.save()

    def run(name: str, fn, *args, **kw) -> Dict[str, Any]:
        ctx.calls = []
        r = fn(ctx, *args, **kw)
        log.append({"command": name, "status": r["status"], "message": r["message"]})
        return r

    def stop(status: str, msg: str, r: Optional[Dict[str, Any]] = None, keep_grant: bool = False, **kw: Any):
        if not keep_grant:
            _revoke(ctx, msg)
        extra: Dict[str, Any] = {}
        if r is not None:
            for k in ("need", "stage", "code", "yaw"):
                if k in r:
                    extra[k] = r[k]
            if "next" in r:
                extra["next"] = r["next"] + ["auto"] if status == NEED else r["next"]
        extra.update(kw)
        return A.result(ctx, status, msg, log=log, **extra)

    if need_up:
        ctx.calls = []
        out = A.call(ctx, "up")
        log.append({"command": "up", "status": out.status, "message": out.reason})
        if out.status == UNKNOWN:
            return stop(UNKNOWN, f"自动搭建停在 up：{out.reason}", next=["status", "resolve"])
        if not out.ok:
            return stop(FAILED if out.status != REFUSED else REFUSED, f"自动搭建停在 up：{out.reason}")
    finished = 0
    for _ in range(max_steps):
        if b.blocked:
            return stop(UNKNOWN, f"自动搭建停下：{b.blocked['reason']}", next=["status", "resolve"])
        if b.action:
            a = b.action
            if a["kind"] == "pick":
                r = run(f"pick {a['target']}", cmd_pick, a["target"], preapproved=True)
            else:
                r = run(f"place {a['target']}", cmd_place, a["target"], preapproved=True)
        elif b.holding:
            r = run(f"place {b.holding['target']}", cmd_place, b.holding["target"], preapproved=True)
        elif b.ids_with("placed"):
            tid = b.ids_with("placed")[0]
            t0 = time.monotonic()
            r = run(f"verify {tid}", A.cmd_verify, tid)
            _ev(ctx, "verify_done", target=tid, status=r["status"], wait_s=round(time.monotonic() - t0, 2))
            if r["status"] == DONE:
                finished += 1
                if limit and finished >= limit and b.next_pickable(ctx.structure, ctx.cfg["pick.max_attempts"]):
                    return stop(DONE, f"这次搭好了 {finished} 块（上限 {limit}），放行保留；再运行 auto 接着搭。",
                                keep_grant=True, next=["auto", "status"])
        else:
            nxt = b.next_pickable(ctx.structure, ctx.cfg["pick.max_attempts"])
            if not nxt:
                done = all(t["status"] == "verified" for t in b.targets.values())
                if done:
                    msg = "全部搭完，复检都 PASS。"
                else:
                    view = A.status_view(ctx)
                    parts = [f"{x['id']}（{x['status']}）" for x in view["stuck"]] + \
                            [f"{w['id']}：{w['why']}" for w in view["waiting"][:4]]
                    msg = "没有能继续放的积木了：" + ("；".join(parts) if parts else "看 status")
                return stop(DONE if done else FAILED, f"自动搭建结束：{msg}", next=["report", "down"] if done else ["status"])
            r = run(f"pick {nxt[0]}", cmd_pick, nxt[0], preapproved=True)
        st = r["status"]
        if st == UNKNOWN:
            return stop(UNKNOWN, f"自动搭建停下：{r['message']}", r, next=["status", "resolve"])
        if st == NEED:
            return stop(NEED, f"自动搭建停下，等输入：{r['message']} 补完后运行 auto 接着搭（放行保留）。", r,
                        keep_grant=True)
        if st == REFUSED:
            return stop(REFUSED, f"自动搭建停下：{r['message']}", r)
        if st == FAILED and (stop_on_fail or b.blocked):
            return stop(FAILED, f"自动搭建停下（失败就停）：{r['message']}", r)
    return stop(FAILED, f"自动搭建走了 {max_steps} 步还没完，停下。")
