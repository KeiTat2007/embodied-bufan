"""命令行入口：python -m harness.cli <命令> ...

命令：
  第一期（不动机器人）
  plan <布局.json>        检查布局并给出搭建计划
  board-fit <测点.json>   用 B 实测的测点拟合底板位置，保存 board_frame.json
  check-config            检查参数文件 config/tuning.yaml
  第二期（搭建流程，见 cli_build.py）
  doctor、start、status、observe、up、pick、place、verify、retreat、down、resolve、reset、build --auto
  reach                   离线算放置可达表（官方运动学，不发指令，见 cli_reach.py）

输出：默认打印一个 JSON（给程序和模型读）；plan 加 --text 打印给人看的中文摘要。
退出码：0 = 成功、没有错误；1 = 检查发现错误（看输出里的 issues）；2 = 输入读不了或参数文件有问题。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from . import board as board_mod
from .config import ConfigError, load_config
from .layout import COLORS, LayoutFormatError, LayoutReadError, load_layout
from .plan import make_plan

EXIT_OK, EXIT_CHECK_FAILED, EXIT_INPUT = 0, 1, 2

SEV_TEXT = {"error": "错误", "warn": "警告", "unknown": "未知", "info": "说明"}
REACH_TEXT = {"ok": "够得到", "too_high": "太高", "unknown": "未知"}
FINGER_TEXT = {"ok": "可", "blocked": "挡", "unknown": "?"}


def _emit(payload: Dict[str, Any]) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2))


def _fail_input(message: str, **extra: Any) -> Tuple[int, Dict[str, Any]]:
    return EXIT_INPUT, {"ok": False, "error": message, **extra}


# ---------------- plan ----------------

def cmd_plan(args: argparse.Namespace) -> Tuple[int, Dict[str, Any]]:
    try:
        cfg = load_config(args.config)
        cfg = cfg.with_overrides({"block.edge_mm": args.edge_mm})
    except ConfigError as exc:
        return _fail_input(f"参数文件 {exc.source} 有问题", problems=exc.problems)
    try:
        layout = load_layout(args.layout)
    except LayoutReadError as exc:
        return _fail_input(str(exc))
    except LayoutFormatError as exc:
        return EXIT_CHECK_FAILED, {"ok": False, "stage": "format",
                                   "issues": [i.to_dict() for i in exc.issues]}
    frame = None
    if not args.no_board:
        path = Path(args.board) if args.board else board_mod.default_frame_path()
        if args.board or path.exists():
            try:
                frame = board_mod.load_frame(path)
            except board_mod.BoardError as exc:
                return _fail_input(str(exc))
            frame.meta["path"] = str(path)
    result = make_plan(layout, cfg, board=frame, surface_z=args.surface_z, keep_order=args.keep_order)
    result["inputs"]["layout"] = str(args.layout)
    return (EXIT_OK if result["ok"] else EXIT_CHECK_FAILED), result


def render_plan_text(result: Dict[str, Any]) -> str:
    if result.get("stage") == "format":
        lines = ["布局文件格式不对："]
        lines += [f"  [{SEV_TEXT[i['severity']]}] {i['message']}" for i in result["issues"]]
        return "\n".join(lines)
    lay = result["layout"]
    needs = "、".join(f"{c}×{lay['needs'][c]}" for c in COLORS if lay["needs"][c])
    s = result["summary"]
    lines = [f"布局：{lay['name'] or '(未命名)'}（{lay['format']}，{lay['n_blocks']} 块" +
             (f"；需要 {needs}）" if needs else "）")]
    verdict = "可以搭（没有错误）" if result["ok"] else f"不能搭：{s['errors']} 个错误"
    lines.append(f"结论：{verdict}；警告 {s['warnings']}，未知 {s['unknown']}")
    if result["ready_for_robot"]:
        lines.append("真机就绪：是")
    else:
        lines.append("真机就绪：否" + (f"（缺实测：{', '.join(result['blocking_unknowns'])}）"
                                     if result["blocking_unknowns"] else ""))
    if s["estimated_seconds"] is not None:
        lines.append(f"预计耗时：约 {s['estimated_seconds'] / 60:.0f} 分钟")
    src = "布局原顺序" if result["order"]["source"] == "layout" else "自动重排"
    if result["order"]["ids"]:
        lines.append(f"顺序（{src}）：{' → '.join(result['order']['ids'])}")
        lines.append("")
        lines.append(" 序  编号       层  位置(格)          角度   类型              夹爪方向          高度    问题")
        for st in result["steps"]:
            pos = f"({st['center'][0]:+.2f}, {st['center'][1]:+.2f})"
            ang = f"{st['yaw_deg']:g}°" + ("*" if st["rotate"] else "")
            fing = " ".join(f"{f['axis_deg']:g}°{FINGER_TEXT[f['status']]}" for f in st["fingers"])
            lines.append(f" {st['order']:<3} {st['id']:<10} {st['layer']:<3} {pos:<17} {ang:<6} "
                         f"{','.join(st['kinds']):<17} {fing:<17} {REACH_TEXT[st['reach']]:<7} "
                         f"{','.join(st['codes']) or '-'}")
        lines.append("  （角度带 * 的要转腕；夹爪方向：可 = 手指有空间，挡 = 被已放的积木挡住，? = 缺手指尺寸）")
    if result["issues"]:
        lines.append("")
        lines.append("问题：")
        for i in result["issues"]:
            where = f"（布局第 {i['step']} 步）" if "step" in i else ""
            lines.append(f"  [{SEV_TEXT[i['severity']]}] {i['code']}{where}：{i['message']}")
    return "\n".join(lines)


# ---------------- board-fit ----------------

def cmd_board_fit(args: argparse.Namespace) -> Tuple[int, Dict[str, Any]]:
    try:
        cfg = load_config(args.config)
    except ConfigError as exc:
        return _fail_input(f"参数文件 {exc.source} 有问题", problems=exc.problems)
    try:
        data = json.loads(Path(args.points).read_text(encoding="utf-8-sig"))
    except OSError as exc:
        return _fail_input(f"读不了测点文件 {args.points}：{exc}")
    except json.JSONDecodeError as exc:
        return _fail_input(f"测点文件 {args.points} 不是合法的 JSON：第 {exc.lineno} 行，{exc.msg}")
    try:
        points, edge_in_file, surface = board_mod.parse_points(data)
    except board_mod.BoardError as exc:
        return _fail_input(str(exc))
    edge_mm = args.edge_mm or edge_in_file or cfg["block.edge_mm"]
    if edge_mm is None:
        return _fail_input("需要积木边长：在测点文件写 edge_mm，或 tuning.yaml 填 block.edge_mm，或加 --edge-mm")
    fit = board_mod.fit_board(points, edge_mm / 1000.0,
                              max_residual_mm=cfg["board_fit.max_residual_mm"],
                              scale_tol_pct=cfg["board_fit.scale_tol_pct"],
                              ortho_tol_deg=cfg["board_fit.ortho_tol_deg"],
                              surface_z=surface)
    out: Dict[str, Any] = {"ok": fit.frame is not None, "report": fit.report,
                           "issues": [i.to_dict() for i in fit.issues]}
    if fit.frame is None:
        out["saved"] = None
        out["hint"] = "有错误，没有保存。按 issues 改测点后重跑。"
        return EXIT_CHECK_FAILED, out
    out["frame"] = fit.frame.to_dict()
    if args.dry_run:
        out["saved"] = None
        out["hint"] = "--dry-run：只拟合，没有保存。"
    else:
        path, backup = board_mod.save_frame(fit.frame, args.out)
        out["saved"] = str(path)
        out["backup"] = None if backup is None else str(backup)
    return EXIT_OK, out


# ---------------- check-config ----------------

def cmd_check_config(args: argparse.Namespace) -> Tuple[int, Dict[str, Any]]:
    try:
        cfg = load_config(args.config)
    except ConfigError as exc:
        return EXIT_INPUT, {"ok": False, "config": exc.source, "problems": exc.problems}
    values = cfg.as_dict()
    return EXIT_OK, {"ok": True, "config": cfg.source,
                     "unmeasured": [k for k, v in values.items() if v is None],
                     "values": values}


# ---------------- main ----------------

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m harness.cli", description="积木搭建 harness")
    sub = p.add_subparsers(dest="command", required=True)

    pp = sub.add_parser("plan", help="检查布局并给出搭建计划")
    pp.add_argument("layout", help="布局文件（block-lab/3 或 block-lab/2）")
    pp.add_argument("--config", help="参数文件，默认 config/tuning.yaml")
    pp.add_argument("--board", help="底板标定文件，默认 ~/.team_calib/board_frame.json（不存在就不用）")
    pp.add_argument("--no-board", action="store_true", help="不用底板标定，只给底板坐标")
    pp.add_argument("--edge-mm", type=float, help="临时指定积木边长（毫米），覆盖参数文件")
    pp.add_argument("--surface-z", type=float, help="临时指定底板表面的世界 z（米），覆盖底板标定里的值")
    pp.add_argument("--keep-order", action="store_true", help="不自动重排顺序（顺序有问题就报错）")
    pp.add_argument("--text", action="store_true", help="打印给人看的中文摘要，而不是 JSON")
    pp.set_defaults(func=cmd_plan)

    pb = sub.add_parser("board-fit", help="用实测测点拟合底板位置")
    pb.add_argument("points", help="测点文件，格式见 config/board_points.example.json")
    pb.add_argument("--config", help="参数文件，默认 config/tuning.yaml")
    pb.add_argument("--edge-mm", type=float, help="积木边长（毫米），优先于测点文件和参数文件")
    pb.add_argument("--out", help="保存位置，默认 ~/.team_calib/board_frame.json（旧文件会先备份）")
    pb.add_argument("--dry-run", action="store_true", help="只拟合，不保存")
    pb.set_defaults(func=cmd_board_fit)

    pc = sub.add_parser("check-config", help="检查参数文件")
    pc.add_argument("--config", help="参数文件，默认 config/tuning.yaml")
    pc.set_defaults(func=cmd_check_config)

    from . import cli_build          # 第二期：搭建流程的命令
    cli_build.register(sub)
    from . import cli_reach          # 放置可达表（离线，官方运动学）
    cli_reach.register(sub)
    return p


def main(argv: Optional[Sequence[str]] = None) -> int:
    try:  # Windows 控制台不是 UTF-8 时，遇到打不出的字符转义而不是崩溃
        sys.stdout.reconfigure(errors="backslashreplace")
    except (AttributeError, ValueError):
        pass
    args = build_parser().parse_args(argv)
    if getattr(args, "edge_mm", None) is not None and not (20 <= args.edge_mm <= 72):
        _emit({"ok": False, "error": "--edge-mm 应在 20–72 之间"})
        return EXIT_INPUT
    code, payload = args.func(args)
    if getattr(args, "text", False) and args.command == "status":
        from .cli_build import render_status_text
        print(render_status_text(payload))
    elif getattr(args, "text", False) and args.command == "reach":
        from .reach import render_text
        print(render_text(payload) if payload.get("ok") else f"输入有问题：{payload.get('error')}")
    elif getattr(args, "text", False):
        print(render_plan_text(payload) if "error" not in payload else f"输入有问题：{payload['error']}")
    else:
        _emit(payload)
    return code


if __name__ == "__main__":
    sys.exit(main())
