"""Run the actual ro-heat and LHD SQL in an isolated, disposable PostGIS DB.

Opt in with INFDB_SQL_TEST_IMAGE=postgis/postgis:17-3.5. No host port,
network, persistent database volume or existing database connection is used.
"""

import json
import os
import subprocess
import time
import unittest
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
IMAGE = os.environ.get("INFDB_SQL_TEST_IMAGE")


@unittest.skipUnless(IMAGE, "Set INFDB_SQL_TEST_IMAGE to a locally available PostGIS image")
class EntiseLinearHeatDensitySqlTests(unittest.TestCase):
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

    def init_heat(self, method="1R1C"):
        self.sql(
            (ROOT / "ro-heat/sql/00_initialization.sql")
            .read_text()
            .format(
                output_schema="ro_heat",
                method=method,
            )
        )

    def publish(self, values):
        self.sql(
            """
            CREATE TABLE ro_heat.temp_entise_summary_09185149
            (LIKE ro_heat.entise_summary INCLUDING ALL);
            INSERT INTO ro_heat.temp_entise_summary_09185149 VALUES
        """
            + values
            + ";"
        )
        return self.sql(
            (ROOT / "ro-heat/sql/upsert_entise_summary.sql")
            .read_text()
            .format(
                output_schema="ro_heat",
                ags="09185149",
                tool_name="ro-heat",
                process_id=123,
                output_decimal_places=2,
            ),
            check=False,
        )

    def row(self, query):
        return self.sql(query).stdout.strip().split("|")

    def test_fresh_entise_output_feeds_actual_lhd_query_in_kwh(self):
        self.init_heat()
        self.init_heat()  # repeat initialization must preserve the interface
        result = self.publish("('a', 2000000, 1500, 50, 20), ('b', 500000, 700, 0, 0)")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            self.row(
                "SELECT \"heating:demand[kWh]\", pmax FROM ro_heat.annual_heating_demand WHERE building_objectid='a'"
            ),
            ["2000", "1500"],
        )
        self.assertEqual(
            self.row("SELECT \"heating:demand[Wh]\" FROM ro_heat.entise_summary WHERE building_objectid='a'"),
            ["2000000"],
        )
        self.sql("""
            INSERT INTO basedata.buildings (objectid, assigned_way_id, gemeindeschluessel)
            VALUES ('a', 'road', '09185149'), ('b', 'road', '09185149');
            INSERT INTO basedata.ways_per_junction VALUES
            ('road', ST_GeomFromText('LINESTRING(0 0,100 0)', 3035), 100, '09185149', 'street');
        """)
        params = dict(
            output_schema="linear_heat_density",
            output_table="linear_heat_density",
            output_decimal_places=2,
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
        for filename in ("00_initialization.sql", "01_calc_linear_heat_density.sql"):
            self.sql((ROOT / "linear-heat-density/sql" / filename).read_text().format(**params))
        result = json.loads(
            self.row("SELECT row_to_json(lhd) FROM linear_heat_density.linear_heat_density AS lhd")[0],
            parse_float=Decimal,
        )
        # #138 renames the measurement column; support either integration order.
        density_column = (
            "linear_heat_density_residential" if "linear_heat_density_residential" in result else "linear_heat_density"
        )
        self.assertEqual(
            [Decimal(result["total_heat_demand"]), Decimal(result[density_column])],
            [Decimal("2500"), Decimal("25")],
        )

    def test_existing_entise_schema_is_upgraded_without_changing_native_data(self):
        self.sql("""
            CREATE SCHEMA ro_heat;
            CREATE TABLE ro_heat.entise_summary (
                building_objectid TEXT PRIMARY KEY, "heating:demand[Wh]" DOUBLE PRECISION,
                "heating:load_max[W]" DOUBLE PRECISION, "cooling:demand[Wh]" DOUBLE PRECISION,
                "cooling:load_max[W]" DOUBLE PRECISION
            );
            INSERT INTO ro_heat.entise_summary VALUES ('old', 2000000, 1500, 50, 20);
        """)
        self.init_heat()
        self.assertEqual(self.row("SELECT count(*) FROM ro_heat.annual_heating_demand"), ["0"])
        self.assertEqual(self.row('SELECT "heating:demand[Wh]" FROM ro_heat.entise_summary'), ["2000000"])
        result = self.publish("('old', 3000000, 1700, 0, 0)")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            self.row('SELECT "heating:demand[kWh]", pmax FROM ro_heat.annual_heating_demand'), ["3000", "1700"]
        )

    def test_method_switch_replaces_existing_internal_result_including_zero_demand(self):
        self.init_heat("1R0C_internal")
        self.sql(
            "INSERT INTO ro_heat.annual_heating_demand VALUES ('old', 999, 888, NULL), ('outside', 123, 456, NULL);"
        )
        self.init_heat("1R1C")
        self.assertEqual(self.publish("('old', 0, 0, 0, 0)").returncode, 0)
        self.assertEqual(
            self.row(
                'SELECT "heating:demand[kWh]", pmax, (changelog_id IS NOT NULL) '
                "FROM ro_heat.annual_heating_demand WHERE building_objectid='old'"
            ),
            ["0", "0", "t"],
        )
        self.assertEqual(
            self.row(
                'SELECT "heating:demand[kWh]", pmax FROM ro_heat.annual_heating_demand '
                "WHERE building_objectid='outside'"
            ),
            ["123", "456"],
        )
        self.init_heat("1R0C_internal")
        self.assertEqual(self.row("SELECT to_regclass('ro_heat.debug_demand') IS NOT NULL"), ["t"])

    def test_switch_from_fresh_entise_to_internal_creates_debug_view(self):
        self.init_heat("1R1C")
        self.assertEqual(self.publish("('a', 2000000, 1500, 50, 20)").returncode, 0)
        self.init_heat("1R0C_internal")
        self.assertEqual(self.row("SELECT to_regclass('ro_heat.debug_demand') IS NOT NULL"), ["t"])
        self.assertEqual(
            self.row('SELECT "heating:demand[kWh]", pmax FROM ro_heat.annual_heating_demand'),
            ["2000", "1500"],
        )

    def test_annual_failure_rolls_back_native_summary_and_keeps_staging_table(self):
        self.init_heat()
        self.assertEqual(self.publish("('a', 2000000, 1500, 50, 20)").returncode, 0)
        self.sql(
            "ALTER TABLE ro_heat.annual_heating_demand ADD CONSTRAINT fixture_limit "
            'CHECK ("heating:demand[kWh]" < 2500);'
        )
        result = self.publish("('a', 3000000, 1700, 0, 0)")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.row('SELECT "heating:demand[Wh]" FROM ro_heat.entise_summary'), ["2000000"])
        self.assertEqual(self.row('SELECT "heating:demand[kWh]" FROM ro_heat.annual_heating_demand'), ["2000"])
        self.assertEqual(self.row("SELECT to_regclass('ro_heat.temp_entise_summary_09185149') IS NOT NULL"), ["t"])


class EntiseLinearHeatDensityResultTests(unittest.TestCase):
    """Check the integration test's result reader offline for both LHD schemas."""

    def check_result(self, density_column, density=25):
        result = {"total_heat_demand": 2500, density_column: density}

        def row(query):
            if "FROM ro_heat.annual_heating_demand" in query:
                return ["2000", "1500"]
            if "FROM ro_heat.entise_summary" in query:
                return ["2000000"]
            projection = query.partition(" FROM ")[0].removeprefix("SELECT ")
            if projection == "row_to_json(lhd)":
                return [json.dumps(result)]
            # A direct SELECT must fail if it names a column absent from the schema.
            return [str(result[column]) for column in projection.split(", ")]

        case = EntiseLinearHeatDensitySqlTests("test_fresh_entise_output_feeds_actual_lhd_query_in_kwh")
        with (
            patch.object(case, "init_heat"),
            patch.object(case, "publish", return_value=SimpleNamespace(returncode=0, stderr="")),
            patch.object(case, "sql"),
            patch.object(case, "row", side_effect=row),
        ):
            case.test_fresh_entise_output_feeds_actual_lhd_query_in_kwh()

    def test_legacy_lhd_result(self):
        self.check_result("linear_heat_density")

    def test_residential_lhd_result(self):
        self.check_result("linear_heat_density_residential")

    def test_incorrect_stored_residential_density_is_rejected(self):
        with self.assertRaises(AssertionError):
            self.check_result("linear_heat_density_residential", density=99)


if __name__ == "__main__":
    unittest.main()
