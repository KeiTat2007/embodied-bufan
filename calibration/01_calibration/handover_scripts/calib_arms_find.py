"""两臂观察位姿搜索（world 标定用）：基于已标定的手眼外参，模型筛选 + 实测。

板当前位置用头相机测出；相机位姿 = FK(腕) · X(手眼，已标定)。
候选要满足：相机在板上方俯视、板心接近画面中心、距离 0.3~0.75 m、不撞板/箱。
"""
import json
import time
import xml.etree.ElementTree as ET

import cv2
import numpy as np

from lite_grasp_agent import stack, perception, pipeline as P, paths as _paths
from lite_calib_agent import core

brd = core.board()
OUT = core.OUT / "world" / "arms"
OUT.mkdir(parents=True, exist_ok=True)

ORDER = ["shoulder_pitch", "shoulder_roll", "shoulder_yaw", "elbow_pitch",
         "wrist_yaw", "wrist_roll", "wrist_pitch"]
MARGIN = 0.08
_root = ET.parse(_paths.urdf_path()).getroot()
LIM = {}
for _j in _root.findall("joint"):
    _n = _j.get("name") or ""
    _e = _j.find("limit")
    if _e is not None and _n.startswith(("left_", "right_")):
        LIM[_n] = (float(_e.get("lower")), float(_e.get("upper")))

# ---- 板（头相机）
T_wb, info = core.head_board_pose(brd, save_jpg=OUT / "head_board.jpg")
ids = sorted(int(k) for k in brd.layout.keys())
c_b = np.mean([np.asarray(brd.center_of(i), float) for i in ids], axis=0)
board_c = (T_wb @ np.r_[c_b, 1.0])[:3]
n_w = T_wb[:3, :3] @ np.array([0.0, 0.0, 1.0])
_, th = perception.head_extrinsics()
if float(np.dot(th - board_c, n_w)) < 0:
    n_w = -n_w
print(f"头相机板: {info['n_markers']} markers rms={info['rms_px']:.2f}px")
print(f"板心 world(mm)={np.round(board_c*1000,1).tolist()}  法向={np.round(n_w,3).tolist()}", flush=True)

# 板/箱占用区（用于防撞）：板面外扩 60 mm，向下 0.45 m
bx = T_wb[:3, :3] @ np.array([1.0, 0, 0])
by = T_wb[:3, :3] @ np.array([0, 1.0, 0])
half_x, half_y = 0.06 + 0.19, 0.06 + 0.15       # 板半宽 180/半高 135 + 余量


def hits_box(p):
    d = p - board_c
    if abs(float(np.dot(d, bx))) > half_x or abs(float(np.dot(d, by))) > half_y:
        return False
    return -0.45 < float(np.dot(d, n_w)) < 0.04


cfg = core.load_json(core.HAND_EYE_JSON)
X = {}
for arm in ("left", "right"):
    node = cfg[arm]
    X[arm] = core.T_of(core.calib().rpy_to_R(node["rpy_rad"]), node["translation_m"])

SUF = ("elbow_pitch_link", "wrist_pitch_link", "gripper_tip_middle_link")
rng = np.random.default_rng(5)


def search(arm, n_keep=6):
    lo = np.array([LIM[f"{arm}_{n}"][0] + MARGIN for n in ORDER])
    hi = np.array([LIM[f"{arm}_{n}"][1] - MARGIN for n in ORDER])
    kin = perception.Kin(arm=arm)
    cur = np.array([float(v) for v in P.state()[arm]], float)
    found = []
    for _ in range(40000):
        if rng.random() < 0.5:
            q = rng.uniform(lo, hi)
        else:
            q = np.clip(cur + rng.normal(0, 0.45, 7), lo, hi)
        tw, Rw = kin.fk(q, f"{arm}_wrist_pitch_link")
        T_wc = core.T_of(Rw, tw) @ X[arm]
        cam = T_wc[:3, 3]
        v = cam - board_c
        dist = float(np.linalg.norm(v))
        if dist < 0.25 or dist > 0.95:
            continue
        cosang = float(np.dot(v, n_w) / dist)
        if cosang < 0.55:                      # 放宽：视线与板法向夹角 < 57°
            continue
        pc = (np.linalg.inv(T_wc) @ np.r_[board_c, 1.0])[:3]
        if pc[2] <= 0.2:
            continue
        if abs(pc[0] / pc[2]) > 0.55 or abs(pc[1] / pc[2]) > 0.38:
            continue
        bad = False
        for suf in SUF:
            p, _ = kin.fk(q, f"{arm}_{suf}")
            if hits_box(np.asarray(p, float)):
                bad = True
                break
        if bad or stack._box_hits(list(q), arm):
            continue
        score = cosang * 2.0 - abs(pc[0] / pc[2]) - abs(pc[1] / pc[2]) - abs(dist - 0.45)
        found.append((float(score), [round(float(x), 4) for x in q]))
    found.sort(key=lambda r: -r[0])
    keep = []
    for s, q in found:
        if all(max(abs(a - b) for a, b in zip(q, p[1])) > 0.18 for p in keep):
            keep.append((s, q))
        if len(keep) >= n_keep:
            break
    return keep


def measure(arm, q):
    q_now = [float(v) for v in P.state()[arm]]
    d = max(abs(a - b) for a, b in zip(q_now, q))
    if d > 0.02:
        if not stack.check_path(q_now, q, arm)["ok"]:
            return None
        P.call({"cmd": "jpath", "arm": arm, "q": q, "dur": max(4.0, d / 0.2), "label": "armfind"})
        time.sleep(2.5)
    im = core.grab(core.dev_for(arm), n=8)
    if im is None:
        return None
    cc, ii = core.calib().detect(im, brd)
    return len(ii), im


report = {}
for arm in ("left", "right"):
    cands = search(arm)
    print(f"\n[{arm}] 模型候选 {len(cands)} 个", flush=True)
    best = None
    for s, q in cands:
        r = measure(arm, q)
        if r is None:
            print(f"  score={s:.3f} 预检/取图失败", flush=True)
            continue
        n, im = r
        print(f"  score={s:.3f} markers={n:2d} q={q}", flush=True)
        if best is None or n > best[0]:
            best = (n, q)
            cv2.imwrite(str(OUT / f"{arm}_best.jpg"), im)
    report[arm] = {"best_n": best[0] if best else 0, "best_q": best[1] if best else None,
                   "tried": len(cands)}
    print(f"[{arm}] 最佳 markers={report[arm]['best_n']} q={report[arm]['best_q']}", flush=True)

json.dump(report, open(OUT / "arms_find.json", "w"), indent=1, ensure_ascii=False)
print("\n已写", OUT / "arms_find.json")
