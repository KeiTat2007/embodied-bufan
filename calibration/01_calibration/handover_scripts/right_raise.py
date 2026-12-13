"""右臂"往上调几度"：试几种抬法，以右腕相机实际 marker 数为准，选最好的留下。"""
import time

import numpy as np

from lite_grasp_agent import pipeline as P, perception, stack
from lite_calib_agent import core

brd = core.board()
dev = core.dev_for("right")
kin = perception.Kin(arm="right")

q0 = [float(v) for v in P.state()["right"]]
print(f"起始 q={np.round(q0, 3).tolist()}")


def shot():
    im = core.grab(dev, n=10)
    if im is None:
        return -1
    return len(core.calib().detect(im, brd)[1])


def try_pose(tag, q):
    q_now = [float(v) for v in P.state()["right"]]
    d = max(abs(a - b) for a, b in zip(q_now, q))
    if d > 0.02:
        ck = stack.check_path(q_now, q, "right")
        if not ck["ok"]:
            print(f"  {tag}: 路径预检未过 {ck['bad'][:1]}")
            return None
        P.call({"cmd": "jpath", "arm": "right", "q": q, "dur": max(4.0, d / 0.15),
                "label": "raise"})
        time.sleep(3.0)
    tip, _ = kin.fk([float(v) for v in P.state()["right"]])
    n = shot()
    print(f"  {tag}: tip z={float(tip[2])*1000:.0f} mm  markers={n}", flush=True)
    return n


n0 = shot()
print(f"  当前位置: tip z={float(kin.fk(q0)[0][2])*1000:.0f} mm  markers={n0}", flush=True)

cands = []
for tag, delta in (("肘 +0.08", [(3, 0.08)]),
                   ("肩 -0.08", [(0, -0.08)]),
                   ("肘 +0.08 肩 -0.08", [(3, 0.08), (0, -0.08)]),
                   ("肘 +0.15", [(3, 0.15)]),
                   ("肘 +0.15 肩 -0.08", [(3, 0.15), (0, -0.08)])):
    q = list(q0)
    for i, d in delta:
        q[i] += d
    n = try_pose(tag, q)
    if n is not None:
        cands.append((n, tag, q))
    if n is not None and n >= 25:
        break

if cands:
    best = max(cands, key=lambda c: c[0])
    if best[0] > n0:
        q = list(q0)
        for i, d in ({"肘 +0.08": [(3, 0.08)], "肩 -0.08": [(0, -0.08)],
                      "肘 +0.08 肩 -0.08": [(3, 0.08), (0, -0.08)],
                      "肘 +0.15": [(3, 0.15)],
                      "肘 +0.15 肩 -0.08": [(3, 0.15), (0, -0.08)]}[best[1]]):
            q[i] += d
        q_now = [float(v) for v in P.state()["right"]]
        if max(abs(a - b) for a, b in zip(q_now, q)) > 0.02:
            P.call({"cmd": "jpath", "arm": "right", "q": q, "dur": 5.0, "label": "raise_best"})
            time.sleep(2.0)
        print(f"\n采用 {best[1]}（markers={best[0]}）")
    else:
        print(f"\n没有比当前位置更好（当前 {n0}）")
print("当前 q=", [round(float(v), 3) for v in P.state()["right"]])
