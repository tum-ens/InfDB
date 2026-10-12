"""Run the actual LHD SQL and legacy column migration in an isolated, disposable PostGIS DB.

Opt in with INFDB_SQL_TEST_IMAGE=postgis/postgis:17-3.5. No host port,
network, persistent database volume or existing database connection is used.
"""

import os
import subprocess
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
IMAGE = os.environ.get("INFDB_SQL_TEST_IMAGE")


@unittest.skipUnless(IMAGE, "Set INFDB_SQL_TEST_IMAGE to a locally available PostGIS image")
class ResidentialLinearHeatDensitySqlTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.container = subprocess.check_output(
            [
                "docker",
                "run",
                "--detach",
                "--rm",
                "--network",
                "none",
                "--tmpfs",
                "/var/lib/postgresql/data",
                "--env",
                "POSTGRES_HOST_AUTH_METHOD=trust",
                IMAGE,
            ],
            text=True,
        ).strip()
        cls.addClassCleanup(subprocess.run, ["docker", "stop", cls.container], check=True, capture_output=True)
        for _ in range(100):
            ready = subprocess.run(
                ["docker", "exec", cls.container, "pg_isready", "-h", "127.0.0.1", "-U", "postgres"],
                capture_output=True,
            )
            if ready.returncode == 0:
                break
            time.sleep(0.2)
        else:
            raise RuntimeError("Disposable PostgreSQL did not become ready")

    @classmethod
    def sql(cls, sql, *, check=True):
        return subprocess.run(
            [
                "docker",
                "exec",
                "-i",
                cls.container,
                "psql",
                "-X",
                "-h",
                "127.0.0.1",
                "-U",
                "postgres",
                "-v",
                "ON_ERROR_STOP=1",
                "--tuples-only",
                "--no-align",
            ],
            input=sql,
            text=True,
            capture_output=True,
            check=check,
        )

    def setUp(self):
        self.sql("""
            DROP SCHEMA IF EXISTS ro_heat CASCADE;
            DROP SCHEMA IF EXISTS basedata CASCADE;
            DROP SCHEMA IF EXISTS linear_heat_density CASCADE;
            DROP TABLE IF EXISTS public.changelog CASCADE;
            CREATE TABLE public.changelog (id BIGSERIAL PRIMARY KEY);
            CREATE OR REPLACE FUNCTION public.fn_begin_changelog(text,text,text,text,text)
            RETURNS BIGINT LANGUAGE SQL AS 'INSERT INTO public.changelog DEFAULT VALUES RETURNING id';
            CREATE SCHEMA basedata;
            CREATE TABLE basedata.buildings (
                objectid TEXT PRIMARY KEY, id TEXT, feature_id TEXT, height DOUBLE PRECISION,
                building_use TEXT, building_use_id TEXT, occupants BIGINT, households BIGINT,
                postcode BIGINT, address_street_id TEXT, street TEXT, house_number TEXT,
                gemeindeschluessel TEXT, centroid GEOMETRY, geom GEOMETRY, assigned_way_id TEXT
            );
            CREATE TABLE basedata.ways_per_junction (
                id TEXT PRIMARY KEY, geom GEOMETRY, length_geo DOUBLE PRECISION,
                ags TEXT, klasse TEXT
            );
        """)

    def params(self):
        return dict(
            output_schema="linear_heat_density",
            output_table="linear_heat_density",
            ags="09185149",
            tool_name="linear-heat-density",
            process_id=123,
            streets_id_expr="s.id::text",
            streets_geom="geom",
            streets_schema="basedata",
            streets_table="ways_per_junction",
            buildings_to_streets_ways_id_column="assigned_way_id",
            buildings_to_streets_schema="basedata",
            buildings_to_streets_table="buildings",
            heat_demand_schema="ro_heat",
            heat_demand_table="annual_heating_demand",
            buildings_to_streets_building_id_column="objectid",
            heat_demand_id_expr="h.building_objectid::text",
            heat_demand_column='"heating:demand[kWh]"',
        )

    def initialize(self, *, check=True):
        return self.sql(
            (ROOT / "linear-heat-density/sql/00_initialization.sql").read_text().format(**self.params()),
            check=check,
        )

    def calculate(self):
        self.sql("""
            CREATE SCHEMA ro_heat;
            CREATE TABLE ro_heat.annual_heating_demand
                (building_objectid TEXT PRIMARY KEY, "heating:demand[kWh]" DOUBLE PRECISION);
            INSERT INTO ro_heat.annual_heating_demand VALUES ('a', 2000), ('b', 500);
            INSERT INTO basedata.buildings (objectid, assigned_way_id, gemeindeschluessel)
                VALUES ('a', 'road', '09185149'), ('b', 'road', '09185149');
            INSERT INTO basedata.ways_per_junction VALUES
                ('road', ST_GeomFromText('LINESTRING(0 0,100 0)', 3035), 100, '09185149', 'street');
        """)
        self.sql((ROOT / "linear-heat-density/sql/01_calc_linear_heat_density.sql").read_text().format(**self.params()))

    def row(self, query):
        return self.sql(query).stdout.strip().split("|")

    def legacy_table(self):
        self.sql("""
            CREATE SCHEMA linear_heat_density;
            CREATE TABLE linear_heat_density.linear_heat_density (
                street_id TEXT PRIMARY KEY, geom GEOMETRY, total_heat_demand NUMERIC,
                street_length NUMERIC, linear_heat_density NUMERIC, gemeindeschluessel TEXT,
                changelog_id BIGINT REFERENCES public.changelog(id) ON DELETE SET NULL
            );
            INSERT INTO linear_heat_density.linear_heat_density VALUES
                ('road', ST_GeomFromText('LINESTRING(0 0,2 0)',3035), 10, 2, 5, '09185149', NULL);
        """)

    def test_fresh_output_names_and_real_calculation(self):
        self.initialize()
        self.initialize()
        self.calculate()
        values = self.row(
            "SELECT total_heat_demand, linear_heat_density_residential FROM linear_heat_density.linear_heat_density"
        )
        self.assertEqual(list(map(Decimal, values)), [Decimal("2500"), Decimal("25")])
        self.assertEqual(
            self.row(
                "SELECT count(*) FROM information_schema.columns "
                "WHERE table_schema='linear_heat_density' AND table_name='linear_heat_density' "
                "AND column_name='linear_heat_density'"
            ),
            ["0"],
        )
        self.assertIn(
            "[kWh/(m a)]",
            self.sql(
                "SELECT col_description('linear_heat_density.linear_heat_density'::regclass, "
                "(SELECT ordinal_position::int FROM information_schema.columns "
                "WHERE table_schema='linear_heat_density' AND table_name='linear_heat_density' "
                "AND column_name='linear_heat_density_residential'))"
            ).stdout,
        )

    def test_legacy_values_relation_identity_and_dependent_view_survive_migration(self):
        self.legacy_table()
        self.sql("""
            CREATE VIEW linear_heat_density.legacy_report AS
            SELECT street_id, linear_heat_density AS old_metric
            FROM linear_heat_density.linear_heat_density;
        """)
        old_oid = self.row("SELECT 'linear_heat_density.linear_heat_density'::regclass::oid")
        self.initialize()
        self.initialize()
        self.assertEqual(self.row("SELECT 'linear_heat_density.linear_heat_density'::regclass::oid"), old_oid)
        self.assertEqual(
            self.row(
                "SELECT total_heat_demand, street_length, linear_heat_density_residential "
                "FROM linear_heat_density.linear_heat_density"
            ),
            ["10", "2", "5"],
        )
        self.assertEqual(self.row("SELECT old_metric FROM linear_heat_density.legacy_report"), ["5"])
        self.calculate()  # UPSERT must work against the renamed existing table
        self.assertEqual(
            list(
                map(
                    Decimal,
                    self.row(
                        "SELECT total_heat_demand, linear_heat_density_residential "
                        "FROM linear_heat_density.linear_heat_density"
                    ),
                )
            ),
            [Decimal("2500"), Decimal("25")],
        )
        self.assertEqual(
            Decimal(self.row("SELECT old_metric FROM linear_heat_density.legacy_report")[0]), Decimal("25")
        )

    def test_migration_waits_for_another_worker_beyond_old_three_second_delay(self):
        self.legacy_table()
        with ThreadPoolExecutor(max_workers=2) as pool:
            holder = pool.submit(
                self.sql,
                "BEGIN; SELECT pg_advisory_xact_lock(99999996); SELECT pg_sleep(4); COMMIT;",
            )
            for _ in range(30):
                if self.row(
                    "SELECT count(*) FROM pg_locks "
                    "WHERE locktype='advisory' AND objid=99999996 AND granted"
                ) == ["1"]:
                    break
                time.sleep(0.05)
            else:
                self.fail("Fixture worker did not acquire the initialization lock")
            initializer = pool.submit(self.initialize)
            for _ in range(30):
                if self.row(
                    "SELECT count(*) FROM pg_stat_activity WHERE wait_event='advisory'"
                ) == ["1"]:
                    break
                time.sleep(0.05)
            else:
                self.fail("Initializer did not wait for the active worker")
            self.assertFalse(initializer.done())
            holder.result()
            self.assertEqual(initializer.result().returncode, 0)
        self.assertEqual(self.row(
            "SELECT linear_heat_density_residential FROM linear_heat_density.linear_heat_density"
        ), ["5"])

    def test_ambiguous_dual_columns_fail_without_selecting_or_deleting_values(self):
        self.legacy_table()
        self.sql("""
            ALTER TABLE linear_heat_density.linear_heat_density
                ADD COLUMN linear_heat_density_residential NUMERIC DEFAULT 99;
        """)
        result = self.initialize(check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("contains both linear_heat_density and linear_heat_density_residential", result.stderr)
        self.assertEqual(
            self.row(
                "SELECT linear_heat_density, linear_heat_density_residential "
                "FROM linear_heat_density.linear_heat_density"
            ),
            ["5", "99"],
        )


if __name__ == "__main__":
    unittest.main()
