"""放置可达表：抓起来之前就知道"这块会用哪条臂、哪种抓法，能不能放到目标格子"。

为什么要有：
- 官方 `plan` 只按**抓取点**选臂（`pick_arm_for_demo` 只算 pre 位 IK）；tri 之后
  `choose_arm_strategy` 再按抓取点重选臂和顶抓/侧抓。放置点完全不参与。
- `place_block` 沿用抓取时的臂和姿态，中途不能换。抓起来才发现放不到，只能 retreat；
  而官方 retreat 之后不再认手里的积木，最后只能 down，让积木掉下去。

怎么算：
- 抓取段直接调用官方函数（`pick_arm_for_demo`、`choose_arm_strategy`、`plan`、
  `_side_grasp_solutions`、`grasp_bite`），得到官方会选的臂、抓法、姿态和抓起后的关节角。
- 放置段逐条照搬 `pipeline.place_on_block` 的判据（转运高度从 +hover 往下每 1 cm 找、
  set_transit_z / move_above / lower 三段 IK ≤ 15 mm、松爪后竖直抬高 ≤ 20 mm、
  同高后撤 +y 或朝观察位 ≤ 20 mm），但不调用它本身：它会先读关节、发指令。
- 官方模块导入后，立刻把唯一的发指令通道 `call` 和读关节的 `state` 换成直接报错，
  所以本模块**不会发任何指令**，在没有机器人的电脑上也能算。

只算运动学：不含碰撞（手指碰到相邻积木、臂碰到已搭好的结构）、不含动力学；
官方执行时还有阻抗稳态误差、接触停手、关节路径的中间点，这些都不在表里。
表里"够得到"是必要条件，不是充分条件。
"""
from __future__ import annotations

import math
import os
import sys
import time
import types
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

FORMAT = "team-reach-table/1"

# ---- 照搬官方 pipeline.place_on_block / _clear_back / grasp 的常数（见各处注释的出处）----
PLACE_IK_TOL_M = 0.015        # place_on_block：move_above 搜索和三段 IK 的位置残差上限
LIFT_IK_TOL_M = 0.02          # place_on_block：松爪后竖直抬高的 IK 残差上限
CLEAR_IK_TOL_M = 0.02         # _clear_back：同高后撤的 IK 残差上限
HOVER_DEFAULT_M = 0.05        # grab_flow.py place_block：--hover 默认 0.05
GAP_DEFAULT_M = 0.004         # grab_flow.py place_block：--gap 默认 0.004
TRANSIT_MIN_ABOVE_M = 0.01    # place_on_block：转运高度下限 = 下方顶面 + offset + 1 cm
TRANSIT_STEP_M = 0.01         # place_on_block：转运高度每次降 1 cm
LIFT_STEP_M = 0.02            # place_on_block：抬高每次降 2 cm
LIFT_FLOOR_M = 0.55           # place_on_block：z_lo = max(当前 + 3 cm, 0.55)
GRASP_LIFT_M = 0.09           # grasp 抬升验证 lift_steps=(0.04, 0.09)，停在 +90 mm
IK_ITERS_PLACE = 400          # place_on_block：kin.ik(..., iters=400)
IK_ITERS_LIFT = 300
IK_ITERS_CLEAR = 250

STEP_CODES = {"move_above": "M", "set_transit_z": "T", "lower": "L", "lift": "U", "clear": "C"}
STEP_TEXT = {"move_above": "目标上方找不到转运高度", "set_transit_z": "抓取点上方升到转运高度",
             "lower": "下落到放置高度", "lift": "松爪后竖直抬高", "clear": "抬高后同高后撤"}


class ReachError(Exception):
    """输入或环境有问题（找不到官方代码、缺 pinocchio 等）。"""


class OfflineOnly(RuntimeError):
    """可达表是离线计算：任何读关节、发指令的调用都会抛这个异常。"""


# ---------------------------------------------------------------- 官方运动学

def _refuse(*_a: Any, **_k: Any) -> Any:
    raise OfflineOnly("可达表是离线计算：不允许读关节或发运动指令")


def block_commands(module: Any) -> List[str]:
    """把官方 pipeline 里读关节、发指令的入口换成直接报错。返回换掉了哪些。

    pipeline 里所有动作（goto、jpath、pose、夹爪、state）都经过模块级函数 `call`；
    `state` 也是经过它，这里一起换掉，保证离线计算拿不到真机状态、也发不出指令。
    """
    done = []
    for name in ("call", "state", "start", "ensure_running"):
        if hasattr(module, name):
            setattr(module, name, _refuse)
            done.append(name)
    return done


def _ensure_cv2() -> bool:
    """官方 perception 在模块顶部 import cv2，但运动学用不到它。没装就放一个空模块占位。"""
    try:
        import cv2  # noqa: F401
        return False
    except ImportError:
        sys.modules["cv2"] = types.ModuleType("cv2")
        return True


class OfficialKinematics:
    """包一层官方 lite_grasp_agent，只用运动学和规划函数。"""

    def __init__(self, skill: Path, urdf: Optional[Path] = None) -> None:
        skill = Path(skill)
        if not (skill / "lite_grasp_agent" / "pipeline.py").is_file():
            raise ReachError(f"{skill} 下没有官方 lite_grasp_agent/pipeline.py（用 --skill 指定 lite-grasp 目录）")
        if urdf is not None:
            os.environ["LITE_URDF"] = str(urdf)
        try:
            import numpy as np
            import pinocchio  # noqa: F401
        except ImportError as exc:
            raise ReachError(f"缺 {exc.name}：可达表要用官方 Kin（pinocchio）。在主控上先 source 官方 tools/env.sh，"
                             "或在别的 Linux 上装 pinocchio（pip 包名 pin）") from exc
        self.np = np
        self.stubbed_cv2 = _ensure_cv2()
        if str(skill) not in sys.path:
            sys.path.insert(0, str(skill))
        try:
            import lite_grasp_agent.pipeline as P
        except Exception as exc:  # noqa: BLE001
            raise ReachError(f"导入官方 lite_grasp_agent.pipeline 失败：{type(exc).__name__}: {exc}") from exc
        self.blocked = block_commands(P)
        self.P = P
        self.skill = skill
        self.urdf = str(getattr(sys.modules.get("lite_grasp_agent.perception"), "URDF", "") or "")
        self._kin: Dict[str, Any] = {}
        self.avoid, self.avoid_note = self._park_points()
        self.safe_travel_z = float(P.SAFE_TRAVEL_Z)
        self.clear_dy = float(P.DEFAULT_CLEAR_DY)

    # -- 基本运动学 --
    def kin(self, arm: str) -> Any:
        if arm not in self._kin:
            self._kin[arm] = self.P.Kin(arm=arm)
        return self._kin[arm]

    def ik(self, arm: str, p: Sequence[float], R: Any, seed: Any, iters: int) -> Tuple[Any, float, float]:
        q, ep, er = self.kin(arm).ik(self.np.asarray(p, float), R, self.np.asarray(seed, float), iters=iters)
        return q, float(ep), float(er)

    def tip(self, arm: str, q: Any) -> List[float]:
        return [float(v) for v in self.kin(arm).fk(self.np.asarray(q, float))[0]]

    def saturated(self, arm: str, q: Any) -> List[str]:
        return list(self.P._sat_joints(self.kin(arm), q))

    def demo_q(self, arm: str) -> Any:
        return self.np.asarray(self.P.ARM_DEMO[arm], float)

    def legacy_demo_q(self, arm: str) -> Optional[Any]:
        leg = getattr(self.P, "LEGACY_DEMO", None)
        return None if not leg else self.np.asarray(leg[arm], float)

    def vertical_R(self) -> Any:
        """竖直顶抓、开口轴沿世界 x 的姿态（官方 make_orientation 的 tilt=0）。"""
        R, _quat, _info = self.P.make_orientation([1.0, 0.0], 0, -1)
        return R

    # -- 官方的规划函数 --
    def grasp_bite(self, target: Dict[str, Any]) -> float:
        return float(self.P.grasp_bite(target))

    def pick_arm_for_demo(self, target: Dict[str, Any]) -> Dict[str, Any]:
        return self.P.pick_arm_for_demo(target) or {}

    def choose_arm_strategy(self, target: Dict[str, Any]) -> Dict[str, Any]:
        return self.P.choose_arm_strategy(target, avoid=self.avoid) or {}

    def side_solutions(self, target: Dict[str, Any], arm: str) -> List[Dict[str, Any]]:
        return list(self.P._side_grasp_solutions(target, arm) or [])

    def top_plan(self, target: Dict[str, Any], arm: str) -> Dict[str, Any]:
        """和 choose_arm_strategy 里顶抓那段一样：目标开口轴、它的垂直轴、世界 x 轴，依次试。"""
        oas: List[List[float]] = []
        oa0 = target.get("opening_axis_xy")
        if oa0:
            oas += [[float(oa0[0]), float(oa0[1])], [-float(oa0[1]), float(oa0[0])]]
        oas.append([1.0, 0.0])
        best: Optional[Dict[str, Any]] = None
        for oa in oas:
            t = dict(target)
            t["opening_axis_xy"] = oa
            p = self.P.plan(t, arm=arm)
            if best is None or (p.get("ok") and not best.get("ok")):
                best = p
            if p.get("ok"):
                break
        out = dict(best or {})
        if out.get("pre_R") is not None:
            out["pre_R"] = self.np.asarray(out["pre_R"], float)
        return out

    def _park_points(self) -> Tuple[Optional[Dict[str, Any]], str]:
        """照搬 grab_flow.py 的 _park_points：另一条臂退到 hang 后的占位点，choose_arm_strategy 做净空用。"""
        try:
            from lite_grasp_agent import stack as STK
        except Exception as exc:  # noqa: BLE001
            return None, f"没算双臂净空（导入官方 stack 失败：{type(exc).__name__}）"
        np = self.np
        out: Dict[str, Any] = {}
        for a in ("left", "right"):
            try:
                k = self.kin(a)
                q = np.asarray(STK.HANG[a], float)
                p_tip = np.asarray(k.fk(q)[0], float)
                p_cam = np.asarray(k.fk(q, f"{a}_wrist_camera_link")[0], float)
                v = p_cam - p_tip
                n = float(np.linalg.norm(v)) or 1.0
                p_mid = p_tip + v / n * min(0.08, n)
                out[a] = [p_tip.tolist(), p_mid.tolist(), p_cam.tolist()]
            except Exception:  # noqa: BLE001
                out[a] = []
        return out, "双臂净空按官方 hang 位算"


# ---------------------------------------------------------------- 抓取段

def block_target(x: float, y: float, surface_z: float, edge_m: float,
                 axis: Sequence[float] = (1.0, 0.0)) -> Dict[str, Any]:
    """在 (x, y) 处、放在 surface_z 平面上的一块正方体积木，按官方 detect 输出的字段写。"""
    h = float(edge_m)
    return {"center_world": [float(x), float(y), float(surface_z) + h / 2.0],
            "z_top": float(surface_z) + h, "height_m": h,
            "extent_short_m": h, "extent_long_m": h,
            "opening_axis_xy": [float(axis[0]), float(axis[1])],
            "long_axis_xy": [float(axis[0]), float(axis[1])]}


def _brief_options(choice: Dict[str, Any]) -> List[Dict[str, Any]]:
    out = []
    for o in (choice.get("options") or [])[:4]:
        out.append({k: o.get(k) for k in ("arm", "strategy", "ok", "score", "tilt_deg", "why")})
    return out


def grasp_pose(kin: Any, x: float, y: float, surface_z: float, edge_m: float,
               axis: Sequence[float] = (1.0, 0.0)) -> Dict[str, Any]:
    """官方会怎么抓 (x, y) 处的积木：选哪条臂、顶抓还是侧抓、抓起后停在哪。

    返回 ok=False 时 reason 说明原因（官方会判这里抓不了）。
    ok=True 时带 arm、strategy、tilt_deg、R（姿态，交给放置段原样用）、q_lift、tip_lift、offset_m。
    """
    t = block_target(x, y, surface_z, edge_m, axis)
    out: Dict[str, Any] = {"xy": [round(x, 4), round(y, 4)]}
    try:
        demo = kin.pick_arm_for_demo(t)
    except OfflineOnly:
        raise
    except Exception as exc:  # noqa: BLE001
        demo = {"error": f"{type(exc).__name__}: {exc}"}
    out["demo_arm"] = demo.get("arm")
    choice = kin.choose_arm_strategy(t)
    best = choice.get("best")
    out["options"] = _brief_options(choice)
    if not best:
        out.update(ok=False, reason="官方判这里抓不了：choose_arm_strategy 没有可行的（臂, 抓法）组合")
        return out
    arm, strat = best["arm"], best["strategy"]
    out.update(arm=arm, strategy=strat, tilt_deg=best.get("tilt_deg"))
    if strat == "side":
        sols = kin.side_solutions(t, arm)
        if not sols:
            out.update(ok=False, reason="官方选了侧抓，但侧抓求解没有解")
            return out
        s = sols[0]
        R, q_grasp, gp = s["R"], s["q_grasp"], [float(v) for v in s["grasp"]]
        out["tilt_deg"] = s.get("tilt_deg")
    else:
        pl = kin.top_plan(t, arm)
        if not pl.get("ok"):
            out.update(ok=False, reason="官方选了顶抓，但 plan 没有可行解")
            return out
        R = pl["pre_R"]
        out["tilt_deg"] = pl.get("tilt_deg")
        q_pre, ep, _ = kin.ik(arm, pl["pre_pose"], R, kin.demo_q(arm), 200)
        leg = kin.legacy_demo_q(arm)
        if ep > 0.012 and leg is not None:
            q2, ep2, _ = kin.ik(arm, pl["pre_pose"], R, leg, 200)
            if ep2 < ep:
                q_pre, ep = q2, ep2
        gp = [float(t["center_world"][0]), float(t["center_world"][1]), float(pl["grasp_tip_z"])]
        q_grasp, ep_g, _ = kin.ik(arm, gp, R, q_pre, 300)
        if ep_g > PLACE_IK_TOL_M:
            out.update(ok=False, reason=f"顶抓下探点 IK 残差 {ep_g * 1000:.0f} mm")
            return out
    tip_lift = [gp[0], gp[1], gp[2] + GRASP_LIFT_M]
    q_lift, ep_l, _ = kin.ik(arm, tip_lift, R, q_grasp, 300)
    bite = kin.grasp_bite(t)
    out.update(ok=True, R=R, q_lift=q_lift, tip_lift=[round(v, 4) for v in tip_lift],
               grasp_tip=[round(v, 4) for v in gp], lift_ik_mm=round(ep_l * 1000, 1),
               offset_m=round(float(edge_m) - bite, 4), bite_m=round(bite, 4))
    if ep_l > LIFT_IK_TOL_M:
        out["warn"] = f"抓起后抬 90 mm 的 IK 残差 {ep_l * 1000:.0f} mm，放置段的起点可能不准"
    return out


# ---------------------------------------------------------------- 放置段（照搬 place_on_block）

def place_check(kin: Any, arm: str, R: Any, q0: Any, p0: Sequence[float], bx: float, by: float,
                z_base: float, offset_m: float, *, hover_m: float = HOVER_DEFAULT_M,
                gap_m: float = GAP_DEFAULT_M) -> Dict[str, Any]:
    """手里拿着积木、停在 p0（关节 q0、姿态 R），能不能把它放到 (bx, by)、下方顶面 z_base 上。

    逐条照搬 pipeline.place_on_block（不发指令）：
    1. 转运高度：从 z_base + offset + max(hover, 3 cm) 往下每 1 cm 试，到 z_base + offset + 1 cm 为止，
       取第一个目标上方 IK ≤ 15 mm 的高度（种子 = 当前关节）；
    2. set_transit_z（抓取点正上方升降到转运高度）→ move_above（水平移到目标上方）→ lower（下落到
       z_base + offset + gap），每段 IK ≤ 15 mm；执行时种子是上一段到位后的关节，这里用上一段的解；
    3. 松爪后竖直抬高：从 max(0.68, 当前高度) 往下每 2 cm 试，到 max(当前 + 3 cm, 0.55)，IK ≤ 20 mm；
    4. 同高后撤：+y 100/60/30 mm，或朝观察位指尖 100%/60%/30%，任一 IK ≤ 20 mm。
    """
    z_rel = z_base + offset_m + gap_m
    z_hi = z_base + offset_m + max(hover_m, 0.03)
    z_min = z_base + offset_m + TRANSIT_MIN_ABOVE_M
    rep: Dict[str, Any] = {"ok": False, "fail": None, "steps": []}
    z_move = None
    z_try = z_hi
    while z_try >= z_min - 1e-6:
        _q, e, _ = kin.ik(arm, [bx, by, z_try], R, q0, IK_ITERS_PLACE)
        if e <= PLACE_IK_TOL_M:
            z_move = z_try
            break
        z_try -= TRANSIT_STEP_M
    if z_move is None:
        rep["fail"] = "move_above"
        return rep
    rep["z_move"] = round(z_move, 3)
    q = q0
    for name, p in (("set_transit_z", [p0[0], p0[1], z_move]),
                    ("move_above", [bx, by, z_move]),
                    ("lower", [bx, by, z_rel])):
        q_new, e, er = kin.ik(arm, p, R, q, IK_ITERS_PLACE)
        rep["steps"].append({"label": name, "ik_mm": round(e * 1000, 1), "rot_deg": round(math.degrees(er), 1)})
        if e > PLACE_IK_TOL_M:
            rep["fail"] = name
            return rep
        q = q_new
    sat = kin.saturated(arm, q)
    if sat:
        rep["warn_saturated"] = sat
    # 3. 松爪后竖直抬高
    z_low = z_rel
    z_try = max(kin.safe_travel_z, z_low)
    z_lo = max(z_low + 0.03, LIFT_FLOOR_M)
    q_lift = None
    while z_try >= z_lo - 1e-6:
        q_try, e, _ = kin.ik(arm, [bx, by, z_try], R, q, IK_ITERS_LIFT)
        if e <= LIFT_IK_TOL_M:
            q_lift, z_lift = q_try, z_try
            break
        z_try -= LIFT_STEP_M
    if q_lift is None:
        rep["fail"] = "lift"
        return rep
    rep["lift_z"] = round(z_lift, 3)
    # 4. 同高后撤
    dy = kin.clear_dy
    cands = [(f"+y{d * 1000:.0f}", [bx, by + d, z_lift]) for d in (dy, dy * 0.6, dy * 0.3)]
    pd = kin.tip(arm, kin.demo_q(arm))
    for s in (1.0, 0.6, 0.3):
        cands.append((f"demo{s:.1f}", [bx + (pd[0] - bx) * s, by + (pd[1] - by) * s, z_lift]))
    best = None
    for name, tgt in cands:
        _q, e, _ = kin.ik(arm, tgt, R, q_lift, IK_ITERS_CLEAR)
        if e > CLEAR_IK_TOL_M:
            continue
        dist = math.hypot(tgt[0] - bx, tgt[1] - by)
        if best is None or dist > best[1]:
            best = (name, dist)
    if best is None:
        rep["fail"] = "clear"
        return rep
    rep["clear"] = best[0]
    rep["ok"] = True
    return rep


# ---------------------------------------------------------------- 整张表

def board_cells(half: float) -> List[float]:
    """8×8 底板格子中心：-3.5 … 3.5。"""
    n = int(round(half * 2))
    return [-half + 0.5 + i for i in range(n)]


def make_targets_board(frame: Any, layers: int, half: float) -> List[Dict[str, Any]]:
    out = []
    cells = board_cells(half)
    for layer in range(1, layers + 1):
        for by in cells:
            for bx in cells:
                wx, wy, wz = frame.to_world(bx, by, layer - 1)
                out.append({"board": [bx, by], "layer": layer, "world": [round(wx, 4), round(wy, 4)],
                            "z_base": round(wz, 4)})
    return out


def make_targets_grid(x0: float, x1: float, y0: float, y1: float, step: float,
                      surface_z: float, edge_m: float, layers: int) -> List[Dict[str, Any]]:
    if step <= 0 or x1 < x0 or y1 < y0:
        raise ReachError("--world-grid 要写成 x0,x1,y0,y1,step（米），x0≤x1、y0≤y1、step>0")
    xs = [round(x0 + i * step, 4) for i in range(int(math.floor((x1 - x0) / step + 1e-9)) + 1)]
    ys = [round(y0 + i * step, 4) for i in range(int(math.floor((y1 - y0) / step + 1e-9)) + 1)]
    out = []
    for layer in range(1, layers + 1):
        for y in ys:
            for x in xs:
                out.append({"grid": [x, y], "layer": layer, "world": [x, y],
                            "z_base": round(surface_z + (layer - 1) * edge_m, 4)})
    return out


def canonical_holds(kin: Any, edge_m: float) -> List[Dict[str, Any]]:
    """和取料点无关的参照：两条臂各用"竖直顶抓、开口轴沿世界 x"的姿态，从观察位出发。

    回答"这条臂在最顺手的姿态下能不能放到这里"，用来决定底板摆在哪。
    抓取点的 xy 取目标自己（没有转运段的横移），所以只看放置点本身。
    """
    R = kin.vertical_R()
    offset = round(float(edge_m) - kin.grasp_bite(block_target(0.0, 0.0, 0.0, edge_m)), 4)
    out = []
    for arm in ("left", "right"):
        out.append({"name": f"{'左' if arm == 'left' else '右'}臂竖直顶抓", "kind": "canonical", "arm": arm,
                    "strategy": "top", "tilt_deg": 0, "R": R, "q_lift": kin.demo_q(arm), "tip_lift": None,
                    "offset_m": offset, "ok": True})
    return out


def compute(kin: Any, targets: List[Dict[str, Any]], supplies: List[Dict[str, Any]], *,
            surface_z: float, edge_m: float, hover_m: float = HOVER_DEFAULT_M, gap_m: float = GAP_DEFAULT_M,
            include_canonical: bool = True,
            progress: Optional[Callable[[str], None]] = None) -> Dict[str, Any]:
    """对每个取料点算"官方会怎么抓"，再对每个目标算能不能放。"""
    t0 = time.monotonic()
    rows: List[Dict[str, Any]] = []
    for s in supplies:
        x, y = s["world"]
        g = grasp_pose(kin, x, y, surface_z, edge_m, s.get("axis") or (1.0, 0.0))
        g.update(name=s["name"], kind="supply", board=s.get("board"))
        rows.append(g)
    if include_canonical:
        rows += canonical_holds(kin, edge_m)
    n_total = sum(1 for r in rows if r.get("ok")) * len(targets)
    n_done = 0
    for r in rows:
        r["cells"] = []
        if not r.get("ok"):
            continue
        for t in targets:
            bx, by = t["world"]
            p0 = r["tip_lift"] if r.get("tip_lift") else [bx, by, t["z_base"] + 0.15]
            res = place_check(kin, r["arm"], r["R"], r["q_lift"], p0, bx, by, t["z_base"], r["offset_m"],
                              hover_m=hover_m, gap_m=gap_m)
            r["cells"].append(res)
            n_done += 1
            if progress and n_done % 64 == 0:
                progress(f"可达表：{n_done}/{n_total}（{time.monotonic() - t0:.0f} s）")
    summary = summarize(targets, rows)
    return {"format": FORMAT, "surface_z_m": surface_z, "edge_m": edge_m, "hover_m": hover_m, "gap_m": gap_m,
            "targets": targets, "rows": [_public_row(r) for r in rows], "summary": summary,
            "elapsed_s": round(time.monotonic() - t0, 1)}


def _public_row(r: Dict[str, Any]) -> Dict[str, Any]:
    keep = ("name", "kind", "board", "xy", "demo_arm", "arm", "strategy", "tilt_deg", "ok", "reason", "warn",
            "options", "grasp_tip", "tip_lift", "lift_ik_mm", "offset_m", "bite_m")
    out = {k: r.get(k) for k in keep if k in r}
    cells = []
    for c in r.get("cells") or []:
        cells.append({"ok": c["ok"], "fail": c["fail"], "z_move": c.get("z_move"), "lift_z": c.get("lift_z"),
                      "clear": c.get("clear"), "sat": c.get("warn_saturated")})
    out["cells"] = cells
    return out


def summarize(targets: List[Dict[str, Any]], rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    supply_rows = [r for r in rows if r.get("kind") == "supply"]
    by_target = []
    arms_from = []
    unreachable = []
    for i, t in enumerate(targets):
        good = [r for r in supply_rows if r.get("ok") and r["cells"] and r["cells"][i]["ok"]]
        ok_from = [r["name"] for r in good]
        by_target.append(ok_from)
        arms_from.append(sorted({r.get("arm") for r in good}))
        if supply_rows and not ok_from:
            unreachable.append(t.get("board") or t.get("grid"))
    per_row = []
    for r in rows:
        cells = r.get("cells") or []
        fails: Dict[str, int] = {}
        for c in cells:
            if not c["ok"]:
                fails[c["fail"]] = fails.get(c["fail"], 0) + 1
        per_row.append({"name": r.get("name"), "ok": r.get("ok"), "n_ok": sum(1 for c in cells if c["ok"]),
                        "n": len(cells), "fails": fails})
    return {"per_row": per_row, "ok_from": by_target, "arms_from": arms_from,
            "n_unreachable": len(unreachable) if supply_rows else None}


# ---------------------------------------------------------------- 给人看的文字

def _cell_symbol(c: Dict[str, Any]) -> str:
    return "o" if c["ok"] else STEP_CODES.get(c["fail"], "?")


def _arm_symbol(arms: List[str]) -> str:
    return {("left", "right"): "b", ("left",): "l", ("right",): "r"}.get(tuple(arms), "x")


def _grid_text(targets: List[Dict[str, Any]], syms: List[str], layer: int, key: str) -> List[str]:
    """一层的格子图。底板坐标和网页一样：+X 向右、+Y 向下。
    世界网格：列是 x（cm，+x 是左臂一侧），行是 y（cm），最上面一行离机器人最近（+y 朝机器人）。"""
    idx = [i for i, t in enumerate(targets) if t["layer"] == layer]
    if not idx:
        return []
    xs = sorted({targets[i][key][0] for i in idx})
    ys = sorted({targets[i][key][1] for i in idx})
    look = {tuple(targets[i][key]): syms[i] for i in idx}
    if key == "board":
        head = "   板 y\\x " + " ".join(f"{x:+.1f}".rjust(4) for x in xs)
        order, label = ys, (lambda y: f"{y:+.1f}".rjust(9))
    else:
        head = "  y\\x(cm) " + " ".join(f"{x * 100:.0f}".rjust(4) for x in xs)
        order, label = list(reversed(ys)), (lambda y: f"{y * 100:.0f}".rjust(9))
    lines = [head]
    for y in order:
        row = []
        for x in xs:
            row.append(look.get((x, y), "·"))
        lines.append(label(y) + " " + " ".join(s.rjust(4) for s in row))
    return lines


def render_text(res: Dict[str, Any]) -> str:
    targets = res["targets"]
    key = "board" if targets and "board" in targets[0] else "grid"
    layers = sorted({t["layer"] for t in targets})
    L = [f"放置可达表（底板表面 z={res['surface_z_m']:.3f} m，边长 {res['edge_m'] * 1000:.0f} mm，"
         f"{len(targets)} 个目标，用时 {res['elapsed_s']} s）",
         "符号：o = 够得到；" + "；".join(f"{v} = {STEP_TEXT[k]}失败" for k, v in STEP_CODES.items()),
         "只算运动学，不含碰撞；o 是必要条件，不是充分条件。", ""]
    s = res["summary"]
    if s.get("n_unreachable") is not None:
        L.append("按臂汇总（只看取料点，不看参照）：b = 左右两边的取料点都能放；l = 只有左臂取的块能放；"
                 "r = 只有右臂取的块能放；x = 都放不到")
        syms = [_arm_symbol(a) for a in s["arms_from"]]
        for layer in layers:
            L.append(f"  第 {layer} 层")
            L += _grid_text(targets, syms, layer, key)
        L.append("")
    for r in res["rows"]:
        arm = {"left": "左臂", "right": "右臂"}.get(r.get("arm"), r.get("arm"))
        strat = {"top": "顶抓", "side": "侧抓"}.get(r.get("strategy"), r.get("strategy"))
        if r.get("kind") == "supply":
            where = f"取料点 {r['name']}" + (f" 板坐标 {r['board']}" if r.get("board") else "") + f" 世界 {r.get('xy')}"
            if not r.get("ok"):
                L.append(f"{where}：{r.get('reason')}")
                for o in r.get("options") or []:
                    L.append(f"    {o}")
                L.append("")
                continue
            demo = {"left": "左臂", "right": "右臂"}.get(r.get("demo_arm"), r.get("demo_arm"))
            L.append(f"{where}：官方会用 {arm}{strat}（倾角 {r.get('tilt_deg')}°），观察位先用 {demo}；"
                     f"抓持偏移约 {r.get('offset_m', 0) * 1000:.0f} mm")
            if r.get("warn"):
                L.append(f"    注意：{r['warn']}")
        else:
            L.append(f"参照 {r['name']}（和取料点无关，看这条臂本身能不能放到这里）")
        cells = r.get("cells") or []
        for layer in layers:
            n_ok = sum(1 for t, c in zip(targets, cells) if t["layer"] == layer and c["ok"])
            n = sum(1 for t in targets if t["layer"] == layer)
            L.append(f"  第 {layer} 层：{n_ok}/{n} 够得到")
            L += _grid_text(targets, [_cell_symbol(c) for c in cells], layer, key)
        L.append("")
    if s.get("n_unreachable") is not None:
        L.append(f"所有取料点都放不到的目标：{s['n_unreachable']} 个（各层合计）")
    return "\n".join(L)
