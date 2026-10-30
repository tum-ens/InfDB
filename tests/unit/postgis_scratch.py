"""Disposable PostGIS databases for tests that run the tools' real SQL files.

Opt in by pointing INFDB_TEST_POSTGIS_DSN at a throwaway PostGIS server, e.g.

    docker run -d --name infdb-sqltest -p 127.0.0.1:55443:5432 \
        -e POSTGRES_PASSWORD=postgres postgis/postgis:16-3.4
    INFDB_TEST_POSTGIS_DSN=postgresql://postgres:postgres@127.0.0.1:55443/postgres pytest tests/unit

Every test gets its own database, which is dropped afterwards.
"""

import contextlib
import os
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import psycopg2
from psycopg2.extensions import connection as Connection
from psycopg2.extensions import make_dsn

ROOT = Path(__file__).resolve().parents[2]
DSN = os.environ.get("INFDB_TEST_POSTGIS_DSN")
SKIP_REASON = "Set INFDB_TEST_POSTGIS_DSN to a disposable PostGIS server to run SQL tests"


def connect(dsn: str) -> Connection:
    """Connects like pyinfdb's InfdbClient: autocommit, one execute per SQL file."""
    conn = psycopg2.connect(dsn)
    conn.autocommit = True
    return conn


@contextlib.contextmanager
def scratch_database() -> Iterator[str]:
    """Creates an empty PostGIS database with the import's changelog and yields its DSN."""
    assert DSN, SKIP_REASON
    name = f"infdb_sqltest_{uuid.uuid4().hex[:12]}"
    admin = connect(DSN)
    try:
        with admin.cursor() as cur:
            cur.execute(f'CREATE DATABASE "{name}"')
        dsn = make_dsn(DSN, dbname=name)
        conn = connect(dsn)
        try:
            with conn.cursor() as cur:
                cur.execute("CREATE EXTENSION IF NOT EXISTS postgis")
            run_sql_file(conn, "services/infdb-import/sql/changelog.sql")
        finally:
            conn.close()
        yield dsn
    finally:
        with admin.cursor() as cur:
            cur.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        admin.close()


def run_sql_file(conn: Connection, path: str, **params: Any) -> None:
    """Formats a repository SQL file like InfdbClient.execute_sql_files and runs it."""
    sql = (ROOT / path).read_text(encoding="utf-8")
    with conn.cursor() as cur:
        cur.execute(sql.format(**params) if params else sql)


def execute(conn: Connection, sql: str) -> None:
    with conn.cursor() as cur:
        cur.execute(sql)


def query(conn: Connection, sql: str) -> list[tuple[Any, ...]]:
    with conn.cursor() as cur:
        cur.execute(sql)
        return cur.fetchall()
