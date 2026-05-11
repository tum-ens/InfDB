import io
import os
import sys
from typing import Sequence

import pandas as pd
import psycopg2
import re

from infdb import InfDB

from . import utils

def _expand_letter_range(start: str, end: str) -> list[str]:
    """Expand a simple suffix range like a-e into [a, b, c, d, e]."""
    start = start.lower()
    end = end.lower()

    if len(start) != 1 or len(end) != 1:
        return [start, end]

    start_ord = ord(start)
    end_ord = ord(end)

    if start_ord > end_ord:
        return [start, end]

    return [chr(i) for i in range(start_ord, end_ord + 1)]


def _parse_house_number_parts(house_number_raw: str) -> tuple[str | None, str | None]:
    """Normalize heat demand house numbers to the LoD2-style format.

    Rules:
    - 10+12 becomes house_number=10,12 and suffix=NULL.
    - 6,8,10,12 stays house_number=6,8,10,12 and suffix=NULL.
    - 23 1/2 becomes house_number=23 and suffix=NULL.
    - 38-38 1/3 becomes house_number=38 and suffix=NULL.
    - 11 - 13 becomes house_number=11,13 and suffix=NULL.
    - 3 A becomes house_number=3 and suffix=a.
    - 25 b+c becomes house_number=25,25 and suffix=b,c.
    - 36 a-e becomes house_number=36,36,36,36,36 and suffix=a,b,c,d,e.
    """
    value = str(house_number_raw).strip().lower()
    value = re.sub(r"\s+", " ", value)

    # Remove fractional suffixes like "23 1/2" or "38-38 1/3".
    value = re.sub(r"\s+\d+/\d+\s*$", "", value).strip()

    numbers = []
    suffixes = []

    def add(number: str, suffix: str = "") -> None:
        numbers.append(number.strip())
        suffixes.append(suffix.strip().lower())

    for part in re.split(r"\s*,\s*", value):
        part = part.strip()
        if not part:
            continue

        # 36 a-e or 36a-e
        match = re.match(r"^([0-9]+)\s*([a-z])\s*-\s*([a-z])$", part)
        if match:
            number = match.group(1)
            for suffix in _expand_letter_range(match.group(2), match.group(3)):
                add(number, suffix)
            continue

        # 25 b+c or 25b+c
        match = re.match(r"^([0-9]+)\s*([a-z](?:\s*\+\s*[a-z])+)$", part)
        if match:
            number = match.group(1)
            for suffix in re.split(r"\s*\+\s*", match.group(2)):
                add(number, suffix)
            continue

        # 11 - 13 or 38-38
        match = re.match(r"^([0-9]+)\s*-\s*([0-9]+)$", part)
        if match:
            left = match.group(1)
            right = match.group(2)

            if left == right:
                add(left)
            else:
                add(left)
                add(right)
            continue

        # 10+12 or 6 + 8
        if "+" in part:
            subparts = re.split(r"\s*\+\s*", part)
            handled = True

            for subpart in subparts:
                match = re.match(r"^([0-9]+)\s*([a-z]?)$", subpart.strip())
                if not match:
                    handled = False
                    break

                add(match.group(1), match.group(2))

            if handled:
                continue

        # 3 A, 3a, or 3
        match = re.match(r"^([0-9]+)\s*([a-z]?)$", part)
        if match:
            add(match.group(1), match.group(2))
            continue

        # Fallback: keep the value as house_number.
        add(part)

    house_number = ",".join(numbers) if numbers else None
    house_number_suffix = ",".join(suffixes) if any(suffixes) else None

    return house_number, house_number_suffix


def parse_heat_demand_address(address: str) -> tuple[str | None, str | None, str | None, str | None, str | None]:
    """Parse one raw heat demand address into normalized address columns.

    Expected input format:
    "86633 Neuburg an der Donau, Street Name 10+12"

    Returns:
    zip_code, city, street, house_number, house_number_suffix

    The house number is normalized to the format expected from LoD2 matching.
    For example:
    - "Adalbert-Stifter-Straße 10+12" -> house_number=10,12, suffix=NULL
    - "Am Maschinenring 3 A" -> house_number=3, suffix=a
    - "Franz-Hoffmann-Straße 38-38 1/3" -> house_number=38, suffix=NULL
    """
    match = re.match(r"^\s*([0-9]{5})\s+([^,]+),\s*(.+?)\s*$", address)
    if not match:
        return None, None, None, None, None

    zip_code = match.group(1).strip()
    city = match.group(2).strip()
    street_and_house = match.group(3).strip()

    match = re.match(r"^(.*?)(?:\s+)([0-9].*)$", street_and_house)
    if not match:
        return zip_code, city, street_and_house, None, None

    street = match.group(1).strip()
    house_number_raw = match.group(2).strip()

    house_number, house_number_suffix = _parse_house_number_parts(house_number_raw)

    return zip_code, city, street, house_number, house_number_suffix

def import_heat_demand_neuburg(
    infdb: InfDB,
    schema: str,
    base_path: str,
    protocol: str,
    username: str | None,
    access_token: str | None,
) -> None:
    """Import Neuburg heat demand data into raw and normalized tables.

    Creates two tables:
    - {table_name}_raw:
      id | year | demand | address

    - {table_name}:
      id | year | demand | zip_code | city | street | house_number | house_number_suffix

    The raw table keeps the original address string from the CSV.
    The normalized table parses the address and groups rows by normalized address fields.
    This allows cases like "23" and "23 1/2" to be summed into one normalized row.
    """
    log = infdb.get_worker_logger()
    params = infdb.get_db_parameters_dict()

    url: str = infdb.get_config_value(
        [infdb.get_toolname(), "sources", "gebaeude-neuburg", "heat_demand_url"]
    )
    table_name: str = infdb.get_config_value(
        [infdb.get_toolname(), "sources", "gebaeude-neuburg", "heat_demand_table"]
    )
    raw_table_name = f"{table_name}_raw"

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

    raw_df = pd.DataFrame(rows, columns=["year", "demand", "address"])

    processed_rows = []
    for _, row in raw_df.iterrows():
        zip_code, city, street, house_number, house_number_suffix = parse_heat_demand_address(row["address"])

        if not zip_code or not city or not street or not house_number:
            log.warning("Could not parse heat demand address: %s", row["address"])
            continue

        processed_rows.append(
            (
                row["year"],
                row["demand"],
                zip_code,
                city,
                street,
                house_number,
                house_number_suffix,
            )
        )

    df = pd.DataFrame(
        processed_rows,
        columns=["year", "demand", "zip_code", "city", "street", "house_number", "house_number_suffix"],
    )

    df = (
        df.groupby(
            ["year", "zip_code", "city", "street", "house_number", "house_number_suffix"],
            dropna=False,
            as_index=False,
        )["demand"]
        .sum()
    )

    # Keep the same column order as the COPY statement below.
    df = df[
        [
            "year",
            "demand",
            "zip_code",
            "city",
            "street",
            "house_number",
            "house_number_suffix",
        ]
    ]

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
        cur.execute(f'DROP TABLE IF EXISTS "{schema}"."{raw_table_name}" CASCADE;')

        cur.execute(f"""
            CREATE TABLE "{schema}"."{raw_table_name}" (
                id SERIAL PRIMARY KEY,
                year INTEGER,
                demand DOUBLE PRECISION,
                address TEXT
            );
        """)

        cur.execute(f"""
            CREATE TABLE "{schema}"."{table_name}" (
                id SERIAL PRIMARY KEY,
                year INTEGER,
                demand DOUBLE PRECISION,
                zip_code TEXT,
                city TEXT,
                street TEXT,
                house_number TEXT,
                house_number_suffix TEXT
            );
        """)

        buffer = io.StringIO()
        raw_df.to_csv(buffer, index=False, header=False)
        buffer.seek(0)

        cur.copy_expert(
            f"""
            COPY "{schema}"."{raw_table_name}" (year, demand, address)
            FROM STDIN WITH (FORMAT csv, NULL '');
            """,
            buffer,
        )

        buffer = io.StringIO()
        df.to_csv(buffer, index=False, header=False)
        buffer.seek(0)

        cur.copy_expert(
            f"""
            COPY "{schema}"."{table_name}" (
                year,
                demand,
                zip_code,
                city,
                street,
                house_number,
                house_number_suffix
            )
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