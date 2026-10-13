"""Check the EnTiSe adapter using a generator interface double, offline."""

import importlib.util
import sys
import unittest
from contextlib import ExitStack
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock, patch

import pandas as pd
from main_test_helpers import setup_main_db

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


class SeasonalGeneratorTest(unittest.TestCase):
    def test_mask_precedes_streaming_and_summary_collection(self):
        constants = ModuleType("entise.constants")
        constants.Keys = SimpleNamespace(TIMESERIES="timeseries", SUMMARY="summary")
        generator = ModuleType("entise.core.generator")

        class GeneratorDouble:
            def __init__(self, raise_on_error=False):
                self.raise_on_error = raise_on_error

            def _process_object(self, obj, data):
                return {
                    "timeseries": {"hvac": data["hvac"].copy()},
                    "summary": {"heating:demand[Wh]": 110.0, "heating:load_max[W]": 100.0},
                }

        generator.Generator = GeneratorDouble
        path = Path(__file__).resolve().parents[1] / "src/seasonal_generator.py"
        spec = importlib.util.spec_from_file_location("seasonal_generator_under_test", path)
        module = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {"entise.constants": constants, "entise.core.generator": generator}):
            spec.loader.exec_module(module)
        times = pd.to_datetime(["2024-04-30 23:00", "2024-05-01 00:00"])
        frame = pd.DataFrame({"heating:load[W]": [10.0, 100.0]}, index=times)
        gen = module.SeasonalGenerator({7: pd.Series([True, False], index=times)})
        result = gen._process_object({"weather": 7}, {"hvac": frame})
        # The parent generator's storage and summary collectors consume this
        # returned object, so both must already contain the masked result.
        self.assertTrue(gen.raise_on_error)
        self.assertEqual(result["timeseries"]["hvac"]["heating:load[W]"].tolist(), [10.0, 0.0])
        self.assertEqual(result["summary"], {"heating:demand[Wh]": 10.0, "heating:load_max[W]": 10.0})

    def test_main_selects_generator_and_masks_before_storage_and_summary(self):
        import src
        from src import heating_season

        tool_path = Path(__file__).resolve().parents[1]
        times = pd.to_datetime(["2024-04-30 23:00", "2024-05-01 00:00"])
        # Two weather IDs catch incorrect building-to-mask assignment as well.
        weather = pd.DataFrame(
            {"value": [10.0, 100.0, 30.0, 200.0], "ts_metadata_id": [7, 7, 8, 8]}, index=times.append(times)
        )
        buildings = pd.DataFrame({"building_objectid": ["a", "b"]})
        bld2ts = pd.DataFrame({"bld_objectid": ["a", "b"], "ts_metadata_id": [7, 8]})
        constants = ModuleType("entise.constants")
        constants.Keys = SimpleNamespace(TIMESERIES="timeseries", SUMMARY="summary")
        generator = ModuleType("entise.core.generator")
        storage_module = ModuleType("entise.io.storage")
        pyinfdb = ModuleType("pyinfdb")
        pyinfdb.__path__ = [str(Path(__file__).resolve().parents[3] / "src/infdb_package/pyinfdb")]
        instances = []
        streamed = {}
        sql_frames = {}
        storage_instances = []

        class GeneratorDouble:
            def __init__(self, raise_on_error=False):
                self.raise_on_error = raise_on_error
                instances.append(self)

            def add_objects(self, objects):
                self.objects = objects.to_dict("records")

            def _process_object(self, obj, data):
                frame = data[obj["weather"]][["datetime", "air_temperature[C]"]].copy()
                frame.rename(columns={"air_temperature[C]": "heating:load[W]"}, inplace=True)
                frame["cooling:load[W]"] = [1.0, 2.0]
                load = frame["heating:load[W]"]
                return {
                    "timeseries": {"hvac": frame},
                    "summary": {"heating:demand[Wh]": load.sum(), "heating:load_max[W]": load.max()},
                }

            def generate(self, data, workers, storage=None):
                self.workers = workers
                self.storage = storage
                summaries = {}
                for obj in self.objects:
                    # Dynamic dispatch exercises the real SeasonalGenerator hook.
                    result = self._process_object(obj, data)
                    if storage is not None:
                        storage.write(obj["id"], result["timeseries"])
                    summaries[obj["id"]] = result["summary"].copy()
                # Streaming returns no bulk timeseries for main to repair later.
                return pd.DataFrame.from_dict(summaries, orient="index"), None

        class StorageDouble:
            def __init__(self, engine, config):
                self.engine = engine
                self.config = config
                storage_instances.append(self)

            def write(self, object_id, timeseries):
                # Snapshot at consumption time, before summary collection.
                streamed[object_id] = timeseries["hvac"].copy(deep=True)

        generator.Generator = GeneratorDouble
        storage_module.PostgresTimescaleStorage = StorageDouble
        storage_module.StorageConfig = SimpleNamespace(from_dict=lambda config: config)
        refurbishment = Mock()
        refurbishment.sample_construction_year.return_value = [2000, 2000]
        refurbishment.simulate_refurbishment.side_effect = lambda frame, *args, **kwargs: frame.copy()
        refurbishment.harmonize_with_quota.side_effect = lambda frame, *args, **kwargs: frame.copy()
        tabula = Mock()
        tabula.calculate_rc_values.return_value = (2.0, 3.0)
        timedata = Mock()
        timedata.get_simulation_period.return_value = ("2024-01-01", "2025-01-01")
        timedata.get_bld2ts.return_value = bld2ts
        timedata.get_all_timeseries_data.side_effect = lambda *args, **kwargs: weather.copy(deep=True)
        engine = object()
        client = Mock()
        client.get_db_engine.return_value = engine
        client.get_pandas_sqlfile.side_effect = lambda path, **kwargs: (
            buildings.copy() if path.endswith("01_get_building_surface_data.sql") else pd.DataFrame()
        )
        handler = Mock()
        handler.connect.return_value = client
        handler.get_env_variable.return_value = "09185149"
        handler.get_toolname.return_value = "ro-heat"
        pyinfdb.InfDB = Mock(return_value=handler)

        def record_sql(frame, name, *args, **kwargs):
            sql_frames[name] = frame.copy(deep=True)

        with ExitStack() as stack:
            stack.enter_context(
                patch.dict(
                    sys.modules,
                    {
                        "entise.constants": constants,
                        "entise.core.generator": generator,
                        "entise.io.storage": storage_module,
                        "pyinfdb": pyinfdb,
                    },
                )
            )
            for name, module in (("refurbishment", refurbishment), ("tabula_handling", tabula), ("timedata", timedata)):
                stack.enter_context(patch.object(src, name, module, create=True))
            spec = importlib.util.spec_from_file_location(
                "seasonal_generator_main_test", tool_path / "src/seasonal_generator.py"
            )
            seasonal = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(seasonal)
            stack.enter_context(patch.dict(sys.modules, {"src.seasonal_generator": seasonal}))
            spec = importlib.util.spec_from_file_location("ro_heat_main_test", tool_path / "main.py")
            main_module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(main_module)
            stack.enter_context(patch.object(pd.DataFrame, "to_sql", record_sql))
            stack.enter_context(patch.object(main_module.os, "cpu_count", return_value=1))
            hook = stack.enter_context(
                patch.object(seasonal, "mask_heating_result", wraps=heating_season.mask_heating_result)
            )

            for method in ("1R0C", "1R1C"):
                for mode in ("disabled", "date_window", "temperature"):
                    for store in (True, False):
                        with self.subTest(method=method, mode=mode, store_timeseries=store):
                            instances.clear()
                            streamed.clear()
                            sql_frames.clear()
                            storage_instances.clear()
                            hook.reset_mock()
                            config = {
                                "schema": "ro_heat",
                                "simulation_year": 2024,
                                "refurbishment": {},
                                "method": method,
                                "random_seed": 42,
                                "heating_setpoint": 20.0,
                                "Heated_Area_Ratio": 0.8,
                                "heating_season": {"mode": mode},
                                "storage": {
                                    "store_timeseries": store,
                                    "ts_type": "hvac",
                                    "series": [{"column": "heating:load[W]"}],
                                },
                            }
                            handler.get_config_value.side_effect = lambda keys, config=config: config.get(keys[-1])
                            setup_main_db(main_module, handler, client)
                            main_module.main()
                            self.assertEqual(len(instances), 1)
                            gen = instances[0]
                            expected_class = GeneratorDouble if mode == "disabled" else seasonal.SeasonalGenerator
                            self.assertIs(type(gen), expected_class)
                            self.assertEqual(gen.raise_on_error, mode != "disabled")
                            self.assertEqual(hook.call_count, 0 if mode == "disabled" else 2)
                            self.assertEqual(gen.workers, 1)
                            self.assertEqual([obj["hvac"] for obj in gen.objects], [method, method])
                            expected = {"a": [10.0, 100.0], "b": [30.0, 200.0]}
                            if mode == "date_window":
                                expected = {"a": [10.0, 0.0], "b": [30.0, 0.0]}
                            elif mode == "temperature":
                                expected = {"a": [10.0, 0.0], "b": [0.0, 0.0]}
                            summary = sql_frames["temp_entise_summary_09185149"]
                            self.assertEqual(summary.index.name, "building_objectid")
                            for building, loads in expected.items():
                                self.assertEqual(summary.loc[building, "heating:demand[Wh]"], sum(loads))
                                self.assertEqual(summary.loc[building, "heating:load_max[W]"], max(loads))
                            self.assertEqual(len(storage_instances), int(store))
                            if store:
                                self.assertIs(gen.storage, storage_instances[0])
                                self.assertIs(gen.storage.engine, engine)
                                self.assertEqual(gen.storage.config["schema"], "ro_heat")
                                self.assertEqual(gen.storage.config["ts_type"], "hvac")
                                self.assertEqual(set(streamed), set(expected))
                                for building, loads in expected.items():
                                    self.assertEqual(streamed[building]["heating:load[W]"].tolist(), loads)
                                    self.assertEqual(streamed[building]["cooling:load[W]"].tolist(), [1.0, 2.0])
                            else:
                                self.assertIsNone(gen.storage)
                                self.assertEqual(streamed, {})


if __name__ == "__main__":
    unittest.main()
