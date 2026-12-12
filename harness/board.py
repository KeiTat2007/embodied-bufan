"""底板坐标 ↔ 机器人世界坐标。

底板坐标（和布局文件一样）：原点在底板表面中心，单位是积木边长，默认俯视图向右 +X、向下 +Y。
世界坐标：官方 lite-grasp 用的坐标系（米），由 B 的相机标定决定。

底板在世界里的位置靠 B 实测：把积木摆在底板的几个格子上，用官方 tri 测出世界 xy
（docs/B现场数据清单.md 第 7 项、表 B），再用 fit_board 拟合。

拟合模型：world_xy = origin + edge_m × (x · ex + y · ey)
- 比例固定用积木实测边长（布局单位就是边长），只拟合原点和转角；
- 另外做一次不限制比例的拟合，用来发现胶带格子没按边长贴、或某个点测错。

手性：网页俯视图里 +X 向右、+Y 向下，从上往下看（+Z 朝向看的人）。在右手的世界坐标系里，
这样的两个方向满足 cross(ex, ey) = -1。拟合出 +1 说明 +X、+Y 有一个标反了。
"""
from __future__ import annotations

import json
import math
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .issues import Issue
from .layout import HALF_BOARD

EXPECTED_HANDEDNESS = -1
FRAME_FORMAT = "team-board-frame/1"
POINTS_FORMAT = "team-board-points/1"
ENV_CALIB_DIR = "TEAM_CALIB_DIR"
BOARD_FILE = "board_frame.json"


def calib_dir() -> Path:
    env = os.environ.get(ENV_CALIB_DIR)
    return Path(env) if env else Path.home() / ".team_calib"


def default_frame_path() -> Path:
    return calib_dir() / BOARD_FILE


class BoardError(Exception):
    """底板文件读不了或内容不对。"""


@dataclass(frozen=True)
class BoardFrame:
    origin: Tuple[float, float]       # 底板中心的世界 xy（米）
    ex: Tuple[float, float]           # 底板 +X 方向的世界单位向量
    ey: Tuple[float, float]           # 底板 +Y 方向的世界单位向量
    edge_m: float                     # 积木边长（米）
    surface_z: Optional[float]        # 底板表面的世界 z（米）；None = 未知
    meta: Dict[str, Any] = field(default_factory=dict)

    @property
    def handedness(self) -> int:
        c = self.ex[0] * self.ey[1] - self.ex[1] * self.ey[0]
        return 1 if c > 0 else -1

    def to_world(self, x: float, y: float, z: Optional[float] = None) -> Tuple[float, float, Optional[float]]:
        """底板坐标（边长单位）→ 世界坐标（米）。z 是离底板表面的高度（边长单位）。"""
        s = self.edge_m
        wx = self.origin[0] + s * (x * self.ex[0] + y * self.ey[0])
        wy = self.origin[1] + s * (x * self.ex[1] + y * self.ey[1])
        wz = None if (z is None or self.surface_z is None) else self.surface_z + s * z
        return wx, wy, wz

    def to_board(self, wx: float, wy: float) -> Tuple[float, float]:
        dx, dy = wx - self.origin[0], wy - self.origin[1]
        return ((dx * self.ex[0] + dy * self.ex[1]) / self.edge_m,
                (dx * self.ey[0] + dy * self.ey[1]) / self.edge_m)

    def yaw_to_world(self, yaw_deg: float) -> float:
        """布局角度（从 +X 朝 +Y）→ 世界坐标里绕竖直轴的角度（从世界 +x 逆时针，度，(-180, 180]）。"""
        t = math.radians(yaw_deg)
        dx = math.cos(t) * self.ex[0] + math.sin(t) * self.ey[0]
        dy = math.cos(t) * self.ex[1] + math.sin(t) * self.ey[1]
        a = math.degrees(math.atan2(dy, dx))
        return 180.0 if a <= -180.0 + 1e-12 else a

    def to_dict(self) -> Dict[str, Any]:
        return {"format": FRAME_FORMAT,
                "origin_xy_m": [round(v, 6) for v in self.origin],
                "ex": [round(v, 9) for v in self.ex],
                "ey": [round(v, 9) for v in self.ey],
                "edge_m": round(self.edge_m, 6),
                "surface_z_m": None if self.surface_z is None else round(self.surface_z, 6),
                "handedness": self.handedness,
                "meta": self.meta}

    @classmethod
    def from_dict(cls, d: Any) -> "BoardFrame":
        problems = []
        if not isinstance(d, dict) or d.get("format") != FRAME_FORMAT:
            raise BoardError(f"不是 {FRAME_FORMAT} 格式的底板文件")

        def vec(key: str) -> Optional[Tuple[float, float]]:
            v = d.get(key)
            if (isinstance(v, list) and len(v) == 2
                    and all(isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x) for x in v)):
                return (float(v[0]), float(v[1]))
            problems.append(f"{key} 应为 2 个数字")
            return None

        o, ex, ey = vec("origin_xy_m"), vec("ex"), vec("ey")
        edge = d.get("edge_m")
        if not isinstance(edge, (int, float)) or isinstance(edge, bool) or not (0.02 <= edge <= 0.072):
            problems.append("edge_m 应在 0.02–0.072 米之间")
        sz = d.get("surface_z_m")
        if sz is not None and (not isinstance(sz, (int, float)) or isinstance(sz, bool) or not math.isfinite(sz)):
            problems.append("surface_z_m 应为数字或 null")
        if ex and ey:
            if abs(math.hypot(*ex) - 1) > 1e-6 or abs(math.hypot(*ey) - 1) > 1e-6:
                problems.append("ex、ey 应为单位向量")
            if abs(ex[0] * ey[0] + ex[1] * ey[1]) > 1e-6:
                problems.append("ex、ey 应互相垂直")
        if problems:
            raise BoardError("底板文件内容不对：" + "；".join(problems))
        return cls(o, ex, ey, float(edge), None if sz is None else float(sz), dict(d.get("meta") or {}))


def load_frame(path: Optional[os.PathLike] = None) -> BoardFrame:
    p = Path(path) if path else default_frame_path()
    try:
        data = json.loads(p.read_text(encoding="utf-8-sig"))
    except OSError as exc:
        raise BoardError(f"读不了底板文件 {p}：{exc}") from exc
    except json.JSONDecodeError as exc:
        raise BoardError(f"底板文件 {p} 不是合法的 JSON：{exc.msg}") from exc
    return BoardFrame.from_dict(data)


def save_frame(frame: BoardFrame, path: Optional[os.PathLike] = None) -> Tuple[Path, Optional[Path]]:
    """保存底板文件；已有旧文件时先改名成 .bak.<时间戳>。返回 (新文件, 备份文件或 None)。"""
    p = Path(path) if path else default_frame_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    backup = None
    if p.exists():
        backup = p.with_name(p.name + time.strftime(".bak.%Y%m%d_%H%M%S"))
        p.replace(backup)
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps(frame.to_dict(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(p)
    return p, backup


# ---------------- 拟合 ----------------

@dataclass(frozen=True)
class MeasuredPoint:
    name: str
    grid: Tuple[float, float]          # 底板坐标（边长单位）
    world: Tuple[float, float]         # tri 测得的世界 xy（米）
    z_top: Optional[float] = None      # detect 的 z_top（米，头部相机，粗）


@dataclass
class FitResult:
    frame: Optional[BoardFrame]        # 有 error 时为 None
    issues: List[Issue]
    report: Dict[str, Any]


def parse_points(data: Any) -> Tuple[List[MeasuredPoint], Optional[float], Optional[float]]:
    """读取测点文件内容，返回 (测点, edge_mm 或 None, surface_z_m 或 None)。格式见 config/board_points.example.json。"""
    problems = []
    if not isinstance(data, dict) or data.get("format") != POINTS_FORMAT:
        raise BoardError(f"测点文件应为对象，且 format 为 {POINTS_FORMAT}")

    def num(v: Any) -> bool:
        return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)

    edge_mm = data.get("edge_mm")
    if edge_mm is not None and not (num(edge_mm) and 20 <= edge_mm <= 72):
        problems.append("edge_mm 应为 20–72 的数字或 null")
    surface = data.get("surface_z_m")
    if surface is not None and not num(surface):
        problems.append("surface_z_m 应为数字或 null")
    pts_raw = data.get("points")
    points: List[MeasuredPoint] = []
    if not isinstance(pts_raw, list):
        problems.append("缺少 points 数组")
        pts_raw = []
    names = set()
    for i, p in enumerate(pts_raw, start=1):
        if not isinstance(p, dict):
            problems.append(f"第 {i} 个测点不是对象")
            continue
        name = p.get("name", f"#{i}")
        g, w, zt = p.get("grid"), p.get("world"), p.get("z_top")
        if not (isinstance(g, list) and len(g) == 2 and all(num(v) for v in g)
                and all(-HALF_BOARD <= v <= HALF_BOARD for v in g)):
            problems.append(f"测点 {name} 的 grid 应为底板内的 2 个数字（-{HALF_BOARD:g}–{HALF_BOARD:g}）")
            continue
        if not (isinstance(w, list) and len(w) == 2 and all(num(v) for v in w)):
            problems.append(f"测点 {name} 的 world 应为 2 个数字（米，来自 tri_xy）")
            continue
        if zt is not None and not num(zt):
            problems.append(f"测点 {name} 的 z_top 应为数字或 null")
            continue
        if name in names:
            problems.append(f"测点名字 {name} 重复")
        names.add(name)
        points.append(MeasuredPoint(str(name), (float(g[0]), float(g[1])), (float(w[0]), float(w[1])),
                                    None if zt is None else float(zt)))
    if problems:
        raise BoardError("测点文件内容不对：" + "；".join(problems))
    return points, (None if edge_mm is None else float(edge_mm)), (None if surface is None else float(surface))


def _solve3(m: List[List[float]], v: List[float]) -> Optional[List[float]]:
    """3×3 线性方程（部分主元高斯消元）。奇异时返回 None。"""
    a = [row[:] + [v[i]] for i, row in enumerate(m)]
    for c in range(3):
        piv = max(range(c, 3), key=lambda r: abs(a[r][c]))
        if abs(a[piv][c]) < 1e-12:
            return None
        a[c], a[piv] = a[piv], a[c]
        for r in range(3):
            if r != c:
                f = a[r][c] / a[c][c]
                for k in range(c, 4):
                    a[r][k] -= f * a[c][k]
    return [a[i][3] / a[i][i] for i in range(3)]


def _affine(points: Sequence[MeasuredPoint]) -> Optional[Tuple[List[float], List[float]]]:
    """最小二乘仿射：world = A·grid + t。返回 ([a11, a12, t1], [a21, a22, t2])。"""
    mtm = [[0.0] * 3 for _ in range(3)]
    mx, my = [0.0] * 3, [0.0] * 3
    for p in points:
        row = (p.grid[0], p.grid[1], 1.0)
        for i in range(3):
            for j in range(3):
                mtm[i][j] += row[i] * row[j]
            mx[i] += row[i] * p.world[0]
            my[i] += row[i] * p.world[1]
    rx, ry = _solve3(mtm, mx), _solve3(mtm, my)
    return None if rx is None or ry is None else (rx, ry)


def fit_board(points: Sequence[MeasuredPoint], edge_m: float, *, max_residual_mm: float,
              scale_tol_pct: float, ortho_tol_deg: float,
              surface_z: Optional[float] = None) -> FitResult:
    issues: List[Issue] = []
    report: Dict[str, Any] = {"n_points": len(points), "edge_m": edge_m}
    if len(points) < 3:
        issues.append(Issue("error", "TOO_FEW_POINTS", f"至少要 3 个测点（建议 4 个），现在 {len(points)} 个"))
        return FitResult(None, issues, report)
    grids = [p.grid for p in points]
    if len(set(grids)) != len(grids):
        issues.append(Issue("error", "DUPLICATE_GRID", "有两个测点的 grid 相同"))
        return FitResult(None, issues, report)
    # 测点铺开的面积（三角形最大面积），太小说明几乎共线
    spread = max((abs((b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])) / 2
                  for i, a in enumerate(grids) for j, b in enumerate(grids[i + 1:], i + 1)
                  for c in grids[j + 1:]), default=0.0)
    report["grid_spread_area"] = round(spread, 3)
    if spread < 1e-6:
        issues.append(Issue("error", "COLLINEAR", "测点在一条直线上，定不出两个轴向"))
        return FitResult(None, issues, report)
    if spread < 2.0:
        issues.append(Issue("warn", "POINTS_CLUSTERED",
                            f"测点太集中（铺开面积 {spread:.2f} 格²），轴向误差会大；建议用中心、最右、最下、对角四个格"))

    aff = _affine(points)
    if aff is None:
        issues.append(Issue("error", "COLLINEAR", "测点退化，拟合失败"))
        return FitResult(None, issues, report)
    (a11, a12, _), (a21, a22, _) = aff
    det = a11 * a22 - a12 * a21
    sx, sy = math.hypot(a11, a21), math.hypot(a12, a22)
    cosang = (a11 * a12 + a21 * a22) / (sx * sy) if sx > 0 and sy > 0 else 1.0
    angle = math.degrees(math.acos(max(-1.0, min(1.0, cosang))))
    hand = 1 if det > 0 else -1
    report["affine"] = {"cell_x_mm": round(sx * 1000, 2), "cell_y_mm": round(sy * 1000, 2),
                        "axis_angle_deg": round(angle, 2), "handedness": hand}
    if hand != EXPECTED_HANDEDNESS:
        issues.append(Issue("error", "HANDEDNESS",
                            "测出的 +X、+Y 是镜像的：底板上 +X 或 +Y 有一个标反了（或某个测点的 grid 写反了符号）",
                            detail={"handedness": hand, "expected": EXPECTED_HANDEDNESS}))
    if abs(angle - 90.0) > ortho_tol_deg:
        issues.append(Issue("warn", "NOT_ORTHOGONAL",
                            f"两个轴的夹角是 {angle:.1f}°，偏离 90° 超过 {ortho_tol_deg:g}°；检查胶带格子或测点",
                            detail={"axis_angle_deg": round(angle, 2)}))

    # 固定比例的刚体拟合（允许镜像 F = diag(1, f)）
    f = EXPECTED_HANDEDNESS
    q = [(p.grid[0], f * p.grid[1]) for p in points]           # 单位：边长
    w = [p.world for p in points]
    n = len(points)
    qb = (sum(v[0] for v in q) / n, sum(v[1] for v in q) / n)
    wb = (sum(v[0] for v in w) / n, sum(v[1] for v in w) / n)
    sxx = sxy = qq = 0.0
    for (qx, qy), (wx, wy) in zip(q, w):
        qx, qy, wx, wy = qx - qb[0], qy - qb[1], wx - wb[0], wy - wb[1]
        sxx += qx * wx + qy * wy
        sxy += qx * wy - qy * wx
        qq += qx * qx + qy * qy
    phi = math.atan2(sxy, sxx)
    c, s = math.cos(phi), math.sin(phi)
    free_scale = (c * sxx + s * sxy) / qq if qq > 0 else 0.0   # 不限比例时的最优格距（米/格）
    ex = (c, s)
    ey = (-f * s, f * c)
    origin = (wb[0] - edge_m * (c * qb[0] - s * qb[1]), wb[1] - edge_m * (s * qb[0] + c * qb[1]))

    residuals = []
    for p in points:
        px = origin[0] + edge_m * (p.grid[0] * ex[0] + p.grid[1] * ey[0])
        py = origin[1] + edge_m * (p.grid[0] * ex[1] + p.grid[1] * ey[1])
        residuals.append(math.hypot(px - p.world[0], py - p.world[1]) * 1000)
    rms = math.sqrt(sum(r * r for r in residuals) / n)
    report.update({
        "rotation_deg": round(math.degrees(phi), 3),
        "free_cell_mm": round(free_scale * 1000, 2),
        "residual_mm": {p.name: round(r, 2) for p, r in zip(points, residuals)},
        "residual_rms_mm": round(rms, 2),
    })
    scale_dev = (free_scale / edge_m - 1.0) * 100 if edge_m > 0 else 0.0
    if abs(scale_dev) > scale_tol_pct:
        issues.append(Issue("warn", "SCALE_MISMATCH",
                            f"按测点算出的格距是 {free_scale * 1000:.1f} mm，和积木边长 {edge_m * 1000:.1f} mm "
                            f"差 {scale_dev:+.1f}%；胶带格子可能没按边长贴，或有测点测错",
                            detail={"deviation_pct": round(scale_dev, 2)}))
    worst = max(range(n), key=lambda i: residuals[i])
    if residuals[worst] > max_residual_mm:
        issues.append(Issue("error", "RESIDUAL",
                            f"测点 {points[worst].name} 的残差 {residuals[worst]:.1f} mm 超过 {max_residual_mm:g} mm；"
                            f"重测这个点（确认积木摆在 grid {list(points[worst].grid)} 那一格、边对齐）",
                            detail={"point": points[worst].name, "residual_mm": round(residuals[worst], 2)}))

    # 底板表面高度
    z_tops = [p.z_top for p in points if p.z_top is not None]
    source = None
    if surface_z is not None:
        source = "input"
    elif z_tops:
        surface_z = sum(z_tops) / len(z_tops) - edge_m
        source = "head_camera_z_top"
        issues.append(Issue("warn", "SURFACE_FROM_HEAD",
                            "底板表面高度是用头部相机的 z_top 估的（官方记录会飘 3–4 cm）；"
                            "最好用 place_block 接触桌面时的 tip z 填 surface_z_m"))
        if max(z_tops) - min(z_tops) > 0.010:
            issues.append(Issue("warn", "Z_SPREAD",
                                f"各测点 z_top 相差 {(max(z_tops) - min(z_tops)) * 1000:.0f} mm，"
                                f"桌面可能不平，或头部相机读数在飘"))
    else:
        issues.append(Issue("unknown", "SURFACE_UNKNOWN", "没有底板表面高度（surface_z_m 和 z_top 都没给），高度相关检查做不了"))
    report["surface_z_m"] = None if surface_z is None else round(surface_z, 4)
    report["surface_z_source"] = source

    if any(i.severity == "error" for i in issues):
        return FitResult(None, issues, report)
    frame = BoardFrame(origin, ex, ey, edge_m, surface_z,
                       meta={"fitted_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                             "surface_z_source": source,
                             "residual_rms_mm": round(rms, 2),
                             "points": [{"name": p.name, "grid": list(p.grid), "world": list(p.world),
                                         "z_top": p.z_top} for p in points]})
    return FitResult(frame, issues, report)
