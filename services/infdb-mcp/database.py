"""Bounded reads with fresh, always rolled-back PostgreSQL transactions."""

import json
from collections.abc import Callable
from datetime import date, datetime, time
from decimal import Decimal
from typing import Any
from uuid import UUID

from config import Settings
from policy import row_limit, validate_select

MAX_CELL_BYTES = 65_536
MAX_RESULT_BYTES = 1_048_576

SCHEMAS = """
SELECT n.nspname AS schema_name
FROM pg_catalog.pg_namespace AS n
WHERE pg_catalog.left(n.nspname, 3) <> 'pg_' AND n.nspname <> 'information_schema'
  AND pg_catalog.has_schema_privilege(current_user, n.oid, 'USAGE')
ORDER BY n.nspname
"""
TABLES = """
SELECT c.relname AS table_name,
       CASE c.relkind WHEN 'v' THEN 'view' WHEN 'm' THEN 'materialized view'
            WHEN 'f' THEN 'foreign table' ELSE 'table' END AS table_type
FROM pg_catalog.pg_class AS c
JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace
WHERE n.nspname = %s AND c.relkind IN ('r', 'p', 'v', 'm', 'f')
  AND pg_catalog.has_schema_privilege(current_user, n.oid, 'USAGE')
  AND pg_catalog.has_table_privilege(current_user, c.oid, 'SELECT')
ORDER BY c.relname
"""
COLUMNS = """
SELECT a.attname AS column_name,
       pg_catalog.format_type(a.atttypid, a.atttypmod) AS data_type,
       NOT a.attnotnull AS nullable,
       pg_catalog.col_description(c.oid, a.attnum) AS description
FROM pg_catalog.pg_attribute AS a
JOIN pg_catalog.pg_class AS c ON c.oid = a.attrelid
JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace
WHERE n.nspname = %s AND c.relname = %s AND c.relkind IN ('r', 'p', 'v', 'm', 'f')
  AND a.attnum > 0 AND NOT a.attisdropped
  AND pg_catalog.has_schema_privilege(current_user, n.oid, 'USAGE')
  AND pg_catalog.has_table_privilege(current_user, c.oid, 'SELECT')
ORDER BY a.attnum
"""
ROLE_CHECK = """
SELECT r.rolsuper OR r.rolcreaterole OR r.rolcreatedb OR r.rolreplication OR r.rolbypassrls
       OR pg_catalog.has_database_privilege(current_user, current_database(), 'CREATE')
       OR EXISTS (
           SELECT 1 FROM pg_catalog.pg_namespace AS n
           WHERE pg_catalog.has_schema_privilege(current_user, n.oid, 'CREATE')
       )
       OR EXISTS (
           SELECT 1 FROM pg_catalog.pg_class AS c WHERE c.relkind = 'S'
             AND pg_catalog.has_sequence_privilege(current_user, c.oid, 'USAGE,UPDATE')
       )
       OR EXISTS (
           SELECT 1 FROM pg_catalog.pg_class AS c
           WHERE c.relkind IN ('r', 'p', 'v', 'm', 'f')
             AND pg_catalog.has_table_privilege(current_user, c.oid, 'INSERT,UPDATE,DELETE,TRUNCATE')
       ) AS unsafe
FROM pg_catalog.pg_roles AS r WHERE r.rolname = current_user
"""


def json_value(value, budget=None):
    budget = [MAX_CELL_BYTES] if budget is None else budget

    def consume(size):
        budget[0] -= size
        if budget[0] < 0:
            raise ValueError("Database result exceeds its byte budget; select smaller cells or fewer rows.")

    if isinstance(value, (list, tuple, dict)):
        # Each entry needs at least one JSON byte; reject huge containers before copying them.
        consume(2 + len(value))
        if isinstance(value, dict):
            result = {}
            for key, item in value.items():
                consume(1)  # colon
                result[json_value(str(key), budget)] = json_value(item, budget)
            return result
        return [json_value(item, budget) for item in value]
    if isinstance(value, (datetime, date, time)):
        value = value.isoformat()
    elif isinstance(value, (Decimal, UUID)):
        value = str(value)
    elif isinstance(value, (bytes, memoryview)):
        size = value.nbytes if isinstance(value, memoryview) else len(value)
        if size * 2 > budget[0]:
            consume(size * 2)
        value = bytes(value).hex()
    if isinstance(value, str) and len(value) > budget[0]:
        consume(len(value))
    # ASCII JSON accounting also bounds escaped/control/non-ASCII characters.
    consume(len(json.dumps(value, ensure_ascii=True, separators=(",", ":"))))
    return value


class Database:
    def __init__(self, settings: Settings, connect: Callable[..., Any] | None = None):
        self.settings = settings
        if connect is None:
            from psycopg import connect as psycopg_connect

            connect = psycopg_connect
        self.connect = connect

    def query(self, query, limit=None):
        # User SQL contains no driver parameters; literal percent signs must survive binding LIMIT.
        return self.read(validate_select(query).replace("%", "%%"), limit=limit)

    def read(self, query, params=(), limit=None):
        limit = row_limit(limit, self.settings.max_rows)
        connection = self.connect(
            host=self.settings.db_host,
            port=self.settings.db_port,
            dbname=self.settings.db_name,
            user=self.settings.db_role,
            password=self.settings.db_password,
            connect_timeout=5,
            application_name="infdb-mcp",
            options="-c default_transaction_read_only=on -c standard_conforming_strings=on",
        )
        try:
            connection.read_only = True
            with connection.cursor() as cursor:
                cursor.execute("SET TRANSACTION READ ONLY")
                # Integers are bounded by Settings; no user SQL is executed yet.
                cursor.execute(f"SET LOCAL statement_timeout = {self.settings.timeout_ms}")
                cursor.execute(f"SET LOCAL lock_timeout = {self.settings.timeout_ms}")
                cursor.execute("SET LOCAL search_path = pg_catalog")
                cursor.execute(ROLE_CHECK, ())
                role = cursor.fetchone()
                if role is None or role[0]:
                    raise PermissionError(
                        "MCP requires a non-privileged role without CREATE, table or sequence write privileges."
                    )
                # The validator rejects terminators; newlines contain trailing line comments.
                bounded = "SELECT * FROM (\n" + query + "\n) AS infdb_result LIMIT %s"
                # A named cursor fetches one row at a time instead of buffering the whole result in libpq.
                with connection.cursor(name="infdb_result") as result_cursor:
                    result_cursor.execute(bounded, tuple(params) + (limit + 1,))
                    budget = [MAX_RESULT_BYTES - 256]  # fixed result fields/envelope
                    columns = json_value([column.name for column in result_cursor.description], budget)
                    rows = []
                    truncated = False
                    for index in range(limit + 1):
                        row = result_cursor.fetchone()
                        if row is None:
                            break
                        if index == limit:
                            truncated = True
                            break
                        budget[0] -= 3 + len(row)  # row brackets and separators
                        converted = []
                        for value in row:
                            allowance = min(MAX_CELL_BYTES, budget[0])
                            cell_budget = [allowance]
                            converted.append(json_value(value, cell_budget))
                            budget[0] -= allowance - cell_budget[0]
                        rows.append(converted)
                return {
                    "columns": columns,
                    "rows": rows,
                    "row_count": len(rows),
                    "truncated": truncated,
                    "limit": limit,
                }
        finally:
            try:
                connection.rollback()
            finally:
                connection.close()
