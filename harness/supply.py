"""取料区：看到了哪些积木、每色够不够、这次抓哪一块。

观测文件（team-observation/1）由 block-observe 写（第三期视觉；模拟模式由模拟器写）：

    {"format": "team-observation/1", "source": "sim" | "vision" | "manual", "at": "...",
     "image": "<头部图像路径或 null>",
     "blocks": [{"color": "red", "center_world": [x, y, z] 或 null,
                 "bbox_px": [x0, y0, x1, y1] 或 null, "confidence": 0.9 或 null}]}

规则：
- 离底板太近的不算取料区里的（可能是已经搭上去的）。底板未标定时没法判断，只能全部当候选并报警。
- 已经抓走过的不再当候选（观测可能是旧的）：按"哪次观测的第几个"认，认不出就按头部相机估计的位置，
  3 cm 以内算同一块。
- 同色有多块时，优先离这块的放置点近的，其次置信度高的。
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .board import BoardFrame
from .layout import BOARD_CELLS, COLORS

OBS_FORMAT = "team-observation/1"
USED_RADIUS_M = 0.03
HALF = BOARD_CELLS / 2.0


class ObservationError(Exception):
    """观测文件内容不对。"""


@dataclass(frozen=True)
class Seen:
    index: int
    color: str
    center_world: Optional[Tuple[float, float, float]]
    bbox_px: Optional[Tuple[int, int, int, int]]
    confidence: Optional[float]

    def to_dict(self) -> Dict[str, Any]:
        return {"index": self.index, "color": self.color,
                "center_world": None if self.center_world is None else [round(v, 4) for v in self.center_world],
                "bbox_px": None if self.bbox_px is None else list(self.bbox_px),
                "confidence": self.confidence}


@dataclass(frozen=True)
class Observation:
    source: str
    at: Optional[str]
    image: Optional[str]
    blocks: Tuple[Seen, ...]


def _num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def parse_observation(data: Any) -> Observation:
    problems: List[str] = []
    if not isinstance(data, dict) or data.get("format") != OBS_FORMAT:
        raise ObservationError(f"不是 {OBS_FORMAT} 格式的观测文件")
    raw = data.get("blocks")
    if not isinstance(raw, list):
        raise ObservationError("blocks 应该是列表")
    seen: List[Seen] = []
    for i, b in enumerate(raw):
        where = f"blocks[{i}]"
        if not isinstance(b, dict):
            problems.append(f"{where} 应该是对象")
            continue
        color = b.get("color")
        if color not in COLORS:
            problems.append(f"{where}.color 应为 {'/'.join(COLORS)} 之一")
            continue
        cw = b.get("center_world")
        if cw is not None and not (isinstance(cw, list) and len(cw) == 3 and all(_num(v) for v in cw)):
            problems.append(f"{where}.center_world 应为 3 个数字或 null")
            cw = None
        bb = b.get("bbox_px")
        if bb is not None:
            if not (isinstance(bb, list) and len(bb) == 4 and all(_num(v) for v in bb)
                    and bb[0] < bb[2] and bb[1] < bb[3] and min(bb) >= 0):
                problems.append(f"{where}.bbox_px 应为 [x0, y0, x1, y1]，x0<x1、y0<y1、不为负")
                bb = None
        conf = b.get("confidence")
        if conf is not None and not (_num(conf) and 0 <= conf <= 1):
            problems.append(f"{where}.confidence 应在 0–1 之间或 null")
            conf = None
        seen.append(Seen(i, color, None if cw is None else (float(cw[0]), float(cw[1]), float(cw[2])),
                         None if bb is None else tuple(int(round(v)) for v in bb),  # type: ignore[arg-type]
                         None if conf is None else float(conf)))
    if problems:
        raise ObservationError("观测文件内容不对：" + "；".join(problems))
    return Observation(str(data.get("source") or "unknown"), data.get("at"), data.get("image"), tuple(seen))


def board_distance_m(frame: BoardFrame, x: float, y: float) -> float:
    """点到底板边缘的距离（米）：在底板外为正，在底板内为负。"""
    bx, by = frame.to_board(x, y)
    ox, oy = abs(bx) - HALF, abs(by) - HALF
    if ox <= 0 and oy <= 0:
        return max(ox, oy) * frame.edge_m
    return math.hypot(max(ox, 0.0), max(oy, 0.0)) * frame.edge_m


def _is_used(s: "Seen", obs_path: Optional[str], used: Sequence[Dict[str, Any]]) -> bool:
    """这块是不是已经抓走过。

    优先按"哪次观测的第几个"认；认不出时，用头部相机估计的位置比（观测的位置也来自头部相机，
    偏差相同，所以不能拿 tri 的精确位置去比）。
    """
    for u in used:
        if obs_path is not None and u.get("obs") == obs_path and u.get("index") == s.index:
            return True
        hx = u.get("head_xy")
        if (s.center_world is not None and isinstance(hx, (list, tuple)) and len(hx) >= 2
                and math.hypot(s.center_world[0] - hx[0], s.center_world[1] - hx[1]) < USED_RADIUS_M):
            return True
    return False


@dataclass(frozen=True)
class Candidate:
    seen: Seen
    board_dist_m: Optional[float]
    target_dist_m: Optional[float]

    def to_dict(self) -> Dict[str, Any]:
        d = self.seen.to_dict()
        d["board_dist_m"] = None if self.board_dist_m is None else round(self.board_dist_m, 4)
        d["target_dist_m"] = None if self.target_dist_m is None else round(self.target_dist_m, 4)
        return d


def supply_candidates(obs: Observation, frame: Optional[BoardFrame], margin_m: float,
                      used: Sequence[Dict[str, Any]] = (), obs_path: Optional[str] = None
                      ) -> Tuple[List[Candidate], List[Dict[str, Any]]]:
    """取料区里的积木。返回 (候选, 被排除的及原因)。

    used：已经抓走的积木，每条 {"obs": 观测文件, "index": 第几个, "head_xy": 头部相机估计的 xy}。
    """
    keep: List[Candidate] = []
    dropped: List[Dict[str, Any]] = []
    for s in obs.blocks:
        if _is_used(s, obs_path, used):
            dropped.append({**s.to_dict(), "why": "这块已经抓走过（观测可能是旧的）"})
            continue
        if s.center_world is None:
            if frame is not None:
                dropped.append({**s.to_dict(), "why": "没有世界坐标，判断不了在不在底板上"})
                continue
            keep.append(Candidate(s, None, None))
            continue
        x, y = s.center_world[0], s.center_world[1]
        bd = None
        if frame is not None:
            bd = board_distance_m(frame, x, y)
            if bd < margin_m:
                dropped.append({**s.to_dict(), "why": f"离底板边缘 {bd * 1000:.0f} mm，小于 {margin_m * 1000:.0f} mm，"
                                                      f"可能是搭好的积木"})
                continue
        keep.append(Candidate(s, bd, None))
    return keep, dropped


def count_by_color(cands: Sequence[Candidate]) -> Dict[str, int]:
    out = {c: 0 for c in COLORS}
    for c in cands:
        out[c.seen.color] += 1
    return out


def shortages(needs: Dict[str, int], have: Dict[str, int]) -> Dict[str, Dict[str, int]]:
    return {c: {"need": needs.get(c, 0), "have": have.get(c, 0)}
            for c in COLORS if have.get(c, 0) < needs.get(c, 0)}


def choose(cands: Sequence[Candidate], color: str,
           target_xy: Optional[Tuple[float, float]] = None) -> Optional[Candidate]:
    """同色候选里挑一块：离放置点近的优先，其次置信度高的，再次编号小的（结果确定）。"""
    pool = [c for c in cands if c.seen.color == color]
    if not pool:
        return None

    def key(c: Candidate) -> Tuple[float, float, int]:
        d = math.inf
        if target_xy is not None and c.seen.center_world is not None:
            d = math.hypot(c.seen.center_world[0] - target_xy[0], c.seen.center_world[1] - target_xy[1])
        return (d, -(c.seen.confidence or 0.0), c.seen.index)

    best = min(pool, key=key)
    td = None
    if target_xy is not None and best.seen.center_world is not None:
        td = math.hypot(best.seen.center_world[0] - target_xy[0], best.seen.center_world[1] - target_xy[1])
    return Candidate(best.seen, best.board_dist_m, td)
