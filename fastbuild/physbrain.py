"""PhysBrain（主办方的视觉定位服务）的最小客户端：只用 pb_locate 问"某个东西在图里哪"。

只用标准库。地址和 token 从环境变量读（不写进仓库）：

    PB_URL    例如 http://<PhysBrain 地址>:<端口>/mcp
    PB_TOKEN  接入卡上的 token

服务特点（主办方 physbrain_guide.md）：一次只定位一个对象、只返回一个点；所有队共用一张 GPU，
忙时返回 server busy + retry_after_s，要按它等，不能立刻重试；"图里没有"的判断不可靠，所以
这里只拿它的点做参考，最终由颜色分割和官方 detect 的检查把关。
"""
from __future__ import annotations

import base64
import json
import math
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

ENV_URL, ENV_TOKEN = "PB_URL", "PB_TOKEN"
MAX_TRIES = 5          # 一次 locate 最多问几次（含第一次）
MIN_RETRY_S = 0.5      # 服务忙时两次请求的最短间隔
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))   # 局域网直连，不走代理


class PhysBrainError(Exception):
    pass


@dataclass
class Located:
    ok: bool
    point: Optional[List[float]]
    reason: str
    latency_s: float
    raw: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {"ok": self.ok, "point": self.point, "reason": self.reason, "latency_s": round(self.latency_s, 2)}


class PhysBrain:
    def __init__(self, url: str, token: Optional[str] = None, timeout_s: float = 20.0, busy_wait_max_s: float = 30.0):
        self.url = url
        self.token = token
        self.timeout_s = timeout_s
        self.busy_wait_max_s = busy_wait_max_s
        self.sid: Optional[str] = None
        self.n = 0
        self.rewrite_host = False
        self.ready = False

    @classmethod
    def from_env(cls, timeout_s: float = 20.0, busy_wait_max_s: float = 30.0) -> Optional["PhysBrain"]:
        url = (os.environ.get(ENV_URL) or "").strip()
        if not url:
            return None
        return cls(url, (os.environ.get(ENV_TOKEN) or "").strip() or None, timeout_s, busy_wait_max_s)

    # ---------- MCP ----------
    def _post(self, body: Dict[str, Any], expect_reply: bool = True) -> Dict[str, Any]:
        h = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
        if self.token:
            h["Authorization"] = "Bearer " + self.token
        if self.sid:
            h["Mcp-Session-Id"] = self.sid
        if self.rewrite_host:
            h["Host"] = "127.0.0.1:%d" % (urllib.parse.urlsplit(self.url).port or 80)
        req = urllib.request.Request(self.url, json.dumps(body).encode(), h, method="POST")
        try:
            with OPENER.open(req, timeout=self.timeout_s) as r:
                self.sid = r.headers.get("Mcp-Session-Id") or self.sid
                raw = r.read().decode("utf-8", "replace")
                ctype = r.headers.get("Content-Type") or ""
        except urllib.error.HTTPError as exc:
            if exc.code == 421 and not self.rewrite_host:      # 服务端只认本机 Host
                self.rewrite_host = True
                return self._post(body, expect_reply)
            if exc.code == 401:
                raise PhysBrainError("PhysBrain 拒绝了 token（401）：检查 PB_TOKEN") from exc
            raise PhysBrainError(f"PhysBrain HTTP {exc.code}") from exc
        except (urllib.error.URLError, OSError) as exc:
            raise PhysBrainError(f"连不上 PhysBrain：{exc}") from exc
        if not expect_reply:
            return {}
        if "text/event-stream" in ctype:
            msgs = [json.loads(l[5:]) for l in raw.splitlines() if l.startswith("data:") and l[5:].strip()]
            msgs = [m for m in msgs if m.get("id") == body.get("id")]
            return msgs[-1] if msgs else {}
        return json.loads(raw) if raw.strip() else {}

    def _rpc(self, method: str, params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        self.n += 1
        resp = self._post({"jsonrpc": "2.0", "id": self.n, "method": method, "params": params or {}})
        if "error" in resp:
            raise PhysBrainError(f"{method}: {resp['error']}")
        return resp.get("result", {})

    def init(self) -> "PhysBrain":
        if not self.ready:
            self._rpc("initialize", {"protocolVersion": "2025-03-26", "capabilities": {},
                                     "clientInfo": {"name": "fastbuild", "version": "1"}})
            self._post({"jsonrpc": "2.0", "method": "notifications/initialized"}, expect_reply=False)
            self.ready = True
        return self

    def _call(self, tool: str, args: Dict[str, Any]) -> Dict[str, Any]:
        res = self._rpc("tools/call", {"name": tool, "arguments": args})
        text = "".join(c.get("text", "") for c in res.get("content", []) if c.get("type") == "text")
        try:
            data = json.loads(text)
        except ValueError:
            data = {"ok": False, "reason": text[:200] or "空回复"}
        if res.get("isError") and data.get("ok") is not False:
            data = {"ok": False, "reason": text[:200]}
        return data if isinstance(data, dict) else {"ok": False, "reason": "回复不是对象"}

    # ---------- 定位 ----------
    def locate(self, image_path: str, target: str) -> Located:
        """问一次。服务忙就按 retry_after_s 等，总等待不超过 busy_wait_max_s。"""
        t0 = time.monotonic()
        try:
            b64 = base64.b64encode(Path(image_path).read_bytes()).decode()
        except OSError as exc:
            return Located(False, None, f"读不了图片：{exc}", 0.0)
        # 总预算：一次请求的超时 + 服务忙时最多等多久，用单调时钟算截止时间；次数也有上限。
        # 服务反复回 retry_after_s=0（或负数、NaN）时按最短间隔算，不会无限快速重试。
        deadline = t0 + self.timeout_s + self.busy_wait_max_s
        tries = 0
        while True:
            tries += 1
            try:
                self.init()
                data = self._call("pb_locate", {"target": target, "image_base64": b64})
            except PhysBrainError as exc:
                return Located(False, None, str(exc), time.monotonic() - t0)
            if data.get("ok") and isinstance(data.get("point_pixels"), dict):
                p = data["point_pixels"]
                try:
                    pt = [float(p["x"]), float(p["y"])]
                except (KeyError, TypeError, ValueError):
                    return Located(False, None, "point_pixels 格式不对", time.monotonic() - t0, data)
                if not all(math.isfinite(v) and v >= 0 for v in pt):
                    return Located(False, None, f"point_pixels 不是有效像素 {pt}", time.monotonic() - t0, data)
                return Located(True, pt, "ok", time.monotonic() - t0, data)
            ra = data.get("retry_after_s")
            if isinstance(ra, (int, float)) and not isinstance(ra, bool) and tries < MAX_TRIES:
                wait = float(ra) if math.isfinite(float(ra)) else self.busy_wait_max_s + 1
                wait = max(MIN_RETRY_S, wait)
                if time.monotonic() + wait <= deadline:
                    time.sleep(wait)
                    continue
            return Located(False, None, str(data.get("reason") or "没定位到")
                           + ("（服务忙，超出等待预算）" if ra is not None else ""), time.monotonic() - t0, data)

    def healthz(self) -> bool:
        u = urllib.parse.urlsplit(self.url)
        url = f"{u.scheme}://{u.netloc}/healthz"
        try:
            with OPENER.open(url, timeout=5) as r:
                return r.status == 200
        except (urllib.error.URLError, OSError):
            return False
