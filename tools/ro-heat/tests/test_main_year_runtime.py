"""Exercise main.py's annual-period wiring, including the real internal SQL.

EnTiSe input tests use an in-memory SQLite weather fixture. Opt into the
internal PostgreSQL path with INFDB_SQL_TEST_IMAGE=postgres:17-alpine.
The disposable container has no network, exposed port or persistent volume.
"""

import importlib.util
import logging
import os
import runpy
import sqlite3
import subprocess
import sys
import time
import unittest
from pathlib import Path
from types import ModuleType
from unittest.mock import patch

import pandas as pd
from main_test_helpers import setup_main_db

ROOT = Path(__file__).resolve().parents[1]
IMAGE = os.environ.get("INFDB_SQL_TEST_IMAGE")
AGS = "09185149"


def source_module(name, filename):
    spec = importlib.util.spec_from_file_location(name, ROOT / "src" / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class RecordingGenerator:
    def __init__(self):
        self.objects = None
        self.data = None

    def add_objects(self, objects):
        self.objects = objects.copy()

    def generate(self, data, **_kwargs):
        self.data = {key: frame.copy() for key, frame in data.items()}
        # Physics is outside this test: record the actual weather payload and
        # return the existing summary shape expected by the real main function.
        summary = pd.DataFrame(index=self.objects["id"])
        summary["heating:demand[Wh]"] = 0.0
        summary["heating:load_max[W]"] = 0.0
        summary["cooling:demand[Wh]"] = 0.0
        summary["cooling:load_max[W]"] = 0.0
        return summary, {}


class MainFixture:
    def __init__(self, year, method, engine=None, execute_heat_sql=None):
        self.year = year
        self.method = method
        self.engine = engine
        self.execute_heat_sql = execute_heat_sql
        self.generated = []
        self.written = {}
        self.sql_calls = []
        self.logger = logging.getLogger("ro-heat-year-runtime")

    def get_env_variable(self, _name):
        return AGS

    def get_toolname(self):
        return "ro-heat"

    def connect(self):
        return self

    def get_db_engine(self):
        return self.engine

    def get_logger(self):
        return self.logger

    def stop_logger(self):
        pass

    def close(self):
        pass

    def get_config_value(self, keys):
        config = {
            "ro-heat": {
                "data": {
                    "input": {
                        "schema": "basedata",
                        "simulation_year": self.year,
                        "method": self.method,
                        "random_seed": 42,
                        "heating_setpoint": 20.0,
                        "Heated_Area_Ratio": 1.0,
                    },
                    "output": {"schema": "ro_heat"},
                    "refurbishment": {},
                    "storage": {"store_timeseries": False},
                }
            }
        }
        for key in keys:
            config = config.get(key) if isinstance(config, dict) else None
        return config

    def get_pandas_sqlfile(self, filename, **_kwargs):
        if Path(filename).name == "01_get_building_surface_data.sql":
            return pd.DataFrame(
                {"building_objectid": ["building"], "construction_year": ["2020-"], "postcode": [86633]}
            )
        if Path(filename).name == "02_get_tabula_elements.sql":
            return pd.DataFrame()
        raise AssertionError(f"Unexpected input query: {filename}")

    def execute_sql_file(self, filename, format_params):
        self.sql_calls.append((filename, format_params.copy()))
        if Path(filename).name == "03_heat-demand-r.sql":
            if self.execute_heat_sql is None:
                raise AssertionError("The internal calculation must execute its actual SQL")
            self.execute_heat_sql((ROOT / filename).read_text().format(**format_params))

    def run(self):
        generator_module = ModuleType("entise.core.generator")

        def generator():
            instance = RecordingGenerator()
            self.generated.append(instance)
            return instance

        generator_module.Generator = generator
        storage_module = ModuleType("entise.io.storage")
        storage_module.PostgresTimescaleStorage = object
        storage_module.StorageConfig = object
        infdb_module = ModuleType("pyinfdb")
        infdb_module.__path__ = [str(Path(__file__).resolve().parents[3] / "src/infdb_package/pyinfdb")]
        infdb_module.InfDB = lambda **_kwargs: self
        source_package = ModuleType("src")
        source_package.__path__ = [str(ROOT / "src")]
        source_package.timedata = source_module("year_runtime_timedata", "timedata.py")
        source_package.refurbishment = source_module("year_runtime_refurbishment", "refurbishment.py")
        tabula_module = ModuleType("src.tabula_handling")
        tabula_module.create_tabula_structure = lambda _elements: {}
        tabula_module.calculate_rc_values = lambda *_args: (0.1, 1_000_000.0)

        def unrelated_construction(*_args, **_kwargs):
            raise AssertionError("ISO13790 construction is outside this annual-period fixture")

        tabula_module.resolve_construction = unrelated_construction
        source_package.tabula_handling = tabula_module

        def record_write(frame, name, *_args, **_kwargs):
            self.written[name] = frame.copy()

        modules = {name: ModuleType(name) for name in ("entise", "entise.core", "entise.io")}
        modules.update(
            {
                "entise.core.generator": generator_module,
                "entise.io.storage": storage_module,
                "pyinfdb": infdb_module,
                "src": source_package,
                "src.timedata": source_package.timedata,
                "src.refurbishment": source_package.refurbishment,
                "src.tabula_handling": tabula_module,
            }
        )
        with patch.dict(sys.modules, modules), patch.object(pd.DataFrame, "to_sql", record_write):
            # Execute the entire source file and call its real main(), not an AST
            # extraction or a reimplementation of its method dispatch/boundaries.
            namespace = runpy.run_path(str(ROOT / "main.py"), run_name="ro_heat_runtime_test")
            setup_main_db(namespace, self, self)
            namespace["main"]()


class EntiseMainYearRuntimeTests(unittest.TestCase):
    def check_method(self, method):
        for year, hours in ((2025, 8760), (2024, 8784)):
            with self.subTest(method=method, year=year), sqlite3.connect(":memory:") as db:
                db.execute("ATTACH DATABASE ':memory:' AS opendata")
                db.execute("ATTACH DATABASE ':memory:' AS basedata")
                db.execute("CREATE TABLE opendata.openmeteo_ts_data (time TEXT, value REAL, ts_metadata_id INTEGER)")
                db.execute("CREATE TABLE basedata.bld2ts (bld_objectid TEXT, ts_metadata_id INTEGER)")
                db.execute("CREATE TABLE basedata.buildings (objectid TEXT, gemeindeschluessel TEXT)")
                db.executemany("INSERT INTO basedata.bld2ts VALUES (?, ?)", [("building", 1), ("other", 2)])
                db.executemany(
                    "INSERT INTO basedata.buildings VALUES (?, ?)", [("building", AGS), ("other", "00000000")]
                )
                expected = pd.date_range(f"{year}-01-01", f"{year + 1}-01-01", freq="h", inclusive="left")
                outside = [expected[0] - pd.Timedelta(hours=1), expected[-1] + pd.Timedelta(hours=1)]
                db.executemany(
                    "INSERT INTO opendata.openmeteo_ts_data VALUES (?, 10, 1)",
                    [(str(stamp),) for stamp in list(expected) + outside],
                )
                db.execute("INSERT INTO opendata.openmeteo_ts_data VALUES (?, -100, 2)", (str(expected[0]),))
                fixture = MainFixture(year, method, engine=db)
                fixture.run()
                self.assertEqual(len(fixture.generated), 1)
                generator = fixture.generated[0]
                self.assertEqual(generator.objects["hvac"].tolist(), [method])
                self.assertEqual(generator.objects["weather"].tolist(), [1])
                self.assertEqual(set(generator.data), {1})
                observed = pd.to_datetime(generator.data[1]["datetime"])
                self.assertEqual(len(observed), hours)
                self.assertEqual(observed.tolist(), expected.tolist())
                self.assertIn(pd.Timestamp(f"{year}-12-31 23:00:00"), set(observed))
                self.assertNotIn(outside[1], set(observed))
                self.assertIn(f"temp_entise_summary_{AGS}", fixture.written)

    def test_1r0c_receives_the_entire_regular_and_leap_year_from_main(self):
        self.check_method("1R0C")

    def test_1r1c_receives_the_entire_regular_and_leap_year_from_main(self):
        self.check_method("1R1C")


@unittest.skipUnless(IMAGE, "Set INFDB_SQL_TEST_IMAGE to a locally available PostgreSQL/PostGIS image")
class InternalMainYearSqlTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.container = subprocess.check_output(
            [
                "docker",
                "run",
                "--detach",
                "--rm",
                "--pull",
                "never",
                "--network",
                "none",
                "--tmpfs",
                "/var/lib/postgresql/data",
                "--env",
                "POSTGRES_HOST_AUTH_METHOD=trust",
                IMAGE,
            ],
            text=True,
        ).strip()
        cls.addClassCleanup(subprocess.run, ["docker", "stop", cls.container], check=True, capture_output=True)
        for _ in range(150):
            result = subprocess.run(
                ["docker", "exec", cls.container, "pg_isready", "-h", "127.0.0.1", "-U", "postgres"],
                capture_output=True,
            )
            if result.returncode == 0:
                break
            time.sleep(0.2)
        else:
            raise RuntimeError("Disposable PostgreSQL did not become ready")

    @classmethod
    def sql(cls, statement):
        return subprocess.run(
            [
                "docker",
                "exec",
                "-i",
                cls.container,
                "psql",
                "-X",
                "-h",
                "127.0.0.1",
                "-U",
                "postgres",
                "-v",
                "ON_ERROR_STOP=1",
                "--tuples-only",
                "--no-align",
            ],
            input="SET TIME ZONE 'UTC';\n" + statement,
            text=True,
            capture_output=True,
            check=True,
        ).stdout

    def test_internal_sql_uses_main_period_and_counts_december_31(self):
        for year, hours in ((2025, 8760), (2024, 8784)):
            with self.subTest(year=year):
                self.sql(f"""
                    DROP SCHEMA IF EXISTS ro_heat CASCADE;
                    DROP SCHEMA IF EXISTS basedata CASCADE;
                    DROP SCHEMA IF EXISTS opendata CASCADE;
                    CREATE SCHEMA ro_heat; CREATE SCHEMA basedata; CREATE SCHEMA opendata;
                    CREATE OR REPLACE FUNCTION public.fn_begin_changelog(text,text,text,text,text)
                    RETURNS BIGINT LANGUAGE SQL AS 'SELECT 1::bigint';
                    CREATE TABLE ro_heat.buildings_rc (building_objectid TEXT, resistance DOUBLE PRECISION);
                    CREATE TABLE ro_heat.annual_heating_demand (
                        building_objectid TEXT PRIMARY KEY, "heating:demand[kWh]" DOUBLE PRECISION,
                        pmax DOUBLE PRECISION, changelog_id BIGINT);
                    CREATE TABLE basedata.bld2ts (bld_objectid TEXT, ts_metadata_id INTEGER);
                    CREATE TABLE basedata.buildings (objectid TEXT, gemeindeschluessel TEXT);
                    CREATE TABLE opendata.openmeteo_ts_metadata (id INTEGER, name TEXT);
                    CREATE TABLE opendata.openmeteo_ts_data (
                        time TIMESTAMPTZ, value DOUBLE PRECISION, ts_metadata_id INTEGER);
                    INSERT INTO ro_heat.buildings_rc VALUES ('building', 0.1), ('other', 0.1);
                    INSERT INTO basedata.bld2ts VALUES ('building', 1), ('other', 2);
                    INSERT INTO basedata.buildings VALUES ('building', '{AGS}'), ('other', '00000000');
                    INSERT INTO opendata.openmeteo_ts_metadata VALUES (1, 'openmeteo_hourly_temperature_2m'),
                                                                    (2, 'openmeteo_hourly_temperature_2m');
                    INSERT INTO opendata.openmeteo_ts_data
                    SELECT stamp, CASE WHEN stamp::date = '{year}-12-31'::date THEN 0 ELSE 10 END, 1
                    FROM generate_series('{year}-01-01 00:00+00'::timestamptz,
                                         '{year}-12-31 23:00+00'::timestamptz, interval '1 hour') stamp;
                    INSERT INTO opendata.openmeteo_ts_data VALUES
                        ('{year}-01-01 00:00+00'::timestamptz - interval '1 hour', -100, 1),
                        ('{year + 1}-01-01 00:00+00', -100, 1), ('{year}-01-01 00:00+00', -100, 2);
                """)
                fixture = MainFixture(year, "1R0C_internal", execute_heat_sql=self.sql)
                fixture.run()
                result = self.sql(
                    'SELECT building_objectid, "heating:demand[kWh]", pmax '
                    "FROM ro_heat.annual_heating_demand ORDER BY building_objectid;"
                )
                rows = [row for row in result.strip().splitlines() if row != "SET"]
                self.assertEqual(len(rows), 1)
                building, demand, peak = rows[0].split("|")
                self.assertEqual(building, "building")
                # R=0.1 K/W; ordinary hours need100W, final24hours need200W.
                self.assertAlmostEqual(float(demand), hours * 0.1 + 2.4)
                self.assertAlmostEqual(float(peak), 200.0)
                self.assertEqual(fixture.generated, [])


if __name__ == "__main__":
    unittest.main()
