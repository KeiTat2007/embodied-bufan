#!/usr/bin/env python3
"""Prime Lite 真机最小验证：只读检查和单关节小动作（只用 Python 标准库）。

默认连本机的 motion_server（http://127.0.0.1:8765/mcp），在主控电脑上运行。
地址和 token 从命令行或环境变量读，本文件不含任何密钥：
  MCP_URL          默认 http://127.0.0.1:8765/mcp
  MCP_AUTH_TOKEN   motion_server 只听本机且没配 token 时不用设

用法：
  python3 scripts/robot_smoke.py probe        # 只读：工具列表、能力、状态、关节、末端、夹爪
  python3 scripts/robot_smoke.py wiggle --joint left_elbow_pitch --delta 0.15 --speed 0.15
                                              # arm → 单关节转 delta → 回原位 → stop
  python3 scripts/robot_smoke.py stop         # 停止下发并解除 arm
"""
import argparse
import json
import os
import sys
import time
import urllib.parse
import urllib.request

DEFAULT_URL = "http://127.0.0.1:8765/mcp"
MAX_DELTA = 0.3                  # 单次最多转 0.3 rad（约 17°）
SPEED_RANGE = (0.05, 0.2)        # speed_scale 只允许这个范围
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # 本机和局域网直连，不走代理


class Mcp:
    """最小的 MCP Streamable HTTP 客户端：initialize、tools/list、tools/call。"""

    def __init__(self, url, token=None):
        self.url, self.sid, self.n = url, None, 0
        self.base = {"Authorization": "Bearer " + token} if token else {}

    def _post(self, body, expect_reply=True):
        h = {"Content-Type": "application/json",
             "Accept": "application/json, text/event-stream", **self.base}
        # 服务端开了 MCP SDK 的 DNS 重绑定防护，只认 Host 为 localhost/127.0.0.1。
        # 从别的机器用局域网 IP 访问会得到 421 Invalid Host header，所以统一改写 Host。
        h["Host"] = "127.0.0.1:%d" % (urllib.parse.urlsplit(self.url).port or 80)
        if self.sid:
            h["Mcp-Session-Id"] = self.sid
        req = urllib.request.Request(self.url, json.dumps(body).encode(), h, method="POST")
        with OPENER.open(req, timeout=20) as r:
            self.sid = r.headers.get("Mcp-Session-Id") or self.sid
            raw = r.read().decode("utf-8", "replace")
            if not expect_reply:
                return None
            if "text/event-stream" in (r.headers.get("Content-Type") or ""):
                msgs = [json.loads(l[5:]) for l in raw.splitlines()
                        if l.startswith("data:") and l[5:].strip()]
                msgs = [m for m in msgs if m.get("id") == body.get("id")]
                return msgs[-1] if msgs else {}
            return json.loads(raw) if raw.strip() else {}

    def rpc(self, method, params=None):
        self.n += 1
        resp = self._post({"jsonrpc": "2.0", "id": self.n, "method": method, "params": params or {}})
        if "error" in resp:
            raise RuntimeError(f"{method}: {resp['error']}")
        return resp.get("result", {})

    def init(self):
        self.rpc("initialize", {"protocolVersion": "2025-03-26", "capabilities": {},
                                "clientInfo": {"name": "robot-smoke", "version": "0.2"}})
        self._post({"jsonrpc": "2.0", "method": "notifications/initialized"}, expect_reply=False)
        return self

    def call(self, tool, args=None):
        res = self.rpc("tools/call", {"name": tool, "arguments": args or {}})
        text = "".join(c.get("text", "") for c in res.get("content", []) if c.get("type") == "text")
        try:
            data = json.loads(text)
        except ValueError:
            data = {"raw": text}
        if res.get("isError"):
            raise RuntimeError(f"{tool} 返回错误: {text}")
        return data


def connect(url=None, token=None):
    url = url or os.environ.get("MCP_URL") or DEFAULT_URL
    token = token or os.environ.get("MCP_AUTH_TOKEN") or None
    return Mcp(url, token).init()


def show(title, data):
    print(f"\n=== {title} ===")
    print(json.dumps(data, ensure_ascii=False, indent=2)[:3000])


def joint_positions(js):
    """从 get_joint_state 的返回里取 {关节名: 角度}，兼容几种常见格式。"""
    d = js.get("state", js)
    if isinstance(d.get("joints"), dict):
        return {k: (v["position"] if isinstance(v, dict) else v) for k, v in d["joints"].items()}
    names = d.get("names") or d.get("name")
    pos = d.get("positions") or d.get("position")
    if names and pos:
        return dict(zip(names, pos))
    if isinstance(d.get("joints"), list):
        return {j["name"]: j["position"] for j in d["joints"]}
    raise RuntimeError("看不懂 get_joint_state 的格式，把 probe 的输出贴出来再改脚本")


def wait_arrived(m, timeout=25):
    t0 = time.time()
    time.sleep(0.3)  # 给服务一点时间把新轨迹登记进 status
    while time.time() - t0 < timeout:
        st = m.call("get_status").get("status", {})
        plan = st.get("plan") or {}
        if st.get("last_plan_error"):
            raise RuntimeError(f"规划失败: {st['last_plan_error']}")
        prog = plan.get("progress")
        if not plan or (prog is not None and prog >= 1.0):
            return st
        print(f"  progress={prog}  remaining={plan.get('remaining_s')}")
        time.sleep(0.5)
    raise TimeoutError("等待到位超时")


def wiggle(m, joint, delta, speed):
    """arm → 关节转 delta → 停 1 秒 → 转回原位 → stop。超出限幅直接拒绝。"""
    if not 0 < abs(delta) <= MAX_DELTA:
        raise ValueError(f"delta 必须在 ±{MAX_DELTA} rad 以内且不为 0，收到 {delta}")
    if not SPEED_RANGE[0] <= speed <= SPEED_RANGE[1]:
        raise ValueError(f"speed 必须在 {SPEED_RANGE[0]}–{SPEED_RANGE[1]} 之间，收到 {speed}")
    q = joint_positions(m.call("get_joint_state"))
    if joint not in q:
        raise ValueError(f"没有关节 {joint}，可选：{list(q)}")
    q0 = q[joint]
    print(f"{joint} 当前 {q0:.3f} rad，目标 {q0 + delta:.3f} rad，speed_scale={speed}")
    try:
        show("arm", m.call("arm", {"confirm": True}))
        m.call("move_joints_linear", {"named": {joint: q0 + delta}, "speed_scale": speed})
        wait_arrived(m)
        print(f"到位：{joint_positions(m.call('get_joint_state'))[joint]:.3f} rad")
        time.sleep(1)
        m.call("move_joints_linear", {"named": {joint: q0}, "speed_scale": speed})
        wait_arrived(m)
        print(f"回原位：{joint_positions(m.call('get_joint_state'))[joint]:.3f} rad")
    finally:
        show("stop", m.call("stop"))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=["probe", "wiggle", "stop"])
    ap.add_argument("--url", help=f"默认取环境变量 MCP_URL，再默认 {DEFAULT_URL}")
    ap.add_argument("--token", help="默认取环境变量 MCP_AUTH_TOKEN")
    ap.add_argument("--joint", default="left_elbow_pitch")
    ap.add_argument("--delta", type=float, default=0.15, help=f"弧度，限制在 ±{MAX_DELTA} 内")
    ap.add_argument("--speed", type=float, default=0.15, help="speed_scale，限制在 0.05–0.2")
    a = ap.parse_args()

    m = connect(a.url, a.token)

    if a.cmd == "probe":
        tools = [t["name"] for t in m.rpc("tools/list").get("tools", [])]
        print("tools:", tools)
        for t in ["capabilities", "get_status", "get_joint_state", "get_ee_state", "get_gripper_state"]:
            if t in tools:
                show(t, m.call(t))
        return
    if a.cmd == "stop":
        show("stop", m.call("stop"))
        return
    try:
        wiggle(m, a.joint, a.delta, a.speed)
    except ValueError as e:
        sys.exit(str(e))


if __name__ == "__main__":
    main()
