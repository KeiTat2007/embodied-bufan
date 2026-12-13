"""eye-in-hand 正式采集（铁律 1：每个姿态停 15 s 再拍，YUV 1280x720）。

姿态表优先级：
  1) survey/<arm>_table.json（普查挑过幅度的表）
  2) survey/right_scan.json 的最佳位姿作为基准 + 标准 16 姿态增量（右臂）
  3) core.poses() 标准表
所有姿态都按 URDF 限位夹取（留 0.08 rad 余量），避免把电机推到限位。

用法: python3 /tmp/calib_capture.py left,right
"""
import json
import sys
import xml.etree.ElementTree as ET

from lite_grasp_agent import paths as _paths, stack as _stack
from lite_calib_agent import core, capture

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


def clamp(arm, q):
    out = []
    for name, v in zip(ORDER, q):
        lo, hi = LIM[f"{arm}_{name}"]
        out.append(float(min(max(v, lo + MARGIN), hi - MARGIN)))
    return out


SINGLE = [(0, 0.25), (0, -0.25), (1, 0.18), (1, -0.18), (3, 0.25), (3, -0.25),
          (4, 0.35), (4, -0.35), (5, 0.30), (5, -0.30), (6, 0.30), (6, -0.30)]
COMBO = [(0, 4, 0.15, 0.30), (1, 5, 0.12, 0.25), (3, 6, 0.18, 0.25)]
SURVEY = core.OUT / "survey"


def poses_from_base(arm, base):
    sgn = 1 if arm == "left" else -1
    out = [("base", clamp(arm, list(base)))]
    for idx, d in SINGLE:
        q = list(base)
        q[idx] += d * sgn
        out.append((f"q{idx + 1}{d:+.2f}", clamp(arm, q)))
    for a, b, da, db in COMBO:
        q = list(base)
        q[a] += da * sgn
        q[b] += db * sgn
        out.append((f"q{a + 1}+q{b + 1}", clamp(arm, q)))
    return out


_stock = core.poses


def poses(arm):
    tbl = SURVEY / f"{arm}_table.json"
    if tbl.exists():
        d = json.load(open(tbl))
        return [(t["tag"], clamp(arm, t["q"])) for t in d["table"]]
    scan = SURVEY / "right_scan.json"
    if arm == "right" and scan.exists():
        base = json.load(open(scan))["q"]
        return poses_from_base(arm, base)
    return [(tag, clamp(arm, q)) for tag, q in _stock(arm)]


core.poses = poses
arms = sys.argv[1].split(",") if len(sys.argv) > 1 else ["left", "right"]
for a in arms:
    print(f"{a}: {len(poses(a))} 个姿态", flush=True)

r = capture.run({
    "arms": arms,
    "confirm_motion": True,
    "settle_s": 15,
    "min_views": 6,
    "save_images": True,
    "goto_timeout_s": 60,
})
print(json.dumps(r, ensure_ascii=False, indent=1))
