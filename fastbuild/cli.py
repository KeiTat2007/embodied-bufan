"""fastbuild 命令行：和 harness 的搭建命令同名同用法，另有 auto（真机也能用）、vision、report。

    python3 -m fastbuild.cli start <布局> --sim [场景.json]     # 模拟
    python3 -m fastbuild.cli start <布局> --live                # 真机（主控 Ubuntu）
    python3 -m fastbuild.cli auto [--max-blocks N]               # 自动搭：开始时放行一次
    python3 -m fastbuild.cli pick <id> --click                   # auto 停下要输入时，B 在弹出的图上框或点
    python3 -m fastbuild.cli pick <id> [--bbox ...|--uv ...]     # 没有桌面时，B 看图口头给坐标
    python3 -m fastbuild.cli status [--text]
    python3 -m fastbuild.cli vision <图片> --kind head|wrist      # 现场调颜色阈值（不动机器人）
    python3 -m fastbuild.cli pb <图片> --color red [--kind wrist] # 现场测 PhysBrain（不动机器人）
    python3 -m fastbuild.cli report [--text]                     # 耗时报表

退出码和 harness 一样：0 完成；1 没成功或被拒绝；2 输入或环境有问题；3 等输入；4 结果未知、已锁住。
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Sequence, Tuple

from harness import actions as A
from harness import cli_build as HB
from harness import store
from harness.config import ConfigError
from harness.layout import LayoutFormatError
from harness.ledger import recent_events
from harness.official import OfficialError

from . import clicker, flow, runtime, timing
from . import vision as V
from .config import load_fast
from .physbrain import PhysBrain

EXIT_BY_STATUS = HB.EXIT_BY_STATUS
finite_float = HB.finite_float
EXIT_INPUT = HB.EXIT_INPUT
ENV_ERRORS = HB.ENV_ERRORS


def _err(message: str, **extra: Any) -> Tuple[int, Dict[str, Any]]:
    return EXIT_INPUT, {"ok": False, "status": "error", "error": message, **extra}


# 放行保留的情形只有：同一搭建、同一参数下的正常分块（auto 自己管）、等待补点后的续抓或续放、
# 复检 PASS、看取料区。其他命令（收工、收手放弃、解锁、重置、手动 up）以及任何失败、被拒、结果未知，一律收回。
KEEP_GRANT_ON = {"pick": ("done", "need_input"), "place": ("done",), "verify": ("done",), "observe": ("done", "failed"),
                 "auto": ("done", "need_input")}


def keep_grant(command: str, r: Dict[str, Any]) -> bool:
    name = command.split()[0]
    return r.get("status") in KEEP_GRANT_ON.get(name, ()) and not r.get("blocked")


def _with_ctx(command: str, fn: Callable[[runtime.FastCtx], Dict[str, Any]], args: argparse.Namespace
              ) -> Tuple[int, Dict[str, Any]]:
    try:
        ctx = runtime.open_ctx(command, config_path=args.config, fast_path=args.fast_config)
    except ENV_ERRORS as exc:
        return _err(str(exc))
    try:
        r = fn(ctx)
    except OfficialError as exc:
        runtime.finish_ctx(ctx, keep_grant=False, why=f"{command} 调不了官方流程")
        return _err(f"调不了官方流程：{exc}")
    except BaseException:
        # 异常或被打断：不清"正在运行"和调用标记，下次打开时会收回放行、必要时锁住
        ctx.session.close()
        raise
    runtime.finish_ctx(ctx, keep_grant=keep_grant(command, r), why=f"{command} 结果 {r.get('status')}")
    return EXIT_BY_STATUS.get(r["status"], 1), r


# ---------------- 命令 ----------------

def cmd_start(args: argparse.Namespace) -> Tuple[int, Dict[str, Any]]:
    if bool(args.live) == (args.sim is not None):
        return _err("必须二选一：--sim [场景.json]（模拟）或 --live（真机，只在主控电脑上）")
    mode = "live" if args.live else "sim"
    try:
        load_fast(args.fast_config)
        bdir, plan = runtime.start_build(args.layout, mode, scenario=(args.sim or None), config_path=args.config,
                                         board_path=args.board, surface_z=args.surface_z,
                                         keep_order=args.keep_order, force=args.force, fast_path=args.fast_config)
    except LayoutFormatError as exc:
        return 1, {"ok": False, "status": "refused", "message": "布局文件格式不对",
                   "issues": [i.to_dict() for i in exc.issues]}
    except HB.runner.StartError as exc:
        out: Dict[str, Any] = {"ok": False, "status": "refused", "message": str(exc)}
        if "plan" in exc.detail:
            out["issues"] = [i for i in exc.detail["plan"]["issues"] if i["severity"] in ("error", "unknown")]
        return 1, out
    except ENV_ERRORS as exc:
        return _err(str(exc))
    rot = plan["summary"]["rotate_ids"]
    yaw_ok = bool(store.read_json(bdir / "build.json").get("yaw_place"))
    if rot and yaw_ok:
        note = (f"{'、'.join(rot)} 要转角度：放之前会在目标上方原地转腕（fastbuild/yawplace.py），"
                f"转不过去时一步不动、停下请 B 处理。")
    elif rot:
        note = (f"注意：{'、'.join(rot)} 要转腕，但转腕放置用不了（fastbuild.yaml 的 yaw.mode 是 0，"
                f"或找不到官方 lite-grasp）：auto 会拒绝这个布局（不会只搭一部分）。")
    else:
        note = ""
    rot_blocked = bool(rot) and not yaw_ok
    return 0, {"ok": True, "status": "done", "message": f"开始了新的搭建（fastbuild，{mode}），编号 {bdir.name}。{note}",
               "build_dir": str(bdir), "mode": mode, "order": plan["order"]["ids"], "needs": plan["layout"]["needs"],
               "rotate_ids": rot, "warnings": [i for i in plan["issues"] if i["severity"] == "warn"],
               "next": ["status"] if rot_blocked else ["auto"]}


def cmd_status(args: argparse.Namespace) -> Tuple[int, Dict[str, Any]]:
    try:
        ctx, locked = runtime.read_only_ctx(config_path=args.config)
    except ENV_ERRORS as exc:
        return _err(str(exc))
    try:
        view = A.status_view(ctx)
        inflight = runtime.inflight_info(ctx.session.build_dir)
        view.update(ok=True, status="done", another_command_running=not locked,
                    recent_events=recent_events(ctx.session.build_dir, args.events),
                    fast=ctx.build.d.get("fast"), inflight=inflight)
        if ctx.build.blocked or (inflight is not None and locked):
            # 锁住了，或有一次官方调用的结果没记进账本（且没有命令正在跑）：只走核实流程
            view["blocked"] = ctx.build.blocked or {"reason": "有一次官方调用的结果还没记进账本（inflight），"
                                                                "下一条命令打开搭建时会锁住，等 B 核实"}
            view["next"] = ["status", "resolve"]
            view["message"] = ("搭建要先核实：" + str(view["blocked"].get("reason")))
        else:
            nxt = A.suggest_next(ctx)
            if not view["complete"] and A.suggest_next(ctx) != ["status"]:
                nxt = ["auto"] + nxt
            view["next"] = nxt
    finally:
        ctx.session.close()
    return 0, view


def cmd_pick(args: argparse.Namespace) -> Tuple[int, Dict[str, Any]]:
    if args.click and (args.bbox or args.uv):
        return _err("--click 和 --bbox/--uv 只能用一个")
    try:
        bbox = A.parse_pixels(args.bbox, "bbox")
        uv = A.parse_pixels(args.uv, "uv")
    except ValueError as exc:
        return _err(str(exc))
    if not args.click:
        by = "typed" if (bbox is not None or uv is not None) else None
        return _with_ctx(f"pick {args.id}", lambda c: flow.cmd_pick(c, args.id, bbox, uv, by=by), args)

    def run(c: runtime.FastCtx) -> Dict[str, Any]:
        need = flow.pending_need(c)
        if need is None or need["target"] != args.id:
            return A.result(c, A.REFUSED, f"{args.id} 现在不需要框或像素点（只有 auto/pick 停下要输入时才用 --click）。"
                                          f"先看 status。", next=["status", "auto"])
        if not need.get("image"):
            return A.result(c, A.REFUSED, "找不到要标的图（记录里没有图片路径），改由 B 看图给坐标用 --bbox/--uv。")
        try:
            got = clicker.CLICKER(need["kind"], need["image"], need["hint"], need.get("annotated"))
        except clicker.ClickError as exc:
            return A.result(c, A.REFUSED, f"弹不出点选窗口：{exc}。改由 B 看图 {need['image']} 给坐标，"
                                          f"用 pick {args.id} {'--bbox' if need['kind'] == 'bbox' else '--uv'}。")
        if got is None:
            return A.result(c, A.REFUSED, "B 取消了点选，什么都没做。", next=[f"pick {args.id} --click", "retreat"])
        return flow.cmd_pick(c, args.id, got if need["kind"] == "bbox" else None,
                             got if need["kind"] == "uv" else None, by="B_click")

    return _with_ctx(f"pick {args.id} --click", run, args)


def cmd_auto(args: argparse.Namespace) -> Tuple[int, Dict[str, Any]]:
    return _with_ctx("auto", lambda c: flow.cmd_auto(c, args.max_blocks), args)


def cmd_vision(args: argparse.Namespace) -> Tuple[int, Dict[str, Any]]:
    try:
        f = load_fast(args.fast_config)
        rgb = V.load_image(args.image)
    except (ConfigError, V.ImageError) as exc:
        return _err(str(exc))
    Hh, Ww = rgb.shape[:2]
    colors = [args.color] if args.color else list(V.COLORS)
    lo, hi = ((f["vision.head_area_min_px"], f["vision.head_area_max_px"]) if args.kind == "head"
              else (f["vision.wrist_area_min_px"], f["vision.wrist_area_max_px"]))
    import time as _t
    t0 = _t.monotonic()
    found = V.find_blobs(rgb, {c: f.color(c) for c in V.COLORS}, args.kind, lo, hi, f["vision.open_iter"],
                         f["vision.top_split_dv"], f["vision.border_margin_px"], colors=colors)
    dt = _t.monotonic() - t0
    boxes, points = [], []
    out: Dict[str, Any] = {}
    for c, blobs in found.items():
        out[c] = [b.to_dict() for b in blobs]
        for b in blobs:
            boxes.append((b.padded_bbox(f["vision.bbox_pad_px"], Ww, Hh), V.MARK_RGB[c]))
            points.append((b.top, (255, 255, 255)))
    dest = args.out or str(Path(args.image).with_name(Path(args.image).stem + "_fast.png"))
    saved = V.save_image(dest, V.annotate(rgb, boxes, points))
    counts = {c: len(v) for c, v in out.items()}
    return 0, {"ok": True, "status": "done", "kind": args.kind, "size": [Ww, Hh], "seconds": round(dt, 3),
               "counts": counts, "blobs": out, "annotated": saved, "backend": V.backend(),
               "message": f"找到 " + "，".join(f"{c} {n}" for c, n in counts.items()) + f"。标注图：{saved}"}


def cmd_pb(args: argparse.Namespace) -> Tuple[int, Dict[str, Any]]:
    """现场测 PhysBrain（不动机器人）：同一张图问它一次、跑一次颜色分割，看点是不是落在同色色块上、花多久。"""
    try:
        f = load_fast(args.fast_config)
        rgb = V.load_image(args.image)
    except (ConfigError, V.ImageError) as exc:
        return _err(str(exc))
    pb = PhysBrain.from_env(f["pb.timeout_s"], f["pb.busy_wait_max_s"])
    if pb is None:
        return _err("没设 PB_URL（和 PB_TOKEN），问不了 PhysBrain。在主控上 source ~/local_env.sh 后再试")
    phrase = args.phrase or f.phrase(args.kind, args.color)
    loc = pb.locate(args.image, phrase)
    Hh, Ww = rgb.shape[:2]
    lo, hi = ((f["vision.head_area_min_px"], f["vision.head_area_max_px"]) if args.kind == "head"
              else (f["vision.wrist_area_min_px"], f["vision.wrist_area_max_px"]))
    blobs = V.find_blobs(rgb, {c: f.color(c) for c in V.COLORS}, args.kind, lo, hi, f["vision.open_iter"],
                         f["vision.top_split_dv"], f["vision.border_margin_px"], colors=[args.color])[args.color]
    pad = f["vision.bbox_pad_px"]
    boxes = [(b.padded_bbox(pad, Ww, Hh), V.MARK_RGB[args.color]) for b in blobs]
    on, dist_top = None, None
    if loc.ok:
        # 和运行时同一条规则（头部图：外扩框 + pb_agree_px；腕部图：不碰边的色块、原框外扩 4 px）
        from .pixels import Pixels
        on = Pixels(f, Path(args.image).parent).pb_owner(args.kind, loc.point, blobs, Ww, Hh)
        if on is not None:
            b = blobs[on]
            dist_top = round(math.hypot(loc.point[0] - b.top[0], loc.point[1] - b.top[1]), 1)
    dest = args.out or str(Path(args.image).with_name(Path(args.image).stem + "_pb.png"))
    saved = V.save_image(dest, V.annotate(rgb, boxes, [(loc.point, (255, 255, 255))] if loc.ok else []))
    if not loc.ok:
        msg = f"PhysBrain 没给出点：{loc.reason}（{loc.latency_s:.1f} s）"
    elif on is None:
        msg = (f"PhysBrain 指 {[round(x) for x in loc.point]}（{loc.latency_s:.1f} s），不在任何 {args.color} 色块上："
               f"pb_mode=2 时这种情况会停下等 B 点。看标注图判断是它指错了还是颜色阈值不对")
    else:
        msg = (f"PhysBrain 指 {[round(x) for x in loc.point]}（{loc.latency_s:.1f} s），落在第 {on + 1} 个 {args.color} 色块上，"
               f"离顶面中心 {dist_top} px")
    return 0, {"ok": True, "status": "done", "phrase": phrase, "physbrain": loc.to_dict(),
               "n_blobs": len(blobs), "on_blob": on, "dist_to_top_px": dist_top, "annotated": saved, "message": msg}


def cmd_report(args: argparse.Namespace) -> Tuple[int, Dict[str, Any]]:
    root = Path(args.root).expanduser() if args.root else runtime.fast_root()
    bid = args.build or store.current_build_id(root)
    if not bid:
        return _err(f"{root} 下没有搭建记录")
    bdir = root / bid
    if not (bdir / "events.jsonl").is_file():
        return _err(f"找不到 {bdir / 'events.jsonl'}")
    r = timing.report(bdir)
    return 0, {"ok": True, "status": "done", **r}


def cmd_doctor(args: argparse.Namespace) -> Tuple[int, Dict[str, Any]]:
    code, base = HB.cmd_doctor(args)
    checks = list(base["checks"])

    def add(name: str, ok: Any, detail: str) -> None:
        checks.append({"check": name, "ok": ok, "detail": detail})

    try:
        f = load_fast(args.fast_config)
        add("fastbuild 参数", True, f.source + ("" if f["fast.tri_settle_s"] is None else
                                               f"；tri 等待改为 {f['fast.tri_settle_s']} s（要先做重复性验收）"))
    except ConfigError as exc:
        add("fastbuild 参数", False, "；".join(exc.problems))
        f = None
    be = V.backend()
    add("视觉库", be["read"] != "numpy(.npy only)" or None, f"读图 {be['read']}，连通域 {be['label']}")
    pb = PhysBrain.from_env()
    if pb is None:
        add("PhysBrain", None, "没设 PB_URL：只用颜色分割（pb_mode 不起作用）")
    else:
        healthy = pb.healthz()          # 只采样一次，结论和说明一致
        add("PhysBrain", healthy or None, "healthz 正常" if healthy else "healthz 不通（场馆网络？）")
    try:
        import importlib.util
        ok = importlib.util.find_spec("lite_grasp_agent") is not None
    except (ImportError, ValueError):
        ok = False
    skill = HB.find_live_skill()[0]
    add("腕部投影", (ok or skill is not None) or None,
        "能找到官方 lite_grasp_agent（运行时由 fastbuild 加 PYTHONPATH）" if (ok or skill) else
        "找不到官方 lite-grasp：同色积木多时腕部图会分不清，停下要人给点")
    add("运行记录", None, str(runtime.fast_root()))
    bad = [c for c in checks if c["ok"] is False]
    return (0 if not bad else 1), {"ok": not bad, "status": "done" if not bad else "failed", "checks": checks}


def cmd_check_config(args: argparse.Namespace) -> Tuple[int, Dict[str, Any]]:
    try:
        f = load_fast(args.fast_config)
    except ConfigError as exc:
        return 1, {"ok": False, "status": "failed", "source": exc.source, "problems": exc.problems}
    return 0, {"ok": True, "status": "done", "source": f.source, "values": f.as_dict(), "phrases": f.phrases}


# ---------------- 注册 ----------------

def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="python3 -m fastbuild.cli", description="改进版搭建流程（fastbuild）")
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--config", help="harness 参数文件，默认 config/tuning.yaml")
    common.add_argument("--fast-config", help="fastbuild 参数文件，默认 config/fastbuild.yaml")
    sub = ap.add_subparsers(dest="command", required=True)

    p = sub.add_parser("doctor", parents=[common], help="环境自检（不动机器人）")
    p.set_defaults(func=cmd_doctor)
    p = sub.add_parser("check-config", parents=[common], help="检查 config/fastbuild.yaml")
    p.set_defaults(func=cmd_check_config)

    p = sub.add_parser("start", parents=[common], help="开始一次搭建：--sim [场景] 或 --live")
    p.add_argument("layout")
    p.add_argument("--sim", nargs="?", const="", default=None, metavar="场景.json")
    p.add_argument("--live", action="store_true")
    p.add_argument("--board")
    p.add_argument("--surface-z", type=finite_float)
    p.add_argument("--keep-order", action="store_true")
    p.add_argument("--force", action="store_true")
    p.set_defaults(func=cmd_start)

    p = sub.add_parser("status", parents=[common], help="看状态（不动机器人）")
    p.add_argument("--events", type=int, default=8)
    p.add_argument("--text", action="store_true")
    p.set_defaults(func=cmd_status)

    p = sub.add_parser("auto", parents=[common], help="自动搭（模拟和真机都行）；开始时放行一次")
    p.add_argument("--max-blocks", type=int, default=None, help="这次最多搭几块（默认按 fast.max_blocks_per_call）")
    p.set_defaults(func=cmd_auto)

    p = sub.add_parser("pick", parents=[common],
                       help="抓一块（自动给像素）；auto 停下要输入时 B 用 --click 在图上点，或由 B 给坐标用 --bbox/--uv")
    p.add_argument("id")
    p.add_argument("--bbox")
    p.add_argument("--uv")
    p.add_argument("--click", action="store_true", help="弹出要标的图，B 用鼠标框或点（需要主控桌面）")
    p.set_defaults(func=cmd_pick)

    p = sub.add_parser("place", parents=[common], help="放手里的积木")
    p.add_argument("id")
    p.set_defaults(func=lambda a: _with_ctx(f"place {a.id}", lambda c: flow.cmd_place(c, a.id), a))

    for name, fn in (("verify", A.cmd_verify), ("reset", A.cmd_reset)):
        p = sub.add_parser(name, parents=[common], help=f"同 harness 的 {name}")
        p.add_argument("id")
        p.set_defaults(func=(lambda f_: lambda a: _with_ctx(f"{a.command} {a.id}", lambda c: f_(c, a.id), a))(fn))

    p = sub.add_parser("observe", parents=[common], help="同 harness 的 observe")
    p.add_argument("--file")
    p.set_defaults(func=lambda a: _with_ctx("observe", lambda c: A.cmd_observe(c, a.file), a))

    for name, fn in (("up", A.cmd_up), ("down", A.cmd_down), ("retreat", A.cmd_retreat), ("resolve", A.cmd_resolve)):
        p = sub.add_parser(name, parents=[common], help=f"同 harness 的 {name}")
        p.set_defaults(func=(lambda f_, n_: lambda a: _with_ctx(n_, f_, a))(fn, name))

    p = sub.add_parser("vision", parents=[common], help="在一张图上跑颜色分割，存标注图（不动机器人）")
    p.add_argument("image")
    p.add_argument("--kind", choices=["head", "wrist"], default="head")
    p.add_argument("--color", choices=list(V.COLORS))
    p.add_argument("--out", help="标注图存到哪（默认原图旁边 *_fast.png）")
    p.set_defaults(func=cmd_vision)

    p = sub.add_parser("pb", parents=[common], help="现场测 PhysBrain：问一次，看点是否落在同色色块上（不动机器人）")
    p.add_argument("image")
    p.add_argument("--color", choices=list(V.COLORS), required=True)
    p.add_argument("--kind", choices=["head", "wrist"], default="head")
    p.add_argument("--phrase", help="试别的说法（默认用 config/fastbuild.yaml 的 phrases）")
    p.add_argument("--out", help="标注图存到哪（默认原图旁边 *_pb.png）")
    p.set_defaults(func=cmd_pb)

    p = sub.add_parser("report", parents=[common], help="耗时报表（默认当前搭建）")
    p.add_argument("build", nargs="?", help="搭建编号")
    p.add_argument("--root", help="运行记录目录（看 harness 的搭建用 ~/.team_runs）")
    p.add_argument("--text", action="store_true")
    p.set_defaults(func=cmd_report)
    return ap


def main(argv: Optional[Sequence[str]] = None) -> int:
    try:
        sys.stdout.reconfigure(errors="backslashreplace")
    except (AttributeError, ValueError):
        pass
    args = build_parser().parse_args(argv)
    code, payload = args.func(args)
    if getattr(args, "text", False) and "error" not in payload:
        if args.command == "status":
            text = HB.render_status_text(payload)
            inf = payload.get("inflight")
            if inf:
                text = (f"!! 有官方调用的结果没记进账本：{inf.get('phase')}（pid {inf.get('pid')}，"
                        f"{ {True: '还在运行', False: '已结束', None: '不知道是否在运行'}[inf.get('alive')] }，"
                        f"开始于 {inf.get('at')}）。只能 status / resolve，不要 auto。\n") + text
            print(text)
        elif args.command == "report":
            print(timing.render(payload))
        else:
            print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))
    return code


if __name__ == "__main__":
    sys.exit(main())
