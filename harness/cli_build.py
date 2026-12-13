"""第二期的命令：搭建流程（start、status、observe、up、pick、place、verify、retreat、down、resolve、reset、build）
和环境自检（doctor）。由 harness/cli.py 注册。

退出码：0 = 完成；1 = 没成功或被拒绝（看 message）；2 = 输入或环境有问题；
3 = 做到一半，等输入（框或像素点）；4 = 结果未知，搭建已锁住。
"""
from __future__ import annotations

import argparse
import os
import platform
import shutil
import sys
from typing import Any, Callable, Dict, Tuple

from . import actions, envcheck, runner, store
from .approval import ENV_MODE
from .board import BoardError, default_frame_path
from .config import ConfigError, load_config
from .layout import LayoutFormatError, LayoutReadError
from .ledger import recent_events
from .official import ENV_SKILL, OfficialError, find_live_skill
from .supply import ObservationError

EXIT_BY_STATUS = {"done": 0, "failed": 1, "refused": 1, "need_input": 3, "unknown": 4}
EXIT_INPUT = 2
ENV_ERRORS = (store.StoreError, ConfigError, LayoutReadError, BoardError, OfficialError, ObservationError,
              runner.StartError)

STATUS_TEXT = {"pending": "待抓", "holding": "在手里", "placed": "待复检", "verified": "PASS",
               "verify_failed": "FAIL", "failed": "失败"}


def finite_float(text: str) -> float:
    """命令行数字：拒绝 nan、inf。"""
    import argparse
    import math
    try:
        v = float(text)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"不是数字：{text!r}") from exc
    if not math.isfinite(v):
        raise argparse.ArgumentTypeError(f"要有限的数，不能是 {text!r}")
    return v


def _err(message: str, **extra: Any) -> Tuple[int, Dict[str, Any]]:
    return EXIT_INPUT, {"ok": False, "status": "error", "error": message, **extra}


def _with_ctx(command: str, fn: Callable[[actions.Ctx], Dict[str, Any]]) -> Tuple[int, Dict[str, Any]]:
    try:
        ctx = runner.open_ctx(command)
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
        bdir, plan = runner.start_build(args.layout, mode, scenario=(args.sim or None), config_path=args.config,
                                        board_path=args.board, surface_z=args.surface_z,
                                        keep_order=args.keep_order, force=args.force)
    except LayoutFormatError as exc:
        return 1, {"ok": False, "status": "refused", "message": "布局文件格式不对",
                   "issues": [i.to_dict() for i in exc.issues]}
    except runner.StartError as exc:
        out: Dict[str, Any] = {"ok": False, "status": "refused", "message": str(exc)}
        if "plan" in exc.detail:
            p = exc.detail["plan"]
            out["issues"] = [i for i in p["issues"] if i["severity"] in ("error", "unknown")]
        return 1, out
    except ENV_ERRORS as exc:
        return _err(str(exc))
    nxt = ["observe", "up", f"pick {plan['order']['ids'][0]}"] if plan["order"]["ids"] else ["status"]
    if mode == "live":
        nxt = ["up", f"pick {plan['order']['ids'][0]}"] if plan["order"]["ids"] else ["status"]
    rot = plan["summary"]["rotate_ids"]
    note = (f"注意：{'、'.join(rot)} 要转腕，place_with_yaw 做好之前不会抓它们（压在它们上面的也放不了）。"
            if rot else "")
    return 0, {"ok": True, "status": "done", "message": f"开始了新的搭建（{mode}），编号 {bdir.name}。{note}",
               "rotate_ids": rot,
               "build_dir": str(bdir), "mode": mode, "order": plan["order"]["ids"],
               "needs": plan["layout"]["needs"],
               "warnings": [i for i in plan["issues"] if i["severity"] == "warn"], "next": nxt}


def cmd_status(args: argparse.Namespace) -> Tuple[int, Dict[str, Any]]:
    try:
        ctx, locked = runner.read_only_ctx(config_path=args.config)
    except ENV_ERRORS as exc:
        return _err(str(exc))
    try:
        view = actions.status_view(ctx)
        view["ok"] = True
        view["status"] = "done"
        view["next"] = actions.suggest_next(ctx)
        view["another_command_running"] = not locked
        view["recent_events"] = recent_events(ctx.session.build_dir, args.events)
    finally:
        ctx.session.close()
    return 0, view


def render_status_text(v: Dict[str, Any]) -> str:
    if "error" in v:
        return f"出错：{v['error']}"
    lines = [f"搭建 {v['build_id']}（{v['mode']}）：{v['layout']}"]
    if v.get("another_command_running"):
        lines.append("注意：另一个 harness 命令正在运行，下面是它开始前的状态。")
    if v["blocked"]:
        lines.append(f"【已锁住】{v['blocked']['reason']}")
    if v["action"]:
        a = v["action"]
        lines.append(f"进行中：{a['kind']} {a['target']}（阶段 {a['stage']}）")
    if v["holding"]:
        lines.append(f"手里：{v['holding']['target']}")
    lines.append("")
    lines.append(" 序  编号       颜色    层  状态      次数  支撑")
    for t in v["targets"]:
        lines.append(f" {t['order']:<3} {t['id']:<10} {t['color']:<7} {t['layer']:<3} "
                     f"{STATUS_TEXT.get(t['status'], t['status']):<8} {t['attempts']:<5} "
                     f"{'、'.join(t['supports']) or '-'}")
    for s in v["stuck"]:
        if s["blocks"]:
            lines.append(f"卡住：{s['id']}（{STATUS_TEXT[s['status']]}）挡住了 {'、'.join(s['blocks'])}")
    for w in v.get("waiting", []):
        lines.append(f"暂不能抓 {w['id']}：{w['why']}")
    if v["message"]:
        lines.append(v["message"])
    lines.append("下一步：" + " | ".join(v["next"]))
    return "\n".join(lines)


def cmd_pick(args: argparse.Namespace) -> Tuple[int, Dict[str, Any]]:
    try:
        bbox = actions.parse_pixels(args.bbox, "bbox")
        uv = actions.parse_pixels(args.uv, "uv")
    except ValueError as exc:
        return _err(str(exc))
    return _with_ctx(f"pick {args.id}", lambda c: actions.cmd_pick(c, args.id, bbox, uv))


def cmd_place(args: argparse.Namespace) -> Tuple[int, Dict[str, Any]]:
    return _with_ctx(f"place {args.id}", lambda c: actions.cmd_place(c, args.id))


def cmd_verify(args: argparse.Namespace) -> Tuple[int, Dict[str, Any]]:
    return _with_ctx(f"verify {args.id}", lambda c: actions.cmd_verify(c, args.id))


def cmd_observe(args: argparse.Namespace) -> Tuple[int, Dict[str, Any]]:
    return _with_ctx("observe", lambda c: actions.cmd_observe(c, args.file))


def cmd_simple(name: str) -> Callable[[argparse.Namespace], Tuple[int, Dict[str, Any]]]:
    fn = {"up": actions.cmd_up, "down": actions.cmd_down, "retreat": actions.cmd_retreat,
          "resolve": actions.cmd_resolve}[name]
    return lambda args: _with_ctx(name, fn)


def cmd_build(args: argparse.Namespace) -> Tuple[int, Dict[str, Any]]:
    if not args.auto:
        return _err("现在只有 build --auto（模拟里按计划自动搭完）")
    return _with_ctx("build --auto", lambda c: actions.cmd_auto(c, args.max_steps))


def cmd_doctor(args: argparse.Namespace) -> Tuple[int, Dict[str, Any]]:
    checks = []

    def add(name: str, ok: Any, detail: str) -> None:
        checks.append({"check": name, "ok": ok, "detail": detail})

    add("python", sys.version_info >= (3, 10), f"{platform.python_version()}（{sys.executable}）")
    try:
        cfg = load_config(args.config)
        unmeasured = [k for k, v in cfg.as_dict().items() if v is None]
        add("参数文件", True, cfg.source + ("；还没实测：" + "、".join(unmeasured) if unmeasured else ""))
    except ConfigError as exc:
        add("参数文件", False, "；".join(exc.problems))
    fp = default_frame_path()
    add("底板标定", fp.is_file(), str(fp) + ("" if fp.is_file() else "（不存在：B 测点后运行 board-fit）"))
    skill, tried = find_live_skill()
    add("官方 lite-grasp", skill is not None,
        str(skill) if skill else f"没找到（模拟模式不需要）。找过：{'；'.join(tried)}；可用 {ENV_SKILL} 指定")
    checks.extend(envcheck.check_kinematics(skill))
    checks.extend(envcheck.check_vision_libs())
    add("ROS_DOMAIN_ID", bool(os.environ.get("ROS_DOMAIN_ID")) or None,
        os.environ.get("ROS_DOMAIN_ID") or "没设（真机模式由官方 preflight 处理）")
    gui = bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")) and bool(shutil.which("zenity"))
    mode = os.environ.get(ENV_MODE) or "gui"
    add("放行弹窗", gui or mode == "tty" or None,
        "zenity 可用" if gui else (f"{ENV_MODE}=tty（终端确认）" if mode == "tty" else
                                    "没有图形界面或没装 zenity：真机动作会被拒绝（模拟模式不受影响）"))
    r = store.run_root()
    cur = store.current_build_id(r)
    add("当前搭建", None, f"{r}；当前 {cur or '无'}")
    add("系统", os.name == "posix" or None, f"{platform.system()} {platform.release()}"
                                           + ("" if os.name == "posix" else "（真机模式只能在主控 Ubuntu 上开）"))
    bad = [c for c in checks if c["ok"] is False]
    return (0 if not bad else 1), {"ok": not bad, "status": "done" if not bad else "failed", "checks": checks}


# ---------------- 注册 ----------------

def register(sub: Any) -> None:
    p = sub.add_parser("doctor", help="环境自检（不动机器人）")
    p.add_argument("--config", help="参数文件，默认 config/tuning.yaml")
    p.set_defaults(func=cmd_doctor)

    p = sub.add_parser("start", help="开始一次搭建：--sim [场景] 模拟，或 --live 真机")
    p.add_argument("layout", help="布局文件（block-lab/3 或 /2）")
    p.add_argument("--sim", nargs="?", const="", default=None, metavar="场景.json",
                   help="模拟模式；可给模拟场景文件（不给就用默认场景）")
    p.add_argument("--live", action="store_true", help="真机模式（只在主控电脑上）")
    p.add_argument("--config", help="参数文件，默认 config/tuning.yaml")
    p.add_argument("--board", help="底板标定文件（真机），默认 ~/.team_calib/board_frame.json")
    p.add_argument("--surface-z", type=finite_float, help="底板表面的世界 z（米），覆盖底板标定里的值")
    p.add_argument("--keep-order", action="store_true", help="不自动重排顺序")
    p.add_argument("--force", action="store_true", help="当前搭建没收尾也丢下它重新开始")
    p.set_defaults(func=cmd_start)

    p = sub.add_parser("status", help="看当前搭建的状态和建议的下一步（不动机器人）")
    p.add_argument("--config", help="参数文件")
    p.add_argument("--events", type=int, default=8, help="显示最近几条事件")
    p.add_argument("--text", action="store_true", help="打印给人看的中文摘要")
    p.set_defaults(func=cmd_status)

    p = sub.add_parser("observe", help="看取料区有哪些积木（模拟自动生成；真机用 --file 给观测文件）")
    p.add_argument("--file", help="观测文件（team-observation/1）")
    p.set_defaults(func=cmd_observe)

    for name, hlp in (("up", "起栈（官方 up，要放行）"), ("down", "收工（官方 down）"),
                      ("retreat", "收手：竖直抬高后撤（官方 retreat），并放弃做到一半的动作"),
                      ("resolve", "结果未知被锁住后，由 B 在弹窗里选实际情况并解锁")):
        p = sub.add_parser(name, help=hlp)
        p.set_defaults(func=cmd_simple(name))

    p = sub.add_parser("pick", help="抓布局里编号为 id 的那块（从取料区）；按提示补 --bbox / --uv")
    p.add_argument("id")
    p.add_argument("--bbox", help="头部图像上的框 '[x0,y0,x1,y1]'")
    p.add_argument("--uv", help="腕部图像上的像素点 '[u,v]'")
    p.set_defaults(func=cmd_pick)

    p = sub.add_parser("place", help="把手里的积木放到 id 的目标位置")
    p.add_argument("id")
    p.set_defaults(func=cmd_place)

    p = sub.add_parser("verify", help="复检 id 放得对不对（模拟自动判；真机由人在弹窗里判）")
    p.add_argument("id")
    p.set_defaults(func=cmd_verify)

    p = sub.add_parser("reset", help="failed / verify_failed 的积木重新计为待抓（B 处理好积木后在弹窗里确认）")
    p.add_argument("id")
    p.set_defaults(func=lambda a: _with_ctx(f"reset {a.id}", lambda c: actions.cmd_reset(c, a.id)))

    p = sub.add_parser("build", help="build --auto：模拟里按计划自动搭完")
    p.add_argument("--auto", action="store_true")
    p.add_argument("--max-steps", type=int, default=300)
    p.set_defaults(func=cmd_build)
