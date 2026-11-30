"""Metadata export: walks schemas and tables, keeps the password out of the log, exits non-zero on failure."""

import importlib.util
import logging
import os
import runpy
import sys
import unittest
from pathlib import Path
from types import ModuleType
from unittest.mock import patch

TOOL = Path(__file__).resolve().parents[2] / "tools/infdb-metadata"
MODULE = TOOL / "src/infdb_metadata.py"

SCHEMAS = [("infdb", "basedata")]
TABLES = [("infdb", "basedata", "buildings", "BASE TABLE"), ("infdb", "basedata", "ways", "VIEW")]
COLUMNS = [{"column_name": "id"}, {"column_name": "geom"}]


def stub_dotenv():
    dotenv = ModuleType("dotenv")
    dotenv.load_dotenv = lambda *args, **kwargs: None  # type: ignore[attr-defined]
    return dotenv


def load_module():
    # The module calls logging.basicConfig on import; keep the root logger as it was for other tests.
    root = logging.getLogger()
    with (
        patch.dict(sys.modules, {"dotenv": stub_dotenv()}),
        patch.object(root, "handlers", list(root.handlers)),
        patch.object(root, "level", root.level),
    ):
        spec = importlib.util.spec_from_file_location("infdb_metadata_fixture", MODULE)
        if spec is None or spec.loader is None:
            raise RuntimeError("Missing metadata module")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    return module


class FakeCursor:
    def __init__(self):
        self.results = [SCHEMAS, TABLES]

    def execute(self, query, params=None):
        if "PRIMARY KEY" in query:
            self.results.append([("id",)])

    def fetchall(self):
        return self.results.pop(0)

    def close(self):
        pass


class FakeConnection:
    def cursor(self):
        return FakeCursor()

    def get_dsn_parameters(self):
        return {"dbname": "infdb"}


class FakeClient:
    def execute_query(self, query, params=None):
        if "information_schema.schemata" in query:
            return SCHEMAS
        if "information_schema.tables" in query:
            return TABLES
        return [("id",)]

    def get_db_params(self):
        return {"db": "infdb"}


class InfdbMetadataTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.metadata = load_module()

    def setUp(self):
        self.log = logging.getLogger("infdb-metadata-test")
        self.log.disabled = True

    def check(self, result):
        tables = result["schemas"][0]["tables"]
        self.assertEqual([t["table_name"] for t in tables], ["buildings", "ways"])
        self.assertEqual([t["table_type"] for t in tables], ["BASE TABLE", "VIEW"])
        self.assertEqual([c["column_name"] for c in tables[0]["primary_key"]], ["id"])
        self.assertTrue(result["id"].endswith("/database/infdb"), result["id"])

    def test_fetch_metadata_with_psycopg2_connection(self):
        with patch.object(self.metadata, "_fetch_columns", lambda *args: [dict(c) for c in COLUMNS]):
            self.check(self.metadata.fetch_metadata(self.log, FakeConnection()))

    def test_fetch_metadata_with_infdb_client(self):
        with (
            patch.object(self.metadata, "_fetch_columns_infdb", lambda *args: [dict(c) for c in COLUMNS]),
            patch.dict(os.environ, {"DB_NAME": ""}),
        ):
            self.check(self.metadata.fetch_metadata_infdb(self.log, FakeClient()))

    def test_connection_log_hides_password(self):
        env = {"DB_URL": "", "DB_USER": "infdb", "DB_PASSWORD": "s3cret-pw", "DB_NAME": "infdb"}
        with (
            patch.dict(os.environ, env),
            patch.object(self.metadata.psycopg2, "connect", lambda **kwargs: None),
            self.assertLogs("infdb-metadata-capture", level="INFO") as logs,
        ):
            self.metadata.get_conn(logging.getLogger("infdb-metadata-capture"))
        self.assertNotIn("s3cret-pw", "\n".join(logs.output))

    def test_script_exits_with_error_code_when_database_is_unreachable(self):
        def refuse(*args, **kwargs):
            raise OSError("connection refused")

        env = {"DB_URL": "", "DB_USER": "infdb", "DB_PASSWORD": "pw", "DB_NAME": "infdb"}
        with (
            patch.dict(sys.modules, {"dotenv": stub_dotenv()}),
            patch.dict(os.environ, env),
            patch.object(sys, "argv", [str(MODULE)]),
            patch.object(logging.getLogger(), "handlers", list(logging.getLogger().handlers)),
            patch.object(logging.getLogger(), "level", logging.getLogger().level),
            patch("psycopg2.connect", refuse),
            self.assertRaises(SystemExit) as exit_info,
        ):
            runpy.run_path(str(MODULE), run_name="__main__")
        self.assertEqual(exit_info.exception.code, 1)

    def test_main_returns_the_export_exit_code(self):
        class FakeInfDB:
            def __init__(self, tool_name):
                self.logger = logging.getLogger("infdb-metadata-main")
                self.logger.disabled = True

            def get_logger(self):
                return self.logger

            def get_toolname(self):
                return "infdb-metadata"

            def connect(self):
                return FakeClient()

            def stop_logger(self):
                pass

        src = ModuleType("src")
        src.__path__ = []  # type: ignore[attr-defined]
        export = ModuleType("src.infdb_metadata")
        export.run_with_infdb = lambda client, log: 1  # type: ignore[attr-defined]
        src.infdb_metadata = export  # type: ignore[attr-defined]
        pyinfdb = ModuleType("pyinfdb")
        pyinfdb.InfDB = FakeInfDB  # type: ignore[attr-defined]
        with (
            patch.dict(sys.modules, {"src": src, "src.infdb_metadata": export, "pyinfdb": pyinfdb}),
            self.assertRaises(SystemExit) as exit_info,
        ):
            runpy.run_path(str(TOOL / "main.py"), run_name="__main__")
        self.assertEqual(exit_info.exception.code, 1)


if __name__ == "__main__":
    unittest.main()
