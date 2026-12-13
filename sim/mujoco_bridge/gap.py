"""实测：夹爪关节 q ↔ 两指指面间隙；顺带渲染一张 head_cam 图确认朝向。"""
import math
import numpy as np
import mujoco
import mjlite

m = mjlite.build([])
r = mjlite.Robot(m)
d = r.d


def finger_geoms(side):
    out = []
    for bname in ("fl", "fr"):
        bid = r.arm[side][bname]
        out.append([g for g in range(m.ngeom) if m.geom_bodyid[g] == bid
                    and m.geom_type[g] == mujoco.mjtGeom.mjGEOM_MESH and m.geom_contype[g]])
    return out


for side in (1, -1):
    gl, gr = finger_geoms(side)
    print(f"side {side}: geoms {gl} {gr}")
    print("q(mm)  gap(mm)")
    for qmm in range(0, 48, 4):
        q = qmm / 1000.0
        d.qpos[:] = m.qpos0
        d.qpos[r.arm[side]["grip_q"]] = q
        pid = mujoco.mj_name2id(m, mujoco.mjtObj.mjOBJ_JOINT,
                                ("left_" if side > 0 else "right_") + "gripper_passive_joint")
        d.qpos[m.jnt_qposadr[pid]] = q
        mujoco.mj_forward(m, d)
        dist = min(mujoco.mj_geomDistance(m, d, gl[0], g, 0.2, None) for g in gr)
        print(f"{qmm:5d}   {dist*1000:6.1f}")

# head cam
d.qpos[:] = m.qpos0
mujoco.mj_forward(m, d)
ren = mujoco.Renderer(m, 480, 640)
cam = mujoco.MjvCamera()
cam.type = mujoco.mjtCamera.mjCAMERA_FIXED
cam.fixedcamid = mujoco.mj_name2id(m, mujoco.mjtObj.mjOBJ_CAMERA, "head_cam")
ren.update_scene(d, camera=cam)
img = ren.render()
from PIL import Image
Image.fromarray(img).save("headcam_check.png")
print("headcam_check.png saved, mean pixel", img.mean())
