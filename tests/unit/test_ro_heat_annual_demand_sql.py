"""EnTiSe methods also write annual_heating_demand, so linear-heat-density works with 1R0C and 1R1C (#172).

Runs the actual ro-heat and linear-heat-density SQL against a disposable PostGIS database, for example
``docker run -d --name pg-test -e POSTGRES_PASSWORD=postgres -p 127.0.0.1:55443:5432 postgis/postgis:16-3.4`` and
``INFDB_TEST_POSTGIS_DSN=postgresql://postgres:postgres@127.0.0.1:55443/postgres``. The test drops and recreates the
schemas ro_heat, basedata, linear_heat_density and the table public.changelog.
"""

import os
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parents[2] / "tools"
DSN = os.environ.get("INFDB_TEST_POSTGIS_DSN")
AGS = "09185149"


@unittest.skipUnless(DSN, "set INFDB_TEST_POSTGIS_DSN to a disposable PostGIS database")
class AnnualHeatingDemandSqlTest(unittest.TestCase):
    def setUp(self):
        import psycopg

        self.connection = psycopg.connect(DSN, autocommit=True)
        self.addCleanup(self.connection.close)
        self.sql("""
            CREATE EXTENSION IF NOT EXISTS postgis;
            DROP SCHEMA IF EXISTS ro_heat, basedata, linear_heat_density CASCADE;
            DROP TABLE IF EXISTS public.changelog CASCADE;
            CREATE TABLE public.changelog (id BIGSERIAL PRIMARY KEY);
            CREATE OR REPLACE FUNCTION public.fn_begin_changelog(text, text, text, text, text) RETURNS BIGINT
                LANGUAGE SQL AS 'INSERT INTO public.changelog DEFAULT VALUES RETURNING id';
            CREATE SCHEMA basedata;
            CREATE TABLE basedata.buildings (
                objectid TEXT PRIMARY KEY, id TEXT, feature_id TEXT, height DOUBLE PRECISION, building_use TEXT,
                building_use_id TEXT, occupants BIGINT, households BIGINT, postcode BIGINT, address_street_id TEXT,
                street TEXT, house_number TEXT, gemeindeschluessel TEXT, centroid GEOMETRY, geom GEOMETRY,
                assigned_way_id TEXT
            );
            CREATE TABLE basedata.ways_per_junction (
                id TEXT PRIMARY KEY, geom GEOMETRY, length_geo DOUBLE PRECISION, ags TEXT, klasse TEXT
            );
        """)

    def sql(self, query):
        return self.connection.execute(query)

    def rows(self, query):
        return self.sql(query).fetchall()

    def run_file(self, path, **params):
        self.sql(path.read_text().format(**params))

    def init_ro_heat(self, method):
        self.run_file(
            TOOLS / "ro-heat/sql/00_initialization.sql",
            output_schema="ro_heat",
            input_schema="basedata",
            method=method,
        )

    def publish_entise_summary(self, values):
        self.sql(f"""
            CREATE TABLE ro_heat.temp_entise_summary_{AGS} (LIKE ro_heat.entise_summary);
            INSERT INTO ro_heat.temp_entise_summary_{AGS} VALUES {values};
        """)
        self.run_file(
            TOOLS / "ro-heat/sql/upsert_entise_summary.sql",
            output_schema="ro_heat",
            ags=AGS,
            tool_name="ro-heat",
            process_id=1,
        )

    def run_linear_heat_density(self):
        params = dict(
            output_schema="linear_heat_density",
            output_table="linear_heat_density",
            ags=AGS,
            tool_name="linear-heat-density",
            process_id=1,
            streets_id_expr="s.id::text",
            streets_geom="geom",
            streets_schema="basedata",
            streets_table="ways_per_junction",
            buildings_to_streets_schema="basedata",
            buildings_to_streets_table="buildings",
            buildings_to_streets_building_id_column="objectid",
            buildings_to_streets_ways_id_column="assigned_way_id",
            heat_demand_schema="ro_heat",
            heat_demand_table="annual_heating_demand",
            heat_demand_id_expr="h.building_objectid::text",
            heat_demand_column='"heating:demand[kWh]"',
        )
        for name in ("00_initialization.sql", "01_calc_linear_heat_density.sql"):
            self.run_file(TOOLS / "linear-heat-density/sql" / name, **params)

    def test_entise_summary_feeds_linear_heat_density_in_kwh(self):
        self.init_ro_heat("1R1C")
        self.init_ro_heat("1R1C")  # repeated initialization keeps everything
        self.publish_entise_summary("('a', 2000000, 1500, 50, 20), ('b', 500000, 700, 0, 0)")

        self.assertEqual(
            self.rows(
                'SELECT building_objectid, "heating:demand[kWh]", pmax, changelog_id IS NOT NULL '
                "FROM ro_heat.annual_heating_demand ORDER BY 1"
            ),
            [("a", 2000.0, 1500.0, True), ("b", 500.0, 700.0, True)],
        )
        # The native EnTiSe summary stays in Wh/W.
        self.assertEqual(
            self.rows('SELECT "heating:demand[Wh]" FROM ro_heat.entise_summary ORDER BY building_objectid'),
            [(2000000.0,), (500000.0,)],
        )
        self.assertEqual(self.rows(f"SELECT to_regclass('ro_heat.temp_entise_summary_{AGS}')"), [(None,)])

        self.sql(f"""
            INSERT INTO basedata.buildings (objectid, assigned_way_id, gemeindeschluessel)
                VALUES ('a', 'road', '{AGS}'), ('b', 'road', '{AGS}');
            INSERT INTO basedata.ways_per_junction
                VALUES ('road', ST_GeomFromText('LINESTRING(0 0, 100 0)', 3035), 100, '{AGS}', 'street');
        """)
        self.run_linear_heat_density()
        self.assertEqual(
            self.rows("SELECT total_heat_demand, linear_heat_density FROM linear_heat_density.linear_heat_density"),
            [(2500, 25)],
        )

    def test_existing_entise_schema_gains_the_annual_table(self):
        self.sql("""
            CREATE SCHEMA ro_heat;
            CREATE TABLE ro_heat.entise_summary (
                building_objectid TEXT PRIMARY KEY, "heating:demand[Wh]" DOUBLE PRECISION,
                "heating:load_max[W]" DOUBLE PRECISION, "cooling:demand[Wh]" DOUBLE PRECISION,
                "cooling:load_max[W]" DOUBLE PRECISION
            );
            INSERT INTO ro_heat.entise_summary VALUES ('old', 2000000, 1500, 50, 20);
        """)
        self.init_ro_heat("1R1C")
        self.assertEqual(self.rows("SELECT count(*) FROM ro_heat.annual_heating_demand"), [(0,)])
        self.publish_entise_summary("('old', 3000000, 1700, 0, 0)")
        self.assertEqual(
            self.rows('SELECT "heating:demand[kWh]", pmax FROM ro_heat.annual_heating_demand'), [(3000.0, 1700.0)]
        )

    def test_switching_from_entise_to_internal_creates_the_debug_view(self):
        self.init_ro_heat("1R1C")
        self.publish_entise_summary("('a', 2000000, 1500, 50, 20)")
        self.init_ro_heat("1R0C_internal")
        self.assertEqual(self.rows("SELECT to_regclass('ro_heat.debug_demand') IS NOT NULL"), [(True,)])
        self.assertEqual(self.rows("SELECT count(*) FROM ro_heat.annual_heating_demand"), [(1,)])

    def test_internal_method_initializes_as_before(self):
        self.init_ro_heat("1R0C_internal")
        tables = ("buildings_refurbished_status", "buildings_rc", "annual_heating_demand", "debug_demand")
        for name in tables:
            self.assertEqual(self.rows(f"SELECT to_regclass('ro_heat.{name}') IS NOT NULL"), [(True,)], name)
        self.assertEqual(self.rows("SELECT to_regclass('ro_heat.entise_summary')"), [(None,)])


if __name__ == "__main__":
    unittest.main()
