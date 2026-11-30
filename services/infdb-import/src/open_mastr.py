"""Loader for Marktstammdatenregister (open-MaStR) data into InfDB."""

from __future__ import annotations

import logging
import os
from typing import Any

from pyinfdb import InfDB
from sqlalchemy import MetaData, text

from . import utils


def _quote_ident(identifier: str) -> str:
    """Safely double-quote a PostgreSQL identifier."""
    if not identifier:
        raise ValueError("PostgreSQL identifier must not be empty.")
    return '"' + identifier.replace('"', '""') + '"'


def load(infdb: InfDB) -> None:
    """Download and import open-MaStR tables when enabled in config."""
    if not utils.if_active("open_mastr", infdb):
        return

    number_of_processes = int(
        infdb.get_config_value([infdb.get_toolname(), "sources", "open_mastr", "number_of_processes"])
    )
    if number_of_processes < 0:
        raise ValueError(f"number_of_processes must be >= 0, got {number_of_processes}")
    if number_of_processes == 0:
        os.environ["USE_RECOMMENDED_NUMBER_OF_PROCESSES"] = "True"
        os.environ.pop("NUMBER_OF_PROCESSES", None)
    else:
        os.environ["USE_RECOMMENDED_NUMBER_OF_PROCESSES"] = "False"
        os.environ["NUMBER_OF_PROCESSES"] = str(number_of_processes)

    download_and_import_mastr_data(infdb)
    add_geom_from_long_lat_schema(infdb)


def add_geom_from_long_lat_schema(infdb: InfDB) -> None:
    """Scan the open-MaStR schema for tables with coordinates and add a PostGIS `geom` column."""
    log = infdb.get_worker_logger()
    schema = str(infdb.get_config_value([infdb.get_toolname(), "sources", "open_mastr", "schema"]))
    engine = infdb.get_db_engine()

    find_tables_sql = text("""
        SELECT c.table_name
        FROM information_schema.columns AS c
        JOIN information_schema.tables AS t
          ON t.table_schema = c.table_schema
         AND t.table_name = c.table_name
        WHERE c.table_schema = :schema
          AND t.table_type = 'BASE TABLE'
          AND c.column_name IN ('Laengengrad', 'Breitengrad')
        GROUP BY c.table_name
        HAVING COUNT(DISTINCT c.column_name) = 2;
    """)

    with engine.connect() as conn:
        result = conn.execute(find_tables_sql, {"schema": schema})
        matching_tables = [row[0] for row in result.fetchall()]

    if not matching_tables:
        log.info("No tables found in schema '%s' with both coordinate columns.", schema)
        return

    log.info(
        "Found %d tables with long-lat info: %s. Starting update...",
        len(matching_tables),
        matching_tables,
    )

    for table_name in matching_tables:
        add_geom_from_long_lat_table(infdb, table_name, engine=engine)


def add_geom_from_long_lat_table(infdb: InfDB, table_name: str, engine: Any | None = None) -> None:
    """Populate a PostGIS `geom` Point(4326) column from `Laengengrad` and `Breitengrad`."""
    log = infdb.get_worker_logger()
    schema = str(infdb.get_config_value([infdb.get_toolname(), "sources", "open_mastr", "schema"]))
    db_engine = engine if engine is not None else infdb.get_db_engine()

    q_schema = _quote_ident(schema)
    q_table = _quote_ident(table_name)
    q_index = _quote_ident(f"idx_{table_name}_geom")

    add_col_sql = text(f"""
        ALTER TABLE {q_schema}.{q_table}
        ADD COLUMN IF NOT EXISTS geom geometry(Point, 4326);
    """)
    update_sql = text(f"""
        UPDATE {q_schema}.{q_table}
        SET geom = ST_SetSRID(ST_MakePoint("Laengengrad", "Breitengrad"), 4326)
        WHERE "Laengengrad" IS NOT NULL
          AND "Breitengrad" IS NOT NULL
          AND geom IS NULL;
    """)
    index_sql = text(f"""
        CREATE INDEX IF NOT EXISTS {q_index}
        ON {q_schema}.{q_table} USING GIST(geom);
    """)

    try:
        with db_engine.begin() as conn:
            conn.execute(add_col_sql)
            result = conn.execute(update_sql)
            conn.execute(index_sql)
            log.info("%s: %s new rows were geocoded from long-lat.", table_name, result.rowcount)
    except Exception:
        log.exception("Database operation failed while geocoding '%s.%s'", schema, table_name)
        raise


def download_and_import_mastr_data(infdb: InfDB) -> None:
    """Download configured open-MaStR datasets and load them into the target schema."""
    log = infdb.get_worker_logger()
    try:
        from open_mastr import Mastr

        logging.getLogger("open-MaStR").parent = log
        logging.getLogger("open-MaStR").setLevel(logging.DEBUG)

        schema = str(infdb.get_config_value([infdb.get_toolname(), "sources", "open_mastr", "schema"]))
        data = infdb.get_config_value([infdb.get_toolname(), "sources", "open_mastr", "data"])
        date = infdb.get_config_value([infdb.get_toolname(), "sources", "open_mastr", "date"])
        download_path = infdb.get_config_path([infdb.get_toolname(), "sources", "open_mastr", "path"])

        engine = infdb.get_db_engine()
        q_schema = _quote_ident(schema)

        with engine.begin() as connection:
            connection.execute(text(f"CREATE SCHEMA IF NOT EXISTS {q_schema}"))

        os.environ["OUTPUT_PATH"] = str(download_path)
        mas = Mastr(engine=engine)

        if date in ("latest", "current", "today"):
            resolved_date = None
        else:
            resolved_date = date
            log.info(
                "Using explicit open-MaStR snapshot date '%s'. Checking available download dates.",
                resolved_date,
            )
            mas.browse_available_downloads()

        default_tables = mas.generate_data_model()
        custom_metadata = MetaData(schema=schema)
        custom_tables = {
            mastr_name: table.to_metadata(custom_metadata, schema=schema)
            for mastr_name, table in default_tables.items()
        }
        custom_metadata.create_all(engine)

        log.info("Downloading open-MaStR datasets: %s", data)
        mas.download(
            data=data,
            mastr_table_to_db_table=custom_tables,
            date=resolved_date,
            add_views_for_old_table_names=False,
        )
    except Exception:
        log.exception("An error occurred while processing open-MaStR")
        raise
