"""官方 Lite 双臂 MuJoCo 模型 + 桌子/底板/积木 的场景、位置控制和逆解。

模型：主办方仓库 lite_description/mjcf/lite.xml（不改文件，用 MjSpec 在内存里加东西）：
- 14 个臂关节和 2 个夹爪的力矩 motor 改成位置伺服（力矩上限照原模型），机器人各连杆开重力补偿；
- 加桌面、8×8 底板、积木（自由刚体）、头部相机（挂在官方 head_camera_link site 的位置和朝向上）。
"""
from __future__ import annotations

import math
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

import mujoco
import numpy as np

# 默认取主控上官方仓库的路径，换了位置用 PRIME_LITE_XML 覆盖
LITE_XML = Path(os.environ.get(
    "PRIME_LITE_XML",
    "~/lite_ws/src/lite_motor_controller/lite_description/mjcf/lite.xml",
)).expanduser()
ARM_JOINTS = ["shoulder_pitch", "shoulder_roll", "shoulder_yaw", "elbow_pitch", "wrist_yaw", "wrist_roll", "wrist_pitch"]
TABLE_Z = 0.4425            # 官方 TABLE_Z_DEFAULT
EDGE = 0.040
BOARD_T = 0.006
COLORS = {"white": [0.93, 0.93, 0.90, 1], "yellow": [0.95, 0.77, 0.15, 1], "red": [0.82, 0.18, 0.18, 1],
          "green": [0.18, 0.62, 0.32, 1], "black": [0.12, 0.12, 0.14, 1]}


@dataclass
class Block:
    name: str
    color: str
    xy: Tuple[float, float]
    yaw_deg: float = 0.0


def build(blocks: Sequence[Block], board_xy=(0.0, -0.36), table_z: float = TABLE_Z) -> mujoco.MjModel:
    spec = mujoco.MjSpec.from_file(str(LITE_XML))
    spec.option.timestep = 0.002
    spec.option.noslip_iterations = 3
    spec.visual.global_.offwidth = 1920
    spec.visual.global_.offheight = 1080
    for b in spec.bodies:
        if b.name != "world":
            b.gravcomp = 1.0
    for a in spec.actuators:
        jn = a.target
        big = any(k in jn for k in ("shoulder", "elbow"))
        if jn.endswith("gripper"):
            kp, kv = 400.0, 8.0
        else:
            kp, kv = (400.0, 20.0) if big else (120.0, 4.0)
        a.set_to_position(kp=kp, kv=kv)
        j = spec.joint(jn)
        a.ctrllimited = 1
        a.ctrlrange = j.range
    # 被动指的 equality 默认 solref 太软：合爪时主动指先走、把积木推开约 10 mm。
    # 调硬后两指对称闭合，积木在手保持居中（实测偏移 <2 mm）。
    for e in spec.equalities:
        e.solref = [0.002, 1.0]
    # 手指摩擦大一点、接触软一点（木块 + 橡胶指面）
    for g in spec.geoms:
        if g.meshname and "finger" in g.meshname and "collision" in g.meshname:
            g.friction = [1.5, 0.01, 0.001]
            g.condim = 4
    wb = spec.worldbody
    wb.add_light(pos=[0.3, -0.9, 1.8], dir=[-0.2, 0.5, -1], diffuse=[0.75, 0.75, 0.72], castshadow=True)
    wb.add_light(pos=[-0.6, -0.2, 1.6], dir=[0.4, -0.2, -1], diffuse=[0.35, 0.35, 0.38], castshadow=False)
    # 桌子
    tex = spec.add_texture(name="wood", type=mujoco.mjtTexture.mjTEXTURE_2D, builtin=mujoco.mjtBuiltin.mjBUILTIN_FLAT,
                           rgb1=[0.72, 0.58, 0.43], rgb2=[0.62, 0.48, 0.34], width=256, height=256,
                           mark=mujoco.mjtMark.mjMARK_RANDOM, random=0.08, markrgb=[0.55, 0.42, 0.30])
    spec.add_material(name="wood", textures=["", "wood"], texrepeat=[3, 3])
    wb.add_geom(name="table", type=mujoco.mjtGeom.mjGEOM_BOX, size=[0.6, 0.38, 0.02],
                pos=[0, -0.47, table_z - 0.02], material="wood", friction=[0.8, 0.005, 0.0001])
    # 底板（8×8 格，格线用薄条画）
    bx, by = board_xy
    zb = table_z + BOARD_T / 2
    wb.add_geom(name="board", type=mujoco.mjtGeom.mjGEOM_BOX, size=[0.17, 0.17, BOARD_T / 2], pos=[bx, by, zb],
                rgba=[0.93, 0.93, 0.91, 1], friction=[0.8, 0.005, 0.0001])
    for k in range(-4, 5):
        w = 0.0012 if k % 4 else 0.002
        for (sx, sy, px, py) in ((w, 0.16, bx + 0.04 * k, by), (0.16, w, bx, by + 0.04 * k)):
            wb.add_geom(type=mujoco.mjtGeom.mjGEOM_BOX, size=[sx, sy, 0.0002], pos=[px, py, table_z + BOARD_T + 0.0002],
                        rgba=[0.62, 0.64, 0.68, 1], contype=0, conaffinity=0)
    # 积木
    for b in blocks:
        body = wb.add_body(name=b.name, pos=[b.xy[0], b.xy[1], table_z + EDGE / 2 + 0.0005],
                           quat=_yaw_quat(b.yaw_deg))
        body.add_freejoint(name=b.name + "_free")
        body.add_geom(name=b.name + "_geom", type=mujoco.mjtGeom.mjGEOM_BOX, size=[EDGE / 2 - 0.0002] * 3,
                      rgba=COLORS[b.color], mass=0.035, friction=[0.9, 0.005, 0.0001], condim=4,
                      solref=[0.004, 1.0])
    # 头部相机：挂在 head_camera_link site 上。site 的 z 轴是相机光轴（ROS 光学系 +z 向前），
    # MuJoCo 相机朝自身 −z 看、+y 向上，所以绕 x 转 180°。
    root = spec.worldbody
    site = next(s for s in spec.sites if s.name == "head_camera_link")
    q_site = np.array(site.quat, float)
    q_flip = np.array([0, 1, 0, 0], float)
    q = np.zeros(4)
    mujoco.mju_mulQuat(q, q_site, q_flip)
    root.add_camera(name="head_cam", pos=site.pos, quat=q, fovy=42.0)
    return spec.compile()


def _yaw_quat(deg: float) -> List[float]:
    a = math.radians(deg) / 2
    return [math.cos(a), 0, 0, math.sin(a)]


class Robot:
    def __init__(self, m: mujoco.MjModel):
        self.m = m
        self.d = mujoco.MjData(m)
        self.dk = mujoco.MjData(m)          # 逆解用的草稿
        self.arm = {}
        for side, pre in ((1, "left_"), (-1, "right_")):
            jids = [mujoco.mj_name2id(m, mujoco.mjtObj.mjOBJ_JOINT, pre + j) for j in ARM_JOINTS]
            self.arm[side] = {
                "qadr": np.array([m.jnt_qposadr[j] for j in jids]),
                "dadr": np.array([m.jnt_dofadr[j] for j in jids]),
                "lo": np.array([m.jnt_range[j][0] for j in jids]),
                "hi": np.array([m.jnt_range[j][1] for j in jids]),
                "act": np.array([mujoco.mj_name2id(m, mujoco.mjtObj.mjOBJ_ACTUATOR, pre + j) for j in ARM_JOINTS]),
                "grip_act": mujoco.mj_name2id(m, mujoco.mjtObj.mjOBJ_ACTUATOR, pre + "gripper"),
                "grip_q": m.jnt_qposadr[mujoco.mj_name2id(m, mujoco.mjtObj.mjOBJ_JOINT, pre + "gripper")],
                "tip": mujoco.mj_name2id(m, mujoco.mjtObj.mjOBJ_SITE, pre + "gripper_tip_middle_link"),
                "fl": mujoco.mj_name2id(m, mujoco.mjtObj.mjOBJ_BODY, pre + "gripper_finger_left_link"),
                "fr": mujoco.mj_name2id(m, mujoco.mjtObj.mjOBJ_BODY, pre + "gripper_finger_right_link"),
            }

    # ---------- 逆解 ----------
    def tip_pose(self, data: mujoco.MjData, side: int):
        s = self.arm[side]["tip"]
        return data.site_xpos[s].copy(), data.site_xmat[s].reshape(3, 3).copy()

    def ik(self, side: int, pos, approach=(0, 0, -1.0), open_axis=None, q0=None, iters: int = 300,
           w_app: float = 0.6, w_open: float = 1.0, app_soft: bool = False) -> Tuple[np.ndarray, float, float]:
        """阻尼最小二乘。approach = 指尖坐标系 A 轴（指向手指外）的目标方向；open_axis = 开口轴的目标方向（可空）。
        返回 (关节角, 位置误差 m, 方向误差 rad)。"""
        a = self.arm[side]
        m, dk = self.m, self.dk
        dk.qpos[:] = self.d.qpos
        q = (self.d.qpos[a["qadr"]] if q0 is None else np.asarray(q0, float)).copy()
        jp = np.zeros((3, m.nv))
        jr = np.zeros((3, m.nv))
        app_t = np.asarray(approach, float) / np.linalg.norm(approach)
        opn_t = None if open_axis is None else np.asarray(open_axis, float) / np.linalg.norm(open_axis)
        lam = 0.02
        for _ in range(iters):
            dk.qpos[a["qadr"]] = q
            mujoco.mj_kinematics(m, dk)
            mujoco.mj_comPos(m, dk)
            p, R = self.tip_pose(dk, side)
            app, opn = R @ self.A, R @ self.O
            e_p = np.asarray(pos) - p
            e_a = np.cross(app, app_t)
            rows = [e_p]
            mujoco.mj_jacSite(m, dk, jp, jr, a["tip"])
            J = [jp[:, a["dadr"]]]
            rows.append(w_app * e_a)
            J.append(w_app * jr[:, a["dadr"]])
            if opn_t is not None:
                # 开口轴只要求和目标共线（正反都行）
                sgn = 1.0 if np.dot(opn, opn_t) >= 0 else -1.0
                rows.append(w_open * np.cross(opn, sgn * opn_t))
                J.append(w_open * jr[:, a["dadr"]])
            e = np.concatenate(rows)
            Jm = np.vstack(J)
            dq = Jm.T @ np.linalg.solve(Jm @ Jm.T + lam ** 2 * np.eye(Jm.shape[0]), e)
            q = np.clip(q + np.clip(dq, -0.2, 0.2), a["lo"], a["hi"])
            if np.linalg.norm(e_p) < 2e-4 and np.linalg.norm(e[3:]) < 2e-3:
                break
        dk.qpos[a["qadr"]] = q
        mujoco.mj_kinematics(m, dk)
        p, R = self.tip_pose(dk, side)
        ang = math.acos(max(-1, min(1, float(np.dot(R @ self.A, app_t)))))
        if opn_t is not None:
            ang = max(ang, math.acos(min(1, abs(float(np.dot(R @ self.O, opn_t))))))
        return q, float(np.linalg.norm(np.asarray(pos) - p)), ang

    def calibrate_axes(self) -> None:
        """官方约定：指尖坐标系 x = 开口轴，z = 接近方向（make_orientation 的 R = [x, y, a]）。"""
        self.A = np.array([0.0, 0.0, 1.0])
        self.O = np.array([1.0, 0.0, 0.0])


# 官方观察位（pipeline.py 的 ARM_DEMO / LEGACY_DEMO），当逆解种子
SEEDS = {1: [[0.608, -0.5397, -0.1657, -2.0106, 0.8944, -0.0419, 0.0052],
             [0.4415, -1.0514, 0.0925, -1.8148, 0.4634, 0.1796, -0.0219]],
         -1: [[0.6080, 0.5397, 0.1657, 2.0106, -0.8944, 0.0419, 0.0052],
              [0.441502, 1.051438, -0.092537, 1.814817, -0.463449, -0.179566, 0.021857]]}


def make_orientation(oa, tilt_deg: float, sign: int):
    """照抄官方 pipeline.make_orientation：开口轴严格水平，接近方向在垂直于开口轴的竖直面里倾斜。"""
    th = math.radians(tilt_deg)
    x = np.array([oa[0], oa[1], 0.0], float)
    x /= np.linalg.norm(x)
    d = np.array([-x[1], x[0], 0.0]) * (1.0 if sign > 0 else -1.0)
    a = math.cos(th) * np.array([0.0, 0.0, -1.0]) + math.sin(th) * d
    a /= np.linalg.norm(a)
    return a, x


def solve(robot: "Robot", side: int, pos, oa=(1.0, 0.0), tilts=(0, 10, 20, 30, 40), q_hint=None):
    """按官方顺序搜倾角和方向，多种子；返回最好的 (q, 位置误差, 方向误差, tilt, sign)。"""
    best = None
    seeds = ([q_hint] if q_hint is not None else []) + SEEDS[side]
    for t in tilts:
        for sg in (-1, 1):
            app, opn = make_orientation(oa, t, sg)
            for sd in seeds:
                q, ep, ea = robot.ik(side, pos, approach=app, open_axis=opn, q0=sd)
                score = ep + 0.02 * ea + 0.0005 * t
                if best is None or score < best[-1]:
                    best = (q, ep, ea, t, sg, score)
            if best[1] < 0.003 and best[2] < math.radians(3):
                return best[:5]
    return best[:5]
