"""标定前体检：两臂到基准位 + 头相机测板 + 两台腕相机各拍一张（marker 数 + 清晰度）。

只做温和运动（关节空间 jpath，带桌面禁区预检），不动板。
"""
import json
import time

import cv2
import numpy as np

from lite_grasp_agent import stack, pipeline as P
from lite_calib_agent import core

brd = core.board()
out = core.OUT / "precheck"
out.mkdir(parents=True, exist_ok=True)


def lap(im):
    return float(cv2.Laplacian(cv2.cvtColor(im, cv2.COLOR_BGR2GRAY), cv2.CV_64F).var())


# ---- 板（头相机）
T_wb, info = core.head_board_pose(brd, save_jpg=out / "head_board.jpg")
ids = sorted(int(k) for k in brd.layout.keys())
c_b = np.mean([np.asarray(brd.center_of(i), float) for i in ids], axis=0)
center_w = (T_wb @ np.r_[c_b, 1.0])[:3]
print(f"头相机板: {info['n_markers']} markers rms={info['rms_px']:.2f}px")
print(f"板心 world(mm) = {np.round(center_w * 1000, 1).tolist()}")
print(f"板法向 world    = {np.round(T_wb[:3,:3] @ np.array([0,0,1.0]), 3).tolist()}")

# ---- 两臂到基准位 + 腕相机
BASE = {"left": list(core.LEFT_DEMO), "right": list(stack.QDEMO["right"])}
rep = {}
for arm in ("left", "right"):
    q_now = [float(v) for v in P.state()[arm]]
    q1 = BASE[arm]
    d = max(abs(a - b) for a, b in zip(q_now, q1))
    ck = stack.check_path(q_now, q1, arm)
    info_arm = {"q0": [round(v, 4) for v in q_now], "delta": round(d, 4), "check_ok": ck["ok"]}
    if d > 0.05 and ck["ok"]:
        r = P.call({"cmd": "jpath", "arm": arm, "q": q1, "dur": max(10.0, d / 0.08),
                    "label": "health_base"})
        info_arm["jpath"] = {k: r.get(k) for k in ("error", "stable", "converged")}
        time.sleep(15.0)                      # 铁律 1：位姿变了停 15 s 再拍
    q_end = [float(v) for v in P.state()[arm]]
    info_arm["q_end"] = [round(v, 4) for v in q_end]
    info_arm["max_err"] = round(max(abs(a - b) for a, b in zip(q_end, q1)), 4)
    dev = core.dev_for(arm)
    im = core.grab(dev, n=12)
    if im is None:
        info_arm["grab"] = "失败"
    else:
        cc, ii = core.calib().detect(im, brd)
        info_arm["markers"] = len(ii)
        info_arm["sharpness"] = round(lap(im), 1)
        cv2.imwrite(str(out / f"{arm}_base.jpg"), im)
    rep[arm] = info_arm
    print(f"[{arm}] max_err={info_arm['max_err']} markers={info_arm.get('markers')} "
          f"清晰度={info_arm.get('sharpness')} check_ok={info_arm['check_ok']}", flush=True)

json.dump({"board_center_w": center_w.tolist(), "head": {k: v for k, v in info.items() if k != "ids"},
           "arms": rep}, open(out / "health.json", "w"), indent=1, ensure_ascii=False)
print("已写", out / "health.json")
