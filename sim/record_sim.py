"""把 fastbuild 的模拟搭建录成动图（GIF），外加逐帧 PNG 和运行日志。

不改 team-repo 任何文件：在进程内调用 fastbuild.cli，并给 harness.official.OfficialFlow.run 套一层，
每次调一步模拟的官方流程（detect / demo / tri / pre / grasp / place_block / ...）后，
按当时的 sim_world.json 渲染一帧（头部相机俯视图 + 底板和目标框 + 最近的腕部图 + 每块状态）。

    python record_sim.py [布局.json] [--out 输出目录]

默认布局是 team-repo/block-lab/block-layout.v3.demo.json，输出到本脚本所在目录下 run_<时间>/。
"""
from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import sys
import time
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont

HERE = Path(__file__).resolve().parent
REPO = HERE.parent / "team-repo"
sys.path.insert(0, str(REPO))

from fastbuild import cli as fcli          # noqa: E402
from fastbuild import simcam               # noqa: E402
from harness import official, simflow      # noqa: E402

FONT_PATH = "C:/Windows/Fonts/msyh.ttc"
STATUS_RGB = {"PASS": (60, 170, 90), "placed": (230, 170, 40), "pending": (150, 150, 150), "FAIL": (210, 60, 60)}
PHASE_ZH = {"plan": "规划抓取", "up": "上电就位", "detect": "头部相机识别", "demo": "腕部相机看块", "tri": "腕部三角化定位",
            "pre": "抓取预位", "grasp": "抓取", "place_block": "放置", "retreat": "后撤", "down": "收臂",
            "verify": "复检"}


def font(size: int) -> ImageFont.FreeTypeFont:
    try:
        return ImageFont.truetype(FONT_PATH, size)
    except OSError:
        return ImageFont.load_default()


def status_of(t: dict) -> str:
    """账本里的状态 → 画面上的状态：复检 PASS 的记为 PASS。"""
    st = t.get("status", "pending")
    v = t.get("verify") or {}
    if st == "verified":
        return "PASS" if v.get("result") == "PASS" else "FAIL"
    if st == "failed":
        return "FAIL"
    return st


class Recorder:
    def __init__(self, out: Path):
        self.out = out
        self.frames_dir = out / "frames"
        self.frames_dir.mkdir(parents=True, exist_ok=True)
        self.frames: list[tuple[Image.Image, int]] = []
        self.build_dir: Path | None = None
        self.last_wrist: np.ndarray | None = None
        self.last_wrist_name = ""
        self.t0 = time.time()
        self.f_big, self.f_mid, self.f_small = font(30), font(22), font(18)

    # ---------- 读当前状态 ----------
    def build(self) -> dict:
        return json.loads((self.build_dir / "build.json").read_text(encoding="utf-8"))

    def world_path(self) -> Path:
        return self.build_dir / "sim" / "sim_world.json"

    # ---------- 画一帧 ----------
    def frame(self, caption: str, ok: bool | None, hold_ms: int = 700, current: str = "") -> None:
        b = self.build()
        world = simflow.load_world(self.world_path())
        head = Image.fromarray(simcam.render_head(world, seed=1)).convert("RGBA")
        over = Image.new("RGBA", head.size, (0, 0, 0, 0))
        d = ImageDraw.Draw(over)
        board = b["board"]
        ox, oy = board["origin_xy_m"]
        e = board["edge_m"]
        ex, ey = board["ex"], board["ey"]

        def uv(i: float, j: float):
            x = ox + (ex[0] * i + ey[0] * j) * e
            y = oy + (ex[1] * i + ey[1] * j) * e
            return simflow.project(world, x, y)

        for k in range(-4, 5):                                   # 8×8 实体底板格线
            d.line([uv(k, -4), uv(k, 4)], fill=(255, 255, 255, 70), width=1)
            d.line([uv(-4, k), uv(4, k)], fill=(255, 255, 255, 70), width=1)
        d.rectangle([uv(-4, 4), uv(4, -4)], outline=(255, 255, 255, 160), width=2)
        k_px = world["camera"]["px_per_m"]
        half = e * k_px / 2
        for tid, t in b["targets"].items():                      # 目标框：颜色表示状态，当前这块加青色框和名字
            u, v = simflow.project(world, t["world"]["x_m"], t["world"]["y_m"])
            st = status_of(t)
            col = STATUS_RGB.get(st, (200, 200, 200))
            lift = (t.get("layer", 1) - 1) * 6                   # 上层的框稍微错开，叠着也看得见
            box = [u - half + lift, v - half - lift, u + half + lift, v + half - lift]
            if tid == current:
                d.rectangle([box[0] - 4, box[1] - 4, box[2] + 4, box[3] + 4], outline=(0, 230, 255, 255), width=4)
                d.text((box[0], box[1] - 30), tid, fill=(0, 230, 255, 255), font=self.f_mid,
                       stroke_width=3, stroke_fill=(0, 0, 0, 255))
            d.rectangle(box, outline=col + (255,), width=3)
        head = Image.alpha_composite(head, over).convert("RGB")
        # 只取底板和取料区附近，放大成 16:9
        pts = [uv(-5.5, -5.5), uv(5.5, 5.5)]
        pts += [simflow.project(world, *bk["home"]) for bk in world["blocks"] if bk.get("home")]
        us, vs = [q[0] for q in pts], [q[1] for q in pts]
        u0, u1, v0, v1 = min(us) - 2 * half, max(us) + 2 * half, min(vs) - 2 * half, max(vs) + 3 * half
        cu, cv = (u0 + u1) / 2, (v0 + v1) / 2
        hw = max(u1 - u0, (v1 - v0) * 16 / 9) / 2
        hh = hw * 9 / 16
        head = head.crop((int(cu - hw), int(cv - hh), int(cu + hw), int(cv + hh)))

        W, H = 1440, 640
        img = Image.new("RGB", (W, H), (24, 26, 30))
        img.paste(head.resize((960, 540)), (0, 80))
        dd = ImageDraw.Draw(img)
        name = b["layout"]["name"]
        dd.text((16, 8), f"fastbuild 模拟搭建  {name}", fill=(235, 235, 235), font=self.f_mid)
        mark = {True: ("（成功）", (90, 200, 120)), False: ("（失败）", (230, 80, 80)), None: ("", (235, 235, 235))}[ok]
        dd.text((16, 40), f"{caption} {mark[0]}", fill=mark[1], font=self.f_big if len(caption) < 40 else self.f_mid)
        # 右栏：腕部图
        x0 = 975
        dd.text((x0, 84), f"腕部相机 {self.last_wrist_name}", fill=(200, 200, 200), font=self.f_small)
        if self.last_wrist is not None:
            img.paste(Image.fromarray(self.last_wrist).resize((448, 252)), (x0, 110))
        else:
            dd.rectangle([x0, 110, x0 + 448, 362], outline=(80, 80, 80))
        # 右栏：每块状态
        y = 375
        held = b.get("holding")
        held_id = held.get("id") if isinstance(held, dict) else held
        dd.text((x0, y), f"手里：{held_id or '—'}", fill=(220, 220, 220), font=self.f_small)
        y += 28
        order = b["plan"]["order"]
        for tid in order:
            t = b["targets"][tid]
            st = status_of(t)
            dd.rectangle([x0, y + 4, x0 + 14, y + 18], fill=STATUS_RGB.get(st, (200, 200, 200)))
            dd.text((x0 + 22, y), f"{tid:<9} 第{t.get('layer', 1)}层  {st}", fill=(225, 225, 225), font=self.f_small)
            y += 24
        npass = sum(1 for t in b["targets"].values() if status_of(t) == "PASS")
        dd.text((x0, H - 34), f"PASS {npass}/{len(order)}    用时 {time.time() - self.t0:5.1f} s（模拟器时间）",
                fill=(200, 200, 200), font=self.f_small)
        n = len(self.frames)
        img.save(self.frames_dir / f"{n:04d}.png")
        self.frames.append((img, hold_ms))

    def save_gif(self, path: Path) -> None:
        imgs = [f.resize((1080, 480)).quantize(colors=128, method=Image.Quantize.MEDIANCUT) for f, _ in self.frames]
        durs = [ms for _, ms in self.frames]
        imgs[0].save(path, save_all=True, append_images=imgs[1:], duration=durs, loop=0, optimize=True)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("layout", nargs="?", default=str(REPO / "block-lab" / "block-layout.v3.demo.json"))
    ap.add_argument("--out", default=None)
    a = ap.parse_args()
    out = Path(a.out) if a.out else HERE / time.strftime("run_%Y%m%d_%H%M%S")
    out.mkdir(parents=True, exist_ok=True)
    os.environ["FASTBUILD_RUN_DIR"] = str(out / "runs")
    rec = Recorder(out)
    log = open(out / "run_log.jsonl", "w", encoding="utf-8")

    orig_run = official.OfficialFlow.run
    snap_f = open(out / "states.jsonl", "w", encoding="utf-8")

    def snapshot(phase: str, args: list, ok, tid: str, sim_key) -> None:
        """每步之后的场景快照，给 render3d.py 做 3D 动画用。"""
        b = rec.build()
        w = simflow.load_world(rec.world_path())
        snap_f.write(json.dumps({
            "t": round(time.time() - rec.t0, 2), "phase": phase, "args": args, "ok": ok, "target": tid,
            "sim_key": sim_key, "held": w.get("held"),
            "blocks": [{k: bk[k] for k in ("key", "color", "x", "y", "z", "yaw") if k in bk} for bk in w["blocks"]],
            "edge_m": w["edge_m"], "surface_z": w["surface_z"], "board": b["board"], "name": b["layout"]["name"],
            "order": b["plan"]["order"],
            "targets": {k: {"color": t["color"], "layer": t.get("layer", 1), "x": t["world"]["x_m"],
                            "y": t["world"]["y_m"], "z_base": t.get("z_base_m"), "status": status_of(t),
                            "yaw": t["world"].get("yaw_deg", 0.0), "rotate": bool(t.get("rotate")),
                            "key": ((t.get("verify") or {}).get("detail") or {}).get("key")}
                        for k, t in b["targets"].items()},
        }, ensure_ascii=False) + "\n")
        snap_f.flush()

    def run(self, phase, args=(), timeout_s=300.0):
        res = orig_run(self, phase, args, timeout_s)
        try:
            ok = bool(res.ok)
        except Exception:
            ok = None
        sim_dir = rec.world_path().parent / "sim_images"
        if phase in ("demo", "pre") and sim_dir.is_dir():
            npys = sorted(sim_dir.glob(f"fast_{phase}_*.npy"), key=lambda p: p.stat().st_mtime)
            if npys:
                rec.last_wrist = np.load(npys[-1])
                rec.last_wrist_name = f"（{phase}）"
        tgt = (json.loads(Path(self.state_path).read_text(encoding="utf-8")).get("target") or {}) \
            if Path(self.state_path).is_file() else {}
        cur = rec.build().get("action") or {}
        tid = cur.get("id") or cur.get("target") or ""
        rec.frame(f"{PHASE_ZH.get(phase, phase)}  {tid}".strip(), ok, current=tid)
        snapshot(phase, [str(x) for x in args], ok, tid, tgt.get("key"))
        log.write(json.dumps({"t": round(time.time() - rec.t0, 2), "phase": phase, "ok": ok,
                              "target": tid, "sim_target": tgt.get("key")}, ensure_ascii=False) + "\n")
        log.flush()
        return res

    official.OfficialFlow.run = run

    def call(*argv) -> dict:
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = fcli.main(list(argv))
        txt = buf.getvalue()
        log.write(json.dumps({"cmd": list(argv), "code": code, "out": txt[-4000:]}, ensure_ascii=False) + "\n")
        try:
            return json.loads(txt)
        except json.JSONDecodeError:
            return {"raw": txt, "code": code}

    r = call("start", a.layout, "--sim")
    if not r.get("ok"):
        print(json.dumps(r, ensure_ascii=False, indent=1))
        return 1
    rec.build_dir = Path(r["build_dir"])
    rec.frame("开始：取料区备好积木，底板为空", None, 1500)
    snapshot("start", [], None, "", None)

    for _ in range(30):
        b = rec.build()
        if all(status_of(t) == "PASS" for t in b["targets"].values()):
            break
        r = call("auto", "--max-blocks", "1")
        if r.get("status") not in ("done",):
            rec.frame(f"停下：{r.get('status')} {r.get('message', '')[:40]}", False, 2500)
            break
    b = rec.build()
    npass = sum(1 for t in b["targets"].values() if status_of(t) == "PASS")
    total = len(b["targets"])
    passed = npass == total
    rec.frame(f"完成：{npass}/{total} 块全部复检 PASS" if passed else f"未完成：PASS {npass}/{total}", passed, 4000)
    snapshot("end", [], passed, "", None)
    snap_f.close()
    gif = out / ("sim_pass.gif" if passed else "sim_fail.gif")
    rec.save_gif(gif)
    rec.frames[-1][0].save(out / "final.png")
    summary = {"layout": a.layout, "build_id": b["build_id"], "pass": npass, "total": total, "passed": passed,
               "frames": len(rec.frames), "seconds": round(time.time() - rec.t0, 1), "gif": str(gif)}
    (out / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=1))
    return 0 if passed else 2


if __name__ == "__main__":
    sys.exit(main())
