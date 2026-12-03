"""The FDW setup follows infdb-import.fdw.status, the path used by the config template."""

import sys
import unittest
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_import_failure_reporting import FakeInfDB, load_main, run_main  # noqa: E402

TEMPLATE = Path(__file__).resolve().parents[2] / "configs/config-infdb-import.yml.template"


class FdwSwitchTest(unittest.TestCase):
    def setUp(self):
        self.main = load_main()
        self.main.infdb_fdw_setup._get_fdw_schema_mappings.return_value = [("opendata", "opendata_fdw")]

    def run_with(self, config):
        infdb = FakeInfDB(config)
        self.assertEqual(run_main(self.main, infdb), 0)
        return infdb

    def test_active_flag_starts_the_setup(self):
        infdb = self.run_with({("infdb-import", "fdw", "status"): "active"})
        self.main.infdb_fdw_setup.setup_fdw.assert_called_once_with(infdb)

    def test_inactive_flag_skips_the_setup(self):
        self.run_with({("infdb-import", "fdw", "status"): "not-active"})
        self.main.infdb_fdw_setup.setup_fdw.assert_not_called()

    def test_template_configures_fdw_beside_the_sources(self):
        config = yaml.safe_load(TEMPLATE.read_text())["infdb-import"]
        self.assertEqual(config["fdw"]["status"], "not-active")
        self.assertNotIn("fdw", config["sources"])


if __name__ == "__main__":
    unittest.main()
