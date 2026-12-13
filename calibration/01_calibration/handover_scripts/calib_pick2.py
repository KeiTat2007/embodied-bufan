"""合并多次采集的 result.json（左臂/右臂可能分两次采），评估 skill §5 判据，
并写一份 best_method 指定的 apply 源文件。

用法: python3 /tmp/calib_pick2.py <result_left.json> <result_right.json> [PARK|TSAI|HORAUD]
"""
import json
import sys

import numpy as np

from lite_calib_agent import core

CONSENSUS = ("TSAI", "PARK", "HORAUD")
paths = [p for p in sys.argv[1:] if p.endswith(".json")]
want = next((a for a in sys.argv[1:] if not a.endswith(".json")), "PARK")

merged = {"result": {}, "views": {}, "head_Twb_urdf": None}
for p in paths:
    d = core.load_json(p)
    print(f"源: {p}")
    for arm, rec in (d.get("result") or {}).items():
        if rec.get("ok"):
            merged["result"][arm] = rec
    for arm, vs in (d.get("views") or {}).items():
        merged["views"][arm] = vs
    if merged["head_Twb_urdf"] is None and d.get("head_Twb_urdf"):
        merged["head_Twb_urdf"] = d["head_Twb_urdf"]

board_t = {}
for arm in ("left", "right"):
    rec = merged["result"].get(arm)
    if not rec:
        print(f"\n[{arm}] 无可用结果")
        continue
    print(f"\n[{arm}] views={rec.get('views')}  内参 rms={rec.get('calib_rms_px'):.3f} px  "
          f"PnP 中位={rec.get('pnp_rms_median_px'):.2f} px  （判据 <3 px / <1.5 px）")
    K = np.array(rec["K"], float)
    print(f"  K: fx={K[0,0]:.2f} fy={K[1,1]:.2f} cx={K[0,2]:.1f} cy={K[1,2]:.1f}")
    ms = rec.get("methods") or {}
    for name, m in ms.items():
        if "error" in m:
            print(f"  {name:10s} 失败 {m['error']}")
            continue
        dh = (m.get("delta_head_mm") or {}).get("norm", float("nan"))
        print(f"  {name:10s} xyz={np.round(m['xyz_m'], 4).tolist()} "
              f"rpy={np.round(m['rpy_deg'], 1).tolist()} "
              f"散布中位 {m['spread_mm']['median']:5.1f} mm  头机δ {dh:5.1f} mm")
    ok_ms = {n: np.array(ms[n]["xyz_m"], float) for n in CONSENSUS if n in ms and "xyz_m" in ms[n]}
    if len(ok_ms) == 3:
        names = list(ok_ms)
        worst = max(float(np.linalg.norm(ok_ms[a] - ok_ms[b]))
                    for i, a in enumerate(names) for b in names[i + 1:])
        print(f"  TSAI/PARK/HORAUD 平移互差最大 {worst*1000:.2f} mm（判据 < 3 mm）")
    if "PARK" in ms and "board_t" in ms["PARK"]:
        board_t[arm] = np.array(ms["PARK"]["board_t"], float)
    if want in ms and "X" in ms[want]:
        rec["best_method"] = want
        print(f"  → 选用 {want}")
    else:
        print(f"  !! 没有 {want} 的结果，保留自动选出的 {rec.get('best_method')}")

if len(board_t) == 2:
    gap = float(np.linalg.norm(board_t["left"] - board_t["right"])) * 1000
    print(f"\n两臂反算板世界位置互差 {gap:.1f} mm（判据 < 50 mm）")

dst = core.OUT / "apply_source.json"
core.save_json(dst, merged)
print(f"\n已写 {dst}")
