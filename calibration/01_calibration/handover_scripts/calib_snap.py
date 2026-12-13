"""只读：抓当前两台腕相机 + 头相机的画面，存图并数 marker（不动机械臂）。"""
import time

import cv2
import numpy as np
import rclpy
from rclpy.node import Node
from rclpy.qos import qos_profile_sensor_data
from sensor_msgs.msg import CameraInfo, Image
from cv_bridge import CvBridge

from lite_calib_agent import core

OUT = core.OUT / "world" / "snap"
OUT.mkdir(parents=True, exist_ok=True)
brd = core.board()


class Head(Node):
    def __init__(self):
        super().__init__("calib_snap_head")
        self.bridge = CvBridge()
        self.color = self.info = None
        self.create_subscription(Image, "/camera/camera/color/image_raw", self._c,
                                 qos_profile_sensor_data)
        self.create_subscription(CameraInfo, "/camera/camera/color/camera_info", self._i,
                                 qos_profile_sensor_data)

    def _c(self, m):
        self.color = self.bridge.imgmsg_to_cv2(m, "bgr8")

    def _i(self, m):
        self.info = m


def n_markers(im):
    cc, ii = core.calib().detect(im, brd)
    return len(ii)


for arm in ("left", "right"):
    dev = core.dev_for(arm)
    im = core.grab(dev, n=12)
    if im is None:
        print(f"{arm}: 取图失败 {dev}")
        continue
    cv2.imwrite(str(OUT / f"{arm}.jpg"), im)
    print(f"{arm}: {dev}  markers={n_markers(im)}  → {OUT / f'{arm}.jpg'}")

rclpy.init()
n = Head()
t0 = time.monotonic()
while time.monotonic() - t0 < 20.0:
    rclpy.spin_once(n, timeout_sec=0.2)
    if n.color is not None and n.info is not None:
        break
if n.color is None:
    print("head: 取图失败")
else:
    n.color = None
    for _ in range(40):
        rclpy.spin_once(n, timeout_sec=0.1)
        if n.color is not None:
            break
    if n.color is not None:
        cv2.imwrite(str(OUT / "head.jpg"), n.color)
        print(f"head: markers={n_markers(n.color)}  → {OUT / 'head.jpg'}")
n.destroy_node()
rclpy.try_shutdown()
