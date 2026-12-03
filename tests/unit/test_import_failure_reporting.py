"""Failures in bkg, building tables, Open-Meteo variables and the OSM staging reach the import status (#155, #173)."""

import importlib.util
import logging
import sys
import unittest
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock, patch

import pandas as pd
import pyinfdb

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_import_startup_schemas import load_utils  # noqa: E402

IMPORT_DIR = Path(__file__).resolve().parents[2] / "services/infdb-import"
SOURCE = IMPORT_DIR / "src"
LOADERS = (
    "basemap bkg census2022_2011 dwd gebaeude_neuburg import_revision infdb_fdw_setup kwp_nrw kwp_nrw_oberhausen "
    "lod2 need nrw_opencloud open_mastr opendata_bavaria openmeteo osm plz tabula waermeatlas_hessen_bensheim"
).split()


def load_source(name, dependencies, utils=None):
    """Loads src/<name>.py as part of a fixture package with stubbed third-party imports."""
    package = ModuleType("failure_fixture")
    package.__path__ = [str(SOURCE)]
    package.utils = utils or Mock()
    modules = {"failure_fixture": package, "failure_fixture.utils": package.utils, "pyinfdb": pyinfdb}
    with patch.dict(sys.modules, {**modules, **dependencies}):
        spec = importlib.util.spec_from_file_location(f"failure_fixture.{name}", SOURCE / f"{name}.py")
        if spec is None or spec.loader is None:
            raise RuntimeError("Missing fixture loader")
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
    return module


def load_main():
    """Loads main.py with every loader module replaced by a mock."""
    src = ModuleType("src")
    for name in LOADERS + ["utils"]:
        setattr(src, name, Mock(name=name))
    with patch.dict(sys.modules, {"src": src}):
        spec = importlib.util.spec_from_file_location("import_main_fixture", IMPORT_DIR / "main.py")
        if spec is None or spec.loader is None:
            raise RuntimeError("Missing fixture loader")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    return module


class ListHandler(logging.Handler):
    def __init__(self):
        super().__init__()
        self.messages = []

    def emit(self, record):
        self.messages.append(record.getMessage())


class FakeDB:
    def __init__(self, fail_on=None):
        self.fail_on = fail_on
        self.statements = []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute_query(self, query, params=None):
        self.statements.append(query)
        return []

    def execute_sql_file(self, path, params=None):
        self.statements.append(path)
        if path == self.fail_on:
            raise RuntimeError(f"{path} failed")


class FakeInfDB:
    def __init__(self, config=None, fail_on=None):
        self.config = config or {}
        self.db = FakeDB(fail_on)
        self.handler = ListHandler()
        self.log = logging.Logger("failure_fixture", level=logging.DEBUG)
        self.log.addHandler(self.handler)
        self.stopped = False

    def get_logger(self):
        return self.log

    get_worker_logger = get_logger

    def stop_logger(self):
        self.stopped = True

    def get_toolname(self):
        return "infdb-import"

    def get_db_parameters_dict(self):
        return {"host": "fixture"}

    def get_config_value(self, keys):
        return self.config.get(tuple(keys))

    def get_config_path(self, keys, type=None):
        raise OSError("read-only download directory")

    def connect(self):
        return self.db


class FakeProcess:
    """Stands in for mp.Process; reports exit code 1 for the names in `failing`."""

    failing: set = set()
    started: list = []

    def __init__(self, target, args, name):
        self.name = name
        self.exitcode = None

    def start(self):
        FakeProcess.started.append(self.name)
        self.exitcode = 1 if self.name in FakeProcess.failing else 0

    def join(self):
        pass

    def close(self):
        pass


def run_main(module, infdb, failing=()):
    FakeProcess.failing, FakeProcess.started = set(failing), []
    module.utils.if_active.return_value = False
    module.utils.if_multiprocesing.return_value = True
    with (
        patch.object(module, "InfDB", lambda **kwargs: infdb),
        patch.object(
            module, "verify_server_stack", lambda _db: SimpleNamespace(compatible=True, pg_major=18, issues=[])
        ),
        patch.object(module, "mp", SimpleNamespace(Process=FakeProcess, freeze_support=lambda: None)),
        patch("time.sleep"),
    ):
        try:
            module.main()
        except SystemExit as exc:
            return exc.code
    return 0


class MainSummaryTest(unittest.TestCase):
    def setUp(self):
        self.main = load_main()
        self.infdb = FakeInfDB()

    def test_bkg_failure_is_reported_and_the_loaders_still_run(self):
        self.main.bkg.load.side_effect = RuntimeError("NUTS download failed")
        self.assertEqual(run_main(self.main, self.infdb), 1)
        self.assertIn("osm", FakeProcess.started)
        self.assertIn("Failed processes (1/18): bkg", self.infdb.handler.messages)
        self.assertTrue(self.infdb.stopped)

    def test_building_tables_failure_is_reported(self):
        self.main.utils.create_building_tables.side_effect = RuntimeError("citydb missing")
        self.assertEqual(run_main(self.main, self.infdb), 1)
        self.assertIn("Failed processes (1/18): building_tables", self.infdb.handler.messages)

    def test_all_steps_successful(self):
        self.assertEqual(run_main(self.main, self.infdb), 0)
        self.assertIn("No processes failed.", self.infdb.handler.messages)

    def test_failed_loader_process_is_reported(self):
        self.assertEqual(run_main(self.main, self.infdb, failing={"osm"}), 1)
        self.assertIn("Failed processes (1/18): osm", self.infdb.handler.messages)


class BkgTest(unittest.TestCase):
    def test_failure_propagates(self):
        bkg = load_source("bkg", {}, utils=Mock(if_active=Mock(return_value=True)))
        infdb = FakeInfDB()
        with self.assertRaisesRegex(OSError, "read-only download directory"):
            bkg.load(infdb)
        self.assertTrue(any("BKG data" in m for m in infdb.handler.messages))


class BuildingTablesTest(unittest.TestCase):
    def test_failure_propagates(self):
        utils = load_utils()
        infdb = FakeInfDB({("infdb-import", "sources", "lod2", "schema"): "basedata"}, fail_on="sql/building_view.sql")
        with self.assertRaisesRegex(RuntimeError, "building_view.sql failed"):
            utils.create_building_tables(infdb)
        self.assertNotIn("sql/building_surface.sql", infdb.db.statements)
        self.assertIn("basedata.building_view / building_surface failed", infdb.handler.messages)


class FakeVariable:
    def ValuesAsNumpy(self):
        return [1.0, 2.0]


class FakeHourly:
    def Variables(self, index):
        return FakeVariable()

    def Time(self):
        return 0

    def TimeEnd(self):
        return 7200

    def Interval(self):
        return 3600


class FakeResponse:
    def Latitude(self):
        return 48.7

    Longitude = Elevation = Latitude

    def UtcOffsetSeconds(self):
        return 0

    def Hourly(self):
        return FakeHourly()


class FakeRawConnection:
    def __init__(self, copies):
        self.copies = copies

    def cursor(self):
        return SimpleNamespace(copy_expert=lambda sql, buf: self.copies.append(buf.getvalue()), close=lambda: None)

    def commit(self):
        pass

    def close(self):
        pass

    def rollback(self):
        pass


class FakeEngine:
    def __init__(self):
        self.copies = []

    def begin(self):
        return FakeDB()

    def raw_connection(self):
        return FakeRawConnection(self.copies)


class OpenMeteoTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        client = Mock()
        client.return_value.weather_api.return_value = [FakeResponse()]
        cls.client = client
        cls.openmeteo = load_source(
            "openmeteo",
            {
                "openmeteo_requests": SimpleNamespace(Client=client),
                "requests_cache": SimpleNamespace(CachedSession=Mock()),
                "retry_requests": SimpleNamespace(retry=Mock()),
            },
        )

    def test_failed_variable_fails_the_loader_after_loading_the_others(self):
        def read_sql(sql, con):
            if "wind_speed_10m" in sql:
                raise RuntimeError("metadata insert rejected")
            return pd.DataFrame({"id": [7]})

        engine = FakeEngine()
        infdb = FakeInfDB()
        grid = pd.DataFrame({"id": ["g1"], "latitude": [48.7], "longitude": [11.2]})
        with (
            patch.object(self.openmeteo.pd, "read_sql", read_sql),
            self.assertRaisesRegex(RuntimeError, r"1 of 2 variable loads failed: wind_speed_10m \(grid g1\)"),
        ):
            self.openmeteo.fetch_timeseries(grid, engine, infdb, ["temperature_2m", "wind_speed_10m"])
        self.assertEqual(len(engine.copies), 1)
        self.assertTrue(any("wind_speed_10m, grid g1" in m for m in infdb.handler.messages))

    def test_malformed_variable_fails_the_loader_after_loading_the_others(self):
        # A value array that does not match the hourly timestamps cannot become a DataFrame.
        class MismatchedVariable:
            def ValuesAsNumpy(self):
                return [1.0, 2.0, 3.0]

        def variables(hourly, index):
            return MismatchedVariable() if index == 0 else FakeVariable()

        engine = FakeEngine()
        grid = pd.DataFrame({"id": ["g1"], "latitude": [48.7], "longitude": [11.2]})
        with (
            patch.object(self.openmeteo.pd, "read_sql", lambda sql, con: pd.DataFrame({"id": [7]})),
            patch.object(FakeHourly, "Variables", variables),
            self.assertRaisesRegex(RuntimeError, r"1 of 2 variable loads failed: temperature_2m \(grid g1\)"),
        ):
            self.openmeteo.fetch_timeseries(grid, engine, FakeInfDB(), ["temperature_2m", "wind_speed_10m"])
        self.assertEqual(len(engine.copies), 1)

    def test_metadata_table_failure_fails_the_loader(self):
        # Only dropping the metadata table fails; before the fix the loader logged it and reported success.
        infdb = FakeInfDB()

        def execute_query(query, params=None):
            if query.startswith("DROP TABLE") and self.openmeteo.TS_METADATA_SUFFIX in query:
                raise RuntimeError("cannot drop table because other objects depend on it")

        infdb.db.execute_query = execute_query
        grid = pd.DataFrame({"id": ["g1"], "latitude": [48.7], "longitude": [11.2]})
        with (
            patch.object(self.openmeteo.pd, "read_sql", lambda sql, con: pd.DataFrame({"id": [7]})),
            self.assertRaisesRegex(RuntimeError, "other objects depend on it"),
        ):
            self.openmeteo.fetch_timeseries(grid, FakeEngine(), infdb, ["temperature_2m"])


class OsmTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.osm = load_source("osm", {}, utils=Mock(if_active=Mock(return_value=True)))

    def run_load(self, populated):
        infdb = FakeInfDB()
        infdb.get_db_engine = lambda: SimpleNamespace(connect=FakeDB)
        with (
            patch.object(self.osm, "_staging_is_populated", Mock(side_effect=populated)),
            patch.object(self.osm, "_run_pgosm_import") as pgosm_import,
            self.assertRaises(SystemExit) as raised,
        ):
            self.osm.load(infdb)
        return raised.exception.code, pgosm_import, infdb.handler.messages

    def test_empty_staging_after_import_fails_with_a_clear_message(self):
        code, pgosm_import, messages = self.run_load([False, False])
        self.assertEqual(code, 1)
        pgosm_import.assert_called_once()
        self.assertTrue(any("staging schema 'osm' is still not populated" in m for m in messages))
        self.assertTrue(any("europe/germany/bayern" in m for m in messages))

    def test_any_error_fails_the_loader(self):
        code, _, messages = self.run_load(RuntimeError("connection refused"))
        self.assertEqual(code, 1)
        self.assertTrue(any("connection refused" in m for m in messages))


if __name__ == "__main__":
    unittest.main()
