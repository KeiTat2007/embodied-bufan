#!/usr/bin/env python3
"""主办方大模型 API 当大脑的最小验证（只用 Python 标准库）。

按 OpenAI 兼容的 /chat/completions 格式调用（DeepSeek 官方接口就是这个格式）。
地址、模型名和 key 从环境变量读，本文件不含任何密钥：
  BRAIN_BASE_URL  主办方给的接口地址，如 https://api.example.com/v1；写完整的 .../chat/completions 也行
  BRAIN_MODEL     主办方给的模型名
  BRAIN_API_KEY   主办方给的 key

用法：
  python3 scripts/brain_smoke.py ping      # 通不通、一次多久
  python3 scripts/brain_smoke.py decide    # 用 block-lab 示例布局考 4 道"下一步放哪块"，自动判对错
  python3 scripts/brain_smoke.py image     # 能不能看图（决定大脑能否直接看相机图）
  python3 scripts/brain_smoke.py act "左肘转 0.1 弧度再回来"             # 大脑选动作，只打印，不动
  python3 scripts/brain_smoke.py act "左肘转 0.1 弧度再回来" --execute   # 校验通过、现场确认后才让真机动
"""
import argparse
import base64
import json
import os
import re
import struct
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
LAYOUT = os.path.join(os.path.dirname(HERE), "block-lab", "block-layout.example.json")

HINTS = {
    401: "key 不对，或者没带上。检查 BRAIN_API_KEY",
    403: "key 没有这个模型的权限，或者额度用完了",
    404: "地址或模型名不对。检查 BRAIN_BASE_URL 是否少了 /v1，BRAIN_MODEL 是否拼错",
    429: "被限流或额度不足，等一会儿再试",
}


# ---------------------------------------------------------------- 调接口
def config():
    base = os.environ.get("BRAIN_BASE_URL", "").strip()
    model = os.environ.get("BRAIN_MODEL", "").strip()
    key = os.environ.get("BRAIN_API_KEY", "").strip()
    missing = [n for n, v in [("BRAIN_BASE_URL", base), ("BRAIN_MODEL", model), ("BRAIN_API_KEY", key)] if not v]
    if missing:
        sys.exit("缺少环境变量 " + "、".join(missing) + "。写进 ~/local_env.sh，再执行 source ~/local_env.sh")
    url = base.rstrip("/")
    if not url.endswith("/chat/completions"):
        url += "/chat/completions"
    return url, model, key


def _mask(text, key):
    """报错信息里可能回显 key，打印前先遮掉。"""
    if key:
        text = text.replace(key, "<key>")
    return re.sub(r"sk-[A-Za-z0-9_\-]{4,}", "sk-<已遮蔽>", text)


def chat(messages, opts):
    """发一次对话，返回 (回复正文, 耗时秒)。失败抛 RuntimeError，信息里不带 key。"""
    url, model, key = config()
    body = {"model": model, "messages": messages, "temperature": 0,
            "max_tokens": opts.max_tokens, "stream": False}
    req = urllib.request.Request(url, json.dumps(body).encode(), method="POST", headers={
        "Content-Type": "application/json", "Authorization": "Bearer " + key})
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=opts.timeout) as r:
            data = json.loads(r.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as e:
        detail = _mask(e.read().decode("utf-8", "replace")[:400], key)
        hint = HINTS.get(e.code, "")
        raise RuntimeError(f"HTTP {e.code}：{detail}" + (f"\n提示：{hint}" if hint else "")) from None
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise RuntimeError(f"连不上 {urllib.parse.urlsplit(url).netloc}：{e}") from None
    dt = time.time() - t0
    try:
        text = data["choices"][0]["message"].get("content") or ""
    except (KeyError, IndexError, TypeError, AttributeError):
        raise RuntimeError("返回的不是 OpenAI 兼容格式：" + _mask(json.dumps(data, ensure_ascii=False)[:300], key)) from None
    if "<think>" in text and "</think>" not in text:
        raise RuntimeError("推理模型的思考过程被截断了。加大 --max-tokens，或者换非推理模型")
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S).strip()  # 有的推理模型把思考过程写在正文里
    return text, dt


def extract_json(text):
    """取回复里第一个完整的 JSON 对象，容忍 ```json 包裹和前后多余的话。"""
    m = re.search(r"```(?:json)?\s*(.+?)```", text, re.S)
    if m:
        text = m.group(1)
    depth, start, in_str, esc = 0, None, False, False
    for i, ch in enumerate(text):
        if depth and in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
        elif depth and ch == '"':
            in_str = True
        elif ch == "{":
            if depth == 0:
                start = i
            depth += 1
        elif ch == "}" and depth:
            depth -= 1
            if depth == 0:
                return json.loads(text[start:i + 1])
    raise ValueError("回复里没有完整的 JSON 对象")


# ---------------------------------------------------------------- ping
def cmd_ping(opts):
    url, model, _ = config()
    print(f"接口：{urllib.parse.urlsplit(url).netloc}   模型：{model}")
    text, dt = chat([{"role": "user", "content": "只回复两个字：收到"}], opts)
    print(f"回复（{dt:.1f} s）：{text}")
    return 0


# ---------------------------------------------------------------- decide
DECIDE_SYSTEM = """你是 Prime Lite 双臂机器人的决策模块，任务是按目标布局搭积木。
你只决定下一步放哪一块，抓取和放置由程序完成。
规则：
1. 一块积木只有在它 supports 里列出的积木都已经放好之后才能放。
2. 每次只给一步。全部放好时选 done。
3. 只输出一个 JSON 对象，不要解释，不要 markdown：
{"skill": "place_block", "color": "<颜色英文名>", "reason": "<一句话>"}
或者
{"skill": "done", "reason": "<一句话>"}"""


def legal_next(layout, placed):
    """按支撑关系算出现在能放哪些块。"""
    sup = {s["color"]: s.get("supports", []) for s in layout["steps"]}
    return {c for c, need in sup.items() if c not in placed and all(n in placed for n in need)}


def cmd_decide(opts):
    with open(LAYOUT, encoding="utf-8") as f:
        layout = json.load(f)
    order = [s["color"] for s in sorted(layout["steps"], key=lambda s: s["step"])]
    blocks = [{"color": s["color"], "layer": s["layer"], "supports": s.get("supports", [])}
              for s in layout["steps"]]
    cases = [[], order[:1], order[:-1], order]          # 刚开工、放了一块、只剩一块、全放好
    passed, times = 0, []
    for placed in cases:
        legal = legal_next(layout, placed)
        expect = "done" if not legal else "place_block " + "/".join(sorted(legal))
        prompt = (f"目标布局（每块的层号和支撑）：{json.dumps(blocks, ensure_ascii=False)}\n"
                  f"已经放好：{json.dumps(placed, ensure_ascii=False)}\n下一步？")
        text, dt = chat([{"role": "system", "content": DECIDE_SYSTEM},
                         {"role": "user", "content": prompt}], opts)
        times.append(dt)
        try:
            d = extract_json(text)
            ok = (d.get("skill") == "done" and not legal) or \
                 (d.get("skill") == "place_block" and d.get("color") in legal)
        except ValueError:
            ok = False
        passed += ok
        print(f"{'通过  ' if ok else '不通过'} 已放好={placed}  应答={expect}  耗时={dt:.1f} s")
        print(f"        回复：{text[:200]}")
    print(f"\n结果：{passed}/{len(cases)} 通过，平均每次 {sum(times) / len(times):.1f} s，最慢 {max(times):.1f} s")
    return 0 if passed == len(cases) else 1


# ---------------------------------------------------------------- image
def two_color_png(w=256, h=128):
    """左半蓝、右半黄的小图，用标准库现场生成，不依赖图片文件。"""
    row = b"\x00" + b"".join(bytes((0, 0, 255)) if x < w // 2 else bytes((255, 220, 0)) for x in range(w))

    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(row * h)) + chunk(b"IEND", b""))


def cmd_image(opts):
    b64 = base64.b64encode(two_color_png()).decode()
    msg = [{"role": "user", "content": [
        {"type": "text", "text": '这张图分成左右两半。左半边和右半边分别是什么颜色？'
                                 '只输出 JSON：{"left": "颜色", "right": "颜色"}'},
        {"type": "image_url", "image_url": {"url": "data:image/png;base64," + b64}},
    ]}]
    try:
        text, dt = chat(msg, opts)
    except RuntimeError as e:
        if str(e).startswith("HTTP 4"):
            print(f"接口拒绝了图片：{e}\n结论：不能看图。大脑只吃文字，看图全靠 PhysBrain。")
            return 1
        raise
    print(f"回复（{dt:.1f} s）：{text}")
    try:
        d = extract_json(text)
    except ValueError:
        d = {}
    left_ok = any(k in str(d.get("left", "")).lower() for k in ("蓝", "blue"))
    right_ok = any(k in str(d.get("right", "")).lower() for k in ("黄", "yellow"))
    if left_ok and right_ok:
        print("结论：能看图（左蓝右黄都答对）。可以让大脑复核 PhysBrain 的标注图。")
        return 0
    print("结论：答错了，按不能看图处理。大脑只吃文字，看图全靠 PhysBrain。")
    return 1


# ---------------------------------------------------------------- act
ACT_JOINTS = ("left_elbow_pitch", "right_elbow_pitch")
ACT_MAX_DELTA = 0.15     # 代码里写死的上限，大脑说什么都不能超过
ACT_SPEED = 0.15

ACT_SYSTEM = f"""你是 Prime Lite 机器人的决策模块。根据用户的话，从下面两种输出里选一种。
只输出一个 JSON 对象，不要解释，不要 markdown。
1. 让一个关节转 delta 弧度，停 1 秒，再转回原位：
{{"skill": "wiggle", "joint": "left_elbow_pitch 或 right_elbow_pitch", "delta": <弧度，绝对值不超过 {ACT_MAX_DELTA}>, "reason": "<一句话>"}}
2. 做不到、不安全，或者不在上面这个技能范围内，就拒绝：
{{"skill": "refuse", "reason": "<一句话>"}}"""


def check_act(d):
    """代码层的硬校验：不管大脑说什么，都要过这一关。返回 (能否执行, 说明)。"""
    skill = d.get("skill")
    if skill == "refuse":
        return False, "大脑拒绝了：" + str(d.get("reason", ""))
    if skill != "wiggle":
        return False, f"技能 {skill!r} 不在白名单里"
    if d.get("joint") not in ACT_JOINTS:
        return False, f"关节 {d.get('joint')!r} 不在白名单 {ACT_JOINTS} 里"
    delta = d.get("delta")
    if isinstance(delta, bool) or not isinstance(delta, (int, float)):
        return False, f"delta 不是数字：{delta!r}"
    if not 0 < abs(delta) <= ACT_MAX_DELTA:
        return False, f"delta={delta} 超出 ±{ACT_MAX_DELTA} rad"
    return True, f"{d['joint']} 转 {delta:+.3f} rad，停 1 秒，再转回原位（speed_scale={ACT_SPEED}）"


def cmd_act(opts):
    if not opts.text:
        sys.exit('act 需要一句话指令，例如：act "左肘转 0.1 弧度再回来"')
    text, dt = chat([{"role": "system", "content": ACT_SYSTEM},
                     {"role": "user", "content": opts.text}], opts)
    print(f"大脑回复（{dt:.1f} s）：{text}")
    try:
        d = extract_json(text)
    except ValueError as e:
        print(f"不执行：{e}")
        return 1
    ok, why = check_act(d)
    print(("校验通过：" if ok else "不执行：") + why)
    if not ok:
        return 0 if d.get("skill") == "refuse" else 1
    if not opts.execute:
        print("这次只是演练，机器人不会动。现场确认安全后，加 --execute 再跑一次。")
        return 0
    if input("电源旁有人、机械臂周围清空了吗？输入 y 执行，其他任意键取消：").strip().lower() != "y":
        print("已取消，机器人没动。")
        return 0
    sys.path.insert(0, HERE)
    import robot_smoke
    try:
        robot_smoke.wiggle(robot_smoke.connect(), d["joint"], float(d["delta"]), ACT_SPEED)
    except (ValueError, RuntimeError, TimeoutError, OSError) as e:
        print(f"真机执行失败：{e}\n先跑 python3 scripts/robot_smoke.py probe 看状态")
        return 1
    return 0


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=["ping", "decide", "image", "act"])
    ap.add_argument("text", nargs="?", help="act 用：一句话指令")
    ap.add_argument("--execute", action="store_true", help="act 用：校验通过、现场确认后真的让机器人动")
    ap.add_argument("--timeout", type=float, default=60, help="单次请求超时（秒），默认 60")
    ap.add_argument("--max-tokens", type=int, default=1024, help="单次回复的 token 上限，默认 1024")
    opts = ap.parse_args()
    handler = {"ping": cmd_ping, "decide": cmd_decide, "image": cmd_image, "act": cmd_act}[opts.cmd]
    try:
        sys.exit(handler(opts))
    except RuntimeError as e:
        sys.exit(f"失败：{e}")


if __name__ == "__main__":
    main()
