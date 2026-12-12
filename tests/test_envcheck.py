"""doctor 的运动学检查（harness/envcheck.py）：用假的 pinocchio 测判断逻辑。"""
from __future__ import annotations

import os
import shutil
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from harness import envcheck


class FakeModel:
    def __init__(self, names, frames):
        self.names = ["universe", *names]
        self.njoints = len(self.names)
        self.nq = len(names)
        self._frames = set(frames)

    def existFrame(self, name):
        return name in self._frames


def fake_pin(model=None, error=None):
    def build(path):
        if error:
            raise error
        return model
    return SimpleNamespace(__version__="9.9.9", buildModelFromUrdf=build)


class EnvCheckTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        ws = self.tmp / "lite_ws"
        self.skill = ws / ".dsh" / "skills" / "lite-grasp"
        self.skill.mkdir(parents=True)
        (ws / "install").mkdir()
        self.urdf = ws / envcheck.URDF_REL[1]
        self.urdf.parent.mkdir(parents=True)
        self.urdf.write_text("<robot/>", encoding="utf-8")
        env = {k: v for k, v in os.environ.items() if k not in ("LITE_WS", "LITE_URDF")}
        self.env = mock.patch.dict(os.environ, env, clear=True)
        self.env.start()

    def tearDown(self):
        self.env.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_with(self, pin):
        def imp(name):
            if name == "pinocchio":
                if pin is None:
                    raise ImportError(name)
                return pin
            raise ImportError(name)
        with mock.patch.object(envcheck, "_import", imp):
            return envcheck.check_kinematics(self.skill)

    def test_finds_urdf_in_new_layout(self):
        self.assertEqual(envcheck.find_urdf(self.skill), self.urdf)

    def test_full_model_passes(self):
        out = self.run_with(fake_pin(FakeModel(envcheck.ARM_JOINTS + ["x"], envcheck.TIP_FRAMES)))
        self.assertEqual([c["ok"] for c in out], [True, True])
        self.assertIn("14 个臂关节", out[1]["detail"])

    def test_missing_joint_and_tip_fail(self):
        out = self.run_with(fake_pin(FakeModel(envcheck.ARM_JOINTS[:-1], envcheck.TIP_FRAMES[:1])))
        self.assertFalse(out[1]["ok"])
        self.assertIn("left_wrist_pitch", out[1]["detail"])
        self.assertIn("left_gripper_tip_middle_link", out[1]["detail"])

    def test_unreadable_urdf_fails(self):
        out = self.run_with(fake_pin(error=RuntimeError("坏文件")))
        self.assertFalse(out[1]["ok"])

    def test_missing_pinocchio(self):
        out = self.run_with(None)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["ok"], False if os.name == "posix" else None)


if __name__ == "__main__":
    unittest.main()
