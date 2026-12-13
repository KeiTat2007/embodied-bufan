"""可选的集成测试。从团队仓库运行，使用临时目录和 fastbuild 的模拟模式。"""
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from urllib.request import urlopen

from face_sync import Watcher, server_for

TEAM = Path(__file__).resolve().parents[1]


@unittest.skipUnless((TEAM / "fastbuild" / "cli.py").is_file(), "未找到上级目录中的 fastbuild")
class RobotSimulation(unittest.TestCase):
    def test_two_blocks(self):
        with tempfile.TemporaryDirectory(prefix="face_sim_") as tmp:
            root = Path(tmp).resolve()
            env = dict(os.environ, FASTBUILD_RUN_DIR=str(root), PYTHONIOENCODING="utf-8",
                       PYTHONDONTWRITEBYTECODE="1")
            layout = json.loads((TEAM / "block-lab/block-layout.v3.example.json").read_text(encoding="utf-8"))
            layout["steps"] = layout["steps"][:2]
            path = root / "two-blocks.json"
            path.write_text(json.dumps(layout), encoding="utf-8")
            watcher = Watcher(root)
            stop = threading.Event()
            stream = []

            def sim(*args):
                # 只对本测试刚创建的模拟记录执行自动搭建。
                if args[0] == "auto":
                    bid = (root / "CURRENT").read_text(encoding="utf-8").strip()
                    record = json.loads((root / bid / "build.json").read_text(encoding="utf-8"))
                    self.assertEqual(record["mode"], "sim")
                r = subprocess.run([sys.executable, "-m", "fastbuild.cli", *args], cwd=TEAM, env=env,
                                   capture_output=True, encoding="utf-8", timeout=120)
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                self.assertTrue(json.loads(r.stdout)["ok"])

            with server_for(watcher, "127.0.0.1", 0) as server:
                url = "http://127.0.0.1:%s/state" % server.server_port

                def record():
                    while not stop.is_set():
                        with urlopen(url, timeout=2) as res:
                            face = json.load(res)["face"]
                        if not stream or stream[-1] != face:
                            stream.append(face)
                        stop.wait(.08)

                worker = threading.Thread(target=watcher.watch, args=(stop,), daemon=True)
                web = threading.Thread(target=server.serve_forever, daemon=True)
                monitor = threading.Thread(target=record, daemon=True)
                web.start()
                worker.start()
                monitor.start()
                try:
                    time.sleep(.35)
                    sim("start", str(path), "--sim")
                    time.sleep(.4)
                    sim("auto", "--max-blocks", "1")
                    time.sleep(.6)
                    self.assertNotIn("done", stream)
                    self.assertEqual(stream[-1], "think")
                    sim("auto", "--max-blocks", "1")
                    time.sleep(5.6)
                finally:
                    stop.set()
                    monitor.join(3)
                    worker.join(3)
                    server.shutdown()
                    web.join(3)
                print(" -> ".join(stream))
                self.assertEqual(stream, ["idle", "think", "search", "focus", "think",
                                          "search", "focus", "done", "love", "sleep"])


if __name__ == "__main__":
    unittest.main()
