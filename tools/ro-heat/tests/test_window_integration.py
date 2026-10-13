"""Exercise the actual main payload and, when installed, the EnTiSe generator."""

import importlib.util
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import pandas as pd
from main_test_helpers import setup_main_db

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from test_window_weather import weather_rows

from src import refurbishment, tabula_handling, timedata, window_weather, windows

RealGenerator: type | None
if importlib.util.find_spec("entise") is None:
    RealGenerator = None
else:
    from entise.core.generator import Generator

    RealGenerator = Generator


def load_main():
    # Only the application/DB boundary is replaced. No pyinfdb installation or
    # global sys.modules replacement leaks out of the import context.
    pyinfdb = types.ModuleType("pyinfdb")
    pyinfdb.__path__ = [str(Path(__file__).resolve().parents[3] / "src/infdb_package/pyinfdb")]
    pyinfdb.InfDB = Mock()
    generator = types.ModuleType("entise.core.generator")
    generator.Generator = Mock()
    storage = types.ModuleType("entise.io.storage")
    storage.PostgresTimescaleStorage = Mock()
    storage.StorageConfig = Mock()
    spec = importlib.util.spec_from_file_location(
        "ro_heat_window_main", Path(__file__).resolve().parents[1] / "main.py"
    )
    module = importlib.util.module_from_spec(spec)
    with patch.dict(
        sys.modules, {"pyinfdb": pyinfdb, "entise.core.generator": generator, "entise.io.storage": storage}
    ):
        spec.loader.exec_module(module)
    return module


class WindowMainTest(unittest.TestCase):
    def run_main(self, enabled=True, method="1R1C", orientation_source="lod2", store=False, real=False):
        module = load_main()
        buildings = pd.DataFrame(
            {
                "building_objectid": ["a"],
                "window_area": [20.0],
                "construction_year": [1980],
                "postcode": [52062],
            }
        )
        walls = pd.DataFrame(
            {
                "building_objectid": ["a"],
                "geometry": [
                    {
                        "type": "Polygon",
                        "coordinates": [
                            [
                                [0, 0, 0],
                                [10, 0, 0],
                                [10, 0, 3],
                                [0, 0, 3],
                                [0, 0, 0],
                            ]
                        ],
                    }
                ],
            }
        )
        client = Mock()

        def get_frame(path, format_params):
            return walls.copy() if "04_get_window" in path else buildings.copy()

        client.get_pandas_sqlfile.side_effect = get_frame
        handler = Mock()
        handler.connect.return_value = client
        handler.get_env_variable.return_value = "05334"
        handler.get_toolname.return_value = "ro-heat"
        config = {
            "schema": "ro_heat",
            "simulation_year": 2023,
            "refurbishment": {},
            "method": method,
            "random_seed": 42,
            "heating_setpoint": 20.0,
            "Heated_Area_Ratio": 0.8,
            "window_model": {
                "enabled": enabled,
                "orientation_source": orientation_source,
                "g_value": 0.6,
                "shading": 0.9,
                "frame_fraction": 0.2,
            },
            "storage": {"store_timeseries": store, "ts_type": "hvac", "series": []},
        }
        handler.get_config_value.side_effect = lambda keys: config.get(keys[-1])
        module.InfDB.return_value = handler
        capture = {}

        class CaptureGenerator:
            def __init__(self, **kwargs):
                capture["init"] = kwargs
                self.gen = RealGenerator(**kwargs) if real else None

            def add_objects(self, objects):
                capture["objects"] = objects.copy()
                if real:
                    self.gen.add_objects(objects)

            def generate(self, data, **kwargs):
                capture["data"] = data
                capture["generate"] = kwargs
                if real:
                    result = self.gen.generate(data, workers=1, show_progress=False)
                else:
                    result = (pd.DataFrame({"heating:demand[Wh]": [1.0]}, index=["a"]), {})
                capture["summary"] = result[0]
                return result

        legacy_weather = pd.DataFrame(
            {"value": [0.0, 0.0], "ts_metadata_id": [7, 7]}, index=pd.date_range("2023-02-01", periods=2, freq="h")
        )
        with (
            patch.object(module, "Generator", CaptureGenerator),
            patch.object(module.os, "cpu_count", return_value=1),
            patch.object(pd.DataFrame, "to_sql"),
            patch.object(refurbishment, "sample_construction_year", return_value=pd.Series([1980])),
            patch.object(refurbishment, "simulate_refurbishment", side_effect=lambda frame, *a, **k: frame.copy()),
            patch.object(refurbishment, "harmonize_with_quota", side_effect=lambda frame, *a, **k: frame.copy()),
            patch.object(tabula_handling, "create_tabula_structure"),
            patch.object(tabula_handling, "calculate_rc_values", return_value=(0.01, 1e7)),
            patch.object(
                timedata, "get_bld2ts", return_value=pd.DataFrame({"bld_objectid": ["a"], "ts_metadata_id": [7]})
            ),
            patch.object(timedata, "get_all_timeseries_data", return_value=legacy_weather),
            patch.object(
                timedata, "get_window_weather", return_value=weather_rows("2023-01-01", "2024-01-01")
            ) as weather_read,
        ):
            setup_main_db(module, handler, client)
            module.main()
        return capture, client, weather_read

    def test_main_connects_lod2_windows_and_full_year_weather(self):
        capture, client, read = self.run_main()
        objects = capture["objects"]
        self.assertEqual(objects["windows"].tolist(), ["windows"])
        self.assertEqual(objects["weather"].tolist(), [7])
        self.assertIn("latitude[degree]", objects)
        self.assertNotIn("gains_solar", objects)
        self.assertNotIn("gains_solar[W]", objects)
        self.assertTrue(objects.columns.is_unique)
        frame = capture["data"]["windows"]
        self.assertEqual(frame["orientation[degree]"].tolist(), [180.0])
        self.assertEqual(frame["area[m2]"].tolist(), [16.0])
        self.assertEqual(len(capture["data"][7]), 8760)
        self.assertEqual(read.call_args.args[2], pd.Timestamp("2024-01-01", tz="UTC"))
        self.assertEqual(capture["init"], {"raise_on_error": True})
        self.assertTrue(any("04_get_window" in c.args[0] for c in client.get_pandas_sqlfile.call_args_list))

    def test_cardinal_windows_reach_streaming_generator(self):
        capture, client, _ = self.run_main(orientation_source="cardinal", store=True)
        self.assertEqual(capture["data"]["windows"]["orientation[degree]"].tolist(), [0.0, 90.0, 180.0, 270.0])
        self.assertIn("storage", capture["generate"])
        self.assertFalse(any("04_get_window" in c.args[0] for c in client.get_pandas_sqlfile.call_args_list))

    def test_disabled_model_keeps_temperature_only_path(self):
        capture, client, read = self.run_main(enabled=False)
        self.assertNotIn("windows", capture["data"])
        self.assertNotIn("windows", capture["objects"])
        self.assertEqual(capture["objects"]["gains_solar[W]"].tolist(), [0.0])
        read.assert_not_called()
        self.assertFalse(any("04_get_window" in c.args[0] for c in client.get_pandas_sqlfile.call_args_list))

    def test_unsupported_methods_and_invalid_orientation_fail(self):
        for method in ("1R0C", "1R0C_internal", "5R1C"):
            with self.subTest(method=method), self.assertRaisesRegex(ValueError, "requires method 1R1C"):
                self.run_main(method=method)
        with self.assertRaisesRegex(ValueError, "lod2 or cardinal"):
            self.run_main(orientation_source="unknown")

    @unittest.skipUnless(RealGenerator, "EnTiSe is not installed")
    def test_actual_main_payload_runs_in_real_entise(self):
        capture, _, _ = self.run_main(real=True)
        self.assertIn("heating:demand[Wh]", capture["summary"])
        self.assertNotIn("error", capture["summary"])


@unittest.skipUnless(RealGenerator, "EnTiSe is not installed")
class EnTiSeWindowTest(unittest.TestCase):
    def test_real_generator_reduces_heat_demand_and_filters_windows_by_id(self):
        objects = pd.DataFrame(
            {
                "id": ["sun", "shade"],
                "hvac": "1R1C",
                "resistance[K W-1]": 0.01,
                "capacitance[J K-1]": 1e7,
                "ventilation[W K-1]": 0.0,
                "gains_internal[W]": 0.0,
                "min_temperature[C]": 20.0,
                "max_temperature[C]": 24.0,
                "init_temperature[C]": 20.0,
                "windows": "windows",
            }
        )
        mapping = pd.DataFrame({"bld_objectid": ["sun", "shade"], "ts_metadata_id": [97, 97]})
        weather_objects, data = window_weather.prepare_weather(
            weather_rows("2023-02-01 09:00", "2023-02-01 17:00", weather_id=97),
            mapping,
            objects["id"],
            "2023-02-01 09:00",
            "2023-02-01 17:00",
        )
        objects = objects.merge(weather_objects, on="id", validate="one_to_one")
        buildings = pd.DataFrame({"building_objectid": ["sun", "shade"], "window_area": [20.0, 20.0]})
        frame = windows.to_entise_windows(windows.build_window_dataframe(buildings))
        frame.loc[frame["id"] == "shade", "shading[1]"] = 0.0
        data["windows"] = frame
        gen = RealGenerator(raise_on_error=True)
        gen.add_objects(objects)
        summary, result = gen.generate(data, workers=1, show_progress=False)
        self.assertLess(summary.loc["sun", "heating:demand[Wh]"], summary.loc["shade", "heating:demand[Wh]"])
        self.assertEqual(summary.loc["shade", "heating:demand[Wh]"], 14000)
        self.assertTrue(result["sun"]["hvac"]["heating:load[W]"].notna().all())


if __name__ == "__main__":
    unittest.main()
