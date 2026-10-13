"""Exercise main's config dispatch and EnTiSe handoff without external services."""

import importlib.util
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import pandas as pd
from main_test_helpers import setup_main_db
from test_iso13790 import building, constructions


class ISO13790IntegrationTest(unittest.TestCase):
    def run_main(self, method, store_timeseries=False, iso_config=None):
        generator = MagicMock()
        summary = pd.DataFrame(
            {
                "heating:demand[Wh]": [1.0],
                "heating:load_max[W]": [1.0],
                "cooling:demand[Wh]": [0.0],
                "cooling:load_max[W]": [0.0],
            },
            index=["example"],
        )
        generator.generate.return_value = summary, {}
        handler = MagicMock()
        config = {
            "ro-heat": {
                "data": {
                    "input": {
                        "schema": "basedata",
                        "simulation_year": 2023,
                        "method": method,
                        "random_seed": 42,
                        "heating_setpoint": 20.0,
                        "Heated_Area_Ratio": 0.8,
                        "iso13790": {"air_change_rate": 1.0},
                    },
                    "output": {"schema": "ro_heat"},
                    "refurbishment": {},
                    "storage": {"store_timeseries": store_timeseries, "ts_type": "hvac", "series": []},
                }
            }
        }
        if iso_config is not None:
            config["ro-heat"]["data"]["input"]["iso13790"] = iso_config

        def config_value(keys):
            value = config
            for key in keys:
                value = value.get(key) if isinstance(value, dict) else None
            return value

        handler.get_config_value.side_effect = config_value
        handler.get_env_variable.return_value = "09162000"
        handler.get_toolname.return_value = "ro-heat"
        client = handler.connect.return_value
        rows = pd.DataFrame([building()])
        rows["postcode"] = 80333
        client.get_pandas_sqlfile.side_effect = [rows, pd.DataFrame()]
        modules = {
            name: types.ModuleType(name)
            for name in [
                "entise",
                "entise.core",
                "entise.core.generator",
                "entise.io",
                "entise.io.storage",
                "pyinfdb",
            ]
        }
        modules["entise.core.generator"].Generator = MagicMock(return_value=generator)
        storage = modules["entise.io.storage"]
        storage.PostgresTimescaleStorage = MagicMock()
        storage.StorageConfig = MagicMock()
        modules["pyinfdb"].__path__ = [str(Path(__file__).resolve().parents[3] / "src/infdb_package/pyinfdb")]
        modules["pyinfdb"].InfDB = MagicMock(return_value=handler)
        path = Path(__file__).resolve().parents[1] / "main.py"
        spec = importlib.util.spec_from_file_location("ro_heat_main_113", path)
        main = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, modules):
            spec.loader.exec_module(main)

        weather = pd.DataFrame(
            {"ts_metadata_id": [11, 11], "value": [0.0, 5.0]}, index=pd.date_range("2023-01-01", periods=2, freq="h")
        )
        mapping = pd.DataFrame({"bld_objectid": ["example"], "ts_metadata_id": [11]})
        writes = {}

        def save_frame(frame, name, *args, **kwargs):
            writes[name] = frame.copy()

        with (
            patch.object(main.refurbishment, "sample_construction_year", return_value=[1990]),
            patch.object(main.refurbishment, "simulate_refurbishment", side_effect=lambda df, *a, **k: df),
            patch.object(main.refurbishment, "harmonize_with_quota", side_effect=lambda df, *a, **k: df),
            patch.object(main.tabula_handling, "create_tabula_structure", return_value=constructions()) as create,
            patch.object(main.timedata, "get_bld2ts", return_value=mapping),
            patch.object(main.timedata, "get_all_timeseries_data", return_value=weather),
            patch.object(main.os, "cpu_count", return_value=1),
            patch.object(pd.DataFrame, "to_sql", new=save_frame),
        ):
            setup_main_db(main, handler, client)
            main.main()
        return generator, create, writes, client

    def test_configured_5r1c_reaches_generator_with_estimated_parameters(self):
        gen, create, writes, client = self.run_main("5R1C")
        self.assertEqual(create.call_args.kwargs, {"specific_heat_unit": "kJ"})
        obj = gen.add_objects.call_args.args[0].iloc[0]
        self.assertEqual(obj["hvac"], "5R1C")
        self.assertEqual(obj["id"], "example")
        self.assertEqual(obj["weather"], 11)
        self.assertEqual(obj["C_m[J K-1]"], 8400000.0)
        self.assertAlmostEqual(obj["H_ve[W K-1]"], 158.4)
        self.assertNotIn("ventilation[W K-1]", obj.index)
        self.assertEqual(obj["min_temperature[C]"], 20.0)
        self.assertEqual(obj["gains_internal[W]"], 0.0)
        self.assertEqual(obj["gains_solar[W]"], 0.0)
        rc = writes["temp_buildings_rc_09162000"].iloc[0]
        self.assertAlmostEqual(rc["resistance"], 1 / 152.0)
        self.assertEqual(rc["capacitance"], 8400000.0)
        self.assertEqual(gen.generate.call_args.kwargs, {"workers": 1})
        self.assertIn("temp_entise_summary_09162000", writes)
        self.assertTrue(
            any(
                args[0].endswith("upsert_entise_summary.sql") for args, kwargs in client.execute_sql_file.call_args_list
            )
        )

    def test_ground_temperature_factor_reaches_generator_and_rc_export(self):
        gen, _, writes, _ = self.run_main(
            "5R1C", iso_config={"air_change_rate": 1.0, "ground_temperature_factor": 0.25}
        )
        obj = gen.add_objects.call_args.args[0].iloc[0]
        # H_op = 60 + 20 + 0.25 * 80 = 100 W/K, H_window = 32 W/K.
        self.assertAlmostEqual(obj["H_tr_em[W K-1]"], 100.0 * 7644.0 / 7544.0)
        self.assertAlmostEqual(writes["temp_buildings_rc_09162000"].iloc[0]["resistance"], 1 / 132.0)
        self.assertEqual(obj["C_m[J K-1]"], 8400000.0)

    def test_empty_iso_configuration_uses_soil_and_air_change_defaults(self):
        gen, _, writes, _ = self.run_main("5R1C", iso_config={})
        obj = gen.add_objects.call_args.args[0].iloc[0]
        self.assertAlmostEqual(obj["H_tr_em[W K-1]"], 120.0 * 7644.0 / 7524.0)
        self.assertAlmostEqual(obj["H_ve[W K-1]"], 79.2)
        self.assertAlmostEqual(writes["temp_buildings_rc_09162000"].iloc[0]["resistance"], 1 / 152.0)

    def test_5r1c_uses_existing_streaming_storage_path(self):
        gen, _, _, _ = self.run_main("5R1C", store_timeseries=True)
        self.assertIn("storage", gen.generate.call_args.kwargs)

    def test_existing_entise_methods_keep_their_parameters(self):
        for method in ["1R0C", "1R1C"]:
            with self.subTest(method=method):
                gen, create, writes, _ = self.run_main(
                    method, iso_config={"air_change_rate": 1.0, "ground_temperature_factor": 0.25}
                )
                self.assertEqual(create.call_args.kwargs, {})
                obj = gen.add_objects.call_args.args[0].iloc[0]
                self.assertEqual(obj["hvac"], method)
                self.assertAlmostEqual(obj["resistance[K W-1]"], 1 / 192.0)
                self.assertEqual(obj["capacitance[J K-1]"], 6560000.0)
                self.assertEqual(obj["ventilation[W K-1]"], 0.0)
                self.assertEqual(obj["gains_solar[W]"], 0.0)
                self.assertNotIn("H_tr_em[W K-1]", obj.index)

    def test_existing_internal_method_does_not_call_entise(self):
        gen, create, writes, client = self.run_main("1R0C_internal")
        gen.add_objects.assert_not_called()
        self.assertEqual(create.call_args.kwargs, {})
        self.assertTrue(
            any(args[0].endswith("03_heat-demand-r.sql") for args, kwargs in client.execute_sql_file.call_args_list)
        )


if __name__ == "__main__":
    unittest.main()
