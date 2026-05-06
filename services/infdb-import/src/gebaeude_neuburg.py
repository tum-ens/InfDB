import io
import os
import sys
from typing import Sequence

import pandas as pd
import psycopg2

from infdb import InfDB

from . import utils


def import_heat_demand_neuburg(
    infdb: InfDB,
    schema: str,
    base_path: str,
    protocol: str,
    username: str | None,
    access_token: str | None,
) -> None:
    log = infdb.get_worker_logger()
    params = infdb.get_db_parameters_dict()

    url: str = infdb.get_config_value(
        [infdb.get_toolname(), "sources", "gebaeude-neuburg", "heat_demand_url"]
    )
    table_name: str = infdb.get_config_value(
        [infdb.get_toolname(), "sources", "gebaeude-neuburg", "heat_demand_table"]
    )

    filename, *_ = utils.get_file_from_url(url)
    file_path = os.path.join(base_path, filename)

    log.info("Loading heat demand Neuburg data from %s to %s.%s", url, schema, table_name)

    utils.download_files(url, base_path, infdb, protocol, username=username, access_token=access_token)

    raw = pd.read_csv(file_path, sep=";", header=None, dtype=str, encoding="utf-8")

    header_mask = raw.eq("Adresse komplett")
    if not header_mask.any().any():
        raise ValueError("Could not find 'Adresse komplett' header in heat demand CSV file.")

    header_row, address_col = header_mask.stack()[lambda s: s].index[0]

    year_cols = []
    for col_idx, value in raw.iloc[header_row].items():
        try:
            year = int(str(value).strip())
        except Exception:
            continue

        if 2000 <= year <= 2100:
            year_cols.append((col_idx, year))

    if not year_cols:
        raise ValueError("Could not find year columns in heat demand CSV file.")

    rows = []
    for _, row in raw.iloc[header_row + 1:].iterrows():
        address = row[address_col]

        if pd.isna(address):
            continue

        address = str(address).strip()
        if not address or address.lower() == "grand total":
            continue

        for col_idx, year in year_cols:
            value = row[col_idx]

            if pd.isna(value):
                continue

            demand = str(value).replace("kWh", "").replace(".", "").replace(",", ".").strip()
            if not demand:
                continue

            rows.append((year, float(demand), address))

    df = pd.DataFrame(rows, columns=["year", "demand", "address"])

    conn = psycopg2.connect(
        dbname=params["db"],
        user=params["user"],
        password=params["password"],
        host=params["host"],
        port=params["exposed_port"],
    )
    conn.autocommit = True
    cur = conn.cursor()

    try:
        cur.execute(f'DROP TABLE IF EXISTS "{schema}"."{table_name}" CASCADE;')
        cur.execute(f"""
            CREATE TABLE "{schema}"."{table_name}" (
                id SERIAL PRIMARY KEY,
                year INTEGER,
                demand DOUBLE PRECISION,
                address TEXT
            );
        """)

        buffer = io.StringIO()
        df.to_csv(buffer, index=False, header=False)
        buffer.seek(0)

        cur.copy_expert(
            f"""
            COPY "{schema}"."{table_name}" (year, demand, address)
            FROM STDIN WITH (FORMAT csv, NULL '');
            """,
            buffer,
        )

    finally:
        cur.close()
        conn.close()

    log.info("Heat demand Neuburg data loaded successfully")


def load(infdb: InfDB) -> bool:
    """Downloads Gebäude neuburg dataset (if active), ensures schema, and imports configured layers.

    Behavior preserved:
    - Early exit (True) when feature flag `gebaeude-neuburg` is inactive.
    - Skips download when the target file already exists.
    - Ensures schema via InfdbClient and imports layers with configured prefix.
    """
    file_path: str | None = None  # for safe logging if errors occur before assignment
    try:
        log = infdb.get_worker_logger()
        if not utils.if_active("gebaeude-neuburg", infdb):
            return True

        base_path = infdb.get_config_path(
            [infdb.get_toolname(), "sources", "gebaeude-neuburg", "path", "base"], type="loader"
        )
        log.debug("base_path=%s", base_path)
        os.makedirs(base_path, exist_ok=True)

        url: str = infdb.get_config_value([infdb.get_toolname(), "sources", "gebaeude-neuburg", "url"])
        log.debug("url=%s", url)

        # Get auth flag (defaults to False if not present)
        try:
            protocol = infdb.get_config_value([infdb.get_toolname(), "sources", "gebaeude-neuburg", "protocol"])
        except Exception:
            protocol = "http"

        # Get credentials if auth is enabled
        username = None
        access_token = None
        if protocol == "webdav":
            username = infdb.get_config_value([infdb.get_toolname(), "sources", "gebaeude-neuburg", "username"])
            access_token = infdb.get_env_variable("WEBDAV_NEED_INTERNAL_ACCESS_TOKEN")

        filename, *_ = utils.get_file_from_url(url)

        file_path = os.path.join(base_path, filename)
        log.debug("Downloading Gebäude Daten data from %s to %s", url, file_path)

        utils.download_files(url, base_path, infdb, protocol, username=username, access_token=access_token)

        schema: str = infdb.get_config_value([infdb.get_toolname(), "sources", "gebaeude-neuburg", "schema"])

        # Ensure schema exists using InfdbClient
        with infdb.connect() as db:
            db.execute_query(f"CREATE SCHEMA IF NOT EXISTS {schema};")

        import_heat_demand_neuburg(infdb, schema, base_path, protocol, username, access_token)

        prefix: str = infdb.get_config_value([infdb.get_toolname(), "sources", "gebaeude-neuburg", "prefix"])
        layers: Sequence[str] = infdb.get_config_value([infdb.get_toolname(), "sources", "gebaeude-neuburg", "layer"])

        log.info("Loading gebaeude-neuburg data from %s to %s", url, file_path)
        utils.import_layers(file_path, layers, schema, infdb, prefix=prefix)

        log.info("Gebäude Neuburg data loaded successfully")
        sys.exit(0)

    except Exception as err:
        log.exception(
            "An error occurred while processing gebaeude-neuburg file: %s %s",
            file_path if file_path else "<unknown>",
            str(err),
        )
        sys.exit(1)