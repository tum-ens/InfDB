"""Import and run real consumers with only DB and process boundaries replaced."""

import importlib
import importlib.util
import logging
import os
import queue
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[2]
A = "09185149"
DEPENDENCIES = ("psycopg2", "sqlalchemy", "pandas", "yaml")


@unittest.skipUnless(
    all(importlib.util.find_spec(name) for name in DEPENDENCIES), "requires the installed PyInfDB dependencies"
)
class SourceSmokeTest(unittest.TestCase):
    def test_real_client_pandas_preserves_temp_session_and_default_engine(self):
        with patch.object(sys, "path", [str(ROOT / "src/infdb_package"), *sys.path]):
            client = importlib.import_module("pyinfdb.client")
        connection, config, engine = MagicMock(), MagicMock(), MagicMock()
        with (
            patch.object(client.psycopg2, "connect", return_value=connection),
            patch.object(client.pd, "read_sql") as read_sql,
            patch.object(client.InfdbClient, "get_db_engine", return_value=engine) as get_engine,
        ):
            with client.InfdbClient(config, logging.getLogger(__name__)) as db:
                db.get_pandas("SELECT 1")
                read_sql.assert_called_once_with("SELECT 1", engine)
                with patch("pyinfdb.source_views.prepare_source_views", return_value="pg_temp"):
                    db.prepare_source_views(["buildings"], A)
                db.get_pandas("SELECT * FROM {schema}.buildings", {"schema": "pg_temp"})
                self.assertEqual(read_sql.call_args.args[0], "SELECT * FROM pg_temp.buildings")
                self.assertIs(read_sql.call_args.args[1], connection)
                get_engine.assert_called_once_with()
        connection.close.assert_called_once_with()

    def test_real_package_client_initialization_and_ways_entrypoint(self):
        saved = {
            name: module for name, module in sys.modules.items() if name == "pyinfdb" or name.startswith("pyinfdb.")
        }
        for name in saved:
            del sys.modules[name]
        self.addCleanup(self.restore_modules, saved)
        with patch.object(sys, "path", [str(ROOT / "src/infdb_package"), *sys.path]):
            pyinfdb = importlib.import_module("pyinfdb")
            client = importlib.import_module("pyinfdb.client")
            logger = importlib.import_module("pyinfdb.logger")
            yaml = importlib.import_module("yaml")
            spec = importlib.util.spec_from_file_location(
                "ways_source_smoke", ROOT / "tools/infdb-basedata-ways/main.py"
            )
            import types

            tool_src = types.ModuleType("src")
            tool_src.__path__ = [str(ROOT / "tools/infdb-basedata-ways/src")]
            self.addCleanup(
                self.restore_modules,
                {name: module for name, module in sys.modules.items() if name == "src" or name.startswith("src.")},
            )
            for name in list(sys.modules):
                if name == "src" or name.startswith("src."):
                    del sys.modules[name]
            sys.modules["src"] = tool_src
            ways = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(ways)
            self.assertIs(ways.InfDB, pyinfdb.InfDB)
            spec = importlib.util.spec_from_file_location(
                "timedata_source_smoke", ROOT / "tools/ro-heat/src/timedata.py"
            )
            timedata = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(timedata)
            self.assertIs(timedata.identifier, importlib.import_module("pyinfdb.source_resolution").identifier)

            connection, cursor = MagicMock(), MagicMock()
            connection.cursor.return_value = cursor
            queries = []
            options = {
                "schemas": {"local": "opendata", "fdw": "opendata_fdw"},
                "relations": {
                    name: {"global": True, "local_coverage": ["*"]}
                    for name in ("basemap_verkehrslinie", "bkg_vg5000_gem", "postcodes_germany")
                },
            }

            def execute(sql, params=None):
                queries.append(sql)
                rows = []
                if "to_regclass" in sql:
                    rows = [("public.infdb_source_config",)]
                elif sql.startswith("SELECT config"):
                    rows = [(options,)]
                elif "FROM pg_attribute" in sql:
                    rows = [("id", 23, -1), ("geom", 1234, -1)]
                elif sql.startswith("SELECT EXISTS"):
                    rows = [(True,)]
                cursor.description = [("result",)] if rows else None
                cursor.fetchall.return_value = rows

            cursor.execute.side_effect = execute
            with tempfile.TemporaryDirectory(prefix="infdb-source-smoke-") as directory:
                directory = Path(directory)
                (directory / "configs").mkdir()
                config = yaml.safe_load(
                    (ROOT / "tools/infdb-basedata-ways/configs/config-infdb-basedata-ways.yml").read_text()
                )
                config["infdb-basedata-ways"]["logging"]["path"] = str(directory / "ways.log")
                params = {
                    "host": "dummy",
                    "exposed_port": "5432",
                    "db": "dummy",
                    "user": "dummy",
                    "password": "dummy",
                    "epsg": 3035,
                }
                config["infdb-basedata-ways"]["hosts"]["postgres"] = params
                (directory / "configs/config-infdb-basedata-ways.yml").write_text(yaml.safe_dump(config))
                shutil.copytree(ROOT / "tools/infdb-basedata-ways/sql", directory / "sql")
                environment = {f"SERVICES_POSTGRES_{key.upper()}": str(value) for key, value in params.items()}
                environment["AGS"] = A
                original_cwd = Path.cwd()
                root_logger = logging.getLogger(logger.LOGGER_NAME)
                original_handlers, original_level = root_logger.handlers[:], root_logger.level
                try:
                    os.chdir(directory)
                    with (
                        patch.dict(os.environ, environment),
                        patch.object(client.psycopg2, "connect", return_value=connection) as connect,
                        patch.object(logger.multiprocessing, "Queue", side_effect=queue.Queue),
                        patch.object(logger, "QueueListener"),
                        patch.object(ways, "preflight_tool"),
                    ):
                        ways.main()
                    connect.assert_called_once_with(
                        host="dummy", port="5432", database="dummy", user="dummy", password="dummy"
                    )
                    connection.cursor.assert_called_once_with()
                    self.assertIs(connection.autocommit, True)
                    self.assertTrue(connection.close.called)
                    self.assertTrue(cursor.close.called)
                    views = [sql for sql in queries if sql.startswith("CREATE OR REPLACE TEMP VIEW")]
                    self.assertEqual(len(views), 3)
                    self.assertTrue(any("FROM pg_temp.basemap_verkehrslinie" in sql for sql in queries))
                    self.assertTrue(connection.commit.called)
                finally:
                    os.chdir(original_cwd)
                    for handler in root_logger.handlers:
                        if handler not in original_handlers:
                            handler.close()
                    root_logger.handlers = original_handlers
                    root_logger.setLevel(original_level)

    def test_real_fdw_module_and_client_roll_back_failed_reconfiguration(self):
        saved = {
            name: module for name, module in sys.modules.items() if name == "pyinfdb" or name.startswith("pyinfdb.")
        }
        for name in saved:
            del sys.modules[name]
        self.addCleanup(self.restore_modules, saved)
        with patch.object(sys, "path", [str(ROOT / "src/infdb_package"), *sys.path]):
            pyinfdb = importlib.import_module("pyinfdb")
            client = importlib.import_module("pyinfdb.client")
            spec = importlib.util.spec_from_file_location(
                "fdw_source_smoke", ROOT / "services/infdb-import/src/infdb_fdw_setup.py"
            )
            fdw = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(fdw)
            self.assertIs(fdw.InfDB, pyinfdb.InfDB)
            options = importlib.import_module("pyinfdb.source_views")
            self.assertIs(fdw.resolver_options, options.resolver_options)
            connection, cursor = MagicMock(), MagicMock()
            connection.cursor.return_value = cursor
            cursor.description = None
            config = MagicMock()
            config.get_db_parameters.return_value = {}
            infdb = MagicMock()
            infdb.get_config_value.return_value = {
                "central_db": {"host": "dummy", "port": 5432, "db": "dummy", "user": "dummy", "password": "dummy"},
                "foreign_schemas": [
                    {"foreign_schema": schema, "local_schema": schema + "_fdw"}
                    for schema in ("opendata", "basedata", "citydb")
                ],
            }
            statements = []

            def execute(sql, params=None):
                statements.append(sql)
                self.assertIs(connection.autocommit, False)
                if "IMPORT FOREIGN SCHEMA citydb" in sql:
                    raise RuntimeError("third import failed")

            cursor.execute.side_effect = execute
            with patch.object(client.psycopg2, "connect", return_value=connection):
                infdb.connect.return_value = client.InfdbClient(config, logging.getLogger(__name__))
                with self.assertRaisesRegex(RuntimeError, "third import failed"):
                    fdw.setup_fdw(infdb)
            connection.rollback.assert_called_once_with()
            connection.commit.assert_not_called()
            self.assertIs(connection.autocommit, True)
            self.assertFalse(any("DROP USER MAPPING" in sql or "DROP SERVER" in sql for sql in statements))
            statements.clear()
            cursor.execute.side_effect = lambda sql, params=None: statements.append(sql)
            with patch.object(client.psycopg2, "connect", return_value=connection):
                infdb.connect.return_value = client.InfdbClient(config, logging.getLogger(__name__))
                fdw.setup_fdw(infdb)
            connection.commit.assert_called_once_with()
            self.assertIs(connection.autocommit, True)
            imports = [i for i, sql in enumerate(statements) if "IMPORT FOREIGN SCHEMA" in sql]
            publication = next(i for i, sql in enumerate(statements) if "INSERT INTO public.infdb_source_config" in sql)
            self.assertEqual(len(imports), 3)
            self.assertGreater(publication, max(imports))

    def test_real_client_formats_same_named_inputs_for_sql_and_pandas(self):
        saved = {
            name: module for name, module in sys.modules.items() if name == "pyinfdb" or name.startswith("pyinfdb.")
        }
        for name in saved:
            del sys.modules[name]
        self.addCleanup(self.restore_modules, saved)
        with patch.object(sys, "path", [str(ROOT / "src/infdb_package"), *sys.path]):
            client = importlib.import_module("pyinfdb.client")
            sources = importlib.import_module("pyinfdb.source_resolution")
            options = {
                "providers": {source: {"local": source, "fdw": source + "_fdw"} for source in ("roads", "basedata")},
            }
            connection, cursor = MagicMock(), MagicMock()
            connection.cursor.return_value = cursor
            statements = []

            def execute(sql, params=None):
                statements.append(sql)
                rows = []
                if "to_regclass" in sql:
                    rows = [("public.infdb_source_config",)]
                elif sql.startswith("SELECT config"):
                    rows = [(options,)]
                elif "FROM pg_attribute" in sql and not params[0].endswith("_fdw"):
                    rows = [("id", 23, -1), ("geom", 1234, -1)]
                elif sql.startswith("SELECT EXISTS"):
                    rows = [(True,)]
                cursor.description = [("result",)] if rows else None
                cursor.fetchall.return_value = rows

            cursor.execute.side_effect = execute
            config = MagicMock()
            config.get_db_parameters.return_value = {}
            with patch.object(client.psycopg2, "connect", return_value=connection):
                with client.InfdbClient(config, logging.getLogger(__name__)) as db:
                    streets = db.prepare_source_views(["objects"], A, "roads")
                    buildings = db.prepare_source_views(["objects"], A, "basedata")
                    self.assertIsInstance(buildings, sources.SourceSchema)
                    params = {
                        "streets_schema": streets,
                        "buildings_schema": buildings,
                        "streets_table": "objects",
                        "buildings_table": "objects",
                        "streets_id_expr": "s.id",
                        "buildings_id_expr": "b.id",
                        "streets_geom": "geom",
                        "buildings_geom": "geom",
                        "ags": A,
                        "output_schema": "output",
                        "output_table": "assignments",
                    }
                    with tempfile.TemporaryDirectory(prefix="infdb-namespace-smoke-") as directory:
                        path = Path(directory) / "assignments.sql"
                        shutil.copyfile(ROOT / "tools/buildings-to-street/sql/01_buildings_to_street.sql", path)
                        db.execute_sql_file(str(path), params)
                        sql = statements[-1]
                        self.assertIn('"pg_temp"."roads.objects" s', sql)
                        self.assertIn('"pg_temp"."basedata.objects" b', sql)
                        with patch.object(client.pd, "read_sql") as read:
                            db.get_pandas_sqlfile(str(path), params)
                            read.assert_called_once_with(sql, connection)
                    names = [
                        sql.split(" AS ")[0] for sql in statements if sql.startswith("CREATE OR REPLACE TEMP VIEW")
                    ]
                    self.assertEqual(
                        names,
                        [
                            'CREATE OR REPLACE TEMP VIEW "roads.objects"',
                            'CREATE OR REPLACE TEMP VIEW "basedata.objects"',
                        ],
                    )

    @staticmethod
    def restore_modules(saved):
        for name in list(sys.modules):
            if name == "pyinfdb" or name.startswith("pyinfdb."):
                del sys.modules[name]
        sys.modules.update(saved)


if __name__ == "__main__":
    unittest.main()
