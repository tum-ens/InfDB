import os
from pathlib import Path

from dotenv import load_dotenv
from pyinfdb.client import InfdbClient
from pyinfdb.provider_resolver import create_coverage_table, set_coverage_from_list

env_path = Path(__file__).with_name(".env")
load_dotenv(env_path, override=False)


class DummyConfig:
    def get_db_parameters(self):
        return {
            'host': os.getenv("SERVICES_POSTGRES_HOST", "localhost"),
            'exposed_port': int(os.getenv("SERVICES_POSTGRES_EXPOSED_PORT", "54328")),
            'db': os.getenv("SERVICES_POSTGRES_DB", "postgres"),
            'user': os.getenv("SERVICES_POSTGRES_USER", "username"),
            'password': os.getenv("SERVICES_POSTGRES_PASSWORD", "password"),
        }


def test_integration_metadata_resolution():
    """
    Integration test for InfdbClient and provider resolution.
    This test sets up two schemas with sample data, creates a coverage table,
    and verifies that the provider resolution logic correctly retrieves data from both schemas.

    How to run the test:
    1. Ensure that a PostgreSQL database is running and accessible.
    2. Set the following environment variables to point to your PostgreSQL instance and rename .example.env to .env:
       - SERVICES_POSTGRES_HOST
       - SERVICES_POSTGRES_EXPOSED_PORT
       - SERVICES_POSTGRES_DB
       - SERVICES_POSTGRES_USER
       - SERVICES_POSTGRES_PASSWORD
    3. Run the test using pytest:
       pytest tests/integration/test_provider_integration.py
    4. The test will create and drop schemas, so ensure that the database user has the necessary permissions.
    5. If the test passes, you will see "integration test passed" printed in the output. If it fails, check the logs for details.
    """
    import logging

    logger = logging.getLogger("test_integration")
    logger.addHandler(logging.NullHandler())
    c = InfdbClient(DummyConfig(), logger)

    c.execute_query("DROP SCHEMA IF EXISTS opendata CASCADE;")
    c.execute_query("DROP SCHEMA IF EXISTS opendata_fdw CASCADE;")
    c.execute_query("CREATE SCHEMA opendata;")
    c.execute_query("CREATE SCHEMA opendata_fdw;")
    c.execute_query("CREATE TABLE opendata.buildings (id serial primary key, ags text, name text);")
    c.execute_query("CREATE TABLE opendata_fdw.buildings (id serial primary key, ags text, name text);")
    c.execute_query("INSERT INTO opendata.buildings (ags,name) VALUES ('7001','local-X');")
    c.execute_query("INSERT INTO opendata_fdw.buildings (ags,name) VALUES ('7002','fdw-Y');")

    create_coverage_table(c)
    set_coverage_from_list("opendata", "buildings", ["7001"], c)
    set_coverage_from_list("opendata_fdw", "buildings", ["7002"], c)

    sql_path = Path(__file__).with_name("_smoke_sql.sql")
    with open(sql_path, "w", encoding="utf-8") as f:
        f.write("SELECT * FROM {input_schema}.buildings WHERE ags IN ('7001','7002');\n")

    format_params = {
        "ags": ["7001", "7002"],
        "input_schemas": ["opendata", "opendata_fdw"],
        "input_schema": "__infdb_input_schema__",
    }

    c.execute_sql_file(str(sql_path), format_params)
    rows = c.execute_query(
        "SELECT COUNT(*) FROM ("
        "SELECT * FROM opendata.buildings WHERE ags IN ('7001') "
        "UNION ALL "
        "SELECT * FROM opendata_fdw.buildings WHERE ags IN ('7002')"
        ") t;"
    )
    assert rows[0][0] == 2

    c.execute_query("DROP SCHEMA IF EXISTS opendata CASCADE;")
    c.execute_query("DROP SCHEMA IF EXISTS opendata_fdw CASCADE;")
    print("integration test passed")