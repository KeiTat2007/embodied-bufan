"""自动给官方流程补像素输入：头部图的框（detect）、腕部图的点（tri、grasp）和 tri 的轮廓（--mask）。

顺序：颜色分割为主；PhysBrain 在颜色分割找不到、或按 pb_mode=2 每次核对时才问；两样都给不出
（或者同色积木离得太近、分不清是哪块）就返回 ok=false，由流程停下来要人或模型给（need_input）。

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
        self.n = 0

    # ---------------- 公共 ----------------
    def _cp(self) -> Dict[str, Dict[str, float]]:
        return {c: self.f.color(c) for c in V.COLORS}

    def _blobs(self, rgb, kind: str, color: str) -> List[V.Blob]:
        f = self.f
        lo, hi = ((f["vision.head_area_min_px"], f["vision.head_area_max_px"]) if kind == "head"
                  else (f["vision.wrist_area_min_px"], f["vision.wrist_area_max_px"]))
        return V.find_blobs(rgb, self._cp(), kind, lo, hi, f["vision.open_iter"], f["vision.top_split_dv"],
                            f["vision.border_margin_px"], colors=[color])[color]

    def _ask_pb(self, image: str, phrase: str) -> Optional[Dict[str, Any]]:
        if self.pb is None or self.f["fast.pb_mode"] == 0 or Path(image).suffix.lower() == ".npy":
            return None
        loc = self.pb.locate(image, phrase)
        return loc.to_dict()

    def _save_annot(self, tag: str, rgb, boxes, points) -> Optional[str]:
        self.n += 1
        try:
            return V.save_image(str(self.out_dir / f"{self.n:03d}_{tag}.png"), V.annotate(rgb, boxes, points))
        except Exception:  # noqa: BLE001 - 标注图只是给人看的，存不了不影响流程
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
                  "source": "color"} for b in blobs]
        if prefer is not None:
            cands.sort(key=lambda c: (0 if V.point_in_bbox(prefer, c["bbox"]) else 1, -c["area"]))
        pb = None
        note = ""
        mode = self.f["fast.pb_mode"]
        if mode == 2 or (mode == 1 and not cands):
            pb = self._ask_pb(image, f"the {color} cube")
            if pb and pb["ok"]:
                pt = pb["point"]
                hit = [i for i, c in enumerate(cands) if V.dist_to_bbox(pt, c["bbox"]) <= self.f["vision.pb_agree_px"]]
                if hit:
                    c = cands.pop(hit[0])
                    c["source"] = "color+physbrain"
                    cands.insert(0, c)
                elif not cands and self.f["vision.head_block_px"]:
                    s = float(self.f["vision.head_block_px"])
                    bb = [max(0, pt[0] - 0.75 * s), max(0, pt[1] - 0.75 * s), min(Ww, pt[0] + 0.75 * s),
                          min(Hh, pt[1] + 1.25 * s)]
                    cands.append({"bbox": [int(round(x)) for x in bb], "top": pt, "area": None, "source": "physbrain"})
                    note = "颜色分割没找到，用 PhysBrain 的点画了框"
                elif cands:
                    note = f"PhysBrain 指的点 {pt} 不在任何 {color} 色块上（可能阈值不对，或它指错了）"
        if not cands and not note:
            note = f"头部图里没找到 {color} 积木" + ("" if pb is None else f"；PhysBrain：{pb.get('reason')}")
        ann = self._save_annot(f"head_{color}", rgb, [(c["bbox"], V.MARK_RGB[color]) for c in cands],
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
        if chosen is None and f["fast.pb_mode"] >= 1:
            pb = self._ask_pb(image, f"the {color} cube")
            if pb and pb["ok"]:
                pt = pb["point"]
                if E is None or math.hypot(pt[0] - ref[0], pt[1] - ref[1]) <= match:
                    owner = next((b for b in cands if V.point_in_bbox(pt, b.bbox, 4)), None)
                    if owner is not None:
                        chosen, source = owner, "physbrain+color"
                    elif not cands:
                        detail.update(pb=pb)
                        self._save_annot(f"{phase}_{color}", rgb, [], [(pt, (255, 255, 255))])
                        return Pick(True, [round(pt[0], 1), round(pt[1], 1)], None, "physbrain",
                                    "颜色分割没找到，用 PhysBrain 的点", {**detail, "seconds": round(time.monotonic() - t0, 3)})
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
