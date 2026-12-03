"""The importer waits for a starting database, and the DB healthcheck only reports healthy over TCP (#163)."""

import sys
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_import_startup_schemas import load_utils  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]


class Logger:
    def __init__(self):
        self.lines = []

    def info(self, message, *args):
        self.lines.append(message % args if args else message)

    error = info


class FlakyDB:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute_query(self, query, params=None):
        return [(1,)]


class StartingInfDB:
    def __init__(self, failures):
        self.failures = failures
        self.calls = 0
        self.log = Logger()

    def get_worker_logger(self):
        return self.log

    def connect(self):
        self.calls += 1
        if self.calls <= self.failures:
            raise ConnectionError("the database system is starting up")
        return FlakyDB()


class DatabaseWaitTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.utils = load_utils()

    def test_waits_until_the_database_answers(self):
        infdb = StartingInfDB(failures=3)
        with patch.object(self.utils.time, "sleep") as sleep:
            self.utils.wait_for_database(infdb, attempts=5)
        self.assertEqual(infdb.calls, 4)
        self.assertEqual(sleep.call_count, 3)
        self.assertIn("Database is available.", infdb.log.lines)

    def test_gives_up_with_the_last_error(self):
        infdb = StartingInfDB(failures=10)
        with patch.object(self.utils.time, "sleep"), self.assertRaises(ConnectionError):
            self.utils.wait_for_database(infdb, attempts=3)
        self.assertEqual(infdb.calls, 3)

    def test_attempts_come_from_the_environment(self):
        infdb = StartingInfDB(failures=10)
        with (
            patch.object(self.utils.time, "sleep"),
            patch.dict("os.environ", {"INFDB_DB_WAIT_ATTEMPTS": "2"}),
            self.assertRaises(ConnectionError),
        ):
            self.utils.wait_for_database(infdb)
        self.assertEqual(infdb.calls, 2)

    def test_db_healthcheck_uses_tcp_and_a_start_period(self):
        compose = yaml.safe_load((ROOT / "services/infdb-db/compose.yml").read_text())
        check = next(service["healthcheck"] for service in compose["services"].values() if "healthcheck" in service)
        self.assertIn("-h 127.0.0.1", " ".join(check["test"]))
        self.assertIn("start_period", check)


if __name__ == "__main__":
    unittest.main()
