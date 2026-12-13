"""转腕放置（place_with_yaw）：把手里的积木转到布局要的角度再放下。不改官方代码。

为什么要它：官方 `place_on_block` 从抬起、平移到下落全程沿用抓取时的夹爪姿态 R0，放下的角度约等于
这块积木在取料区时的角度。布局要求的角度（`yawDeg`）只能我们自己转。

怎么做（和官方 place_block 只差"转腕"这一步）：
1. 手里积木的角度 = 当前夹爪开口轴（R0 第一列）在水平面上的方向。官方 `make_orientation` 让开口轴严格水平，
   夹紧后积木两个面贴住手指，所以积木朝向和开口轴一致（正方体按 90° 对称）。
2. Δ = 目标角度 − 手里角度，换成 (−45°, 45°] 的等价角；再试 Δ ± 90°（正方体转 90° 看起来一样），
   按转得少的优先，超过 max_rot 的不试。
3. 新姿态 R1 = 绕世界竖直轴转 Δ 后的 R0（开口轴仍水平，两指仍等高），转动中心是指尖点
   （官方放置本来就把指尖 xy 放到目标 xy）。
4. 动作：竖直升到转运高度 → 同高平移到目标上方 → **原地分几小步转腕**（每步重新求逆解、检查关节跳变，
   转动时按官方的方法看腕部三个关节"指令在走、实测不动"判接触）→ 竖直下落（官方 `_jpath_until`，
   碰到就退 8 mm）→ 低力松爪 → 竖直抬高 → 同高后撤 → 回观察位（这三步照抄官方）。
   转腕的高度保证积木底面高出"下方顶面 + 一个边长 + rot_clear"，转的时候不会扫到同一层旁边的积木。
5. **动之前**把整条路（每个点、每个转腕小步、下落终点）的逆解都算一遍：位置误差 ≤ 15 mm（官方门限）、
   姿态误差 ≤ ori_tol（官方 place_on_block 不看姿态误差，转腕必须看，否则可能"位置到了、没转过去"）。
   全部候选都不行就**一步都不动**，以退出码 8 返回（不写官方流程状态，官方仍认手里这块积木）。
6. Δ 很小（≤ skip_deg）就不转，直接调官方 `place_on_block`，和官方 place_block 完全一样。

和官方 place_block 一致的地方（fastbuild/harness 靠这些判断结果）：
- 命令行：`place_block '<xy json>' <下层顶面 z> [--gap g] [--hover h] [--hover-only] [--dry]`，多了 `--yaw` 等；
- 闸门：先 `require("place_block")`，被拒以退出码 7 返回；
- 抓持偏移：用官方 `place_offset`（本轮实测，缺了就判失败）；
- 记录：真放时 `finish("place_block", ok, ...)` 写进 `.grab_state.json`；`--hover-only`、`--dry` 不写；
- 输出：第一行是主结果（ok、reason、steps、base_xy……），之后是 offset 和 next_allowed。

退出码：0 = 跑完（成没成看 ok 和官方记录）；2 = 用法错；7 = 闸门拒绝；8 = 角度做不到，没动、没记录。

在主控上由 fastbuild 通过 `fastbuild/run_yawplace.sh` 调用（和 run_grab_flow.sh 同样的 ROS、工作区、
preflight、绑核环境）。手动演习（只算不动）：

    bash fastbuild/run_yawplace.sh place_block '{"x":0.05,"y":-0.40}' 0.4825 --yaw 30 --dry
"""
from __future__ import annotations

import argparse
import json
import math
import os
import sys
import time
from typing import Any, Dict, List, Optional, Sequence, Tuple

EXIT_USAGE = 2
EXIT_REFUSED = 7
EXIT_NO_MOTION = 8

IK_TOL_M = 0.015           # 官方 place_on_block 的逆解位置门限
REACH_TOL_M = 0.020        # 官方：下落到位差超过 20 mm 判失败
MAX_JUMP_RAD = 0.6         # 转腕一小步里任何关节跳变超过它 = 逆解换了分支，不用
Z_SPAN_M = 0.06            # 转腕高度往上最多再找 6 cm
Z_STEP_M = 0.01

DEFAULTS = {"max_rot_deg": 100.0, "step_deg": 10.0, "skip_deg": 2.0, "rot_clear_m": 0.010,
            "ori_tol_deg": 3.0, "yaw_tol_deg": 4.0, "edge_m": 0.040}


# ---------------- 纯计算（不依赖官方库，测试直接用）----------------

def equiv90(deg: float) -> float:
    """正方体按 90° 对称：换成 (-45°, 45°] 里的等价角。"""
    r = math.fmod(float(deg), 90.0)
    if r <= -45.0:
        r += 90.0
    elif r > 45.0:
        r -= 90.0
    return 0.0 if abs(r) < 1e-9 else r


def candidates(delta0: float, max_rot_deg: float) -> List[float]:
    """Δ 和它的 90° 等价角，按 |Δ| 从小到大；超过 max_rot 的不要。"""
    out: List[float] = []
    for k in (0, -1, 1, -2, 2):
        c = round(delta0 + 90.0 * k, 6)
        if abs(c) <= max_rot_deg + 1e-9 and all(abs(c - o) > 1e-6 for o in out):
            out.append(c)
    return sorted(out, key=lambda c: (abs(c), c))


def rot_z(deg: float):
    import numpy as np
    a = math.radians(deg)
    c, s = math.cos(a), math.sin(a)
    return np.array([[c, -s, 0.0], [s, c, 0.0], [0.0, 0.0, 1.0]])


def held_yaw_deg(R) -> Optional[float]:
    """夹爪开口轴（R 第一列）在水平面上的方向（度，世界 +x 逆时针）。开口轴不够水平返回 None。"""
    x0, x1 = float(R[0][0]), float(R[1][0])
    h = math.hypot(x0, x1)
    if h < 0.7:
        return None
    return math.degrees(math.atan2(x1, x0))


def _rnd(v: Sequence[float], n: int = 4) -> List[float]:
    return [round(float(x), n) for x in v]


def plan_yaw(kin, q0, p0, R0, base_xy: Sequence[float], z_base: float, offset_m: float, gap_m: float,
             hover_m: float, target_yaw_deg: float, opt: Dict[str, float]) -> Dict[str, Any]:
    """只用运动学算整条路，不发任何指令。返回 ok、rotate_deg、z_rot、各点关节角、tries。

    rotate_deg == 0 且 delegate=True 表示不用转，交给官方 place_on_block。"""
    import numpy as np
    held = held_yaw_deg(R0)
    rep: Dict[str, Any] = {"target_yaw_deg": round(float(target_yaw_deg), 2), "tries": []}
    if held is None:
        rep.update(ok=False, reason="夹爪开口轴不水平（不是官方的抓取姿态），算不出手里积木的角度")
        return rep
    delta0 = equiv90(float(target_yaw_deg) - held)
    rep.update(held_yaw_deg=round(held, 2), delta0_deg=round(delta0, 2))
    if abs(delta0) <= opt["skip_deg"]:
        rep.update(ok=True, rotate_deg=0.0, delegate=True)
        return rep
    bx, by, zt = float(base_xy[0]), float(base_xy[1]), float(z_base)
    off = float(offset_m)
    z_rel = zt + off + float(gap_m)
    z_lo = zt + off + max(float(hover_m), opt["edge_m"] + opt["rot_clear_m"])
    zs = [round(z_lo + Z_STEP_M * i, 4) for i in range(int(round(Z_SPAN_M / Z_STEP_M)) + 1)]
    ori_tol = math.radians(opt["ori_tol_deg"])
    q0 = np.asarray(q0, float)
    cands = candidates(delta0, opt["max_rot_deg"])
    rep["candidates_deg"] = [round(c, 2) for c in cands]
    if not cands:
        rep.update(ok=False, reason=f"要转 {delta0:.1f}°，超过 max_rot {opt['max_rot_deg']:g}°")
        return rep
    for cand in cands:
        R1 = rot_z(cand) @ np.asarray(R0, float)
        n = max(1, int(math.ceil(abs(cand) / max(opt["step_deg"], 0.5))))
        for z in zs:
            tr: Dict[str, Any] = {"rotate_deg": round(cand, 2), "z": z}
            rep["tries"].append(tr)
            q_set, e, _ = kin.ik(np.array([p0[0], p0[1], z], float), R0, q0, iters=400)
            if e > IK_TOL_M:
                tr["fail"] = f"set_transit_z ik {e * 1000:.0f} mm"
                continue
            q_ab, e, _ = kin.ik(np.array([bx, by, z], float), R0, q_set, iters=400)
            if e > IK_TOL_M:
                tr["fail"] = f"move_above ik {e * 1000:.0f} mm"
                continue
            chain, qk, bad = [], q_ab, None
            for k in range(1, n + 1):
                Rk = rot_z(cand * k / n) @ np.asarray(R0, float)
                qn, e, er = kin.ik(np.array([bx, by, z], float), Rk, qk, iters=400)
                jump = float(np.max(np.abs(np.asarray(qn, float) - np.asarray(qk, float))))
                if e > IK_TOL_M or er > ori_tol:
                    bad = f"转到 {cand * k / n:.0f}° ik {e * 1000:.0f} mm / {math.degrees(er):.1f}°"
                    break
                if jump > MAX_JUMP_RAD:
                    bad = f"转到 {cand * k / n:.0f}° 关节跳变 {jump:.2f} rad（逆解换了分支）"
                    break
                chain.append(np.asarray(qn, float))
                qk = qn
            if bad:
                tr["fail"] = bad
                continue
            q_low, e, er = kin.ik(np.array([bx, by, z_rel], float), R1, qk, iters=400)
            if e > IK_TOL_M or er > ori_tol:
                tr["fail"] = f"lower ik {e * 1000:.0f} mm / {math.degrees(er):.1f}°"
                continue
            tr["ok"] = True
            rep.update(ok=True, rotate_deg=round(cand, 2), z_rot=z, z_rel=round(z_rel, 4), n_steps=n,
                       q_set=q_set, q_above=q_ab, q_rot=chain, q_low=q_low, R1=R1,
                       expect_yaw_deg=round(held + cand, 2))
            return rep
    rep.update(ok=False, reason=(f"要转 {delta0:.1f}°（候选 {', '.join(f'{c:g}°' for c in rep['candidates_deg'])}），"
                                 f"在转腕高度 {zs[0]:.3f}–{zs[-1]:.3f} m 都没有可用的逆解"))
    return rep


def suggest_supply_turn(delta0: Optional[float]) -> Optional[float]:
    """转不过去时，建议 B 在取料区先把这块转多少度（世界 +x 转向 +y 为正），再重新抓。"""
    return None if delta0 is None else round(float(delta0), 1)


# ---------------- 动作（要官方 pipeline）----------------

def _wrist_contact(P, arm: str, q_prev_cmd, q_cmd, q_prev_meas) -> Tuple[bool, Any]:
    """官方 _jpath_until 的判据：腕部三个关节指令在走、实测几乎没动 = 顶住了。"""
    import numpy as np
    qm = np.asarray(P.state()[arm], float)
    dcmd = np.asarray(q_cmd, float) - np.asarray(q_prev_cmd, float)
    dm = qm - np.asarray(q_prev_meas, float)
    want = float(np.max(np.abs(dcmd[-3:])))
    moved = float(np.max(np.abs(dm[-3:])))
    return bool(want > 0.008 and moved < 0.2 * want), qm


def _release_and_clear(P, kin, arm: str, rep: Dict[str, Any]) -> Dict[str, Any]:
    """松爪 → 竖直抬高 → 同高后撤 → 回观察位。照抄官方 place_on_block 的收尾。"""
    import numpy as np
    rep["release"] = P.open_gripper(0.95, arm=arm)
    time.sleep(0.8)
    rep["held_after_mm"] = round(float(P.state().get(P.ARM_GRIP_KEY[arm]) or 0.0), 2)
    q4 = np.asarray(P.state()[arm], float)
    p4, R4 = kin.fk(q4)
    z_try = max(P.SAFE_TRAVEL_Z, float(p4[2]))
    z_lo = max(float(p4[2]) + 0.03, 0.55)
    q5, z_lift, lift_tries = None, float(p4[2]), []
    while z_try >= z_lo - 1e-6:
        q_try, e_try, _ = kin.ik([float(p4[0]), float(p4[1]), z_try], R4, q4, iters=300)
        lift_tries.append({"z": round(float(z_try), 3), "ik_err": round(float(e_try), 4)})
        if e_try <= 0.02:
            q5, z_lift = q_try, float(z_try)
            break
        z_try -= 0.02
    rep["lift_tries"] = lift_tries
    if q5 is not None:
        P.call({"cmd": "jpath", "arm": arm, "q": np.asarray(q5, float).tolist(), "dur": 4.0,
                "label": "place_block_lift"})
        time.sleep(0.4)
    p5 = kin.fk(np.asarray(P.state()[arm], float))[0]
    rep["lifted_tip"] = _rnd(p5)
    ok_lift = bool(q5 is not None and float(p5[2]) >= z_lift - 0.01)
    rep["lift_z"] = round(z_lift, 3)
    if ok_lift:
        ok_clear, clear = P._clear_back(kin, arm, dy=P.DEFAULT_CLEAR_DY, label="place_block_clear")
    else:
        ok_clear, clear = False, {"skipped": "竖直抬高未完成"}
    rep["clear"] = clear
    rep["ok"] = bool((rep["held_after_mm"] > 60.0 or rep["held_after_mm"] < 15.0) and ok_lift and ok_clear)
    if not (ok_lift and ok_clear):
        rep["reason"] = (f"投放已松爪，但收手没走完（lift={ok_lift} clear={ok_clear}）："
                         "停在当前高度，不 goto demo / 不水平移动")
        return rep
    try:
        rep["demo"] = P.home(hang=False, arms=(arm,)).get("goto_demo", {}).get(arm)
    except Exception as exc:  # noqa: BLE001
        rep["demo_error"] = f"{type(exc).__name__}: {exc}"
    rep["demo_tip"] = _rnd(kin.fk(np.asarray(P.state()[arm], float))[0])
    return rep


def place_with_yaw(P, base_xy: Sequence[float], z_base: float, offset_m: float, target_yaw_deg: float,
                   arm: str = "left", gap_m: float = 0.004, hover_m: float = 0.05, dry_run: bool = False,
                   hover_only: bool = False, opt: Optional[Dict[str, float]] = None) -> Dict[str, Any]:
    """P = 官方 lite_grasp_agent.pipeline（测试里换成假的）。返回和官方 place_on_block 同样的报告，多一个 yaw。

    报告里 no_motion=True 表示一步都没动（算出来做不到、手里没东西），调用方不写官方流程状态。"""
    import numpy as np
    o = dict(DEFAULTS)
    o.update(opt or {})
    P.ensure_running()
    arm = "left" if arm == "left" else "right"
    kin = P.Kin(arm=arm)
    q0 = np.asarray(P.state()[arm], float)
    p0, R0 = kin.fk(q0)
    held0 = float(P.state().get(P.ARM_GRIP_KEY[arm]) or 0.0)
    bx, by = float(base_xy[0]), float(base_xy[1])
    rep: Dict[str, Any] = {"arm": arm, "held_before_mm": round(held0, 2), "base_xy": [round(bx, 4), round(by, 4)],
                           "z_base": round(float(z_base), 4), "offset_m": round(float(offset_m), 4),
                           "gap_mm": round(gap_m * 1000, 1), "tip_start": _rnd(p0), "steps": []}
    if not (15.0 < held0 < 82.0):
        rep.update(ok=False, no_motion=True, reason=f"手里没东西（开度 {held0:.1f} mm）")
        return rep
    pl = plan_yaw(kin, q0, p0, R0, (bx, by), z_base, offset_m, gap_m, hover_m, target_yaw_deg, o)
    yaw = {k: pl.get(k) for k in ("target_yaw_deg", "held_yaw_deg", "delta0_deg", "rotate_deg", "z_rot",
                                  "expect_yaw_deg", "candidates_deg", "reason") if pl.get(k) is not None}
    yaw["tries"] = pl.get("tries", [])[-12:]
    yaw["suggest_supply_turn_deg"] = None if pl.get("ok") else suggest_supply_turn(pl.get("delta0_deg"))
    rep["yaw"] = yaw
    if not pl.get("ok"):
        rep.update(ok=False, no_motion=True, yaw_unreachable=True, reason=f"转腕放置做不到：{pl.get('reason')}")
        return rep
    if pl.get("delegate"):
        # 不用转：和官方 place_block 一模一样
        r = P.place_on_block([bx, by], z_base, offset_m, arm=arm, gap_m=gap_m, hover_m=hover_m,
                             dry_run=dry_run, hover_only=hover_only)
        r = dict(r)
        r["yaw"] = {**yaw, "delegated": True}
        return r
    if dry_run:
        rep["dry"] = True
        rep["ok"] = True
        rep["steps"] = [{"label": "set_transit_z", "q": _rnd(pl["q_set"]), "dry": True},
                        {"label": "move_above", "q": _rnd(pl["q_above"]), "dry": True},
                        {"label": "rotate", "deg": pl["rotate_deg"], "n": pl["n_steps"], "dry": True},
                        {"label": "lower", "q": _rnd(pl["q_low"]), "dry": True}]
        return rep
    R1 = pl["R1"]
    z = float(pl["z_rot"])
    # ① 竖直升到转腕高度 ② 同高平移到目标上方（姿态不变）
    for name, p, q, chunks in (("set_transit_z", [p0[0], p0[1], z], pl["q_set"], 4),
                               ("move_above", [bx, by, z], pl["q_above"], 8)):
        p = np.asarray(p, float)
        _q, tip, d, ad = P._jpath_until(kin, R0, arm, q, p, chunks=chunks, rounds=2)
        contact = bool(P._LAST_DESCEND.get("contact"))
        rep["steps"].append({"label": name, "target": _rnd(p), "tip": _rnd(tip), "err_mm": round(float(d) * 1000, 1),
                             "adapted_mm": round(float(ad) * 1000, 1), "contact": contact})
        if contact:
            rep.update(ok=False, reason=f"{name} 途中碰到东西（还没转腕、没松爪，积木还在手里）")
            return rep
        if d > REACH_TOL_M:
            rep.update(ok=False, reason=f"{name} 到位差 {d * 1000:.0f} mm（还没转腕、没松爪）")
            return rep
    # ③ 原地分小步转腕
    q_prev_cmd = np.asarray(pl["q_above"], float)
    q_prev_meas = np.asarray(P.state()[arm], float)
    votes: List[bool] = []
    rot = {"label": "rotate", "deg": pl["rotate_deg"], "n": pl["n_steps"], "contact": False}
    rep["steps"].append(rot)
    for k, qk in enumerate(pl["q_rot"]):
        span = float(np.max(np.abs(qk - q_prev_cmd)))
        dur = float(np.clip(span / 0.30 + 0.5, 0.8, 4.0))
        P.call({"cmd": "jpath", "arm": arm, "q": [float(v) for v in qk], "dur": dur, "label": f"yaw_rot{k}"})
        vote, q_prev_meas = _wrist_contact(P, arm, q_prev_cmd, qk, q_prev_meas)
        votes.append(vote)
        q_prev_cmd = qk
        if len(votes) >= 2 and all(votes[-2:]):
            rot["contact"] = True
            rot["done_steps"] = k + 1
            rep.update(ok=False, reason="转腕时腕部关节顶住了（积木可能碰到旁边的东西），停下，没松爪")
            return rep
        time.sleep(0.01)
    time.sleep(0.3)
    q_meas = np.asarray(P.state()[arm], float)
    p_meas, R_meas = kin.fk(q_meas)
    got = held_yaw_deg(R_meas)
    if got is None:
        rep.update(ok=False, reason="转腕后开口轴不水平了，停下，没松爪")
        return rep
    resid = equiv90(float(target_yaw_deg) - got)
    drift = float(np.linalg.norm(np.asarray(p_meas, float) - np.array([bx, by, z])))
    if abs(resid) > o["yaw_tol_deg"]:
        # 阻抗跟踪有残差时再发一次终点，等久一点
        P.call({"cmd": "jpath", "arm": arm, "q": [float(v) for v in pl["q_rot"][-1]], "dur": 2.0,
                "label": "yaw_rot_settle"})
        time.sleep(0.4)
        q_meas = np.asarray(P.state()[arm], float)
        p_meas, R_meas = kin.fk(q_meas)
        got = held_yaw_deg(R_meas)
        resid = 999.0 if got is None else equiv90(float(target_yaw_deg) - got)
        drift = float(np.linalg.norm(np.asarray(p_meas, float) - np.array([bx, by, z])))
    rot.update(got_yaw_deg=None if got is None else round(got, 2), resid_deg=round(resid, 2),
               tip=_rnd(p_meas), drift_mm=round(drift * 1000, 1))
    rep["yaw"].update(got_yaw_deg=rot["got_yaw_deg"], resid_deg=rot["resid_deg"])
    if abs(resid) > o["yaw_tol_deg"]:
        rep.update(ok=False, reason=f"转腕没转到位：还差 {resid:.1f}°（允许 {o['yaw_tol_deg']:g}°），停下，没松爪")
        return rep
    if drift > REACH_TOL_M:
        rep.update(ok=False, reason=f"转腕后指尖偏了 {drift * 1000:.0f} mm，停下，没松爪")
        return rep
    # ④ 竖直下落（官方的分段直线和接触判据，碰到就退 8 mm）
    p_low = np.array([bx, by, float(pl["z_rel"])])
    _q, tip, d, ad = P._jpath_until(kin, R1, arm, pl["q_low"], p_low, chunks=8, rounds=2)
    contact = bool(P._LAST_DESCEND.get("contact"))
    low = {"label": "lower", "target": _rnd(p_low), "tip": _rnd(tip), "err_mm": round(float(d) * 1000, 1),
           "adapted_mm": round(float(ad) * 1000, 1), "contact": contact}
    rep["steps"].append(low)
    if contact:
        q2 = np.asarray(P.state()[arm], float)
        p2, R2 = kin.fk(q2)
        up = np.array([p2[0], p2[1], p2[2] + 0.008])
        q3, ep3, _ = kin.ik(up, R2, q2, iters=300)
        if ep3 <= 0.02:
            P._jpath_until(kin, R2, arm, q3, up, chunks=3, rounds=1)
        low["backoff_mm"] = 8.0
    elif d > REACH_TOL_M:
        rep.update(ok=False, reason=f"下落到位差 {d * 1000:.0f} mm")
        return rep
    if hover_only:
        rep["hover_only"] = True
        rep["ok"] = True
        return rep
    return _release_and_clear(P, kin, arm, rep)


# ---------------- 命令行（复用官方 grab_flow 的状态、闸门、offset）----------------

def _import_grab_flow():
    pkg = os.environ.get("LITE_GRASP_PKG") or os.environ.get("HARNESS_LITE_GRASP")
    if not pkg:
        raise RuntimeError("没有设 LITE_GRASP_PKG（官方 lite-grasp 目录）；请用 fastbuild/run_yawplace.sh 调用")
    sys.path.insert(0, os.path.join(pkg, "scripts"))
    import grab_flow  # type: ignore  # noqa: E402  官方脚本，只当库用（main() 在 __name__ 判断里）
    return grab_flow


def _parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="python3 -m fastbuild.yawplace")
    ap.add_argument("phase", choices=["place_block"])
    ap.add_argument("xy")
    ap.add_argument("z_base", type=float)
    ap.add_argument("--yaw", type=float, required=True, help="目标角度：世界坐标绕竖直轴，度，从 +x 转向 +y 为正")
    ap.add_argument("--gap", type=float, default=0.004)
    ap.add_argument("--hover", type=float, default=0.05)
    ap.add_argument("--hover-only", action="store_true")
    ap.add_argument("--dry", action="store_true")
    ap.add_argument("--edge", type=float, default=DEFAULTS["edge_m"], help="积木边长（米）")
    ap.add_argument("--max-rot", type=float, default=DEFAULTS["max_rot_deg"])
    ap.add_argument("--step", type=float, default=DEFAULTS["step_deg"])
    ap.add_argument("--skip", type=float, default=DEFAULTS["skip_deg"])
    ap.add_argument("--rot-clear", type=float, default=DEFAULTS["rot_clear_m"])
    ap.add_argument("--ori-tol", type=float, default=DEFAULTS["ori_tol_deg"])
    ap.add_argument("--yaw-tol", type=float, default=DEFAULTS["yaw_tol_deg"])
    return ap


def main(argv: Optional[Sequence[str]] = None, gf: Any = None) -> int:
    try:
        a = _parser().parse_args(argv)
        xy = json.loads(a.xy)
        base = [float(xy["x"]), float(xy["y"])]
        vals = [a.z_base, a.yaw, a.gap, a.hover, a.edge, a.max_rot, a.step, a.skip, a.rot_clear, a.ori_tol, a.yaw_tol]
        if not all(math.isfinite(v) for v in base + vals):
            raise ValueError("参数里有 nan/inf")
    except SystemExit:
        return EXIT_USAGE
    except (ValueError, KeyError, TypeError) as exc:
        print(json.dumps({"error": f"用法: place_block '{{\"x\":..,\"y\":..}}' <下层顶面z> --yaw <度> ...：{exc}"},
                         ensure_ascii=False), flush=True)
        return EXIT_USAGE
    if gf is None:
        gf = _import_grab_flow()
    st = gf.load()
    try:
        gf.G.require("place_block", st)
    except gf.flow_gate.GateRefused as exc:
        gf.j(exc.as_dict())
        return EXIT_REFUSED
    g: Dict[str, Any] = {}
    try:
        with open(gf.ws_file("last_grasp.json")) as fh:
            g = json.load(fh)
    except Exception:  # noqa: BLE001
        pass
    pe = gf.place_offset.place_offset(st, g)
    if not pe["ok"]:
        if not a.dry:
            gf.finish("place_block", False, st, reason="缺少实测 offset", by="fastbuild.yawplace")
        gf.j({"ok": False, "reason": pe.get("reason") or "缺少实测 offset", "offset_source": pe.get("source"),
              "tip_z": pe.get("tip_z"), "z_top": pe.get("z_top"), "height_m": pe.get("height_m"),
              "next_allowed": gf.next_allowed(st)})
        return 0
    offset = float(pe["offset_m"])
    opt = {"edge_m": a.edge, "max_rot_deg": a.max_rot, "step_deg": a.step, "skip_deg": a.skip,
           "rot_clear_m": a.rot_clear, "ori_tol_deg": a.ori_tol, "yaw_tol_deg": a.yaw_tol}
    r = place_with_yaw(gf.P, base, a.z_base, offset, a.yaw, arm=st.get("arm") or "left", gap_m=a.gap,
                       hover_m=a.hover, dry_run=a.dry, hover_only=a.hover_only, opt=opt)
    ok = bool(r.get("ok"))
    yaw = dict(r.get("yaw") or {})
    yaw_brief = {k: yaw.get(k) for k in ("target_yaw_deg", "held_yaw_deg", "delta0_deg", "rotate_deg", "z_rot",
                                         "got_yaw_deg", "resid_deg", "delegated", "suggest_supply_turn_deg",
                                         "reason") if yaw.get(k) is not None}
    if r.get("no_motion") and not a.dry:
        # 一步都没动：不写官方流程状态（官方仍认手里这块），退出码 8 告诉调用方
        gf.j({k: r.get(k) for k in ("ok", "reason", "no_motion", "yaw_unreachable", "held_before_mm", "offset_m",
                                    "base_xy", "z_base")} | {"yaw": yaw_brief})
        gf.j({"yaw_detail": yaw}, 3000)
        gf.j({"next_allowed": gf.next_allowed(st)})
        return EXIT_NO_MOTION
    if not (a.dry or a.hover_only):
        gf.finish("place_block", ok, st, reason=r.get("reason"), held_before_mm=r.get("held_before_mm"),
                  held_after_mm=r.get("held_after_mm"), offset_m=r.get("offset_m"), base_xy=xy, z_base=a.z_base,
                  hover_m=a.hover, gap_m=a.gap, lifted_tip=r.get("lifted_tip"), offset_source=pe.get("source"),
                  yaw=yaw_brief, by="fastbuild.yawplace")
    main_line = {k: r.get(k) for k in ("ok", "reason", "held_before_mm", "held_after_mm", "offset_m", "gap_mm",
                                       "base_xy", "z_base", "steps", "lifted_tip", "release", "clear", "demo",
                                       "demo_error", "demo_tip", "hover_only", "dry")}
    main_line["yaw"] = yaw_brief
    gf.j(main_line, 4000)
    gf.j({"offset_source": pe.get("source"), "offset_m": round(offset, 4), "height_m": pe.get("height_m"),
          "tip_z": pe.get("tip_z"), "z_top": pe.get("z_top")}, 2500)
    gf.j({"yaw_detail": yaw}, 3000)
    gf.j({"next_allowed": gf.next_allowed(st)})
    return 0


if __name__ == "__main__":
    sys.exit(main())
