"""fastbuild 命令行：和 harness 的搭建命令同名同用法，另有 auto（真机也能用）、vision、report。

    python3 -m fastbuild.cli start <布局> --sim [场景.json]     # 模拟
    python3 -m fastbuild.cli start <布局> --live                # 真机（主控 Ubuntu）
    python3 -m fastbuild.cli auto [--max-blocks N]               # 自动搭：开始时放行一次
    python3 -m fastbuild.cli pick <id> [--bbox ...|--uv ...]     # auto 停下要输入时补
    python3 -m fastbuild.cli status [--text]
    python3 -m fastbuild.cli vision <图片> --kind head|wrist      # 现场调颜色阈值（不动机器人）
    python3 -m fastbuild.cli report [--text]                     # 耗时报表

退出码和 harness 一样：0 完成；1 没成功或被拒绝；2 输入或环境有问题；3 等输入；4 结果未知、已锁住。
"""
from __future__ import annotations

import argparse
import json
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

from . import flow, runtime, timing
from . import vision as V
from .config import load_fast
from .physbrain import PhysBrain

EXIT_BY_STATUS = HB.EXIT_BY_STATUS
EXIT_INPUT = HB.EXIT_INPUT
ENV_ERRORS = HB.ENV_ERRORS


def _err(message: str, **extra: Any) -> Tuple[int, Dict[str, Any]]:
    return EXIT_INPUT, {"ok": False, "status": "error", "error": message, **extra}


def _with_ctx(command: str, fn: Callable[[runtime.FastCtx], Dict[str, Any]], args: argparse.Namespace
              ) -> Tuple[int, Dict[str, Any]]:
    try:
        ctx = runtime.open_ctx(command, config_path=args.config, fast_path=args.fast_config)
    except ENV_ERRORS as exc:
        return _err(str(exc))
    try:
        r = fn(ctx)
    except OfficialError as exc:
        return _err(f"调不了官方流程：{exc}")
    finally:
        ctx.session.close()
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
                                         keep_order=args.keep_order, force=args.force)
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
    note = f"注意：{'、'.join(rot)} 要转腕，place_with_yaw 做好之前不会抓它们。" if rot else ""
    return 0, {"ok": True, "status": "done", "message": f"开始了新的搭建（fastbuild，{mode}），编号 {bdir.name}。{note}",
               "build_dir": str(bdir), "mode": mode, "order": plan["order"]["ids"], "needs": plan["layout"]["needs"],
               "rotate_ids": rot, "warnings": [i for i in plan["issues"] if i["severity"] == "warn"],
               "next": ["auto"]}


def cmd_status(args: argparse.Namespace) -> Tuple[int, Dict[str, Any]]:
    try:
        ctx, locked = runtime.read_only_ctx(config_path=args.config)
    except ENV_ERRORS as exc:
        return _err(str(exc))
    try:
        view = A.status_view(ctx)
        view.update(ok=True, status="done", another_command_running=not locked,
                    recent_events=recent_events(ctx.session.build_dir, args.events),
                    fast=ctx.build.d.get("fast"))
        nxt = A.suggest_next(ctx)
        if not ctx.build.blocked and not view["complete"]:
            nxt = ["auto"] + nxt
        view["next"] = nxt
    finally:
        ctx.session.close()
    return 0, view


def cmd_pick(args: argparse.Namespace) -> Tuple[int, Dict[str, Any]]:
    try:
        bbox = A.parse_pixels(args.bbox, "bbox")
        uv = A.parse_pixels(args.uv, "uv")
    except ValueError as exc:
        return _err(str(exc))
    return _with_ctx(f"pick {args.id}", lambda c: flow.cmd_pick(c, args.id, bbox, uv), args)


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
        add("PhysBrain", pb.healthz() or None, "healthz 正常" if pb.healthz() else "healthz 不通（场馆网络？）")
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
    return 0, {"ok": True, "status": "done", "source": f.source, "values": f.as_dict()}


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
    p.add_argument("--surface-z", type=float)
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

    p = sub.add_parser("pick", parents=[common], help="抓一块（自动给像素；auto 停下要输入时用 --bbox/--uv 补）")
    p.add_argument("id")
    p.add_argument("--bbox")
    p.add_argument("--uv")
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
            print(HB.render_status_text(payload))
        elif args.command == "report":
            print(timing.render(payload))
        else:
            print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))
    return code


if __name__ == "__main__":
    sys.exit(main())
