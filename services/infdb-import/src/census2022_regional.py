"""Import municipality rows from the public Zensus 2022 regional workbook."""

import os
import re
from typing import Iterable

import pandas as pd
from pyinfdb import InfDB
from sqlalchemy import Text, text

from . import utils

SOURCE = "zensus_2022_regional"
SHEETS = {"gebaeude": "CSV-Gebäude", "wohnungen": "CSV-Wohnungen"}


def read_regional_tables(workbook_path: str, scope: str | Iterable[str] | None) -> dict[str, pd.DataFrame]:
    """Keep source values and symbols as text; derive AGS from municipality ARS.

    Scope has the same AGS prefixes and SQL LIKE wildcards as other loaders.
    Empty scope or an unexpected workbook fails before replacing any tables.
    """
    patterns = utils.resolve_scope_patterns(scope)
    if not patterns:
        raise ValueError("Zensus regional import requires a municipality scope")
    scope_regex = "|".join(
        "".join(".*" if char == "%" else "." if char == "_" else re.escape(char) for char in pattern)
        for pattern in patterns
    )
    tables = {}
    with pd.ExcelFile(workbook_path, engine="openpyxl") as workbook:
        for suffix, sheet in SHEETS.items():
            frame = pd.read_excel(workbook, sheet_name=sheet, dtype=str, keep_default_na=False)
            frame.columns = [str(column).strip().lower() for column in frame.columns]
            required = {"berichtszeitpunkt", "_rs", "name", "regionalebene"}
            if not required.issubset(frame.columns) or len(frame.columns) <= len(required):
                raise ValueError(f"Missing regional table columns in {sheet}")
            if any(not re.fullmatch(r"[a-z_][a-z0-9_]{0,62}", column) for column in frame.columns):
                raise ValueError(f"Unexpected regional table column names in {sheet}")

            frame = frame.loc[frame["regionalebene"] == "Gemeinde"].copy()
            if not frame["_rs"].str.fullmatch(r"[0-9]{12}").all():
                raise ValueError(f"Invalid twelve-digit municipality region key in {sheet}")
            # ARS = Land(2) + Regierungsbezirk(1) + Kreis(2) + Verband(4) + Gemeinde(3).
            frame["gemeindeschluessel"] = frame["_rs"].str[:5] + frame["_rs"].str[9:]
            frame = frame.loc[frame["gemeindeschluessel"].str.fullmatch(scope_regex)].copy()
            if frame.empty:
                raise ValueError(f"No municipalities match the configured scope in {sheet}")
            if not frame["berichtszeitpunkt"].eq("20220515").all():
                raise ValueError(f"Unexpected reporting date in {sheet}")
            if frame["gemeindeschluessel"].duplicated().any():
                raise ValueError(f"Duplicate municipality rows in {sheet}")
            tables[suffix] = frame.reset_index(drop=True)
    return tables


def load(infdb: InfDB) -> None:
    """Download the workbook and replace two separate, scoped regional tables."""
    log = infdb.get_worker_logger()
    if not utils.if_active(SOURCE, infdb):
        return

    keys = [infdb.get_toolname(), "sources", SOURCE]
    try:
        base_path = infdb.get_config_path(keys + ["path", "base"], type="loader")
        os.makedirs(base_path, exist_ok=True)
        url = infdb.get_config_value(keys + ["url"])
        downloaded = utils.download_files(url, base_path, infdb)
        scope = infdb.get_config_value([infdb.get_toolname(), "scope"])
        tables = read_regional_tables(downloaded[0], scope)

        schema = infdb.get_config_value(keys + ["schema"])
        prefix = infdb.get_config_value(keys + ["prefix"])
        table_names = {suffix: f"{prefix}_2022_regional_{suffix}" for suffix in tables}
        for identifier in [schema, *table_names.values()]:
            if not isinstance(identifier, str) or not re.fullmatch(r"[a-z_][a-z0-9_]{0,62}", identifier):
                raise ValueError(f"Invalid regional table SQL identifier: {identifier!r}")

        engine = infdb.get_db_engine()
        with engine.begin() as conn:
            conn.execute(text(f'CREATE SCHEMA IF NOT EXISTS "{schema}";'))
            for suffix, frame in tables.items():
                frame.to_sql(
                    table_names[suffix],
                    conn,
                    schema=schema,
                    if_exists="replace",
                    index=False,
                    dtype={column: Text() for column in frame.columns},
                )
                log.info("Loaded %d municipalities into %s.%s", len(frame), schema, table_names[suffix])
    except Exception:
        log.exception("An error occurred while processing Zensus regional tables")
        raise
