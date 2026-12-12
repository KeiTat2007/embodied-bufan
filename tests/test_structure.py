import unittest

from _util import MEASURED, codes, structure


def all_codes(st, keep_order=False):
    res = st.decide_order(keep_order)
    return codes(st.static_issues()) + codes(res.issues), res


class StaticChecksTest(unittest.TestCase):
    def test_out_of_board(self):
        self.assertIn("OUT_OF_BOARD", codes(structure([("red-1", 3.8, 0, 1, 0, [])]).static_issues()))
        # 8×8 底板：中心在 3.5 不出界，但转 45° 后角伸出去
        self.assertNotIn("OUT_OF_BOARD", codes(structure([("red-1", 3.5, 0, 1, 0, [])]).static_issues()))
        self.assertIn("OUT_OF_BOARD", codes(structure([("red-1", 3.5, 0, 1, 45, [])]).static_issues()))

    def test_overlap_same_layer(self):
        st = structure([("red-1", 0, 0, 1, 0, []), ("green-1", 0.5, 0, 1, 0, [])])
        self.assertIn("OVERLAP", codes(st.static_issues()))

    def test_touching_is_not_overlap_but_tight(self):
        st = structure([("red-1", 0, 0, 1, 0, []), ("green-1", 1.0, 0, 1, 0, [])], **MEASURED)
        c = codes(st.static_issues())
        self.assertNotIn("OVERLAP", c)
        self.assertIn("TIGHT_GAP", c)

    def test_gap_unknown_without_edge(self):
        st = structure([("red-1", 0, 0, 1, 0, []), ("green-1", 2.0, 0, 1, 0, [])])
        self.assertIn("GAP_UNKNOWN", codes(st.static_issues()))

    def test_floating(self):
        st = structure([("red-1", 0, 0, 1, 0, []), ("green-1", 2.0, 2.0, 2, 0, ["red-1"])])
        c = codes(st.static_issues())
        self.assertIn("FLOATING", c)
        self.assertIn("SUPPORT_NO_CONTACT", c)
        self.assertNotIn("UNSTABLE", c)   # 悬空已经报过，不重复报

    def test_undeclared_contact(self):
        st = structure([("red-1", 0, 0, 1, 0, []), ("black-1", 1.0, 0, 1, 0, []),
                        ("green-1", 0.5, 0, 2, 0, ["red-1"])])
        self.assertIn("UNDECLARED_CONTACT", codes(st.static_issues()))

    def test_support_layer(self):
        st = structure([("red-1", 0, 0, 1, 0, []), ("green-1", 0, 0, 2, 0, ["red-1"]),
                        ("black-1", 0, 0, 3, 0, ["green-1", "red-1"])])
        self.assertIn("SUPPORT_LAYER", codes(st.static_issues()))

    def test_bridge_is_stable(self):
        st = structure([("green-1", 0, 0, 1, 0, []), ("black-1", 1.5, 0, 1, 0, []),
                        ("red-1", 0.75, 0, 2, 0, ["green-1", "black-1"])])
        c = codes(st.static_issues())
        self.assertNotIn("UNSTABLE", c)
        self.assertIn("BRIDGE_APPROX", c)
        self.assertEqual(st.kinds(st.by_id["red-1"]), ["bridge"])

    def test_overhang_unstable(self):
        st = structure([("red-1", 0, 0, 1, 0, []), ("green-1", 0.45, 0, 2, 0, ["red-1"])])
        self.assertIn("UNSTABLE", codes(st.static_issues()))

    def test_tower_unstable_only_cumulatively(self):
        # 每块单独看都刚好够稳，但 green+black 的合重心已经出了 red 的顶面
        st = structure([("red-1", 0, 0, 1, 0, []), ("green-1", 0.4, 0, 2, 0, ["red-1"]),
                        ("black-1", 0.8, 0, 3, 0, ["green-1"])])
        issues = [i for i in st.static_issues() if i.code == "UNSTABLE"]
        self.assertEqual([i.ids for i in issues], [("green-1",)])
        self.assertEqual(issues[0].detail["load"], ["green-1", "black-1"])

    def test_same_color_contact(self):
        side = structure([("red-1", 0, 0, 1, 0, []), ("red-2", 1.0, 0, 1, 0, [])])
        self.assertIn("SAME_COLOR_CONTACT", codes(side.static_issues()))
        stacked = structure([("red-1", 0, 0, 1, 0, []), ("red-2", 0, 0, 2, 0, ["red-1"])])
        self.assertIn("SAME_COLOR_CONTACT", codes(stacked.static_issues()))
        apart = structure([("red-1", 0, 0, 1, 0, []), ("red-2", 1.5, 0, 1, 0, [])])
        self.assertNotIn("SAME_COLOR_CONTACT", codes(apart.static_issues()))

    def test_kinds(self):
        st = structure([("red-1", 0, 0, 1, 0, []), ("green-1", 0.2, 0, 2, 30, ["red-1"])])
        self.assertEqual(st.kinds(st.by_id["green-1"]), ["stack", "offset", "rotated"])
        st = structure([("red-1", 0, 0, 1, 95, [])])
        self.assertEqual(st.kinds(st.by_id["red-1"]), ["ground"])   # 95° 等价于 5°，不用转

    def test_empty(self):
        self.assertEqual(codes(structure([]).static_issues()), ["EMPTY_LAYOUT"])


class OrderTest(unittest.TestCase):
    def test_support_later_is_reordered(self):
        blocks = [("green-1", 0, 0, 2, 0, ["red-1"]), ("red-1", 0, 0, 1, 0, [])]
        st = structure(blocks)
        c, res = all_codes(st)
        self.assertEqual(res.source, "reordered")
        self.assertEqual(res.order, ["red-1", "green-1"])
        self.assertIn("REORDERED", c)
        self.assertNotIn("SUPPORT_LATER", c)
        c, res = all_codes(structure(blocks), keep_order=True)
        self.assertIn("SUPPORT_LATER", c)
        self.assertEqual(res.source, "layout")

    def test_blocked_above(self):
        # black-1（第 3 层）伸出去，压在后放的 white-1（第 1 层）上方
        blocks = [("red-1", 0, 0, 1, 0, []), ("green-1", 0, 0, 2, 0, ["red-1"]),
                  ("black-1", 0.35, 0, 3, 0, ["green-1"]), ("white-1", 1.0, 0, 1, 0, [])]
        c, _ = all_codes(structure(blocks), keep_order=True)
        self.assertIn("BLOCKED_ABOVE", c)
        c, res = all_codes(structure(blocks))
        self.assertEqual(res.source, "reordered")
        self.assertLess(res.order.index("white-1"), res.order.index("black-1"))
        self.assertNotIn("BLOCKED_ABOVE", c)

    def test_fingers_blocked_then_reordered(self):
        ring = [("red-1", 1.0, 0, 1, 0, []), ("red-2", -1.0, 0, 1, 0, []),
                ("green-1", 0, 1.0, 1, 0, []), ("green-2", 0, -1.0, 1, 0, [])]
        blocks = ring + [("black-1", 0, 0, 1, 0, [])]
        c, _ = all_codes(structure(blocks, **MEASURED), keep_order=True)
        self.assertIn("FINGERS_BLOCKED", c)
        c, res = all_codes(structure(blocks, **MEASURED))
        self.assertNotIn("FINGERS_BLOCKED", c)
        self.assertEqual(res.source, "reordered")
        self.assertLess(res.order.index("black-1"), 4)   # 中间那块必须在四周围满之前放

    def test_fingers_unknown_without_measurements(self):
        st = structure([("red-1", 0, 0, 1, 0, [])])
        self.assertEqual([f.status for f in st.fingers(st.by_id["red-1"], [])], ["unknown", "unknown"])

    def test_unstable_during_build_without_fix(self):
        # green-1 单独放上去会倒，要等上面的 black-1 压住才稳；但 black-1 又只能后放
        blocks = [("red-1", 0, 0, 1, 0, []), ("green-1", 0.45, 0, 2, 0, ["red-1"]),
                  ("black-1", 0.05, 0, 3, 0, ["green-1"])]
        st = structure(blocks)
        self.assertNotIn("UNSTABLE", codes(st.static_issues()))   # 成品是稳的
        c, _ = all_codes(st)
        self.assertIn("UNSTABLE_DURING_BUILD", c)
        self.assertIn("NO_FEASIBLE_ORDER", c)

    def test_valid_order_kept(self):
        c, res = all_codes(structure([("red-1", 0, 0, 1, 0, []), ("green-1", 0, 0, 2, 0, ["red-1"])]))
        self.assertEqual(res.source, "layout")
        self.assertNotIn("REORDERED", c)


if __name__ == "__main__":
    unittest.main()
