"""Execute the real weather reader against scoped SQLite views with colliding raw IDs."""

import ast
import importlib.util
import sqlite3
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location(
    "weather_source_resolution", ROOT / "src/infdb_package/pyinfdb/source_resolution.py"
)
if spec is None or spec.loader is None:
    raise ImportError("Repository test module could not be loaded")
sources = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sources)
A, B = "09185149", "09162000"


class Frame:
    def __init__(self, rows):
        self.rows = rows

    def set_index(self, *args, **kwargs):
        pass


class PandasReader:
    @staticmethod
    def read_sql(sql, con):
        cursor = con.execute(sql.replace('"pg_temp".', '"temp".'))
        names = [column[0] for column in cursor.description]
        return Frame([dict(zip(names, row, strict=True)) for row in cursor])


class RoHeatSourcesTest(unittest.TestCase):
    def setUp(self):
        tree = ast.parse((ROOT / "tools/ro-heat/src/timedata.py").read_text())
        tree.body = [node for node in tree.body if isinstance(node, ast.FunctionDef)]
        self.namespace = {"pd": PandasReader, "identifier": sources.identifier, "source_table": sources.source_table}
        exec(compile(tree, "timedata.py", "exec"), self.namespace)
        self.db = sqlite3.connect(":memory:")
        for schema in ("opendata", "opendata_fdw", "basedata"):
            self.db.execute(f"ATTACH DATABASE ':memory:' AS {schema}")
        self.db.execute("CREATE TABLE opendata.bkg_vg5000_gem (id TEXT, ags TEXT)")
        self.db.executemany("INSERT INTO opendata.bkg_vg5000_gem VALUES (?, ?)", [("a", A), ("b", B)])
        for schema, grid, value in (("opendata", "a", 10), ("opendata_fdw", "b", 20)):
            self.db.execute(f"CREATE TABLE {schema}.openmeteo_ts_metadata (id INTEGER, grid_id TEXT)")
            self.db.execute(f"CREATE TABLE {schema}.openmeteo_ts_data (ts_metadata_id INTEGER, time TEXT, value REAL)")
            self.db.execute(f"INSERT INTO {schema}.openmeteo_ts_metadata VALUES (1, ?)", (grid,))
            self.db.execute(f"INSERT INTO {schema}.openmeteo_ts_data VALUES (1, '2025-01-01', ?)", (value,))
        self.db.execute("CREATE TABLE basedata.buildings (objectid TEXT, gemeindeschluessel TEXT)")
        self.db.execute("CREATE TABLE basedata.bld2ts (bld_objectid TEXT, ts_metadata_id INTEGER)")
        self.db.executemany("INSERT INTO basedata.buildings VALUES (?, ?)", [("a", A), ("b", B)])
        self.db.executemany("INSERT INTO basedata.bld2ts VALUES (?, ?)", [("a", 1), ("b", -1)])
        rules = {
            "openmeteo_ts_metadata": {
                "scope_reference": {"relation": "bkg_vg5000_gem", "column": "grid_id", "reference_column": "id"}
            },
            "openmeteo_ts_data": {
                "id_columns": ["ts_metadata_id"],
                "scope_reference": {
                    "relation": "openmeteo_ts_metadata",
                    "column": "ts_metadata_id",
                    "reference_column": "id",
                },
            },
        }
        query = sources.relation_query(
            "openmeteo_ts_data",
            {"local": [A], "fdw": [B]},
            rules,
            {"local": "opendata", "fdw": "opendata_fdw"},
            {p: [("ts_metadata_id", "int"), ("time", "text"), ("value", "real")] for p in ("local", "fdw")},
            boundaries="opendata.bkg_vg5000_gem",
        )
        self.db.execute(f"CREATE TEMP VIEW openmeteo_ts_data AS {query}")

    def tearDown(self):
        self.db.close()

    def read(self, ags, **kwargs):
        return self.namespace["get_all_timeseries_data"](self.db, "2025-01-01", "2026-01-01", ags, **kwargs).rows

    def test_colliding_local_and_foreign_ids_read_the_correct_weather_for_each_ags(self):
        self.assertEqual(
            self.read(A, opendata_schema="temp"), [{"ts_metadata_id": 1, "time": "2025-01-01", "value": 10.0}]
        )
        self.assertEqual(
            self.read(B, opendata_schema="temp"), [{"ts_metadata_id": -1, "time": "2025-01-01", "value": 20.0}]
        )

    def test_default_schema_remains_local(self):
        self.assertEqual(self.read(A), [{"ts_metadata_id": 1, "time": "2025-01-01", "value": 10.0}])

    def test_namespaced_basedata_handle_reads_the_matching_mapping_and_weather(self):
        for name in ("buildings", "bld2ts"):
            alias = sources.temp_view_name("regional_basedata." + name)
            self.db.execute(f'CREATE TEMP VIEW "{alias}" AS SELECT * FROM basedata.{name}')
        handle = sources.SourceSchema("regional_basedata")
        self.assertEqual(
            self.read(B, opendata_schema="temp", basedata_schema=handle),
            [{"ts_metadata_id": -1, "time": "2025-01-01", "value": 20.0}],
        )
        self.assertEqual(
            self.namespace["get_bld2ts"](self.db, B, basedata_schema=handle).rows,
            [{"bld_objectid": "b", "ts_metadata_id": -1}],
        )

    def test_both_heat_sql_inputs_accept_the_resolved_schema(self):
        tabula = (ROOT / "tools/ro-heat/sql/02_get_tabula_elements.sql").read_text().format(opendata_schema="pg_temp")
        self.assertIn("FROM pg_temp.tabula_type_elements", tabula)
        self.assertNotIn("opendata.", tabula)
        heat = (
            (ROOT / "tools/ro-heat/sql/03_heat-demand-r.sql")
            .read_text()
            .format(
                opendata_schema="pg_temp",
                basedata_schema="pg_temp",
                output_schema="ro_heat",
                ags=B,
                start_time="2025-01-01",
                end_time="2026-01-01",
                temp_in=20,
                heating_temperature="ts.value",
                heating_season_join="",
                output_decimal_places=2,
                tool_name="ro-heat",
                process_id=1,
            )
        )
        self.assertIn("pg_temp.openmeteo_ts_data AS ts", heat)
        self.assertIn("JOIN pg_temp.openmeteo_ts_metadata", heat)
        self.assertIn("pg_temp.bld2ts AS bt", heat)
        self.assertIn("JOIN pg_temp.buildings AS b", heat)
        self.assertNotIn("opendata.", heat)


if __name__ == "__main__":
    unittest.main()
