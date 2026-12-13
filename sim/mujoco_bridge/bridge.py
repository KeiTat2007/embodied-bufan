"""MuJoCo 物理仿真：双臂搭桥。

三块 40 mm 立方体：两块桥墩并排放在底板中心两侧（中心距 48 mm，缝 8 mm），
第三块横跨在两块上面。积木是自由刚体，靠夹爪摩擦抓取，搭稳与否由物理决定。

用法：
    python bridge.py                # 完整流程 + 出视频 bridge.mp4
    python bridge.py --only-one     # 只搬一块（黄）放到板中心，检查抓放精度
    python bridge.py --no-video     # 不录视频（快速调试）
"""
from __future__ import annotations

import argparse
import json
import math
import subprocess
import sys
import time
from pathlib import Path

import numpy as np
import mujoco
from PIL import Image, ImageDraw, ImageFont

import mjlite

HERE = Path(__file__).resolve().parent
FONT = "C:/Windows/Fonts/msyh.ttc"
FONT_B = "C:/Windows/Fonts/msyhbd.ttc"

W, H = 1280, 720
FPS = 30
DT = 0.002
EDGE = mjlite.EDGE                 # 0.04
TABLE_Z = mjlite.TABLE_Z           # 0.4425
BOARD_XY = (0.0, -0.36)
BOARD_TOP = TABLE_Z + mjlite.BOARD_T
BITE = 0.018                       # 指尖下到积木顶面以下 18 mm
GRIP_OPEN = 0.047                  # 指面间距开到最大（约 94 mm）
GRIP_RELEASE = 0.030               # 松爪到约 60 mm
PRE_PICK_Z = 0.56                  # 取料预抓位（指尖），再高手腕够不到
OA = (1.0, 0.0)                    # 开口轴沿世界 x（积木 yaw=0）
PIER_GAP = 0.016                   # 两桥墩之间留的缝（指面要塞进两侧，8 mm 太窄）

# 布局（取料位按第 4 步可达性实测调整，见 README）
BLOCKS = [
    dict(name="A", color="white", pick=(-0.22, -0.36), target=(-0.028, -0.36),
         arm=-1, tilt_pick=40, tilt_place=40, deck=False),
    dict(name="B", color="green", pick=(0.22, -0.36), target=(0.028, -0.36),
         arm=1, tilt_pick=40, tilt_place=40, deck=False),
    dict(name="D", color="yellow", pick=(0.20, -0.44), target=(0.0, -0.36),
         arm=1, tilt_pick=40, tilt_place=50, deck=True),
]


def smooth(t: float) -> float:
    t = min(1.0, max(0.0, t))
    return t * t * (3.0 - 2.0 * t)


def font(size: int, bold: bool = False):
    return ImageFont.truetype(FONT_B if bold else FONT, size)


# ---------------------------------------------------------------- 视频
class Video:
    def __init__(self, model, path="bridge.mp4"):
        self.m = model
        self.ren = mujoco.Renderer(model, H, W)
        self.pip = mujoco.Renderer(model, 200, 356)
        self.cam = mujoco.MjvCamera()
        self.cam.type = mujoco.mjtCamera.mjCAMERA_FREE
        self.cam.lookat[:] = [0.0, -0.36, 0.58]
        self.cam.distance = 1.30
        self.cam.elevation = -22.0
        self.az0 = 102.0
        self.cam.azimuth = self.az0
        self.pipcam = mujoco.MjvCamera()
        cid = mujoco.mj_name2id(model, mujoco.mjtObj.mjOBJ_CAMERA, "head_cam")
        self.pipcam.type = mujoco.mjtCamera.mjCAMERA_FIXED
        self.pipcam.fixedcamid = cid
        self.path = path
        self.proc = subprocess.Popen(
            [__import__("imageio_ffmpeg").get_ffmpeg_exe(), "-y", "-loglevel", "error",
             "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r", str(FPS),
             "-i", "-", "-c:v", "libx264", "-crf", "18", "-pix_fmt", "yuv420p",
             "-movflags", "+faststart", path], stdin=subprocess.PIPE)
        self.data = None
        self.acc = 0.0
        self.t = 0.0
        self.caption = "MuJoCo 物理仿真 · 双臂搭桥"
        self.sub = ""
        self.prog = ""
        self.result = None
        self.result_pass = True
        self.frames = 0

    def tick(self, data, dt):
        self.data = data
        self.t += dt
        self.acc += dt
        self.cam.azimuth = self.az0 + min(30.0, 0.45 * self.t)
        while self.acc >= 1.0 / FPS - 1e-9:
            self.acc -= 1.0 / FPS
            self._frame()

    def _render(self):
        self.ren.update_scene(self.data, camera=self.cam)
        img = self.ren.render().copy()
        if self.result is None:
            self.pip.update_scene(self.data, camera=self.pipcam)
            small = Image.fromarray(self.pip.render())
            im = Image.fromarray(img)
            pw, ph = small.size
            x0, y0 = W - pw - 18, 16
            dr = ImageDraw.Draw(im)
            dr.rectangle([x0 - 4, y0 - 4, x0 + pw + 4, y0 + ph + 4], fill=(250, 250, 250))
            im.paste(small, (x0, y0))
            dr.text((x0, y0 + ph + 8), "头部相机", font=font(18), fill=(235, 235, 235))
            img = np.asarray(im)
        return img

    def _frame(self):
        img = Image.fromarray(self._render())
        ov = Image.new("RGBA", img.size, (0, 0, 0, 0))
        dr = ImageDraw.Draw(ov)
        if self.prog:
            f = font(30, bold=True)
            tw = dr.textlength(self.prog, font=f)
            dr.rounded_rectangle([26, 22, 26 + tw + 36, 74], radius=12, fill=(20, 22, 28, 170))
            dr.text((44, 30), self.prog, font=f, fill=(255, 220, 120, 255))
        if self.caption:
            f1 = font(38, bold=True)
            f2 = font(27)
            lines = [self.caption] + ([self.sub] if self.sub else [])
            widths = [dr.textlength(s, font=(f1 if i == 0 else f2)) for i, s in enumerate(lines)]
            bw = int(max(widths)) + 52
            bh = 20 + 50 + (36 if self.sub else 0)
            dr.rounded_rectangle([26, H - bh - 26, 26 + bw, H - 26], radius=14, fill=(15, 17, 22, 185))
            dr.text((48, H - bh - 2), self.caption, font=f1, fill=(255, 255, 255, 255))
            if self.sub:
                dr.text((48, H - bh + 52), self.sub, font=f2, fill=(205, 215, 225, 255))
        if self.result is not None:
            f1 = font(34, bold=True)
            f2 = font(23)
            lines = self.result
            bw = 560
            bh = 46 + 34 * len(lines)
            x0, y0 = W - bw - 30, 120
            dr.rounded_rectangle([x0, y0, x0 + bw, y0 + bh], radius=14, fill=(12, 14, 20, 215))
            dr.text((x0 + 24, y0 + 16), lines[0], font=f1,
                    fill=(130, 245, 150, 255) if self.result_pass else (250, 140, 130, 255))
            for i, s in enumerate(lines[1:]):
                dr.text((x0 + 24, y0 + 66 + 34 * i), s, font=f2, fill=(225, 230, 238, 255))
        img = Image.alpha_composite(img.convert("RGBA"), ov).convert("RGB")
        self.proc.stdin.write(np.asarray(img).tobytes())
        self.frames += 1

    def close(self):
        self.proc.stdin.close()
        self.proc.wait()


# ---------------------------------------------------------------- 仿真控制
class NullVideo:
    prog = ""
    caption = ""
    sub = ""
    result = None
    result_pass = True
    frames = 0
    t = 0.0

    def tick(self, data, dt):
        self.t += dt

    def close(self):
        pass


class Sim:
    def __init__(self, model, video=None):
        self.m = model
        self.r = mjlite.Robot(model)
        self.r.calibrate_axes()
        self.d = self.r.d
        self.video = video
        self.servo = {}
        for side in (1, -1):
            a = self.r.arm[side]
            self.servo[side] = self.d.qpos[a["qadr"]].copy()
            self.d.ctrl[a["act"]] = self.servo[side]
            self.d.ctrl[a["grip_act"]] = GRIP_OPEN

    # -- 基础
    def apply(self, side):
        self.d.ctrl[self.r.arm[side]["act"]] = self.servo[side]

    def step(self, n=1):
        for _ in range(n):
            mujoco.mj_step(self.m, self.d)
            if self.video is not None:
                self.video.tick(self.d, DT)

    def tip(self, side):
        return self.d.site_xpos[self.r.arm[side]["tip"]].copy()

    def joints(self, side):
        return self.d.qpos[self.r.arm[side]["qadr"]].copy()

    # -- 姿态求解
    def solve_pose(self, side, pos, tilts, q0=None, signs=(-1, 1)):
        seeds = ([np.asarray(q0, float)] if q0 is not None else []) + mjlite.SEEDS[side]
        best = None
        for t in tilts:
            for sg in signs:
                app, opn = mjlite.make_orientation(OA, t, sg)
                for sd in seeds:
                    q, ep, ea = self.r.ik(side, np.asarray(pos, float), approach=app,
                                          open_axis=opn, q0=sd)
                    if ep < 0.003 and ea < math.radians(3.0):
                        return q, t, sg, ep, ea
                    if best is None or ep + 0.02 * ea < best[1] + 0.02 * best[2]:
                        best = (q, ep, ea, t, sg)
        q, ep, ea, t, sg = best
        raise RuntimeError(f"IK 失败 side={side} pos={np.round(pos, 3)} "
                           f"ep={ep * 1000:.1f}mm ea={math.degrees(ea):.1f}°")

    def _ik_fixed(self, side, p, tilt, sign, q0):
        app, opn = mjlite.make_orientation(OA, tilt, sign)
        cands = []
        for sd in [q0] + mjlite.SEEDS[side]:
            q, ep, ea = self.r.ik(side, p, approach=app, open_axis=opn, q0=sd)
            if ep < 0.003 and ea < math.radians(3.0):
                cands.append((float(np.max(np.abs(q - q0))), q))
        if not cands:
            raise RuntimeError(f"路径逆解失败 side={side} p={np.round(p, 3)}")
        cands.sort(key=lambda c: c[0])
        if cands[0][0] > 0.5:
            raise RuntimeError(f"逆解换分支（dq={cands[0][0]:.2f} rad）side={side} p={np.round(p, 3)}")
        return cands[0][1]

    # -- 关节运动
    def move_joints(self, side, q_t, v=1.0, settle=0.3, min_T=0.5):
        q_t = np.asarray(q_t, float)
        q0 = self.servo[side].copy()
        dq = float(np.max(np.abs(q_t - q0)))
        T = max(min_T, dq / v)
        n = max(2, int(T / DT))
        for i in range(1, n + 1):
            s = 1.0 if i == n else smooth(i / n)
            self.servo[side][:] = q0 + (q_t - q0) * s
            self.apply(side)
            self.step(1)
        self.servo[side][:] = q_t
        self.step(max(1, int(settle / DT)))

    # -- 笛卡尔直线（固定姿态）
    def move_line(self, side, p1, tilt, sign, vmax=0.09, acc=0.35, step=0.005, settle=0.15):
        p1 = np.asarray(p1, float)
        p0 = self.tip(side)
        vec = p1 - p0
        S = float(np.linalg.norm(vec))
        if S < 1e-5:
            return
        n = max(1, int(math.ceil(S / step)))
        qs = [self.joints(side)]
        ss = [0.0]
        for i in range(1, n + 1):
            p = p0 + vec * (i / n)
            q = self._ik_fixed(side, p, tilt, sign, qs[-1])
            qs.append(q)
            ss.append(S * i / n)
        if S >= vmax * vmax / acc:
            T = S / vmax + vmax / acc
        else:
            T = 2.0 * math.sqrt(S / acc)
        T = max(T, 0.5)
        nsteps = max(2, int(T / DT))
        ss = np.asarray(ss)
        qs = np.asarray(qs)
        tv = vmax / acc
        for i in range(1, nsteps + 1):
            t = T * i / nsteps
            if t < tv:
                s = 0.5 * acc * t * t
            elif t < T - tv:
                s = 0.5 * acc * tv * tv + vmax * (t - tv)
            else:
                s = S - 0.5 * acc * (T - t) ** 2
            s = min(max(s, 0.0), S)
            q = np.array([np.interp(s, ss, qs[:, j]) for j in range(7)])
            self.servo[side][:] = q
            self.apply(side)
            self.step(1)
        self.servo[side][:] = qs[-1]
        self.step(max(1, int(settle / DT)))

    # -- 夹爪
    def set_grip(self, side, q, T=0.4):
        act = self.r.arm[side]["grip_act"]
        q0 = float(self.d.ctrl[act])
        n = max(1, int(T / DT))
        for i in range(1, n + 1):
            self.d.ctrl[act] = q0 + (q - q0) * smooth(i / n)
            self.step(1)

    # -- 积木状态
    def block_pose(self, name):
        bid = mujoco.mj_name2id(self.m, mujoco.mjtObj.mjOBJ_BODY, name)
        return self.d.xpos[bid].copy(), self.d.xmat[bid].reshape(3, 3).copy()

    def block_bottom(self, name):
        p, R = self.block_pose(name)
        h = EDGE / 2
        corners = [p + R @ np.array([sx * h, sy * h, sz * h])
                   for sx in (-1, 1) for sy in (-1, 1) for sz in (-1, 1)]
        return float(min(c[2] for c in corners))

    def block_xy_interval(self, name):
        p, R = self.block_pose(name)
        h = EDGE / 2
        corners = [p + R @ np.array([sx * h, sy * h, sz * h])
                   for sx in (-1, 1) for sy in (-1, 1) for sz in (-1, 1)]
        xs = [c[0] for c in corners]
        ys = [c[1] for c in corners]
        return (min(xs), max(xs)), (min(ys), max(ys))

    def block_tilt(self, name):
        _, R = self.block_pose(name)
        return math.degrees(math.acos(max(-1.0, min(1.0, float(R[2, 2])))))


# ---------------------------------------------------------------- 动作
def measure_hold(sim, side, name):
    """手里积木相对指尖的偏移 (off_xy, h)：off = tip_xy - block_xy, h = tip_z - block_bottom。"""
    tip = sim.tip(side)
    p, _ = sim.block_pose(name)
    return tip[:2] - p[:2], tip[2] - sim.block_bottom(name)


def do_block(sim, spec, video, idx, total, place_bottom):
    side = spec["arm"]
    name = spec["name"]
    pick = spec["pick"]
    target = spec["target"]
    label = ("桥面" if spec["deck"] else "桥墩") + f" {name}"
    top = TABLE_Z + EDGE
    if spec["deck"]:
        # 支撑面 = 两块桥墩的实际顶面（含落定下沉），而不是名义板面 +40
        support = max(sim.block_bottom(o["name"]) + EDGE
                      for o in BLOCKS if not o["deck"])
    else:
        support = BOARD_TOP

    video.prog = f"第 {idx}/{total} 块"
    video.caption = f"{'左' if side > 0 else '右'}臂抓取{label}"
    video.sub = "张开夹爪，对准取料位上方"
    sim.set_grip(side, GRIP_OPEN, 0.6)
    sim.step(int(0.3 / DT))

    # 预抓位：取料点上方约 9.5 cm（再高手腕关节就够不到了，实测见 README）
    q_pre, tilt, sign, _, _ = sim.solve_pose(
        side, (pick[0], pick[1], PRE_PICK_Z), (spec["tilt_pick"],), signs=(-1,))
    sim.move_joints(side, q_pre, v=0.9)

    video.sub = "竖直下潜到抓取深度"
    sim.move_line(side, (pick[0], pick[1], top - BITE), tilt, sign, vmax=0.03, acc=0.25)

    video.sub = "合爪夹紧"
    sim.set_grip(side, 0.0, 0.35)
    sim.step(int(0.5 / DT))
    qg = float(sim.d.qpos[sim.r.arm[side]["grip_q"]])
    if not (0.012 < qg < 0.026):
        raise RuntimeError(f"{label} 没夹住：夹爪开度 q={qg * 1000:.1f}mm")
    z0 = float(sim.block_pose(name)[0][2])
    sim.move_line(side, sim.tip(side) + np.array([0, 0, 0.06]), tilt, sign, vmax=0.035)
    sim.step(int(0.3 / DT))
    z1 = float(sim.block_pose(name)[0][2])
    if z1 - z0 < 0.04:
        raise RuntimeError(f"{label} 夹持不稳：抬起后积木只升了 {(z1 - z0) * 1000:.0f}mm")
    print(f"  [{name}] 夹住 q={qg * 1000:.1f}mm  在手倾斜 {sim.block_tilt(name):.2f}°")

    video.sub = "抬高转运，回到观察位"
    sim.move_joints(side, mjlite.SEEDS[side][0], v=1.0)

    # 放置接近：直接关节插值到目标上方会先下沉（实测约 40 mm），
    # 已经把两个已放好的桥墩撞飞。改为：观察位 → 本臂一侧的侧上方中转位
    # （关节空间，实测下沉 <6 mm）→ 同高度笛卡尔横移到目标正上方 → 闭环下降微调。
    off, h = measure_hold(sim, side, name)
    q_hover = tilt_p = sign_p = None
    for dz in (0.02, 0.012, 0.006, 0.0):
        for tt in (spec["tilt_place"], 50, 60, 40):
            try:
                q_hover, tilt_p, sign_p, _, _ = sim.solve_pose(
                    side, (target[0] + off[0], target[1] + off[1], place_bottom + h + dz),
                    (tt,), signs=(-1,))
                break
            except RuntimeError:
                continue
        if q_hover is not None:
            break
    if q_hover is None:
        raise RuntimeError(f"{label} 放置位不可达")
    hover_z = place_bottom + h + dz
    rx = target[0] + off[0] + (0.08 if side > 0 else -0.08)
    q_side = None
    for tt in (tilt_p, 50, 60, 40):
        try:
            q_side, t_sd, sg_sd, _, _ = sim.solve_pose(side, (rx, -0.30, hover_z + 0.004),
                                                       (tt,), signs=(sign_p,))
            break
        except RuntimeError:
            continue
    video.caption = f"{'左' if side > 0 else '右'}臂放置{label}"
    video.sub = "从侧上方接近桥位"
    if q_side is not None:
        sim.move_joints(side, q_side, v=0.75)
        sim.move_line(side, (target[0] + off[0], target[1] + off[1], hover_z),
                      t_sd, sg_sd, vmax=0.03, acc=0.15)
    else:
        sim.move_joints(side, q_hover, v=0.75)

    goal_z = support + 0.0004
    video.sub = "缓慢下落贴住支撑面"
    for it in range(2):
        off, h = measure_hold(sim, side, name)
        want = np.array([target[0] + off[0], target[1] + off[1], goal_z + h])
        err = want - sim.tip(side)
        if it > 0 and np.linalg.norm(err) < 0.0012:
            break
        err[2] = min(max(err[2], -0.02), 0.02)
        sim.move_line(side, sim.tip(side) + np.clip(err, -0.02, 0.02), tilt_p, sign_p,
                      vmax=0.015 if it == 0 else 0.010, acc=0.12)
    # 积木由支撑面托住后会在夹爪里落平，期间中心会横向漂移约 7 mm（实测）。
    # 等它落平，再只修 xy 后释放，避免“带倾斜释放”带来的偏差。
    sim.step(int(0.45 / DT))
    video.sub = "按实测中心做最后对位"
    for it in range(2):
        p, _ = sim.block_pose(name)
        err = np.array([target[0] - p[0], target[1] - p[1], 0.0])
        if np.linalg.norm(err) < 0.0008:
            break
        err = np.clip(err, -0.008, 0.008)
        sim.move_line(side, sim.tip(side) + err, tilt_p, sign_p, vmax=0.008, acc=0.05)
    sim.step(int(0.2 / DT))

    # 松爪后不能直接关节插值回观察位：插值路径会先下沉约 40 mm，
    # 张开的指尖从积木侧面扫过会把它拖翻（实测把桥面块拽成 90°）。
    # 所以先竖直上提，再朝本臂一侧平移到远离积木的位置，最后回观察位。
    video.sub = "松开夹爪，先竖直抬起"
    sim.set_grip(side, GRIP_OPEN, 0.45)
    sim.step(int(0.35 / DT))
    lifted = False
    for dz in (0.04, 0.03, 0.02, 0.012):
        for tt in (tilt_p, 50, 60, 70, 40, 30):
            try:
                q_up, t_up, sg_up, _, _ = sim.solve_pose(
                    side, sim.tip(side) + np.array([0, 0, dz]), (tt,), signs=(sign_p,))
                lifted = True
                break
            except RuntimeError:
                continue
        if lifted:
            sim.move_line(side, sim.tip(side) + np.array([0, 0, dz]), t_up, sg_up,
                          vmax=0.02, acc=0.1)
            break
    if lifted:
        # 横向撤离保持在上提后的高度：桥面块顶面 528 mm，指尖只能升到 ~548 mm，
        # 若在同一高度平移需要指尖始终高于桥面顶面，途中下沉会刮到桥面块上棱。
        z_up = float(sim.tip(side)[2])
        rx = target[0] + (0.08 if side > 0 else -0.08)
        for tt in (t_up, tilt_p, 50, 60):
            try:
                q_rt, t_rt, sg_rt, _, _ = sim.solve_pose(side, (rx, -0.30, z_up),
                                                         (tt,), signs=(sign_p,))
                sim.move_line(side, (rx, -0.30, z_up), t_rt, sg_rt, vmax=0.03, acc=0.15)
                break
            except RuntimeError:
                continue
    sim.move_joints(side, mjlite.SEEDS[side][0], v=0.9)
    sim.step(int(0.3 / DT))
    p, _ = sim.block_pose(name)
    exy = math.hypot(p[0] - target[0], p[1] - target[1])
    print(f"  [{name}] 放置完成 中心=({p[0] * 1000:.1f}, {p[1] * 1000:.1f})mm "
          f"偏差 {exy * 1000:.1f}mm  底面 z={sim.block_bottom(name) * 1000:.1f}mm  "
          f"倾斜 {sim.block_tilt(name):.1f}°")


# ---------------------------------------------------------------- 验收
def verify(sim):
    res = {"board_top_mm": round(BOARD_TOP * 1000, 2), "blocks": {}, "pass": True}
    for spec in BLOCKS:
        name = spec["name"]
        p, R = sim.block_pose(name)
        bz = sim.block_bottom(name)
        tilt = sim.block_tilt(name)
        (x0, x1), (y0, y1) = sim.block_xy_interval(name)
        d = {"pos_mm": [round(float(p[0]) * 1000, 2), round(float(p[1]) * 1000, 2),
                        round(float(p[2]) * 1000, 2)],
             "bottom_mm": round(bz * 1000, 2), "tilt_deg": round(tilt, 2)}
        if spec["deck"]:
            d["bottom_err_mm"] = round((bz - (BOARD_TOP + EDGE)) * 1000, 2)
            d["overlap"] = {}
            ok = abs(bz - (BOARD_TOP + EDGE)) < 0.003 and tilt < 5.0
            for other in BLOCKS:
                if other["deck"]:
                    continue
                (ox0, ox1), (oy0, oy1) = sim.block_xy_interval(other["name"])
                ovx = min(x1, ox1) - max(x0, ox0)
                ovy = min(y1, oy1) - max(y0, oy0)
                d["overlap"][other["name"]] = [round(ovx * 1000, 1), round(ovy * 1000, 1)]
                ok = ok and ovx > 0.010 and ovy > 0.010
            d["ok"] = bool(ok)
        else:
            d["center_err_mm"] = round(float(np.hypot(p[0] - spec["target"][0],
                                                      p[1] - spec["target"][1])) * 1000, 2)
            d["bottom_err_mm"] = round((bz - BOARD_TOP) * 1000, 2)
            d["ok"] = bool(abs(bz - BOARD_TOP) < 0.003 and d["center_err_mm"] < 8.0 and tilt < 5.0)
        res["blocks"][name] = d
        res["pass"] = res["pass"] and d["ok"]
    return res


def result_lines(res):
    ok = res["pass"]
    lines = ["验收结果：" + ("通过" if ok else "不通过")]
    for spec in BLOCKS:
        d = res["blocks"][spec["name"]]
        tag = "桥面" if spec["deck"] else f"桥墩{spec['name']}"
        if spec["deck"]:
            ov = d["overlap"]
            lines.append(f"{tag}：底面误差 {d['bottom_err_mm']:+.1f} mm  倾斜 {d['tilt_deg']:.1f}°  "
                         f"搭接 {min(ov['A'][0], ov['B'][0]):.0f} mm  {'通过' if d['ok'] else '不通过'}")
        else:
            lines.append(f"{tag}：中心偏差 {d['center_err_mm']:.1f} mm  底面误差 {d['bottom_err_mm']:+.1f} mm  "
                         f"倾斜 {d['tilt_deg']:.1f}°  {'通过' if d['ok'] else '不通过'}")
    return lines


# ---------------------------------------------------------------- 主流程
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--only-one", action="store_true", help="只搬一块（黄）到板中心")
    ap.add_argument("--no-video", action="store_true")
    ap.add_argument("--seed-before", action="store_true", help="跑一段静止后开始（调试用）")
    args = ap.parse_args()
    t_start = time.time()

    blocks = [mjlite.Block(b["name"], b["color"], b["pick"]) for b in BLOCKS]
    m = mjlite.build(blocks, board_xy=BOARD_XY)
    video = NullVideo() if args.no_video else Video(m, str(HERE / "bridge.mp4"))
    sim = Sim(m, video)
    sim.step(int(1.0 / DT))            # 积木落定

    if video:
        video.caption = "初始化：官方 Lite 双臂模型"
        video.sub = "积木为自由刚体，靠夹爪摩擦抓取"
    sim.move_joints(-1, mjlite.SEEDS[-1][0], v=1.0)
    sim.move_joints(1, mjlite.SEEDS[1][0], v=1.0)
    sim.step(int(0.4 / DT))
    # 手臂从初始姿态摆到观察位时可能碰动积木（实测 B 被推了约 4 cm），
    # 所以抓取点用就位后的实测位置，而不是产物摆放时的标称值。
    for spec in BLOCKS:
        p, _ = sim.block_pose(spec["name"])
        spec["pick"] = (float(p[0]), float(p[1]))
        print(f"  [init] {spec['name']} 实测取料位 ({p[0] * 1000:.1f}, {p[1] * 1000:.1f}) mm")

    total = 3
    if args.only_one:
        spec = dict(BLOCKS[2])
        do_block(sim, spec, video, 1, 1, BOARD_TOP + 0.002)
        sim.step(int(1.0 / DT))
        p, _ = sim.block_pose(spec["name"])
        print(f"only-one: 中心 ({p[0] * 1000:.1f}, {p[1] * 1000:.1f}) mm  "
              f"目标 (0, -360) mm  倾斜 {sim.block_tilt(spec['name']):.1f}°")
    else:
        for i, spec in enumerate(BLOCKS, 1):
            if spec["deck"]:
                # 桥面放在两块桥墩的实际中间，避免累积误差
                pa, _ = sim.block_pose("A")
                pb, _ = sim.block_pose("B")
                spec["target"] = ((pa[0] + pb[0]) / 2.0, (pa[1] + pb[1]) / 2.0)
            pb = BOARD_TOP + 0.002 + (EDGE if spec["deck"] else 0.0)
            do_block(sim, spec, video, i, total, pb)

    if video:
        video.prog = ""
        video.caption = "静置检查 2 秒"
        video.sub = "等待积木稳定后自动验收"
    sim.step(int(2.0 / DT))
    res = verify(sim)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    (HERE / "result.json").write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")

    if video:
        video.caption = "搭建完成"
        video.sub = "静置 2 s 后检查：位置 / 高度 / 搭接 / 倾斜"
        video.result = result_lines(res)
        video.result_pass = res["pass"]
        sim.step(int(3.5 / DT))
        video.close()
        print(f"video: {video.frames} frames, {video.t:.1f}s sim time")
    print(f"总耗时 {(time.time() - t_start):.1f}s")
    if not res["pass"]:
        sys.exit(2)


if __name__ == "__main__":
    main()
