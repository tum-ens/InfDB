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

    def test_internal_1r0c_sql_preaggregation_matches_exact_formula_and_zero_rerun(self):
        import importlib.util

        hs_spec = importlib.util.spec_from_file_location(
            "ro_heat_heating_season_test", TOOLS / "ro-heat/src/heating_season.py"
        )
        assert hs_spec is not None and hs_spec.loader is not None
        heating_season = importlib.util.module_from_spec(hs_spec)
        hs_spec.loader.exec_module(heating_season)

        weather_schema = "ro_heat_test_opendata"
        self.addCleanup(lambda: self.sql(f"DROP SCHEMA IF EXISTS {weather_schema} CASCADE"))
        self.init_ro_heat("1R0C_internal")
        self.sql(f"""
            INSERT INTO public.changelog DEFAULT VALUES;
            DROP SCHEMA IF EXISTS {weather_schema} CASCADE;
            CREATE SCHEMA {weather_schema};
            CREATE TABLE {weather_schema}.openmeteo_ts_metadata (id INT PRIMARY KEY, name TEXT);
            CREATE TABLE {weather_schema}.openmeteo_ts_data (
                ts_metadata_id INT, time TIMESTAMP, value DOUBLE PRECISION
            );
            CREATE TABLE basedata.bld2ts (bld_objectid TEXT, ts_metadata_id INT);
            INSERT INTO basedata.buildings (objectid, gemeindeschluessel)
                VALUES
                    ('b1', '{AGS}'),
                    ('b2', '{AGS}'),
                    ('b_neg', '{AGS}'),
                    ('b_null_r', '{AGS}'),
                    ('b_zero_r_warm', '{AGS}'),
                    ('b_warm', '{AGS}'),
                    ('b_multi', '{AGS}'),
                    ('b_no_weather', '{AGS}'),
                    ('b_other', '99999999');
            INSERT INTO ro_heat.buildings_rc (building_objectid, resistance, capacitance, changelog_id)
                VALUES
                    ('b1', 0.002, 1e6, 1),
                    ('b2', 0.004, 1e6, 1),
                    ('b_neg', -0.002, 1e6, 1),
                    ('b_null_r', NULL, 1e6, 1),
                    ('b_zero_r_warm', 0.0, 1e6, 1),
                    ('b_warm', 0.002, 1e6, 1),
                    ('b_multi', 0.002, 1e6, 1),
                    ('b_no_weather', 0.002, 1e6, 1),
                    ('b_other', 0.002, 1e6, 1);
            INSERT INTO {weather_schema}.openmeteo_ts_metadata VALUES
                (1, 'openmeteo_hourly_temperature_2m'),
                (2, 'openmeteo_hourly_temperature_2m'),
                (3, 'openmeteo_hourly_wind_speed_10m'),
                (4, 'openmeteo_hourly_temperature_2m'),
                (5, 'openmeteo_hourly_temperature_2m');
            INSERT INTO basedata.bld2ts VALUES
                ('b1', 1), ('b1', 3),
                ('b2', 1),
                ('b_neg', 1),
                ('b_null_r', 1),
                ('b_zero_r_warm', 2),
                ('b_warm', 2),
                ('b_multi', 1), ('b_multi', 1), ('b_multi', 4),
                ('b_no_weather', 5),
                ('b_other', 1);
            INSERT INTO {weather_schema}.openmeteo_ts_data VALUES
                (1, '2023-01-01 00:00:00', 10.0),
                (1, '2023-01-01 01:00:00', 5.0),
                (1, '2023-01-01 02:00:00', 22.0),
                (1, '2023-01-01 03:00:00', NULL),
                (1, '2023-07-15 00:00:00', 2.0),
                (1, '2024-01-01 00:00:00', -10.0),
                (2, '2023-01-01 00:00:00', 25.0),
                (2, '2023-01-01 01:00:00', NULL),
                (3, '2023-01-01 00:00:00', -50.0),
                (4, '2023-11-01 00:00:00', 0.0),
                (5, '2022-12-31 23:00:00', -5.0);
            INSERT INTO ro_heat.annual_heating_demand (building_objectid, "heating:demand[kWh]", pmax, changelog_id)
                VALUES
                    ('b_warm', 999.0, 999.0, 1),
                    ('b_no_weather', 123.0, 456.0, 1);
        """)
        self.run_file(
            TOOLS / "ro-heat/sql/03_heat-demand-r.sql",
            tool_name="ro-heat",
            ags=AGS,
            process_id=1,
            output_schema="ro_heat",
            input_schema="basedata",
            opendata_schema=weather_schema,
            temp_in=20.0,
            heating_season=heating_season.sql_condition((1001, 430), "ts.time"),
            start_time="2023-01-01",
            end_time="2024-01-01",
        )
        rows = {
            r[0]: (r[1], r[2], r[3])
            for r in self.rows(
                'SELECT building_objectid, "heating:demand[kWh]", pmax, changelog_id FROM ro_heat.annual_heating_demand'
            )
        }
        # Cell 1 (winter only, NULL & end_time excluded): deltas = 10, 15 -> sum=25, max=15, min=10
        # Cell 4 (Nov 1): delta = 20 -> sum=20, max=20
        self.assertEqual(
            set(rows.keys()),
            {"b1", "b2", "b_neg", "b_null_r", "b_zero_r_warm", "b_warm", "b_multi", "b_no_weather"},
        )
        self.assertAlmostEqual(rows["b1"][0], 12.5)
        self.assertAlmostEqual(rows["b1"][1], 7500.0)
        self.assertEqual(rows["b1"][2], 2)
        self.assertAlmostEqual(rows["b2"][0], 6.25)
        self.assertAlmostEqual(rows["b2"][1], 3750.0)
        # Negative R: max(delta / R) = min(delta) / R = 10 / -0.002 = -5000 W
        self.assertAlmostEqual(rows["b_neg"][0], -12.5)
        self.assertAlmostEqual(rows["b_neg"][1], -5000.0)
        self.assertEqual(rows["b_null_r"][:2], (0.0, 0.0))
        self.assertEqual(rows["b_zero_r_warm"][:2], (0.0, 0.0))
        # b_warm overwritten to 0 and changelog_id advanced from 1 -> 2
        self.assertEqual(rows["b_warm"], (0.0, 0.0, 2))
        # b_multi: 2x cell 1 (sum=50) + 1x cell 4 (sum=20) -> 70/0.002/1000=35.0, pmax=20/0.002=10000
        self.assertAlmostEqual(rows["b_multi"][0], 35.0)
        self.assertAlmostEqual(rows["b_multi"][1], 10000.0)
        # b_no_weather: no rows in [start, end) -> untouched (matches legacy inner-join semantics)
        self.assertEqual(rows["b_no_weather"], (123.0, 456.0, 1))


if __name__ == "__main__":
    unittest.main()
