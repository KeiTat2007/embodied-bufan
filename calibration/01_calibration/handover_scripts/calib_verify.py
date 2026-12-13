"""calib_verify：用头相机做独立基准，验证腕相机外参的投影误差（会驱动机械臂回到已采姿态）。"""
import json

from lite_calib_agent import verify, core

r = verify.run({
    "arms": ["left", "right"],
    "source": str(core.OUT / "apply_source.json"),
    "confirm_motion": True,
    "poses": [0, 3, 5, 8, 11],
})
print(json.dumps(r, ensure_ascii=False, indent=1))
