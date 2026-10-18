"""Opt-in provider resolver/FDW integration test against disposable PostgreSQL.

Copy .example.env to .env, configure its INFDB_PROVIDER_TEST_* values for a
disposable database, then run:

    uv run pytest tests/integration/test_provider_integration.py -q

The test creates randomly named schemas and an FDW server, imports fixture
tables as actual foreign tables, and drops only those test resources in a
finally block. It is skipped unless INFDB_PROVIDER_TEST_DISPOSABLE=1 is set.
"""

import logging
import os
import uuid
from pathlib import Path

import pytest
from dotenv import load_dotenv
from pyinfdb.client import InfdbClient

load_dotenv(Path(__file__).with_name(".env"), override=False)


class DisposableDatabaseConfig:
    """InfdbClient config adapter backed only by explicit integration-test env vars."""

    def get_db_parameters(self):
        required = {
            "host": "INFDB_PROVIDER_TEST_HOST",
            "exposed_port": "INFDB_PROVIDER_TEST_PORT",
            "db": "INFDB_PROVIDER_TEST_DB",
            "user": "INFDB_PROVIDER_TEST_USER",
            "password": "INFDB_PROVIDER_TEST_PASSWORD",
        }
        missing = [variable for variable in required.values() if not os.getenv(variable)]
        if missing:
            raise ValueError(
                "Missing disposable database settings: " + ", ".join(missing)
            )
        return {
            "host": os.environ[required["host"]],
            "exposed_port": int(os.environ[required["exposed_port"]]),
            "db": os.environ[required["db"]],
            "user": os.environ[required["user"]],
            "password": os.environ[required["password"]],
        }


def _sql_literal(value: object) -> str:
    """Quote a value embedded in a PostgreSQL utility statement."""
    return "'" + str(value).replace("'", "''") + "'"


pytestmark = pytest.mark.skipif(
    os.getenv("INFDB_PROVIDER_TEST_DISPOSABLE") != "1",
    reason="Set INFDB_PROVIDER_TEST_DISPOSABLE=1 to run against a disposable PostgreSQL database.",
)


def test_scope_aware_provider_resolution_and_sql_execution():
    logger = logging.getLogger("provider-integration-test")
    logger.addHandler(logging.NullHandler())
    db = InfdbClient(DisposableDatabaseConfig(), logger)

    suffix = uuid.uuid4().hex
    local_schema = f"provider_test_{suffix}_local"
    remote_schema = f"provider_test_{suffix}_remote"
    fdw_schema = f"provider_test_{suffix}_fdw"
    server_name = f"provider_test_{suffix}_server"
    candidate_schemas = [local_schema, fdw_schema]
    schemas_created = []
    server_created = False
    user_mapping_created = False

    try:
        extension = db.execute_query(
            "SELECT 1 FROM pg_extension WHERE extname = 'postgres_fdw';"
        )
        if not extension:
            pytest.skip("postgres_fdw extension is not installed in the disposable database.")

        for schema in (local_schema, remote_schema):
            db.execute_query(f'CREATE SCHEMA "{schema}";')
            schemas_created.append(schema)

        # Use a non-default coverage key on the main relation to verify
        # gemeindeschluessel detection as well as provider fallback/precedence.
        for schema in (local_schema, remote_schema):
            db.execute_query(
                f'CREATE TABLE "{schema}".buildings '
                "(id integer, gemeindeschluessel text NOT NULL, name text NOT NULL);"
            )
            db.execute_query(
                f'CREATE TABLE "{schema}".scope (ags text NOT NULL);'
            )
            db.execute_query(
                f'CREATE TABLE "{schema}".scope_only (id integer, label text);'
            )

        db.execute_query(
            f'INSERT INTO "{local_schema}".buildings VALUES '
            "(1, 'LOCAL_ONLY', 'local'), "
            "(2, 'OVERLAP', 'local-precedence');"
        )
        db.execute_query(
            f'INSERT INTO "{remote_schema}".buildings VALUES '
            "(3, 'FDW_ONLY', 'fdw'), "
            "(4, 'OVERLAP', 'fdw-duplicate');"
        )
        db.execute_query(
            f'INSERT INTO "{local_schema}".scope VALUES '
            "('LOCAL_SCOPE'), ('SHARED_SCOPE');"
        )
        db.execute_query(
            f'INSERT INTO "{remote_schema}".scope VALUES '
            "('FDW_SCOPE'), ('SHARED_SCOPE');"
        )
        db.execute_query(
            f'INSERT INTO "{local_schema}".scope_only VALUES (1, \'local\');'
        )
        db.execute_query(
            f'INSERT INTO "{remote_schema}".scope_only VALUES (2, \'fdw\');'
        )

        # Point postgres_fdw back at this disposable database. Using the
        # server-side address/port avoids confusing the host's localhost port
        # mapping with the database container's listening endpoint.
        server_address = db.execute_query(
            "SELECT inet_server_addr()::text, inet_server_port();"
        )[0]
        if server_address[0] is None:
            pytest.skip("The integration connection must use TCP, not a Unix socket.")
        remote_host, remote_port = server_address
        database_params = db.db_params
        db.execute_query(
            "CREATE SERVER "
            f'"{server_name}" FOREIGN DATA WRAPPER postgres_fdw '
            f"OPTIONS (host {_sql_literal(remote_host)}, "
            f"port {_sql_literal(remote_port)}, "
            f"dbname {_sql_literal(database_params['db'])});"
        )
        server_created = True
        db.execute_query(
            "CREATE USER MAPPING FOR CURRENT_USER "
            f'SERVER "{server_name}" '
            f"OPTIONS (user {_sql_literal(database_params['user'])}, "
            f"password {_sql_literal(database_params['password'])});"
        )
        user_mapping_created = True

        db.execute_query(f'CREATE SCHEMA "{fdw_schema}";')
        schemas_created.append(fdw_schema)
        db.execute_query(
            f'IMPORT FOREIGN SCHEMA "{remote_schema}" '
            f'LIMIT TO ("buildings", "scope", "scope_only") '
            f'FROM SERVER "{server_name}" INTO "{fdw_schema}";'
        )
        foreign_relation = db.execute_query(
            "SELECT c.relkind FROM pg_class c "
            "JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname=%s AND c.relname='buildings';",
            (fdw_schema,),
        )
        assert foreign_relation == [("f",)]

        requested_ags = ["LOCAL_ONLY", "FDW_ONLY", "OVERLAP"]
        plan = db.resolve_providers(
            "buildings",
            {"ags": requested_ags},
            candidate_schemas,
        )
        assert plan["per_ags"] == {
            "LOCAL_ONLY": local_schema,
            "FDW_ONLY": fdw_schema,
            "OVERLAP": local_schema,
        }
        assert plan["ags_columns"][local_schema] == "gemeindeschluessel"
        assert plan["mode"] == "combined"

        formatted_sql = db._format_sql(
            """
            SELECT gemeindeschluessel, name
            FROM {input_schema}.buildings AS provider_buildings
            WHERE provider_buildings.gemeindeschluessel = ANY(%s)
            ORDER BY gemeindeschluessel
            """,
            {
                "input_schemas": candidate_schemas,
                "scope": {"ags": requested_ags},
            },
        )
        assert "__infdb_input_schema__" not in formatted_sql
        rows = db.execute_query(formatted_sql, (requested_ags,))
        assert rows == [
            ("FDW_ONLY", "fdw"),
            ("LOCAL_ONLY", "local"),
            ("OVERLAP", "local-precedence"),
        ]

        # A relation without an AGS-like column must use each provider schema's
        # imported scope relation instead of guessing based on table names.
        scope_plan = db.resolve_providers(
            "scope_only",
            {"ags": ["LOCAL_SCOPE", "FDW_SCOPE", "SHARED_SCOPE"]},
            candidate_schemas,
        )
        assert scope_plan["per_ags"] == {
            "LOCAL_SCOPE": local_schema,
            "FDW_SCOPE": fdw_schema,
            "SHARED_SCOPE": local_schema,
        }

        missing_plan = db.resolve_providers(
            "buildings",
            {"ags": ["NOT_PRESENT"]},
            candidate_schemas,
        )
        assert missing_plan["per_ags"]["NOT_PRESENT"] is None
    finally:
        try:
            for schema in reversed(schemas_created):
                db.execute_query(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE;')
        finally:
            try:
                if user_mapping_created:
                    db.execute_query(
                        f'DROP USER MAPPING IF EXISTS FOR CURRENT_USER SERVER "{server_name}";'
                    )
            finally:
                try:
                    if server_created:
                        db.execute_query(f'DROP SERVER IF EXISTS "{server_name}" CASCADE;')
                finally:
                    db.close()
