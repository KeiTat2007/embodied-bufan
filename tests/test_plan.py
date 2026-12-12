import unittest

from harness import board as B
from harness.layout import parse_layout
from harness.plan import make_plan

from _util import MEASURED, cfg, v3


def frame(edge=0.04, surface=0.53):
    return B.BoardFrame((0.0, -0.35), (1.0, 0.0), (0.0, -1.0), edge, surface)


def plan(blocks, board=None, surface_z=None, **overrides):
    return make_plan(parse_layout(v3(blocks)), cfg(**overrides), board=board, surface_z=surface_z)


def codes(result):
    return [i["code"] for i in result["issues"]]


TOWER = [("red-1", 0, 0, 1, 0, []), ("green-1", 0, 0, 2, 0, ["red-1"]),
         ("black-1", 0, 0, 3, 0, ["green-1"]), ("white-1", 0, 0, 4, 0, ["black-1"])]


class PlanTest(unittest.TestCase):
    def test_unmeasured_is_not_ready(self):
        r = plan([("red-1", 0, 0, 1, 0, [])])
        self.assertTrue(r["ok"])
        self.assertFalse(r["ready_for_robot"])
        self.assertEqual(set(r["blocking_unknowns"]),
                         {"EDGE_UNKNOWN", "FINGERS_UNKNOWN", "BOARD_MISSING", "REACH_UNKNOWN"})
        self.assertIsNone(r["steps"][0]["world"])
        self.assertEqual(r["steps"][0]["reach"], "unknown")

    def test_ready_when_everything_measured(self):
        r = plan([("red-1", 0, 0, 1, 0, []), ("green-1", 0, 0, 2, 0, ["red-1"])], board=frame(), **MEASURED)
        self.assertTrue(r["ok"], r["issues"])
        self.assertTrue(r["ready_for_robot"])
        s = r["steps"][1]
        self.assertAlmostEqual(s["z_base_m"], 0.53 + 0.04)
        self.assertEqual(s["world"], {"x_m": 0.0, "y_m": -0.35, "yaw_deg": 0.0})

    def test_world_coordinates_follow_frame(self):
        f = frame()
        r = plan([("red-1", 1.0, 2.0, 1, 30, [])], board=f, **MEASURED)
        w = r["steps"][0]["world"]
        self.assertAlmostEqual(w["x_m"], 0.04)
        self.assertAlmostEqual(w["y_m"], -0.35 - 0.08)
        self.assertAlmostEqual(w["yaw_deg"], -30.0)    # 手性 -1：布局顺时针 = 世界里顺时针

    def test_too_high(self):
        r = plan(TOWER, surface_z=0.53, **MEASURED)
        reach = [s["reach"] for s in r["steps"]]
        self.assertEqual(reach, ["ok", "ok", "ok", "too_high"])
        self.assertIn("TOO_HIGH", codes(r))
        self.assertFalse(r["ok"])

    def test_block_too_big(self):
        # 72 mm + 6 mm 恰好等于 78 mm，官方规则下还能抓
        self.assertNotIn("BLOCK_TOO_BIG", codes(plan([("red-1", 0, 0, 1, 0, [])], block__edge_mm=72)))
        r = plan([("red-1", 0, 0, 1, 0, [])], block__edge_mm=70, gripper__open_margin_mm=10)
        self.assertIn("BLOCK_TOO_BIG", codes(r))

    def test_edge_mismatch_warns(self):
        r = plan([("red-1", 0, 0, 1, 0, [])], board=frame(edge=0.042), **MEASURED)
        self.assertIn("EDGE_MISMATCH", codes(r))

    def test_needs_and_summary(self):
        r = plan([("red-1", -0.75, 0, 1, 0, []), ("red-2", 0.75, 0, 1, 20, []),
                  ("green-1", 0, 0, 2, 0, ["red-1", "red-2"])])
        self.assertEqual(r["layout"]["needs"]["red"], 2)
        self.assertEqual(r["summary"]["rotate_ids"], ["red-2"])
        self.assertEqual(r["summary"]["bridge_ids"], ["green-1"])
        self.assertEqual(r["summary"]["max_layer"], 2)

    def test_issues_sorted_by_severity(self):
        r = plan(TOWER, surface_z=0.53, **MEASURED)
        order = {"error": 0, "warn": 1, "unknown": 2, "info": 3}
        sev = [order[i["severity"]] for i in r["issues"]]
        self.assertEqual(sev, sorted(sev))

    def test_empty_layout(self):
        r = plan([])
        self.assertTrue(r["ok"])
        self.assertEqual(r["steps"], [])
        self.assertIn("EMPTY_LAYOUT", codes(r))


if __name__ == "__main__":
    unittest.main()
