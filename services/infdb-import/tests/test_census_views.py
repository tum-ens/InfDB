"""Check the generated SQL and loader ordering without dependencies or a DB."""

import importlib.util
import re
import sqlite3
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

SERVICE = Path(__file__).resolve().parents[1]


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


census_views = load_module("census_views", SERVICE / "src" / "census_views.py")


class CensusSQLTest(unittest.TestCase):
    def sql(self, resolution="100m", epsg="25832"):
        columns = ["gitter_id", f"x_mp_{resolution}", f"y_mp_{resolution}", "einwohner", "geom"]
        params = census_views.view_parameters("opendata", "zensus_2022_test", columns, resolution, epsg)
        return census_views.SQL_PATH.read_text().format(**params)

    def test_cell_bounds_for_all_resolutions(self):
        # Evaluate the actual envelope arguments emitted for PostGIS, rather
        # than a separate Python implementation of the geometry calculation.
        for resolution, size in [("100m", 100), ("1km", 1000), ("10km", 10000)]:
            with self.subTest(resolution=resolution):
                x, y = 4000000 + size / 2, 3000000 + size / 2
                sql = self.sql(resolution)
                arguments = re.search(r"ST_MakeEnvelope\((.*?)\)", sql, re.S).group(1).split(",")
                arithmetic = ",".join(arguments).replace(f'"x_mp_{resolution}"', str(x))
                arithmetic = arithmetic.replace(f'"y_mp_{resolution}"', str(y))
                with sqlite3.connect(":memory:") as db:
                    bounds = list(db.execute("SELECT " + arithmetic).fetchone())
                self.assertEqual(bounds, [4000000, 3000000, 4000000 + size, 3000000 + size, 3035])
                self.assertEqual((bounds[2] - bounds[0]) * (bounds[3] - bounds[1]), size**2)

    def test_polygon_is_transformed_after_envelope(self):
        sql = self.sql(epsg="4326")
        self.assertRegex(sql, r"ST_Transform\(\s*ST_MakeEnvelope\(")
        self.assertRegex(sql, r"3035\s*\),\s*4326\s*\)::geometry\(Polygon, 4326\) AS geom")

    def test_attributes_and_idempotent_refresh(self):
        sql = self.sql()
        self.assertIn('"gitter_id", "x_mp_100m", "y_mp_100m", "einwohner",', sql)
        self.assertNotIn('"geom",', sql)
        self.assertIn('CREATE MATERIALIZED VIEW IF NOT EXISTS "opendata"."zensus_2022_test_cells"', sql)
        self.assertIn('CREATE INDEX IF NOT EXISTS "zensus_2022_test_cells_gix"', sql)
        self.assertIn("USING GIST (geom)", sql)
        self.assertIn("WITH NO DATA;", sql)
        self.assertIn('REFRESH MATERIALIZED VIEW "opendata"."zensus_2022_test_cells";', sql)
        self.assertNotIn("DROP ", sql)

    def test_identifier_quoting_and_validation(self):
        params = census_views.view_parameters(
            'odd"schema', 'odd"table', ["x_mp_1km", "y_mp_1km", 'odd"column'], "1km", 3035
        )
        self.assertEqual(params["source"], '"odd""schema"."odd""table"')
        self.assertIn('"odd""column"', params["columns"])
        with self.assertRaises(ValueError):
            census_views.view_parameters("opendata", "t" * 60, ["x_mp_1km", "y_mp_1km"], "1km", 3035)

    def test_invalid_inputs_fail_before_ddl(self):
        for resolution, epsg, columns in [
            ("500m", 3035, []),
            ("100m", 0, ["x_mp_100m", "y_mp_100m"]),
            ("100m", 3035, ["gitter_id"]),
        ]:
            with self.subTest(resolution=resolution, epsg=epsg, columns=columns):
                with self.assertRaises(ValueError):
                    census_views.view_parameters("opendata", "test", columns, resolution, epsg)

    def test_catalog_lookup_and_repeated_setup(self):
        infdb = MagicMock()
        db = infdb.connect.return_value.__enter__.return_value
        db.execute_query.return_value = [(c,) for c in ["gitter_id", "x_mp_100m", "y_mp_100m", "geom"]]
        for _ in range(2):
            census_views.create_cell_view(infdb, "opendata", "test", "100m", "3035")
        self.assertEqual(db.execute_sql_file.call_count, 2)
        query, values = db.execute_query.call_args.args
        self.assertIn("ORDER BY ordinal_position", query)
        self.assertEqual(values, ("opendata", "test"))
        path, params = db.execute_sql_file.call_args.args
        self.assertEqual(Path(path), SERVICE / "sql" / "census_cells.sql")
        self.assertEqual(params["columns"], '"gitter_id", "x_mp_100m", "y_mp_100m"')


class CensusLoaderTest(unittest.TestCase):
    def setUp(self):
        # Stub only external services; execute the actual process_dataset code.
        self.infdb = MagicMock()
        self.utils = MagicMock()
        package = types.ModuleType("census_test_src")
        package.__path__ = []
        package.utils = self.utils
        package.census_views = census_views
        self.tables = MagicMock()
        self.tables.RESOLUTIONS = ("100m", "1km", "10km")
        self.tables._table.side_effect = lambda schema, name: f'"{schema}"."{name}"'
        package.census_tables = self.tables
        external = types.ModuleType("pyinfdb")
        external.InfDB = MagicMock(return_value=self.infdb)
        with patch.dict(sys.modules, {"pyinfdb": external, "census_test_src": package}):
            self.loader = load_module("census_test_src.census2022", SERVICE / "src" / "census2022_2011.py")
        self.dataset = {
            "name": "Population",
            "status": "active",
            "year": 2022,
            "table_name": "bevoelkerungszahl",
            "url": "unused",
        }
        config = {"years": [2022], "resolutions": ["100m", "1km", "10km"], "prefix": "zensus", "schema": "opendata"}
        self.infdb.get_config_value.side_effect = lambda keys: config[keys[-1]]
        self.infdb.get_config_path.return_value = "/unused"
        self.infdb.get_db_parameters_dict.return_value = {"epsg": "25832"}
        self.utils.download_files.return_value = ["/unused/census.zip"]
        self.utils.get_file.side_effect = lambda folder, resolution, suffix, infdb: f"/unused/{resolution}.csv"

    def test_views_follow_publication_of_all_successful_copies(self):
        events = []
        self.utils.fast_copy_points_csv.side_effect = lambda *args, **kw: events.append(("copy", kw["table_name"]))
        with patch.object(census_views, "create_cell_view") as create:
            create.side_effect = lambda infdb, schema, table, res, epsg: events.append(("view", table))
            self.tables.publish_category.side_effect = lambda *args: events.append(("publish", None))
            self.assertTrue(self.loader.process_dataset(self.dataset, "infdb-import"))
            self.assertEqual([action for action, _ in events], ["copy"] * 3 + ["publish"] + ["view"] * 3)
            self.assertTrue(all(table.startswith("census_load_") for _, table in events[:3]))
            self.assertEqual(
                events[4:],
                [("view", f"zensus_2022_{resolution}_bevoelkerungszahl") for resolution in ["100m", "1km", "10km"]],
            )
            self.assertEqual(
                create.call_args.args, (self.infdb, "opendata", "zensus_2022_10km_bevoelkerungszahl", "10km", "25832")
            )

    def test_missing_csv_and_inactive_datasets_do_not_create_views(self):
        with patch.object(census_views, "create_cell_view") as create:
            self.utils.get_file.return_value = None
            self.utils.get_file.side_effect = None
            self.assertFalse(self.loader.process_dataset(self.dataset, "infdb-import"))
            self.dataset["status"] = "not-active"
            self.assertTrue(self.loader.process_dataset(self.dataset, "infdb-import"))
            self.dataset.update(status="active", year=2011)
            self.assertTrue(self.loader.process_dataset(self.dataset, "infdb-import"))
            create.assert_not_called()
            self.utils.fast_copy_points_csv.assert_not_called()

    def test_copy_failure_does_not_create_view(self):
        self.utils.fast_copy_points_csv.side_effect = RuntimeError("COPY failed")
        with patch.object(census_views, "create_cell_view") as create:
            self.assertFalse(self.loader.process_dataset(self.dataset, "infdb-import"))
            create.assert_not_called()

    def test_view_failure_is_reported_as_dataset_failure(self):
        with patch.object(census_views, "create_cell_view", side_effect=RuntimeError("DDL failed")):
            self.assertFalse(self.loader.process_dataset(self.dataset, "infdb-import"))


if __name__ == "__main__":
    unittest.main()
