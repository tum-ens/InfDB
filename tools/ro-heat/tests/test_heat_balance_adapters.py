"""Check main's actual coefficient handoff without a DB or an EnTiSe run."""

import importlib.util
import sys
import unittest
from pathlib import Path
from types import ModuleType
from unittest.mock import MagicMock, patch

import pandas as pd
import yaml
from main_test_helpers import setup_main_db

TOOL = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOL))


class HeatBalanceAdaptersTest(unittest.TestCase):
    def run_adapter(self, method, enabled=True):
        config = yaml.safe_load((TOOL / "configs" / "config-ro-heat.yml").read_text())
        inputs = config["ro-heat"]["data"]["input"]
        inputs["method"] = method
        if enabled is None:
            inputs.pop("heat_balance")
        elif isinstance(enabled, dict):
            inputs["heat_balance"] = enabled
        else:
            inputs["heat_balance"]["ventilation"]["enabled"] = enabled
            inputs["heat_balance"]["internal_gains"]["enabled"] = enabled
        ventilation_enabled = inputs.get("heat_balance", {}).get("ventilation", {}).get("enabled", False)
        gains_enabled = inputs.get("heat_balance", {}).get("internal_gains", {}).get("enabled", False)
        active = ventilation_enabled or gains_enabled
        config["ro-heat"]["data"]["storage"]["store_timeseries"] = False

        def get_config(keys):
            result = config
            for key in keys:
                result = result.get(key, {})
            return result

        handler = MagicMock()
        handler.get_config_value.side_effect = get_config
        handler.get_env_variable.return_value = "09185149"
        client = handler.connect.return_value
        buildings = pd.DataFrame(
            [
                {
                    "building_objectid": "building",
                    "floor_area": 100.0,
                    "floor_number": 2,
                    "height": 6.0,
                    "construction_year": 2000,
                }
            ]
        )
        client.get_pandas_sqlfile.side_effect = [buildings, pd.DataFrame()]
        generator = MagicMock()
        generator.generate.return_value = (pd.DataFrame({"heating:demand[Wh]": [1]}, index=["building"]), {})
        entise = ModuleType("entise")
        core = ModuleType("entise.core")
        core_generator = ModuleType("entise.core.generator")
        core_generator.Generator = MagicMock(return_value=generator)
        io = ModuleType("entise.io")
        storage = ModuleType("entise.io.storage")
        storage.PostgresTimescaleStorage = MagicMock()
        storage.StorageConfig = MagicMock()
        pyinfdb = ModuleType("pyinfdb")
        pyinfdb.__path__ = [str(Path(__file__).resolve().parents[3] / "src/infdb_package/pyinfdb")]
        pyinfdb.InfDB = MagicMock(return_value=handler)
        modules = {
            "entise": entise,
            "entise.core": core,
            "entise.core.generator": core_generator,
            "entise.io": io,
            "entise.io.storage": storage,
            "pyinfdb": pyinfdb,
        }
        with patch.dict(sys.modules, modules):
            spec = importlib.util.spec_from_file_location("ro_heat_main", TOOL / "main.py")
            main = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(main)

        weather = pd.DataFrame(
            {"ts_metadata_id": [1, 1], "value": [0.0, 10.0]}, index=pd.date_range("2023-01-01", periods=2, freq="h")
        )
        mapping = pd.DataFrame({"bld_objectid": ["building"], "ts_metadata_id": [1]})
        with (
            patch.object(main.refurbishment, "sample_construction_year", return_value=[2000]),
            patch.object(main.refurbishment, "simulate_refurbishment", return_value=buildings),
            patch.object(main.refurbishment, "harmonize_with_quota", return_value=buildings),
            patch.object(main.tabula_handling, "create_tabula_structure"),
            patch.object(main.tabula_handling, "calculate_rc_values", return_value=(0.01, 123456.0)),
            patch.object(main.timedata, "get_bld2ts", return_value=mapping),
            patch.object(main.timedata, "get_all_timeseries_data", return_value=weather),
            patch.object(
                main.heat_balance,
                "calculate_heat_balance_coefficients",
                wraps=main.heat_balance.calculate_heat_balance_coefficients,
            ) as coefficients_call,
            patch.object(pd.DataFrame, "to_sql", autospec=True) as to_sql,
        ):
            setup_main_db(main, handler, client)
            main.main()
        self.assertEqual(coefficients_call.call_count, 1 if active else 0)
        writes = {call.args[1]: call.args[0] for call in to_sql.call_args_list}
        rc = writes["temp_buildings_rc_09185149"].iloc[0]
        self.assertEqual(rc["resistance"], 0.01)
        self.assertEqual(rc["capacitance"], 123456.0)
        if method == "1R0C_internal":
            if active:
                coefficients = writes["temp_heat_balance_09185149"].iloc[0]
                self.assertAlmostEqual(coefficients["ventilation"], 79.2 if ventilation_enabled else 0.0)
                self.assertEqual(coefficients["internal_gains"], 480.0 if gains_enabled else 0.0)
            else:
                self.assertNotIn("temp_heat_balance_09185149", writes)
            generator.add_objects.assert_not_called()
            sql_name = "03_heat-demand-r-heat-balance.sql" if active else "03_heat-demand-r.sql"
            calls = [call for call in client.execute_sql_file.call_args_list if Path(call.args[0]).name == sql_name]
            self.assertEqual(len(calls), 1)
            # Format the complete production script, including its DO/upsert wrapper.
            sql = (TOOL / "sql" / sql_name).read_text().format(**calls[0].kwargs["format_params"])
            if not active:
                self.assertNotIn("temp_heat_balance", sql)
                self.assertNotIn("hb.", sql)
        else:
            obj = generator.add_objects.call_args.args[0].iloc[0]
            self.assertEqual(obj["hvac"], method)
            self.assertEqual(obj["resistance[K W-1]"], 0.01)
            self.assertEqual(obj["capacitance[J K-1]"], 123456.0)
            self.assertAlmostEqual(obj["ventilation[W K-1]"], 79.2 if ventilation_enabled else 0.0)
            self.assertEqual(obj["gains_internal[W]"], 480.0 if gains_enabled else 0.0)
            self.assertEqual(obj["weather"], 1)

    def test_coefficients_reach_all_methods(self):
        for method in ("1R0C", "1R1C", "1R0C_internal"):
            with self.subTest(method=method):
                self.run_adapter(method)

    def test_disabled_options_skip_coefficients_and_staging_for_all_methods(self):
        for method in ("1R0C", "1R1C", "1R0C_internal"):
            for enabled in (False, None, {}):
                with self.subTest(method=method, enabled=enabled):
                    self.run_adapter(method, enabled=enabled)

    def test_independent_switches_reach_all_methods(self):
        for method in ("1R0C", "1R1C", "1R0C_internal"):
            for term in ("ventilation", "internal_gains"):
                with self.subTest(method=method, term=term):
                    self.run_adapter(method, enabled={term: {"enabled": True}})


if __name__ == "__main__":
    unittest.main()
