"""模拟里的相机：包在 harness.simflow 外面，给 detect（不带框）、demo、pre 渲染出真的像素图（.npy），
让 fastbuild 在模拟里也走颜色分割这条路，而不是由模拟器直接给框和像素点。

    python -m fastbuild.simcam --world <sim_world.json> <步骤> [参数...]

- 命令行、状态文件、退出码、流程闸门全部交给 harness.simflow，不改它。
- 头部图：和 harness.simflow.project() 一样的俯视线性映射（1200 px/m），积木画成顶面 + 下方一条暗的侧面。
- 腕部图：以"估计的目标位置"为中心的俯视图（WRIST_K px/m）：demo 位用头部相机的估计（有偏差），
  pre 位用 tri 的结果（准）。所以投影预估点就是图像中心，真目标偏离中心的量就是估计误差。
  图底部画两根深色手指（碰到图像边缘），用来测"碰边的不算目标"。
- tri 的像素点：harness.simflow 只认图像中心附近；这里先按渲染的几何判断点有没有落在目标顶面上，
  落在上面就换成中心点交给它，没落上就换成远处的点让它判失败。
"""
from __future__ import annotations

import json
import math
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

from harness import simflow

W, H = simflow.IMAGE_SIZE
WRIST_K = 3000.0
RGB = {"white": (235, 235, 230), "yellow": (230, 200, 40), "red": (200, 35, 35), "green": (40, 150, 70),
       "black": (30, 30, 32)}
TABLE = (170, 140, 105)
FINGER = (38, 38, 40)


def _canvas(seed: int) -> np.ndarray:
    y = np.linspace(0, 1, H, dtype=np.float32)[:, None, None]
    base = np.array(TABLE, np.float32)[None, None, :] * (0.9 + 0.15 * (1 - y))
    img = np.broadcast_to(base, (H, W, 3)).copy()
    rng = np.random.default_rng(seed)
    img += rng.normal(0, 3, img.shape).astype(np.float32)
    return img


def _fill_poly(img: np.ndarray, poly: Sequence[Tuple[float, float]], rgb: Sequence[float]) -> None:
    xs = [p[0] for p in poly]
    ys = [p[1] for p in poly]
    x0, x1 = max(0, int(math.floor(min(xs)))), min(W - 1, int(math.ceil(max(xs))))
    y0, y1 = max(0, int(math.floor(min(ys)))), min(H - 1, int(math.ceil(max(ys))))
    if x0 > x1 or y0 > y1:
        return
    gy, gx = np.mgrid[y0:y1 + 1, x0:x1 + 1]
    px, py = gx + 0.5, gy + 0.5
    n = len(poly)
    area2 = sum(poly[i][0] * poly[(i + 1) % n][1] - poly[(i + 1) % n][0] * poly[i][1] for i in range(n))
    sgn = 1.0 if area2 > 0 else -1.0          # 凸多边形：点在每条边的同一侧就在里面
    inside = np.ones_like(px, bool)
    for i in range(n):
        ax, ay = poly[i]
        bx, by = poly[(i + 1) % n]
        inside &= ((bx - ax) * (py - ay) - (by - ay) * (px - ax)) * sgn >= 0
    img[y0:y1 + 1, x0:x1 + 1][inside] = rgb


def _square(u: float, v: float, half: float, yaw_deg: float) -> List[Tuple[float, float]]:
    a = math.radians(yaw_deg)
    c, s = math.cos(a), math.sin(a)
    return [(u + dx * c - dy * s, v + dx * s + dy * c) for dx, dy in ((-half, -half), (half, -half), (half, half), (-half, half))]


def _finish(img: np.ndarray) -> np.ndarray:
    return np.clip(img, 0, 255).astype(np.uint8)


def render_head(world: Dict[str, Any], seed: int = 0) -> np.ndarray:
    img = _canvas(seed)
    k = world["camera"]["px_per_m"]
    half = world["edge_m"] * k / 2
    for b in sorted(world["blocks"], key=lambda b: b["z"]):
        if b["key"] == world.get("held"):
            continue
        u, v = simflow.project(world, b["x"], b["y"])
        sq = _square(u, v, half, b.get("yaw", 0.0))
        col = np.array(RGB[b["color"]], np.float32)
        front = [sq[3], sq[2], (sq[2][0], sq[2][1] + half), (sq[3][0], sq[3][1] + half)]
        _fill_poly(img, front, col * 0.62)
        _fill_poly(img, sq, col)
    return _finish(img)


def render_wrist(world: Dict[str, Any], center_xy: Sequence[float], seed: int = 0) -> np.ndarray:
    img = _canvas(seed)
    half = world["edge_m"] * WRIST_K / 2
    cx, cy = center_xy
    for b in sorted(world["blocks"], key=lambda b: b["z"]):
        if b["key"] == world.get("held"):
            continue
        u, v = W / 2 + (b["x"] - cx) * WRIST_K, H / 2 + (b["y"] - cy) * WRIST_K
        if -3 * half < u < W + 3 * half and -3 * half < v < H + 3 * half:
            _fill_poly(img, _square(u, v, half, b.get("yaw", 0.0)), np.array(RGB[b["color"]], np.float32))
    for x0 in (W / 2 - 230, W / 2 + 150):                 # 两根手指，从图像底边伸进来
        _fill_poly(img, [(x0, H - 110), (x0 + 80, H - 110), (x0 + 80, H + 2), (x0, H + 2)], FINGER)
    return _finish(img)


def wrist_uv_of(meta: Dict[str, Any], x: float, y: float) -> Tuple[float, float]:
    cx, cy = meta["center_xy"]
    return W / 2 + (x - cx) * meta["k"], H / 2 + (y - cy) * meta["k"]


def _save(dirp: Path, name: str, img: np.ndarray, meta: Dict[str, Any]) -> str:
    dirp.mkdir(parents=True, exist_ok=True)
    p = dirp / f"{name}.npy"
    np.save(str(p), img)
    (dirp / f"{name}.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    return str(p)


def _state(wpath: Path) -> Dict[str, Any]:
    try:
        return json.loads((wpath.parent / ".grab_state.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) < 3 or args[0] != "--world":
        print(json.dumps({"error": "用法：python -m fastbuild.simcam --world <sim_world.json> <步骤> [参数...]"}))
        return 2
    wpath = Path(args[1])
    phase, rest = args[2], args[3:]
    imgdir = wpath.parent / "sim_images"
    if phase == "tri" and rest:
        meta_p = imgdir / "fast_demo_last.json"
        world = simflow.load_world(wpath)
        st = _state(wpath)
        key = (st.get("target") or {}).get("key")
        blk = next((b for b in world["blocks"] if b["key"] == key), None)
        ok = False
        if meta_p.is_file() and blk is not None:
            meta = json.loads(meta_p.read_text(encoding="utf-8"))
            try:
                uv = json.loads(rest[0])
                tu, tv = wrist_uv_of(meta, blk["x"], blk["y"])
                ok = math.hypot(float(uv[0]) - tu, float(uv[1]) - tv) <= world["edge_m"] * meta["k"] / 2
            except (ValueError, TypeError, IndexError):
                ok = False
        rest = [json.dumps(list(simflow.WRIST_CENTER) if ok else [0.0, 0.0]), *rest[1:]]
    if phase == "grasp" and rest:
        # 抓取的像素点也按 pre 位渲染的几何核对：落在目标顶面上才真的抓到它；点在同色邻块或空白处，
        # 就让这次 grasp 空夹（不能让视觉选错的点在模拟里也"抓成功"、被 PASS 掩盖）
        world = simflow.load_world(wpath)
        st = _state(wpath)
        key = (st.get("target") or {}).get("key")
        blk = next((b for b in world["blocks"] if b["key"] == key), None)
        meta_p = imgdir / "fast_pre_last.json"
        on = False
        if meta_p.is_file() and blk is not None:
            meta = json.loads(meta_p.read_text(encoding="utf-8"))
            try:
                uv = json.loads(rest[0])
                tu, tv = wrist_uv_of(meta, blk["x"], blk["y"])
                on = math.hypot(float(uv[0]) - tu, float(uv[1]) - tv) <= world["edge_m"] * meta["k"] / 2
            except (ValueError, TypeError, IndexError):
                on = False
        if not on:
            nth = world["calls"].get("grasp", 0) + 1
            world.setdefault("faults", []).append({"phase": "grasp", "nth": nth, "effect": "empty",
                                                   "why": "grasp 像素点不在目标顶面上"})
            world.setdefault("log", []).append({"event": "grasp_px_off_target", "uv": rest[0], "key": key})
            simflow.save_world(wpath, world)
    code = simflow.main(["--world", str(wpath), phase, *rest])
    if code != 0:
        return code
    world = simflow.load_world(wpath)
    st = _state(wpath)
    flow = st.get("flow") or {}
    rp = world.get("fast_replan")
    if phase == "tri" and isinstance(rp, dict) and flow.get("step") == "tri" and flow.get("ok"):
        # 模拟官方 tri 后重选臂和抓法（choose_arm_strategy）：world 里写 {"arm": ..., "strategy": ...}
        st["arm"] = rp.get("arm", st.get("arm"))
        st["strategy"] = rp.get("strategy", st.get("strategy"))
        st["replan"] = {"ok": True, "best": {"arm": st["arm"], "strategy": st["strategy"]}}
        (wpath.parent / ".grab_state.json").write_text(json.dumps(st, ensure_ascii=False), encoding="utf-8")
        print(json.dumps({"replan_after_tri": st["replan"]}, ensure_ascii=False), flush=True)
    seed = int(world.get("seed", 1)) * 100 + sum(world.get("calls", {}).values())
    if phase == "detect" and len(rest) == 1 and world.get("stack_up"):
        p = _save(imgdir, f"fast_head_{rest[0]}", render_head(world, seed), {"kind": "head", "k": world["camera"]["px_per_m"]})
        print(json.dumps({"image": p, "sim_render": "head"}), flush=True)
    elif phase == "detect" and len(rest) >= 2 and world.get("fast_head_change_m"):
        # 模拟"官方带框 detect 重拍了一帧、场景已经变了"：按同一个文件名重新渲染，积木整体挪一下
        dx, dy = world["fast_head_change_m"]
        moved = dict(world, blocks=[dict(b, x=b["x"] + dx, y=b["y"] + dy) for b in world["blocks"]])
        _save(imgdir, f"fast_head_{rest[0]}", render_head(moved, seed), {"kind": "head", "k": world["camera"]["px_per_m"]})
    elif phase in ("demo", "pre") and flow.get("step") == phase and flow.get("ok"):
        cw = (st.get("target") or {}).get("center_world")
        if isinstance(cw, list) and len(cw) >= 2:
            meta = {"kind": "wrist", "phase": phase, "center_xy": [float(cw[0]), float(cw[1])], "k": WRIST_K,
                    "expected_uv": [W / 2, H / 2]}
            n = world.get("calls", {}).get(phase, 0)
            p = _save(imgdir, f"fast_{phase}_{n}", render_wrist(world, meta["center_xy"], seed), meta)
            (imgdir / f"fast_{phase}_last.json").write_text(json.dumps(meta), encoding="utf-8")
            print(json.dumps({"image": p, "sim_render": phase}), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
