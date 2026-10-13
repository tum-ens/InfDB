"""Cloud DWD loader contracts, with controlled WebDAV/GDAL/DB boundaries."""

import importlib.util
import logging
import re
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[2]
PACKAGE = types.ModuleType("dwd_test_package")
PACKAGE.__path__ = [str(ROOT / "services/infdb-import/src")]
UTILS = types.ModuleType("dwd_test_package.utils")
PYINFDB = types.ModuleType("pyinfdb")
vars(PYINFDB)["InfDB"] = object
SPEC = importlib.util.spec_from_file_location("dwd_test_package.dwd", PACKAGE.__path__[0] + "/dwd.py")
if SPEC is None or SPEC.loader is None:
    raise ImportError("Repository test module could not be loaded")
dwd = importlib.util.module_from_spec(SPEC)
with patch.dict(sys.modules, {PACKAGE.__name__: PACKAGE, UTILS.__name__: UTILS, "pyinfdb": PYINFDB}):
    SPEC.loader.exec_module(dwd)


class DwdTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="test-dwd-")
        self.addCleanup(self.temporary.cleanup)
        self.infdb = MagicMock()
        self.infdb.get_toolname.return_value = "infdb-import"
        self.infdb.get_worker_logger.return_value = logging.getLogger("test.dwd")
        self.infdb.get_config_path.return_value = self.temporary.name
        config = {
            "url": "https://example.invalid/dwd.gpkg",
            "protocol": "webdav",
            "username": "need-intern",
            "schema": "need_intern",
            "prefix": "dwd",
            "scope": False,
        }
        self.infdb.get_config_value.side_effect = lambda keys: config[keys[-1]]

    def run_loader(self, layers, active=True):
        with (
            patch.object(UTILS, "if_active", return_value=active, create=True),
            patch.object(UTILS, "get_file_from_url", return_value=("dwd.gpkg",), create=True),
            patch.object(UTILS, "download_files", create=True) as download,
            patch.object(UTILS, "get_gpkg_layers", return_value=layers, create=True),
            patch.object(UTILS, "import_layers", create=True) as import_layers,
        ):
            if active:
                with self.assertRaises(SystemExit) as error:
                    dwd.load(self.infdb)
                return error.exception.code, download, import_layers
            self.assertTrue(dwd.load(self.infdb))
            return None, download, import_layers

    def test_weather_sources_are_opt_in_by_default(self):
        template = (ROOT / "configs/config-infdb-import.yml.template").read_text()
        for name, expected in (("dwd", "not-active"), ("dwd-cdc", "not-active")):
            block = re.search(rf"^        {name}:\n(.*?)(?=^        \S)", template, re.M | re.S)
            self.assertIsNotNone(block)
            status = re.search(r"^            status: (\S+)$", block[1], re.M)
            self.assertEqual(status[1], expected)

    def test_active_empty_geopackage_fails(self):
        with self.assertLogs("test.dwd", level="ERROR"):
            code, download, import_layers = self.run_loader([])
        self.assertEqual(code, 1)
        download.assert_called_once()
        import_layers.assert_not_called()

    def test_active_geopackage_imports_discovered_layers(self):
        code, download, import_layers = self.run_loader(["temperature", "radiation"])
        self.assertEqual(code, 0)
        download.assert_called_once()
        self.infdb.get_env_variable.assert_called_once_with("WEBDAV_NEED_INTERNAL_ACCESS_TOKEN")
        import_layers.assert_called_once_with(
            str(Path(self.temporary.name) / "dwd.gpkg"),
            ["temperature", "radiation"],
            "need_intern",
            self.infdb,
            prefix="dwd",
            scope=False,
        )

    def test_inactive_cloud_source_has_no_io(self):
        _, download, import_layers = self.run_loader([], active=False)
        download.assert_not_called()
        import_layers.assert_not_called()
        self.infdb.get_config_path.assert_not_called()
        self.infdb.connect.assert_not_called()


if __name__ == "__main__":
    unittest.main()
