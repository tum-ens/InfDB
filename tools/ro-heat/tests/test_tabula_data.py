"""Exercise the catalogue and fallback queries without a PostgreSQL server."""

import logging
import re
import sqlite3
import sys
import unittest
from pathlib import Path

import pandas as pd

RO_HEAT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RO_HEAT))
from src import tabula_data, tabula_handling  # noqa: E402

CATALOGUE_SQL = (
    RO_HEAT.parent / "infdb-basedata-buildings/sql/buildings_sql/00_tabula_elements.sql"
)


class SQLiteClient:
    """Map only the PostgreSQL relation lookup; execute data queries unchanged."""

    def __init__(self, conn):
        self.conn = conn
        self.files = []

    def execute_query(self, query, params):
        assert query == "SELECT to_regclass(%s) IS NOT NULL"
        schema, table = params[0].split(".")
        exists = self.conn.execute(
            f"SELECT 1 FROM {schema}.sqlite_master WHERE name = ?", (table,)
        ).fetchone()
        return [(exists is not None,)]

    def get_pandas_sqlfile(self, path, format_params=None):
        self.files.append(Path(path).name)
        sql = (RO_HEAT / path).read_text()
        if format_params:
            sql = sql.format(**format_params)
        return pd.read_sql_query(sql, self.conn)


class TabulaDataTest(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        self.addCleanup(self.conn.close)
        self.conn.create_function(
            "regexp_replace", 3, lambda value, pattern, replacement: re.sub(pattern, replacement, value)
        )
        self.conn.execute("ATTACH DATABASE ':memory:' AS opendata")
        self.conn.execute("ATTACH DATABASE ':memory:' AS catalogue")
        self.conn.executescript("""
            CREATE TABLE opendata.tabula_type_elements
                (element_id INTEGER, element_name TEXT, construction_data TEXT,
                 start_year INTEGER, end_year INTEGER);
            CREATE TABLE opendata.tabula_layers
                (element_id INTEGER, material_id INTEGER, material_name TEXT,
                 layer_index INTEGER, thickness REAL);
            CREATE TABLE opendata.tabula_materials
                (material_id INTEGER, thermal_conduc REAL, heat_capac REAL, density REAL);
            INSERT INTO opendata.tabula_type_elements VALUES
                (1, 'OuterWall', 'tabula_de_standard_1_SFH', 1900, 1948),
                (2, 'Rooftop', 'tabula_de_standard_1_TH', 1949, 1968),
                (3, 'InnerWall', 'tabula_de_standard', 1900, 2100),
                (4, 'Door', 'tabula_de_standard_1_SFH', 1900, 1948);
            INSERT INTO opendata.tabula_materials VALUES
                (1, 0.8, 0.84, 1600), (2, 0.04, 1.4, 30);
            INSERT INTO opendata.tabula_layers VALUES
                (1, 1, 'brick', 0, 0.20), (1, 2, 'insulation', 1, 0.10),
                (2, 1, 'brick', 0, 0.15), (3, 1, 'brick', 0, 0.10),
                (4, 1, 'brick', 0, 0.05);
        """)
        self.client = SQLiteClient(self.conn)
        self.log = logging.getLogger("tabula-test")

    def create_catalogue(self):
        # Execute the actual CREATE TABLE AS statement. The PostgreSQL DO block
        # and advisory lock need PostgreSQL and are outside this SQLite test.
        sql = CATALOGUE_SQL.read_text().format(input_schema="opendata", output_schema="catalogue")
        statement = re.search(r"CREATE TABLE .*?;", sql, re.DOTALL).group()
        self.conn.execute(statement)

    def drop_sources(self):
        for table in ("tabula_type_elements", "tabula_layers", "tabula_materials"):
            self.conn.execute(f"DROP TABLE opendata.{table}")

    def test_catalogue_preserves_all_layers_types_and_raw_units(self):
        self.create_catalogue()
        result = tabula_data.load_tabula_elements(self.client, "catalogue", self.log)
        self.assertEqual(len(result), 4)
        self.assertEqual(set(result.building_type), {"SFH", "TH", "standard"})
        self.assertNotIn("Door", set(result.element_name))
        wall = result[result.element_name == "OuterWall"].sort_values("layer_index")
        self.assertEqual(wall.layer_index.tolist(), [0, 1])
        self.assertEqual(wall.heat_capac.tolist(), [0.84, 1.4])
        self.assertEqual(wall.thickness.tolist(), [0.20, 0.10])
        self.assertEqual(wall.start_year.tolist(), [1900, 1900])
        self.assertEqual(wall.end_year.tolist(), [1948, 1948])

    def test_central_catalogue_works_without_raw_sources(self):
        self.create_catalogue()
        self.drop_sources()
        result = tabula_data.load_tabula_elements(self.client, "catalogue", self.log)
        self.assertEqual(len(result), 4)
        self.assertEqual(self.client.files, ["02_get_central_tabula_elements.sql"])

    def test_missing_catalogue_uses_legacy_join(self):
        result = tabula_data.load_tabula_elements(self.client, "catalogue", self.log)
        self.assertEqual(len(result), 4)
        self.assertEqual(self.client.files, ["02_get_tabula_elements.sql"])

    def test_central_and_legacy_paths_give_identical_adapter_results(self):
        legacy = tabula_data.load_tabula_elements(self.client, "catalogue", self.log)
        self.create_catalogue()
        central = tabula_data.load_tabula_elements(self.client, "catalogue", self.log)
        pd.testing.assert_frame_equal(central, legacy)
        central_rc = tabula_handling.create_tabula_structure(central).drop(columns="materials")
        legacy_rc = tabula_handling.create_tabula_structure(legacy).drop(columns="materials")
        pd.testing.assert_frame_equal(central_rc, legacy_rc)

    def test_empty_catalogue_does_not_mix_in_raw_sources(self):
        self.create_catalogue()
        self.conn.execute("DELETE FROM catalogue.tabula_elements")
        result = tabula_data.load_tabula_elements(self.client, "catalogue", self.log)
        self.assertTrue(result.empty)
        self.assertEqual(self.client.files, ["02_get_central_tabula_elements.sql"])

    def test_broken_catalogue_is_not_silently_hidden_by_fallback(self):
        self.conn.execute("CREATE TABLE catalogue.tabula_elements (wrong_column TEXT)")
        with self.assertRaises(pd.errors.DatabaseError):
            tabula_data.load_tabula_elements(self.client, "catalogue", self.log)
        self.assertEqual(self.client.files, ["02_get_central_tabula_elements.sql"])


if __name__ == "__main__":
    unittest.main()
