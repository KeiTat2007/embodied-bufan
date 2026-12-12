"""颜色分割：在头部图像和腕部图像里找五种颜色的积木，给出框、顶面中心和外轮廓。

只依赖 numpy。读写图片用 cv2 或 PIL（有哪个用哪个；.npy 直接用 numpy），
连通域用 cv2 或 scipy，都没有时退回纯 Python（慢，但结果一样）。颜色换算、开运算、
顶面拆分、凸包都用 numpy 自己算，所以主控（有 cv2）和测试机（有 scipy）走的是同一套逻辑。

顶面中心：积木的顶面通常比侧面亮。色块里的亮度能明显分成两档时，取亮的那档（头部图还要求
它在上方）的重心当顶面中心；分不开时用整个色块的重心（黑色积木常常分不开）。
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

COLORS = ("white", "yellow", "red", "green", "black")
MARK_RGB = {"white": (255, 0, 255), "yellow": (0, 0, 255), "red": (0, 255, 255), "green": (255, 0, 0),
            "black": (255, 160, 0)}


def backend() -> Dict[str, str]:
    """现在用的是哪个库：读图、写图、连通域。"""
    out = {"read": "numpy(.npy only)", "write": "numpy(.npy only)", "label": "python"}
    try:
        import cv2  # noqa: F401
        out.update(read="cv2", write="cv2", label="cv2")
        return out
    except ImportError:
        pass
    try:
        import PIL.Image  # noqa: F401
        out.update(read="PIL", write="PIL")
    except ImportError:
        pass
    try:
        import scipy.ndimage  # noqa: F401
        out["label"] = "scipy"
    except ImportError:
        pass
    return out


# ---------------- 读写图片 ----------------

class ImageError(Exception):
    pass


def load_image(path: str) -> np.ndarray:
    """返回 RGB uint8，形状 (H, W, 3)。"""
    p = Path(path)
    if not p.is_file():
        raise ImageError(f"图片不存在：{p}")
    if p.suffix.lower() == ".npy":
        a = np.load(str(p))
    else:
        a = None
        try:
            import cv2
            bgr = cv2.imread(str(p), cv2.IMREAD_COLOR)
            if bgr is not None:
                a = bgr[..., ::-1]
        except ImportError:
            try:
                from PIL import Image
                with Image.open(str(p)) as im:
                    a = np.asarray(im.convert("RGB"))
            except ImportError as exc:
                raise ImageError("读图需要 cv2 或 PIL，这台机器都没有") from exc
        if a is None:
            raise ImageError(f"读不了图片：{p}")
    a = np.asarray(a)
    if a.ndim != 3 or a.shape[2] < 3:
        raise ImageError(f"{p} 不是彩色图（形状 {a.shape}）")
    return np.ascontiguousarray(a[..., :3]).astype(np.uint8)


def save_image(path: str, rgb: np.ndarray) -> str:
    """保存图片，返回实际路径（没有 cv2/PIL 时存成 .npy）。"""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    if p.suffix.lower() != ".npy":
        try:
            import cv2
            cv2.imwrite(str(p), np.ascontiguousarray(rgb[..., ::-1]))
            return str(p)
        except ImportError:
            try:
                from PIL import Image
                Image.fromarray(rgb).save(str(p))
                return str(p)
            except ImportError:
                p = p.with_suffix(".npy")
    np.save(str(p), rgb)
    return str(p)


# ---------------- 颜色 ----------------

def rgb_to_hsv(rgb: np.ndarray) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    """H 0–360 度，S、V 0–1。"""
    f = rgb.astype(np.float32) / 255.0
    r, g, b = f[..., 0], f[..., 1], f[..., 2]
    mx = np.maximum(np.maximum(r, g), b)
    mn = np.minimum(np.minimum(r, g), b)
    d = mx - mn
    s = np.where(mx > 1e-6, d / np.maximum(mx, 1e-6), 0.0)
    h = np.zeros_like(mx)
    nz = d > 1e-6
    dd = np.where(nz, d, 1.0)
    hr = ((g - b) / dd) % 6.0
    hg = (b - r) / dd + 2.0
    hb = (r - g) / dd + 4.0
    h = np.where(mx == r, hr, np.where(mx == g, hg, hb)) * 60.0
    h = np.where(nz, h, 0.0)
    return h.astype(np.float32), s.astype(np.float32), mx.astype(np.float32)


def color_mask(h: np.ndarray, s: np.ndarray, v: np.ndarray, p: Dict[str, float]) -> np.ndarray:
    lo, hi = p["h_lo"], p["h_hi"]
    if lo <= hi:
        hm = (h >= lo) & (h <= hi)
    else:                                   # 跨过 0°（红色）
        hm = (h >= lo) | (h <= hi)
    return hm & (s >= p["s_min"]) & (s <= p["s_max"]) & (v >= p["v_min"]) & (v <= p["v_max"])


def _shift_all(m: np.ndarray, op: str) -> np.ndarray:
    H, W = m.shape
    pad = np.pad(m, 1, constant_values=(op == "and"))
    out = m.copy()
    for dy in range(3):
        for dx in range(3):
            sl = pad[dy:dy + H, dx:dx + W]
            out = (out & sl) if op == "and" else (out | sl)
    return out


def open_mask(m: np.ndarray, iters: int) -> np.ndarray:
    for _ in range(iters):
        m = _shift_all(m, "and")
    for _ in range(iters):
        m = _shift_all(m, "or")
    return m


# ---------------- 连通域 ----------------

def _label_python(m: np.ndarray) -> Tuple[np.ndarray, int]:
    H, W = m.shape
    lab = np.zeros((H, W), np.int32)
    n = 0
    ys, xs = np.nonzero(m)
    for y0, x0 in zip(ys.tolist(), xs.tolist()):
        if lab[y0, x0]:
            continue
        n += 1
        lab[y0, x0] = n
        stack = [(y0, x0)]
        while stack:
            y, x = stack.pop()
            for dy in (-1, 0, 1):
                yy = y + dy
                if yy < 0 or yy >= H:
                    continue
                for dx in (-1, 0, 1):
                    xx = x + dx
                    if 0 <= xx < W and m[yy, xx] and not lab[yy, xx]:
                        lab[yy, xx] = n
                        stack.append((yy, xx))
    return lab, n


def label(m: np.ndarray, prefer: Optional[str] = None) -> Tuple[np.ndarray, int]:
    """8 连通。返回 (标签图, 个数)，背景是 0。"""
    if prefer in (None, "cv2"):
        try:
            import cv2
            n, lab = cv2.connectedComponents(m.astype(np.uint8), connectivity=8)
            return lab.astype(np.int32), int(n) - 1
        except ImportError:
            if prefer == "cv2":
                raise
    if prefer in (None, "scipy"):
        try:
            from scipy import ndimage
            lab, n = ndimage.label(m, structure=np.ones((3, 3), bool))
            return lab.astype(np.int32), int(n)
        except ImportError:
            if prefer == "scipy":
                raise
    return _label_python(m)


# ---------------- 色块 ----------------

@dataclass
class Blob:
    color: str
    area: int
    bbox: List[int]               # [x0, y0, x1, y1]，x1、y1 是最后一个像素 +1
    center: List[float]           # 整个色块的重心 [u, v]
    top: List[float]              # 顶面中心 [u, v]
    top_face: bool                # 是否拆出了顶面
    polygon: List[List[float]]    # 凸包（没外扩）
    touches_border: bool

    def to_dict(self) -> Dict[str, Any]:
        return {"color": self.color, "area": self.area, "bbox": self.bbox,
                "center": [round(x, 1) for x in self.center], "top": [round(x, 1) for x in self.top],
                "top_face": self.top_face, "polygon": [[round(a, 1), round(b, 1)] for a, b in self.polygon],
                "touches_border": self.touches_border}

    def padded_bbox(self, pad: int, w: int, h: int) -> List[int]:
        x0, y0, x1, y1 = self.bbox
        return [max(0, x0 - pad), max(0, y0 - pad), min(w, x1 + pad), min(h, y1 + pad)]

    def padded_polygon(self, pad: float, w: int, h: int) -> List[List[float]]:
        cx, cy = self.center
        out = []
        for x, y in self.polygon:
            d = math.hypot(x - cx, y - cy) or 1.0
            out.append([min(w - 1.0, max(0.0, x + (x - cx) / d * pad)), min(h - 1.0, max(0.0, y + (y - cy) / d * pad))])
        return out


def _otsu(vals: np.ndarray, bins: int = 64) -> float:
    lo, hi = float(vals.min()), float(vals.max())
    if hi - lo < 1e-6:
        return hi
    hist, edges = np.histogram(vals, bins=bins, range=(lo, hi))
    hist = hist.astype(np.float64)
    mids = (edges[:-1] + edges[1:]) / 2
    w0 = np.cumsum(hist)
    w1 = w0[-1] - w0
    m0 = np.cumsum(hist * mids)
    mu0 = np.where(w0 > 0, m0 / np.maximum(w0, 1), 0)
    mu1 = np.where(w1 > 0, (m0[-1] - m0) / np.maximum(w1, 1), 0)
    between = w0 * w1 * (mu0 - mu1) ** 2
    k = int(np.argmax(between[:-1])) if len(between) > 1 else 0
    return float(edges[k + 1])


def _hull(points: np.ndarray) -> List[List[float]]:
    pts = sorted(set(map(tuple, points.tolist())))
    if len(pts) <= 2:
        return [list(map(float, p)) for p in pts]

    def cross(o, a, b):
        return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])

    lower: List[Tuple[float, float]] = []
    for p in pts:
        while len(lower) >= 2 and cross(lower[-2], lower[-1], p) <= 0:
            lower.pop()
        lower.append(p)
    upper: List[Tuple[float, float]] = []
    for p in reversed(pts):
        while len(upper) >= 2 and cross(upper[-2], upper[-1], p) <= 0:
            upper.pop()
        upper.append(p)
    hull = lower[:-1] + upper[:-1]
    if len(hull) > 16:
        step = len(hull) / 16.0
        hull = [hull[int(i * step)] for i in range(16)]
    return [[float(x), float(y)] for x, y in hull]


def _blob(color: str, ys: np.ndarray, xs: np.ndarray, v: np.ndarray, shape: Tuple[int, int], kind: str,
          split_dv: float, border: int) -> Blob:
    H, W = shape
    cu, cv_ = float(xs.mean()), float(ys.mean())
    vals = v[ys, xs]
    top, top_face = [cu, cv_], False
    if len(vals) >= 30:
        thr = _otsu(vals)
        br = vals >= thr
        frac = float(br.mean())
        if 0.2 <= frac <= 0.92 and br.any() and (~br).any():
            dv = float(vals[br].mean() - vals[~br].mean())
            tu, tv = float(xs[br].mean()), float(ys[br].mean())
            du, dvv = float(xs[~br].mean()), float(ys[~br].mean())
            above = tv < dvv or kind != "head"
            if dv >= split_dv and above:
                top, top_face = [tu, tv], True
    order = np.lexsort((xs, ys))
    ys_s, xs_s = ys[order], xs[order]
    _, first = np.unique(ys_s, return_index=True)
    last = np.r_[first[1:] - 1, len(ys_s) - 1]
    ext = np.concatenate([np.stack([xs_s[first], ys_s[first]], 1), np.stack([xs_s[last], ys_s[last]], 1)])
    x0, x1, y0, y1 = int(xs.min()), int(xs.max()) + 1, int(ys.min()), int(ys.max()) + 1
    touches = x0 <= border or y0 <= border or x1 >= W - border or y1 >= H - border
    return Blob(color, int(len(xs)), [x0, y0, x1, y1], [cu, cv_], top, top_face, _hull(ext), bool(touches))


def find_blobs(rgb: np.ndarray, color_params: Dict[str, Dict[str, float]], kind: str, area_min: int,
               area_max: int, open_iter: int = 1, split_dv: float = 0.08, border: int = 4,
               colors: Optional[Sequence[str]] = None, label_backend: Optional[str] = None
               ) -> Dict[str, List[Blob]]:
    """kind = "head" 或 "wrist"。返回 {颜色: [色块...]}，按面积从大到小。"""
    h, s, v = rgb_to_hsv(rgb)
    out: Dict[str, List[Blob]] = {}
    for c in (colors or COLORS):
        m = open_mask(color_mask(h, s, v, color_params[c]), open_iter)
        lab, n = label(m, label_backend)
        blobs: List[Blob] = []
        if n:
            areas = np.bincount(lab.ravel(), minlength=n + 1)
            keep = [i for i in range(1, n + 1) if area_min <= areas[i] <= area_max]
            for i in keep:
                ys, xs = np.nonzero(lab == i)
                blobs.append(_blob(c, ys, xs, v, m.shape, kind, split_dv, border))
        blobs.sort(key=lambda b: -b.area)
        out[c] = blobs
    return out


def point_in_bbox(p: Sequence[float], bbox: Sequence[float], pad: float = 0.0) -> bool:
    return bbox[0] - pad <= p[0] <= bbox[2] + pad and bbox[1] - pad <= p[1] <= bbox[3] + pad


def dist_to_bbox(p: Sequence[float], bbox: Sequence[float]) -> float:
    dx = max(bbox[0] - p[0], 0.0, p[0] - bbox[2])
    dy = max(bbox[1] - p[1], 0.0, p[1] - bbox[3])
    return math.hypot(dx, dy)


# ---------------- 标注图 ----------------

def annotate(rgb: np.ndarray, boxes: Sequence[Tuple[Sequence[float], Tuple[int, int, int]]] = (),
             points: Sequence[Tuple[Sequence[float], Tuple[int, int, int]]] = ()) -> np.ndarray:
    img = rgb.copy()
    H, W = img.shape[:2]
    for bb, col in boxes:
        x0, y0, x1, y1 = [int(round(t)) for t in bb]
        x0, x1 = max(0, x0), min(W - 1, x1)
        y0, y1 = max(0, y0), min(H - 1, y1)
        for t in range(2):
            img[min(H - 1, y0 + t), x0:x1 + 1] = col
            img[max(0, y1 - t), x0:x1 + 1] = col
            img[y0:y1 + 1, min(W - 1, x0 + t)] = col
            img[y0:y1 + 1, max(0, x1 - t)] = col
    for p, col in points:
        u, v = int(round(p[0])), int(round(p[1]))
        for d in range(-8, 9):
            for t in (-1, 0, 1):
                if 0 <= v + t < H and 0 <= u + d < W:
                    img[v + t, u + d] = col
                if 0 <= v + d < H and 0 <= u + t < W:
                    img[v + d, u + t] = col
    return img
