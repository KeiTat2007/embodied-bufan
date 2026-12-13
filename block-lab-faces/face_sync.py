"""小卓表情联动。只读 fastbuild 的运行记录，用本地网页播放，不导入控制程序。"""
from __future__ import annotations

import argparse
import json
import os
import threading
import time
import webbrowser
from functools import lru_cache
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

HERE = Path(__file__).resolve().parent
NAMES = dict(idle="等你呀", think="想一想", search="找积木", focus="瞄准中",
             done="搭好啦", love="喜欢你", sleep="打个盹", help="帮帮我", pause="停一下")
# 两个收尾表情各播一轮。中途有新任务或异常立即打断。
DONE_SECONDS, LOVE_SECONDS = 2.4, 2.4
INTERVAL = 0.15


@lru_cache(maxsize=2)
def _cached_text(path: Path, stamp: tuple) -> str:
    # CURRENT 和 build.json 使用原子替换。只在版本变化时短暂打开文件。
    return path.read_text(encoding="utf-8-sig")


def record_text(path: Path) -> str:
    st = path.stat()
    return _cached_text(path, (st.st_ino, st.st_mtime_ns, st.st_size))


def running_face(event: dict, previous: str) -> str:
    """Windows 命令持锁时仅看追加日志，完成必须等解锁后核对账本。"""
    kind = event.get("kind")
    if (kind in {"blocked", "refused", "pick_failed", "inflight_found", "action_abandoned"}
            or event.get("status") in {"unknown", "refused"}
            or event.get("granted") is False or event.get("result") == "FAIL"):
        return "pause"
    if kind == "need_input":
        return "help"
    if kind in {"pick_start", "detect_other", "candidate_rejected"} or event.get("phase") == "detect":
        return "search"
    if kind == "vision":
        return "search" if event.get("what") == "head" else "focus"
    if kind == "manual_input":
        return "search" if event.get("bbox") else "focus"
    if kind == "started" or event.get("phase") == "up" or event.get("what") == "auto":
        return "think"
    if kind in {"picked", "place_start", "placed", "arm_switched"} or event.get("phase") in {
            "plan", "demo", "tri", "pre", "grasp", "place_block"}:
        return "focus"
    return previous


def last_event(path: Path) -> dict:
    """只检查追加日志末尾的完整记录，跳过可能正在写入的一行。"""
    try:
        with path.open("rb") as stream:
            size = stream.seek(0, 2)
            stream.seek(max(0, size - 32768))
            lines = stream.read().split(b"\n")[:-1]
    except FileNotFoundError:
        return {}
    for line in reversed(lines):
        try:
            obj = json.loads(line)
        except (ValueError, UnicodeError):
            continue
        if isinstance(obj, dict):
            return obj
    return {}


def classify(build: dict, event: dict, orphan: bool = False) -> str:
    """由当前账本判定表情。日志只补充等人操作、退回等信息。"""
    targets = build.get("targets")
    if build.get("blocked") is not None or orphan:
        return "pause"
    if not isinstance(targets, dict) or not targets:
        return "idle"
    blocks = list(targets.values())
    if not all(isinstance(b, dict) for b in blocks):
        return "pause"
    statuses = {b.get("status") for b in blocks}
    if not statuses <= {"pending", "holding", "placed", "verified"}:
        return "pause"
    order = (build.get("plan") or {}).get("order")
    if order is not None and (len(order) != len(targets) or set(order) != set(targets)):
        return "pause"
    action = build.get("action") or {}
    kind = event.get("kind")
    if kind in ("blocked", "inflight_found") or event.get("status") == "unknown":
        return "pause"
    if statuses == {"verified"}:
        # 单次 auto 返回 done 也可能只是到了 --max-blocks 的上限。
        if action or build.get("holding"):
            return "pause"
        if not all((b.get("verify") or {}).get("result") == "PASS" for b in blocks):
            return "pause"
        return "done"
    if kind == "need_input" and action.get("target") == event.get("target"):
        return "help"
    if (kind in {"refused", "pick_failed", "grant_revoked", "action_abandoned"}
            or (kind == "approval" and event.get("granted") is False)
            or (kind == "verify_done" and event.get("status") != "done")
            or (kind == "official" and event.get("status") == "refused")):
        return "pause"
    if kind == "official" and event.get("phase") == "down" and event.get("status") == "ok":
        return "idle"
    if action.get("kind") == "pick":
        # need_bbox/need_uv_* 也是自动视觉运算的正常阶段，不能据此直接判成求助。
        if action.get("stage") in {"detect_frame", "need_bbox"}:
            return "search"
        if action.get("stage") in {"plan", "demo", "need_uv_tri", "pre", "need_uv_grasp"}:
            return "focus"
        return "pause"
    if action.get("kind") == "place" or build.get("holding") or statuses & {"holding", "placed"}:
        return "focus"
    if action:
        return "pause"
    return "think"


def snapshot(root: Path, previous: str = "idle", previous_id: str | None = None) -> tuple[str, str]:
    try:
        bid = record_text(root / "CURRENT").strip()
    except FileNotFoundError:
        return "", "idle"
    if not bid:
        return "", "idle"
    folder = (root / bid).resolve()
    if folder.parent != root or folder.name != bid:
        raise ValueError("CURRENT 编号无效")
    event = last_event(folder / "events.jsonl")
    if os.name == "nt" and (folder / "lock").exists():
        return bid, running_face(event, previous if previous_id == bid else "think")
    build = json.loads(record_text(folder / "build.json"))
    if not isinstance(build, dict) or build.get("build_id") != bid or build.get("format") != "team-build/1":
        raise ValueError("build.json 的编号或格式不匹配")
    # 正常的官方调用会同时有 lock 和 inflight。遗留的 inflight 不能当作已完成。
    orphan = (folder / "inflight.json").is_file() and not (folder / "lock").is_file()
    return bid, classify(build, event, orphan)


class Watcher:
    """按搭建编号记住收尾进度。客户端刷新不会重新庆祝。"""
    def __init__(self, root: Path):
        self.root = root.expanduser().resolve()
        self.bid = None
        self.finished_at = None
        self.error = None
        self.face = "idle"

    def update(self, now: float) -> str:
        try:
            bid, state = snapshot(self.root, self.face, self.bid)
        except (OSError, ValueError, TypeError, AttributeError) as exc:
            if str(exc) != self.error:
                self.error = str(exc)
                print(f"暂时读不到搭建记录，显示暂停。{exc}", flush=True)
            self.face = "pause"
            return self.face
        self.error = None
        first = self.bid is None
        if bid != self.bid:
            self.bid = bid
            self.finished_at = None
        if state == "done":
            if self.finished_at is None:
                # 启动时已经完成的是旧任务。保留休息状态，避免每次重启都报喜。
                self.finished_at = float("-inf") if first else now
            age = now - self.finished_at
            if age >= DONE_SECONDS + LOVE_SECONDS:
                state = "sleep"
            elif age >= DONE_SECONDS:
                state = "love"
        elif state in {"think", "search", "focus"}:
            self.finished_at = None
        self.face = state
        return state

    def watch(self, stopped: threading.Event):
        previous = None
        while not stopped.is_set():
            current = self.update(time.monotonic())
            if current != previous:
                print(time.strftime("%H:%M:%S"), NAMES[current], flush=True)
                previous = current
            stopped.wait(INTERVAL)


def server_for(watcher: Watcher, host: str, port: int) -> ThreadingHTTPServer:
    # 固定白名单，只读两个页面资源和当前表情。没有目录浏览、控制或日志下载接口。
    page = (HERE / "live.html").read_bytes()
    js = (HERE / "faces.js").read_bytes()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            route = urlsplit(self.path).path
            if route in ("/", "/demo"):
                payload, mime = page, "text/html"
            elif route == "/faces.js":
                payload, mime = js, "text/javascript"
            elif route == "/state":
                payload, mime = json.dumps({"face": watcher.face}).encode(), "application/json"
            else:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", mime + "; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            try:
                self.wfile.write(payload)
            except (BrokenPipeError, ConnectionResetError):
                pass

    return ThreadingHTTPServer((host, port), Handler)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=os.getenv("FASTBUILD_RUN_DIR") or "~/.team_runs_fast",
                        help="包含 CURRENT 的运行目录，默认使用 fastbuild 的配置")
    parser.add_argument("--bind", default="127.0.0.1", help="默认仅本机。独立浏览器屏幕可指定主控的局域网 IP")
    parser.add_argument("--port", type=int, default=8767)
    parser.add_argument("--no-open", action="store_true", help="只启动服务，不自动打开浏览器")
    parser.add_argument("--demo", action="store_true", help="仅演示七个表情，不读取搭建记录")
    args = parser.parse_args()
    watcher = Watcher(args.root)
    try:
        server = server_for(watcher, args.bind, args.port)
    except OSError as exc:
        parser.error(f"表情服务无法启动。{exc}。若端口被占用可指定 --port 8768")
    stopped = threading.Event()
    with server:
        host, port = server.server_address[:2]
        url = f"http://{host}:{port}/" + ("demo" if args.demo else "")
        if args.demo:
            print("七步演示，未读取搭建记录。", flush=True)
        else:
            print("只读监听", watcher.root, flush=True)
            threading.Thread(target=watcher.watch, args=(stopped,), daemon=True).start()
        print("表情页", url, "  F 或双击全屏，Ctrl+C 结束服务", flush=True)
        if not args.no_open:
            threading.Thread(target=webbrowser.open, args=(url,), daemon=True).start()
        try:
            server.serve_forever(poll_interval=.25)
        except KeyboardInterrupt:
            pass
        finally:
            stopped.set()


if __name__ == "__main__":
    main()
