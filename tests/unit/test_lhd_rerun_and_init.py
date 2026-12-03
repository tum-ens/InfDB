"""LHD reruns drop vanished street segments, and parallel workers wait for initialization.

Runs the tool's real SQL against a disposable PostGIS database; skipped unless
INFDB_TEST_POSTGIS_DSN is set (see postgis_scratch.py).
"""

import sys
import threading
import time
import unittest
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from postgis_scratch import DSN, SKIP_REASON, connect, execute, query, run_sql_file, scratch_database  # noqa: E402

LHD_SQL = "tools/linear-heat-density/sql"
INIT_LOCK_KEY = 99999996
PARAMS = dict(
    output_schema="linear_heat_density",
    output_table="linear_heat_density",
    tool_name="linear-heat-density",
    process_id=1,
    streets_schema="basedata",
    streets_table="ways_per_junction",
    streets_id_expr="s.id::text",
    streets_geom="geom",
    buildings_to_streets_schema="basedata",
    buildings_to_streets_table="buildings",
    buildings_to_streets_building_id_column="objectid",
    buildings_to_streets_ways_id_column="assigned_way_id",
    heat_demand_schema="ro_heat",
    heat_demand_table="annual_heating_demand",
    heat_demand_id_expr="h.building_objectid::text",
    heat_demand_column='"heating:demand[kWh]"',
)


@unittest.skipUnless(DSN, SKIP_REASON)
class LinearHeatDensitySqlTest(unittest.TestCase):
    def setUp(self):
        database = scratch_database()
        self.dsn = database.__enter__()
        self.addCleanup(database.__exit__, None, None, None)
        self.conn = connect(self.dsn)
        self.addCleanup(self.conn.close)

    def calculate(self, ags):
        run_sql_file(self.conn, f"{LHD_SQL}/00_initialization.sql", **PARAMS)
        run_sql_file(self.conn, f"{LHD_SQL}/01_calc_linear_heat_density.sql", ags=ags, **PARAMS)

    def segment(self, ways):
        """Replaces the street segmentation; ways are (id, ags, length, buildings with demand)."""
        execute(self.conn, "TRUNCATE basedata.ways_per_junction, basedata.buildings, ro_heat.annual_heating_demand")
        for way_id, ags, length, buildings in ways:
            execute(
                self.conn,
                f"INSERT INTO basedata.ways_per_junction VALUES ('{way_id}', "
                f"ST_GeomFromText('LINESTRING(0 0, {length} 0)', 3035), {length}, '{ags}', 'street')",
            )
            for objectid, demand in buildings:
                execute(self.conn, f"INSERT INTO basedata.buildings VALUES ('{objectid}', '{way_id}', '{ags}')")
                execute(self.conn, f"INSERT INTO ro_heat.annual_heating_demand VALUES ('{objectid}', {demand})")

    def rows(self):
        return query(
            self.conn,
            "SELECT street_id, gemeindeschluessel, total_heat_demand, linear_heat_density "
            "FROM linear_heat_density.linear_heat_density ORDER BY street_id",
        )

    def test_rerun_with_new_segment_ids_leaves_no_stale_rows(self):
        execute(
            self.conn,
            """
            CREATE SCHEMA basedata;
            CREATE TABLE basedata.ways_per_junction (
                id TEXT, geom GEOMETRY, length_geo DOUBLE PRECISION, ags TEXT, klasse TEXT);
            CREATE TABLE basedata.buildings (objectid TEXT, assigned_way_id TEXT, gemeindeschluessel TEXT);
            CREATE SCHEMA ro_heat;
            CREATE TABLE ro_heat.annual_heating_demand (building_objectid TEXT, "heating:demand[kWh]" FLOAT8);
            """,
        )
        self.segment(
            [
                ("w1", "09185149", 100, [("a", 2000)]),
                ("w2", "09185149", 50, [("b", 500)]),
                ("other", "09185139", 10, [("c", 100)]),
            ]
        )
        self.calculate("09185149")
        self.calculate("09185139")
        self.assertEqual([row[0] for row in self.rows()], ["other", "w1", "w2"])

        # basedata-ways re-segments the street: w1 and w2 become w3 and w4.
        self.segment(
            [
                ("w3", "09185149", 80, [("a", 2000)]),
                ("w4", "09185149", 100, [("b", 500)]),
                ("other", "09185139", 10, [("c", 100)]),
            ]
        )
        self.calculate("09185149")

        self.assertEqual(
            self.rows(),
            [
                ("other", "09185139", Decimal("100"), Decimal("10")),
                ("w3", "09185149", Decimal("2000"), Decimal("25")),
                ("w4", "09185149", Decimal("500"), Decimal("5")),
            ],
        )

    def test_worker_waits_for_a_slow_initializer(self):
        # A first worker holds the init lock while its CREATE TABLE is still uncommitted.
        initializer = connect(self.dsn)
        self.addCleanup(initializer.close)
        initializer.autocommit = False
        execute(
            initializer,
            f"SELECT pg_advisory_xact_lock({INIT_LOCK_KEY}); CREATE SCHEMA linear_heat_density; "
            "CREATE TABLE linear_heat_density.linear_heat_density (street_id TEXT PRIMARY KEY, geom GEOMETRY, "
            "total_heat_demand NUMERIC, street_length NUMERIC, linear_heat_density NUMERIC, "
            "gemeindeschluessel TEXT, changelog_id BIGINT)",
        )

        errors: list[BaseException] = []

        def second_worker():
            worker = connect(self.dsn)
            try:
                run_sql_file(worker, f"{LHD_SQL}/00_initialization.sql", **PARAMS)
            except BaseException as exc:  # reported to the main thread
                errors.append(exc)
            finally:
                worker.close()

        thread = threading.Thread(target=second_worker)
        thread.start()
        time.sleep(3.5)  # longer than any fixed wait a worker might use instead of the lock
        initializer.commit()
        thread.join(timeout=30)

        self.assertFalse(thread.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(
            query(self.conn, "SELECT to_regclass('linear_heat_density.linear_heat_density')::text"),
            [("linear_heat_density.linear_heat_density",)],
        )


if __name__ == "__main__":
    unittest.main()
