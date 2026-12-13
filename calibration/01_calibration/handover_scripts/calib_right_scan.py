"""右臂观察姿态：逐关节贪心扫描（评估图只用来数 marker，不等 15 s）。

幅度和限位余量都收紧，避免把关节推到限位（上一轮右臂电机就是这么过载的）。
选定的姿态用于正式采集时，仍按铁律停 15 s 再拍。
"""
import json
import time
import xml.etree.ElementTree as ET

import cv2
import numpy as np

from lite_grasp_agent import stack, pipeline as P, paths as _paths
from lite_calib_agent import core

ARM = "right"
brd = core.board()
dev = core.dev_for(ARM)
OUT = core.OUT / "survey"
OUT.mkdir(parents=True, exist_ok=True)

ORDER = ["shoulder_pitch", "shoulder_roll", "shoulder_yaw", "elbow_pitch",
         "wrist_yaw", "wrist_roll", "wrist_pitch"]
MARGIN = 0.08
_root = ET.parse(_paths.urdf_path()).getroot()
LIM = {}
for _j in _root.findall("joint"):
    _n = _j.get("name") or ""
    _e = _j.find("limit")
    if _e is not None and _n.startswith(f"{ARM}_"):
        LIM[_n] = (float(_e.get("lower")), float(_e.get("upper")))

SCAN = [
    (6, [-0.25, 0.25, -0.15, 0.15]),     # wrist_pitch：先把相机俯下来
    (5, [-0.25, 0.25]),                  # wrist_roll
    (4, [-0.30, 0.30]),                  # wrist_yaw
    (3, [-0.25, 0.25]),                  # elbow_pitch
    (0, [-0.20, 0.20]),                  # shoulder_pitch
    (1, [-0.20, 0.20]),                  # shoulder_roll
    (6, [-0.12, 0.12]),                  # wrist_pitch 再细调
]


def clamp(q):
    out = []
    for name, v in zip(ORDER, q):
        lo, hi = LIM[f"{ARM}_{name}"]
        out.append(float(min(max(v, lo + MARGIN), hi - MARGIN)))
    return out


def lap(im):
    return float(cv2.Laplacian(cv2.cvtColor(im, cv2.COLOR_BGR2GRAY), cv2.CV_64F).var())


def evaluate(q, dur=3.5, settle=2.5):
    q_now = [float(v) for v in P.state()[ARM]]
    if max(abs(a - b) for a, b in zip(q_now, q)) > 0.02:
        if not stack.check_path(q_now, q, ARM)["ok"]:
            return None
        P.call({"cmd": "jpath", "arm": ARM, "q": q, "dur": dur, "label": "scan"})
        time.sleep(settle)
    im = core.grab(dev, n=8)
    if im is None:
        return None
    cc, ii = core.calib().detect(im, brd)
    n = len(ii)
    cov = 0.0
    if n:
        pts = np.vstack([c.reshape(4, 2) for c in cc])
        span = pts.max(axis=0) - pts.min(axis=0)
        cov = float(np.mean(span / np.array([im.shape[1], im.shape[0]])))
    return {"n": n, "cov": round(cov, 3), "sharp": round(lap(im), 1), "img": im}


best = clamp([float(v) for v in P.state()[ARM]])
r0 = evaluate(best, dur=1.0, settle=0.5)
if r0 is None:
    raise SystemExit("起始位姿预检未过")
best_score = (r0["n"], r0["cov"])
print(f"起点 markers={r0['n']} cov={r0['cov']} 清晰度={r0['sharp']}", flush=True)
cv2.imwrite(str(OUT / "right_scan_start.jpg"), r0["img"])

for idx, deltas in SCAN:
    for d in deltas:
        q = list(best)
        q[idx] += d
        q = clamp(q)
        if max(abs(a - b) for a, b in zip(q, best)) < 1e-3:
            continue
        r = evaluate(q)
        if r is None:
            print(f"  {ORDER[idx]}{d:+.2f}: 预检未过/取图失败", flush=True)
            continue
        flag = ""
        if (r["n"], r["cov"]) > best_score:
            best, best_score = q, (r["n"], r["cov"])
            flag = "  ← 采用"
            cv2.imwrite(str(OUT / "right_scan_best.jpg"), r["img"])
        print(f"  {ORDER[idx]}{d:+.2f}: markers={r['n']:2d} cov={r['cov']:.2f} "
              f"清晰度={r['sharp']:.0f}{flag}", flush=True)

q_now = [float(v) for v in P.state()[ARM]]
print(f"\n最佳位姿 {np.round(best, 4).tolist()}  markers/cov = {best_score}")
print(f"当前实测 {np.round(q_now, 4).tolist()}")
json.dump({"q": best, "score": list(best_score), "q_now": q_now},
          open(OUT / "right_scan.json", "w"), indent=1)
