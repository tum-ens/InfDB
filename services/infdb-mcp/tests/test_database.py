"""Verify connection/transaction boundaries with a recording driver double."""

import sys
import unittest
from dataclasses import replace
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from config import Settings
from database import COLUMNS, ROLE_CHECK, Database, json_value


class RecordingCursor:
    def __init__(self, rows, unsafe=False, failure=False):
        self.rows = rows
        self.unsafe = unsafe
        self.failure = failure
        self.statements = []
        self.description = [SimpleNamespace(name="value")]
        self.row_index = 0

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def execute(self, query, params=None):
        self.statements.append((query, params))
        if self.failure and query.startswith("SELECT * FROM ("):
            raise RuntimeError("query failure")

    def fetchone(self):
        if self.statements[-1][0] == ROLE_CHECK:
            return (self.unsafe,)
        if self.row_index == len(self.rows):
            return None
        row = self.rows[self.row_index]
        self.row_index += 1
        return row

    def fetchmany(self, size):
        return self.rows[:size]


class DatabaseTest(unittest.TestCase):
    def setUp(self):
        self.settings = Settings("db", 5432, "infdb", "reader", "test-password", max_rows=2, timeout_ms=1234)
        self.cursor = RecordingCursor([(1,), (2,), (3,), (4,)])
        self.connection = Mock()
        self.connection.cursor.return_value = self.cursor
        self.connect = Mock(return_value=self.connection)
        self.database = Database(self.settings, connect=self.connect)

    def test_read_only_transaction_timeout_and_server_side_row_limit(self):
        result = self.database.query("SELECT value FROM basedata.a; -- trailing")
        self.assertEqual(
            result,
            {
                "columns": ["value"],
                "rows": [[1], [2]],
                "row_count": 2,
                "truncated": True,
                "limit": 2,
            },
        )
        self.assertTrue(self.connection.read_only)
        self.assertEqual(
            self.cursor.statements[:4],
            [
                ("SET TRANSACTION READ ONLY", None),
                ("SET LOCAL statement_timeout = 1234", None),
                ("SET LOCAL lock_timeout = 1234", None),
                ("SET LOCAL search_path = pg_catalog", None),
            ],
        )
        self.assertEqual(self.cursor.statements[4], (ROLE_CHECK, ()))
        self.assertEqual(
            self.cursor.statements[-1],
            (
                "SELECT * FROM (\nSELECT value FROM basedata.a\n) AS infdb_result LIMIT %s",
                (3,),
            ),
        )
        self.assertEqual(self.connect.call_args.kwargs["user"], "reader")
        self.assertIn("default_transaction_read_only=on", self.connect.call_args.kwargs["options"])
        self.assertIn("standard_conforming_strings=on", self.connect.call_args.kwargs["options"])
        self.connection.rollback.assert_called_once()
        self.connection.close.assert_called_once()
        self.connection.commit.assert_not_called()
        self.connection.cursor.assert_any_call(name="infdb_result")

    def test_requested_limit_and_non_truncated_result(self):
        self.cursor.rows = [(1,)]
        result = self.database.query("SELECT 1", limit=1)
        self.assertEqual(result["rows"], [[1]])
        self.assertFalse(result["truncated"])
        self.assertEqual(self.cursor.statements[-1][1], (2,))

    def test_rejected_sql_and_limits_never_connect(self):
        for query, limit in (("DELETE FROM a", None), ("SELECT nextval('s')", None), ("SELECT 1", 3)):
            with self.subTest(query=query, limit=limit):
                with self.assertRaises(ValueError):
                    self.database.query(query, limit)
        self.connect.assert_not_called()

    def test_unsafe_role_is_rejected_before_user_sql(self):
        self.cursor.unsafe = True
        with self.assertRaises(PermissionError):
            self.database.query("SELECT 1")
        self.assertFalse(any(query.startswith("SELECT * FROM (") for query, _ in self.cursor.statements))
        self.connection.rollback.assert_called_once()
        self.connection.close.assert_called_once()

    def test_typed_literals_are_rejected_before_connecting(self):
        for query in ("SELECT public.side_effect_type 'a'", "SELECT pg_catalog.text 'a'"):
            with self.subTest(query=query), self.assertRaises(ValueError):
                self.database.query(query)
        self.connect.assert_not_called()

    def test_failure_also_rolls_back_and_closes(self):
        self.cursor.failure = True
        with self.assertRaises(RuntimeError):
            self.database.query("SELECT 1")
        self.connection.rollback.assert_called_once()
        self.connection.close.assert_called_once()
        self.connection.commit.assert_not_called()

    def test_metadata_names_are_values_and_percent_literals_survive_binding(self):
        malicious = "a'; DROP TABLE buildings; --"
        self.database.read(COLUMNS, (malicious, 'table"name'))
        self.assertEqual(self.cursor.statements[-1][1], (malicious, 'table"name', 3))
        self.assertNotIn(malicious, self.cursor.statements[-1][0])
        self.database.query("SELECT 7 % 3, 'value%s' FROM a WHERE name LIKE '%test%'")
        self.assertIn("SELECT 7 %% 3, 'value%%s'", self.cursor.statements[-1][0])
        self.assertIn("LIKE '%%test%%'", self.cursor.statements[-1][0])

    def test_json_conversion_preserves_decimal_precision(self):
        value = [Decimal("123.4567890123456789"), datetime(2026, 10, 3), memoryview(b"\x01\xff")]
        self.assertEqual(json_value(value), ["123.4567890123456789", "2026-10-03T00:00:00", "01ff"])

    def test_oversized_text_json_and_binary_cells_fail_and_close(self):
        for value in ("a" * 1_048_576, b"a" * 1_048_576, {"payload": "a" * 1_048_576}):
            with self.subTest(kind=type(value).__name__):
                self.connection.reset_mock()
                self.cursor.row_index = 0
                self.cursor.rows = [(value,)]
                with self.assertRaisesRegex(ValueError, "byte budget"):
                    self.database.query("SELECT payload FROM basedata.a")
                self.connection.rollback.assert_called_once()
                self.connection.close.assert_called_once()
                self.connection.commit.assert_not_called()

    def test_response_budget_stops_fetching_before_all_rows(self):
        self.database.settings = replace(self.settings, max_rows=100)
        self.cursor.rows = [(b"a" * 16_384,)] * 40
        with self.assertRaisesRegex(ValueError, "byte budget"):
            self.database.query("SELECT payload FROM basedata.a")
        self.assertLess(self.cursor.row_index, len(self.cursor.rows))

    def test_binary_size_is_checked_before_hex_conversion(self):
        class OversizedBytes(bytes):
            def hex(self):
                raise AssertionError("Oversized binary data must not be copied to hex.")

        with self.assertRaisesRegex(ValueError, "byte budget"):
            json_value(OversizedBytes(b"a" * 1_048_576))

    def test_cell_budget_includes_json_escaping_and_nested_values(self):
        self.assertEqual(json_value("a" * 65_534), "a" * 65_534)
        for value in ("a" * 65_535, "ü" * 11_000, ["a" * 33_000] * 2):
            with self.subTest(kind=type(value).__name__), self.assertRaisesRegex(ValueError, "byte budget"):
                json_value(value)


if __name__ == "__main__":
    unittest.main()
