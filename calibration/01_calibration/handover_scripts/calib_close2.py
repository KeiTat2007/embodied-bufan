"""标定收尾（铁律 2 / §7）：两臂慢速 jpath 到安全低位 → 卸力 → 停栈。

不走 stock 的 demo→HANG（stock 的 HANG 会让腕关节贴限位，之前左臂因此 FAULT；
demo 那个位姿右臂也看不到板）。这里用零力矩下自然停住的安全低位，
逐臂做桌面禁区预检 + 慢速 jpath，到位后再卸力。
"""
import json
import time

from lite_grasp_agent import pipeline as P, stack

HANG_SAFE = {
    "left": [0.081, -1.562, 0.023, -0.034, 0.934, 0.340, 0.109],
    "right": [0.074, 1.486, -0.072, 0.051, -0.057, 0.119, -0.060],
}
DEMO = {"left": [0.4415, -1.0514, 0.0925, -1.8148, 0.4634, 0.1796, -0.0219],
        "right": [0.4388, 1.2481, -0.0936, 1.8053, -0.4633, 0.0684, -0.2278]}

rep = {"arms": {}}
for arm in ("left", "right"):
    info = {}
    q_cur = [float(v) for v in P.state()[arm]]
    info["q_start"] = [round(v, 4) for v in q_cur]
    q_hang = HANG_SAFE[arm]
    ck = stack.check_path(q_cur, q_hang, arm)
    info["check_direct"] = {"ok": ck["ok"], "bad": ck["bad"][:2]}
    if not ck["ok"]:
        # 直达预检不过 → 先回观察位（已验证净空）再下垂
        q_demo = DEMO[arm]
        ck2 = stack.check_path(q_cur, q_demo, arm)
        info["check_to_demo"] = {"ok": ck2["ok"], "bad": ck2["bad"][:2]}
        if ck2["ok"]:
            d = max(abs(a - b) for a, b in zip(q_cur, q_demo))
            r = P.call({"cmd": "jpath", "arm": arm, "q": q_demo,
                        "dur": max(12.0, d / 0.08), "label": "close_demo"})
            info["demo"] = {k: r.get(k) for k in ("error", "stable", "converged")}
            time.sleep(1.0)
            q_cur = [float(v) for v in P.state()[arm]]
            ck = stack.check_path(q_cur, q_hang, arm)
            info["check_to_hang"] = {"ok": ck["ok"], "bad": ck["bad"][:2]}
    if ck["ok"]:
        d = max(abs(a - b) for a, b in zip(q_cur, q_hang))
        r = P.call({"cmd": "jpath", "arm": arm, "q": q_hang,
                    "dur": max(20.0, d / 0.08), "label": "close_hang"})
        info["hang"] = {k: r.get(k) for k in ("error", "stable", "converged")}
        time.sleep(1.5)
    else:
        info["hang"] = {"skipped": "路径预检未过，臂保持原位"}
    q_end = [float(v) for v in P.state()[arm]]
    info["q_end"] = [round(v, 4) for v in q_end]
    info["hang_err"] = round(max(abs(a - b) for a, b in zip(q_end, q_hang)), 4)
    rep["arms"][arm] = info
    print(f"[{arm}] hang_err={info['hang_err']}  {info.get('hang')}", flush=True)

print(json.dumps(rep, ensure_ascii=False, indent=1))
print("\n=== 卸力 + 停栈 ===", flush=True)
down = stack.down(park_first=False, arms=("left", "right"))
print(json.dumps({k: v for k, v in down.items() if k != "park"},
                 ensure_ascii=False, indent=1))
