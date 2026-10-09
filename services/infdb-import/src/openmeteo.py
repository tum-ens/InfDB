"""Quota-aware Open-Meteo archive loader. RESUME / OVERWRITE / CLEAN.

Each HTTP request covers one location, at most 14 days, and at most
10 variables. Request budgets include 20% headroom and persist across
CLEAN/OVERWRITE operations. Responses are cached atomically, and database
imports use transactions that can safely be replayed after a failure.
"""

import csv
import hashlib
import io
import json
import math
import shutil
import sqlite3
import time
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path

import requests
from psycopg2 import sql
from pyinfdb import InfDB

from . import utils
from .import_state import ImportMode, ImportStage, ImportState


# Loader identifier used to retrieve configuration and maintain import state.
LOADER_NAME = "openmeteo"

# Open-Meteo Historical Weather API endpoint.
API_URL = "https://archive-api.open-meteo.com/v1/archive"

# Conservative request budgets checked on 2026-09-10.
# Each limit reserves approximately 20% headroom below the stated public quota.
# The 31-day rolling window conservatively approximates a calendar-month limit.
# These limits apply to this loader's local ledger, not necessarily to all
# requests made by other applications or users sharing the same API quota.
BUDGETS = (
    (60, 480),           # Requests per rolling minute.
    (3600, 4000),        # Requests per rolling hour.
    (86400, 8000),       # Requests per rolling 24 hours.
    (31 * 86400, 240000) # Requests per rolling 31 days.
)

# Maximum number of attempts for an individual HTTP request.
ATTEMPTS = 5


class QuotaDeferred(RuntimeError):
    """Signal that the loader must pause and resume at a later time."""

    def __init__(self, retry_at):
        # Store the earliest permitted retry time as a Unix timestamp.
        self.retry_at = retry_at

        # Include a UTC timestamp in the exception to make the pause actionable.
        when = datetime.fromtimestamp(retry_at, timezone.utc).isoformat()
        super().__init__(f"Open-Meteo quota pause; resume at or after {when}")


class QuotaLedger:
    """Track and serialize API request reservations using a shared SQLite file."""

    def __init__(self, path):
        # All processes using this ledger share the same request history.
        self.path = path

        # Create the required tables and index if this is the first run.
        # The attempts table records the time of every reserved HTTP attempt.
        with sqlite3.connect(path) as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS attempts (ts REAL NOT NULL)"
            )

            # Speed up queries that count attempts within rolling time windows.
            db.execute(
                "CREATE INDEX IF NOT EXISTS attempts_ts ON attempts(ts)"
            )

            # Store a shared cooldown timestamp after the API reports a quota limit.
            db.execute(
                "CREATE TABLE IF NOT EXISTS cooldown "
                "(id INTEGER PRIMARY KEY, until_ts REAL NOT NULL)"
            )

    def reserve(self, now=None):
        """Reserve one request if all configured quota windows allow it.

        Returns None when a request has been reserved, or a Unix timestamp
        indicating when the caller may try again.
        """
        # Allow an explicit timestamp for deterministic tests.
        now = time.time() if now is None else now

        # BEGIN IMMEDIATE obtains a write reservation before checking the budgets.
        # This prevents concurrent processes from reserving against the same
        # available quota capacity at the same time.
        with sqlite3.connect(self.path, timeout=30) as db:
            db.execute("BEGIN IMMEDIATE")

            # Remove entries older than the longest rolling window because
            # they can no longer affect any configured quota calculation.
            db.execute(
                "DELETE FROM attempts WHERE ts <= ?",
                (now - BUDGETS[-1][0],),
            )

            # Start with the shared server-imposed cooldown, if one exists.
            row = db.execute(
                "SELECT until_ts FROM cooldown WHERE id=1"
            ).fetchone()
            retry_at = row[0] if row else 0

            # Check every rolling quota window independently.
            for window, budget in BUDGETS:
                count, oldest = db.execute(
                    "SELECT COUNT(*), MIN(ts) FROM attempts WHERE ts > ?",
                    (now - window,),
                ).fetchone()

                # If a budget is exhausted, wait until the oldest request
                # expires from that window, with an additional one-second margin.
                if count >= budget:
                    retry_at = max(retry_at, oldest + window + 1)

            # Smooth bursts by requiring at least one second between reservations.
            # This spacing is an additional local safeguard, not an API requirement.
            latest = db.execute(
                "SELECT MAX(ts) FROM attempts"
            ).fetchone()[0]

            if latest is not None:
                retry_at = max(retry_at, latest + 1)

            # If any constraint requires waiting, do not reserve a request.
            if retry_at > now:
                return retry_at

            # Record the reservation before the HTTP attempt begins.
            # Failed attempts also consume quota and must remain in the ledger.
            db.execute("INSERT INTO attempts VALUES (?)", (now,))
            return None

    def defer(self, until):
        """Persist a server-imposed cooldown shared by all loader processes."""
        # Retain the later timestamp so a shorter cooldown cannot overwrite
        # an existing, longer cooldown.
        with sqlite3.connect(self.path, timeout=30) as db:
            db.execute(
                "INSERT INTO cooldown VALUES (1, ?) "
                "ON CONFLICT(id) DO UPDATE SET "
                "until_ts=MAX(until_ts, excluded.until_ts)",
                (until,),
            )


def _write_json(path, value):
    """Write JSON atomically so interrupted writes do not corrupt the cache."""
    # Write to a temporary sibling file before replacing the final destination.
    # This helps readers see either the old complete file or the new complete file.
    temporary = Path(str(path) + ".tmp")

    # Reject NaN and infinity because they are not valid standard JSON numbers.
    temporary.write_text(
        json.dumps(value, allow_nan=False),
        encoding="utf-8",
    )

    # Replace the destination after serialization has completed successfully.
    temporary.replace(path)


def _get_config(infdb: InfDB):
    """Read and validate the Open-Meteo configuration."""
    source = [infdb.get_toolname(), "sources", LOADER_NAME]

    # Resolve the base directory for work files, caches, and quota state.
    base = Path(
        infdb.get_config_path(source + ["path", "base"], type="loader")
    )

    # Use 2 m air temperature as the default variable when none is configured.
    variables = (
        infdb.get_config_value(source + ["data"])
        or ["temperature_2m"]
    )

    # Accept a single variable name as well as a list of names.
    if isinstance(variables, str):
        variables = [variables]

    # Every variable must be a unique, non-empty string.
    # Duplicate names could cause ambiguous request parameters and metadata.
    if (
        any(not isinstance(v, str) or not v for v in variables)
        or len(set(variables)) != len(variables)
    ):
        raise ValueError(
            "Open-Meteo variables must be unique non-empty strings"
        )

    # Parse the configured date range into ISO calendar dates.
    start = date.fromisoformat(
        str(infdb.get_config_value(source + ["timing", "start_time"]))
    )
    end = date.fromisoformat(
        str(infdb.get_config_value(source + ["timing", "end_time"]))
    )

    # Reject reversed date ranges before generating any API requests.
    if start > end:
        raise ValueError("Open-Meteo start date is after end date")

    # This implementation only handles hourly archive data.
    temporal = infdb.get_config_value(source + ["timing", "temporal"])
    if temporal not in (None, "hourly"):
        raise ValueError("This loader supports hourly data only")

    # Resolve target table names and all persistent filesystem paths.
    prefix = infdb.get_config_value(source + ["prefix"])

    config = dict(
        base=base,
        work=base / "openmeteo_work",
        # Keep quota history outside the disposable work directory so that
        # CLEAN and OVERWRITE do not reset locally tracked request usage.
        ledger=base / "openmeteo_quota.sqlite",
        start=start.isoformat(),
        end=end.isoformat(),
        variables=list(variables),
        schema=infdb.get_config_value(source + ["schema"]),
        prefix=prefix,
        data_table=infdb.get_config_value(source + ["table_name"]),
        metadata_table=f"{prefix}_ts_metadata",
    )

    # Validate schema and table names before passing them to SQL identifiers.
    # PostgreSQL limits identifier length to 63 bytes.
    for key in ("schema", "data_table", "metadata_table"):
        if (
            not isinstance(config[key], str)
            or not config[key]
            or len(config[key].encode()) > 63
        ):
            raise ValueError(f"Invalid Open-Meteo {key}")

    # The measurement table and metadata table must be distinct.
    if config["data_table"] == config["metadata_table"]:
        raise ValueError(
            "Open-Meteo data and metadata tables must differ"
        )

    return config


def _selection(config):
    """Return the settings that determine the identity of an import plan."""
    # Store only settings that affect the requested data or its database targets.
    # These values are compared with the saved plan before resuming an import.
    return {
        key: config[key]
        for key in (
            "start",
            "end",
            "variables",
            "schema",
            "prefix",
            "data_table",
            "metadata_table",
        )
    }


def _setup(infdb: InfDB, config):
    """Create the work directories and initialize the location import plan."""
    work = config["work"]

    # Response caches hold validated API results; imported markers track completed
    # database jobs. Both directories persist across RESUME operations.
    (work / "responses").mkdir(parents=True, exist_ok=True)
    (work / "imported").mkdir(parents=True, exist_ok=True)

    # The plan fixes the selected municipalities and settings for this import run.
    path = work / "plan.json"

    if path.exists():
        # Reuse the existing location plan during a resume.
        plan = json.loads(path.read_text())

        # Prevent a resumed run from silently changing its data selection.
        if plan["selection"] != _selection(config):
            raise ValueError(
                "Open-Meteo configuration changed; use OVERWRITE "
                "(clean old targets before renaming)"
            )
        return

    # Determine which municipalities fall within the configured spatial scope.
    ags = utils.fetch_scope_ags_from_db(infdb)
    if not ags:
        raise ValueError("Open-Meteo scope selects no municipalities")

    # Obtain municipality centroids from the source database.
    # Transform geometries to EPSG:4326 because the API expects latitude
    # and longitude rather than projected coordinates.
    connection = infdb.get_db_engine().raw_connection()

    try:
        with connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT id,
                    ST_Y(ST_Transform(ST_Centroid(geom),4326)),
                    ST_X(ST_Transform(ST_Centroid(geom),4326))
                FROM opendata.bkg_vg5000_gem
                WHERE ags = ANY(%s)
                ORDER BY id
                """,
                (list(ags),),
            )

            # Store the municipality ID and centroid coordinates for later jobs.
            locations = [
                dict(
                    id=str(row[0]),
                    latitude=float(row[1]),
                    longitude=float(row[2]),
                )
                for row in cursor.fetchall()
            ]
    finally:
        # Release the database connection even if the query fails.
        connection.close()

    # Require at least one location and unique IDs for reliable job tracking.
    if (
        not locations
        or len({p["id"] for p in locations}) != len(locations)
    ):
        raise ValueError(
            "Open-Meteo requires nonempty locations with unique IDs"
        )

    # Reject invalid geographic coordinates before making network requests.
    if any(
        not (
            -90 <= p["latitude"] <= 90
            and -180 <= p["longitude"] <= 180
        )
        for p in locations
    ):
        raise ValueError("Invalid municipality centroid")

    # Persist the location plan atomically so subsequent stages use the same
    # municipality list, even if the underlying spatial scope changes later.
    _write_json(
        path,
        dict(selection=_selection(config), locations=locations),
    )


def _jobs(config):
    """Generate deterministic API jobs for each location, date range, and variable group."""
    # Load the saved plan created during SETUP.
    plan = json.loads(
        (config["work"] / "plan.json").read_text()
    )

    # Do not generate jobs from a plan belonging to a different configuration.
    if plan["selection"] != _selection(config):
        raise ValueError("Open-Meteo selection changed; use OVERWRITE")

    for location in plan["locations"]:
        start = date.fromisoformat(config["start"])
        end = date.fromisoformat(config["end"])

        # Split the requested range into inclusive chunks of at most 14 days.
        # For example, a chunk starting on the 1st ends no later than the 14th.
        while start <= end:
            stop = min(start + timedelta(days=13), end)

            # Split variables into groups of at most 10 per API request.
            for offset in range(0, len(config["variables"]), 10):
                job = dict(
                    location=location,
                    start=start.isoformat(),
                    end=stop.isoformat(),
                    variables=config["variables"][offset:offset + 10],
                )

                # Derive a stable job ID from its serialized contents.
                # Identical location/date/variable combinations produce the same key,
                # enabling cache lookup and idempotent job tracking.
                job["key"] = hashlib.sha256(
                    json.dumps(job, sort_keys=True).encode()
                ).hexdigest()

                yield job

            # Continue with the day immediately after the current chunk.
            start = stop + timedelta(days=1)


def _validate_response(data, job):
    """Validate API response structure, hourly completeness, units, and values."""
    # Reject non-object responses and API-level error payloads.
    if not isinstance(data, dict) or data.get("error"):
        raise ValueError("Open-Meteo returned an error response")

    hourly = data.get("hourly", {})
    timestamps = hourly.get("time", [])

    # Calculate the expected first timestamp at midnight UTC.
    begin = int(
        datetime.combine(
            date.fromisoformat(job["start"]),
            datetime.min.time(),
            timezone.utc,
        ).timestamp()
    )

    # The API date range is inclusive, so each day contributes 24 hourly values.
    hours = (
        date.fromisoformat(job["end"])
        - date.fromisoformat(job["start"])
    ).days * 24 + 24

    # Require an exact hourly time axis with no missing, duplicate, or unexpected
    # timestamps. This also ensures the response matches the requested date range.
    if timestamps != list(
        range(begin, begin + hours * 3600, 3600)
    ):
        raise ValueError(
            "Open-Meteo returned an incomplete or unexpected hourly time axis"
        )

    for variable in job["variables"]:
        values = hourly.get(variable)

        # Every requested variable must have exactly one value per expected hour.
        if not isinstance(values, list) or len(values) != hours:
            raise ValueError(f"Missing/incomplete variable {variable}")

        # Units are required so that the imported metadata describes the values.
        if not isinstance(
            data.get("hourly_units", {}).get(variable),
            str,
        ):
            raise ValueError(f"Missing unit for {variable}")

        # Allow nulls for unavailable measurements but reject non-numeric values,
        # NaN, and infinity. Such values cannot be stored reliably as measurements.
        if any(
            v is not None
            and (
                not isinstance(v, (float, int))
                or not math.isfinite(v)
            )
            for v in values
        ):
            raise ValueError(f"Invalid values for {variable}")

    # Ensure the response includes valid geographic coordinates.
    for key in ("latitude", "longitude"):
        if (
            not isinstance(data.get(key), (int, float))
            or not math.isfinite(data[key])
        ):
            raise ValueError(f"Missing response {key}")


def _retry_after(response, now):
    """Calculate when an HTTP quota or rate-limit response may be retried."""
    # Retry-After can contain either a number of seconds or an HTTP date.
    value = response.headers.get("Retry-After")

    try:
        # Handle a numeric delay, ensuring a minimum one-second pause.
        delay = float(value)
        return now + max(1, delay)

    except (TypeError, ValueError):
        try:
            # Handle an HTTP-date Retry-After header.
            return max(
                now + 1,
                parsedate_to_datetime(value).timestamp(),
            )

        except (TypeError, ValueError, OverflowError):
            # If the server provides no usable reset time, infer a conservative
            # pause from the error message. Monthly limits get the longest pause.
            message = response.text.lower()

            delay = (
                31 * 86400
                if "month" in message
                else 86400
                if "day" in message or "daily" in message
                else 3600
            )

            return now + delay


def _download(infdb: InfDB, config):
    """Download and cache every required API response, respecting local quotas."""
    # Create or reuse the persistent quota ledger shared by loader processes.
    ledger = QuotaLedger(config["ledger"])
    log = infdb.get_worker_logger()

    # Count planned jobs for operational visibility.
    # Cached jobs are included in this count but do not generate new requests.
    count = sum(1 for _ in _jobs(config))
    log.info(
        "Open-Meteo plan: %d one-location request chunks "
        "(cache hits use no quota)",
        count,
    )

    # Reuse one HTTP session to benefit from connection pooling.
    with requests.Session() as session:
        # Do not configure an automatic retry adapter: every actual HTTP attempt
        # must first reserve capacity in the quota ledger.
        for job in _jobs(config):
            # Each job has its own deterministic JSON cache file.
            path = (
                config["work"]
                / "responses"
                / (job["key"] + ".json")
            )

            if path.exists():
                # Validate cached data rather than trusting the file's existence.
                # Valid cache hits require no API quota reservation.
                _validate_response(
                    json.loads(path.read_text()),
                    job,
                )
                continue

            # Retry transient connection failures up to the configured limit.
            for attempt in range(ATTEMPTS):
                while True:
                    # Reserve quota before every network attempt.
                    retry_at = ledger.reserve()

                    if retry_at is None:
                        break

                    delay = retry_at - time.time()

                    # Do not sleep inside the worker for long quota waits.
                    # Raise a resumable signal while retaining completed cache files.
                    if delay > 60:
                        raise QuotaDeferred(retry_at)

                    # For short waits, sleep and then request a fresh reservation.
                    time.sleep(max(0.05, delay))

                # Construct API parameters for the current location and chunk.
                params = dict(
                    latitude=job["location"]["latitude"],
                    longitude=job["location"]["longitude"],
                    start_date=job["start"],
                    end_date=job["end"],
                    hourly=",".join(job["variables"]),
                    timezone="GMT",
                    timeformat="unixtime",
                    wind_speed_unit="ms",
                    temperature_unit="celsius",
                    precipitation_unit="mm",
                )

                try:
                    # Explicit timeouts prevent indefinite connection or read waits.
                    # Redirects are disabled so that requests are not sent to
                    # another endpoint without an explicit quota reservation.
                    with session.get(
                        API_URL,
                        params=params,
                        timeout=(15, 120),
                        allow_redirects=False,
                    ) as response:

                        if response.status_code == 429:
                            # Respect the server's retry guidance and persist it
                            # for subsequent runs sharing the quota ledger.
                            until = _retry_after(response, time.time())
                            ledger.defer(until)

                            # Stop the current run rather than repeatedly hitting
                            # an endpoint that has explicitly rejected the request.
                            raise QuotaDeferred(until)

                        if response.status_code >= 500:
                            # Treat server errors as transient connection failures
                            # so the configured retry loop can handle them.
                            raise requests.ConnectionError(
                                "Open-Meteo server error"
                            )

                        if response.status_code != 200:
                            # Other HTTP errors are considered non-retryable here.
                            # Limit the body excerpt to keep logs/errors manageable.
                            raise ValueError(
                                f"Open-Meteo returned HTTP "
                                f"{response.status_code}: {response.text[:300]}"
                            )

                        # Parse and validate the response before caching it.
                        data = response.json()
                        _validate_response(data, job)

                        # Save only complete, validated responses.
                        _write_json(path, data)

                    # The request and cache write completed successfully.
                    break

                except requests.RequestException:
                    # Retry network failures with exponential backoff.
                    # The quota reservation is retained because the attempt may
                    # have reached the API even if the client saw a failure.
                    if attempt + 1 == ATTEMPTS:
                        raise

                    time.sleep(min(2 ** attempt, 30))


def _clean_database(infdb: InfDB, config):
    """Drop the configured data and metadata tables."""
    connection = infdb.get_db_engine().raw_connection()

    try:
        with connection.cursor() as cursor:
            for name in (
                config["data_table"],
                config["metadata_table"],
            ):
                # Compose identifiers safely rather than interpolating raw
                # configuration values into SQL statements.
                cursor.execute(
                    sql.SQL("DROP TABLE IF EXISTS {}.{}").format(
                        sql.Identifier(config["schema"]),
                        sql.Identifier(name),
                    )
                )

        # Commit both table drops together.
        connection.commit()

    except Exception:
        # Roll back the transaction if either operation fails.
        connection.rollback()
        raise

    finally:
        # Always return the connection to the pool or release it.
        connection.close()


def _prepare_database(infdb: InfDB, config):
    """Create the schema, measurement tables, and query-supporting indexes."""
    connection = infdb.get_db_engine().raw_connection()

    # Convert configured names to SQL identifiers for safe SQL composition.
    schema, meta, data = map(
        sql.Identifier,
        (
            config["schema"],
            config["metadata_table"],
            config["data_table"],
        ),
    )

    try:
        with connection.cursor() as cursor:
            # Create the destination schema if it does not already exist.
            cursor.execute(
                sql.SQL("CREATE SCHEMA IF NOT EXISTS {}").format(schema)
            )

            # Metadata associates each measurement series with its municipality,
            # variable, unit, description, and spatial location.
            cursor.execute(
                sql.SQL(
                    """
                    CREATE TABLE IF NOT EXISTS {}.{} (
                        id SERIAL PRIMARY KEY,
                        name text,
                        decription text,
                        grid_id text,
                        type text,
                        resolution text,
                        unit text,
                        changelog integer,
                        group_id text,
                        geom geometry,
                        UNIQUE(grid_id, name, type)
                    )
                    """
                ).format(schema, meta)
            )

            # Store timestamped numeric observations in the TimescaleDB hypertable.
            # Retain the existing TimescaleDB DDL for deployment compatibility.
            cursor.execute(
                sql.SQL(
                    """
                    CREATE TABLE IF NOT EXISTS {}.{} (
                        ts_metadata_id integer,
                        time timestamptz,
                        value double precision
                    )
                    WITH (
                        timescaledb.hypertable,
                        timescaledb.partition_column='time',
                        timescaledb.segmentby='ts_metadata_id'
                    )
                    """
                ).format(schema, data)
            )

            # Create indexes supporting common metadata lookups and time-series
            # queries. Hash-derived names remain stable and within identifier limits.
            for table, label, expression in (
                (meta, "metadata_name", "name"),
                (meta, "metadata_type", "type"),
                (meta, "metadata_resolution", "resolution"),
                (data, "data_series_time", "ts_metadata_id, time"),
                (data, "data_value", "value"),
            ):
                index = (
                    "om_"
                    + hashlib.sha256(
                        (
                            config["schema"]
                            + config["metadata_table"]
                            + config["data_table"]
                            + label
                        ).encode()
                    ).hexdigest()[:24]
                )

                cursor.execute(
                    sql.SQL(
                        "CREATE INDEX IF NOT EXISTS {} ON {}.{} ({})"
                    ).format(
                        sql.Identifier(index),
                        schema,
                        table,
                        # These expressions are defined internally above,
                        # rather than supplied by user configuration.
                        sql.SQL(expression),
                    )
                )

            # Add a GiST spatial index to support geographic queries on centroids.
            index = (
                "om_"
                + hashlib.sha256(
                    (
                        config["schema"]
                        + config["metadata_table"]
                        + "geom"
                    ).encode()
                ).hexdigest()[:24]
            )

            cursor.execute(
                sql.SQL(
                    "CREATE INDEX IF NOT EXISTS {} ON {}.{} USING GIST (geom)"
                ).format(
                    sql.Identifier(index),
                    schema,
                    meta,
                )
            )

        # Commit schema, table, and index creation together.
        connection.commit()

    except Exception:
        # Undo database initialization if any DDL operation fails.
        connection.rollback()
        raise

    finally:
        connection.close()


def _import_job(infdb: InfDB, config, job, response):
    """Import one cached API response in a replay-safe database transaction."""
    connection = infdb.get_db_engine().raw_connection()

    # Safely represent the configured schema and table names in SQL statements.
    schema, meta, data = map(
        sql.Identifier,
        (
            config["schema"],
            config["metadata_table"],
            config["data_table"],
        ),
    )

    # These Unix timestamps have already been validated against the requested
    # date range and provide the time boundaries for this job.
    timestamps = response["hourly"]["time"]

    try:
        with connection.cursor() as cursor:
            # Each variable becomes a distinct metadata series for the municipality.
            for variable in job["variables"]:
                cursor.execute(
                    sql.SQL(
                        """
                        INSERT INTO {}.{}
                            (
                                name, decription, grid_id, type, resolution,
                                unit, changelog, group_id, geom
                            )
                        VALUES (
                            %s, %s, %s, %s, %s, %s, 0, 'openmeteo',
                            ST_SetSRID(ST_MakePoint(%s, %s), 4326)
                        )
                        ON CONFLICT(grid_id, name, type) DO UPDATE SET
                            decription=EXCLUDED.decription,
                            resolution=EXCLUDED.resolution,
                            unit=EXCLUDED.unit,
                            geom=EXCLUDED.geom
                        RETURNING id
                        """
                    ).format(schema, meta),
                    (
                        # Include the configured prefix in the series name.
                        f"{config['prefix']}_hourly_{variable}",

                        # Generate a human-readable description for the series.
                        variable.replace("_", " ").title()
                        + " from Open-Meteo, hourly",

                        # Link this series to its municipality.
                        job["location"]["id"],

                        # Identify the measurement variable in metadata.
                        f"measurement:{variable}",

                        # Record the temporal resolution and API-reported unit.
                        "1 hour",
                        response["hourly_units"][variable],

                        # Construct the centroid geometry in longitude/latitude order.
                        response["longitude"],
                        response["latitude"],
                    ),
                )

                # Retrieve the metadata ID whether the row was inserted or updated.
                metadata_id = cursor.fetchone()[0]

                # Idempotency safeguard:
                # Remove existing observations for this series and exact job window
                # before inserting the cached values again.
                #
                # If the transaction commits but the local completion marker is
                # not written (for example, after a process crash), replaying the
                # job replaces this window rather than creating duplicate rows.
                cursor.execute(
                    sql.SQL(
                        """
                        DELETE FROM {}.{}
                        WHERE ts_metadata_id=%s
                          AND time >= to_timestamp(%s)
                          AND time < to_timestamp(%s)
                        """
                    ).format(schema, data),
                    (
                        metadata_id,
                        timestamps[0],
                        timestamps[-1] + 3600,
                    ),
                )

                # Serialize observations into an in-memory CSV buffer.
                # COPY is generally faster than issuing one INSERT per hour.
                buffer = io.StringIO()
                writer = csv.writer(buffer)

                for stamp, value in zip(
                    timestamps,
                    response["hourly"][variable],
                    strict=True,
                ):
                    # Convert Unix timestamps to UTC ISO-formatted datetimes.
                    # Keep missing observations as empty CSV fields for COPY.
                    writer.writerow(
                        (
                            metadata_id,
                            datetime.fromtimestamp(
                                stamp,
                                timezone.utc,
                            ).isoformat(),
                            value,
                        )
                    )

                # Rewind the buffer before passing it to PostgreSQL COPY.
                buffer.seek(0)

                cursor.copy_expert(
                    sql.SQL(
                        """
                        COPY {}.{} (ts_metadata_id, time, value)
                        FROM STDIN WITH (FORMAT csv)
                        """
                    ).format(schema, data).as_string(cursor),
                    buffer,
                )

        # Commit metadata updates, deletions, and observations as one transaction.
        # A failed variable import rolls back the entire job.
        connection.commit()

    except Exception:
        # Ensure partially imported observations are not committed.
        connection.rollback()
        raise

    finally:
        connection.close()


def _import(infdb: InfDB, config):
    """Initialize database targets and import all jobs missing completion markers."""
    # This marker records that the database was initialized for the current work plan.
    ready = config["work"] / "database_ready.json"

    if not ready.exists():
        # If jobs were previously marked imported but initialization state is gone,
        # the work directory may be inconsistent. Do not silently drop the tables.
        if any((config["work"] / "imported").iterdir()):
            raise ValueError(
                "Database initialization marker missing; use OVERWRITE"
            )

        # Initialize the target tables from a clean state.
        _clean_database(infdb, config)
        _prepare_database(infdb, config)

        # Write the marker only after database initialization succeeds.
        _write_json(ready, {"ready": True})

    # Process jobs sequentially so each job can be resumed independently.
    for job in _jobs(config):
        # The marker indicates that this job's database transaction completed.
        marker = config["work"] / "imported" / job["key"]

        if marker.exists():
            # Skip jobs already committed during an earlier run.
            continue

        # Load the response cached during DOWNLOAD.
        # Missing cache files indicate an incomplete or inconsistent workflow.
        response = json.loads(
            (
                config["work"]
                / "responses"
                / (job["key"] + ".json")
            ).read_text()
        )

        # Validate cached content again before modifying the database.
        _validate_response(response, job)

        # Commit the job's metadata and observations transactionally.
        _import_job(infdb, config, job, response)

        # Record completion only after the database transaction succeeds.
        # Atomic JSON writing prevents partially written completion markers.
        _write_json(marker, {"committed": True})


def load(infdb: InfDB) -> bool:
    """Download and import municipality-centroid hourly data with quota protection.

    Quota state is stored outside the disposable work directory and therefore
    survives CLEAN and OVERWRITE. The ledger tracks this loader's own requests;
    requests made by other applications or clients sharing the API quota are
    not necessarily visible to it.
    """
    # Return successfully without doing work if this loader is disabled.
    if not utils.if_active(LOADER_NAME, infdb):
        return True

    # fcntl provides an exclusive process-level file lock on supported Unix systems.
    import fcntl

    # Resolve and validate all settings before beginning the import lifecycle.
    config = _get_config(infdb)
    config["base"].mkdir(parents=True, exist_ok=True)

    # Prevent two instances of this loader from simultaneously managing the
    # same work directory and database targets.
    # The lock file lives outside the work directory so cleanup does not remove it.
    with (config["base"] / "openmeteo.lock").open("a") as lock:
        try:
            # Fail immediately instead of waiting for another loader process to finish.
            fcntl.flock(
                lock,
                fcntl.LOCK_EX | fcntl.LOCK_NB,
            )
        except BlockingIOError:
            raise RuntimeError(
                "Another Open-Meteo loader is using this base path"
            )

        # Read the shared import mode: RESUME, OVERWRITE, or CLEAN.
        options = utils.get_import_options(infdb, LOADER_NAME)

        # Ensure the working directory exists before loading its import state.
        config["work"].mkdir(parents=True, exist_ok=True)
        state_path = config["work"] / "import_state.json"

        # Track completed stages independently from the individual job markers.
        state = ImportState(
            path=state_path,
            loader=LOADER_NAME,
        )

        if options.mode in (
            ImportMode.CLEAN,
            ImportMode.OVERWRITE,
        ):
            # Both modes remove the current database targets and disposable work.
            # The quota ledger is outside this directory and is deliberately retained.
            _clean_database(infdb, config)
            shutil.rmtree(config["work"])

            if options.mode == ImportMode.CLEAN:
                # CLEAN stops after removing the selected dataset and local work.
                # It does not reset the persistent request ledger.
                return True

            # OVERWRITE starts again with fresh caches, plan, markers, and state.
            config["work"].mkdir(parents=True, exist_ok=True)
            state = ImportState(
                path=state_path,
                loader=LOADER_NAME,
            )

        # Validate the selection before execute_stage() can skip previously
        # completed stages. This prevents an old state from bypassing validation.
        if (config["work"] / "plan.json").exists():
            plan = json.loads(
                (config["work"] / "plan.json").read_text()
            )

            if plan["selection"] != _selection(config):
                raise ValueError(
                    "Open-Meteo configuration changed; use OVERWRITE"
                )

        # Stage history without its plan cannot be safely resumed.
        elif state.state.get("stages"):
            raise ValueError(
                "Open-Meteo plan is missing; use OVERWRITE"
            )

        # Execute the supported stages in order.
        # There is no MODIFY stage because downloaded JSON responses are already
        # validated and ready for import.
        for stage, fn, resumable in (
            # SETUP creates the directories and persists the municipality plan.
            (
                ImportStage.SETUP,
                lambda: _setup(infdb, config),
                False,
            ),

            # DOWNLOAD fetches missing responses and retains valid cached results.
            # It is resumable because completed response files remain available.
            (
                ImportStage.DOWNLOAD,
                lambda: _download(infdb, config),
                True,
            ),

            # IMPORT creates the database structures and imports unfinished jobs.
            # Job-level markers allow previously committed jobs to be skipped.
            (
                ImportStage.IMPORT,
                lambda: _import(infdb, config),
                True,
            ),
        ):
            # Delegate stage state management and resume behavior to the shared utility.
            utils.execute_stage(
                stage=stage,
                state=state,
                options=options,
                infdb=infdb,
                fn=fn,
                resumable=resumable,
            )

        # Report success only after all required stages finish.
        infdb.get_worker_logger().info(
            "Open-Meteo data loaded successfully."
        )
        return True