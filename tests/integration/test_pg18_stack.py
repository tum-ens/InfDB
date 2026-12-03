"""Live PostgreSQL 18 + 3DCityDB 5.1.4 integration tests.

Runs against the InfDB PostgreSQL 18 container (`infdb-db`) when reachable.
Skipped automatically when no PostgreSQL instance is reachable (matching
``tests/integration/test_api.py``), unless ``INFDB_REQUIRE_PG18_STACK_TESTS=1``
is set (kept separate from ``INFDB_REQUIRE_DB_TESTS`` so plain PostGIS CI
containers without TimescaleDB/3DCityDB are unaffected).
"""

from __future__ import annotations

import logging
import os
import uuid

import pytest
from psycopg2 import OperationalError
from pyinfdb.client import InfdbClient
from pyinfdb.config import InfdbConfig
from pyinfdb.db_compatibility import verify_server_stack

pytestmark = pytest.mark.integration


@pytest.fixture
def pg18_client(monkeypatch: pytest.MonkeyPatch):
    """Connect to the configured PostgreSQL database using env vars or test defaults."""
    defaults = {
        "SERVICES_POSTGRES_HOST": "localhost",
        "SERVICES_POSTGRES_EXPOSED_PORT": "54328",
        "SERVICES_POSTGRES_DB": "infdb",
        "SERVICES_POSTGRES_USER": "infdb_user",
        "SERVICES_POSTGRES_PASSWORD": "infdb",
        "SERVICES_POSTGRES_EPSG": "25832",
    }
    for key, val in defaults.items():
        if key not in os.environ:
            monkeypatch.setenv(key, val)

    cfg = InfdbConfig(tool_name="pg18-test", config_path=None, host=os.environ["SERVICES_POSTGRES_HOST"])
    log = logging.getLogger("test-pg18")
    try:
        client = InfdbClient(cfg, log)
    except OperationalError as exc:
        if os.environ.get("INFDB_REQUIRE_PG18_STACK_TESTS") == "1":
            raise
        pytest.skip(f"PostgreSQL not reachable — skipping PG18 stack tests ({exc})")
    with client:
        if os.environ.get("INFDB_REQUIRE_PG18_STACK_TESTS") != "1":
            has_citydb = client.execute_query("SELECT to_regnamespace('citydb_pkg') IS NOT NULL")
            if not has_citydb or not has_citydb[0][0]:
                pytest.skip("Connected PostgreSQL is not an InfDB 3DCityDB stack — skipping PG18 stack tests")
        yield client


def test_pg18_and_3dcitydb_5_1_4_stack_report(pg18_client: InfdbClient) -> None:
    expected_srid = int(os.environ.get("SERVICES_POSTGRES_EPSG", "25832"))
    report = verify_server_stack(pg18_client, expected_srid=expected_srid)
    assert report.compatible, f"Stack compatibility issues: {report.issues}"
    assert report.pg_major >= 18
    assert report.citydb_version is not None and report.citydb_version >= (5, 1, 4)
    assert report.srid == expected_srid
    assert report.missing_extensions == ()


def test_pg18_extensions_postgis_timescaledb_pgrouting_work(pg18_client: InfdbClient) -> None:
    # PostGIS geometry & SRID 25832 transform
    rows = pg18_client.execute_query(
        "SELECT PostGIS_Version(), ST_SRID(ST_Transform(ST_SetSRID(ST_Point(11.58, 48.14), 4326), 25832))"
    )
    assert rows and rows[0][0]
    assert rows[0][1] == 25832

    # pgRouting 4.x connectedComponents (used by infdb-basedata-buildings 13_{a..d})
    pg18_client.execute_query("CREATE EXTENSION IF NOT EXISTS pgrouting CASCADE")
    pgr_rows = pg18_client.execute_query(
        "SELECT component, node FROM pgr_connectedComponents("
        "'SELECT 1::bigint AS id, 10::bigint AS source, 20::bigint AS target, 1.0::float8 AS cost'"
        ") ORDER BY node"
    )
    assert len(pgr_rows) == 2
    assert pgr_rows[0][0] == pgr_rows[1][0]

    # TimescaleDB hypertable DDL matching services/infdb-import/src/openmeteo.py,
    # isolated in a unique per-run scratch schema so parallel runs never collide.
    pg18_client.execute_query("CREATE EXTENSION IF NOT EXISTS timescaledb CASCADE")
    scratch_schema = f"_pytest_pg18_{uuid.uuid4().hex[:12]}"
    pg18_client.execute_query(f'CREATE SCHEMA "{scratch_schema}"')
    try:
        pg18_client.execute_query(
            f"""
            CREATE TABLE "{scratch_schema}".openmeteo_check (
                ts_metadata_id integer,
                time timestamptz NOT NULL,
                value double precision
            )
            WITH (
                timescaledb.hypertable,
                timescaledb.partition_column='time',
                timescaledb.segmentby='ts_metadata_id'
            )
            """
        )
        pg18_client.execute_query(
            f"""
            INSERT INTO "{scratch_schema}".openmeteo_check (ts_metadata_id, time, value)
            VALUES (1, '2026-01-01T00:00:00Z', 42.5)
            """
        )
        ts_rows = pg18_client.execute_query(f'SELECT value FROM "{scratch_schema}".openmeteo_check')
        assert ts_rows == [(42.5,)]
    finally:
        pg18_client.execute_query(f'DROP SCHEMA IF EXISTS "{scratch_schema}" CASCADE')
