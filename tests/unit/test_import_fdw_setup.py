"""setup_fdw creates the foreign server with the configured options and updates it on a rerun."""

import copy
import importlib.util
import logging
import re
import unittest
from pathlib import Path
from unittest import mock

MODULE_PATH = Path(__file__).resolve().parents[2] / "services/infdb-import/src/infdb_fdw_setup.py"


def load_fdw_setup():
    spec = importlib.util.spec_from_file_location("infdb_fdw_setup_under_test", MODULE_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class FakeCursor:
    def __init__(self, db):
        self.db = db

    def execute(self, statement, params=None):
        self.db.cursor_statements.append(statement)
        if self.db.cursor_error:
            raise self.db.cursor_error
        self.db.apply(statement)


class FakeDB:
    """Records statements and keeps the server and user mapping options like the catalog would."""

    def __init__(self):
        self.statements = []
        self.cursor_statements = []
        self.server_options = None  # None: no server yet
        self.mapping_options = None  # None: no user mapping yet
        self.fail_on = None
        self.cursor_error = None
        self.snapshot = None  # state at BEGIN, restored by ROLLBACK
        self.cur = FakeCursor(self)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute_query(self, query, params=None):
        self.statements.append(query)
        if query == "BEGIN;":
            self.snapshot = (copy.deepcopy(self.server_options), copy.deepcopy(self.mapping_options))
            return []
        if query == "COMMIT;":
            self.snapshot = None
            return []
        if query == "ROLLBACK;":
            self.server_options, self.mapping_options = self.snapshot
            self.snapshot = None
            return []
        if self.fail_on and self.fail_on in query:
            raise RuntimeError("simulated failure")
        if "FROM pg_foreign_server" in query:
            return [] if self.server_options is None else [(self._as_array(self.server_options),)]
        if "FROM pg_user_mappings" in query:
            return [] if self.mapping_options is None else [(self._as_array(self.mapping_options),)]
        self.apply(query)
        return []

    @staticmethod
    def _as_array(options):
        return [f"{k}={v}" for k, v in options.items()]

    @staticmethod
    def _parse(option_sql):
        """Parse `[ADD|SET|DROP] name E'value', ...` (values in the escape-string form setup_fdw writes)."""
        parsed = {}
        for part in re.findall(r"(?:(ADD|SET|DROP) )?([a-z_]+)(?: E'((?:[^'\\]|''|\\.)*)')?", option_sql):
            action, name, literal = part
            value = re.sub(r"\\(.)", r"\1", literal.replace("''", "'"))
            parsed[name] = (action or None, value)
        return parsed

    def apply(self, statement):
        if "OPTIONS (" not in statement:
            if statement.startswith("DROP SERVER"):
                self.server_options = None
            if statement.startswith("DROP USER MAPPING"):
                self.mapping_options = None
            return
        option_sql = statement.split("OPTIONS (", 1)[1].rsplit(");", 1)[0]
        options = self._parse(option_sql)
        if statement.startswith("CREATE SERVER"):
            self.server_options = {k: v for k, (_, v) in options.items()}
        elif statement.startswith("ALTER SERVER"):
            for name, (action, value) in options.items():
                assert (action in ("SET", "DROP")) == (name in self.server_options), (action, name)
                if action == "DROP":
                    del self.server_options[name]
                else:
                    self.server_options[name] = value
        elif statement.startswith("CREATE USER MAPPING"):
            self.mapping_options = {k: v for k, (_, v) in options.items()}
        elif statement.startswith("ALTER USER MAPPING"):
            for name, (action, value) in options.items():
                assert (action == "SET") == (name in self.mapping_options), (action, name)
                self.mapping_options[name] = value


class FakeInfDB:
    def __init__(self, fdw_config, db=None):
        self.fdw_config = fdw_config
        self.db = db or FakeDB()
        self.logger = logging.getLogger("test_import_fdw_setup")

    def get_logger(self):
        return self.logger

    def get_toolname(self):
        return "infdb-import"

    def get_config_value(self, keys):
        assert keys == ["infdb-import", "fdw"], keys
        return self.fdw_config

    def connect(self):
        return self.db


def fdw_config(**overrides):
    config = {
        "status": "active",
        "central_db": {"host": "central", "port": 5432, "db": "infdb", "user": "reader", "password": "secret"},
        "foreign_schema": "opendata",
        "local_schema": "opendata_fdw",
        "read_only": True,
    }
    config.update(overrides)
    return config


class FdwSetupTest(unittest.TestCase):
    def setUp(self):
        self.fdw = load_fdw_setup()

    def test_new_server_gets_connection_and_default_performance_options(self):
        infdb = FakeInfDB(fdw_config())
        self.fdw.setup_fdw(infdb)
        self.assertEqual(
            infdb.db.server_options,
            {"host": "central", "port": "5432", "dbname": "infdb", "extensions": "postgis", "fetch_size": "10000"},
        )
        self.assertEqual(infdb.db.mapping_options, {"user": "reader", "password": "secret"})

    def test_rerun_with_changed_host_and_port_updates_the_existing_server(self):
        db = FakeDB()
        self.fdw.setup_fdw(FakeInfDB(fdw_config(), db))
        moved = fdw_config(
            central_db={"host": "new-host", "port": 6543, "db": "infdb", "user": "reader2", "password": "pw2"}
        )
        self.fdw.setup_fdw(FakeInfDB(moved, db))
        self.assertEqual(db.server_options["host"], "new-host")
        self.assertEqual(db.server_options["port"], "6543")
        self.assertEqual(db.mapping_options, {"user": "reader2", "password": "pw2"})
        self.assertEqual(sum(s.startswith("CREATE SERVER") for s in db.statements), 1)

    def test_server_created_without_options_gets_them_added(self):
        db = FakeDB()
        db.server_options = {"host": "central", "port": "5432", "dbname": "infdb"}  # as created by older versions
        db.mapping_options = {"user": "reader"}  # mapping without a password option
        self.fdw.setup_fdw(FakeInfDB(fdw_config(), db))
        alter = next(s for s in db.statements if s.startswith("ALTER SERVER"))
        self.assertIn("ADD extensions E'postgis'", alter)
        self.assertIn("ADD fetch_size E'10000'", alter)
        self.assertNotIn("host", alter)
        self.assertEqual(db.mapping_options, {"user": "reader", "password": "secret"})

    def test_unchanged_server_is_not_altered(self):
        db = FakeDB()
        self.fdw.setup_fdw(FakeInfDB(fdw_config(), db))
        db.statements.clear()
        self.fdw.setup_fdw(FakeInfDB(fdw_config(), db))
        self.assertFalse([s for s in db.statements if s.startswith("ALTER SERVER")])

    def test_configured_server_options_replace_the_defaults(self):
        infdb = FakeInfDB(fdw_config(server_options={"fetch_size": "5000", "use_remote_estimate": "true"}))
        self.fdw.setup_fdw(infdb)
        self.assertEqual(infdb.db.server_options["fetch_size"], "5000")
        self.assertEqual(infdb.db.server_options["use_remote_estimate"], "true")
        self.assertNotIn("extensions", infdb.db.server_options)

    def test_emptied_server_options_drop_the_defaults_from_an_existing_server(self):
        db = FakeDB()
        self.fdw.setup_fdw(FakeInfDB(fdw_config(), db))
        db.server_options["use_remote_estimate"] = "true"  # set by hand, not managed
        self.fdw.setup_fdw(FakeInfDB(fdw_config(server_options={}), db))
        self.assertNotIn("extensions", db.server_options)
        self.assertNotIn("fetch_size", db.server_options)
        self.assertEqual(db.server_options["use_remote_estimate"], "true")

    def test_backslash_and_quote_in_password_survive(self):
        central = {"host": "central", "port": 5432, "db": "infdb", "user": "reader", "password": "a\\'b"}
        infdb = FakeInfDB(fdw_config(central_db=central))
        self.fdw.setup_fdw(infdb)
        self.assertEqual(infdb.db.mapping_options["password"], "a\\'b")
        self.assertIn("password E'a\\\\''b'", infdb.db.cursor_statements[0])

    def test_invalid_option_name_is_rejected(self):
        infdb = FakeInfDB(fdw_config(server_options={"fetch_size '1'); DROP TABLE x; --": "1"}))
        with self.assertRaises(ValueError):
            self.fdw.setup_fdw(infdb)

    def test_password_is_quoted_and_kept_out_of_execute_query(self):
        central = {"host": "central", "port": 5432, "db": "infdb", "user": "reader", "password": "it's"}
        infdb = FakeInfDB(fdw_config(central_db=central))
        self.fdw.setup_fdw(infdb)
        self.assertEqual(infdb.db.mapping_options["password"], "it's")
        self.assertIn("password E'it''s'", infdb.db.cursor_statements[0])
        self.assertFalse([s for s in infdb.db.statements if "it''s" in s or "it's" in s])

    def test_empty_password_is_read_from_the_environment(self):
        central = {"host": "central", "port": 5432, "db": "infdb", "user": "reader", "password": ""}
        infdb = FakeInfDB(fdw_config(central_db=central))
        with mock.patch.dict("os.environ", {"FDW_CENTRAL_DB_PASSWORD": "from-env"}):
            self.fdw.setup_fdw(infdb)
        self.assertEqual(infdb.db.mapping_options["password"], "from-env")

    def test_missing_password_fails_before_touching_the_database(self):
        central = {"host": "central", "port": 5432, "db": "infdb", "user": "reader", "password": None}
        infdb = FakeInfDB(fdw_config(central_db=central))
        with mock.patch.dict("os.environ", {}, clear=True):
            with self.assertRaises(ValueError):
                self.fdw.setup_fdw(infdb)
        self.assertEqual(infdb.db.statements, [])

    def test_schema_import_and_read_only_grants(self):
        infdb = FakeInfDB(fdw_config())
        self.fdw.setup_fdw(infdb)
        sql = "\n".join(infdb.db.statements)
        self.assertIn('DROP SCHEMA IF EXISTS "opendata_fdw" CASCADE;', sql)
        self.assertIn('IMPORT FOREIGN SCHEMA "opendata" FROM SERVER "infdb_central_server" INTO "opendata_fdw";', sql)
        self.assertIn('GRANT SELECT ON ALL TABLES IN SCHEMA "opendata_fdw" TO PUBLIC;', sql)
        self.assertNotIn("ALL PRIVILEGES", sql)

    def test_all_steps_run_in_one_transaction(self):
        infdb = FakeInfDB(fdw_config())
        self.fdw.setup_fdw(infdb)
        self.assertEqual(infdb.db.statements[0], "BEGIN;")
        self.assertEqual(infdb.db.statements[-1], "COMMIT;")

    def test_failed_first_run_leaves_nothing_behind(self):
        db = FakeDB()
        db.fail_on = "IMPORT FOREIGN SCHEMA"
        with self.assertRaises(RuntimeError):
            self.fdw.setup_fdw(FakeInfDB(fdw_config(), db))
        self.assertIn("ROLLBACK;", db.statements)
        self.assertIsNone(db.server_options)
        self.assertIsNone(db.mapping_options)

    def test_failed_rerun_keeps_the_working_server(self):
        db = FakeDB()
        self.fdw.setup_fdw(FakeInfDB(fdw_config(), db))
        before = (copy.deepcopy(db.server_options), copy.deepcopy(db.mapping_options))
        db.fail_on = "IMPORT FOREIGN SCHEMA"
        moved = fdw_config(central_db={"host": "unreachable", "port": 1, "db": "infdb", "user": "x", "password": "y"})
        with self.assertRaises(RuntimeError):
            self.fdw.setup_fdw(FakeInfDB(moved, db))
        self.assertEqual((db.server_options, db.mapping_options), before)
        self.assertFalse([s for s in db.statements if s.startswith("DROP SERVER")])

    def test_user_mapping_error_does_not_repeat_the_password(self):
        db = FakeDB()
        db.cursor_error = Exception("syntax error\nLINE 1: ... OPTIONS (user 'reader', password 'secret')")
        with self.assertRaises(RuntimeError) as raised:
            self.fdw.setup_fdw(FakeInfDB(fdw_config(), db))
        self.assertNotIn("secret", str(raised.exception))
        self.assertIsNone(raised.exception.__cause__)
        self.assertTrue(raised.exception.__suppress_context__)


if __name__ == "__main__":
    unittest.main()
