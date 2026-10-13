"""Heating-season boundaries and the actual internal SQL, without a DB server."""

import re
import sqlite3
import sys
import unittest
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from src import heating_season


class HeatingSeasonTest(unittest.TestCase):
    def test_disabled_and_missing_config_keep_every_hour(self):
        times = pd.date_range("2024-01-01", "2025-01-01", freq="h", inclusive="left")
        for config in (None, {}, {"mode": "disabled"}):
            with self.subTest(config=config):
                self.assertTrue(heating_season.get_heating_mask(times, None, config).all())

    def test_wrapping_window_includes_whole_boundary_days(self):
        times = pd.to_datetime(
            [
                "2023-12-31 23:00",
                "2024-01-01 00:00",
                "2024-02-29 23:00",
                "2024-04-30 23:00",
                "2024-05-01 00:00",
                "2024-09-30 23:00",
                "2024-10-01 00:00",
                "2024-12-31 23:00",
                "2025-01-01 00:00",
            ]
        )
        mask = heating_season.get_heating_mask(times, None, {"mode": "date_window"})
        self.assertEqual(mask.tolist(), [True, True, True, True, False, False, True, True, True])

    def test_non_wrapping_window_and_february_29_boundary(self):
        for year, february_end in ((2023, "02-28"), (2024, "02-29")):
            times = pd.date_range(f"{year}-02-27", f"{year}-03-02", freq="h")
            mask = heating_season.get_heating_mask(
                times,
                None,
                {
                    "mode": "date_window",
                    "start": "02-01",
                    "end": "02-29",
                },
            )
            expected = times <= pd.Timestamp(f"{year}-{february_end} 23:00")
            self.assertEqual(mask.tolist(), expected.tolist())

    def test_equal_boundaries_mean_one_whole_day(self):
        times = pd.date_range("2024-02-28", "2024-03-01", freq="h")
        mask = heating_season.get_heating_mask(
            times,
            None,
            {
                "mode": "date_window",
                "start": "02-29",
                "end": "02-29",
            },
        )
        self.assertEqual(int(mask.sum()), 24)

    def test_temperature_uses_daily_mean_not_individual_hours(self):
        times = pd.to_datetime(["2024-02-28 00:00", "2024-02-28 12:00", "2024-02-29 00:00", "2024-02-29 12:00"])
        mask = heating_season.get_heating_mask(times, [5, 25, 5, 23], {"mode": "temperature"})
        self.assertEqual(mask.tolist(), [False, False, True, True])

    def test_temperature_groups_by_year_and_weather_series(self):
        times = pd.to_datetime(["2024-01-01 00:00", "2024-01-01 12:00", "2025-01-01 00:00", "2025-01-01 12:00"])
        weather = pd.DataFrame(
            {"value": [0, 10, 20, 30, 30, 20, 10, 0], "ts_metadata_id": [1] * 4 + [2] * 4}, index=times.append(times)
        )
        masks = heating_season.get_heating_masks(weather, {"mode": "temperature", "limit_temperature": 15})
        self.assertEqual(masks["heating_enabled"].tolist(), [True, True, False, False, False, False, True, True])

    def test_temperature_uses_timestamp_timezone(self):
        times = pd.date_range("2024-03-31 23:00", periods=3, freq="h", tz="Europe/Berlin")
        mask = heating_season.get_heating_mask(times, [20, 10, 10], {"mode": "temperature"})
        self.assertEqual(mask.tolist(), [False, True, True])

    def test_empty_weather_keeps_sql_column_types_and_validates_config(self):
        weather = pd.DataFrame(columns=["value", "ts_metadata_id"])
        masks = heating_season.get_heating_masks(weather, {"mode": "temperature"})
        self.assertTrue(masks.empty)
        self.assertTrue(pd.api.types.is_datetime64_any_dtype(masks["time"]))
        self.assertTrue(pd.api.types.is_integer_dtype(masks["ts_metadata_id"]))
        self.assertTrue(pd.api.types.is_bool_dtype(masks["heating_enabled"]))
        with self.assertRaises(ValueError):
            heating_season.get_heating_masks(weather, {"mode": "unknown"})

    def test_duplicate_weather_pairs_are_rejected_before_sql_join(self):
        weather = pd.DataFrame(
            {"value": [10, 10], "ts_metadata_id": [1, 1]}, index=pd.to_datetime(["2024-01-01", "2024-01-01"])
        )
        with self.assertRaises(ValueError):
            heating_season.get_heating_masks(weather, {"mode": "date_window"})

    def test_invalid_config_or_missing_temperature_fails(self):
        times = pd.to_datetime(["2024-01-01"])
        configs = [
            {"mode": "unknown"},
            {"mode": "date_window", "start": "13-01"},
            {"mode": "date_window", "end": "02-30"},
            {"mode": "date_window", "start": "1-1"},
            {"mode": "temperature", "limit_temperature": float("inf")},
        ]
        for config in configs:
            with self.subTest(config=config), self.assertRaises(ValueError):
                heating_season.get_heating_mask(times, [10], config)
        with self.assertRaises(ValueError):
            heating_season.get_heating_mask(times, [float("nan")], {"mode": "temperature"})

    def test_result_alignment_and_summary(self):
        times = pd.to_datetime(["2024-04-30 23:00", "2024-05-01 00:00", "2024-10-01 00:00"])
        allowed = heating_season.get_heating_mask(times, None, {"mode": "date_window"}).iloc[::-1]
        frame = pd.DataFrame(
            {
                "heating:load[W]": [10.0, 99.0, 20.0],
                "cooling:load[W]": [1.0, 2.0, 3.0],
                "indoor_temperature[C]": [20.0, 20.0, 20.0],
            },
            index=times,
        )
        original = frame.copy()
        summary = {"heating:demand[Wh]": 129.0, "heating:load_max[W]": 99.0, "cooling:demand[Wh]": 6.0}
        heating_season.mask_heating_result(frame, summary, allowed)
        self.assertEqual(frame["heating:load[W]"].tolist(), [10.0, 0.0, 20.0])
        self.assertEqual(summary, {"heating:demand[Wh]": 30.0, "heating:load_max[W]": 20.0, "cooling:demand[Wh]": 6.0})
        pd.testing.assert_frame_equal(frame.drop(columns="heating:load[W]"), original.drop(columns="heating:load[W]"))

    def test_all_masked_results_and_missing_alignment(self):
        frame = pd.DataFrame(
            {"datetime": pd.to_datetime(["2024-06-01 00:00", "2024-06-01 01:00"]), "heating:load[W]": [10.0, 20.0]}
        )
        allowed = heating_season.get_heating_mask(frame["datetime"], None, {"mode": "date_window"})
        summary = {}
        heating_season.mask_heating_result(frame, summary, allowed)
        self.assertEqual(frame["heating:load[W]"].tolist(), [0.0, 0.0])
        self.assertEqual(summary, {"heating:demand[Wh]": 0.0, "heating:load_max[W]": 0.0})
        with self.assertRaises(ValueError):
            heating_season.mask_heating_result(frame, summary, allowed.iloc[:1])


class InternalSqlTest(unittest.TestCase):
    def run_sql(self, config=None):
        # Execute the SELECT from the production PostgreSQL DO/upsert script in
        # SQLite. Only the surrounding changelog/upsert needs a PostgreSQL server.
        sql = (Path(__file__).resolve().parents[1] / "sql/03_heat-demand-r.sql").read_text()
        query = "SELECT\n" + sql.split("    SELECT\n", 1)[1].split("\nON CONFLICT", 1)[0]
        query = query.replace("v_changelog_id", "1")
        times = ["2024-04-30 00:00:00", "2024-04-30 12:00:00", "2024-06-01 00:00:00", "2024-06-01 12:00:00"]
        with sqlite3.connect(":memory:") as db:
            for schema in ("opendata", "basedata", "ro_heat"):
                db.execute(f"ATTACH DATABASE ':memory:' AS {schema}")
            db.execute("CREATE TABLE ro_heat.buildings_rc (building_objectid TEXT, resistance REAL)")
            db.execute("CREATE TABLE basedata.bld2ts (bld_objectid TEXT, ts_metadata_id INTEGER)")
            db.execute("CREATE TABLE basedata.buildings (objectid TEXT, gemeindeschluessel TEXT)")
            db.execute("CREATE TABLE opendata.openmeteo_ts_metadata (id INTEGER, name TEXT)")
            db.execute("CREATE TABLE opendata.openmeteo_ts_data (time TEXT, value REAL, ts_metadata_id INTEGER)")
            db.execute("INSERT INTO opendata.openmeteo_ts_metadata VALUES (1, 'openmeteo_hourly_temperature_2m')")
            db.execute("INSERT INTO ro_heat.buildings_rc VALUES ('building', 2)")
            db.execute("INSERT INTO basedata.bld2ts VALUES ('building', 1)")
            db.execute("INSERT INTO basedata.buildings VALUES ('building', '09185149')")
            db.executemany(
                "INSERT INTO opendata.openmeteo_ts_data VALUES (?, ?, 1)",
                zip(times, [10, 10, 0, 30], strict=True),
            )
            join = ""
            temperature = "ts.value"
            if config is not None:
                weather = pd.DataFrame({"value": [10, 10, 0, 30], "ts_metadata_id": 1}, index=pd.to_datetime(times))
                masks = heating_season.get_heating_masks(weather, config)
                db.execute("CREATE TABLE ro_heat.season (time TEXT, ts_metadata_id INTEGER, heating_enabled BOOLEAN)")
                db.executemany(
                    "INSERT INTO ro_heat.season VALUES (?, ?, ?)",
                    [
                        (str(row.time), row.ts_metadata_id, int(row.heating_enabled))
                        for row in masks.itertuples(index=False)
                    ],
                )
                join = (
                    "JOIN ro_heat.season AS season ON season.ts_metadat"
                    "a_id = ts.ts_metadata_id AND season.time = ts.time"
                )
                temperature = "CASE WHEN season.heating_enabled THEN ts.value ELSE 20 END"
            query = query.format(
                output_schema="ro_heat",
                heating_season_join=join,
                heating_temperature=temperature,
                temp_in=20,
                start_time="2024-01-01",
                end_time="2025-01-01",
                ags="09185149",
                output_decimal_places=2,
                basedata_schema="basedata",
                opendata_schema="opendata",
            )
            return db.execute(re.sub(r"::numeric\b", "", query)).fetchall()

    def test_disabled_preserves_original_demand(self):
        self.assertEqual(self.run_sql(), [("building", 0.020, 10.0, 1)])

    def test_date_mask_applies_to_annual_demand_and_peak(self):
        self.assertEqual(self.run_sql({"mode": "date_window"}), [("building", 0.010, 5.0, 1)])

    def test_temperature_uses_all_weather_hours_before_sql_cold_hour_filter(self):
        self.assertEqual(self.run_sql({"mode": "temperature"}), [("building", 0.010, 5.0, 1)])

    def test_all_disabled_hours_keep_a_zero_demand_row(self):
        self.assertEqual(self.run_sql({"mode": "temperature", "limit_temperature": -5}), [("building", 0.0, 0.0, 1)])


if __name__ == "__main__":
    unittest.main()
