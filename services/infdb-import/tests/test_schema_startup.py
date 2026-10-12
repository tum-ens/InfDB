"""Exercise importer startup with BKG disabled (#174), without external services."""

import importlib.util
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch


class ImportSchemaTest(unittest.TestCase):
    def setUp(self):
        self.schema_exists = False
        self.building_schema = "opendata"
        self.active_sources = {"lod2"}
        self.citydb_tables = (False, False, False, False, False)
        self.citydb_buildings = False
        self.queries = []
        self.created_schemas = set()
        self.handler = MagicMock()
        self.handler.get_toolname.return_value = "infdb-import"
        self.handler.get_config_value.side_effect = self.config_value
        self.db = self.handler.connect.return_value.__enter__.return_value
        self.db.execute_query.side_effect = self.execute_query
        package = types.ModuleType("src")
        modules = {"src": package, "pyinfdb": types.ModuleType("pyinfdb")}
        modules["pyinfdb"].InfDB = MagicMock(return_value=self.handler)
        for name in (
            "basemap", "bkg", "census2022", "dwd", "gebaeude_neuburg",
            "infdb_fdw_setup", "kwp_nrw", "kwp_nrw_oberhausen", "lod2", "need",
            "nrw_opencloud", "opendata_bavaria", "openmeteo", "osm", "plz",
            "tabula", "utils", "waermeatlas_hessen_bensheim",
        ):
            module = types.ModuleType("src." + name)
            module.load = MagicMock()
            setattr(package, name, module)
            modules[module.__name__] = module
        self.utils = package.utils
        self.utils.if_active = MagicMock(side_effect=lambda name, *args: name == "lod2")
        self.utils.if_multiprocesing = MagicMock(return_value=True)
        self.utils.create_building_tables = MagicMock(side_effect=self.require_schema)
        self.bkg = package.bkg
        # A disabled BKG loader returns without creating any schema.
        self.lod2 = package.lod2
        self.lod2.load.side_effect = self.require_schema
        path = Path(__file__).resolve().parents[1] / "main.py"
        spec = importlib.util.spec_from_file_location("importer_under_test", path)
        self.main = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, modules):
            spec.loader.exec_module(self.main)

    def config_value(self, path):
        if path[-3:] == ["sources", "lod2", "schema"]:
            return self.building_schema
        if len(path) == 4 and path[1] == "sources" and path[-1] == "status":
            return "active" if path[2] in self.active_sources else "inactive"
        return "inactive"

    def execute_query(self, query):
        self.queries.append(query)
        if "to_regclass" in query:
            return [self.citydb_tables]
        if "SELECT EXISTS" in query:
            return [(self.citydb_buildings,)]
        if "DROP SCHEMA IF EXISTS opendata" in query:
            self.schema_exists = False
        elif "CREATE SCHEMA IF NOT EXISTS opendata" in query:
            self.schema_exists = True
            self.created_schemas.add("opendata")
        elif query.startswith('CREATE SCHEMA IF NOT EXISTS "'):
            self.created_schemas.add(query.split('"', 2)[1])
        return []

    def require_schema(self, *args, **kwargs):
        if not self.schema_exists:
            raise RuntimeError("schema opendata does not exist")
        if self.building_schema.lower() not in self.created_schemas:
            raise RuntimeError(f"schema {self.building_schema} does not exist")

    def make_process(self, target, args, name):
        process = MagicMock(name=name)
        process.name = name
        process.exitcode = 0
        process.start.side_effect = lambda: target(*args)
        return process

    def test_lod2_only_creates_schema_before_load_and_building_tables(self):
        with patch.object(self.main.mp, "Process", side_effect=self.make_process):
            self.main.main()
        self.lod2.load.assert_called_once_with(self.handler)
        self.utils.create_building_tables.assert_called_once_with(infdb=self.handler)
        self.assertTrue(self.schema_exists)

    def test_configured_building_schema_is_created_before_postprocessing(self):
        self.building_schema = "Regional_Buildings"
        with patch.object(self.main.mp, "Process", side_effect=self.make_process):
            self.main.main()
        self.assertIn("regional_buildings", self.created_schemas)
        self.utils.create_building_tables.assert_called_once_with(infdb=self.handler)

    def test_empty_building_schema_prevents_loader_start(self):
        for invalid in (None, "", "regional-buildings", "other.schema", "test;DROP SCHEMA opendata"):
            with self.subTest(schema=invalid):
                self.building_schema = invalid
                with patch.object(self.main.mp, "Process") as process:
                    with self.assertRaisesRegex(ValueError, "SQL schema identifier"):
                        self.main.main()
                process.assert_not_called()

    def test_schema_creation_failure_prevents_loader_start(self):
        def fail_create(query):
            if "CREATE SCHEMA" in query:
                raise RuntimeError("permission denied")
            self.execute_query(query)
        self.db.execute_query.side_effect = fail_create
        with patch.object(self.main.mp, "Process") as process:
            with self.assertRaisesRegex(RuntimeError, "permission denied"):
                self.main.main()
        process.assert_not_called()
        self.lod2.load.assert_not_called()

    def test_tabula_only_without_lod2_schema_runs_without_building_postprocessing(self):
        self.active_sources = {"tabula"}
        self.building_schema = None
        with patch.object(self.main.mp, "Process", side_effect=self.make_process):
            self.main.main()
        self.main.tabula.load.assert_called_once_with(self.handler)
        self.utils.create_building_tables.assert_not_called()
        self.assertFalse(any("to_regclass" in query for query in self.queries))

    def test_inactive_lod2_with_absent_or_empty_citydb_skips_postprocessing(self):
        self.active_sources = {"tabula"}
        for tables in ((False, False, False, False, False), (True, True, True, True, True),
                       (True, True, True, True, False)):
            with self.subTest(tables=tables):
                self.citydb_tables = tables
                with patch.object(self.main.mp, "Process", side_effect=self.make_process):
                    self.main.main()
                self.utils.create_building_tables.assert_not_called()

    def test_inactive_lod2_preserves_existing_citydb_postprocessing(self):
        self.active_sources = {"tabula"}
        self.building_schema = "Regional_Buildings"
        self.citydb_tables = (True, True, True, True, True)
        self.citydb_buildings = True
        with patch.object(self.main.mp, "Process", side_effect=self.make_process):
            self.main.main()
        self.assertIn("regional_buildings", self.created_schemas)
        self.utils.create_building_tables.assert_called_once_with(infdb=self.handler)
        self.assertTrue(any("SELECT EXISTS" in query for query in self.queries))

    def test_partial_citydb_or_wrong_search_path_is_fatal(self):
        self.active_sources = {"tabula"}
        self.citydb_buildings = True
        for tables in ((True, False, True, True, False), (True, True, True, True, False)):
            with self.subTest(tables=tables):
                self.citydb_tables = tables
                with patch.object(self.main.mp, "Process", side_effect=self.make_process):
                    with self.assertRaisesRegex(RuntimeError, "CityDB dependencies"):
                        self.main.main()
                self.utils.create_building_tables.assert_not_called()

    def test_citydb_probe_permission_error_is_fatal(self):
        self.active_sources = {"tabula"}
        def fail_probe(query):
            if "to_regclass" in query:
                raise RuntimeError("permission denied")
            return self.execute_query(query)
        self.db.execute_query.side_effect = fail_probe
        with patch.object(self.main.mp, "Process", side_effect=self.make_process):
            with self.assertRaisesRegex(RuntimeError, "permission denied"):
                self.main.main()
        self.utils.create_building_tables.assert_not_called()


if __name__ == "__main__":
    unittest.main()
