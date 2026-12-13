"""右臂姿态普查：围绕给定基准位，对候选姿态逐个试 3 档幅度，
挑"仍能看到板（markers ≥ 15）的最大幅度"，生成正式采集用的姿态表。

评估图只用来数 marker（不等 15 s）；正式采集时每个姿态仍按铁律停 15 s 再拍。
为避免把关节推到限位（上一轮右臂电机就是这么过载的），幅度和限位余量都收紧。

用法: python3 /tmp/calib_survey.py <arm> <q1,q2,...,q7>
"""
import json
import sys
import time
import xml.etree.ElementTree as ET

import cv2
import numpy as np

from lite_grasp_agent import stack, pipeline as P, paths as _paths
from lite_calib_agent import core

ARM = sys.argv[1]
base = [float(v) for v in sys.argv[2].split(",")]
SGN = 1 if ARM == "left" else -1

SINGLE = [(0, 0.25), (0, -0.25), (1, 0.18), (1, -0.18), (3, 0.25), (3, -0.25),
          (4, 0.35), (4, -0.35), (5, 0.30), (5, -0.30), (6, 0.30), (6, -0.30)]
COMBO = [(0, 4, 0.15, 0.30), (1, 5, 0.12, 0.25), (3, 6, 0.18, 0.25)]
SCALES = (1.0, 0.6, 0.3)
MARGIN = 0.08          # 离 URDF 限位的最小余量

ORDER = ["shoulder_pitch", "shoulder_roll", "shoulder_yaw", "elbow_pitch",
         "wrist_yaw", "wrist_roll", "wrist_pitch"]
_root = ET.parse(_paths.urdf_path()).getroot()
LIM = {}
for _j in _root.findall("joint"):
    _n = _j.get("name") or ""
    _e = _j.find("limit")
    if _e is not None and _n.startswith(f"{ARM}_"):
        LIM[_n] = (float(_e.get("lower")), float(_e.get("upper")))


def clamp(q):
    out = []
    for name, v in zip(ORDER, q):
        lo, hi = LIM[f"{ARM}_{name}"]
        out.append(float(min(max(v, lo + MARGIN), hi - MARGIN)))
    return out


def make_q(delta, sc):
    """delta = [(idx, d), ...]；返回 base + delta*SGN*sc，再夹到限位内。"""
    q = list(base)
    for idx, d in delta:
        q[idx] += d * SGN * sc
    return clamp(q)


brd = core.board()
dev = core.dev_for(ARM)
OUT = core.OUT / "survey"
OUT.mkdir(parents=True, exist_ok=True)


def evaluate(q, dur=3.0, settle=2.5):
    q_now = [float(v) for v in P.state()[ARM]]
    if max(abs(a - b) for a, b in zip(q_now, q)) > 0.02:
        if not stack.check_path(q_now, q, ARM)["ok"]:
            return None
        P.call({"cmd": "jpath", "arm": ARM, "q": q, "dur": dur, "label": "survey"})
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
    return {"n": n, "cov": round(cov, 3), "img": im}


cands = [("base", [])]
for idx, d in SINGLE:
    cands.append((f"q{idx + 1}{d:+.2f}", [(idx, d)]))
for a, b, da, db in COMBO:
    cands.append((f"q{a + 1}+q{b + 1}", [(a, da), (b, db)]))

table = []
for tag, delta in cands:
    best = None
    for sc in SCALES:
        q = make_q(delta, sc)
        r = evaluate(q)
        if r is None:
            print(f"  {tag} x{sc}: 预检未过/取图失败", flush=True)
            continue
        print(f"  {tag} x{sc}: markers={r['n']:2d} cov={r['cov']:.2f}", flush=True)
        if r["n"] >= 15:
            best = {"tag": tag, "q": [round(v, 5) for v in q], "n": r["n"],
                    "cov": r["cov"], "scale": sc}
            cv2.imwrite(str(OUT / f"{ARM}_{tag}.jpg"), r["img"])
            break
    if best:
        table.append(best)

print(f"\n可用姿态 {len(table)} 个（判据 markers ≥ 15）")
for t in table:
    print(f"  {t['tag']:10s} scale={t['scale']} markers={t['n']} cov={t['cov']}")
json.dump({"arm": ARM, "base": base, "table": table},
          open(OUT / f"{ARM}_table.json", "w"), indent=1, ensure_ascii=False)
print("已写", OUT / f"{ARM}_table.json")
