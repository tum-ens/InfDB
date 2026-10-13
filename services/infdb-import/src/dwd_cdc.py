"""Import selected DWD CDC hourly station observations, independently of BKG."""

import csv
import io
import math
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urlparse
from urllib.request import urlopen
from zipfile import ZipFile

if TYPE_CHECKING:
    from pyinfdb import InfDB

NAME = "dwd-cdc"
BASE_URL = "https://opendata.dwd.de/climate_environment/CDC/observations_germany/climate/hourly/"
MAX_DOWNLOAD_BYTES = 40 * 1024 * 1024
MAX_PRODUCT_BYTES = 128 * 1024 * 1024
DATASETS = {
    "temperature_2m": ("air_temperature/historical/", "TU", "TT_TU", "QN_9", "°C"),
    "global_radiation": ("solar/", "ST", "FG_LBERG", "QN_592", "J/cm²"),
}


def station_id(value) -> str:
    """Keep the five-digit station ID, including leading zeroes."""
    value = str(value)
    if not re.fullmatch(r"[0-9]{1,5}", value):
        raise ValueError(f"Invalid DWD station ID: {value!r}")
    return value.zfill(5)


def utc_time(value: str) -> datetime:
    """Read DWD reference times; solar data includes nonzero UTC minutes."""
    fmt = "%Y%m%d%H:%M" if ":" in value else "%Y%m%d%H"
    return datetime.strptime(value, fmt).replace(tzinfo=timezone.utc)


def read_stations(text: str) -> dict:
    stations = {}
    for line in text.splitlines():
        fields = line.split(maxsplit=6)
        if len(fields) != 7 or not re.fullmatch(r"[0-9]{5}", fields[0]):
            continue
        stations[fields[0]] = {
            "height": float(fields[3]),
            "latitude": float(fields[4]),
            "longitude": float(fields[5]),
            "name": re.split(r"\s{2,}", fields[6])[0],
        }
    return stations


def archive_names(listing: str, variable: str, station: str) -> list[str]:
    _, code, *_ = DATASETS[variable]
    suffix = r"[0-9]{8}_[0-9]{8}_hist" if code == "TU" else "row"
    pattern = rf"stundenwerte_{code}_{station}_{suffix}\.zip"
    return sorted(set(re.findall(pattern, listing)))


def read_observations(archive_path: Path, variable: str, station: str, start: datetime, end: datetime) -> list:
    """Read the product member only; retain NULLs and reject conflicting duplicates."""
    _, code, column, quality_column, _ = DATASETS[variable]
    rows: dict[datetime, tuple[float | None, int | None]] = {}
    with ZipFile(archive_path) as archive:
        products = [p for p in archive.infolist() if p.filename.startswith(f"produkt_{code.lower()}_stunde_")]
        if len(products) != 1 or products[0].file_size > MAX_PRODUCT_BYTES:
            raise ValueError(f"Expected one bounded DWD product in {archive_path.name}")
        with archive.open(products[0]) as raw, io.TextIOWrapper(raw, encoding="latin-1", newline="") as text:
            reader = csv.DictReader(text, delimiter=";")
            reader.fieldnames = [field.strip() for field in (reader.fieldnames or [])]
            required = {"STATIONS_ID", "MESS_DATUM", column, quality_column}
            if not required.issubset(reader.fieldnames):
                raise ValueError(f"Missing DWD columns: {required - set(reader.fieldnames)}")
            for row in reader:
                if station_id(row["STATIONS_ID"].strip()) != station:
                    raise ValueError("Product contains an unexpected DWD station")
                time = utc_time(row["MESS_DATUM"].strip())
                if not start <= time < end:
                    continue
                raw_value = row[column].strip()
                value = float(raw_value) if raw_value else None
                if value == -999:
                    value = None
                if value is not None and not math.isfinite(value):
                    raise ValueError("Non-finite DWD observation")
                raw_quality = row[quality_column].strip()
                quality = int(raw_quality) if raw_quality and raw_quality != "-999" else None
                observation = (value, quality)
                if time in rows and rows[time] != observation:
                    raise ValueError(f"Conflicting DWD observations at {time}")
                rows[time] = observation
    return [(time, *rows[time]) for time in sorted(rows)]


def download(url: str, destination: Path) -> None:
    """Bound downloads and stream them to disk; no archive members are extracted."""
    if urlparse(url).scheme not in {"https", "http"}:
        raise ValueError("DWD downloads require an HTTP(S) URL")
    with urlopen(url, timeout=60) as response, destination.open("wb") as target:  # nosec B310
        size = 0
        while chunk := response.read(64 * 1024):
            size += len(chunk)
            if size > MAX_DOWNLOAD_BYTES:
                raise ValueError(f"DWD download exceeds {MAX_DOWNLOAD_BYTES} bytes")
            target.write(chunk)


def write_timeseries(engine, schema: str, prefix: str, series: list) -> None:
    """Replace only this source's tables in one transaction, using parameterized values."""
    for identifier in (schema, prefix):
        if not isinstance(identifier, str) or not re.fullmatch(r"[a-z_][a-z0-9_]{0,39}", identifier):
            raise ValueError(f"Invalid DWD SQL identifier: {identifier!r}")
    metadata = f'"{schema}"."{prefix}_ts_metadata"'
    data = f'"{schema}"."{prefix}_ts_data"'
    connection = engine.raw_connection()
    try:
        with connection.cursor() as cursor:
            cursor.execute(f'CREATE SCHEMA IF NOT EXISTS "{schema}";')
            cursor.execute(f"DROP TABLE IF EXISTS {data};")
            cursor.execute(f"DROP TABLE IF EXISTS {metadata};")
            cursor.execute(f"""
                CREATE TABLE {metadata} (
                    id SERIAL PRIMARY KEY,
                    station_id text NOT NULL,
                    station_name text,
                    station_height double precision,
                    name text NOT NULL,
                    description text,
                    type text,
                    resolution text,
                    unit text,
                    group_id text,
                    source_url text,
                    geom geometry(Point, 4326),
                    UNIQUE (station_id, name)
                );
                CREATE INDEX ON {metadata} USING GIST (geom);
                CREATE TABLE {data} (
                    ts_metadata_id integer NOT NULL,
                    time timestamptz NOT NULL,
                    value double precision,
                    quality_level integer,
                    PRIMARY KEY (ts_metadata_id, time)
                ) WITH (
                    timescaledb.hypertable,
                    timescaledb.partition_column='time',
                    timescaledb.segmentby='ts_metadata_id'
                );
            """)
            for variable, station, info, source_url, rows_path in series:
                unit = DATASETS[variable][4]
                cursor.execute(
                    f"""INSERT INTO {metadata}
                        (station_id, station_name, station_height, name, description, type,
                         resolution, unit, group_id, source_url, geom)
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                                ST_SetSRID(ST_MakePoint(%s, %s), 4326)) RETURNING id;""",
                    (
                        station,
                        info["name"],
                        info["height"],
                        f"{prefix}_hourly_{variable}",
                        f"DWD CDC {variable}, original reference time (UTC)",
                        f"measurement:{variable}",
                        "1 hour",
                        unit,
                        NAME,
                        source_url,
                        info["longitude"],
                        info["latitude"],
                    ),
                )
                metadata_id = cursor.fetchone()[0]
                with (
                    rows_path.open(encoding="utf-8", newline="") as observations,
                    tempfile.TemporaryFile(mode="w+", encoding="utf-8", newline="", dir=rows_path.parent) as buffer,
                ):
                    writer = csv.writer(buffer)
                    writer.writerows((metadata_id, *row) for row in csv.reader(observations))
                    buffer.seek(0)
                    cursor.copy_expert(
                        f"COPY {data} (ts_metadata_id, time, value, quality_level) FROM STDIN WITH (FORMAT csv)", buffer
                    )
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def load(infdb: "InfDB") -> bool:
    """Load explicitly selected stations and a half-open UTC period; inactive by default."""
    log = infdb.get_worker_logger()
    cfg = [infdb.get_toolname(), "sources", NAME]
    if infdb.get_config_value(cfg + ["status"]) != "active":
        log.info("%s skips, status not active", NAME)
        return True
    try:
        stations = infdb.get_config_value(cfg + ["station_ids"])
        variables = infdb.get_config_value(cfg + ["data"])
        if not isinstance(stations, list) or not stations or not isinstance(variables, list) or not variables:
            raise ValueError("DWD CDC requires nonempty station_ids and data lists")
        stations = list(dict.fromkeys(station_id(s) for s in stations))
        variables = list(dict.fromkeys(variables))
        if any(variable not in DATASETS for variable in variables):
            raise ValueError(f"DWD CDC data must be selected from {list(DATASETS)}")
        start = datetime.fromisoformat(str(infdb.get_config_value(cfg + ["timing", "start_time"])))
        end = datetime.fromisoformat(str(infdb.get_config_value(cfg + ["timing", "end_time"])))
        start = start.replace(tzinfo=timezone.utc) if start.tzinfo is None else start.astimezone(timezone.utc)
        end = end.replace(tzinfo=timezone.utc) if end.tzinfo is None else end.astimezone(timezone.utc)
        if start >= end:
            raise ValueError("DWD CDC start_time must precede exclusive end_time")
        base_path = Path(infdb.get_config_path(cfg + ["path", "base"], type="loader"))
        base_path.mkdir(parents=True, exist_ok=True)
        series = []
        with tempfile.TemporaryDirectory(prefix="dwd-cdc-", dir=base_path) as temporary:
            directory = Path(temporary)
            for variable in variables:
                folder, code, *_ = DATASETS[variable]
                url = BASE_URL + folder
                download(url, directory / "listing.html")
                listing = (directory / "listing.html").read_text(encoding="utf-8")
                download(url + f"{code}_Stundenwerte_Beschreibung_Stationen.txt", directory / "stations.txt")
                station_info = read_stations((directory / "stations.txt").read_text(encoding="latin-1"))
                for station in stations:
                    names = archive_names(listing, variable, station)
                    if station not in station_info or len(names) != 1:
                        raise ValueError(f"Expected one {variable} archive and metadata for station {station}")
                    source_url = url + names[0]
                    archive_path = directory / names[0]
                    download(source_url, archive_path)
                    rows = read_observations(archive_path, variable, station, start, end)
                    if not rows or not any(value is not None for _, value, _ in rows):
                        raise ValueError(f"No usable {variable} observations for {station} in configured period")
                    log.info(
                        "DWD CDC %s station %s: %d rows, %d missing values",
                        variable,
                        station,
                        len(rows),
                        sum(value is None for _, value, _ in rows),
                    )
                    rows_path = archive_path.with_suffix(".csv")
                    with rows_path.open("w", encoding="utf-8", newline="") as output:
                        csv.writer(output).writerows(
                            (time.isoformat(), value, quality) for time, value, quality in rows
                        )
                    series.append((variable, station, station_info[station], source_url, rows_path))
                    del rows
            write_timeseries(
                infdb.get_db_engine(),
                infdb.get_config_value(cfg + ["schema"]),
                infdb.get_config_value(cfg + ["prefix"]),
                series,
            )
        log.info("DWD CDC data loaded successfully")
        return True
    except Exception:
        log.exception("An error occurred while processing DWD CDC data")
        raise
