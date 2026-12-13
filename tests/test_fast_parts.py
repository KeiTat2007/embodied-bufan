"""fastbuild 零件：参数文件、PhysBrain 客户端（本地假服务）、tri 等待补丁（假官方模块）、腕部投影（假官方模块）。"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from fastbuild import wristproj
from fastbuild.config import ConfigError, load_fast, parse_fast
from fastbuild.physbrain import PhysBrain

REPO = Path(__file__).resolve().parent.parent
SITEPATCH = REPO / "fastbuild" / "sitepatch"


class FastConfigTest(unittest.TestCase):
    def test_default_file_is_valid(self):
        f = load_fast()
        self.assertIn(f["fast.pb_mode"], (0, 1, 2))
        self.assertIsNone(f["fast.tri_settle_s"], "仓库默认不改官方 tri 等待")
        for c in ("white", "yellow", "red", "green", "black"):
            self.assertEqual(set(f.color(c)), {"h_lo", "h_hi", "s_min", "s_max", "v_min", "v_max"})

    def test_out_of_range_and_inconsistent_rejected(self):
        base = load_fast().as_dict()

        def nest(flat):
            out = {}
            for k, v in flat.items():
                cur = out
                parts = k.split(".")
                for p in parts[:-1]:
                    cur = cur.setdefault(p, {})
                cur[parts[-1]] = v
            return out

        bad = dict(base)
        bad["fast.pb_mode"] = 3
        with self.assertRaises(ConfigError):
            parse_fast(nest(bad))
        bad = dict(base)
        bad["vision.head_area_min_px"] = 30000
        bad["vision.head_area_max_px"] = 20000
        with self.assertRaises(ConfigError):
            parse_fast(nest(bad))
        bad = dict(base)
        bad["fast.tri_settle_s"] = 0.2
        with self.assertRaises(ConfigError):
            parse_fast(nest(bad))
        bad = dict(base)
        bad["fast.unknown_key"] = 1
        with self.assertRaises(ConfigError):
            parse_fast(nest(bad))
        ok = parse_fast({**nest(base), "phrases": dict(load_fast().phrases)})
        self.assertEqual(ok.as_dict(), base)

    def test_overrides_checked(self):
        f = load_fast()
        self.assertEqual(f.with_overrides({"fast.pb_mode": 0})["fast.pb_mode"], 0)
        with self.assertRaises(ConfigError):
            f.with_overrides({"fast.pb_mode": 9})


# ---------------- PhysBrain 假服务 ----------------

class _PB(BaseHTTPRequestHandler):
    state = {}

    def log_message(self, *a):
        pass

    def do_GET(self):
        self.send_response(200 if self.path == "/healthz" else 404)
        self.end_headers()
        self.wfile.write(b"ok")

    def do_POST(self):
        st = self.state
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n))
        st.setdefault("hosts", []).append(self.headers.get("Host"))
        if st.get("only_local_host") and not str(self.headers.get("Host", "")).startswith("127.0.0.1"):
            self.send_response(421)
            self.end_headers()
            return
        if self.headers.get("Authorization") != "Bearer t0k":
            self.send_response(401)
            self.end_headers()
            return
        if "id" not in body:                  # 通知
            self.send_response(202)
            self.end_headers()
            return
        if body["method"] == "initialize":
            res = {"protocolVersion": "2025-03-26", "capabilities": {"tools": {}}, "serverInfo": {"name": "fake"}}
        elif body["method"] == "tools/call":
            st["calls"] = st.get("calls", 0) + 1
            args = body["params"]["arguments"]
            st["last_args"] = {k: (v if k != "image_base64" else len(v)) for k, v in args.items()}
            if st.get("busy", 0) > 0:
                st["busy"] -= 1
                data = {"ok": False, "reason": "server busy", "retry_after_s": 0.05}
            else:
                data = {"ok": True, "point_pixels": {"x": 321, "y": 123}, "latency_s": 0.01}
            res = {"content": [{"type": "text", "text": json.dumps(data)}], "isError": False}
        else:
            res = {}
        out = json.dumps({"jsonrpc": "2.0", "id": body["id"], "result": res}).encode()
        sse = st.get("sse")
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream" if sse else "application/json")
        self.send_header("Mcp-Session-Id", "s1")
        self.end_headers()
        self.wfile.write(b"event: message\ndata: " + out + b"\n\n" if sse else out)


class PhysBrainClientTest(unittest.TestCase):
    def setUp(self):
        _PB.state = {}
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), _PB)
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.tmp = Path(tempfile.mkdtemp(prefix="fast_pb_"))
        self.img = self.tmp / "a.jpg"
        self.img.write_bytes(b"\xff\xd8fakejpeg")

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def pb(self, **kw):
        return PhysBrain(f"http://localhost:{self.port}/mcp", "t0k", timeout_s=5, busy_wait_max_s=1, **kw)

    def test_locate_ok_json_and_sse(self):
        for sse in (False, True):
            _PB.state = {"sse": sse}
            loc = self.pb().locate(str(self.img), "the red cube")
            self.assertTrue(loc.ok, loc.reason)
            self.assertEqual(loc.point, [321.0, 123.0])
            self.assertEqual(_PB.state["last_args"]["target"], "the red cube")

    def test_busy_then_ok(self):
        _PB.state = {"busy": 2}
        loc = self.pb().locate(str(self.img), "the red cube")
        self.assertTrue(loc.ok)
        self.assertEqual(_PB.state["calls"], 3)

    def test_busy_too_long_gives_up(self):
        _PB.state = {"busy": 100}
        p = PhysBrain(f"http://localhost:{self.port}/mcp", "t0k", timeout_s=5, busy_wait_max_s=0.12)
        loc = p.locate(str(self.img), "x")
        self.assertFalse(loc.ok)
        self.assertIn("busy", loc.reason)

    def test_host_rewrite_on_421(self):
        _PB.state = {"only_local_host": True}
        loc = self.pb().locate(str(self.img), "x")
        self.assertTrue(loc.ok, loc.reason)
        self.assertTrue(any(str(h).startswith("127.0.0.1") for h in _PB.state["hosts"]))

    def test_bad_token_and_healthz(self):
        p = PhysBrain(f"http://127.0.0.1:{self.port}/mcp", "wrong", timeout_s=5)
        loc = p.locate(str(self.img), "x")
        self.assertFalse(loc.ok)
        self.assertIn("401", loc.reason)
        self.assertTrue(p.healthz())

    def test_from_env(self):
        old = {k: os.environ.pop(k, None) for k in ("PB_URL", "PB_TOKEN")}
        try:
            self.assertIsNone(PhysBrain.from_env())
            os.environ["PB_URL"] = f"http://127.0.0.1:{self.port}/mcp"
            os.environ["PB_TOKEN"] = "t0k"
            self.assertTrue(PhysBrain.from_env().locate(str(self.img), "x").ok)
        finally:
            for k, v in old.items():
                os.environ.pop(k, None)
                if v is not None:
                    os.environ[k] = v


# ---------------- 假的官方模块 ----------------

FAKE_PIPELINE = '''
def refine_target_by_tri(target, uv, arm="left", img_dir=None, tag="tri_fix", baseline_mm=60.0,
                         patch=None, settle_s=15.0, steps=6, depth_tol_mm=None, mask=None):
    return settle_s

def side_call():
    return refine_target_by_tri(None, None, settle_s=3.0)

def state():
    return {"left": [0.0] * 7, "right": [0.0] * 7}
'''

FAKE_PERCEPTION = '''
import numpy as np
WRIST_W, WRIST_H = 1280, 720

class Kin:
    def __init__(self, arm="right"):
        self.arm = arm
    def fk(self, q, frame=None):
        # 相机在 (0, 0, 1) 竖直朝下：光轴 z 指向世界 -z，图像 x 沿世界 +x，图像 y 沿世界 -y
        R = np.array([[1.0, 0, 0], [0, -1.0, 0], [0, 0, -1.0]])
        return np.array([0.0, 0.0, 1.0]), R

def wrist_K(w=1280, h=720, arm="right"):
    return np.array([[1000.0, 0, 640.0], [0, 1000.0, 360.0], [0, 0, 1.0]])

def wrist_D(arm="right"):
    return np.zeros(5)
'''


class FakeOfficial(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="fast_off_"))
        pkg = self.tmp / "skill" / "lite_grasp_agent"
        pkg.mkdir(parents=True)
        (pkg / "__init__.py").write_text("", encoding="utf-8")
        (pkg / "pipeline.py").write_text(FAKE_PIPELINE, encoding="utf-8")
        (pkg / "perception.py").write_text(FAKE_PERCEPTION, encoding="utf-8")
        self.skill = self.tmp / "skill"

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _run(self, code, settle=None):
        env = dict(os.environ)
        env.pop("FAST_TRI_SETTLE_S", None)
        env["PYTHONPATH"] = os.pathsep.join([str(SITEPATCH), str(self.skill)])
        if settle is not None:
            env["FAST_TRI_SETTLE_S"] = settle
        env["PYTHONIOENCODING"] = "utf-8"
        p = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=60)
        self.assertEqual(p.returncode, 0, p.stderr)
        return p.stdout.strip(), p.stderr

    def test_settle_patch_only_when_env_set(self):
        code = "from lite_grasp_agent import pipeline as P; print(P.refine_target_by_tri(None, None), P.side_call())"
        out, _ = self._run(code)
        self.assertEqual(out, "15.0 3.0")
        out, err = self._run(code, settle="5")
        self.assertEqual(out, "5.0 3.0", "显式传 settle_s 的调用不能受影响")
        self.assertIn("15.0 -> 5.0", err)
        out, _ = self._run(code, settle="0.1")          # 超出 1–15 s 不生效
        self.assertEqual(out, "15.0 3.0")

    def test_projector_math_and_subprocess(self):
        r = wristproj.run_projector(self.skill, "left", [[0.1, 0.0, 0.5], [0.0, 0.05, 0.5], [0.0, 0.0, 1.5]], 60)
        self.assertTrue(r["ok"], r)
        p = r["points"]
        self.assertEqual(p[0]["uv"], [840.0, 360.0])   # 深 0.5 m，x 偏 0.1 m → 1000*0.2 = 200 px
        self.assertEqual(p[1]["uv"], [640.0, 260.0])   # 世界 +y → 图像 -y
        self.assertFalse(p[2]["ok"])                    # 在相机后面
        self.assertTrue(p[0]["in_view"])

    def test_projector_fails_softly(self):
        r = wristproj.run_projector(self.tmp / "nothing", "left", [[0, 0, 0.5]], 60)
        self.assertFalse(r["ok"])
        self.assertIn("reason", r)


if __name__ == "__main__":
    unittest.main()
