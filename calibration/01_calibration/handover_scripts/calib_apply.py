"""calib_apply：把解出的外参/内参写回 URDF 与 wrist_camera_handeye.json。

默认 dry-run（只打印"现值 → 新值"）；带 --confirm 才真正落盘（会先自动备份）。
"""
import json
import sys

from lite_calib_agent import apply, core

confirm = "--confirm" in sys.argv
src = str(core.OUT / "apply_source.json")
r = apply.run({
    "arms": ["left", "right"],
    "source": src,
    "confirm_apply": confirm,
})
print(json.dumps(r, ensure_ascii=False, indent=1))
