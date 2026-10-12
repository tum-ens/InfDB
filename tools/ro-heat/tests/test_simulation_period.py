"""Validate the actual weather query's full-year coverage, including leap years."""

import sqlite3
import sys
import unittest
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from src import timedata


class SimulationPeriodTest(unittest.TestCase):
    def check_year(self, year, hours):
        start, end = timedata.get_simulation_period(str(year))
        timestamps = pd.date_range(start, end, freq="h", inclusive="left")
        with sqlite3.connect(":memory:") as db:
            db.execute("ATTACH DATABASE ':memory:' AS opendata")
            db.execute("ATTACH DATABASE ':memory:' AS basedata")
            db.execute("CREATE TABLE opendata.openmeteo_ts_data (time TEXT, value REAL, ts_metadata_id INTEGER)")
            db.execute("CREATE TABLE basedata.bld2ts (bld_objectid TEXT, ts_metadata_id INTEGER)")
            db.execute("CREATE TABLE basedata.buildings (objectid TEXT, gemeindeschluessel TEXT)")
            db.execute("INSERT INTO basedata.bld2ts VALUES ('building', 1)")
            db.execute("INSERT INTO basedata.buildings VALUES ('building', '09185149')")
            all_times = list(timestamps) + [pd.Timestamp(start) - pd.Timedelta(hours=1), pd.Timestamp(end)]
            db.executemany("INSERT INTO opendata.openmeteo_ts_data VALUES (?, 10, 1)",
                           [(str(t),) for t in all_times])
            result = timedata.get_all_timeseries_data(db, pd.Timestamp(start), pd.Timestamp(end), "09185149")
            self.assertEqual(len(result), hours)
            observed = set(pd.to_datetime(result.index))
            self.assertEqual(observed, set(timestamps))
            self.assertIn(pd.Timestamp(f"{year}-12-31 23:00:00"), observed)
            self.assertNotIn(pd.Timestamp(end), observed)
            # Reproduce the old endpoint against the same data/query.
            old = timedata.get_all_timeseries_data(db, pd.Timestamp(start),
                                                   pd.Timestamp(f"{year}-12-31"), "09185149")
            self.assertEqual(len(old), hours - 24)

    def test_regular_year(self):
        self.check_year(2025, 8760)

    def test_leap_year(self):
        self.check_year(2024, 8784)


if __name__ == "__main__":
    unittest.main()
