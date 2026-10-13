"""Exercise publication SQL in memory; PostgreSQL catalog/DDL calls are adapted."""

import importlib.util
import sqlite3
import unittest
from pathlib import Path

SOURCE = Path(__file__).resolve().parents[1] / "src" / "census_tables.py"
spec = importlib.util.spec_from_file_location("census_tables", SOURCE)
if spec is None or spec.loader is None:
    raise ImportError("Repository test module could not be loaded")
census_tables = importlib.util.module_from_spec(spec)
spec.loader.exec_module(census_tables)


class MemoryClient:
    def __init__(self):
        self.sql = sqlite3.connect(":memory:", isolation_level=None)
        self.sql.execute("ATTACH DATABASE ':memory:' AS opendata")
        self.conn = self
        self.statements = []
        self.block_drop = False
        self.grants = {}

    @property
    def autocommit(self):
        return not self.sql.in_transaction

    @autocommit.setter
    def autocommit(self, value):
        if not value:
            self.sql.execute("BEGIN")

    def connect(self):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def commit(self):
        self.sql.commit()

    def rollback(self):
        self.sql.rollback()

    def execute_query(self, query, params=None):
        self.statements.append((query, params))
        if "SELECT c.relkind" in query:
            rows = self.sql.execute(
                f'SELECT type FROM "{params[0]}".sqlite_master WHERE name = ?', (params[1],)
            ).fetchall()
            return [("r" if kind == "table" else "v",) for (kind,) in rows]
        if "SELECT a.attname" in query:
            rows = self.sql.execute(f'PRAGMA "{params[0]}".table_info("{params[1]}")').fetchall()
            return [(row[1], row[2].lower()) for row in rows]
        if "aclexplode" in query:
            return self.grants.get(params[1], [])
        if query.startswith(("CREATE INDEX", "GRANT SELECT")):
            return []
        if query.startswith("DROP TABLE"):
            if self.block_drop:
                raise RuntimeError("dependent materialized view")
            query = query.replace(" RESTRICT", "")
        if query.startswith("CREATE OR REPLACE VIEW"):
            view = query.split(" AS SELECT", 1)[0].replace("CREATE OR REPLACE VIEW ", "")
            self.sql.execute(f"DROP VIEW IF EXISTS {view}")
            query = query.replace("CREATE OR REPLACE VIEW", "CREATE VIEW", 1)
        return self.sql.execute(query.replace("%s", "?"), params or ()).fetchall()

    def create_source(self, name, resolution, count, reorder=False, extra=False):
        columns = [
            f"gitter_id_{resolution} text",
            f"x_mp_{resolution} bigint",
            f"y_mp_{resolution} bigint",
            "einwohner bigint",
            "geom text",
        ]
        values = [f"cell-{resolution}", 100, 200, count, "POINT(100 200)"]
        if reorder:
            columns.reverse()
            values.reverse()
        if extra:
            columns.append("marker text")
            values.append("*")
        self.sql.execute(f'CREATE TABLE opendata."{name}" ({", ".join(columns)})')
        self.sql.execute(f'INSERT INTO opendata."{name}" VALUES ({", ".join("?" for _ in values)})', values)


class CensusTablesTest(unittest.TestCase):
    def setUp(self):
        self.db = MemoryClient()
        self.addCleanup(self.db.sql.close)

    def publish(self, loaded=None):
        census_tables.publish_category(self.db, "opendata", "zensus", 2022, "bevoelkerungszahl", loaded or {})

    def rows(self):
        return self.db.sql.execute(
            "SELECT resolution, gitter_id, x_mp, y_mp, einwohner, geom "
            "FROM opendata.zensus_2022_bevoelkerungszahl ORDER BY resolution"
        ).fetchall()

    def test_all_resolutions_and_legacy_column_contract(self):
        for resolution, count in zip(census_tables.RESOLUTIONS, (3, 30, 300), strict=True):
            self.db.create_source(f"load_{resolution}", resolution, count, reorder=resolution == "1km")
        self.publish({r: f"load_{r}" for r in census_tables.RESOLUTIONS})
        self.assertEqual({r[0]: r[4] for r in self.rows()}, {"100m": 3, "1km": 30, "10km": 300})
        for resolution, count in zip(census_tables.RESOLUTIONS, (3, 30, 300), strict=True):
            result = self.db.sql.execute(
                f"SELECT gitter_id_{resolution}, x_mp_{resolution}, y_mp_{resolution}, einwohner, geom "
                f"FROM opendata.zensus_2022_{resolution}_bevoelkerungszahl"
            ).fetchall()
            self.assertEqual(result, [(f"cell-{resolution}", 100, 200, count, "POINT(100 200)")])
        index_sql = [sql for sql, _ in self.db.statements if sql.startswith("CREATE INDEX")]
        self.assertTrue(any("USING GIST (geom)" in sql for sql in index_sql))
        self.assertTrue(any("(resolution, x_mp, y_mp)" in sql for sql in index_sql))

    def test_reimport_replaces_only_loaded_resolution_and_keeps_view_schema(self):
        self.db.create_source("first", "100m", 3)
        self.db.create_source("other", "1km", 30)
        self.publish({"100m": "first", "1km": "other"})
        before = self.db.execute_query("SELECT a.attname", ("opendata", "zensus_2022_100m_bevoelkerungszahl"))
        self.db.create_source("second", "100m", 7, reorder=True)
        self.publish({"100m": "second"})
        self.publish({"100m": "second"})
        self.assertEqual({r[0]: r[4] for r in self.rows()}, {"100m": 7, "1km": 30})
        self.assertEqual(
            before, self.db.execute_query("SELECT a.attname", ("opendata", "zensus_2022_100m_bevoelkerungszahl"))
        )

    def test_migrate_existing_without_download_and_preserve_select_grants(self):
        legacy = "zensus_2022_100m_bevoelkerungszahl"
        self.db.create_source(legacy, "100m", 3)
        self.db.grants[legacy] = [("reader", False), ("PUBLIC", False), ("delegator", True)]
        self.publish()
        self.publish()
        self.assertEqual(self.rows()[0][4], 3)
        self.assertEqual(self.db.execute_query("SELECT c.relkind", ("opendata", legacy)), [("v",)])
        views = [sql for sql, _ in self.db.statements if sql.startswith("CREATE OR REPLACE VIEW")]
        self.assertTrue(any('CAST("x_mp" AS bigint) AS "x_mp_100m"' in sql for sql in views))
        grants = [sql for sql, _ in self.db.statements if sql.startswith("GRANT SELECT")]
        self.assertTrue(any('TO "reader";' in sql for sql in grants))
        self.assertTrue(any("TO PUBLIC;" in sql for sql in grants))
        self.assertTrue(any('TO "delegator" WITH GRANT OPTION;' in sql for sql in grants))

    def test_reimport_also_migrates_unconfigured_legacy_resolution(self):
        legacy = "zensus_2022_1km_bevoelkerungszahl"
        self.db.create_source(legacy, "1km", 30)
        self.db.create_source("load_100m", "100m", 3)
        self.publish({"100m": "load_100m"})
        self.assertEqual({r[0]: r[4] for r in self.rows()}, {"100m": 3, "1km": 30})
        self.assertEqual(self.db.execute_query("SELECT c.relkind", ("opendata", legacy)), [("v",)])

    def test_resolution_specific_extra_column_is_nullable_elsewhere(self):
        self.db.create_source("first", "100m", 3)
        self.db.create_source("second", "1km", 30, extra=True)
        self.publish({"100m": "first", "1km": "second"})
        self.assertEqual(
            self.db.sql.execute(
                "SELECT resolution, marker FROM opendata.zensus_2022_bevoelkerungszahl ORDER BY resolution"
            ).fetchall(),
            [("100m", None), ("1km", "*")],
        )

    def test_dependency_failure_rolls_back_entire_category(self):
        legacy = "zensus_2022_100m_bevoelkerungszahl"
        self.db.create_source(legacy, "100m", 3)
        self.db.create_source("replacement", "100m", 7)
        self.db.block_drop = True
        with self.assertRaisesRegex(RuntimeError, "dependent materialized view"):
            self.publish({"100m": "replacement"})
        self.assertEqual(self.db.sql.execute(f"SELECT einwohner FROM opendata.{legacy}").fetchall(), [(3,)])
        self.assertEqual(self.db.execute_query("SELECT c.relkind", ("opendata", "zensus_2022_bevoelkerungszahl")), [])
        self.assertFalse(any("CASCADE" in sql for sql, _ in self.db.statements))

    def test_type_mismatch_keeps_previously_published_data(self):
        self.db.create_source("first", "100m", 3)
        self.publish({"100m": "first"})
        self.db.sql.execute(
            "CREATE TABLE opendata.invalid (gitter_id_100m text, x_mp_100m bigint, "
            "y_mp_100m bigint, einwohner text, geom text)"
        )
        with self.assertRaisesRegex(ValueError, "Incompatible Census target type"):
            self.publish({"100m": "invalid"})
        self.assertEqual(self.rows()[0][4], 3)

    def test_unsupported_resolution_is_rejected_before_connect(self):
        with self.assertRaisesRegex(ValueError, "Unsupported"):
            self.publish({"250m": "unused"})
        self.assertEqual(self.db.statements, [])

    def test_resolution_constraint_rejects_invalid_and_missing_values(self):
        self.db.create_source("first", "100m", 3)
        self.publish({"100m": "first"})
        for resolution in ("250m", None):
            with self.assertRaises(sqlite3.IntegrityError):
                self.db.sql.execute(
                    "INSERT INTO opendata.zensus_2022_bevoelkerungszahl (resolution) VALUES (?)", (resolution,)
                )


if __name__ == "__main__":
    unittest.main()
