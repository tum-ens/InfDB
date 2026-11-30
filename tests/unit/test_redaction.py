"""Passwords and tokens stay out of log messages; special characters survive in connection URLs."""

import importlib.util
import logging
import sys
import unittest
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import MagicMock, patch
from urllib.parse import unquote, urlparse

import pyinfdb
from pyinfdb.client import InfdbClient
from pyinfdb.redaction import MASK, mask_db_params, redact, redact_command

SOURCE = Path(__file__).resolve().parents[2] / "services/infdb-import/src"
PASSWORD = "s3cr@t:/#p'w"
TOKEN = "webdav-token-123"


def load_utils():
    package = ModuleType("redaction_fixture")
    package.__path__ = [str(SOURCE)]
    dependencies = {
        "redaction_fixture": package,
        "chardet": ModuleType("chardet"),
        "geopandas": SimpleNamespace(GeoDataFrame=object),
        "psycopg2": ModuleType("psycopg2"),
        "requests": ModuleType("requests"),
        "bs4": SimpleNamespace(BeautifulSoup=object),
        "pySmartDL": SimpleNamespace(SmartDL=object),
        "pyinfdb": pyinfdb,
    }
    with patch.dict(sys.modules, dependencies):
        spec = importlib.util.spec_from_file_location(package.__name__ + ".utils", SOURCE / "utils.py")
        if spec is None or spec.loader is None:
            raise RuntimeError("Missing fixture loader")
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
    return module


class RedactionTest(unittest.TestCase):
    def test_mask_db_params_hides_password_only(self):
        params = {"user": "infdb", "password": PASSWORD, "host": "db", "exposed_port": 5432}
        masked = mask_db_params(params)
        self.assertEqual(masked, {"user": "infdb", "password": MASK, "host": "db", "exposed_port": 5432})
        self.assertEqual(params["password"], PASSWORD)

    def test_redact_known_values_uri_and_key_value(self):
        text = (
            f"citydb import -p {PASSWORD} postgresql://infdb:other@db:5432/infdb "
            f"PG:host=db password=third PGPASSWORD=fourth token {TOKEN}"
        )
        result = redact(text, [PASSWORD, TOKEN, None])
        for secret in (PASSWORD, "other", "third", "fourth", TOKEN):
            self.assertNotIn(secret, result)
        self.assertIn("postgresql://infdb:***@db:5432/infdb", result)

    def test_plain_urls_stay_readable(self):
        for url in ("http://localhost:8080/data/a@b.tif", "https://example.org/x?mail=a@b.de"):
            self.assertEqual(redact(url), url)

    def test_command_list_is_redacted_before_quoting(self):
        line = redact_command(["citydb", "import", "-p", PASSWORD, "file name.gml"], [PASSWORD])
        self.assertNotIn("p'", line)
        self.assertIn("'file name.gml'", line)
        self.assertIn(MASK, line)

    def test_sql_user_mapping_password_literals_are_redacted(self):
        sql_create = (
            "CREATE USER MAPPING FOR CURRENT_USER SERVER infdb_central_server "
            "OPTIONS (user 'central_reader', password 's3cr@t''pw');"
        )
        sql_alter = (
            'ALTER USER MAPPING FOR CURRENT_USER SERVER "infdb_central_server" '
            "OPTIONS (SET \"password\" 's3cr@t''pw');"
        )
        sql_escape = (
            "CREATE USER MAPPING FOR CURRENT_USER SERVER infdb_central_server "
            r"OPTIONS (user 'u', password E's3cr\\et\'pw');"
        )
        sql_dollar = "ALTER ROLE infdb_fdw PASSWORD $tag$s3cr@t_dollar$tag$;"
        sql_comment = "ALTER ROLE infdb_fdw PASSWORD /* note */ 's3cr@t_comment';"
        for statement in (sql_create, sql_alter, sql_escape, sql_dollar, sql_comment):
            masked = redact(statement, ["pass"])
            self.assertNotIn("s3cr", masked)
            self.assertIn(f"'{MASK}'", masked)

    def test_execute_query_debug_logs_redact_or_suppress_passwords(self):
        records: list[str] = []
        logger = logging.getLogger("client-redaction-test")
        logger.handlers = []
        logger.propagate = False
        logger.setLevel(logging.DEBUG)
        handler = logging.Handler()
        handler.emit = lambda record: records.append(record.getMessage())  # type: ignore[method-assign]
        logger.addHandler(handler)

        class FakeCursor:
            description = None

            def execute(self, query, params=None):
                pass

        client = InfdbClient.__new__(InfdbClient)
        client.cur = FakeCursor()  # type: ignore[assignment]
        client.log = logger
        client.db_params = {"password": "pass"}

        client.execute_query("ALTER USER MAPPING FOR CURRENT_USER SERVER s OPTIONS (SET \"password\" 'fdw''secret');")
        client.execute_query(
            "CREATE USER MAPPING FOR CURRENT_USER SERVER s OPTIONS (user 'u', password 'fdw''secret');",
            log_query=False,
        )
        joined = "\n".join(records)
        self.assertNotIn("fdw''secret", joined)
        self.assertIn("Executed sensitive SQL statement", joined)

    def test_fdw_setup_suppresses_password_logs_and_probes_remote_readability(self):
        spec = importlib.util.spec_from_file_location("infdb_fdw_setup_test", SOURCE / "infdb_fdw_setup.py")
        assert spec is not None and spec.loader is not None
        fdw_mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(fdw_mod)

        calls: list[tuple[str, bool]] = []

        class FakeDB:
            def __init__(self, fail_probe: bool = False):
                self.fail_probe = fail_probe

            def execute_query(self, query, params=None, *, log_query=True):
                calls.append((query, log_query))
                if "FROM pg_user_mapping" in query:
                    return [(["user=u", "password=old"],)]
                if "FROM pg_class" in query:
                    return [(1,)]
                if "LIMIT 1" in query and self.fail_probe:
                    raise PermissionError("permission denied for schema citydb")
                return []

        fdw_mod._set_mapping_option(FakeDB(), "infdb_central_server", "password", "top-secret-pw")
        self.assertTrue(any("ALTER USER MAPPING" in q and log_q is False for q, log_q in calls))
        # Numeric YAML passwords must still adapt as SQL string literals.
        self.assertEqual(fdw_mod._quote_literal(123456), "'123456'")

        calls.clear()
        fdw_mod._validate_required_tables(FakeDB(fail_probe=False), [("citydb", "citydb_fdw")])
        self.assertTrue(any('SELECT 1 FROM "citydb_fdw"."feature" LIMIT 1;' in q for q, _ in calls))

        with self.assertRaisesRegex(RuntimeError, "not readable from the remote server"):
            fdw_mod._validate_required_tables(FakeDB(fail_probe=True), [("citydb", "citydb_fdw")])

    def test_engine_url_keeps_driver_and_special_characters(self):
        client = InfdbClient.__new__(InfdbClient)
        client.db_params = {"user": "infdb", "password": PASSWORD, "host": "db", "exposed_port": 5432, "db": "infdb"}
        url = client.get_db_engine().url
        self.assertEqual(url.drivername, "postgresql+psycopg2")
        self.assertEqual(url.password, PASSWORD)
        self.assertEqual(url.host, "db")
        self.assertNotIn(PASSWORD, str(client))


class ImportLoggingTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.utils = load_utils()

    def setUp(self):
        self.records = []
        logger = logging.getLogger("redaction-test")
        logger.handlers = []
        logger.propagate = False
        logger.setLevel(logging.DEBUG)
        handler = logging.Handler()
        handler.emit = lambda record: self.records.append(record.getMessage())  # type: ignore[method-assign]
        logger.addHandler(handler)
        self.infdb = SimpleNamespace(
            get_worker_logger=lambda: logger,
            get_db_parameters_dict=lambda: {
                "user": "infdb",
                "password": PASSWORD,
                "host": "db",
                "exposed_port": 5432,
                "db": "infdb",
            },
        )

    def test_command_and_output_are_redacted(self):
        uri = self.utils._pg_connstring_for_psql(self.infdb)
        with patch.dict("os.environ", {"WEBDAV_NEED_INTERNAL_ACCESS_TOKEN": TOKEN}):
            rc = self.utils.infdb_do_cmd(self.infdb, ["echo", "-p", PASSWORD, uri, TOKEN])
        self.assertEqual(rc, 0)
        log = "\n".join(self.records)
        self.assertIn("Executing command", log)
        for secret in (PASSWORD, TOKEN, uri.split("@")[0].split(":")[-1]):
            self.assertNotIn(secret, log)

    def test_psql_uri_escapes_password(self):
        parsed = urlparse(self.utils._pg_connstring_for_psql(self.infdb))
        self.assertEqual(unquote(parsed.password or ""), PASSWORD)
        self.assertEqual(parsed.hostname, "db")
        self.assertEqual(parsed.port, 5432)

    def test_quoted_libpq_key_value_password_is_redacted(self):
        text = "host=db port=5432 password = 'my spaced secret' dbname=infdb PGPASSWORD = \"another secret\""
        cleaned = redact(text)
        self.assertNotIn("my spaced secret", cleaned)
        self.assertNotIn("another secret", cleaned)
        self.assertIn("password=***", cleaned)
        self.assertIn("PGPASSWORD=***", cleaned)

    def test_unquoted_passphrase_continued_sql_literal_and_gdal_quoting(self):
        passphrase = "alpha bravo charlie"
        cmd_line = redact_command(["ogr2ogr", f"PG:host=db password={passphrase}"], [passphrase])
        self.assertNotIn("alpha", cmd_line)
        self.assertNotIn("bravo", cmd_line)
        self.assertNotIn("charlie", cmd_line)

        continued_sql = "ALTER ROLE infdb_fdw PASSWORD 'first_part'\n  'second_part';"
        masked_sql = redact(continued_sql, ["pass"])
        self.assertNotIn("first_part", masked_sql)
        self.assertNotIn("second_part", masked_sql)

        spaced_infdb = SimpleNamespace(
            get_db_parameters_dict=lambda: {
                "user": "infdb",
                "password": "alpha 'bravo' \\charlie",
                "host": "db",
                "exposed_port": 5432,
                "db": "infdb",
            }
        )
        gdal_dsn = self.utils._pg_connstring_for_gdal(spaced_infdb)
        self.assertIn(r"password='alpha \'bravo\' \\charlie'", gdal_dsn)
        masked_gdal = redact(gdal_dsn)
        self.assertNotIn("alpha", masked_gdal)
        self.assertNotIn("bravo", masked_gdal)
        self.assertNotIn("charlie", masked_gdal)

    def test_client_execute_query_suppresses_bound_param_values_at_debug(self):
        secret = r"pw\with'quotes"
        other_secret = "bound-api-token-999"
        records = []
        logger = logging.getLogger("client-param-redaction-test")
        logger.handlers = []
        logger.propagate = False
        logger.setLevel(logging.DEBUG)
        handler = logging.Handler()
        handler.emit = lambda record: records.append(record.getMessage())  # type: ignore[method-assign]
        logger.addHandler(handler)
        client = object.__new__(InfdbClient)
        client.log = logger
        client.db_params = {"password": secret}
        client.cur = MagicMock(description=None)
        client.execute_query("SELECT %s, %s", (secret, other_secret))
        log = "\n".join(records)
        self.assertNotIn(secret, log)
        self.assertNotIn(repr(secret), log)
        self.assertNotIn(other_secret, log)
        self.assertIn("***", log)


if __name__ == "__main__":
    unittest.main()
