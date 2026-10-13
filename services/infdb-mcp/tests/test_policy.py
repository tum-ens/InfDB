"""SQL-policy regressions without a database, network or MCP installation."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from policy import MAX_SQL_BYTES, row_limit, validate_select


class SelectPolicyTest(unittest.TestCase):
    def test_allowed_reads(self):
        queries = [
            "SELECT * FROM basedata.buildings",
            "select count(*), sum(area) from basedata.buildings",
            'SELECT "update", ";" FROM "My Schema"."My Table"',
            'SELECT ";"',
            "SELECT pg_catalog.round(avg(area)) FROM basedata.buildings",
            'SELECT "pg_catalog"."count"(*) FROM basedata.buildings',
            "SELECT a.id FROM basedata.a a JOIN basedata.b b ON (a.id = b.id)",
            "SELECT id FROM basedata.a WHERE id IN (SELECT id FROM basedata.b)",
            "SELECT (SELECT 1) UNION SELECT 2",
            "SELECT count(*) FILTER (WHERE area > 0) FROM basedata.buildings",
            "SELECT 1 /* outer /* inner */ comment */ + 2",
            "SELECT '; DELETE FROM basedata.a; pg_sleep(1)' AS text",
            "SELECT 'can''t write' AS text",
            r"SELECT 'back\slash' AS text",
            "SELECT 7 % 3",
        ]
        for query in queries:
            with self.subTest(query=query):
                self.assertEqual(validate_select(query), query)

    def test_removes_only_real_trailing_terminator_and_comments(self):
        self.assertEqual(validate_select("SELECT 1; -- comment"), "SELECT 1")
        self.assertEqual(validate_select("SELECT 1 -- comment"), "SELECT 1")
        self.assertEqual(validate_select("SELECT 1 /* comment */"), "SELECT 1")

    def test_rejects_typed_literals_even_with_whitespace_comments_or_modifiers(self):
        queries = [
            "SELECT public.side_effect_type 'a'",
            "SELECT pg_catalog.text 'a'",
            "SELECT text 'a'",
            'SELECT "public"."side_effect_type" \'a\'',
            "SELECT public.side_effect_type/* gap */'a'",
            "SELECT public.side_effect_type -- gap\n'a'",
            "SELECT date '2026-10-03'",
            "SELECT timestamp(3) '2026-10-03'",
            "SELECT interval '1 day'",
            "SELECT count(1) 'a'",
            "SELECT public.select 'a'",
            "SELECT like 'a'",
        ]
        for query in queries:
            with self.subTest(query=query), self.assertRaises(ValueError):
                validate_select(query)

    def test_plain_strings_in_expressions_remain_supported(self):
        queries = [
            "SELECT DISTINCT 'a'",
            "SELECT ALL 'a'",
            "SELECT CASE 'a' WHEN 'a' THEN 'b' ELSE 'c' END",
            "SELECT name FROM basedata.a WHERE name LIKE '%a%' OR name ILIKE '%b%'",
            "SELECT name FROM basedata.a WHERE name BETWEEN 'a' AND 'z'",
            "SELECT name FROM basedata.a WHERE name IS DISTINCT FROM 'a'",
            "SELECT lower('a'), 'b' || 'c'",
            "SELECT 'a'\n'b'",
        ]
        for query in queries:
            with self.subTest(query=query):
                self.assertEqual(validate_select(query), query)

    def test_rejects_mutations_and_bypass_attempts(self):
        queries = [
            "DELETE FROM basedata.a",
            "SELECT 1; DELETE FROM basedata.a",
            "SELECT 1; SELECT 2",
            "SELECT 1;;",
            "SELECT 1; COMMIT",
            "WITH deleted AS (DELETE FROM basedata.a RETURNING *) SELECT * FROM deleted",
            "WITH rows AS (SELECT 1) SELECT * FROM rows",
            "SELECT * INTO TEMP snapshot FROM basedata.a",
            "SELECT * FROM basedata.a FOR UPDATE",
            "SELECT * FROM basedata.a FOR SHARE",
            "COPY basedata.a TO STDOUT",
            "EXPLAIN ANALYZE DELETE FROM basedata.a",
            "SELECT pg_catalog.set_config('transaction_read_only', 'off', true)",
            "SELECT nextval('some_sequence')",
            "SELECT pg_advisory_lock(1)",
            "SELECT pg_read_file('/etc/passwd')",
            "SELECT pg_sleep(20)",
            "SELECT dblink_exec('connection', 'DELETE FROM a')",
            "SELECT public.count(*)",
            "SELECT public.pg_catalog.count(*)",
            "SELECT \"nextval\"('sequence')",
            "SELECT nextval /* hidden */ ('sequence')",
            "SELECT 1::public.side_effect_type",
            "SELECT CAST(1 AS text)",
            "SELECT 1 OPERATOR(public.+) 2",
            "SELECT $$; DELETE FROM a;$$",
            "SELECT E'escaped\\'quote'",
            "SELECT U&\"set\\005fconfig\"('statement_timeout', '0', true)",
            "SELECT 1 -- comment\r, nextval('sequence')\nFROM basedata.a",
            "SELECT 1 /* unclosed",
            "SELECT 'unclosed",
            "SELECT $1",
            "-- comment only",
        ]
        for query in queries:
            with self.subTest(query=query):
                with self.assertRaises(ValueError):
                    validate_select(query)

    def test_sql_byte_limit_and_empty_input(self):
        for query in ("", " ", None, "SELECT '" + "ü" * MAX_SQL_BYTES + "'"):
            with self.subTest(query=query if query is None else str(query)[:20]):
                with self.assertRaises(ValueError):
                    validate_select(query)

    def test_row_limits(self):
        self.assertEqual(row_limit(None, 100), 100)
        self.assertEqual(row_limit(1, 100), 1)
        self.assertEqual(row_limit(100, 100), 100)
        for limit in (0, -1, 101, True, 1.5, "10"):
            with self.subTest(limit=limit):
                with self.assertRaises(ValueError):
                    row_limit(limit, 100)


if __name__ == "__main__":
    unittest.main()
