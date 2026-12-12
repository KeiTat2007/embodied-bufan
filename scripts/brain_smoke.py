#!/usr/bin/env python3
"""主办方大模型 API 当大脑的最小验证（只用 Python 标准库）。

主办方的 API 是中国移动 MoMA 平台（广州移动提供），OpenAI 兼容的 /chat/completions 接口。
地址和可用模型见主办方《合肥黑客松 CMCC-API DSH 配置文档》。本文件不含任何密钥：
  BRAIN_API_KEY   必填。组长向主办方领取，每组一个
  BRAIN_MODEL     可选，默认 deepseek-v4-flash（2026-12-12 实测选定）；命令行 --model 优先
  BRAIN_BASE_URL  可选，默认 https://moma.cmecloud.cn/tokenplan/v1

用法：
  python3 scripts/brain_smoke.py models    # key 能不能用、有哪些模型
  python3 scripts/brain_smoke.py ping      # 通不通、一次多久
  python3 scripts/brain_smoke.py decide    # 用 block-lab 示例布局考 4 道"下一步放哪块"，自动判对错
  python3 scripts/brain_smoke.py image     # 能不能看图（决定大脑能否直接看相机图）
  python3 scripts/brain_smoke.py act "左肘转 0.1 弧度再回来"             # 旧方案的演练：大脑选动作，只打印，不动
  # act --execute 会让真机动，属于旧方案，现在不要用：真机动作走主办方 lite-grasp（见 docs/最小验证.md）
  python3 scripts/brain_smoke.py decide --model zhipu/glm-5.4             # 换个模型比一比，名字照 models 的输出抄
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

DEFAULT_BASE_URL = "https://moma.cmecloud.cn/tokenplan/v1"   # 主办方配置文档给的 Base URL
DEFAULT_MODEL = "deepseek-v4-flash"   # /models 里的写法；配置文档写作 DeepSeek-V4-Flash，两种都能用

HINTS = {
    401: "key 不对，或者没带上。检查 BRAIN_API_KEY",
    403: "key 没有这个模型的权限，或者额度用完了",
    404: "地址或模型名不对。先跑 models，模型名照它列出的抄（带上 qwen/ 这类前缀）",
    429: "被限流或额度不足，等一会儿再试",
}
_NEEDS_TEMP1 = set()   # 只接受 temperature=1 的模型（例如 kimi/kimi-k3），第一次被拒后记下来


# ---------------------------------------------------------------- 调接口
def config(opts):
    base = (os.environ.get("BRAIN_BASE_URL") or DEFAULT_BASE_URL).strip().rstrip("/")
    if base.endswith("/chat/completions"):
        base = base[: -len("/chat/completions")]
    model = (opts.model or os.environ.get("BRAIN_MODEL") or DEFAULT_MODEL).strip()
    key = os.environ.get("BRAIN_API_KEY", "").strip()
    if not key:
        sys.exit("缺少环境变量 BRAIN_API_KEY（组长向主办方领取）。\n"
                 "  主控电脑：写进 ~/local_env.sh，再执行 source ~/local_env.sh\n"
                 '  Windows PowerShell：$env:BRAIN_API_KEY = Read-Host "key"')
    return base, model, key


def _mask(text, key):
    """报错信息里可能回显 key，打印前先遮掉。"""
    if key:
        text = text.replace(key, "<key>")
    return re.sub(r"sk-[A-Za-z0-9_\-]{4,}", "sk-<已遮蔽>", text)


def _request(url, key, body=None, timeout=60):
    """GET（body 为 None）或 POST JSON，返回解析后的 JSON。失败抛 RuntimeError，信息里不带 key。"""
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(url, data, method="GET" if body is None else "POST", headers={
        "Content-Type": "application/json", "Authorization": "Bearer " + key})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        detail = _mask(e.read().decode("utf-8", "replace")[:400], key)
        hint = HINTS.get(e.code, "")
        raise RuntimeError(f"HTTP {e.code}：{detail}" + (f"\n提示：{hint}" if hint else "")) from None
    except TimeoutError:
        raise RuntimeError(f"等了 {timeout:.0f} s 没等到回复，模型可能在长时间思考。"
                           "换个模型，或者加大 --timeout、加 --reasoning low") from None
    except (urllib.error.URLError, OSError) as e:
        raise RuntimeError(f"连不上 {urllib.parse.urlsplit(url).netloc}：{e}") from None
    try:
        return json.loads(raw)
    except ValueError:
        raise RuntimeError("返回的不是 JSON：" + _mask(raw[:300], key)) from None


def chat(messages, opts):
    """发一次对话，返回 (回复正文, 耗时秒)。"""
    base, model, key = config(opts)
    body = {"model": model, "messages": messages, "temperature": 1 if model in _NEEDS_TEMP1 else 0,
            "max_tokens": opts.max_tokens, "stream": False}
    if opts.reasoning:
        body["reasoning_effort"] = opts.reasoning   # 对应 DSH 里的"推理等级"
    t0 = time.time()
    try:
        data = _request(base + "/chat/completions", key, body, opts.timeout)
    except RuntimeError as e:
        if body["temperature"] == 1 or not (str(e).startswith("HTTP 400") and "temperature" in str(e).lower()):
            raise
        _NEEDS_TEMP1.add(model)
        print(f"提示：{model} 只接受 temperature=1，已改用 1 重发（同一道题的回答可能每次略有不同）", file=sys.stderr)
        body["temperature"] = 1
        t0 = time.time()
        data = _request(base + "/chat/completions", key, body, opts.timeout)
    dt = time.time() - t0
    try:
        choice = data["choices"][0]
        text = choice["message"].get("content") or ""
    except (KeyError, IndexError, TypeError, AttributeError):
        raise RuntimeError("返回的不是 OpenAI 兼容格式：" + _mask(json.dumps(data, ensure_ascii=False)[:300], key)) from None
    if ("<think>" in text and "</think>" not in text) or (not text.strip() and choice.get("finish_reason") == "length"):
        raise RuntimeError("模型还在思考就用完了 token 上限。加大 --max-tokens，或者加 --reasoning low")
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


# ---------------------------------------------------------------- models / ping
def cmd_models(opts):
    base, model, key = config(opts)
    try:
        data = _request(base + "/models", key, timeout=opts.timeout)
    except RuntimeError as e:
        if str(e).startswith("HTTP 404"):
            print("这个接口不提供模型列表。直接用主办方文档里的模型名，跑 ping 验证 key。")
            return 0
        raise
    ids = sorted(str(m.get("id", "?")) for m in data.get("data", []) if isinstance(m, dict))
    print(f"接口：{urllib.parse.urlsplit(base).netloc}   key 可用，共 {len(ids)} 个模型（* 是当前模型）：")
    for i in ids:   # 网关不分大小写（DeepSeek-V4-Flash 和 deepseek-v4-flash 都能用），比对时也不分
        print(("  * " if i.lower() == model.lower() else "    ") + i)
    if model.lower() not in {i.lower() for i in ids}:
        print(f"注意：当前模型 {model} 不在列表里。检查 BRAIN_MODEL 或 --model，照上面的名字抄")
        return 1
    return 0


def cmd_ping(opts):
    base, model, _ = config(opts)
    print(f"接口：{urllib.parse.urlsplit(base).netloc}   模型：{model}"
          + (f"   推理等级：{opts.reasoning}" if opts.reasoning else ""))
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
    _, model, _ = config(opts)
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
    print(f"\n结果（{model}）：{passed}/{len(cases)} 通过，"
          f"平均每次 {sum(times) / len(times):.1f} s，最慢 {max(times):.1f} s")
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
    _, model, _ = config(opts)
    b64 = base64.b64encode(two_color_png()).decode()
    msg = [{"role": "user", "content": [
        {"type": "text", "text": '这张图分成左右两半。左半边和右半边分别是什么颜色？'
                                 '只输出 JSON：{"left": "颜色", "right": "颜色"}'},
        {"type": "image_url", "image_url": {"url": "data:image/png;base64," + b64}},
    ]}]
    try:
        text, dt = chat(msg, opts)
    except RuntimeError as e:
        if str(e).startswith("HTTP 400"):   # 401/403/429 等不是图片的问题，照常报错
            print(f"接口拒绝了图片：{e}\n结论（{model}）：不能看图。大脑只吃文字，看图全靠 PhysBrain。")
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
        print(f"结论（{model}）：能看图（左蓝右黄都答对）。可以让大脑复核 PhysBrain 的标注图。")
        return 0
    print(f"结论（{model}）：答错了，按不能看图处理。大脑只吃文字，看图全靠 PhysBrain。")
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
    ap.add_argument("cmd", choices=["models", "ping", "decide", "image", "act"])
    ap.add_argument("text", nargs="?", help="act 用：一句话指令")
    ap.add_argument("--model", help=f"临时换模型，优先于环境变量 BRAIN_MODEL（默认 {DEFAULT_MODEL}）")
    ap.add_argument("--reasoning", choices=["low", "medium", "high"],
                    help="推理等级，对应 DSH 里的同名设置；不加就用接口默认")
    ap.add_argument("--execute", action="store_true", help="act 用：校验通过、现场确认后真的让机器人动")
    ap.add_argument("--timeout", type=float, default=60, help="单次请求超时（秒），默认 60")
    ap.add_argument("--max-tokens", type=int, default=2048, help="单次回复的 token 上限，默认 2048")
    opts = ap.parse_args()
    handler = {"models": cmd_models, "ping": cmd_ping, "decide": cmd_decide,
               "image": cmd_image, "act": cmd_act}[opts.cmd]
    try:
        sys.exit(handler(opts))
    except RuntimeError as e:
        sys.exit(f"失败：{e}")


if __name__ == "__main__":
    main()
