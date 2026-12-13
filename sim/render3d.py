"""把 record_sim.py 录的场景快照（states.jsonl）渲染成 3D 动画 MP4。

    python render3d.py <run 目录> [--size 1280x720] [--fps 30] [--speed 1.0] [--preview 秒,秒,...]

画面：透视相机缓慢环绕；双臂机器人（示意，不是真机运动学）按每一步的官方流程动作做平滑过渡：
头部相机扫描、腕部相机观察和三角化、下探抓取、搬运、悬停确认、放下、复检 PASS。
积木的位置、谁在手里、每块状态都来自快照，也就是模拟器里的真实结果；机械臂的姿态和动作快慢是为了好看画的。
只用 numpy + Pillow 软件渲染（画家算法 + 超采样），编码用 imageio-ffmpeg。
"""
from __future__ import annotations

import argparse
import json
import math
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, List, Optional, Sequence, Tuple

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

V3 = np.ndarray
COLORS = {"white": (238, 238, 232), "yellow": (240, 196, 40), "red": (214, 48, 48), "green": (46, 160, 84),
          "black": (40, 40, 46)}
STATUS_RGB = {"PASS": (72, 200, 110), "placed": (240, 180, 50), "holding": (90, 200, 240), "pending": (150, 156, 168), "FAIL": (230, 70, 70),
              "picking": (90, 200, 240)}
FONT = "C:/Windows/Fonts/msyh.ttc"
FONT_B = "C:/Windows/Fonts/msyhbd.ttc"
LIGHT = np.array([-0.45, -0.55, 1.0]) / np.linalg.norm([-0.45, -0.55, 1.0])
ARM_DARK = (58, 64, 78)
ARM_MID = (92, 100, 118)
ACCENT = (0, 200, 255)


def font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont:
    try:
        return ImageFont.truetype(FONT_B if bold else FONT, size)
    except OSError:
        return ImageFont.truetype(FONT, size)


def ease(t: float) -> float:
    t = min(1.0, max(0.0, t))
    return t * t * (3 - 2 * t)


def lerp(a, b, t):
    return a + (b - a) * t


# ====================== 时间线 ======================

@dataclass
class Key:
    t: float
    p: V3
    w: float                     # 夹爪开度（m）
    yaw: float = 0.0             # 夹爪开口轴在水平面上的角度（世界坐标，度）


@dataclass
class Timeline:
    arms: Dict[int, List[Key]] = field(default_factory=lambda: {1: [], -1: []})
    holds: List[Tuple[float, float, str, int]] = field(default_factory=list)      # (开始, 结束, 块, 哪条臂)
    snaps: List[Tuple[float, int]] = field(default_factory=list)                  # (生效时间, 快照序号)：积木位置
    status_snaps: List[Tuple[float, int]] = field(default_factory=list)           # (生效时间, 快照序号)：每块状态
    captions: List[Tuple[float, float, str, str]] = field(default_factory=list)   # (开始, 结束, 主文字, 副文字)
    effects: List[Tuple[float, float, str, dict]] = field(default_factory=list)   # (开始, 结束, 类型, 参数)
    focus: List[Tuple[float, float, str]] = field(default_factory=list)           # (开始, 结束, 当前目标)
    end: float = 0.0

    def arm_at(self, side: int, t: float) -> Tuple[V3, float]:
        ks = self.arms[side]
        if t <= ks[0].t:
            return ks[0].p, ks[0].w
        for a, b in zip(ks, ks[1:]):
            if a.t <= t <= b.t:
                u = ease((t - a.t) / max(1e-6, b.t - a.t))
                return lerp(a.p, b.p, u), lerp(a.w, b.w, u)
        return ks[-1].p, ks[-1].w

    def arm_yaw(self, side: int, t: float) -> float:
        ks = self.arms[side]
        if t <= ks[0].t:
            return ks[0].yaw
        for a, b in zip(ks, ks[1:]):
            if a.t <= t <= b.t:
                return lerp(a.yaw, b.yaw, ease((t - a.t) / max(1e-6, b.t - a.t)))
        return ks[-1].yaw


class Builder:
    def __init__(self, snaps: List[dict], speed: float):
        self.s = snaps
        self.sp = speed
        self.tl = Timeline()
        self.t = 0.0
        self.e = snaps[0]["edge_m"]
        self.zs = snaps[0]["surface_z"]
        self.w_open, self.w_closed = 0.072, self.e + 0.001
        for side in (1, -1):
            self.tl.arms[side].append(Key(0.0, self.fold(side), self.w_open))

    # 两条臂的几个固定姿态
    def fold(self, side: int) -> V3:
        return np.array([0.20 * side, -0.12, self.zs + 0.12])

    def rest(self, side: int) -> V3:
        return np.array([0.24 * side, -0.24, self.zs + 0.26])

    def d(self, sec: float) -> float:
        return sec / self.sp

    def move(self, side: int, p: Sequence[float], sec: float, w: Optional[float] = None,
             yaw: Optional[float] = None) -> None:
        ks = self.tl.arms[side]
        last = ks[-1]
        if last.t < self.t:
            ks.append(Key(self.t, last.p, last.w, last.yaw))
        self.t += self.d(sec)
        ks.append(Key(self.t, np.array(p, float), last.w if w is None else w, last.yaw if yaw is None else yaw))

    def hold_still(self, sec: float) -> None:
        self.t += self.d(sec)

    def caption(self, t0: float, main: str, sub: str = "") -> None:
        self.tl.captions.append((t0, self.t, main, sub))

    def block_yaw(self, snap: dict, key: str) -> float:
        return float(next(b for b in snap["blocks"] if b["key"] == key).get("yaw", 0.0))

    @staticmethod
    def equiv(d: float) -> float:
        """正方体按 90° 对称：换成 (−45°, 45°] 里的等价角。"""
        d = (d + 45.0) % 90.0 - 45.0
        return 45.0 if d == -45.0 else d

    def final_yaw(self, i: int, tid: str, key: str) -> float:
        """这块真正放下之后的角度（往后找同一块的非悬停 place_block）。"""
        for st in self.s[i:]:
            if st["phase"] == "place_block" and st["target"] == tid and "--hover-only" not in st["args"]:
                return self.block_yaw(st, key)
        return self.block_yaw(self.s[i], key)

    def rotate(self, side: int, tid: str, key: str, i: int, at: V3) -> None:
        """在目标上方原地转腕到放下后的角度。"""
        g = self.tl.arm_yaw(side, self.t)
        d = (self.final_yaw(i, tid, key) - g + 180.0) % 360.0 - 180.0   # 模拟器实际转的角度（含 ±90° 的候选）
        t0 = self.t
        self.move(side, at, max(0.9, abs(d) / 35.0), yaw=g + d)
        rot_end = self.t
        tg = self.s[i]["targets"][tid]
        web = -tg.get("yaw", 0.0)
        self.tl.effects.append((t0, self.t + self.d(1.2), "rotate",
                                {"x": at[0], "y": at[1], "z": float(tg["z_base"]), "from": g, "to": g + d,
                                 "web": web, "delta": d, "end": rot_end}))
        self.caption(t0, f"转腕放置 {tid}", f"目标上方原地转腕 {abs(d):.0f}°，把积木转到布局角度 {web:g}°")

    def block_pos(self, snap: dict, key: str) -> V3:
        b = next(b for b in snap["blocks"] if b["key"] == key)
        return np.array([b["x"], b["y"], b["z"]])

    def build(self) -> Timeline:
        s, tl = self.s, self.tl
        tl.snaps.append((0.0, 0))
        tl.status_snaps.append((0.0, 0))
        self.hold_still(1.2)
        tl.captions.append((0.0, self.t, "准备开始", "取料区备好 7 块积木，底板为空"))
        side = 1
        held_key, held_side, hold_t0 = None, 1, 0.0
        hovered = False
        ztr = self.zs + 0.17                       # 搬运高度
        for i in range(1, len(s)):
            st, prev = s[i], s[i - 1]
            ph, tid, args = st["phase"], st["target"], st["args"]
            t0 = self.t
            tgt = st["targets"].get(tid, {}) if tid else {}
            layer = tgt.get("layer", 1)
            # 复检：状态变成 PASS 的块，在这一步开始时冒一个徽章
            for k, t in st["targets"].items():
                if t["status"] == "PASS" and prev["targets"][k]["status"] != "PASS" and t.get("key"):
                    tl.effects.append((t0, t0 + self.d(1.6), "pass", {"key": t["key"], "id": k}))
            if tid:
                tl.focus.append((t0, t0, tid))
            if ph != "place_block":
                tl.status_snaps.append((t0, i))
            if ph == "up":
                for sd in (1, -1):
                    self.t = t0
                    self.move(sd, self.rest(sd), 1.4, self.w_open)
                self.caption(t0, "双臂上电就位", "官方流程 up")
            elif ph == "detect":
                key = st.get("sim_key")
                if len(args) >= 2 and key:
                    # 这次框的是不是最后真去抓的那块：往后找同一目标的 plan
                    pick = next((x["sim_key"] for x in s[i + 1:] if x["phase"] == "plan" and x["target"] == tid), None)
                    last = not any(x["phase"] == "detect" and len(x["args"]) >= 2 for x in
                                   s[i + 1: next((j for j in range(i + 1, len(s)) if s[j]["phase"] == "plan"), len(s))])
                    mine = key == pick and last
                    self.hold_still(0.9 if mine else 0.6)
                    tl.effects.append((t0, self.t, "box", {"key": key, "rgb": ACCENT if mine else (255, 190, 60)}))
                    tl.effects.append((t0, self.t, "scan", {"key": key}))
                    if mine:
                        self.caption(t0, f"框选 {tid}，量顶面高度", "颜色分割给框 → 官方 detect")
                    else:
                        self.caption(t0, f"测同色邻块（{tid}）", "同色有几块：先各测一次位置，供腕部图配对")
                else:
                    self.hold_still(0.9)
                    tl.effects.append((t0, self.t, "scan", {"key": None}))
                    self.caption(t0, f"头部相机拍照，找 {tid}", "颜色分割 + 复检已放好的块")
            elif ph == "plan":
                key = st["sim_key"]
                side = 1 if self.block_pos(st, key)[0] >= 0 else -1
                self.hold_still(0.4)
                self.caption(t0, f"规划 {tid} 的抓取", "左臂" if side > 0 else "右臂")
            elif ph in ("demo", "tri", "pre"):
                bp = self.block_pos(st, st["sim_key"])
                top = bp + np.array([0, 0, self.e / 2])
                if ph == "demo":
                    self.move(side, [bp[0], bp[1] - 0.01, ztr + 0.03], 1.1, self.w_open)
                    self.hold_still(0.3)
                    self.caption(t0, f"腕部相机看 {tid}", "按投影配对认出这一块")
                elif ph == "tri":
                    c = np.array([bp[0], bp[1], self.zs + 0.15])
                    for k in range(7):
                        a = 2 * math.pi * k / 6
                        self.move(side, c + np.array([0.03 * math.cos(a), 0.03 * math.sin(a), 0.01 * math.sin(2 * a)]),
                                  0.28)
                    self.caption(t0, f"腕部多视角三角化 {tid}", "6 个视角定出 3D 位置")
                else:
                    self.move(side, top + np.array([0, 0, 0.07]), 0.7, self.w_open,
                              yaw=self.block_yaw(st, st["sim_key"]))
                    self.caption(t0, "到抓取预位", f"{tid} 正上方")
                tl.effects.append((t0, self.t, "wrist", {"side": side, "key": st["sim_key"]}))
            elif ph == "grasp":
                key = st["sim_key"]
                bp = self.block_pos(prev, key)
                grip = bp + np.array([0, 0, self.e / 2])
                self.move(side, grip, 0.8, yaw=self.block_yaw(prev, key))
                self.move(side, grip, 0.45, self.w_closed)
                held_key, held_side, hold_t0 = key, side, self.t
                self.move(side, grip + np.array([0, 0, 0.12]), 0.7)
                self.caption(t0, f"抓取 {tid}", "下探 → 合爪 → 抬起")
            elif ph == "place_block":
                x, y = json.loads(args[0])["x"], json.loads(args[0])["y"]
                zb = float(args[1])
                cur, _ = tl.arm_at(side, self.t)
                above = np.array([x, y, max(ztr, zb + self.e + 0.10)])
                yawing = "--yaw" in args
                if "--hover-only" in args:
                    self.move(side, [cur[0], cur[1], above[2]], 0.5)
                    self.move(side, above, 1.2)
                    if yawing:
                        rot_at = np.array([x, y, zb + 1.5 * self.e + 0.012])   # 积木底面高出下方顶面一个边长 + 1 cm
                        self.move(side, rot_at, 0.6)
                        self.rotate(side, tid, held_key, i, rot_at)
                        t0 = self.t
                    self.move(side, [x, y, zb + self.e / 2 + 0.004], 0.8)
                    self.hold_still(0.9)
                    tl.effects.append((self.t - self.d(0.9), self.t, "hover", {"x": x, "y": y, "z": zb}))
                    self.caption(t0, f"悬停确认 {tid}", "第一块先停在放置点上方，确认后再松手")
                    hovered = True
                    continue
                if not hovered:
                    self.move(side, [cur[0], cur[1], above[2]], 0.5)
                    self.move(side, above, 1.2)
                    if yawing:
                        rot_at = np.array([x, y, zb + 1.5 * self.e + 0.012])
                        self.move(side, rot_at, 0.6)
                        self.rotate(side, tid, held_key, i, rot_at)
                        t0 = self.t
                final = self.block_pos(st, held_key) if held_key else np.array([x, y, zb])
                down = final + np.array([0, 0, self.e / 2])
                self.move(side, down, 0.8 if not hovered else 0.3)
                self.move(side, down, 0.4, self.w_open)
                tl.holds.append((hold_t0, self.t, held_key, held_side))
                tl.snaps.append((self.t, i))
                tl.status_snaps.append((self.t, i))
                held_key, hovered = None, False
                self.move(side, down + np.array([0, 0, 0.10]), 0.6)
                self.move(side, self.rest(side), 0.9)
                web = -tgt.get("yaw", 0.0)
                self.caption(t0, f"放置 {tid}", f"第 {layer} 层" + (f" · 角度 {web:g}°" if tgt.get("rotate") else ""))
                continue
            tl.snaps.append((self.t, i))
        # 收尾：复检结果、环绕
        t0 = self.t
        tl.snaps.append((t0, len(s) - 1))
        for sd in (1, -1):
            self.t = t0
            self.move(sd, self.fold(sd), 1.6)
        self.t = t0 + self.d(6.0)
        tl.effects.append((t0 + self.d(1.0), self.t, "final", {}))
        tl.captions.append((t0, self.t, "搭建完成", "全部复检 PASS"))
        tl.end = self.t
        return tl


# ====================== 渲染 ======================

class Cam:
    def __init__(self, W: int, H: int, target: V3, dist: float, az_deg: float, el_deg: float, f_scale: float):
        az, el = math.radians(az_deg), math.radians(el_deg)
        self.pos = target + dist * np.array([math.cos(el) * math.sin(az), -math.cos(el) * math.cos(az), math.sin(el)])
        fwd = target - self.pos
        self.fwd = fwd / np.linalg.norm(fwd)
        r = np.cross(self.fwd, [0, 0, 1.0])
        self.right = r / np.linalg.norm(r)
        self.up = np.cross(self.right, self.fwd)
        self.W, self.H, self.f = W, H, f_scale * W

    def depth(self, p: V3) -> float:
        return float(np.dot(p - self.pos, self.fwd))

    def proj(self, p) -> Tuple[float, float]:
        v = np.asarray(p, float) - self.pos
        z = max(1e-4, float(np.dot(v, self.fwd)))
        return (self.W / 2 + self.f * float(np.dot(v, self.right)) / z,
                self.H / 2 - self.f * float(np.dot(v, self.up)) / z)

    def projs(self, pts) -> List[Tuple[float, float]]:
        return [self.proj(p) for p in pts]


def box_faces(c: V3, h: Sequence[float], yaw_deg: float = 0.0):
    a = math.radians(yaw_deg)
    R = np.array([[math.cos(a), -math.sin(a), 0], [math.sin(a), math.cos(a), 0], [0, 0, 1]])
    hx, hy, hz = h
    corners = [c + R @ np.array([sx * hx, sy * hy, sz * hz]) for sx in (-1, 1) for sy in (-1, 1) for sz in (-1, 1)]
    idx = lambda sx, sy, sz: ((sx > 0) * 4 + (sy > 0) * 2 + (sz > 0))
    faces = []
    for axis in range(3):
        for sgn in (-1, 1):
            n = R @ np.eye(3)[axis] * sgn
            quad = []
            for u, v in ((-1, -1), (1, -1), (1, 1), (-1, 1)):
                s = [0, 0, 0]
                s[axis] = sgn
                others = [k for k in range(3) if k != axis]
                s[others[0]], s[others[1]] = u, v
                quad.append(corners[idx(*s)])
            faces.append((n, quad))
    return faces, corners


def shade(rgb, n: V3, amb: float = 0.52) -> Tuple[int, int, int]:
    k = amb + (1 - amb) * max(0.0, float(np.dot(n, LIGHT)))
    return tuple(int(min(255, c * k)) for c in rgb)


class Renderer:
    def __init__(self, snaps: List[dict], tl: Timeline, W: int, H: int, ss: int = 2):
        self.s, self.tl = snaps, tl
        self.W, self.H, self.ss = W, H, ss
        s0 = snaps[0]
        self.e, self.zs = s0["edge_m"], s0["surface_z"]
        self.ox, self.oy = s0["board"]["origin_xy_m"]
        self.order = s0["order"]
        self.name = s0["name"]
        self.f_title, self.f_cap, self.f_sub = font(int(H * 0.036), True), font(int(H * 0.042), True), font(int(H * 0.026))
        self.f_list, self.f_big = font(int(H * 0.024)), font(int(H * 0.06), True)
        self.f_badge = font(int(H * 0.026 * ss), True)
        self.bg = self._background(W * ss, H * ss)

    @staticmethod
    def _background(W: int, H: int) -> Image.Image:
        y = np.linspace(0, 1, H)[:, None, None]
        top, bot = np.array([16, 20, 30]), np.array([44, 52, 70])
        img = (top + (bot - top) * y) * np.ones((1, W, 1))
        xv = np.linspace(-1, 1, W)[None, :, None]
        img *= 1 - 0.25 * (xv ** 2)
        return Image.fromarray(np.clip(img, 0, 255).astype(np.uint8))

    # ---------- 场景状态 ----------
    def snap_at(self, t: float) -> dict:
        idx = 0
        for ts, i in self.tl.snaps:
            if ts <= t:
                idx = i
        return self.s[idx]

    def status_snap_at(self, t: float) -> dict:
        idx = 0
        for ts, i in self.tl.status_snaps:
            if ts <= t:
                idx = i
        return self.s[idx]

    def held_at(self, t: float):
        for a, b, key, side in self.tl.holds:
            if a <= t < b:
                return key, side
        return None

    def focus_at(self, t: float) -> str:
        cur = ""
        for a, _, tid in self.tl.focus:
            if a <= t:
                cur = tid
        return cur

    def camera(self, t: float) -> Cam:
        T = self.tl.end
        az = -24 + 36 * math.sin(math.pi * t / T)
        el = 36 + 4 * math.sin(2 * math.pi * t / T)
        dist = 1.66
        fin = [e for e in self.tl.effects if e[2] == "final"]
        if fin and t >= fin[0][0]:
            u = ease((t - fin[0][0]) / (fin[0][1] - fin[0][0]))
            az += 55 * u
            el += 10 * u
            dist -= 0.30 * u
        else:
            u = 0.0
        tgt = np.array([0.02, lerp(-0.38, -0.36, u), self.zs + lerp(0.09, 0.05, u)])
        return Cam(self.W * self.ss, self.H * self.ss, tgt, dist, az, el, 1.05)

    # ---------- 几何 ----------
    def block_items(self, snap: dict, t: float):
        held = self.held_at(t)
        out = []
        for b in snap["blocks"]:
            c = np.array([b["x"], b["y"], b["z"] + self.e / 2])
            if held and b["key"] == held[0]:
                p, _ = self.tl.arm_at(held[1], t)
                c = p.copy()
                out.append((b["key"], b["color"], c, self.tl.arm_yaw(held[1], t)))
                continue
            out.append((b["key"], b["color"], c, b.get("yaw", 0.0)))
        return out

    def arm_geom(self, side: int, t: float):
        p, w = self.tl.arm_at(side, t)
        sh = np.array([0.105 * side, 0.10, self.zs + 0.36])
        wr = p + np.array([0, 0, 0.11])
        L1, L2 = 0.40, 0.40
        d = wr - sh
        dist = min(np.linalg.norm(d), L1 + L2 - 1e-3)
        u = d / np.linalg.norm(d)
        upp = np.array([0, 0, 1.0]) - u * u[2] + np.array([0.5 * side, 0.25, 0]) * 0.6
        upp -= u * np.dot(upp, u)
        upp /= np.linalg.norm(upp)
        a = math.acos(max(-1, min(1, (L1 ** 2 + dist ** 2 - L2 ** 2) / (2 * L1 * dist))))
        elbow = sh + L1 * (math.cos(a) * u + math.sin(a) * upp)
        wr = sh + u * dist
        return sh, elbow, wr, p, w, self.tl.arm_yaw(side, t)

    # ---------- 一帧 ----------
    def frame(self, t: float) -> Image.Image:
        ss = self.ss
        cam = self.camera(t)
        snap = self.snap_at(t)
        img = self.bg.copy()
        dr = ImageDraw.Draw(img, "RGBA")
        zt = self.zs - 0.008
        # 桌面
        tab = [np.array(p) for p in ((-0.62, -0.86, zt), (0.62, -0.86, zt), (0.62, 0.22, zt), (-0.62, 0.22, zt))]
        dr.polygon(cam.projs(tab), fill=(190, 160, 124))
        front = [tab[0], tab[1], tab[1] - [0, 0, 0.05], tab[0] - [0, 0, 0.05]]
        dr.polygon(cam.projs(front), fill=(120, 96, 70))
        # 底板
        hb = 0.17
        bfaces, _ = box_faces(np.array([self.ox, self.oy, self.zs - 0.004]), (hb, hb, 0.004))
        for n, q in bfaces:
            if np.dot(n, cam.pos - np.mean(q, axis=0)) > 0:
                dr.polygon(cam.projs(q), fill=shade((236, 236, 230), n, 0.7))
        for k in range(-4, 5):
            g = 0.04 * k
            a1, a2 = cam.proj((self.ox + g, self.oy - 0.16, self.zs)), cam.proj((self.ox + g, self.oy + 0.16, self.zs))
            b1, b2 = cam.proj((self.ox - 0.16, self.oy + g, self.zs)), cam.proj((self.ox + 0.16, self.oy + g, self.zs))
            wd = 2 * ss if k in (-4, 0, 4) else ss
            dr.line([a1, a2], fill=(170, 172, 178), width=wd)
            dr.line([b1, b2], fill=(170, 172, 178), width=wd)
        blocks = self.block_items(snap, t)
        arms = {sd: self.arm_geom(sd, t) for sd in (1, -1)}
        # 阴影
        self._shadows(img, cam, blocks, arms)
        dr = ImageDraw.Draw(img, "RGBA")
        # 画家算法：远的先画
        items: List[Tuple[float, Callable[[], None]]] = []

        def add_box(c, h, rgb, yaw=0.0, edge=None, amb=0.52):
            faces, _ = box_faces(np.asarray(c, float), h, yaw)
            for n, q in faces:
                fc = np.mean(q, axis=0)
                if np.dot(n, cam.pos - fc) <= 0:
                    continue
                col = shade(rgb, n, amb)
                ec = edge or tuple(max(0, int(v * 0.55)) for v in col)
                pts = cam.projs(q)
                items.append((cam.depth(fc), lambda pts=pts, col=col, ec=ec: dr.polygon(pts, fill=col, outline=ec, width=ss)))

        for key, color, c, yaw in blocks:
            edge = (110, 110, 120) if color == "black" else None
            add_box(c, (self.e / 2,) * 3, COLORS[color], yaw, edge)
        # 机器人身体和头
        add_box((0, 0.12, self.zs + 0.20), (0.075, 0.055, 0.21), (200, 205, 215), amb=0.5)
        add_box((0, 0.11, self.zs + 0.47), (0.055, 0.045, 0.045), (225, 228, 235), amb=0.5)
        lens = np.array([0, 0.064, self.zs + 0.47])
        items.append((cam.depth(lens) - 0.001, lambda: self._disc(dr, cam, lens, 0.018, (20, 24, 32))))
        items.append((cam.depth(lens) - 0.002, lambda: self._disc(dr, cam, lens, 0.008, (60, 160, 230))))
        for sd, (sh, el, wr, p, w, gy) in arms.items():
            for a, b, r, col in ((sh, el, 0.032, ARM_MID), (el, wr, 0.027, ARM_MID), (wr, p + [0, 0, 0.05], 0.02, ARM_DARK)):
                items.append((cam.depth((a + b) / 2), lambda a=a, b=b, r=r, col=col: self._capsule(dr, cam, a, b, r, col)))
            for j, r in ((sh, 0.04), (el, 0.034)):
                items.append((cam.depth(j) - 0.01, lambda j=j, r=r: self._disc(dr, cam, j, r, (70, 78, 96))))
            ox = np.array([math.cos(math.radians(gy)), math.sin(math.radians(gy)), 0.0])
            add_box(p + [0, 0, 0.062], (0.045, 0.016, 0.012), ARM_DARK, gy)
            for s2 in (-1, 1):
                add_box(p + s2 * (w / 2 + 0.005) * ox + [0, 0, 0.022], (0.005, 0.011, 0.032), (80, 86, 100), gy)
        items.sort(key=lambda it: -it[0])
        for _, fn in items:
            fn()
        # 叠加层：目标虚影、扫描光、徽章
        ov = Image.new("RGBA", img.size, (0, 0, 0, 0))
        od = ImageDraw.Draw(ov)
        focus = self.focus_at(t)
        held = self.held_at(t)
        for tid, tg in snap["targets"].items():
            if tg["status"] in ("PASS", "placed") or (tg.get("key") and False):
                continue
            c = np.array([tg["x"], tg["y"], tg["z_base"] + self.e / 2])
            pulse = 0.5 + 0.5 * math.sin(t * 5)
            col = COLORS[tg["color"]]
            alpha = int(150 + 90 * pulse) if tid == focus else 90
            self._wire(od, cam, c, col if tid != focus else ACCENT, alpha, 2 * ss if tid != focus else 3 * ss,
                       yaw=tg.get("yaw", 0.0))
        for t0, t1, kind, prm in self.tl.effects:
            if not (t0 <= t < t1):
                continue
            u = (t - t0) / max(1e-6, t1 - t0)
            if kind == "scan":
                self._scan(od, cam, blocks, prm.get("key"), u)
            elif kind == "box" and prm.get("key"):
                c = next((b[2] for b in blocks if b[0] == prm["key"]), None)
                if c is not None:
                    self._wire(od, cam, c, prm.get("rgb", ACCENT), int(255 * (1 - 0.3 * u)), 3 * ss, grow=0.006)
            elif kind == "wrist":
                p, _ = self.tl.arm_at(prm["side"], t)
                c = next((b[2] for b in blocks if b[0] == prm["key"]), None)
                if c is not None:
                    self._cone(od, cam, p + [0, 0, 0.05], c + [0, 0, self.e / 2], 0.035, (120, 230, 255, 60))
            elif kind == "rotate":
                self._rotate_fx(od, cam, prm, t, t0, t1)
            elif kind == "hover":
                ring = [cam.proj((prm["x"] + 0.035 * math.cos(a), prm["y"] + 0.035 * math.sin(a), prm["z"] + 0.001))
                        for a in np.linspace(0, 2 * math.pi, 40)]
                od.line(ring + [ring[0]], fill=(255, 220, 80, 230), width=3 * ss)
        for t0, t1, kind, prm in self.tl.effects:
            if kind == "pass" and t0 <= t < t1:
                c = next((b[2] for b in blocks if b[0] == prm["key"]), None)
                if c is not None:
                    self._badge(od, cam, c + [0, 0, self.e / 2], (t - t0) / (t1 - t0))
        img = Image.alpha_composite(img.convert("RGBA"), ov)
        img = img.resize((self.W, self.H), Image.LANCZOS).convert("RGB")
        self._hud(img, t, self.status_snap_at(t), focus)
        return img

    # ---------- 画小部件 ----------
    def _rotate_fx(self, od, cam, prm, t, t0, t1):
        ss = self.ss
        z = prm["z"] + 0.001
        cx, cy = prm["x"], prm["y"]
        a0, a1 = prm["from"], prm["to"]
        u = ease(min(1.0, (t - t0) / max(1e-6, prm["end"] - t0)))
        a_now = lerp(a0, a1, u)
        fade = 1.0 - max(0.0, (t - (t1 - 0.6)) / 0.6)
        al = int(255 * fade)
        r = 0.055
        ring = [cam.proj((cx + r * math.cos(math.radians(a)), cy + r * math.sin(math.radians(a)), z))
                for a in np.linspace(0, 360, 60)]
        od.line(ring + [ring[0]], fill=(255, 255, 255, int(70 * fade)), width=ss)
        for a, col in ((a0, (200, 200, 210)), (a1, (255, 205, 90))):      # 起始方向、目标方向
            od.line([cam.proj((cx, cy, z)), cam.proj((cx + r * math.cos(math.radians(a)), cy + r * math.sin(math.radians(a)), z))],
                     fill=col + (al,), width=2 * ss)
        if abs(a_now - a0) > 0.5:
            arc = [cam.proj((cx + 0.8 * r * math.cos(math.radians(a)), cy + 0.8 * r * math.sin(math.radians(a)), z))
                   for a in np.linspace(a0, a_now, 24)]
            od.line(arc, fill=(255, 205, 90, al), width=4 * ss, joint="curve")
            tip = arc[-1]
            od.ellipse([tip[0] - 5 * ss, tip[1] - 5 * ss, tip[0] + 5 * ss, tip[1] + 5 * ss], fill=(255, 205, 90, al))
        lp = cam.proj((cx + 1.35 * r * math.cos(math.radians(a1)), cy + 1.35 * r * math.sin(math.radians(a1)), z))
        od.text((lp[0] - 30 * ss, lp[1] - 14 * ss), f"{prm['web']:g}°", fill=(255, 225, 120, al), font=self.f_badge,
                stroke_width=2 * ss, stroke_fill=(40, 30, 0, al))

    def _disc(self, dr, cam, c, r, col):
        u, v = cam.proj(c)
        rp = cam.f * r / max(1e-3, cam.depth(c))
        dr.ellipse([u - rp, v - rp, u + rp, v + rp], fill=col)

    def _capsule(self, dr, cam, a, b, r, col):
        pa, pb = cam.proj(a), cam.proj(b)
        wpx = 2 * cam.f * r / max(1e-3, (cam.depth(a) + cam.depth(b)) / 2)
        dark = tuple(int(c * 0.7) for c in col)
        light = tuple(min(255, int(c * 1.45)) for c in col)
        dr.line([pa, pb], fill=dark, width=int(wpx))
        for p in (pa, pb):
            dr.ellipse([p[0] - wpx / 2, p[1] - wpx / 2, p[0] + wpx / 2, p[1] + wpx / 2], fill=dark)
        off = wpx * 0.12
        dr.line([(pa[0] - off, pa[1] - off), (pb[0] - off, pb[1] - off)], fill=col, width=int(wpx * 0.6))
        dr.line([(pa[0] - 2 * off, pa[1] - 2 * off), (pb[0] - 2 * off, pb[1] - 2 * off)], fill=light,
                width=max(1, int(wpx * 0.15)))

    def _wire(self, od, cam, c, col, alpha, width, grow=0.0, yaw=0.0):
        h = self.e / 2 + grow
        _, corners = box_faces(np.asarray(c, float), (h, h, h), yaw)
        P = cam.projs(corners)
        for i in range(8):
            for j in range(i + 1, 8):
                if bin(i ^ j).count("1") == 1:
                    od.line([P[i], P[j]], fill=tuple(col) + (alpha,), width=width)

    def _cone(self, od, cam, apex, center, r, rgba):
        ring = [cam.proj(center + [r * math.cos(a), r * math.sin(a), 0]) for a in np.linspace(0, 2 * math.pi, 24)]
        a = cam.proj(apex)
        for k in range(len(ring) - 1):
            od.polygon([a, ring[k], ring[k + 1]], fill=rgba)

    def _scan(self, od, cam, blocks, key, u):
        head = np.array([0, 0.064, self.zs + 0.47])
        if key:
            c = next((b[2] for b in blocks if b[0] == key), None)
            if c is None:
                return
            self._cone(od, cam, head, c + [0, 0, self.e / 2], 0.04, (80, 220, 255, int(70 * math.sin(math.pi * u))))
            return
        # 整片扫过：光带从取料区扫到底板
        y = lerp(-0.66, -0.16, u)
        quad = [cam.proj((x, y + dy, self.zs + 0.001)) for x, dy in ((-0.3, -0.015), (0.32, -0.015), (0.32, 0.015), (-0.3, 0.015))]
        a = int(150 * math.sin(math.pi * u))
        od.polygon(quad, fill=(80, 220, 255, a))
        hp = cam.proj(head)
        od.polygon([hp, quad[0], quad[1]], fill=(80, 220, 255, a // 4))

    def _badge(self, od, cam, top, u):
        rise = 0.02 + 0.05 * ease(min(1, u * 1.5))
        p = cam.proj(top + [0, 0, rise])
        sc = ease(min(1, u * 3)) * (1 + 0.15 * math.sin(min(1, u * 3) * math.pi))
        a = int(255 * (1 - max(0, (u - 0.75) / 0.25)))
        r = 26 * self.ss * sc
        if r < 2:
            return
        od.ellipse([p[0] - r, p[1] - r, p[0] + r, p[1] + r], fill=(60, 190, 100, a), outline=(255, 255, 255, a), width=self.ss * 2)
        ck = [(p[0] - 0.45 * r, p[1] + 0.02 * r), (p[0] - 0.1 * r, p[1] + 0.38 * r), (p[0] + 0.5 * r, p[1] - 0.35 * r)]
        od.line(ck, fill=(255, 255, 255, a), width=max(2, int(r * 0.2)), joint="curve")
        od.text((p[0] + r * 1.15, p[1] - r * 0.55), "PASS", fill=(255, 255, 255, a), font=self.f_badge,
                stroke_width=self.ss * 2, stroke_fill=(30, 120, 60, a))

    def _shadows(self, img, cam, blocks, arms):
        k = 4                                     # 阴影在 1/4 分辨率上画，再模糊放大
        W, H = img.size[0] // k, img.size[1] // k
        m = Image.new("L", (W, H), 0)
        md = ImageDraw.Draw(m)
        z0 = self.zs

        def sp(p):
            p = np.asarray(p, float)
            q = p - LIGHT * (p[2] - z0) / LIGHT[2]
            u, v = cam.proj(q)
            return u / k, v / k

        for _, _, c, yaw in blocks:
            if c[2] - self.e / 2 > z0 + 0.003:    # 叠在上面的块：阴影照样投到桌面，淡一点
                pass
            faces, _ = box_faces(c, (self.e / 2,) * 3, yaw)
            for _, q in faces:
                md.polygon([sp(p) for p in q], fill=170)
        for c, h in (((0, 0.12, self.zs + 0.20), (0.075, 0.055, 0.21)), ((0, 0.11, self.zs + 0.47), (0.055, 0.045, 0.045))):
            faces, _ = box_faces(np.array(c), h)
            for _, q in faces:
                md.polygon([sp(p) for p in q], fill=150)
        for sh, el, wr, p, w, gy in arms.values():
            for a, b, r in ((sh, el, 0.032), (el, wr, 0.027), (wr, p, 0.02)):
                pa, pb = sp(a), sp(b)
                wpx = 2 * cam.f * r / max(1e-3, cam.depth(a)) / k
                md.line([pa, pb], fill=120, width=max(1, int(wpx)))
            for s2 in (-1, 1):
                fp = p + s2 * w / 2 * np.array([math.cos(math.radians(gy)), math.sin(math.radians(gy)), 0.0])
                md.ellipse([*[v - 3 for v in sp(fp)], *[v + 3 for v in sp(fp)]], fill=120)
        m = m.filter(ImageFilter.GaussianBlur(3)).resize(img.size, Image.BILINEAR)
        dark = Image.new("RGB", img.size, (30, 24, 20))
        img.paste(Image.composite(dark, img, m.point(lambda v: int(v * 0.55))))

    # ---------- 文字 ----------
    def _hud(self, img: Image.Image, t: float, snap: dict, focus: str) -> None:
        W, H = img.size
        ov = Image.new("RGBA", img.size, (0, 0, 0, 0))
        d = ImageDraw.Draw(ov)
        pad = int(H * 0.025)
        d.text((pad, pad), "fastbuild · 模拟搭建", fill=(255, 255, 255, 235), font=self.f_title)
        d.text((pad, pad + int(H * 0.05)), self.name, fill=(200, 210, 225, 220), font=self.f_sub)
        # 底部字幕
        cap = next(((m, s) for a, b, m, s in self.tl.captions if a <= t < b), None) or \
            next(((m, s) for a, b, m, s in reversed(self.tl.captions) if a <= t), ("", ""))
        if cap[0]:
            y0 = H - int(H * 0.15)
            d.rounded_rectangle([pad, y0, int(W * 0.40), H - pad], radius=int(H * 0.02), fill=(10, 14, 22, 170))
            d.rectangle([pad, y0, pad + int(H * 0.008), H - pad], fill=ACCENT + (255,))
            d.text((pad + int(H * 0.03), y0 + int(H * 0.012)), cap[0], fill=(255, 255, 255, 255), font=self.f_cap)
            d.text((pad + int(H * 0.03), y0 + int(H * 0.068)), cap[1], fill=(170, 200, 230, 255), font=self.f_sub)
        # 右侧状态栏
        pw = int(W * 0.21)
        x0 = W - pw - pad
        rows = len(self.order)
        rh = int(H * 0.045)
        y0 = pad
        d.rounded_rectangle([x0, y0, W - pad, y0 + rh * (rows + 2) + pad], radius=int(H * 0.02), fill=(10, 14, 22, 170))
        npass = sum(1 for k in self.order if snap["targets"][k]["status"] == "PASS")
        d.text((x0 + pad, y0 + int(rh * 0.25)), f"复检 PASS  {npass}/{rows}", fill=(255, 255, 255, 255), font=self.f_list)
        bx0, bx1, by = x0 + pad, W - 2 * pad, y0 + int(rh * 1.15)
        d.rounded_rectangle([bx0, by, bx1, by + int(H * 0.01)], radius=4, fill=(60, 66, 80, 255))
        if npass:
            d.rounded_rectangle([bx0, by, bx0 + (bx1 - bx0) * npass / rows, by + int(H * 0.01)], radius=4,
                                fill=STATUS_RGB["PASS"] + (255,))
        held = self.held_at(t)
        for i, k in enumerate(self.order):
            tg = snap["targets"][k]
            st = tg["status"]
            yy = y0 + rh * (i + 1.6)
            if k == focus and st != "PASS":
                d.rounded_rectangle([x0 + pad // 2, yy - 4, W - pad - pad // 2, yy + rh - 6], radius=6, fill=ACCENT + (50,))
            sq = int(rh * 0.5)
            d.rounded_rectangle([x0 + pad, yy + rh * 0.12, x0 + pad + sq, yy + rh * 0.12 + sq], radius=3,
                                fill=COLORS[tg["color"]] + (255,), outline=(255, 255, 255, 120))
            lab = {"PASS": "PASS", "placed": "已放", "pending": "待搭", "FAIL": "失败", "holding": "手里"}.get(st, st)
            if st == "pending" and k == focus:
                lab = "抓取中" if held else "进行中"
            d.text((x0 + pad + sq + 10, yy), f"{k}", fill=(235, 238, 245, 255), font=self.f_list)
            if tg.get("rotate"):
                d.text((x0 + pad + sq + 10 + int(H * 0.115), yy), f"{-tg.get('yaw', 0.0):g}°",
                       fill=(255, 205, 90, 255), font=self.f_list)
            d.text((x0 + pw - pad - int(H * 0.09), yy), f"L{tg['layer']} {lab}", fill=STATUS_RGB.get(st if not (st == "pending" and k == focus) else "picking", (200, 200, 200)) + (255,), font=self.f_list)
        # 结尾横幅
        fin = [e for e in self.tl.effects if e[2] == "final"]
        if fin and t >= fin[0][0]:
            u = ease((t - fin[0][0]) / 0.8)
            txt = f"{npass}/{rows} 块全部复检 PASS"
            bw = d.textlength(txt, font=self.f_big)
            cx, cy = W / 2 - pw / 2 + 0, H * 0.25
            a = int(230 * u)
            d.rounded_rectangle([cx - bw / 2 - 36, cy - 56, cx + bw / 2 + 36, cy + 56], radius=22,
                                fill=(20, 110, 60, int(200 * u)), outline=(255, 255, 255, a), width=3)
            d.text((cx - bw / 2, cy - self.f_big.size * 0.66), txt, fill=(255, 255, 255, a), font=self.f_big)
        img.paste(Image.alpha_composite(img.convert("RGBA"), ov).convert("RGB"))


def render_segment(job) -> str:
    """子进程：渲染 [lo, hi) 帧，编码成一段 MP4。"""
    import imageio_ffmpeg
    run, speed, W, H, ss, fps, lo, hi, out = job
    snaps = [json.loads(l) for l in (Path(run) / "states.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
    tl = Builder(snaps, speed).build()
    r = Renderer(snaps, tl, W, H, ss)
    cmd = [imageio_ffmpeg.get_ffmpeg_exe(), "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "rgb24",
           "-s", f"{W}x{H}", "-r", str(fps), "-i", "-", "-c:v", "libx264", "-crf", "18", "-preset", "medium",
           "-pix_fmt", "yuv420p", "-g", str(fps * 2), out]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    for i in range(lo, hi):
        proc.stdin.write(r.frame(i / fps).tobytes())
    proc.stdin.close()
    if proc.wait() != 0:
        raise RuntimeError(f"ffmpeg 失败：{out}")
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("run_dir")
    ap.add_argument("--size", default="1920x1080")
    ap.add_argument("--workers", type=int, default=12)
    ap.add_argument("--fps", type=int, default=30)
    ap.add_argument("--speed", type=float, default=1.5)
    ap.add_argument("--ss", type=int, default=2)
    ap.add_argument("--preview", default=None, help="只出这些时刻（秒）的 PNG，逗号分隔")
    ap.add_argument("--out", default=None)
    a = ap.parse_args()
    run = Path(a.run_dir)
    snaps = [json.loads(l) for l in (run / "states.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
    tl = Builder(snaps, a.speed).build()
    W, H = (int(v) for v in a.size.lower().split("x"))
    r = Renderer(snaps, tl, W, H, a.ss)
    print(f"动画长度 {tl.end:.1f} s，{int(tl.end * a.fps)} 帧", flush=True)
    if a.preview:
        for s in a.preview.split(","):
            p = run / f"preview_{float(s):05.1f}.png"
            r.frame(float(s)).save(p)
            print(p)
        return 0
    import imageio_ffmpeg
    from concurrent.futures import ProcessPoolExecutor
    out = Path(a.out) if a.out else run / "sim_pass_3d.mp4"
    n = int(tl.end * a.fps)
    k = max(1, a.workers)
    bounds = [(n * j // k, n * (j + 1) // k) for j in range(k)]
    seg_dir = run / "_segments"
    seg_dir.mkdir(exist_ok=True)
    jobs = [(str(run), a.speed, W, H, a.ss, a.fps, lo, hi, str(seg_dir / f"seg_{j:02d}.mp4")) for j, (lo, hi) in enumerate(bounds)]
    with ProcessPoolExecutor(k) as ex:
        for seg in ex.map(render_segment, jobs):
            print("段完成", seg, flush=True)
    lst = seg_dir / "list.txt"
    lst.write_text("".join(f"file '{Path(j[-1]).resolve().as_posix()}'\n" for j in jobs), encoding="utf-8")
    subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), "-y", "-loglevel", "error", "-f", "concat", "-safe", "0",
                    "-i", str(lst), "-c", "copy", "-movflags", "+faststart", str(out)], check=True)
    for j in jobs:
        Path(j[-1]).unlink()
    lst.unlink()
    seg_dir.rmdir()
    print(out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
