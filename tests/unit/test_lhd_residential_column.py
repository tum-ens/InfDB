"""LHD result column is linear_heat_density_residential, the old name stays readable (#138).

Runs the tool's real SQL against a disposable PostGIS database; skipped unless
INFDB_TEST_POSTGIS_DSN is set (see postgis_scratch.py).
"""

import sys
import unittest
import uuid
from decimal import Decimal
from pathlib import Path

import psycopg2

sys.path.insert(0, str(Path(__file__).resolve().parent))
from postgis_scratch import DSN, SKIP_REASON, connect, execute, query, run_sql_file, scratch_database  # noqa: E402
from test_lhd_rerun_and_init import PARAMS  # noqa: E402

LHD_SQL = "tools/linear-heat-density/sql"
TABLE = "linear_heat_density.linear_heat_density"

# Result table as created before #138
LEGACY_TABLE = f"""
    CREATE SCHEMA linear_heat_density;
    CREATE TABLE {TABLE} (
        street_id TEXT PRIMARY KEY, geom GEOMETRY, total_heat_demand NUMERIC, street_length NUMERIC,
        linear_heat_density NUMERIC, gemeindeschluessel TEXT,
        changelog_id BIGINT REFERENCES public.changelog(id) ON DELETE SET NULL
    );
    INSERT INTO {TABLE} VALUES ('old', NULL, 1000, 40, 25, '09185149', NULL);
    CREATE VIEW linear_heat_density.linear_heat_density_rounded AS
        SELECT street_id, geom, ROUND(total_heat_demand, 0) AS total_heat_demand,
            ROUND(street_length, 1) AS street_length, ROUND(linear_heat_density, 1) AS linear_heat_density,
            gemeindeschluessel, changelog_id
        FROM {TABLE};
    CREATE VIEW public.lizmap_layer AS SELECT street_id, linear_heat_density FROM {TABLE};
"""


@unittest.skipUnless(DSN, SKIP_REASON)
class ResidentialLinearHeatDensityColumnTest(unittest.TestCase):
    def setUp(self):
        database = scratch_database()
        dsn = database.__enter__()
        self.addCleanup(database.__exit__, None, None, None)
        self.conn = connect(dsn)
        self.addCleanup(self.conn.close)

    def init(self):
        run_sql_file(self.conn, f"{LHD_SQL}/00_initialization.sql", **PARAMS)

    def columns(self):
        return query(
            self.conn,
            "SELECT column_name, is_generated FROM information_schema.columns "
            "WHERE table_schema = 'linear_heat_density' AND table_name = 'linear_heat_density' "
            "AND column_name LIKE 'linear_heat_density%' ORDER BY column_name",
        )

    def calculate(self, ags="09185149"):
        execute(
            self.conn,
            """
            CREATE SCHEMA IF NOT EXISTS basedata;
            CREATE TABLE IF NOT EXISTS basedata.ways_per_junction (
                id TEXT, geom GEOMETRY, length_geo DOUBLE PRECISION, ags TEXT, klasse TEXT);
            CREATE TABLE IF NOT EXISTS basedata.buildings (
                objectid TEXT, assigned_way_id TEXT, gemeindeschluessel TEXT);
            CREATE SCHEMA IF NOT EXISTS ro_heat;
            CREATE TABLE IF NOT EXISTS ro_heat.annual_heating_demand (
                building_objectid TEXT, "heating:demand[kWh]" FLOAT8);
            TRUNCATE basedata.ways_per_junction, basedata.buildings, ro_heat.annual_heating_demand;
            INSERT INTO basedata.ways_per_junction
                VALUES ('w1', ST_GeomFromText('LINESTRING(0 0, 100 0)', 3035), 100, '09185149', 'street');
            INSERT INTO basedata.buildings VALUES ('a', 'w1', '09185149');
            INSERT INTO ro_heat.annual_heating_demand VALUES ('a', 2000);
            """,
        )
        run_sql_file(self.conn, f"{LHD_SQL}/01_calc_linear_heat_density.sql", ags=ags, **PARAMS)
        run_sql_file(self.conn, f"{LHD_SQL}/02_output_views.sql", **PARAMS)

    def test_fresh_table_writes_residential_column_and_keeps_old_name_readable(self):
        self.init()
        self.calculate()

        self.assertEqual(
            self.columns(),
            [("linear_heat_density", "ALWAYS"), ("linear_heat_density_residential", "NEVER")],
        )
        self.assertEqual(
            query(self.conn, f"SELECT street_id, linear_heat_density_residential, linear_heat_density FROM {TABLE}"),
            [("w1", Decimal("20"), Decimal("20"))],
        )
        self.assertEqual(
            query(
                self.conn,
                "SELECT linear_heat_density_residential, linear_heat_density "
                "FROM linear_heat_density.linear_heat_density_rounded",
            ),
            [(Decimal("20.0"), Decimal("20.0"))],
        )
        # The old name is a read-only alias.
        with self.assertRaises(psycopg2.Error):
            execute(self.conn, f"UPDATE {TABLE} SET linear_heat_density = 1")

    def test_existing_table_is_migrated_without_losing_data_or_readers(self):
        execute(self.conn, LEGACY_TABLE)

        self.init()
        self.init()  # rerun is idempotent

        self.assertEqual(
            self.columns(),
            [("linear_heat_density", "ALWAYS"), ("linear_heat_density_residential", "NEVER")],
        )
        self.assertEqual(
            query(self.conn, f"SELECT linear_heat_density_residential, linear_heat_density FROM {TABLE}"),
            [(Decimal("25"), Decimal("25"))],
        )
        # A view created on the old column keeps working.
        self.assertEqual(query(self.conn, "SELECT * FROM public.lizmap_layer"), [("old", Decimal("25"))])

        self.calculate()
        self.assertEqual(
            query(
                self.conn,
                "SELECT street_id, linear_heat_density_residential, linear_heat_density "
                f"FROM {TABLE} ORDER BY street_id",
            ),
            [("w1", Decimal("20"), Decimal("20"))],
        )
        self.assertEqual(
            query(
                self.conn,
                "SELECT linear_heat_density, linear_heat_density_residential "
                "FROM linear_heat_density.linear_heat_density_rounded",
            ),
            [(Decimal("20.0"), Decimal("20.0"))],
        )

    def test_column_readers_of_the_old_name_keep_access(self):
        # Mixed-case name: the grant must quote it.
        reader = f"LhdReader_{uuid.uuid4().hex[:8]}"
        execute(self.conn, LEGACY_TABLE)
        execute(
            self.conn,
            f'CREATE ROLE "{reader}" NOLOGIN; GRANT USAGE ON SCHEMA linear_heat_density TO "{reader}"; '
            f'GRANT SELECT (street_id, linear_heat_density) ON {TABLE} TO "{reader}"',
        )
        self.addCleanup(execute, self.conn, f'DROP OWNED BY "{reader}"; DROP ROLE "{reader}"')

        self.init()

        privilege = f"SELECT has_column_privilege('{reader}', '{TABLE}', '{{}}', 'SELECT')"
        self.assertEqual(query(self.conn, privilege.format("linear_heat_density")), [(True,)])
        self.assertEqual(query(self.conn, privilege.format("linear_heat_density_residential")), [(True,)])

    def test_two_data_columns_stop_the_initialization(self):
        execute(self.conn, LEGACY_TABLE)
        execute(self.conn, f"ALTER TABLE {TABLE} ADD COLUMN linear_heat_density_residential NUMERIC")

        with self.assertRaisesRegex(psycopg2.Error, "Reconcile"):
            self.init()


if __name__ == "__main__":
    unittest.main()
