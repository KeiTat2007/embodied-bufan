"""calib_solve：用已采观测离线重解（焦距自由 + 固定 fx 扫掠对比），不动机械臂。

skill §5：焦距自由与固定 fx 两种口径都要跑一遍做对比，选内参 RMS 与板散布都合理的那套。
输出 solved.json（含 fx_sweep 表）。
"""
import json
import sys

from lite_calib_agent import solve, core

center = float(sys.argv[1]) if len(sys.argv) > 1 else 540.0
r = solve.run({
    "arms": ["left", "right"],
    "result_json": str(core.OUT / "result.json"),
    "sweep": True,
    "sweep_center": center,
    "sweep_pct": 8.0,
})
print("ok:", r.get("ok"), "→", r.get("solved_json"))
for arm, rec in (r.get("arms") or {}).items():
    if not rec.get("ok"):
        print(f"[{arm}] {rec.get('error')}")
        continue
    print(f"\n[{arm}] 自由焦距: 内参 rms={rec['calib_rms_px']:.3f} px  "
          f"PnP 中位={rec.get('pnp_rms_median_px')}  最佳方法={rec.get('best_method')}")
    print("  fx 扫掠（固定主点）:")
    for row in rec.get("fx_sweep", []):
        if "error" in row:
            print(f"    fx={row['fx']}: {row['error']}")
        else:
            print(f"    fx={row['fx']:7.2f}  rms={row['calib_rms_px']:6.3f} px  "
                  f"PnP={row['pnp_median_px']}  散布中位={row['spread_median_mm']:6.1f} mm  "
                  f"头机δ={row['delta_head_mm']:6.1f} mm")
