"""Weather contracts for solar gains, without a database or network."""

import sys
import unittest
from pathlib import Path
from unittest.mock import patch

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from src import timedata, window_weather


def weather_rows(start, end, weather_id=7):
    times = pd.date_range(start, end, freq="h", inclusive="left", tz="UTC")
    return pd.DataFrame(
        [
            [weather_id, variable, time, value, 50.0, 6.0]
            for variable, value in zip(window_weather.WEATHER_COLUMNS, [0.0, 300.0, 80.0, 500.0], strict=True)
            for time in times
        ],
        columns=["weather_id", "variable", "time", "value", "latitude", "longitude"],
    )


class WindowWeatherTest(unittest.TestCase):
    def setUp(self):
        self.start = "2023-02-01 09:00"
        self.end = "2023-02-01 17:00"
        self.rows = weather_rows(self.start, self.end)
        self.mapping = pd.DataFrame({"bld_objectid": ["a", "b"], "ts_metadata_id": [7, 7]})

    def prepare(self, rows=None, mapping=None):
        return window_weather.prepare_weather(
            self.rows if rows is None else rows,
            self.mapping if mapping is None else mapping,
            ["a", "b"],
            self.start,
            self.end,
        )

    def test_variables_are_pivoted_once_per_location_in_utc(self):
        objects, data = self.prepare(self.rows.sample(frac=1, random_state=3))
        self.assertEqual(objects["weather"].tolist(), [7, 7])
        self.assertEqual(list(data), [7])
        self.assertEqual(list(data[7].columns), ["datetime", *window_weather.WEATHER_COLUMNS.values()])
        self.assertEqual(str(data[7]["datetime"].dt.tz), "UTC")
        self.assertEqual(data[7]["global_horizontal_irradiance[W m-2]"].tolist(), [300.0] * 8)
        self.assertEqual(objects["latitude[degree]"].tolist(), [50.0, 50.0])

    def test_missing_duplicate_nonfinite_and_negative_samples_fail(self):
        variants = [
            self.rows.iloc[1:],
            self.rows[self.rows["variable"] != "measurement:diffuse_radiation_instant"],
            pd.concat([self.rows, self.rows.iloc[:1]]),
            self.rows.assign(value=float("nan")),
            self.rows.assign(value=-1.0),
        ]
        for rows in variants:
            with self.subTest(rows=len(rows)), self.assertRaises(ValueError):
                self.prepare(rows)

    def test_missing_ambiguous_mapping_and_invalid_location_fail(self):
        for mapping in (
            self.mapping.iloc[:1],
            self.mapping.assign(ts_metadata_id=None),
            pd.concat([self.mapping, self.mapping.iloc[:1].assign(ts_metadata_id=8)]),
        ):
            with self.subTest(mapping=mapping), self.assertRaises(ValueError):
                self.prepare(mapping=mapping)
        for rows in (self.rows.iloc[:0], self.rows.assign(latitude=91), self.rows.assign(longitude=float("nan"))):
            with self.subTest(rows=len(rows)), self.assertRaises(ValueError):
                self.prepare(rows)

    def test_query_loads_sibling_variables_at_the_mapped_grid(self):
        with patch.object(pd, "read_sql", return_value=self.rows) as read:
            timedata.get_window_weather(object(), self.start, self.end, "09162")
        query = read.call_args.kwargs["sql"]
        self.assertIn("m.grid_id = anchor.grid_id", query)
        self.assertIn("m.type AS variable", query)
        self.assertIn("ST_Transform(anchor.geom, 4326)", query)
        self.assertIn("b.gemeindeschluessel LIKE '09162'", query)
        self.assertIn("measurement:direct_normal_irradiance_instant", query)


if __name__ == "__main__":
    unittest.main()
