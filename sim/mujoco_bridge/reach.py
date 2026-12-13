"""可达性地图：左右臂顶抓（开口轴水平，世界 x / 世界 y），检查抓取/预抓/抬起三个高度。

用法：python reach.py
输出字符表，每格是可达的最小 tilt（度），不可达写 x。
可达判据：位置误差 < 3 mm，方向误差 < 3°，且每个关节离限位 > 0.02 rad。
预抓高度 +9.5 cm、抬起 +6 cm，与 bridge.py 的 PRE_PICK_Z 和抬升量一致。
"""
import math
import numpy as np
import mjlite

X0, X1, DX = -0.25, 0.25, 0.04
Y0, Y1, DY = -0.25, -0.65, -0.04
Z_GRASP = mjlite.TABLE_Z + 0.020


def check(robot, side, pos, oa, q_hint=None):
    q, ep, ea, tilt, sg = mjlite.solve(robot, side, pos, oa, q_hint=q_hint)
    a = robot.arm[side]
    margin = float(np.min(np.minimum(q - a["lo"], a["hi"] - q)))
    ok = ep < 0.003 and ea < math.radians(3) and margin > 0.02
    return ok, ep, ea, tilt, sg, q, margin


def main():
    m = mjlite.build([])
    r = mjlite.Robot(m)
    r.calibrate_axes()
    xs = np.arange(X0, X1 + 1e-9, DX)
    ys = np.arange(Y0, Y1 - 1e-9, -abs(DY))
    for side, name in ((1, "LEFT(+x)"), (-1, "RIGHT(-x)")):
        for oa, oa_name in (((1, 0), "open=x"), ((0, 1), "open=y")):
            print(f"\n===== {name}  {oa_name}  z={Z_GRASP:.3f} =====")
            print("      " + "".join(f"{x:>7.2f}" for x in xs))
            for y in ys:
                row = []
                for x in xs:
                    p = (float(x), float(y), Z_GRASP)
                    ok, ep, ea, tilt, sg, q, mg = check(r, side, p, oa)
                    if ok:
                        ok2, _, _, _, _, q2, _ = check(r, side, (p[0], p[1], p[2] + 0.10), oa, q)
                        ok3, _, _, _, _, _, _ = check(r, side, (p[0], p[1], p[2] + 0.15), oa, q2)
                        row.append(f"{tilt:>3d}/{sg:+d}" if ok2 and ok3 else f"~{tilt:2d}" if ok2 else f"{tilt:3d}x")
                    else:
                        row.append("   x")
                print(f"{y:>6.2f}" + "".join(f"{c:>7}" for c in row))
            print("  标记:  'tilt/sign'=抓取+预抓+抬起全可达;  '~tilt'=仅抓取可达;  'tiltx'=预抓不可达;  x=不可达")


if __name__ == "__main__":
    main()
