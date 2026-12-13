"""mjlite 自检：seed 位姿下 tip site 的位置/轴向，IK 往返精度。"""
import numpy as np
import mujoco
import mjlite

m = mjlite.build([])
r = mjlite.Robot(m)
r.calibrate_axes()
d = r.d

for side in (1, -1):
    print(f"\n=== side {side} ===")
    for k, q in enumerate(mjlite.SEEDS[side]):
        d.qpos[:] = m.qpos0
        d.qpos[r.arm[side]["qadr"]] = q
        mujoco.mj_forward(m, d)
        p, R = r.tip_pose(d, side)
        print(f" seed{k}: tip={p.round(4)}  site_x={R[:,0].round(3)} site_y={R[:,1].round(3)} site_z={R[:,2].round(3)}")
        # 往返：用 FK 位姿当目标
        app, opn = R @ r.A, R @ r.O
        q2, ep, ea = r.ik(side, p, approach=app, open_axis=opn, q0=q)
        print(f"        roundtrip ep={ep*1000:.3f}mm ea={np.degrees(ea):.3f}deg dq={np.linalg.norm(q2-q):.4f}")

# 零位 T 字
d.qpos[:] = m.qpos0
mujoco.mj_forward(m, d)
for side in (1, -1):
    p, R = r.tip_pose(d, side)
    print(f"zero side {side}: tip={p.round(4)}")

# 关节限位
for side in (1, -1):
    a = r.arm[side]
    print(side, "lo", a["lo"].round(3), "hi", a["hi"].round(3))
