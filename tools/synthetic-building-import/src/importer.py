"""Validate scoped prediction records and replace selected regions atomically."""

import csv
import io
import math
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

from psycopg2 import sql
from psycopg2.extensions import connection
from psycopg2.extensions import cursor as DatabaseCursor

from .settings import AGE_COLUMNS, COLUMNS, HEAT_COLUMNS, Settings


def resolve_regions(database: connection, patterns: tuple[str, ...]) -> list[str]:
    """Resolve scope using the same BKG municipality table as the source importer."""
    with database.cursor() as cursor:
        cursor.execute("SELECT to_regclass('opendata.bkg_vg5000_gem'), to_regclass('opendata.building_view')")
        regclasses = cursor.fetchone()
        if not regclasses or not all(regclasses):
            raise ValueError("Import BKG boundaries and LoD2 building tables before synthetic predictions")
        cursor.execute(
            "SELECT DISTINCT ags FROM opendata.bkg_vg5000_gem WHERE ags LIKE ANY(%s) ORDER BY ags", (list(patterns),)
        )
        regions = [row[0] for row in cursor.fetchall()]
        for pattern in patterns:
            cursor.execute("SELECT EXISTS(SELECT 1 FROM opendata.bkg_vg5000_gem WHERE ags LIKE %s)", (pattern,))
            exists_row = cursor.fetchone()
            if not exists_row or not exists_row[0]:
                raise ValueError(f"No municipality matches scope {pattern}")
        if not regions:
            raise ValueError("No municipalities selected")
        return regions


def validate_probabilities(row: sqlite3.Row) -> None:
    """Reject missing identifiers, invalid probability values, and non-unit sums."""
    for column in COLUMNS[:4]:
        if row[column] is None or str(row[column]).strip() in {"", "nan", "None"}:
            raise ValueError(f"Missing identifier: {column}")
    for columns in (AGE_COLUMNS, HEAT_COLUMNS):
        try:
            values = [float(row[column]) for column in columns]
        except (ValueError, TypeError) as error:
            raise ValueError(f"Non-numeric probabilities for {row['building_uid']}") from error
        if any(not math.isfinite(value) or not 0 <= value <= 1 for value in values):
            raise ValueError(f"Probabilities outside [0,1] for {row['building_uid']}")
        if abs(sum(values) - 1) > 2e-5:
            raise ValueError(f"Probabilities do not sum to one for {row['building_uid']}")


def initialize_tables(database: connection, schema: str) -> None:
    """Create provenance and probability tables without replacing existing tables."""
    identifier = sql.Identifier(schema)
    with database.cursor() as cursor:
        cursor.execute(sql.SQL("CREATE SCHEMA IF NOT EXISTS {}").format(identifier))
        cursor.execute(
            sql.SQL("""
            CREATE TABLE IF NOT EXISTS {}.dataset_versions (
                id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
                source_base_url text NOT NULL, record_id text NOT NULL, mode text NOT NULL,
                filename text NOT NULL, checksum text NOT NULL, gpkg_sha256 text NOT NULL,
                first_imported_at timestamptz NOT NULL DEFAULT now(),
                UNIQUE(source_base_url, record_id, mode, filename, checksum)
            )
        """).format(identifier)
        )
        probability_fields = sql.SQL(", ").join(
            sql.SQL("{} double precision NOT NULL CHECK ({} BETWEEN 0 AND 1)").format(
                sql.Identifier(column),
                sql.Identifier(column),
            )
            for column in (*AGE_COLUMNS, *HEAT_COLUMNS)
        )
        age_sum = sql.SQL(" + ").join(map(sql.Identifier, AGE_COLUMNS))
        heat_sum = sql.SQL(" + ").join(map(sql.Identifier, HEAT_COLUMNS))
        cursor.execute(
            sql.SQL("""
            CREATE TABLE IF NOT EXISTS {}.building_probabilities (
                ags text NOT NULL,
                dataset_version_id bigint NOT NULL REFERENCES {}.dataset_versions(id),
                building_uid text NOT NULL, citygml_id text NOT NULL, lod2_id text NOT NULL, tile_id text NOT NULL,
                {}, imported_at timestamptz NOT NULL DEFAULT now(),
                PRIMARY KEY(ags, building_uid), UNIQUE(ags, lod2_id),
                CHECK (abs(({}) - 1) <= 0.00002), CHECK (abs(({}) - 1) <= 0.00002)
            )
        """).format(identifier, identifier, probability_fields, age_sum, heat_sum)
        )
        cursor.execute(
            """SELECT column_name FROM information_schema.columns
                          WHERE table_schema=%s AND table_name='building_probabilities'""",
            (schema,),
        )
        existing = {row[0] for row in cursor.fetchall()}
        if not set((*COLUMNS, "ags", "dataset_version_id", "imported_at")).issubset(existing):
            raise ValueError(
                "Existing probability table has an incompatible schema; preserve/rename it or choose "
                "a new SYNTHETIC_DB_SCHEMA. No automatic migration is performed."
            )
        cursor.execute(
            sql.SQL(
                "CREATE INDEX IF NOT EXISTS building_probabilities_lod2_idx ON {}.building_probabilities (lod2_id)"
            ).format(identifier)
        )
        cursor.execute(
            sql.SQL(
                "COMMENT ON TABLE {}.building_probabilities IS "
                "'Synthetic/model-derived age and heating probabilities; current snapshot per AGS. "
                "Not observed attributes; does not change basedata construction periods.'"
            ).format(identifier)
        )


def stage_predictions(
    database: connection, geopackage: Path, settings: Settings, regions: list[str], dataset_id: int
) -> dict:
    """Stage validated matches and return coverage, leaving final tables untouched."""
    report: dict[str, dict[str, Any]] = {ags: {"eligible": 0, "matched": 0, "unmatched_ids": []} for ags in regions}
    quoted_layer = '"' + settings.layer.replace('"', '""') + '"'
    with (
        closing(sqlite3.connect(f"{geopackage.resolve().as_uri()}?mode=ro", uri=True)) as source,
        database.cursor() as cursor,
    ):
        source.row_factory = sqlite3.Row
        columns = {row[1] for row in source.execute(f"PRAGMA table_info({quoted_layer})")}
        if not set(COLUMNS).issubset(columns):
            raise ValueError("GeoPackage layer is missing required identifier/probability columns")
        cursor.execute(
            sql.SQL(
                "CREATE TEMP TABLE prediction_stage (LIKE {}.building_probabilities "
                "INCLUDING DEFAULTS INCLUDING CONSTRAINTS) ON COMMIT DROP"
            ).format(sql.Identifier(settings.schema))
        )
        cursor.execute("CREATE UNIQUE INDEX ON prediction_stage (ags, lod2_id)")
        cursor.execute("CREATE UNIQUE INDEX ON prediction_stage (ags, building_uid)")
        cursor.execute(
            """SELECT DISTINCT gemeindeschluessel, objectid FROM opendata.building_view
                          WHERE gemeindeschluessel = ANY(%s)
                          AND building_function_code LIKE '31001_%%'
                          AND building_function_code NOT IN ('31001_2463', '31001_2513')
                          AND geometry IS NOT NULL ORDER BY gemeindeschluessel, objectid""",
            (regions,),
        )
        buildings = cursor.fetchall()
        fields = ", ".join('"' + column + '"' for column in COLUMNS)
        buffer = io.StringIO()
        writer = csv.writer(buffer, lineterminator="\n")
        buffered = 0
        for ags, objectid in buildings:
            report[ags]["eligible"] += 1
            rows = source.execute(f"SELECT {fields} FROM {quoted_layer} WHERE lod2_id=?", (objectid,)).fetchmany(2)
            if len(rows) > 1:
                raise ValueError(f"Ambiguous lod2_id {objectid} in municipality {ags}; resolve duplicates first")
            if not rows:
                report[ags]["unmatched_ids"].append(objectid)
                continue
            validate_probabilities(rows[0])
            writer.writerow([ags, dataset_id, *rows[0]])
            report[ags]["matched"] += 1
            buffered += 1
            if buffered >= 5000:
                copy_stage(cursor, buffer)
                buffer = io.StringIO()
                writer = csv.writer(buffer, lineterminator="\n")
                buffered = 0
        if buffered:
            copy_stage(cursor, buffer)
        for ags, counts in report.items():
            if not counts["eligible"] or not counts["matched"]:
                raise ValueError(
                    f"Municipality {ags} has no eligible buildings or no matching predictions; "
                    "existing predictions will not be cleared"
                )
        return report


def copy_stage(cursor: DatabaseCursor, buffer: io.StringIO) -> None:
    """Bulk-copy a validated batch into the transaction's temporary table."""
    buffer.seek(0)
    fields = ", ".join(("ags", "dataset_version_id", *COLUMNS))
    cursor.copy_expert(f"COPY prediction_stage ({fields}) FROM STDIN WITH (FORMAT CSV)", buffer)


def import_dataset(database: connection, geopackage: Path, provenance: dict, settings: Settings) -> dict:
    """Replace only selected municipalities in the caller's database transaction."""
    regions = resolve_regions(database, settings.patterns)
    with database.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (f"{settings.schema}:synthetic-import",))
    initialize_tables(database, settings.schema)
    identifier = sql.Identifier(settings.schema)
    with database.cursor() as cursor:
        cursor.execute(
            sql.SQL("""INSERT INTO {}.dataset_versions
            (source_base_url, record_id, mode, filename, checksum, gpkg_sha256)
            VALUES (%s,%s,%s,%s,%s,%s)
            ON CONFLICT(source_base_url, record_id, mode, filename, checksum)
            DO UPDATE SET gpkg_sha256=EXCLUDED.gpkg_sha256 RETURNING id""").format(identifier),
            tuple(provenance[key] for key in ("base_url", "record_id", "mode", "filename", "checksum", "gpkg_sha256")),
        )
        dataset_row = cursor.fetchone()
        if dataset_row is None:
            raise RuntimeError("Failed to record synthetic dataset version")
        dataset_id = dataset_row[0]
    report = stage_predictions(database, geopackage, settings, regions, dataset_id)
    with database.cursor() as cursor:
        cursor.execute(
            sql.SQL("DELETE FROM {}.building_probabilities WHERE ags = ANY(%s)").format(identifier), (regions,)
        )
        fields = sql.SQL(", ").join(map(sql.Identifier, ("ags", "dataset_version_id", *COLUMNS)))
        cursor.execute(
            sql.SQL("INSERT INTO {}.building_probabilities ({}) SELECT {} FROM prediction_stage").format(
                identifier, fields, fields
            )
        )
        cursor.execute(
            sql.SQL("SELECT ags, count(*) FROM {}.building_probabilities WHERE ags=ANY(%s) GROUP BY ags").format(
                identifier
            ),
            (regions,),
        )
        actual = dict(cursor.fetchall())
        if actual != {ags: counts["matched"] for ags, counts in report.items()}:
            raise ValueError("Imported row count differs from staged predictions")
    return {
        "source": provenance,
        "table": f"{settings.schema}.building_probabilities",
        "regions": report,
        "matched": sum(counts["matched"] for counts in report.values()),
    }
