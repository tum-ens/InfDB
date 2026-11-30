"""The heating season from the ro-heat config limits heating in SQL and EnTiSe results; no season, no change (#156)."""

import os
import sys
import unittest
from pathlib import Path

import pandas as pd
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_ro_heat_tabula_units import load_ro_heat  # noqa: E402

(heating_season,) = load_ro_heat("heating_season")

CONFIG = Path(__file__).resolve().parents[2] / "tools/ro-heat/configs/config-ro-heat.yml"
HOURS_2023 = pd.date_range("2023-01-01", "2023-12-31 23:00", freq="h", tz="UTC")
HEATING_DAYS_OCT_TO_APR = 120 + 92  # Jan to Apr plus Oct to Dec 2023


def config_season():
    settings = yaml.safe_load(CONFIG.read_text())["ro-heat"]["data"]["input"]
    return heating_season.parse_season(settings.get("heating_season_start"), settings.get("heating_season_end"))


def entise_result(hours):
    frame = pd.DataFrame(
        {"indoor_temperature[C]": 20.0, "heating:load[W]": 100, "cooling:load[W]": 7},
        index=pd.DatetimeIndex(hours, name="datetime"),
    )
    summary = {
        "heating:demand[Wh]": 100 * len(hours),
        "heating:load_max[W]": 100,
        "cooling:demand[Wh]": 7 * len(hours),
        "cooling:load_max[W]": 7,
    }
    return {"id": 1, "summary": summary, "timeseries": {"hvac": frame}}


class HeatingSeasonTest(unittest.TestCase):
    def test_config_season_covers_whole_boundary_days(self):
        season = config_season()
        self.assertEqual(season, (1001, 430))
        allowed = pd.Series(heating_season.in_season(HOURS_2023, season), index=HOURS_2023)
        self.assertTrue(allowed["2023-04-30 23:00"])
        self.assertFalse(allowed["2023-05-01 00:00"])
        self.assertFalse(allowed["2023-09-30 23:00"])
        self.assertTrue(allowed["2023-10-01 00:00"])
        self.assertEqual(allowed.sum(), HEATING_DAYS_OCT_TO_APR * 24)

    def test_calendar_days_are_taken_in_utc(self):
        local = pd.DatetimeIndex(["2023-10-01 00:30", "2023-10-01 02:30"]).tz_localize("Europe/Berlin")
        self.assertEqual(heating_season.in_season(local, (1001, 430)).tolist(), [False, True])

    def test_season_within_one_year(self):
        allowed = heating_season.in_season(HOURS_2023, heating_season.parse_season("03-01", "03-31"))
        self.assertEqual(allowed.sum(), 31 * 24)

    def test_invalid_or_half_configured_season_is_rejected(self):
        for start, end in [("10-01", None), (None, "04-30"), ("1-10", "04-30"), ("10-01", "13-01"), (1001, "04-30")]:
            with self.subTest(start=start, end=end), self.assertRaises(ValueError):
                heating_season.parse_season(start, end)

    def test_entise_heating_is_zero_outside_the_season(self):
        result = heating_season.mask_heating(entise_result(HOURS_2023), config_season())
        frame, summary = result["timeseries"]["hvac"], result["summary"]
        self.assertEqual(frame.loc["2023-07-01", "heating:load[W]"].sum(), 0)
        self.assertEqual(frame.loc["2023-01-01", "heating:load[W]"].sum(), 24 * 100)
        self.assertEqual(summary["heating:demand[Wh]"], HEATING_DAYS_OCT_TO_APR * 24 * 100)
        self.assertEqual(summary["heating:load_max[W]"], 100)
        # Cooling and indoor temperature stay as simulated.
        self.assertEqual(summary["cooling:demand[Wh]"], 7 * len(HOURS_2023))
        self.assertTrue((frame["cooling:load[W]"] == 7).all())
        self.assertTrue((frame["indoor_temperature[C]"] == 20.0).all())

    def test_without_season_nothing_changes(self):
        season = heating_season.parse_season(None, None)
        self.assertIsNone(season)
        self.assertTrue(heating_season.in_season(HOURS_2023, season).all())
        self.assertEqual(heating_season.sql_condition(season, "ts.time"), "TRUE")
        expected = entise_result(HOURS_2023)
        result = heating_season.mask_heating(entise_result(HOURS_2023), season)
        self.assertEqual(result["summary"], expected["summary"])
        pd.testing.assert_frame_equal(result["timeseries"]["hvac"], expected["timeseries"]["hvac"])


@unittest.skipUnless(os.environ.get("INFDB_TEST_POSTGIS_DSN"), "set INFDB_TEST_POSTGIS_DSN to a disposable PostgreSQL")
class HeatingSeasonSqlTest(unittest.TestCase):
    """The SQL predicate used in 03_heat-demand-r.sql selects the same hours as the Python mask."""

    def count_sql(self, season):
        import psycopg

        condition = heating_season.sql_condition(season, "ts.time")
        with psycopg.connect(os.environ["INFDB_TEST_POSTGIS_DSN"]) as connection:
            # A non-UTC session must not shift the calendar days.
            connection.execute("SET TIME ZONE 'Europe/Berlin'")
            row = connection.execute(
                "SELECT count(*) FROM generate_series("
                "'2023-01-01 00:00+00'::timestamptz, '2023-12-31 23:00+00'::timestamptz, '1 hour') AS ts(time) "
                f"WHERE {condition}"
            ).fetchone()
        assert row is not None
        return row[0]

    def test_sql_matches_python_mask(self):
        for season in [None, config_season(), (301, 331), (1231, 101)]:
            with self.subTest(season=season):
                self.assertEqual(self.count_sql(season), heating_season.in_season(HOURS_2023, season).sum())


@unittest.skipUnless(os.environ.get("INFDB_TEST_POSTGIS_DSN"), "set INFDB_TEST_POSTGIS_DSN to a disposable PostGIS")
class HeatDemandSqlTest(unittest.TestCase):
    """03_heat-demand-r.sql sums only heating hours and overwrites buildings that have none in the season."""

    def setUp(self):
        from postgis_scratch import connect, execute, run_sql_file, scratch_database

        database = scratch_database()
        self.addCleanup(database.__exit__, None, None, None)
        self.conn = connect(database.__enter__())
        self.addCleanup(self.conn.close)
        execute(
            self.conn,
            """
            CREATE SCHEMA basedata; CREATE SCHEMA opendata;
            CREATE TABLE basedata.buildings (id INTEGER, objectid TEXT, feature_id TEXT, gemeindeschluessel TEXT,
                building_use TEXT, building_use_id TEXT, height DOUBLE PRECISION, households INTEGER,
                occupants INTEGER, postcode TEXT, street TEXT, house_number TEXT, address_street_id TEXT,
                centroid GEOMETRY, geom GEOMETRY);
            CREATE TABLE basedata.bld2ts (bld_objectid TEXT, ts_metadata_id INTEGER);
            CREATE TABLE opendata.openmeteo_ts_metadata (id INTEGER, name TEXT);
            CREATE TABLE opendata.openmeteo_ts_data (ts_metadata_id INTEGER, time TIMESTAMPTZ, value DOUBLE PRECISION);
            INSERT INTO basedata.buildings (objectid, gemeindeschluessel) VALUES ('b1', '09185149');
            INSERT INTO basedata.bld2ts VALUES ('b1', 1);
            INSERT INTO opendata.openmeteo_ts_metadata VALUES (1, 'openmeteo_hourly_temperature_2m');
            -- January: one heating hour (10 C) and one warm hour; July: one cold hour (5 C)
            INSERT INTO opendata.openmeteo_ts_data VALUES
                (1, '2023-01-10 06:00+00', 10), (1, '2023-01-10 14:00+00', 25), (1, '2023-07-10 03:00+00', 5);
            """,
        )
        run_sql_file(
            self.conn,
            "tools/ro-heat/sql/00_initialization.sql",
            output_schema="ro_heat",
            input_schema="basedata",
            method="1R0C_internal",
        )
        execute(self.conn, "INSERT INTO ro_heat.buildings_rc (building_objectid, resistance) VALUES ('b1', 0.01)")
        self.run_sql = lambda season: run_sql_file(
            self.conn,
            "tools/ro-heat/sql/03_heat-demand-r.sql",
            output_schema="ro_heat",
            input_schema="basedata",
            opendata_schema="opendata",
            ags="09185149",
            start_time="2023-01-01",
            end_time="2024-01-01",
            temp_in=20,
            heating_season=heating_season.sql_condition(season, "ts.time"),
            tool_name="ro-heat",
            process_id=1,
        )

    def result(self):
        from postgis_scratch import query

        return query(self.conn, 'SELECT "heating:demand[kWh]", pmax FROM ro_heat.annual_heating_demand')

    def test_only_heating_hours_in_the_season_count(self):
        # Without a season: (20 - 10) + (20 - 5) = 25 K h / 0.01 K/W / 1000 = 2.5 kWh, peak 15 K / 0.01 = 1500 W.
        self.run_sql(None)
        self.assertEqual(self.result(), [(2.5, 1500.0)])
        self.run_sql(config_season())  # October to April: the July hour drops out
        self.assertEqual(self.result(), [(1.0, 1000.0)])

    def test_a_season_without_heating_hours_overwrites_the_previous_result(self):
        self.run_sql(None)
        self.run_sql((601, 630))  # June only: no hour of this building
        self.assertEqual(self.result(), [(0.0, 0.0)])


if __name__ == "__main__":
    unittest.main()
