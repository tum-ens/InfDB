"""Passwords and tokens stay out of log messages; special characters survive in connection URLs."""

import importlib.util
import logging
import sys
import unittest
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import patch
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


if __name__ == "__main__":
    unittest.main()
