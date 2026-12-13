"""把几个世界点投影到腕部相机图像上（只读：读一次关节角，不发任何运动指令）。

在主控上由 fastbuild 当子进程调用：和 run_grab_flow.sh 一样先 source /opt/ros/jazzy 和官方工作区
（pinocchio 在那里），PYTHONPATH 加上 lite-grasp 目录，才能 import 官方 lite_grasp_agent。手动试：

    python3 -m fastbuild.wristproj --arm left --xyz 0.10 -0.42 0.55

输出一行 JSON：{"ok": true, "points": [{"uv": [u, v], "depth_m": ..., "in_view": true}, ...]}（--xyz 可给多次）。
用途：demo 位、pre 位拍到的腕部图里如果有两块同色积木，用头部相机（或 tri）估计的目标位置
投影出"目标大概在哪"。头部相机 xy 有 5–6 cm 的偏差，但对同一帧里的几块积木偏差方向一样，
所以把同色的其他积木也投影进来，按"整体平移一致"配对，就能分清是哪块。投影点只用来区分，
不当抓取点；抓取点仍是颜色分割出的顶面中心。
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

def project(arm: str, points: Sequence[Sequence[float]], q: Optional[Sequence[float]] = None) -> Dict[str, Any]:
    """points：一个或多个世界点。返回 {"ok", "points": [{"ok", "uv", "depth_m", "in_view"}...], "q"}。"""
    import numpy as np
    from lite_grasp_agent import pipeline as P
    from lite_grasp_agent import perception as PC
    from lite_grasp_agent.perception import Kin, wrist_D, wrist_K
    W = int(getattr(PC, "WRIST_W", 1280))
    H = int(getattr(PC, "WRIST_H", 720))
    if q is None:
        st = P.state()
        q = st.get(arm) if isinstance(st, dict) else None
        if q is None:
            return {"ok": False, "reason": f"读不到 {arm} 臂的关节角：{str(st)[:200]}"}
    kin = Kin(arm=arm)
    p_cam, R_cam = kin.fk(np.asarray(q, float), f"{arm}_wrist_camera_link")
    K = np.asarray(wrist_K(W, H, arm=arm), float)
    D = np.asarray(wrist_D(arm), float).reshape(-1)
    out = []
    for xyz in points:
        d = np.asarray(R_cam, float).T @ (np.asarray(xyz, float) - np.asarray(p_cam, float))
        if d[2] <= 1e-3:
            out.append({"ok": False, "reason": "点在相机后面", "depth_m": round(float(d[2]), 4)})
            continue
        try:
            import cv2
            uv, _ = cv2.projectPoints(d.reshape(1, 1, 3), np.zeros(3), np.zeros(3), K, D)
            u, v = float(uv[0, 0, 0]), float(uv[0, 0, 1])
        except ImportError:
            u = float(K[0, 0] * d[0] / d[2] + K[0, 2])
            v = float(K[1, 1] * d[1] / d[2] + K[1, 2])
        out.append({"ok": True, "uv": [round(u, 1), round(v, 1)], "depth_m": round(float(d[2]), 4),
                    "in_view": bool(0 <= u < W and 0 <= v < H)})
    return {"ok": bool(out) and bool(out[0].get("ok")), "points": out, "q": [round(float(x), 4) for x in q]}


def _find_ws(start: Path) -> Optional[Path]:
    """和 run_grab_flow.sh 同样找法：往上找同时有 src/ 和 install/ 的目录。"""
    d = Path(start).resolve()
    for p in [d, *d.parents]:
        if (p / "src").is_dir() and (p / "install").is_dir():
            return p
    return None


def run_projector(skill_dir: Optional[Path], arm: str, points: Sequence[Sequence[float]], timeout_s: float = 30.0
                  ) -> Dict[str, Any]:
    """在子进程里跑 project()（官方库导入慢、可能缺依赖，不放进主进程）。失败返回 ok=false，不抛异常。"""
    repo = Path(__file__).resolve().parent.parent
    env = dict(os.environ)
    paths = [str(p) for p in (skill_dir, repo) if p]
    env["PYTHONPATH"] = os.pathsep.join(paths + ([env["PYTHONPATH"]] if env.get("PYTHONPATH") else []))
    env.setdefault("LITE_MOTION_PORT", "legacy")      # 和 run_grab_flow.sh 的默认一致
    argv = [sys.executable, "-m", "fastbuild.wristproj", "--arm", arm]
    for xyz in points:
        argv += ["--xyz", *[f"{float(x):.5f}" for x in xyz]]
    ros = Path("/opt/ros/jazzy/setup.bash")
    if os.name == "posix" and ros.is_file():
        # 和 run_grab_flow.sh 一样先 source ROS（pinocchio 等装在 ROS 的 Python 路径里），再 source 工作区。
        ws = _find_ws(skill_dir) if skill_dir else None
        script = f'source "{ros}" >/dev/null 2>&1; '
        if ws is not None:
            script += f'source "{ws / "install" / "setup.bash"}" >/dev/null 2>&1; '
            env.setdefault("LITE_WS", str(ws))
        if skill_dir:
            env.setdefault("LITE_GRASP_PKG", str(skill_dir))
        argv = ["bash", "-c", script + 'exec "$@"', "fastbuild-wristproj", *argv]
    try:
        env["PYTHONIOENCODING"] = "utf-8"          # 子进程写、父进程读都用 UTF-8（Windows 默认 GBK 会解坏中文）
        p = subprocess.run(argv, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=timeout_s)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"ok": False, "reason": f"投影程序没跑完：{exc}"}
    for line in reversed(p.stdout.splitlines()):
        line = line.strip()
        if line.startswith("{"):
            try:
                return json.loads(line)
            except json.JSONDecodeError:
                break
    return {"ok": False, "reason": f"投影程序没有输出（退出码 {p.returncode}）：{p.stderr[-300:]}"}


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(prog="python3 -m fastbuild.wristproj")
    ap.add_argument("--arm", choices=["left", "right"], required=True)
    ap.add_argument("--xyz", nargs=3, type=float, action="append", required=True, help="可以给多次")
    a = ap.parse_args(argv)
    try:
        out = project(a.arm, a.xyz)
    except Exception as exc:  # noqa: BLE001 - 缺库、连不上运动服务等都只报告
        out = {"ok": False, "reason": f"{type(exc).__name__}: {exc}"}
    print(json.dumps(out, ensure_ascii=False))
    return 0 if out.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
