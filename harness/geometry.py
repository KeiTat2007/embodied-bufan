"""平面几何：旋转正方形、凸多边形求交、凸包、距离。只用 Python 标准库。

约定：
- 点是 (x, y) 元组，多边形是点的列表，按数学上的逆时针（CCW）排列。
- 布局坐标里 +Y 在屏幕上朝下，但这里只做数学运算，不关心屏幕方向。
"""
from __future__ import annotations

import math
from typing import Iterable, List, Sequence, Tuple

Point = Tuple[float, float]
Polygon = List[Point]

EPS = 1e-9


def unit(angle_deg: float) -> Point:
    """角度对应的单位向量：(cos θ, sin θ)。"""
    a = math.radians(angle_deg)
    return (math.cos(a), math.sin(a))


def square(cx: float, cy: float, yaw_deg: float, half: float = 0.5) -> Polygon:
    """中心 (cx, cy)、边长 2*half、转过 yaw_deg 的正方形，逆时针四个角。"""
    return rect((cx, cy), unit(yaw_deg), half, half)


def rect(center: Point, u: Point, half_u: float, half_v: float) -> Polygon:
    """以 center 为中心的矩形：沿单位向量 u 半长 half_u，沿 u 逆时针转 90° 的方向半长 half_v。"""
    cx, cy = center
    ux, uy = u
    vx, vy = -uy, ux
    return [
        (cx - ux * half_u - vx * half_v, cy - uy * half_u - vy * half_v),
        (cx + ux * half_u - vx * half_v, cy + uy * half_u - vy * half_v),
        (cx + ux * half_u + vx * half_v, cy + uy * half_u + vy * half_v),
        (cx - ux * half_u + vx * half_v, cy - uy * half_u + vy * half_v),
    ]


def signed_area(poly: Sequence[Point]) -> float:
    n = len(poly)
    if n < 3:
        return 0.0
    s = 0.0
    for i in range(n):
        x1, y1 = poly[i]
        x2, y2 = poly[(i + 1) % n]
        s += x1 * y2 - x2 * y1
    return s / 2.0


def area(poly: Sequence[Point]) -> float:
    return abs(signed_area(poly))


def ccw(poly: Sequence[Point]) -> Polygon:
    p = list(poly)
    return p if signed_area(p) >= 0 else p[::-1]


def _cross(o: Point, a: Point, b: Point) -> float:
    return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])


def clip_convex(subject: Sequence[Point], clipper: Sequence[Point]) -> Polygon:
    """两个凸多边形的交（Sutherland–Hodgman）。没有交集时返回空列表。"""
    out = ccw(subject)
    clip = ccw(clipper)
    n = len(clip)
    for i in range(n):
        a, b = clip[i], clip[(i + 1) % n]
        inp, out = out, []
        if not inp:
            break
        m = len(inp)
        for j in range(m):
            p, q = inp[j], inp[(j + 1) % m]
            p_in = _cross(a, b, p) >= -EPS
            q_in = _cross(a, b, q) >= -EPS
            if p_in:
                out.append(p)
                if not q_in:
                    out.append(_line_hit(a, b, p, q))
            elif q_in:
                out.append(_line_hit(a, b, p, q))
    return out if len(out) >= 3 else []


def _line_hit(a: Point, b: Point, p: Point, q: Point) -> Point:
    """直线 ab 与线段 pq 的交点（调用方保证 p、q 在直线两侧）。"""
    dp = _cross(a, b, p)
    dq = _cross(a, b, q)
    t = dp / (dp - dq) if abs(dp - dq) > EPS else 0.0
    return (p[0] + (q[0] - p[0]) * t, p[1] + (q[1] - p[1]) * t)


def intersection_area(a: Sequence[Point], b: Sequence[Point]) -> float:
    return area(clip_convex(a, b))


def convex_hull(points: Iterable[Point]) -> Polygon:
    """Andrew 单调链。少于 3 个不同点时返回这些点本身（退化）。"""
    pts = sorted(set((float(x), float(y)) for x, y in points))
    if len(pts) <= 2:
        return pts
    lower: Polygon = []
    for p in pts:
        while len(lower) >= 2 and _cross(lower[-2], lower[-1], p) <= EPS:
            lower.pop()
        lower.append(p)
    upper: Polygon = []
    for p in reversed(pts):
        while len(upper) >= 2 and _cross(upper[-2], upper[-1], p) <= EPS:
            upper.pop()
        upper.append(p)
    return lower[:-1] + upper[:-1]


def point_segment_distance(p: Point, a: Point, b: Point) -> float:
    ax, ay = a
    dx, dy = b[0] - ax, b[1] - ay
    L2 = dx * dx + dy * dy
    if L2 <= EPS * EPS:
        return math.hypot(p[0] - ax, p[1] - ay)
    t = max(0.0, min(1.0, ((p[0] - ax) * dx + (p[1] - ay) * dy) / L2))
    return math.hypot(p[0] - (ax + t * dx), p[1] - (ay + t * dy))


def contains(poly: Sequence[Point], p: Point) -> bool:
    """p 是否在凸多边形内（含边界）。"""
    c = ccw(poly)
    n = len(c)
    if n < 3:
        return False
    return all(_cross(c[i], c[(i + 1) % n], p) >= -EPS for i in range(n))


def inside_margin(p: Point, poly: Sequence[Point]) -> float:
    """p 到凸多边形边界的有向距离：在内部为正，在外部为负，在边界上为 0。

    多边形退化（点或线段，面积为 0）时，只能"落在边界上或外面"，返回 -距离（<= 0）。
    """
    c = ccw(poly)
    if len(c) == 0:
        return -math.inf
    if len(c) == 1:
        return -math.hypot(p[0] - c[0][0], p[1] - c[0][1])
    n = len(c)
    d = min(point_segment_distance(p, c[i], c[(i + 1) % n]) for i in range(n))
    if len(c) >= 3 and area(c) > EPS and contains(c, p):
        return d
    return -d


def segments_intersect(a: Point, b: Point, c: Point, d: Point) -> bool:
    """线段 ab 与 cd 是否相交（含端点接触、共线重叠）。"""
    d1, d2 = _cross(c, d, a), _cross(c, d, b)
    d3, d4 = _cross(a, b, c), _cross(a, b, d)
    if ((d1 > EPS and d2 < -EPS) or (d1 < -EPS and d2 > EPS)) and \
       ((d3 > EPS and d4 < -EPS) or (d3 < -EPS and d4 > EPS)):
        return True
    return (point_segment_distance(a, c, d) <= EPS or point_segment_distance(b, c, d) <= EPS
            or point_segment_distance(c, a, b) <= EPS or point_segment_distance(d, a, b) <= EPS)


def gap(a: Sequence[Point], b: Sequence[Point]) -> float:
    """两个凸多边形之间的最短距离；接触或重叠时为 0。"""
    na, nb = len(a), len(b)
    for i in range(na):
        for j in range(nb):
            if segments_intersect(a[i], a[(i + 1) % na], b[j], b[(j + 1) % nb]):
                return 0.0
    if contains(a, b[0]) or contains(b, a[0]):
        return 0.0
    best = math.inf
    for p in a:
        for j in range(nb):
            best = min(best, point_segment_distance(p, b[j], b[(j + 1) % nb]))
    for p in b:
        for i in range(na):
            best = min(best, point_segment_distance(p, a[i], a[(i + 1) % na]))
    return best


def centroid(points: Sequence[Point]) -> Point:
    n = len(points)
    return (sum(p[0] for p in points) / n, sum(p[1] for p in points) / n)


def yaw_equivalent(yaw_deg: float) -> float:
    """正方体按 90° 对称：把角度换成 (-45°, 45°] 里的等价角。"""
    r = math.fmod(yaw_deg, 90.0)
    if r <= -45.0:
        r += 90.0
    elif r > 45.0:
        r -= 90.0
    return 0.0 if abs(r) < EPS else r
