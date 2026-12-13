"""起标定栈：bringup update_rate:=50 + 运控 Kp=60 + 头相机；起完打印两臂关节与限位检查。"""
import json
import xml.etree.ElementTree as ET

from lite_grasp_agent import stack, pipeline as P
from lite_grasp_agent import paths as _paths

_orig_spawn = stack._spawn


def _spawn2(cmd, name, cwd=None):
    cmd = list(cmd)
    if name == "bringup":
        cmd = cmd + ["update_rate:=50"]
    if name == "move_controller":
        cmd = [("params_file:=/tmp/grasp_params_kp60.yaml"
                if str(c).startswith("params_file:=") else c) for c in cmd]
    return _orig_spawn(cmd, name, cwd)


stack._spawn = _spawn2
_orig_cam = stack._camera_ready
stack._camera_ready = lambda timeout=25.0: _orig_cam(timeout=max(timeout, 90.0))

r = stack.up()
print("up:", json.dumps({k: v for k, v in r.items() if k != "spawned"}, ensure_ascii=False))
print("spawned:", json.dumps({k: (v.get("pid") if isinstance(v, dict) else v)
                              for k, v in (r.get("spawned") or {}).items()}, ensure_ascii=False))

P.start()
st = P.state()
print("state=%s safety=%s arb=%s mode=%s" % (st.get("state"), st.get("safety_level"),
                                             st.get("arbitration"), st.get("bridge_mode")))

root = ET.parse(_paths.urdf_path()).getroot()
lim = {}
for j in root.findall("joint"):
    n = j.get("name") or ""
    if j.get("type") == "fixed":
        continue
    e = j.find("limit")
    if e is not None and n.startswith(("left_", "right_")):
        lim[n] = (float(e.get("lower")), float(e.get("upper")))

ORDER = ["shoulder_pitch", "shoulder_roll", "shoulder_yaw", "elbow_pitch",
         "wrist_yaw", "wrist_roll", "wrist_pitch"]
bad = []
for arm in ("left", "right"):
    q = [float(v) for v in st[arm]]
    print("%-5s:" % arm, " ".join("%+.3f" % v for v in q))
    for name, v in zip(ORDER, q):
        lo, hi = lim[f"{arm}_{name}"]
        if not (lo - 1e-3 <= v <= hi + 1e-3):
            bad.append(f"{arm}_{name}={v:+.3f} 越界 [{lo:+.3f},{hi:+.3f}]")
print("越界关节:", bad or "无")
