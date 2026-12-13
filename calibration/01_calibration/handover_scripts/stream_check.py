"""三路取流只读检查：左腕 / 右腕 / 头相机各抓一帧，数 marker、算清晰度。不动机械臂。"""
import os
import time

import cv2
import rclpy
from rclpy.node import Node
from rclpy.qos import qos_profile_sensor_data
from sensor_msgs.msg import CameraInfo, Image
from cv_bridge import CvBridge

from lite_calib_agent import core

OUT = "/tmp/stream_check"
os.makedirs(OUT, exist_ok=True)
brd = core.board()


def lap(im):
    return float(cv2.Laplacian(cv2.cvtColor(im, cv2.COLOR_BGR2GRAY), cv2.CV_64F).var())


class Head(Node):
    def __init__(self):
        super().__init__("stream_check_head")
        self.bridge = CvBridge()
        self.color = self.info = None
        self.create_subscription(Image, "/camera/camera/color/image_raw", self._c, qos_profile_sensor_data)
        self.create_subscription(CameraInfo, "/camera/camera/color/camera_info", self._i,
                                 qos_profile_sensor_data)

    def _c(self, m):
        self.color = self.bridge.imgmsg_to_cv2(m, "bgr8")

    def _i(self, m):
        self.info = m


print("=== 腕相机（V4L2 直取）===")
for arm in ("left", "right"):
    dev = core.dev_for(arm)
    im = core.grab(dev, n=12)
    if im is None:
        print(f"  {arm}: 取图失败 {dev}")
        continue
    cv2.imwrite(f"{OUT}/{arm}.jpg", im)
    n = len(core.calib().detect(im, brd)[1])
    print(f"  {arm}: {dev}  {im.shape[1]}x{im.shape[0]}  markers={n}  清晰度={lap(im):.0f}")

print("=== 头相机（ROS）===")
rclpy.init()
node = Head()
t0 = time.monotonic()
while time.monotonic() - t0 < 20.0:
    rclpy.spin_once(node, timeout_sec=0.2)
    if node.color is not None and node.info is not None:
        break
if node.color is None:
    print("  head: 没收到 color 帧")
else:
    node.color = None
    for _ in range(40):
        rclpy.spin_once(node, timeout_sec=0.1)
        if node.color is not None:
            break
    im = node.color.copy()
    cv2.imwrite(f"{OUT}/head.jpg", im)
    n = len(core.calib().detect(im, brd)[1])
    print(f"  head: {im.shape[1]}x{im.shape[0]}  markers={n}  清晰度={lap(im):.0f}")
node.destroy_node()
rclpy.try_shutdown()
print("图存:", OUT)
