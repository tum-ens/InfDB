"""Import startup creates the target schemas of active sources; scope resolution fails clearly without bkg (#174)."""

import importlib.util
import sys
import unittest
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import patch

import pyinfdb

SOURCE = Path(__file__).resolve().parents[2] / "services/infdb-import/src"


def load_utils():
    package = ModuleType("startup_fixture")
    package.__path__ = [str(SOURCE)]
    dependencies = {
        "startup_fixture": package,
        "chardet": ModuleType("chardet"),
        "geopandas": SimpleNamespace(GeoDataFrame=object),
        "psycopg2": ModuleType("psycopg2"),
        "requests": ModuleType("requests"),
        "bs4": SimpleNamespace(BeautifulSoup=object),
        "pySmartDL": SimpleNamespace(SmartDL=object),
        "pyinfdb": pyinfdb,
    }
    with patch.dict(sys.modules, dependencies):
        spec = importlib.util.spec_from_file_location(package.__name__ + ".utils", SOURCE / "utils.py")
        if spec is None or spec.loader is None:
            raise RuntimeError("Missing fixture loader")
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
    return module


class FakeDB:
    def __init__(self, queries, boundary_table_exists):
        self.queries = queries
        self.boundary_table_exists = boundary_table_exists

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute_query(self, query, params=None):
        self.queries.append(query)
        if "to_regclass" in query:
            return [(self.boundary_table_exists,)]
        return []


class FakeInfDB:
    def __init__(self, sources, boundary_table_exists=True):
        self.sources = sources
        self.queries = []
        self.warnings = []
        self.boundary_table_exists = boundary_table_exists

    def get_toolname(self):
        return "infdb-import"

    def get_worker_logger(self):
        return SimpleNamespace(warning=lambda *args: self.warnings.append(args))

    def get_config_value(self, keys):
        return self.sources if keys == ["infdb-import", "sources"] else None

    def connect(self):
        return FakeDB(self.queries, self.boundary_table_exists)


SOURCES = {
    "bkg": {"status": "not-active", "schema": "opendata"},
    "lod2": {"status": "active"},
    "osm": {"status": "active", "schema": "opendata", "staging_schema": "osm"},
    "gebaeude_neuburg": {"status": "active", "schema": "need_intern"},
    "kwp_nrw": {"status": "not-active", "schema": "kwp"},
}


class StartupSchemasTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.utils = load_utils()

    def test_schemas_of_active_sources_are_created_even_without_bkg(self):
        infdb = FakeInfDB(SOURCES)
        self.assertEqual(self.utils.ensure_source_schemas(infdb), ["need_intern", "opendata", "osm"])
        self.assertIn("CREATE SCHEMA IF NOT EXISTS opendata;", infdb.queries)
        self.assertNotIn("CREATE SCHEMA IF NOT EXISTS kwp;", infdb.queries)

    def test_invalid_schema_name_is_skipped_without_sql(self):
        infdb = FakeInfDB({"x": {"status": "active", "schema": "opendata; DROP SCHEMA public"}})
        self.assertEqual(self.utils.ensure_source_schemas(infdb), ["opendata"])
        self.assertEqual(infdb.queries, ["CREATE SCHEMA IF NOT EXISTS opendata;"])
        self.assertTrue(infdb.warnings)

    def test_mixed_case_and_unicode_names_are_accepted(self):
        infdb = FakeInfDB(
            {"x": {"status": "active", "schema": "OpenData"}, "y": {"status": "active", "schema": "daten_ä$1"}}
        )
        self.assertEqual(self.utils.ensure_source_schemas(infdb), ["OpenData", "daten_ä$1", "opendata"])

    def scope_lookup(self, table_exists):
        executed = []

        class Cursor:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def execute(self, query, params=None):
                executed.append(query)

            def fetchone(self):
                return (table_exists,)

            def fetchall(self):
                return [("09162000",)]

        connection = SimpleNamespace(cursor=Cursor, close=lambda: None)
        infdb = SimpleNamespace(
            get_worker_logger=lambda: SimpleNamespace(info=lambda *a: None, warning=lambda *a: None),
            get_db_parameters_dict=lambda: {"db": "d", "user": "u", "password": "p", "host": "h", "exposed_port": 1},
            get_config_value=lambda keys: "09162",
            get_toolname=lambda: "infdb-import",
        )
        with patch.object(self.utils.psycopg2, "connect", lambda **kwargs: connection, create=True):
            return self.utils.fetch_scope_ags_from_db(infdb), executed

    def test_scope_lookup_names_the_missing_boundary_table(self):
        with self.assertRaisesRegex(RuntimeError, r"bkg_vg5000_gem is missing.*sources\.bkg\.status"):
            self.scope_lookup(table_exists=False)

    def test_scope_lookup_with_boundaries(self):
        ags, executed = self.scope_lookup(table_exists=True)
        self.assertEqual(ags, ["09162000"])
        self.assertEqual(len(executed), 2)


if __name__ == "__main__":
    unittest.main()
