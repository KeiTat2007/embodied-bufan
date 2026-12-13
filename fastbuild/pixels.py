"""自动给官方流程补像素输入：头部图的框（detect）、腕部图的点（tri、grasp）和 tri 的轮廓（--mask）。

分工：PhysBrain 认块（用一句话加图给一个点），颜色分割出几何（框、顶面中心、轮廓）。
- pb_mode=2：每张图都问 PhysBrain，它指的点要落在同色色块上，用那个色块；对不上就停下（need_input），
  由 B 在图上点选（pick <id> --click）。PhysBrain 连不上、超时、说没找到，算"没意见"，只用颜色分割。
- pb_mode=1：颜色分割认不出、或同色积木分不清时才问。
- 腕部图里有几块同色积木时，"是哪一块"由投影配对决定：PhysBrain 不知道哪块是刚才 detect/tri 的那块，
  它指到另一块同色积木不算对不上，只记下来。
- 颜色分割一块都没找到时，PhysBrain 的点默认不单独用（没有色块就没法核对是不是落在顶面），
  pb.accept_alone=1 才用。

每次决定都把标注图存到搭建目录的 vision/ 下，方便事后看为什么选了这块。
"""
from __future__ import annotations

import json
import math
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence

from . import vision as V
from .config import FastConfig
from .physbrain import PhysBrain

Projector = Callable[[str, Sequence[float]], Dict[str, Any]]


@dataclass
class Pick:
    ok: bool
    value: Optional[List[float]] = None            # 腕部图的 [u, v]
    mask: Optional[List[List[float]]] = None       # tri 的 --mask 多边形
    source: str = ""
    why: str = ""
    detail: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {"ok": self.ok, "value": self.value, "source": self.source, "why": self.why, **self.detail}


class Pixels:
    def __init__(self, fcfg: FastConfig, out_dir: Path, pb: Optional[PhysBrain] = None,
                 projector: Optional[Projector] = None, sim: bool = False):
        self.f = fcfg
        self.out_dir = Path(out_dir)
        self.pb = pb
        self.projector = projector
        self.sim = sim
        self.prefix = ""          # 由 flow 设为 "<编号>_a<第几次>"，标注图按它命名
        # 序号接着目录里已有的图往下编：每条命令都是新进程，不能从 1 重新数（会覆盖上一条命令的图）
        self.n = len(list(self.out_dir.glob("*.png"))) if self.out_dir.is_dir() else 0

    # ---------------- 公共 ----------------
    def _cp(self) -> Dict[str, Dict[str, float]]:
        return {c: self.f.color(c) for c in V.COLORS}

    def _blobs(self, rgb, kind: str, color: str) -> List[V.Blob]:
        f = self.f
        lo, hi = ((f["vision.head_area_min_px"], f["vision.head_area_max_px"]) if kind == "head"
                  else (f["vision.wrist_area_min_px"], f["vision.wrist_area_max_px"]))
        return V.find_blobs(rgb, self._cp(), kind, lo, hi, f["vision.open_iter"], f["vision.top_split_dv"],
                            f["vision.border_margin_px"], colors=[color])[color]

    def _ask_pb(self, image: str, kind: str, color: str) -> Optional[Dict[str, Any]]:
        """问一次 PhysBrain。没配、不用、图是 .npy 时返回 None；问了就返回 {"ok", "point", "reason", ...}。"""
        if self.pb is None or self.f["fast.pb_mode"] == 0 or Path(image).suffix.lower() == ".npy":
            return None
        phrase = self.f.phrase(kind, color)
        try:
            loc = self.pb.locate(image, phrase)
        except Exception as exc:  # noqa: BLE001 - PhysBrain 出任何错都只当"没意见"
            return {"ok": False, "point": None, "reason": f"{type(exc).__name__}: {exc}", "phrase": phrase}
        d = loc.to_dict()
        d["phrase"] = phrase
        return d

    def _save_annot(self, tag: str, rgb, boxes, points) -> Optional[str]:
        stem = f"{self.prefix}_{tag}" if self.prefix else tag
        while True:
            self.n += 1
            path = self.out_dir / f"{self.n:04d}_{stem}.png"
            if not path.exists():
                break
        try:
            saved = V.save_image(str(path), V.annotate(rgb, boxes, points))
        except Exception:  # noqa: BLE001 - 标注图只是给人看的，存不了不影响流程
            return None
        return saved if saved and Path(saved).is_file() else None

    # ---------------- PhysBrain 的点落在哪个色块上（运行时和 pb 诊断命令共用）----------------
    def pb_owner(self, kind: str, pt: Sequence[float], blobs: Sequence[V.Blob], W: int, H: int) -> Optional[int]:
        """头部图：点离（外扩后的）框不超过 vision.pb_agree_px；腕部图：只看不碰边的色块，点在原框外扩 4 px 内。
        返回 blobs 里的下标，没有返回 None。"""
        if kind == "head":
            pad = self.f["vision.bbox_pad_px"]
            for i, b in enumerate(blobs):
                if V.dist_to_bbox(pt, b.padded_bbox(pad, W, H)) <= self.f["vision.pb_agree_px"]:
                    return i
            return None
        for i, b in enumerate(blobs):
            if not b.touches_border and V.point_in_bbox(pt, b.bbox, 4):
                return i
        return None

    # ---------------- 头部图：detect 的框 ----------------
    def head_candidates(self, image: str, color: str, prefer: Optional[Sequence[float]] = None
                        ) -> Dict[str, Any]:
        """返回 {"cands": [{"bbox", "top", "area", "source"}...], "pb": ..., "note": ..., "annotated": ...}。
        候选按优先级排：PhysBrain 同意的、包含 prefer 点（取料区观测）的、面积大的。"""
        t0 = time.monotonic()
        rgb = V.load_image(image)
        Hh, Ww = rgb.shape[:2]
        pad = self.f["vision.bbox_pad_px"]
        blobs = self._blobs(rgb, "head", color)
        cands = [{"bbox": b.padded_bbox(pad, Ww, Hh), "top": [round(x, 1) for x in b.top], "area": b.area,
                  "source": "color", "_i": i} for i, b in enumerate(blobs)]
        if prefer is not None:
            cands.sort(key=lambda c: (0 if V.point_in_bbox(prefer, c["bbox"]) else 1, -c["area"]))
        pb = None
        note = ""
        dropped: List[Dict[str, Any]] = []
        mode = self.f["fast.pb_mode"]
        if mode == 2 or (mode == 1 and not cands):
            pb = self._ask_pb(image, "head", color)
            if pb and pb["ok"]:
                pt = pb["point"]
                k = self.pb_owner("head", pt, [blobs[c["_i"]] for c in cands], Ww, Hh)
                if k is not None:
                    # 它认的那块排第一；其他同色色块留着（detect 不过时换下一块、腕部配对也要用）
                    c = cands.pop(k)
                    c["source"] = "color+physbrain"
                    cands.insert(0, c)
                elif not cands:
                    if self.f["pb.accept_alone"] and self.f["vision.head_block_px"]:
                        s = float(self.f["vision.head_block_px"])
                        bb = [max(0, pt[0] - 0.75 * s), max(0, pt[1] - 0.75 * s), min(Ww, pt[0] + 0.75 * s),
                              min(Hh, pt[1] + 1.25 * s)]
                        cands.append({"bbox": [int(round(x)) for x in bb], "top": pt, "area": None,
                                      "source": "physbrain"})
                        note = "颜色分割没找到，用 PhysBrain 的点画了框"
                    else:
                        note = (f"颜色分割没找到 {color} 积木，PhysBrain 指了 {[round(x) for x in pt]}，"
                                f"没有色块核对，不单独用它（pb.accept_alone=0 或没填 vision.head_block_px）")
                else:
                    # pb_mode=2 时对不上就停下：可能阈值不对、也可能它指错了，交给 B 看图
                    note = (f"PhysBrain 指的点 {[round(x) for x in pt]} 不在任何 {color} 色块上，"
                            f"和颜色分割对不上（可能阈值不对，或它指错了）")
                    pb["disagree"] = True
                    dropped = cands
                    cands = []
            elif pb is not None:
                pb["no_opinion"] = True
        for c in cands + dropped:
            c.pop("_i", None)
        if not cands and not note:
            note = f"头部图里没找到 {color} 积木" + ("" if pb is None else f"；PhysBrain：{pb.get('reason')}")
        shown = cands if cands else (dropped if pb and pb.get("disagree") else [])
        ann = self._save_annot(f"head_{color}", rgb, [(c["bbox"], V.MARK_RGB[color]) for c in shown],
                               [(pb["point"], (255, 255, 255))] if pb and pb.get("ok") else [])
        return {"cands": cands, "pb": pb, "note": note, "annotated": ann,
                "seconds": round(time.monotonic() - t0, 3)}

    # ---------------- 腕部图：tri / grasp 的点 ----------------
    def expected_uvs(self, image: str, arm: Optional[str], points: Sequence[Optional[Sequence[float]]]
                     ) -> Dict[str, Any]:
        """几个世界点（第一个是目标，其余是同色的其他积木）在这张腕部图里大概在哪。
        模拟：按渲染时记下的映射算；真机：官方运动学投影（fast.projector=1）。
        返回 {"ok", "uvs": [[u, v] 或 None, ...], "source" 或 "reason"}；ok 只看目标那一个。"""
        pts = [p for p in points]
        if not pts or pts[0] is None:
            return {"ok": False, "uvs": [], "reason": "不知道目标的世界位置"}
        if self.f["fast.projector"] == 0:
            return {"ok": False, "uvs": [], "reason": "fast.projector=0，不做投影"}
        meta = Path(image).with_suffix(".json")
        if self.sim and meta.is_file():
            from .simcam import wrist_uv_of
            m = json.loads(meta.read_text(encoding="utf-8"))
            uvs = [None if p is None else [round(c, 1) for c in wrist_uv_of(m, p[0], p[1])] for p in pts]
            return {"ok": True, "uvs": uvs, "source": "sim"}
        if self.projector is None or not arm:
            return {"ok": False, "uvs": [], "reason": "没有投影（找不到官方 lite-grasp，或不知道用哪条臂）"}
        keep = [i for i, p in enumerate(pts) if p is not None]
        r = self.projector(arm, [pts[i] for i in keep])
        got = r.get("points") or []
        uvs: List[Optional[List[float]]] = [None] * len(pts)
        for i, g in zip(keep, got):
            if g.get("ok"):
                uvs[i] = g.get("uv")
        if not r.get("ok") or uvs[0] is None:
            return {"ok": False, "uvs": uvs, "reason": r.get("reason") or "投影失败"}
        return {"ok": True, "uvs": uvs, "source": "projector"}

    def wrist_point(self, image: str, color: str, expected: Optional[Sequence[Optional[Sequence[float]]]],
                    phase: str, gripper_px: Optional[Sequence[float]] = None) -> Pick:
        """expected：[目标预估点, 同色其他积木预估点...]，或 None（不知道，只能靠"只有一块"）。

        配对：把每个候选色块当成目标，算出整体平移 T = 色块 - 目标预估点；其他积木的预估点也平移 T，
        看能不能对上图里的色块。代价 = 没被解释的色块数 + 在图内却没对上色块的预估点数。
        平移量在 wrist_match_px 以内的候选只有一块：就是它。有几块时，要有一种解释代价为 0（全对上）
        且明显好过别的，才选；否则算分不清，交给 PhysBrain 或人。"""
        t0 = time.monotonic()
        f = self.f
        rgb = V.load_image(image)
        Hh, Ww = rgb.shape[:2]
        allb = self._blobs(rgb, "wrist", color)
        if gripper_px is not None:
            allb = [b for b in allb if not V.point_in_bbox(gripper_px, b.bbox)]
        cands = [b for b in allb if not b.touches_border]
        match = f["vision.wrist_match_px_tri"] if phase == "tri" else f["vision.wrist_match_px_grasp"]
        tol = f["vision.wrist_pair_tol_px"]
        exp = [None if e is None else [float(e[0]), float(e[1])] for e in (expected or [])]
        E = exp[0] if exp else None
        others = [e for e in exp[1:] if e is not None]
        detail: Dict[str, Any] = {"phase": phase, "expected": E, "others": others, "n_blobs": len(cands)}
        chosen: Optional[V.Blob] = None
        why = ""
        source = "color"
        ref = E if E is not None else [Ww / 2.0, Hh / 2.0]
        margin = 10.0

        def in_view(p: Sequence[float]) -> bool:
            return margin <= p[0] < Ww - margin and margin <= p[1] < Hh - margin

        if not cands:
            why = f"腕部图里没找到 {color} 积木（碰边的不算）"
        elif E is None:
            if len(cands) == 1:
                chosen = cands[0]
                detail["note"] = "没有预估点，图里只有一块，直接用"
            else:
                why = f"腕部图里有 {len(cands)} 块 {color}，又没有预估点（投影不可用），分不清是哪块"
        else:
            scored = []
            for i, c in enumerate(cands):
                T = (c.center[0] - E[0], c.center[1] - E[1])
                shift = math.hypot(*T)
                if shift > match:
                    continue
                used = {i}
                missing = 0
                for o in others:
                    p = (o[0] + T[0], o[1] + T[1])
                    if not in_view(p):
                        continue
                    best = None
                    for j, b in enumerate(allb):
                        dd = math.hypot(b.center[0] - p[0], b.center[1] - p[1])
                        if dd <= tol and (best is None or dd < best[0]):
                            best = (dd, j)
                    if best is None:
                        missing += 1
                    else:
                        jb = allb[best[1]]
                        for k, cb in enumerate(cands):
                            if cb is jb:
                                used.add(k)
                unexplained = len(cands) - len(used)
                scored.append((unexplained + missing, shift, i, unexplained, missing))
            scored.sort()
            detail["hypotheses"] = [{"cost": a, "shift_px": round(b_, 1), "center": [round(x, 1) for x in cands[i].center],
                                     "unexplained": u, "missing": m} for a, b_, i, u, m in scored[:4]]
            if not scored:
                d0 = min(math.hypot(c.center[0] - E[0], c.center[1] - E[1]) for c in cands)
                why = f"最近的 {color} 色块离预估点 {d0:.0f} px，超过 {match:g} px"
            else:
                c0, s0, i0, _, _ = scored[0]
                rivals = [x for x in scored[1:] if x[0] == c0]
                if len(scored) > 1 and c0 > 0:
                    # 范围内有几块同色，但哪种解释都对不全（有同色积木没被头部相机认到，或被挡住）：
                    # 头部相机偏差能到 5–6 cm，这时"离预估点最近"并不可靠，宁可停下来问。
                    why = (f"范围内有 {len(scored)} 块 {color}，同色配对对不全（最好的解释还差 {c0} 处），"
                           f"分不清是哪块")
                elif rivals and rivals[0][1] < f["vision.ambiguity_ratio"] * max(s0, 40.0):
                    why = (f"有两块 {color} 都说得通（离预估点 {s0:.0f} px 和 {rivals[0][1]:.0f} px，"
                           f"同色配对也分不出），分不清是哪块")
                else:
                    chosen = cands[i0]
                    detail["dist_px"] = round(s0, 1)
                    detail["pair_cost"] = c0
        pb = None
        mode = f["fast.pb_mode"]
        if mode == 2 or (mode == 1 and chosen is None):
            pb = self._ask_pb(image, "wrist", color)
            if pb and pb["ok"]:
                pt = pb["point"]
                near = E is None or math.hypot(pt[0] - ref[0], pt[1] - ref[1]) <= match
                k = self.pb_owner("wrist", pt, cands, Ww, Hh)
                owner = None if k is None else cands[k]
                if chosen is not None:
                    if owner is chosen:
                        source = "color+physbrain"
                    elif owner is not None:
                        # 指到另一块同色积木：它不知道哪块是 detect/tri 过的那块，按配对的结果走
                        pb["other_same_color"] = True
                        detail["note"] = "PhysBrain 指的是另一块同色积木，按投影配对选的这块"
                    else:
                        pb["disagree"] = True
                        why = (f"PhysBrain 指的点 {[round(x) for x in pt]} 不在任何 {color} 色块上，"
                               f"和颜色分割对不上（可能阈值不对，或它指错了）")
                        chosen = None
                elif owner is not None and near and len(cands) == 1:
                    # 图里只有这一块同色积木、配对只是因为离预估点远才没选：PhysBrain 确认后可以用
                    chosen, source = owner, "physbrain+color"
                elif owner is not None and len(cands) > 1:
                    # 几块同色、空间关系定不下来：PhysBrain 只知道"这是红色积木"，不知道哪块是刚才 detect/tri 的
                    # 那块，不能让它替我们选（它指错了也看不出来），停下等 B 确认
                    pb["not_identity"] = True
                    why = (f"{why}；PhysBrain 指了其中一块，但它认不出哪块是刚才那块，同色身份要 B 确认")
                elif not cands and near and f["pb.accept_alone"]:
                    detail.update(pb=pb)
                    self._save_annot(f"{phase}_{color}", rgb, [], [(pt, (255, 255, 255))])
                    return Pick(True, [round(pt[0], 1), round(pt[1], 1)], None, "physbrain",
                                "颜色分割没找到，用 PhysBrain 的点", {**detail, "seconds": round(time.monotonic() - t0, 3)})
                elif not cands:
                    why = (f"{why}；PhysBrain 指了 {[round(x) for x in pt]}，没有色块核对，不单独用它"
                           f"（pb.accept_alone=0）" if near else f"{why}；PhysBrain 指的点离预估点太远")
                else:
                    why = f"{why}；PhysBrain 指的点 {[round(x) for x in pt]} 也没帮上（不在候选色块上或离预估点太远）"
            elif pb is not None:
                pb["no_opinion"] = True
        detail["pb"] = pb
        marks = [(ref, (255, 255, 255))] + [(o, (160, 160, 160)) for o in others if in_view(o)]
        if chosen is None:
            ann = self._save_annot(f"{phase}_{color}_none", rgb, [(b.bbox, V.MARK_RGB[color]) for b in cands], marks)
            detail.update(annotated=ann, seconds=round(time.monotonic() - t0, 3))
            return Pick(False, None, None, "", why, detail)
        uv = [round(chosen.top[0], 1), round(chosen.top[1], 1)]
        mask = [[round(x, 1), round(y, 1)] for x, y in chosen.padded_polygon(f["vision.mask_pad_px"], Ww, Hh)]
        ann = self._save_annot(f"{phase}_{color}", rgb, [(chosen.bbox, V.MARK_RGB[color])], [(uv, (255, 255, 255))] + marks)
        detail.update(annotated=ann, top_face=chosen.top_face, seconds=round(time.monotonic() - t0, 3))
        return Pick(True, uv, mask, source, "", detail)
