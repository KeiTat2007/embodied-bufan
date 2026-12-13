"""右臂肩 roll（22 号电机）向外微调：先定方向，再按 3/5/8/10° 逐档试。"""
import time

import numpy as np

from lite_grasp_agent import pipeline as P, perception, stack
from lite_calib_agent import core

brd = core.board()
dev = core.dev_for("right")
kin = perception.Kin(arm="right")

q0 = [float(v) for v in P.state()["right"]]
print(f"起始 q={np.round(q0, 3).tolist()}")
tip0, _ = kin.fk(q0)
print(f"起始指尖 world(mm)={np.round(np.asarray(tip0)*1000, 1).tolist()}")

# 方向判定：右臂向外 = 指尖 x 更负
for d in (0.09, -0.09):
    q = list(q0)
    q[1] += d
    t, _ = kin.fk(q)
    print(f"  shoulder_roll {d:+.2f} → 指尖 x={float(t[0])*1000:.0f} mm  "
          f"({'向外' if float(t[0]) < float(tip0[0]) else '向内'})")

OUT_SIGN = 1 if float(kin.fk([q0[0], q0[1] + 0.09] + q0[2:])[0][0]) < float(tip0[0]) else -1
print(f"向外方向 = shoulder_roll {'+' if OUT_SIGN > 0 else '-'}")


def shot():
    im = core.grab(dev, n=10)
    return -1 if im is None else len(core.calib().detect(im, brd)[1])


n0 = shot()
print(f"  当前: markers={n0}", flush=True)

results = []
for deg in (3, 5, 8, 10):
    d = OUT_SIGN * np.radians(deg)
    q = list(q0)
    q[1] += d
    lo, hi = -1.9199 + 0.08, 1.5708 - 0.08
    q[1] = float(min(max(q[1], lo), hi))
    q_now = [float(v) for v in P.state()["right"]]
    ck = stack.check_path(q_now, q, "right")
    if not ck["ok"]:
        print(f"  向外 {deg}°: 路径预检未过 {ck['bad'][:1]}")
        continue
    P.call({"cmd": "jpath", "arm": "right", "q": q, "dur": 4.0, "label": "roll_out"})
    time.sleep(3.0)
    t, _ = kin.fk([float(v) for v in P.state()["right"]])
    n = shot()
    print(f"  向外 {deg}°: shoulder_roll={q[1]:.3f}  指尖 x={float(t[0])*1000:.0f} mm  markers={n}",
          flush=True)
    results.append((n, deg, q))

if results:
    best = max(results, key=lambda r: r[0])
    q = best[2]
    q_now = [float(v) for v in P.state()["right"]]
    if max(abs(a - b) for a, b in zip(q_now, q)) > 0.02:
        P.call({"cmd": "jpath", "arm": "right", "q": q, "dur": 4.0, "label": "roll_best"})
        time.sleep(2.0)
    print(f"\n采用 向外 {best[1]}°（markers={best[0]}）")
print("当前 q=", [round(float(v), 3) for v in P.state()["right"]])
