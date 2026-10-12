"""Small in-memory XLSX fixtures; no network or database server required."""

import importlib
import logging
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import pandas as pd
import yaml
from openpyxl import Workbook

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "src" / "infdb_package"))
# The repository also has a top-level "src" package. Give the loader's
# namespace package a distinct name to exercise its real relative imports.
loader_package = types.ModuleType("regional_loader_src")
loader_package.__path__ = [str(ROOT / "services" / "infdb-import" / "src")]
sys.modules[loader_package.__name__] = loader_package
regional = importlib.import_module("regional_loader_src.census2022_regional")


class RegionalCensusTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(prefix="infdb-159-")
        self.addCleanup(self.directory.cleanup)
        self.workbook_path = Path(self.directory.name) / "regional.xlsx"
        workbook = Workbook()
        workbook.active.title = "Gebäude "
        workbook.active.append(["Human-readable layout: must not be imported"])
        for name in regional.SHEETS.values():
            sheet = workbook.create_sheet(name)
            sheet.append(["Berichtszeitpunkt", "_RS", "Name", "Regionalebene", "GEBAEUDEART_SYS_1", "QMMIETE"])
            sheet.append([20220515, "00", "Deutschland", "Bund", 1000, 7.28])
            sheet.append([20220515, "09", "Bayern", "Land", 500, 8.12])
            sheet.append([20220515, "09185", "Neuburg-Schrobenhausen", "Stadtkreis/kreisfreie Stadt/Landkreis", 40, 8])
            sheet.append([20220515, "091850149149", "Neuburg", "Gemeinde", 12, 8.5])
            sheet.append([20220515, "091855321001", "Testgemeinde", "Gemeinde", "–", "."])
            sheet.append([20220515, "051190000000", "Oberhausen", "Gemeinde", "(3)", "(5,26)"])
            sheet.append([20220515, "091850149", "Verband", "Gemeindeverband", 12, 8.5])
        workbook.save(self.workbook_path)
        workbook.close()

    def modify_workbook(self, change):
        from openpyxl import load_workbook

        workbook = load_workbook(self.workbook_path)
        change(workbook)
        workbook.save(self.workbook_path)
        workbook.close()

    def test_scope_and_region_key_conversion_preserve_source_values(self):
        tables = regional.read_regional_tables(self.workbook_path, ["09", "05119000"])
        self.assertEqual(set(tables), {"gebaeude", "wohnungen"})
        for frame in tables.values():
            self.assertEqual(frame["gemeindeschluessel"].tolist(), ["09185149", "09185001", "05119000"])
            self.assertEqual(frame["_rs"].tolist(), ["091850149149", "091855321001", "051190000000"])
            self.assertEqual(frame["gebaeudeart_sys_1"].tolist(), ["12", "–", "(3)"])
            self.assertEqual(frame["qmmiete"].tolist(), ["8.5", ".", "(5,26)"])
            self.assertEqual(frame["berichtszeitpunkt"].tolist(), ["20220515"] * 3)

    def test_exact_scope_and_like_wildcards(self):
        for scope in ["09185149", "09185_49", ["09185%149"]]:
            with self.subTest(scope=scope):
                frame = regional.read_regional_tables(self.workbook_path, scope)["gebaeude"]
                self.assertEqual(frame["gemeindeschluessel"].tolist(), ["09185149"])

    def test_empty_or_unmatched_scope_fails(self):
        for scope in [None, [], "", "16"]:
            with self.subTest(scope=scope), self.assertRaises(ValueError):
                regional.read_regional_tables(self.workbook_path, scope)

    def test_missing_machine_sheet_fails(self):
        self.modify_workbook(lambda workbook: workbook.remove(workbook["CSV-Wohnungen"]))
        with self.assertRaises(ValueError):
            regional.read_regional_tables(self.workbook_path, "09")

    def test_invalid_region_key_fails(self):
        self.modify_workbook(lambda workbook: setattr(workbook["CSV-Gebäude"]["B5"], "value", "91850149149"))
        with self.assertRaisesRegex(ValueError, "twelve-digit"):
            regional.read_regional_tables(self.workbook_path, "09")

    def test_duplicate_municipality_fails(self):
        self.modify_workbook(
            lambda workbook: workbook["CSV-Gebäude"].append([20220515, "091850149149", "Neuburg", "Gemeinde", 12, 8.5])
        )
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            regional.read_regional_tables(self.workbook_path, "09")

    def configured_infdb(self, status="active"):
        infdb = MagicMock()
        infdb.get_toolname.return_value = "infdb-import"
        infdb.get_worker_logger.return_value = logging.getLogger("test-regional")
        values = {
            "status": status,
            "url": "https://example.org/regional.xlsx",
            "scope": ["09185149"],
            "schema": "opendata",
            "prefix": "zensus",
        }
        infdb.get_config_value.side_effect = lambda keys: values[keys[-1]]
        infdb.get_config_path.return_value = self.directory.name
        return infdb

    def test_inactive_loader_has_no_download_or_database_side_effects(self):
        infdb = self.configured_infdb("not-active")
        with patch.object(regional.utils, "download_files") as download:
            regional.load(infdb)
        download.assert_not_called()
        infdb.get_config_path.assert_not_called()
        infdb.get_db_engine.assert_not_called()

    def test_loader_downloads_and_exports_both_scoped_tables(self):
        infdb = self.configured_infdb()
        with patch.object(regional.utils, "download_files", return_value=[self.workbook_path]) as download:
            with patch.object(pd.DataFrame, "to_sql", autospec=True) as export:
                regional.load(infdb)
        download.assert_called_once_with("https://example.org/regional.xlsx", self.directory.name, infdb)
        self.assertEqual(export.call_count, 2)
        self.assertEqual(
            [call.args[1] for call in export.call_args_list],
            ["zensus_2022_regional_gebaeude", "zensus_2022_regional_wohnungen"],
        )
        for call in export.call_args_list:
            self.assertEqual(call.args[0]["gemeindeschluessel"].tolist(), ["09185149"])
            self.assertEqual(call.kwargs["schema"], "opendata")
            self.assertEqual(call.kwargs["if_exists"], "replace")
            self.assertFalse(call.kwargs["index"])
            self.assertEqual(set(call.kwargs["dtype"]), set(call.args[0].columns))
        infdb.get_db_engine.return_value.begin.assert_called_once()

    def test_invalid_workbook_does_not_start_table_replacement(self):
        infdb = self.configured_infdb()
        self.modify_workbook(lambda workbook: workbook.remove(workbook["CSV-Wohnungen"]))
        with patch.object(regional.utils, "download_files", return_value=[self.workbook_path]):
            with self.assertLogs("test-regional", level="ERROR"), self.assertRaises(ValueError):
                regional.load(infdb)
        infdb.get_db_engine.assert_not_called()

    def test_default_configuration_is_inactive_and_loader_is_registered(self):
        with (ROOT / "configs" / "config-infdb-import.yml.template").open() as stream:
            config = yaml.safe_load(stream)
        self.assertEqual(config["infdb-import"]["sources"][regional.SOURCE]["status"], "not-active")
        # Check registration without importing the unrelated loaders and their dependencies.
        import ast

        main = ast.parse((ROOT / "services" / "infdb-import" / "main.py").read_text())
        self.assertTrue(
            any(
                isinstance(node, ast.ImportFrom)
                and node.module == "src"
                and any(alias.name == "census2022_regional" for alias in node.names)
                for node in ast.walk(main)
            )
        )
        self.assertTrue(
            any(
                isinstance(node, ast.Attribute)
                and node.attr == "load"
                and isinstance(node.value, ast.Name)
                and node.value.id == "census2022_regional"
                for node in ast.walk(main)
            )
        )


if __name__ == "__main__":
    unittest.main()
