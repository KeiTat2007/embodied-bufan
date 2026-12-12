import tempfile
import unittest
from pathlib import Path

from harness.config import DEFAULT_TUNING, SPEC, ConfigError, load_config, parse_config


class ConfigTest(unittest.TestCase):
    def setUp(self):
        import yaml
        self.yaml = yaml
        self.data = yaml.safe_load(DEFAULT_TUNING.read_text(encoding="utf-8"))

    def problems(self, data):
        with self.assertRaises(ConfigError) as ctx:
            parse_config(data)
        return " ".join(ctx.exception.problems)

    def test_default_file_is_valid(self):
        cfg = load_config()
        self.assertIsNone(cfg["block.edge_mm"])
        self.assertEqual(cfg["reach.max_tip_z_m"], 0.66)
        self.assertEqual(set(cfg.as_dict()), {p.key for p in SPEC})

    def test_unknown_key(self):
        self.data["block"]["edge_mmm"] = 40
        self.assertIn("block.edge_mmm", self.problems(self.data))

    def test_missing_key(self):
        del self.data["reach"]["max_tip_z_m"]
        self.assertIn("缺少参数 reach.max_tip_z_m", self.problems(self.data))

    def test_out_of_range(self):
        self.data["block"]["edge_mm"] = 80
        self.assertIn("block.edge_mm", self.problems(self.data))

    def test_null_not_allowed(self):
        self.data["placement"]["error_mm"] = None
        self.assertIn("placement.error_mm", self.problems(self.data))

    def test_bool_and_string_rejected(self):
        self.data["layout"]["overlap_tol"] = True
        self.data["layout"]["yaw_ignore_deg"] = "10"
        msg = self.problems(self.data)
        self.assertIn("layout.overlap_tol", msg)
        self.assertIn("layout.yaw_ignore_deg", msg)

    def test_reports_all_problems(self):
        self.data["block"]["edge_mm"] = 1
        self.data["placement"]["error_mm"] = -1
        with self.assertRaises(ConfigError) as ctx:
            parse_config(self.data)
        self.assertEqual(len(ctx.exception.problems), 2)

    def test_overrides_checked(self):
        cfg = load_config()
        self.assertEqual(cfg.with_overrides({"block.edge_mm": 40})["block.edge_mm"], 40)
        with self.assertRaises(ConfigError):
            cfg.with_overrides({"block.edge_mm": 100})
        with self.assertRaises(ConfigError):
            cfg.with_overrides({"nope": 1})

    def test_bad_yaml_and_missing_file(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "t.yaml"
            p.write_text("block: [unclosed", encoding="utf-8")
            with self.assertRaises(ConfigError):
                load_config(p)
            with self.assertRaises(ConfigError):
                load_config(Path(d) / "missing.yaml")


if __name__ == "__main__":
    unittest.main()
