"""Prepare optional building-level age probabilities for the basedata SQL pipeline."""

import os
import re

from psycopg2 import sql
from psycopg2.extensions import connection

AGE_COLUMNS = (
    "p_age_pre1919",
    "p_age_1919_1948",
    "p_age_1949_1978",
    "p_age_1979_1990",
    "p_age_1991_2000",
    "p_age_2001_2010",
    "p_age_2011_2019",
    "p_age_2020_plus",
)


def resolve_settings(config_source: str | None, config_schema: str | None) -> tuple[str, str]:
    """Resolve environment overrides and validate values used by SQL templates.

    Args:
        config_source: YAML construction_year_source, defaulting to census.
        config_schema: YAML synthetic_schema, defaulting to synthetic_building_energy.

    Returns:
        Validated assignment source and prediction-table schema.
    """
    source = os.getenv("BUILDINGS_CONSTRUCTION_YEAR_SOURCE", config_source or "census")
    schema = os.getenv("SYNTHETIC_DB_SCHEMA", config_schema or "synthetic_building_energy")
    if source not in {"census", "synthetic"}:
        raise ValueError("construction_year_source must be census or synthetic")
    if not re.fullmatch(r"[a-z][a-z0-9_]{0,62}", schema):
        raise ValueError("Invalid synthetic prediction schema")
    return source, schema


def prepare_predictions(database: connection, source: str, schema: str, ags: str) -> tuple[int, list[int]]:
    """Snapshot one municipality's probabilities into a session-local table.

    Args:
        database: The SQL pipeline's connection; temporary rows survive its commits.
        source: census leaves the table empty; synthetic requires valid imported rows.
        schema: Schema holding the scoped building_probabilities table.
        ags: One eight-digit municipality code.

    Returns:
        Number of prepared predictions and their dataset-version IDs.

    Raises:
        ValueError: Configuration, source schema, or municipality coverage is invalid.
    """
    if source not in {"census", "synthetic"} or not re.fullmatch(r"[a-z][a-z0-9_]{0,62}", schema):
        raise ValueError("Invalid construction-period source or schema")
    if not re.fullmatch(r"[0-9]{8}", ags):
        raise ValueError("basedata-buildings requires one eight-digit AGS")
    fields = sql.SQL(", ").join(
        sql.SQL("{} double precision NOT NULL CHECK ({} BETWEEN 0 AND 1)").format(
            sql.Identifier(column), sql.Identifier(column)
        )
        for column in AGE_COLUMNS
    )
    total = sql.SQL(" + ").join(map(sql.Identifier, AGE_COLUMNS))
    with database.cursor() as cursor:
        cursor.execute("DROP TABLE IF EXISTS pg_temp.temp_construction_year_predictions")
        cursor.execute(
            sql.SQL("""CREATE TEMP TABLE temp_construction_year_predictions (
            lod2_id text PRIMARY KEY, dataset_version_id bigint NOT NULL, {},
            CHECK (abs(({}) - 1) <= 0.00002)
        ) ON COMMIT PRESERVE ROWS""").format(fields, total)
        )
        if source == "census":
            return 0, []
        cursor.execute(
            """SELECT column_name FROM information_schema.columns
            WHERE table_schema=%s AND table_name='building_probabilities' """,
            (schema,),
        )
        columns = {row[0] for row in cursor.fetchall()}
        required = {"ags", "lod2_id", "dataset_version_id", *AGE_COLUMNS}
        if not required.issubset(columns):
            raise ValueError(
                "Synthetic mode requires the scoped probability table from the Zenodo importer; "
                "run import --synthetic-only and check SYNTHETIC_DB_SCHEMA"
            )
        selected = sql.SQL(", ").join(map(sql.Identifier, ("lod2_id", "dataset_version_id", *AGE_COLUMNS)))
        cursor.execute(
            sql.SQL("""INSERT INTO temp_construction_year_predictions ({})
            SELECT {} FROM {}.building_probabilities WHERE ags=%s""").format(
                selected, selected, sql.Identifier(schema)
            ),
            (ags,),
        )
        count = cursor.rowcount
        if not count:
            raise ValueError(f"No imported synthetic predictions for AGS {ags}; import them before running basedata")
        cursor.execute(
            "SELECT DISTINCT dataset_version_id FROM temp_construction_year_predictions ORDER BY dataset_version_id"
        )
        versions = [int(row[0]) for row in cursor.fetchall()]
        return count, versions
