"""B 在图上点选：auto 停下要输入（need_input）时，弹出要标的那张图，B 用鼠标框出积木或点顶面中心。

用法（由 `pick <id> --click` 调用，不单独用）：
- 框（头部图，给 detect）：按住左键拖出一个框，松开；不满意就重拖。
- 点（腕部图，给 tri / grasp）：在积木顶面中心点一下；不满意就再点。
- 回车或空格 = 确认；Esc 或 q = 取消（什么都不做）；关掉窗口也算取消。

窗口按原图尺寸显示（1280×720），坐标就是原图像素，不用换算。需要主控的桌面（DISPLAY）和 OpenCV（cv2）；
官方 lite-grasp 本身就用 cv2，主控上应该有。没有桌面时报错，改由 B 看图后口头给坐标，用 --bbox / --uv。
DeepSeek 不在这里参与：坐标只来自 B 的鼠标。
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

WINDOW = "fastbuild: B click (Enter=OK, Esc=cancel)"


class ClickError(RuntimeError):
    """弹不出窗口（没有桌面、没有 cv2、读不了图）。"""


def _load(image: str, annotated: Optional[str]):
    import cv2
    img = cv2.imread(str(image))
    if img is None:
        raise ClickError(f"读不了图片 {image}")
    # 标注图（程序画了候选框和 PhysBrain 的点）尺寸一样时优先显示它，B 能看到程序为什么拿不准
    if annotated and Path(annotated).is_file():
        ann = cv2.imread(str(annotated))
        if ann is not None and ann.shape[:2] == img.shape[:2]:
            img = ann
    return img


def cv2_click(kind: str, image: str, hint: str, annotated: Optional[str] = None) -> Optional[List[float]]:
    """弹窗让 B 框或点。返回 [x0,y0,x1,y1] 或 [u,v]；B 取消返回 None。"""
    if os.name == "posix" and not os.environ.get("DISPLAY") and not os.environ.get("WAYLAND_DISPLAY"):
        raise ClickError("没有桌面（DISPLAY 没设），弹不出点选窗口")
    try:
        import cv2
    except ImportError as exc:
        raise ClickError("没有 OpenCV（cv2），弹不出点选窗口") from exc
    base = _load(image, annotated)
    H, W = base.shape[:2]
    st: Dict[str, Any] = {"p0": None, "p1": None, "drag": False, "pt": None}

    def clamp(x: int, y: int):
        return max(0, min(W - 1, x)), max(0, min(H - 1, y))

    def cb(ev, x, y, *_):
        x, y = clamp(x, y)
        if kind == "bbox":
            if ev == cv2.EVENT_LBUTTONDOWN:
                st.update(p0=(x, y), p1=(x, y), drag=True)
            elif ev == cv2.EVENT_MOUSEMOVE and st["drag"]:
                st["p1"] = (x, y)
            elif ev == cv2.EVENT_LBUTTONUP and st["drag"]:
                st.update(p1=(x, y), drag=False)
        elif ev == cv2.EVENT_LBUTTONDOWN:
            st["pt"] = (x, y)

    cv2.namedWindow(WINDOW, cv2.WINDOW_AUTOSIZE)
    cv2.setMouseCallback(WINDOW, cb)
    what = "drag a box around ONE block" if kind == "bbox" else "click the TOP-FACE CENTER of the block"
    try:
        while True:
            img = base.copy()
            cv2.putText(img, f"{what}; Enter=OK  Esc=cancel", (12, 28), cv2.FONT_HERSHEY_SIMPLEX, 0.8,
                        (0, 0, 0), 4, cv2.LINE_AA)
            cv2.putText(img, f"{what}; Enter=OK  Esc=cancel", (12, 28), cv2.FONT_HERSHEY_SIMPLEX, 0.8,
                        (255, 255, 255), 2, cv2.LINE_AA)
            if kind == "bbox" and st["p0"] and st["p1"]:
                cv2.rectangle(img, st["p0"], st["p1"], (0, 255, 0), 2)
            if kind == "uv" and st["pt"]:
                x, y = st["pt"]
                cv2.drawMarker(img, (x, y), (0, 255, 0), cv2.MARKER_CROSS, 24, 2)
            cv2.imshow(WINDOW, img)
            k = cv2.waitKey(30) & 0xFF
            try:
                closed = cv2.getWindowProperty(WINDOW, cv2.WND_PROP_VISIBLE) < 1
            except cv2.error:
                closed = True
            if closed or k in (27, ord("q")):
                return None
            if k in (13, 10, 32):
                if kind == "bbox" and st["p0"] and st["p1"]:
                    (x0, y0), (x1, y1) = st["p0"], st["p1"]
                    box = [float(min(x0, x1)), float(min(y0, y1)), float(max(x0, x1)), float(max(y0, y1))]
                    if box[2] - box[0] >= 4 and box[3] - box[1] >= 4:
                        return box
                if kind == "uv" and st["pt"]:
                    return [float(st["pt"][0]), float(st["pt"][1])]
    finally:
        try:
            cv2.destroyWindow(WINDOW)
            cv2.waitKey(1)
        except Exception:  # noqa: BLE001
            pass


# 测试时替换成假的点选函数
Clicker = Callable[[str, str, str, Optional[str]], Optional[List[float]]]
CLICKER: Clicker = cv2_click
