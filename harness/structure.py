"""布局的几何与物理检查，以及放置顺序。

所有长度默认用"积木边长"作单位（和布局文件一致）；需要毫米的检查（间隙、夹爪手指）
要知道边长，边长还没实测时这些检查报 unknown。

检查分两类：
- 和顺序无关（static_issues）：出界、同层重叠、间隙、支撑是否属实、悬空、成品是否稳、同色接触。
- 和顺序有关（evaluate_order）：按顺序一块块放时，支撑是否已放、上方是否已被挡住、
  夹爪手指有没有空间、搭到一半时是否稳。给定顺序不行时，find_order 搜一个可行顺序。

稳定性的近似：每块积木受的力 = 它自己 + "只靠它撑着"的上方积木（见 exclusive_load）。
这些积木的合重心要落在它与下层的接触区（凸包）里，并离边缘至少 stability_margin。
搭桥的积木（同时压在两块上）不计入任何一块的独占负载，所以对搭桥结构是近似检查。
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Dict, FrozenSet, Iterable, List, Optional, Sequence, Set, Tuple

from . import geometry
from .issues import Issue
from .layout import HALF_BOARD, Block

TOUCH_EPS = 1e-6      # 俯视投影重叠面积大于它，就算"上下压着"（纯数值容差，边长²）

# 和顺序有关、换个顺序可能就好了的问题
ORDER_CODES = ("SUPPORT_LATER", "BLOCKED_ABOVE", "FINGERS_BLOCKED", "UNSTABLE_DURING_BUILD")


@dataclass(frozen=True)
class StructureParams:
    overlap_tol: float
    support_min_area: float
    contact_gap_tol: float
    stability_margin: float
    yaw_ignore_deg: float
    offset_stack_tol: float
    edge_mm: Optional[float]
    placement_error_mm: float
    finger_clearance_mm: float
    finger_width_mm: Optional[float]
    finger_thickness_mm: Optional[float]
    release_open_mm: float

    @classmethod
    def from_config(cls, cfg) -> "StructureParams":
        return cls(
            overlap_tol=cfg["layout.overlap_tol"],
            support_min_area=cfg["layout.support_min_area"],
            contact_gap_tol=cfg["layout.contact_gap_tol"],
            stability_margin=cfg["layout.stability_margin"],
            yaw_ignore_deg=cfg["layout.yaw_ignore_deg"],
            offset_stack_tol=cfg["layout.offset_stack_tol"],
            edge_mm=cfg["block.edge_mm"],
            placement_error_mm=cfg["placement.error_mm"],
            finger_clearance_mm=cfg["placement.finger_clearance_mm"],
            finger_width_mm=cfg["gripper.finger_width_mm"],
            finger_thickness_mm=cfg["gripper.finger_thickness_mm"],
            release_open_mm=cfg["gripper.release_open_mm"],
        )

    def finger_zone(self) -> Optional[Tuple[float, float]]:
        """夹爪单个手指占的区域（边长单位）：(从积木面向外的深度, 沿面方向的半宽)。

        深度 = 手指厚度 + 松爪时手指向外张开的距离 + 放置误差 + 余量。
        松爪时开到 release_open_mm，每个手指向外移动 (release_open_mm - 边长) / 2。
        缺实测数据时返回 None。
        """
        if self.edge_mm is None or self.finger_width_mm is None or self.finger_thickness_mm is None:
            return None
        spread = max(0.0, (self.release_open_mm - self.edge_mm) / 2.0)
        depth_mm = self.finger_thickness_mm + spread + self.placement_error_mm + self.finger_clearance_mm
        half_w_mm = self.finger_width_mm / 2.0 + self.placement_error_mm
        return depth_mm / self.edge_mm, half_w_mm / self.edge_mm


@dataclass
class FingerAxis:
    axis_deg: float           # 手指开合方向（布局坐标，度）
    status: str               # "ok" / "blocked" / "unknown"
    blocked_by: Tuple[str, ...] = ()

    def to_dict(self) -> dict:
        d = {"axis_deg": round(self.axis_deg, 2), "status": self.status}
        if self.blocked_by:
            d["blocked_by"] = list(self.blocked_by)
        return d


@dataclass
class StepReport:
    """按某个顺序放第 index 块时的情况。"""
    index: int                          # 第几个放（从 1 开始）
    block: Block
    fingers: List[FingerAxis]
    codes: List[str]                    # 这一步的问题代码


@dataclass
class OrderResult:
    order: List[str]
    source: str                         # "layout"：照布局顺序；"reordered"：自动重排
    steps: List[StepReport]
    issues: List[Issue]


class Structure:
    def __init__(self, blocks: Sequence[Block], params: StructureParams):
        self.blocks: List[Block] = list(blocks)
        self.params = params
        self.by_id: Dict[str, Block] = {b.id: b for b in self.blocks}
        self.fp = {b.id: b.footprint for b in self.blocks}
        self._area: Dict[Tuple[str, str], float] = {}
        self._gap: Dict[Tuple[str, str], float] = {}
        self._final_unstable: Optional[Dict[str, dict]] = None

    # ---------- 基础量 ----------
    def overlap(self, a: str, b: str) -> float:
        key = (a, b) if a < b else (b, a)
        if key not in self._area:
            self._area[key] = geometry.intersection_area(self.fp[a], self.fp[b])
        return self._area[key]

    def gap(self, a: str, b: str) -> float:
        key = (a, b) if a < b else (b, a)
        if key not in self._gap:
            self._gap[key] = geometry.gap(self.fp[a], self.fp[b])
        return self._gap[key]

    def contacts_below(self, b: Block, present: Optional[Iterable[str]] = None) -> List[Tuple[str, float]]:
        """几何上压在 b 下面（下一层、俯视投影有重叠）的积木及接触面积。"""
        pool = self.blocks if present is None else [self.by_id[i] for i in present]
        out = []
        for s in pool:
            if s.id != b.id and s.layer == b.layer - 1:
                a = self.overlap(b.id, s.id)
                if a > TOUCH_EPS:
                    out.append((s.id, a))
        return out

    def support_hull(self, b: Block, present: Iterable[str]) -> geometry.Polygon:
        """b 的支撑区：第 1 层是它自己的底面；其上各层是与下一层各块接触面的凸包。"""
        if b.layer == 1:
            return list(self.fp[b.id])
        pts: List[geometry.Point] = []
        for sid, _ in self.contacts_below(b, present):
            pts.extend(geometry.clip_convex(self.fp[b.id], self.fp[sid]))
        return geometry.convex_hull(pts)

    def exclusive_load(self, b: Block, present: Iterable[str]) -> List[str]:
        """只靠 b 撑着的上方积木：它们的每个支撑都是 b 或者也只靠 b 撑着。"""
        present = list(present)
        above = sorted((self.by_id[i] for i in present if self.by_id[i].layer > b.layer), key=lambda x: x.layer)
        load: Set[str] = set()
        for x in above:
            sup = [sid for sid, _ in self.contacts_below(x, present)]
            if sup and all(s == b.id or s in load for s in sup):
                load.add(x.id)
        return sorted(load)

    def unstable(self, present: Iterable[str]) -> Dict[str, dict]:
        """present 这些积木组成的结构里，哪些块撑不住。返回 id -> 详情。"""
        present = list(present)
        out: Dict[str, dict] = {}
        for bid in present:
            b = self.by_id[bid]
            hull = self.support_hull(b, present)
            load = [bid] + self.exclusive_load(b, present)
            com = geometry.centroid([(self.by_id[i].x, self.by_id[i].y) for i in load])
            margin = geometry.inside_margin(com, hull) if hull else -math.inf
            if margin < self.params.stability_margin - 1e-9:
                out[bid] = {"margin": None if margin == -math.inf else round(margin, 4),
                            "need": self.params.stability_margin,
                            "load": load, "com": [round(com[0], 4), round(com[1], 4)]}
        return out

    def final_unstable(self) -> Dict[str, dict]:
        if self._final_unstable is None:
            self._final_unstable = self.unstable([b.id for b in self.blocks])
        return self._final_unstable

    # ---------- 和顺序无关的检查 ----------
    def static_issues(self) -> List[Issue]:
        p = self.params
        issues: List[Issue] = []
        if not self.blocks:
            return [Issue("info", "EMPTY_LAYOUT", "布局里没有积木，没有要搭的")]

        for b in self.blocks:
            xs = [v[0] for v in self.fp[b.id]]
            ys = [v[1] for v in self.fp[b.id]]
            over = max(max(xs) - HALF_BOARD, -HALF_BOARD - min(xs), max(ys) - HALF_BOARD, -HALF_BOARD - min(ys))
            if over > 1e-6:
                issues.append(Issue("error", "OUT_OF_BOARD",
                                    f"{b.id} 有一部分超出底板 {self._len_text(over)}",
                                    step=b.step, ids=(b.id,), detail={"overshoot": round(over, 4)}))

        same_layer_pairs = 0
        for i, a in enumerate(self.blocks):
            for b in self.blocks[i + 1:]:
                if a.layer != b.layer:
                    continue
                same_layer_pairs += 1
                ov = self.overlap(a.id, b.id)
                if ov > p.overlap_tol:
                    issues.append(Issue("error", "OVERLAP",
                                        f"{a.id} 和 {b.id} 在第 {a.layer} 层重叠（面积 {ov:.3f} 边长²）",
                                        ids=(a.id, b.id), detail={"area": round(ov, 4)}))
                    continue
                if p.edge_mm is not None:
                    g_mm = self.gap(a.id, b.id) * p.edge_mm
                    if g_mm < p.placement_error_mm:
                        what = "贴在一起" if g_mm < 1e-6 else f"间隙只有 {g_mm:.1f} mm"
                        issues.append(Issue("warn", "TIGHT_GAP",
                                            f"{a.id} 和 {b.id} {what}，小于预计放置误差 {p.placement_error_mm:g} mm，"
                                            f"后放的那块可能碰到先放的",
                                            ids=(a.id, b.id), detail={"gap_mm": round(g_mm, 2)}))
        if same_layer_pairs and p.edge_mm is None:
            issues.append(Issue("unknown", "GAP_UNKNOWN", "积木边长还没实测，同层间隙够不够放置误差没法判断"))

        for b in self.blocks:
            if b.layer == 1:
                continue
            geo = dict(self.contacts_below(b))
            if not geo:
                issues.append(Issue("error", "FLOATING", f"{b.id} 在第 {b.layer} 层，但下面没有任何积木接触它（悬空）",
                                    step=b.step, ids=(b.id,)))
            for sid in b.supports:
                s = self.by_id[sid]
                if s.layer != b.layer - 1:
                    issues.append(Issue("error", "SUPPORT_LAYER",
                                        f"{b.id} 声明的支撑 {sid} 在第 {s.layer} 层，应在第 {b.layer - 1} 层",
                                        step=b.step, ids=(b.id, sid)))
                elif geo.get(sid, 0.0) < p.support_min_area:
                    issues.append(Issue("error", "SUPPORT_NO_CONTACT",
                                        f"{b.id} 声明 {sid} 是支撑，但接触面积只有 {geo.get(sid, 0.0):.3f} 边长²"
                                        f"（至少 {p.support_min_area:g}）",
                                        step=b.step, ids=(b.id, sid), detail={"area": round(geo.get(sid, 0.0), 4)}))
            for sid, a in geo.items():
                if sid not in b.supports:
                    issues.append(Issue("warn", "UNDECLARED_CONTACT",
                                        f"{b.id} 几何上压在 {sid} 上（面积 {a:.3f} 边长²），但 supports 里没写",
                                        step=b.step, ids=(b.id, sid), detail={"area": round(a, 4)}))

        for bid, d in self.final_unstable().items():
            b = self.by_id[bid]
            if b.layer >= 2 and not self.contacts_below(b):
                continue  # 已报 FLOATING
            issues.append(Issue("error", "UNSTABLE", self._unstable_text(bid, d), step=b.step, ids=(bid,), detail=d))

        if any(len(self.contacts_below(b)) >= 2 for b in self.blocks):
            issues.append(Issue("info", "BRIDGE_APPROX",
                                "有搭桥的积木（同时压在两块上），稳定性按\"只算独占重量\"近似检查"))

        for i, a in enumerate(self.blocks):
            for b in self.blocks[i + 1:]:
                if a.color != b.color:
                    continue
                kind = None
                if a.layer == b.layer and self.gap(a.id, b.id) <= p.contact_gap_tol:
                    kind = "side"
                elif abs(a.layer - b.layer) == 1 and self.overlap(a.id, b.id) > TOUCH_EPS:
                    kind = "stacked"
                if kind:
                    how = "并排挨着" if kind == "side" else "上下叠着"
                    issues.append(Issue("warn", "SAME_COLOR_CONTACT",
                                        f"同色的 {a.id} 和 {b.id} {how}，图像里会连成一片，复检要按目标比对",
                                        ids=(a.id, b.id), detail={"kind": kind}))
        return issues

    # ---------- 每块的标注 ----------
    def kinds(self, b: Block) -> List[str]:
        out = []
        contacts = self.contacts_below(b)
        if b.layer == 1:
            out.append("ground")
        elif len(contacts) >= 2:
            out.append("bridge")
        else:
            out.append("stack")
        if b.layer >= 2 and contacts:
            total = sum(a for _, a in contacts)
            cx = sum(self.by_id[s].x * a for s, a in contacts) / total
            cy = sum(self.by_id[s].y * a for s, a in contacts) / total
            if math.hypot(b.x - cx, b.y - cy) > self.params.offset_stack_tol:
                out.append("offset")
        if abs(geometry.yaw_equivalent(b.yaw_deg)) > self.params.yaw_ignore_deg + 1e-9:
            out.append("rotated")
        return out

    # ---------- 和顺序有关的检查 ----------
    def fingers(self, b: Block, placed: Iterable[str]) -> List[FingerAxis]:
        """放 b 时（placed 已放好），两个可选夹持方向上手指有没有空间。"""
        zone = self.params.finger_zone()
        yaw = geometry.yaw_equivalent(b.yaw_deg)
        axes = [yaw, yaw + 90.0]          # 正方体两个可夹的方向：沿自身 x 或 y
        if zone is None:
            return [FingerAxis(a, "unknown") for a in axes]
        depth, half_w = zone
        obstacles = [self.by_id[i] for i in placed if i != b.id and self.by_id[i].layer >= b.layer]
        out = []
        for a in axes:
            u = geometry.unit(a)
            blockers: Set[str] = set()
            for sign in (1.0, -1.0):
                c = (b.x + sign * u[0] * (0.5 + depth / 2.0), b.y + sign * u[1] * (0.5 + depth / 2.0))
                z = geometry.rect(c, u, depth / 2.0, half_w)
                for o in obstacles:
                    if geometry.intersection_area(z, self.fp[o.id]) > TOUCH_EPS:
                        blockers.add(o.id)
            out.append(FingerAxis(a, "blocked" if blockers else "ok", tuple(sorted(blockers))))
        return out

    def _step_problems(self, b: Block, placed: Sequence[str]) -> Tuple[List[str], List[FingerAxis], Dict[str, dict]]:
        placed_set = set(placed)
        codes: List[str] = []
        need = set(b.supports) | {sid for sid, _ in self.contacts_below(b)}
        if not need <= placed_set:
            codes.append("SUPPORT_LATER")
        if any(self.by_id[i].layer > b.layer and self.overlap(b.id, i) > TOUCH_EPS for i in placed):
            codes.append("BLOCKED_ABOVE")
        fingers = self.fingers(b, placed)
        if fingers and all(f.status == "blocked" for f in fingers):
            codes.append("FINGERS_BLOCKED")
        new_unstable: Dict[str, dict] = {}
        if "SUPPORT_LATER" not in codes:
            final_bad = self.final_unstable()
            for k, v in self.unstable(list(placed) + [b.id]).items():
                if k not in final_bad:
                    new_unstable[k] = v
            if new_unstable:
                codes.append("UNSTABLE_DURING_BUILD")
        return codes, fingers, new_unstable

    def placement_codes(self, bid: str, placed: Sequence[str]) -> List[str]:
        """现场用：已经放好 placed 时，现在放 bid 会有哪些顺序类问题（空列表 = 可以放）。"""
        codes, _, _ = self._step_problems(self.by_id[bid], [p for p in placed if p != bid])
        return [c for c in codes if c in ORDER_CODES]

    def evaluate_order(self, order: Sequence[str]) -> Tuple[List[StepReport], List[Issue]]:
        steps: List[StepReport] = []
        issues: List[Issue] = []
        placed: List[str] = []
        for k, bid in enumerate(order, start=1):
            b = self.by_id[bid]
            codes, fingers, new_unstable = self._step_problems(b, placed)
            steps.append(StepReport(k, b, fingers, list(codes)))
            if "SUPPORT_LATER" in codes:
                missing = sorted((set(b.supports) | {s for s, _ in self.contacts_below(b)}) - set(placed))
                issues.append(Issue("error", "SUPPORT_LATER",
                                    f"第 {k} 个放 {bid}，但它下面的 {', '.join(missing)} 还没放",
                                    step=b.step, ids=(bid, *missing)))
            if "BLOCKED_ABOVE" in codes:
                over = sorted(i for i in placed if self.by_id[i].layer > b.layer and self.overlap(bid, i) > TOUCH_EPS)
                issues.append(Issue("error", "BLOCKED_ABOVE",
                                    f"第 {k} 个放 {bid}，但它上方已经有 {', '.join(over)}，放不进去",
                                    step=b.step, ids=(bid, *over)))
            if "FINGERS_BLOCKED" in codes:
                who = sorted({x for f in fingers for x in f.blocked_by})
                issues.append(Issue("error", "FINGERS_BLOCKED",
                                    f"第 {k} 个放 {bid}，两个夹持方向都被已放的 {', '.join(who)} 挡住手指",
                                    step=b.step, ids=(bid, *who),
                                    detail={"fingers": [f.to_dict() for f in fingers]}))
            elif fingers and sum(f.status == "ok" for f in fingers) == 1 and any(f.status == "blocked" for f in fingers):
                ok = next(f for f in fingers if f.status == "ok")
                issues.append(Issue("info", "FINGER_AXIS_FIXED",
                                    f"第 {k} 个放 {bid}，只能沿 {ok.axis_deg:g}° 方向夹（另一个方向被挡）",
                                    step=b.step, ids=(bid,), detail={"axis_deg": ok.axis_deg}))
            for uid, d in new_unstable.items():
                issues.append(Issue("error", "UNSTABLE_DURING_BUILD",
                                    f"第 {k} 个放完 {bid} 后，" + self._unstable_text(uid, d),
                                    step=b.step, ids=(bid, uid), detail=d))
            placed.append(bid)
        return steps, issues

    def find_order(self) -> Optional[List[str]]:
        """搜一个每一步都没有顺序类问题的放置顺序。优先低层、其次原布局顺序。"""
        ids = [b.id for b in sorted(self.blocks, key=lambda x: (x.layer, x.step))]
        failed: Set[FrozenSet[str]] = set()

        def dfs(placed: List[str]) -> Optional[List[str]]:
            if len(placed) == len(ids):
                return list(placed)
            key = frozenset(placed)
            if key in failed:
                return None
            for bid in ids:
                if bid in key:
                    continue
                codes, _, _ = self._step_problems(self.by_id[bid], placed)
                if any(c in ORDER_CODES for c in codes):
                    continue
                placed.append(bid)
                got = dfs(placed)
                if got:
                    return got
                placed.pop()
            failed.add(key)
            return None

        return dfs([])

    def decide_order(self, keep_order: bool = False) -> OrderResult:
        given = [b.id for b in self.blocks]
        steps, issues = self.evaluate_order(given)
        if keep_order or not any(i.code in ORDER_CODES and i.severity == "error" for i in issues):
            return OrderResult(given, "layout", steps, issues)
        found = self.find_order()
        if found is None:
            issues.append(Issue("error", "NO_FEASIBLE_ORDER", "换任何顺序都有步骤放不了，要改布局"))
            return OrderResult(given, "layout", steps, issues)
        steps2, issues2 = self.evaluate_order(found)
        dropped = sorted({i.code for i in issues if i.code in ORDER_CODES})
        issues2.insert(0, Issue("warn", "REORDERED",
                                f"布局给的顺序放不了（{', '.join(dropped)}），已自动改成：{' → '.join(found)}",
                                detail={"layout_order": given, "new_order": found, "fixed": dropped}))
        return OrderResult(found, "reordered", steps2, issues2)

    # ---------- 文字 ----------
    def _len_text(self, units: float) -> str:
        if self.params.edge_mm is not None:
            return f"{units * self.params.edge_mm:.1f} mm"
        return f"{units:.3f} 边长"

    def _unstable_text(self, bid: str, d: dict) -> str:
        load = d["load"]
        who = bid if len(load) == 1 else f"{bid} 连同上面只靠它撑着的 {', '.join(load[1:])}"
        if d["margin"] is None:
            return f"{who} 没有支撑区，撑不住"
        if d["margin"] < 0:
            return f"{who} 的重心落在支撑区外 {self._len_text(-d['margin'])}，会倒"
        return (f"{who} 的重心离支撑区边缘只有 {self._len_text(d['margin'])}，"
                f"不到要求的 {self._len_text(d['need'])}")
