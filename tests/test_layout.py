import copy
import json
import os
import tempfile
import unittest
from pathlib import Path

from harness.layout import LayoutFormatError, LayoutReadError, load_layout, parse_layout

from _util import codes, v3

REPO = Path(__file__).resolve().parent.parent
EX_V3 = REPO / "block-lab" / "block-layout.v3.example.json"
EX_V2 = REPO / "block-lab" / "block-layout.example.json"


def format_codes(data):
    """解析 data，返回格式错误的代码列表；没报错就让测试失败。"""
    try:
        parse_layout(data)
    except LayoutFormatError as exc:
        return codes(exc.issues)
    raise AssertionError("应该报格式错误，但没有")


class LayoutParseTest(unittest.TestCase):
    def test_v3_example(self):
        lay = load_layout(EX_V3)
        self.assertEqual(lay.format, "block-lab/3")
        self.assertEqual(len(lay.blocks), 7)
        self.assertEqual(lay.needs(), {"white": 1, "yellow": 2, "red": 2, "green": 1, "black": 1})
        red1 = lay.by_id()["red-1"]
        self.assertEqual(red1.supports, ("green-1", "black-1"))
        self.assertEqual(red1.z, 1.5)

    def test_v2_example_converted(self):
        lay = load_layout(EX_V2)
        self.assertEqual(lay.format, "block-lab/2")
        self.assertEqual([b.id for b in lay.blocks], ["white-1", "green-1", "black-1", "yellow-1", "red-1"])
        self.assertEqual(lay.by_id()["red-1"].supports, ("green-1", "black-1"))
        self.assertEqual(set(lay.needs().values()), {1})

    def test_board_size_per_format(self):
        d = v3([("red-1", 3.5, -3.5, 1, 0, [])], wide=True)   # 8×8 底板的角落
        lay = parse_layout(d)
        self.assertEqual((lay.format, lay.blocks[0].x), ("block-lab/3-8x8", 3.5))
        d["board"] = [5, 5]
        self.assertIn("FORMAT", format_codes(d))                # 3-8x8 必须写 [8, 8]
        self.assertIn("FORMAT_STEP", format_codes(v3([("red-1", 3.5, 0, 1, 0, [])])))   # 5×5 的 block-lab/3：中心出界
        d3 = v3([("red-1", 1, 0, 1, 0, [])])
        d3["board"] = [8, 8]
        self.assertIn("FORMAT", format_codes(d3))               # block-lab/3 仍是 [5, 5]
        d2 = json.loads(EX_V2.read_text(encoding="utf-8"))
        d2["board"] = [8, 8]
        self.assertIn("FORMAT", format_codes(d2))               # block-lab/2 仍是 [5, 5]

    def test_empty_v3_is_valid(self):
        lay = parse_layout(v3([]))
        self.assertEqual(lay.blocks, ())
        self.assertEqual(sum(lay.needs().values()), 0)

    def test_three_of_a_color(self):
        data = v3([("red-1", -1, 0, 1, 0, []), ("red-2", 0, 0, 1, 0, []), ("red-2", 1.5, 0, 1, 0, [])])
        self.assertIn("COLOR_COUNT", format_codes(data))

    def test_id_numbering_follows_step_order(self):
        data = v3([("red-2", -1, 0, 1, 0, []), ("red-1", 1, 0, 1, 0, [])])
        self.assertIn("FORMAT_ID", format_codes(data))

    def test_id_color_mismatch(self):
        data = v3([("red-1", 0, 0, 1, 0, [])])
        data["steps"][0]["color"] = "green"
        self.assertIn("FORMAT_ID", format_codes(data))

    def test_z_must_match_layer(self):
        data = v3([("red-1", 0, 0, 1, 0, [])])
        data["steps"][0]["center"][2] = 1.5
        self.assertIn("FORMAT_STEP", format_codes(data))

    def test_unknown_support_id(self):
        data = v3([("red-1", 0, 0, 1, 0, []), ("green-1", 0, 0, 2, 0, ["black-1"])])
        self.assertIn("FORMAT_REF", format_codes(data))

    def test_step_numbering(self):
        data = v3([("red-1", 0, 0, 1, 0, [])])
        data["steps"][0]["step"] = 2
        self.assertIn("FORMAT_STEP", format_codes(data))

    def test_layer_rules_for_supports(self):
        data = v3([("red-1", 0, 0, 1, 0, []), ("green-1", 1.5, 0, 1, 0, ["red-1"])])
        self.assertIn("FORMAT_STEP", format_codes(data))
        data = v3([("red-1", 0, 0, 2, 0, [])])
        self.assertIn("FORMAT_STEP", format_codes(data))

    def test_header_and_extra_keys(self):
        data = v3([])
        data["axes"] = ["x", "y", "z"]
        data["foo"] = 1
        self.assertEqual(format_codes(data).count("FORMAT"), 2)

    def test_collects_all_problems_at_once(self):
        data = v3([("red-1", 0, 0, 1, 0, []), ("green-1", 1.5, 0, 1, 0, [])])
        data["steps"][0]["yawDeg"] = 0.5
        data["steps"][1]["color"] = "pink"
        self.assertGreaterEqual(len(format_codes(data)), 2)

    def test_bool_is_not_a_number(self):
        data = v3([("red-1", 0, 0, 1, 0, [])])
        data["steps"][0]["layer"] = True
        self.assertIn("FORMAT_STEP", format_codes(data))

    def test_unknown_format(self):
        self.assertIn("FORMAT", format_codes({"format": "block-lab/9"}))

    def test_v2_requires_five_unique(self):
        data = json.loads(EX_V2.read_text(encoding="utf-8"))
        data["steps"] = data["steps"][:4]
        self.assertIn("FORMAT", format_codes(data))

    def test_bom_and_bad_json(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "bom.json"
            p.write_bytes(b"\xef\xbb\xbf" + json.dumps(v3([("red-1", 0, 0, 1, 0, [])])).encode())
            self.assertEqual(len(load_layout(p).blocks), 1)
            bad = Path(d) / "bad.json"
            bad.write_text("{not json", encoding="utf-8")
            with self.assertRaises(LayoutReadError):
                load_layout(bad)
            with self.assertRaises(LayoutReadError):
                load_layout(Path(d) / "missing.json")


if __name__ == "__main__":
    unittest.main()
