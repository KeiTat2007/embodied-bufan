"""模拟的官方流程：命令行、状态文件、退出码、流程闸门都和官方 run_grab_flow.sh 一致。

用途：
- 测试 harness 对官方流程的包装（harness/official.py）；
- replay 模式：不连真机，让大模型走完整的搭建流程，并可以人为制造故障。

用法（harness 会自己调，一般不用手敲）：

    python -m harness.simflow --world <sim_world.json> <步骤> [参数...]

状态文件在 sim_world.json 同目录的 .grab_state.json，格式和官方一样（flow 字段）。
世界（每块积木在哪、手里拿着什么、要注入的故障）存在 sim_world.json。

图像是虚拟的：头部相机把世界 xy 线性映射到 1280×720 像素（见 project()）；
腕部相机里目标总在图像中心 (640, 360) 附近。harness 在模拟模式下自己算像素，不需要看图。

故障（sim_world.json 的 faults，每条 {"phase": 步骤, "nth": 第几次调用, "effect": 效果}）：
- fail        这一步判据没过（官方记录 ok=false）
- gate_fail   只对 tri：门限不过
- empty       只对 grasp：空夹
- drop        只对 place_block：松爪时掉偏了，判失败
- hang        进程卡住（先 sleep，什么都没做）；可加 "hang_s"
- hang_after  动作做完、状态写好以后进程卡住
- crash       动作做了但没记录就崩溃退出（退出码 1）

转腕放置（fastbuild.yawplace 的模拟）：place_block 带 `--yaw <世界角度>` 时，按手里积木现在的角度算 Δ
（(-45°, 45°] 的等价角，再试 ±90°，超过 `--max-rot` 的不试），放下的角度 = 原角度 + Δ + 噪声。
世界里的 `yaw_reach_deg`（默认 180）模拟腕部能转的最大角度：候选都超过它时，一步不动、不记录，
打印 no_motion / yaw_unreachable，退出码 8（和真脚本一样）。
"""
from __future__ import annotations

import argparse
import json
import math
import os
import random
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from . import geometry

WORLD_FORMAT = "team-sim-world/1"
IMAGE_SIZE = (1280, 720)
WRIST_CENTER = (640.0, 360.0)
WRIST_TOL_PX = 120.0
GATE_EXIT = 7
NO_MOTION_EXIT = 8        # 转腕放置算出来做不到：没动、没记录
OVERLAP_EPS_M2 = 1e-6      # 俯视重叠面积超过 1 mm² 算压着

# ---- 流程闸门（和官方 flow_gate.py 的转移表一致）----
ALWAYS = ("up", "down", "retreat", "da")
NEXT = {
    "up": ["detect", "up", "down"],
    "detect": ["plan", "detect", "down", "retreat"],
    "plan": ["demo", "plan", "down", "retreat"],
    "demo": ["tri", "demo", "down", "retreat"],
    "tri": ["pre", "tri", "down", "retreat"],
    "pre": ["grasp", "pre", "down", "retreat"],
    "grasp": ["place", "place_block", "down", "retreat"],
    "place": ["detect", "down", "retreat"],
    "place_block": ["detect", "down", "retreat"],
    "retreat": ["detect", "down", "up"],
    "down": ["up"],
}
FAIL_NEXT = {"detect": ["detect", "retreat", "down"], "tri": ["tri", "retreat", "down"]}
INIT = ["detect", "up", "down"]


def j(x: Any, n: int = 4000) -> None:
    print(json.dumps(x, ensure_ascii=False, default=str)[:n], flush=True)


def now() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


# ---------------- 世界和相机 ----------------

def project(world: Dict[str, Any], x: float, y: float) -> Tuple[float, float]:
    """世界 xy（米）→ 头部相机像素。"""
    cam = world["camera"]
    cx, cy = cam["center_xy"]
    k = cam["px_per_m"]
    return IMAGE_SIZE[0] / 2 + (x - cx) * k, IMAGE_SIZE[1] / 2 + (y - cy) * k


def block_bbox(world: Dict[str, Any], blk: Dict[str, Any]) -> Optional[List[int]]:
    """积木在头部图像里的框；中心不在图像里时返回 None（看不到）。框超出图像的部分裁掉。"""
    u, v = project(world, blk["x"], blk["y"])
    if not (0 <= u < IMAGE_SIZE[0] and 0 <= v < IMAGE_SIZE[1]):
        return None
    half = world["edge_m"] * world["camera"]["px_per_m"] * 0.75 + 4
    return [max(0, int(round(u - half))), max(0, int(round(v - half))),
            min(IMAGE_SIZE[0], int(round(u + half))), min(IMAGE_SIZE[1], int(round(v + half)))]


def wrist_uv() -> List[float]:
    return list(WRIST_CENTER)


def footprint(x: float, y: float, yaw_deg: float, edge_m: float):
    """积木在俯视图里的正方形轮廓（世界坐标，米）。"""
    return geometry.square(x, y, yaw_deg, edge_m / 2.0)


def top_under(world: Dict[str, Any], x: float, y: float, yaw_deg: float, exclude: Optional[str] = None) -> float:
    """一块积木（中心 x, y，角度 yaw）放下去会落在多高：底面和哪些积木重叠，就落在其中最高的顶面上；
    都不重叠就落在桌面上。搭桥的积木中心下面是空的，但底面压着两块，所以要按整个底面算。"""
    e = world["edge_m"]
    me = footprint(x, y, yaw_deg, e)
    best = world["surface_z"]
    for b in world["blocks"]:
        if b["key"] == exclude or b["key"] == world.get("held"):
            continue
        if geometry.intersection_area(me, footprint(b["x"], b["y"], b.get("yaw", 0.0), e)) > OVERLAP_EPS_M2:
            best = max(best, b["z"] + e)
    return best


def load_world(path: Path) -> Dict[str, Any]:
    w = json.loads(path.read_text(encoding="utf-8"))
    if w.get("format") != WORLD_FORMAT:
        raise SystemExit(f"{path} 不是 {WORLD_FORMAT}")
    return w


def save_world(path: Path, world: Dict[str, Any]) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(world, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def make_world(edge_m: float, surface_z: float, blocks: Sequence[Dict[str, Any]],
               camera_center_xy: Sequence[float], faults: Sequence[Dict[str, Any]] = (),
               seed: int = 1, head_bias_m: Sequence[float] = (0.05, 0.0),
               place_noise_mm: float = 2.0, place_yaw_noise_deg: float = 1.5) -> Dict[str, Any]:
    return {
        "format": WORLD_FORMAT,
        "edge_m": edge_m,
        "surface_z": surface_z,
        "camera": {"center_xy": [float(camera_center_xy[0]), float(camera_center_xy[1])], "px_per_m": 1200.0},
        "head_bias_m": [float(head_bias_m[0]), float(head_bias_m[1])],
        "place_noise_mm": place_noise_mm,
        "place_yaw_noise_deg": place_yaw_noise_deg,
        "seed": seed,
        "blocks": [dict(b) for b in blocks],
        "held": None,
        "stack_up": False,
        "faults": [dict(f) for f in faults],
        "calls": {},
        "log": [],
    }


# ---------------- 状态文件（官方格式）----------------

class Flow:
    def __init__(self, state_path: Path):
        self.path = state_path
        try:
            self.st = json.loads(state_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            self.st = {}

    def flow(self) -> Dict[str, Any]:
        f = self.st.get("flow")
        if not isinstance(f, dict) or not f.get("next_allowed"):
            return {"step": None, "ok": None, "round": 0, "next_allowed": list(INIT), "at": None, "steps": {}}
        return f

    def require(self, phase: str) -> Optional[Dict[str, Any]]:
        f = self.flow()
        if phase in ALWAYS or phase in (f.get("next_allowed") or []):
            return None
        step = f.get("step")
        if step is None:
            why = "还没开始：先 ⓪/①（up → detect → …）"
        elif f.get("ok") is False:
            why = f"上一步 {step} 判据没过（ok=false）"
        else:
            why = f"上一步是 {step}，不能跳过中间的步骤"
        return {"ok": False, "gate_refused": True, "phase": phase, "step": step,
                "next_allowed": f.get("next_allowed"), "reason": why}

    def record(self, phase: str, ok: bool, **detail: Any) -> None:
        f = self.flow()
        if phase == "up" and ok:
            f = {"step": None, "ok": None, "round": 0, "next_allowed": list(INIT), "at": None, "steps": {}}
        if phase == "detect" and ok:
            f["round"] = int(f.get("round") or 0) + 1
        f["step"] = phase
        f["ok"] = bool(ok)
        f.setdefault("steps", {})[phase] = {"ok": bool(ok), **{k: v for k, v in detail.items() if v is not None},
                                            "at": now()}
        f["next_allowed"] = list(NEXT.get(phase) or []) if ok else list(FAIL_NEXT.get(phase) or ["retreat", "down"])
        f["at"] = now()
        self.st["flow"] = f
        self.save()

    def save(self) -> None:
        tmp = self.path.with_name(self.path.name + ".tmp")
        tmp.write_text(json.dumps(self.st, ensure_ascii=False, default=str), encoding="utf-8")
        os.replace(tmp, self.path)

    def next_allowed(self) -> List[str]:
        return list(self.flow().get("next_allowed") or [])


# ---------------- 故障 ----------------

def _opt(rest: Sequence[str], flag: str, default: float) -> float:
    if flag in rest:
        i = list(rest).index(flag)
        if i + 1 < len(rest):
            return float(rest[i + 1])
    return default


def sim_yaw_plan(world: Dict[str, Any], b: Dict[str, Any], rest: Sequence[str]) -> Dict[str, Any]:
    """转腕放置的模拟规划：手里积木角度 = 它在世界里的角度（模拟里抓取不改角度）。"""
    target = _opt(rest, "--yaw", 0.0)
    max_rot = _opt(rest, "--max-rot", 100.0)
    skip = _opt(rest, "--skip", 2.0)
    reach = float(world.get("yaw_reach_deg", 180.0))
    held = float(b.get("yaw", 0.0))
    d0 = geometry.yaw_equivalent(target - held)
    info: Dict[str, Any] = {"target_yaw_deg": round(target, 2), "held_yaw_deg": round(held, 2),
                            "delta0_deg": round(d0, 2)}
    if abs(d0) <= skip:
        info.update(ok=True, rotate_deg=0.0, delegated=True)
        return info
    cands = sorted({round(d0 + 90.0 * k, 6) for k in (0, -1, 1, -2, 2) if abs(d0 + 90.0 * k) <= max_rot + 1e-9},
                   key=lambda c: (abs(c), c))
    info["candidates_deg"] = cands
    ok = [c for c in cands if abs(c) <= reach + 1e-9]
    if not ok:
        info.update(ok=False, reason=f"模拟：要转 {d0:.1f}°，腕部最多转 {reach:g}°，没有可用的候选",
                    suggest_supply_turn_deg=round(d0, 1))
        return info
    info.update(ok=True, rotate_deg=ok[0])
    return info


def take_fault(world: Dict[str, Any], phase: str) -> Optional[Dict[str, Any]]:
    n = world["calls"].get(phase, 0) + 1
    world["calls"][phase] = n
    for f in world.get("faults", []):
        if f.get("phase") == phase and int(f.get("nth", 1)) == n:
            return f
    return None


def hang(fault: Dict[str, Any]) -> None:
    time.sleep(float(fault.get("hang_s", 3600)))


# ---------------- 各步骤 ----------------

def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m harness.simflow")
    ap.add_argument("--world", required=True)
    ap.add_argument("phase")
    ap.add_argument("rest", nargs=argparse.REMAINDER)
    a = ap.parse_args(argv)
    wpath = Path(a.world)
    world = load_world(wpath)
    flow = Flow(wpath.parent / ".grab_state.json")
    imgdir = wpath.parent / "sim_images"
    ph, rest = a.phase, list(a.rest)

    refused = flow.require(ph)
    if refused:
        j(refused)
        return GATE_EXIT

    # 悬停（--hover-only）和演习（--dry）单独计数，"place_block 第 1 次"指第一次真放
    fault_key = ph
    if ph == "place_block" and ("--hover-only" in rest or "--dry" in rest):
        fault_key = "place_block_hover"
    fault = take_fault(world, fault_key)
    save_world(wpath, world)                 # 调用次数先落盘，故障按第几次调用计
    eff = (fault or {}).get("effect")
    if eff == "hang":
        hang(fault)
    if eff == "crash" and ph not in ("place_block", "grasp"):
        print("Traceback (most recent call last):\n  模拟崩溃", file=sys.stderr)
        return 1
    rng = random.Random(int(world.get("seed", 1)) * 1000 + sum(world["calls"].values()))
    st = flow.st
    held = world.get("held")
    blocks = {b["key"]: b for b in world["blocks"]}
    e = world["edge_m"]

    def done(code: int = 0) -> int:
        save_world(wpath, world)
        if eff == "hang_after":
            hang(fault)
        return code

    if ph == "up":
        world["stack_up"] = True
        for k in ("target", "arm", "strategy", "replan", "grasp_ok", "demo_arm"):
            st.pop(k, None)
        flow.record("up", True, joints_ready=True, camera_ready=True)
        j({"ok": True, "joints_ready": True, "camera_ready": True, "next_allowed": flow.next_allowed()})
        return done()

    if ph == "down":
        if held:
            b = blocks[held]
            b["z"] = top_under(world, b["x"], b["y"], b.get("yaw", 0.0), exclude=held)
            world["held"] = None
            world["log"].append({"at": now(), "event": "down_with_block", "key": held})
        world["stack_up"] = False
        flow.record("down", True, unloaded_verified=True)
        j({"used_arms": [st.get("arm") or "right"], "down": {"ok": True, "unloaded_verified": True},
           "next_allowed": flow.next_allowed()})
        return done()

    if ph == "retreat":
        ok = eff != "fail"
        flow.record("retreat", ok, arm=st.get("arm") or "right", tip_z=0.68 if ok else 0.6)
        j({"ok": ok, "after": [0.0, -0.3, 0.68]})
        j({"next_allowed": flow.next_allowed()})
        return done()

    if ph == "detect":
        if not rest:
            j({"error": "用法：detect <tag> [bbox]"})
            return 2
        tag = rest[0]
        if len(rest) == 1:
            imgdir.mkdir(exist_ok=True)
            img = imgdir / f"head_{tag}.txt"
            img.write_text("模拟头部图像（没有真实像素）\n", encoding="utf-8")
            if not world["stack_up"]:
                j({"ok": False, "error": "相机没起来：先 up"})
                return done()
            # 和官方 detect_target_dsh 一样：正常取图后返回 ok=false + need=bbox + image，等给框
            j({"ok": False, "source": "dsh", "need": "bbox", "image": str(img), "tag": tag,
               "frame_shape": [IMAGE_SIZE[1], IMAGE_SIZE[0], 3], "sim": True,
               "hint": "请看这张冻结帧给出 bbox=[x0,y0,x1,y1]，带着同一个 tag 再调一次"})
            return done()
        bbox = json.loads(rest[1])
        if not world["stack_up"]:
            flow.record("detect", False, tag=tag, bbox=bbox, reason="相机没起来")
            j({"ok": False, "reason": "相机没起来", "next_allowed": flow.next_allowed()})
            return done()
        x0, y0, x1, y1 = (float(v) for v in bbox)
        hits = []
        for b in world["blocks"]:
            if b["key"] == held:
                continue
            u, v = project(world, b["x"], b["y"])
            if x0 <= u <= x1 and y0 <= v <= y1:
                hits.append(b)
        if eff == "fail" or len(hits) != 1:
            why = "模拟故障" if eff == "fail" else (f"框里没有目标" if not hits else f"框里有 {len(hits)} 个物体")
            flow.record("detect", False, tag=tag, bbox=bbox, n_clusters=len(hits), reason=why)
            j({"ok": False, "reason": why, "n_clusters": len(hits), "next_allowed": flow.next_allowed()})
            return done()
        b = hits[0]
        bias = world["head_bias_m"]
        hz = rng.uniform(-0.015, 0.015)
        target = {"key": b["key"], "center_world": [round(b["x"] + bias[0], 4), round(b["y"] + bias[1], 4),
                                                    round(b["z"] + e / 2, 4)],
                  "z_top": round(b["z"] + e + hz, 4), "height_m": round(e + hz, 4),
                  "z_table": round(b["z"] + hz, 4), "xy_source": "head_camera", "ok": True}
        st["target"] = target
        flow.record("detect", True, tag=tag, bbox=bbox, n_clusters=1, center_world=target["center_world"],
                    z_top=target["z_top"], height_m=target["height_m"])
        j({"ok": True, "center_world": target["center_world"], "z_top": target["z_top"],
           "height_m": target["height_m"], "xy_source": "head_camera(仅初值)", "next_allowed": flow.next_allowed()})
        return done()

    if ph == "plan":
        t = st.get("target") or {}
        ok = bool(t) and eff != "fail"
        arm = None
        if ok:
            arm = "left" if t["center_world"][0] < 0 else "right"
            st["arm"] = arm
        flow.record("plan", ok, arm=arm)
        j({"arm": arm, "ok": ok})
        j({"next_allowed": flow.next_allowed()})
        return done()

    if ph == "demo":
        arm = st.get("arm") or "right"
        if eff == "fail":
            flow.record("demo", False, reason="demo 未收敛且偏移过大")
            j({"error": "demo 未收敛且偏移过大，腕图不可用", "next_allowed": flow.next_allowed()})
            return done()
        imgdir.mkdir(exist_ok=True)
        img = imgdir / f"wrist_demo_{world['calls']['demo']}.txt"
        img.write_text("模拟腕部图像：目标在 (640, 360) 附近\n", encoding="utf-8")
        st["demo_arm"] = arm
        flow.record("demo", True, converged=True, gripper_mm=86.0)
        j({"image": str(img), "gripper_mm": 86.0, "gripper_px": [640, 650], "next_allowed": flow.next_allowed()})
        return done()

    if ph == "tri":
        uv = json.loads(rest[0]) if rest else None
        t = st.get("target") or {}
        b = blocks.get(t.get("key"))
        far = uv is None or math.hypot(float(uv[0]) - WRIST_CENTER[0], float(uv[1]) - WRIST_CENTER[1]) > WRIST_TOL_PX
        if b is None or eff in ("fail", "gate_fail") or far:
            gap = 35.0
            flow.record("tri", False, ray_gap_mm=gap, match_min=0.3,
                        gate_bad={"ray_gap_mm": gap, "match_min": 0.3, "ok": b is not None})
            j({"ok": b is not None, "gate_ok": False, "ray_gap_mm": gap, "match_min": 0.3,
               "next_allowed": flow.next_allowed()})
            j({"warn": "④ tri 门限不过（ray_gap>20 mm 或 match<0.5）：target 未覆盖，不能进 ⑤ pre"})
            return done()
        txy = [round(b["x"] + rng.gauss(0, 0.001), 4), round(b["y"] + rng.gauss(0, 0.001), 4)]
        t["center_world"] = [txy[0], txy[1], t["center_world"][2]]
        t["xy_source"] = "triangulate"
        st["target"] = t
        flow.record("tri", True, ray_gap_mm=4.2, match_min=0.81, shift_mm=50.0)
        j({"ok": True, "gate_ok": True, "tri_xy": txy, "ray_gap_mm": 4.2, "match_min": 0.81,
           "next_allowed": flow.next_allowed()})
        return done()

    if ph == "pre":
        t = st.get("target") or {}
        tri_ok = bool(((flow.flow().get("steps") or {}).get("tri") or {}).get("ok"))
        ok = bool(t) and tri_ok and t.get("xy_source") == "triangulate" and eff != "fail"
        imgdir.mkdir(exist_ok=True)
        img = imgdir / f"wrist_pre_{world['calls']['pre']}.txt"
        img.write_text("模拟腕部图像（pre）：目标在 (640, 360) 附近\n", encoding="utf-8")
        flow.record("pre", ok, err_m=0.006 if ok else 0.05, tri_gate=tri_ok, xy_source=t.get("xy_source"))
        j({"ok": ok, "err_m": 0.006 if ok else 0.05, "image": str(img), "next_allowed": flow.next_allowed()})
        return done()

    if ph == "grasp":
        t = st.get("target") or {}
        b = blocks.get(t.get("key"))
        if eff == "crash":
            if b is not None:
                world["held"] = b["key"]
            save_world(wpath, world)
            print("Traceback (most recent call last):\n  模拟崩溃（已合爪）", file=sys.stderr)
            return 1
        if b is None or eff in ("fail", "empty"):
            why = "空夹（开度 0.4 mm）" if eff == "empty" else "模拟故障"
            st["grasp_ok"] = False
            flow.record("grasp", False, held_mm=0.4, reason=why)
            j({"ok": False, "reason": why, "held_mm": 0.4, "next_allowed": flow.next_allowed()})
            return done()
        world["held"] = b["key"]
        held_mm = round(e * 1000 - 0.6, 2)
        tip_z = b["z"] + e * 0.45
        st["grasp_ok"] = True
        st["last_grasp"] = {"grasp_check": {"tip_z": round(tip_z, 4), "z_top": round(b["z"] + e, 4)}}
        flow.record("grasp", True, held_mm=held_mm, arm=st.get("arm"))
        j({"ok": True, "held_mm": held_mm, "arm": st.get("arm"), "next_allowed": flow.next_allowed()})
        return done()

    if ph == "place_block":
        if len(rest) < 2:
            j({"error": "用法: place_block '{\"x\":..,\"y\":..}' <下层顶面z> [--dry] [--hover 0.05]"})
            return done()
        xy = json.loads(rest[0])
        z_base = float(rest[1])
        hover_only = "--hover-only" in rest
        dry = "--dry" in rest
        if not held:
            if not (dry or hover_only):
                flow.record("place_block", False, reason="手里没东西")
            j({"ok": False, "reason": "手里没东西（开度 0.4 mm）", "next_allowed": flow.next_allowed()})
            return done()
        x, y = float(xy["x"]), float(xy["y"])
        b = blocks[held]
        yaw_info: Optional[Dict[str, Any]] = None
        if "--yaw" in rest:
            yaw_info = sim_yaw_plan(world, b, rest)
            if not yaw_info["ok"]:
                if dry:
                    j({"ok": False, "dry": True, "reason": yaw_info["reason"], "yaw": yaw_info})
                    j({"next_allowed": flow.next_allowed()})
                    return done()
                j({"ok": False, "no_motion": True, "yaw_unreachable": True, "reason": yaw_info["reason"],
                   "base_xy": [x, y], "z_base": z_base, "yaw": yaw_info})
                j({"next_allowed": flow.next_allowed()})
                save_world(wpath, world)
                return NO_MOTION_EXIT
        if dry or hover_only:
            steps = [{"label": "set_transit_z"}, {"label": "move_above"}] + \
                ([{"label": "rotate", "deg": yaw_info["rotate_deg"]}] if yaw_info else []) + [{"label": "lower"}]
            j({"ok": True, "hover_only": hover_only, "dry": dry, "base_xy": [x, y], "z_base": z_base,
               "steps": steps, "lifted_tip": [x, y, z_base + e * 0.55 + 0.05],
               **({"yaw": yaw_info} if yaw_info else {})})
            j({"next_allowed": flow.next_allowed()})
            return done()
        n = world["place_noise_mm"] / 1000.0
        dx, dy = rng.gauss(0, n), rng.gauss(0, n)
        if eff == "drop":
            dx, dy = dx + 0.02, dy - 0.015
        b["x"], b["y"] = round(x + dx, 5), round(y + dy, 5)
        turn = yaw_info["rotate_deg"] if yaw_info else 0.0
        b["yaw"] = round(b.get("yaw", 0.0) + turn + rng.gauss(0, world["place_yaw_noise_deg"]), 3)
        b["z"] = round(top_under(world, b["x"], b["y"], b["yaw"], exclude=b["key"]), 5)
        world["held"] = None
        world["log"].append({"at": now(), "event": "placed", "key": b["key"], "z_base_cmd": z_base,
                             "xy_cmd": [x, y]})
        if eff == "crash":
            save_world(wpath, world)
            print("Traceback (most recent call last):\n  模拟崩溃（已松爪）", file=sys.stderr)
            return 1
        ok = eff not in ("drop", "fail")
        extra = {"yaw": yaw_info} if yaw_info else {}
        flow.record("place_block", ok, reason=None if ok else "松爪时积木滑落", base_xy=xy, z_base=z_base,
                    offset_m=round(e * 0.55, 4), held_before_mm=round(e * 1000 - 0.6, 2),
                    held_after_mm=78.0, **extra)
        j({"ok": ok, "reason": None if ok else "松爪时积木滑落", "base_xy": [x, y], "z_base": z_base,
           "offset_m": round(e * 0.55, 4), "steps": [{"label": "lower"}],
           "lifted_tip": [x, y, z_base + e * 1.55 + 0.03], **extra})
        j({"next_allowed": flow.next_allowed()})
        return done()

    j({"error": f"未知步骤 {ph}"})
    return 2


if __name__ == "__main__":
    sys.exit(main())
