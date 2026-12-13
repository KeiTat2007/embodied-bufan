"""world 标定（续采）：沿用 dsh_calib_4 已有的 4 组，再采满 10 组。

用新 skill 包（~/bisia/skills/lite-camera-calibration）的 world_calib.py 的全部
判定与取图逻辑，只把：
  1) placements 预置为已有的 4 组；
  2) 两臂观察位姿换成普查挑出的姿态表（stock 的 pipeline.QDEMO 右臂看不到板）。
输出到 LITE_WORLD_OUT（默认 ~/.calib/dsh_calib_5/world），逐组增量落盘。
"""
import importlib.util
import json
import os
import shutil
import sys
import time
from pathlib import Path

import cv2
import numpy as np

SKILL = "$HOME/bisia/skills/lite-camera-calibration"
sys.path.insert(0, f"{SKILL}/scripts")
os.environ.setdefault("LITE_WORLD_OUT", os.path.expanduser("~/.calib/dsh_calib_5/world"))

spec = importlib.util.spec_from_file_location("world_calib", f"{SKILL}/scripts/world_calib.py")
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)

from lite_calib_agent import core                      # noqa: E402
from lite_grasp_agent import calib, perception, pipeline as P  # noqa: E402

OUT = mod.OUT
OLD_DIR = Path(os.path.expanduser("~/.calib/dsh_calib_4/world"))
OLD = json.loads((OLD_DIR / "world_calib.json").read_text())
placements = list(OLD.get("placements") or [])
print(f"沿用已有 {len(placements)} 组（{OLD_DIR}）", flush=True)

# 观察位姿：普查挑出的姿态表（板平放在桌面中央时两臂各 16 个姿态都能看到板）
SURVEY = Path(os.path.expanduser("~/.calib/dsh_calib_4/survey"))
tbl = {a: json.loads((SURVEY / f"{a}_table.json").read_text()) for a in ("left", "right")}
P.ARM_DEMO = {a: [float(v) for v in next(t["q"] for t in tbl[a]["table"] if t["tag"] == "base")]
              for a in ("left", "right")}
core.poses = lambda arm: [(t["tag"], [float(v) for v in t["q"]]) for t in tbl[arm]["table"]]
print(f"观察位姿: left={P.ARM_DEMO['left']}  right={P.ARM_DEMO['right']}", flush=True)

OUT.mkdir(parents=True, exist_ok=True)
for p in list(OLD_DIR.glob("*.jpg")) + list(OLD_DIR.glob("head_K_*.npy")):
    shutil.copy2(p, OUT / p.name)

brd = core.board()
cfg = json.load(open(os.path.join(os.environ["LITE_GRASP_PKG"],
                                  "config/wrist_camera_handeye.json")))
X, K, D = {}, {}, {}
for arm in ("left", "right"):
    node = cfg[arm]
    X[arm] = mod.T_of(calib.rpy_to_R(node["rpy_rad"]), node["translation_m"])
    it = node["intrinsics"]
    K[arm] = np.array([[it["fx"], 0, it["cx"]], [0, it["fy"], it["cy"]], [0, 0, 1]], float)
    D[arm] = np.array(it["D"], float).flatten()

head = perception.HeadCam()
kin = {a: perception.Kin(arm=a) for a in ("left", "right")}
dev = {a: core.dev_for(a) for a in ("left", "right")}

st = core.ensure_stack()
if st.get("state") != "RUNNING":
    raise SystemExit(f"运动服务不在 RUNNING（{st.get('state')}），先起栈")
_dem = P.home(hang=False, arms=("left", "right"))
print("双臂已到观察位: " + json.dumps(
    {a: (v or {}).get("converged") for a, v in (_dem.get("goto_demo") or {}).items()},
    ensure_ascii=False), flush=True)
time.sleep(3.0)

Rh, th = perception.head_extrinsics()
T_world_head_urdf = mod.T_of(Rh, th)


def save():
    payload = {"out": str(OUT), "board_json": core.BOARD_JSON,
               "settle_s": mod.SETTLE_S, "placements": placements,
               "T_world_head_urdf": T_world_head_urdf.round(9).tolist()}
    core.save_json(OUT / "world_calib.json", payload)
    return payload


cancelled = False
for i, (title, detail) in enumerate(mod.STEPS):
    if i < len(placements):
        continue
    while True:
        choice = mod.choose_step(i, title, detail)
        if choice is None:
            print("用户取消，退出", flush=True)
            cancelled = True
            break
        if choice:
            time.sleep(mod.SETTLE_S)

        st = mod.state()
        q = {"left": st["left"], "right": st["right"]}
        himg, _hd, hK = mod.grab_head_fresh(head)
        imgs = {a: mod.grab_wrist(dev[a]) for a in ("left", "right")}
        if himg is None or any(imgs[a] is None for a in imgs):
            mod.warn("有一台相机没取到图，请检查后重试。")
            continue

        for a in ("left", "right"):
            n_a = len(calib.detect(imgs[a], brd)[1])
            if n_a < mod.WRIST_FULL_MARKERS:
                got = mod.pick_arm_pose(a, dev[a], brd, K[a], D[a])
                if got.get("img") is not None and got["n"] > n_a:
                    imgs[a] = got["img"]
                    st = mod.state()
                    q[a] = st[a]

        for a in ("left", "right"):
            cv2.imwrite(str(OUT / f"{a}_{i:02d}.jpg"), imgs[a])
        cv2.imwrite(str(OUT / f"head_{i:02d}.jpg"), himg)
        np.save(OUT / f"head_K_{i:02d}.npy", np.asarray(hK))

        Thb, nh, rh = mod.board_pose(himg, brd, np.asarray(hK), np.zeros(5))
        Tlb, nl, rl = mod.board_pose(imgs["left"], brd, K["left"], D["left"])
        Trb, nr, rr = mod.board_pose(imgs["right"], brd, K["right"], D["right"])
        if Thb is None or Tlb is None or Trb is None:
            mod.warn(f"这个位姿有相机没看全：\n头 {nh} / 左 {nl} / 右 {nr} 个 marker。\n"
                     f"请微调板的位置/角度（保证三台相机都看到整块板）后重拍。")
            continue

        T_wl = {}
        for a in ("left", "right"):
            tw, Rw = kin[a].fk(q[a], f"{a}_wrist_pitch_link")
            T_wl[a] = mod.T_of(Rw, tw) @ X[a]

        pL = (T_wl["left"] @ Tlb)[:3, 3]
        pR = (T_wl["right"] @ Trb)[:3, 3]
        pH = (T_world_head_urdf @ Thb)[:3, 3]
        gap = float(np.linalg.norm(pL - pR))
        head_gap = float(np.linalg.norm(pL - pH))
        if gap > 0.12:
            mod.warn(f"两条腕链算出的板位置差 {gap*1000:.0f} mm（>120 mm），\n"
                     f"通常是板正对相机导致平面 PnP 取到双解的错误一支。\n"
                     f"请把板稍微倾斜/转一点，再拍一次。")
            continue
        print(f"    [info] 两腕链板位置差 {gap*1000:.0f} mm；头链差 {head_gap*1000:.0f} mm（不阻塞）",
              flush=True)

        ThL = T_wl["left"] @ Tlb @ np.linalg.inv(Thb)
        ThR = T_wl["right"] @ Trb @ np.linalg.inv(Thb)
        rec = {
            "i": i, "title": title,
            "markers": {"head": nh, "left": nl, "right": nr},
            "pnp_rms_px": {"head": rh, "left": rl, "right": rr},
            "T_world_head_left": ThL.round(9).tolist(),
            "T_world_head_right": ThR.round(9).tolist(),
            "board_world": {
                "head": (T_world_head_urdf @ Thb)[:3, 3].round(6).tolist(),
                "left": pL.round(6).tolist(),
                "right": pR.round(6).tolist(),
            },
            "q": q,
            "captured_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        }
        placements.append(rec)
        save()
        print(f"[{i}] ok markers {nh}/{nl}/{nr} rms {rh:.2f}/{rl:.2f}/{rr:.2f} "
              f"head_from_left t={ThL[:3,3].round(4)}", flush=True)
        break
    if cancelled:
        break

# ---- 汇总（全部位姿：沿用的 + 本次新采的）
for key in ("T_world_head_left", "T_world_head_right"):
    Ts = [np.array(p[key], float) for p in placements if key in p]
    if not Ts:
        continue
    Ta = mod.avg_T(Ts)
    dt = np.array([np.linalg.norm(T[:3, 3] - Ta[:3, 3]) for T in Ts])
    print(f"{key}: t={Ta[:3,3].round(4)} std={dt.std()*1000:.2f} mm max={dt.max()*1000:.2f} mm",
          flush=True)

Ts = [np.array(p[k], float) for p in placements
      for k in ("T_world_head_left", "T_world_head_right") if k in p]
payload = save()
if Ts:
    Ta = mod.avg_T(Ts)
    d_urdf = float(np.linalg.norm(Ta[:3, 3] - T_world_head_urdf[:3, 3]))
    payload["summary"] = {"T_world_head_avg": Ta.round(9).tolist(),
                          "delta_vs_urdf_mm": d_urdf * 1000,
                          "n_samples": len(Ts)}
    core.save_json(OUT / "world_calib.json", payload)
    core.save_json(OUT.parent / "world_calib_summary.json",
                   {"summary": payload["summary"], "placements": len(placements),
                    "created_at": time.strftime("%Y-%m-%d %H:%M:%S")})
    print(f"avg T_world_head t={Ta[:3,3].round(4)}  vs URDF {d_urdf*1000:.1f} mm  "
          f"({len(placements)} 组 / {len(Ts)} 样本)", flush=True)
head.close()
print("完成（取消）" if cancelled else "完成", flush=True)
