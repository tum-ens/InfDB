"""Import scoped MaStR units from open-MaStR's local bulk-download mirror."""

import logging
import os
import re
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, cast
from zipfile import ZipFile

import geopandas as gpd
import pandas as pd
from geoalchemy2 import Geometry
from pyinfdb import InfDB
from sqlalchemy import MetaData, Table, create_engine, func, select, text
from sqlalchemy.engine import URL

from . import utils

# open-MaStR 1.0.0 uses original German table/column names with english=False.
UNIT_TABLES = {
    "solar": ("EinheitenSolar",),
    "wind": ("EinheitenWind",),
    "biomass": ("EinheitenBiomasse",),
    "hydro": ("EinheitenWasser",),
    "gsgk": ("EinheitenGeothermieGrubengasDruckentspannung",),
    "combustion": ("EinheitenVerbrennung",),
    "nuclear": ("EinheitenKernkraft",),
    "storage": ("EinheitenStromSpeicher",),
    "gas": ("EinheitenGasErzeuger", "EinheitenGasSpeicher", "EinheitenGasverbraucher"),
    "electricity_consumer": ("EinheitenStromVerbraucher",),
}
REQUIRED_COLUMNS = {"EinheitMastrNummer", "Gemeindeschluessel", "Laengengrad", "Breitengrad"}
# Python str.strip whitespace, also passed to SQLite trim for equivalent AGS selection.
AGS_WHITESPACE = (
    " \t\n\r\v\f\x1c\x1d\x1e\x1f\x85\xa0\u1680\u2000\u2001\u2002\u2003\u2004\u2005"
    "\u2006\u2007\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000"
)


def read_options(infdb: InfDB) -> dict:
    """Validate active-source options before downloading or modifying tables."""
    keys = [infdb.get_toolname(), "sources", "openmastr"]
    options = {
        key: infdb.get_config_value(keys + [key]) for key in ("schema", "prefix", "date", "chunksize", "technologies")
    }
    for key in ("schema", "prefix"):
        if not isinstance(options[key], str) or not re.fullmatch(r"[a-z_][a-z0-9_]*", options[key]):
            raise ValueError(f"openmastr.{key} must be a lowercase SQL identifier")
    technologies = options["technologies"]
    if not isinstance(technologies, list) or not technologies:
        raise ValueError("openmastr.technologies must be a non-empty list")
    if any(not isinstance(item, str) or item not in UNIT_TABLES for item in technologies):
        raise ValueError(f"openmastr.technologies must contain only: {', '.join(UNIT_TABLES)}")
    if len(set(technologies)) != len(technologies):
        raise ValueError("openmastr.technologies must not contain duplicates")
    tables = [table for technology in technologies for table in UNIT_TABLES[technology]]
    if len(options["schema"]) > 63 or any(len(f"{options['prefix']}_{table.lower()}") > 63 for table in tables):
        raise ValueError("openmastr schema/table names must not exceed 63 characters")
    if type(options["chunksize"]) is not int or options["chunksize"] <= 0:
        raise ValueError("openmastr.chunksize must be a positive integer")
    date = options["date"]
    if date != "today":
        if not isinstance(date, str) or not re.fullmatch(r"\d{8}", date):
            raise ValueError("openmastr.date must be today or a quoted YYYYMMDD string")
        datetime.strptime(date, "%Y%m%d")
    options["tables"] = tables
    options["base_path"] = infdb.get_config_path(keys + ["path", "base"], type="loader")
    return options


def transform_units(frame: pd.DataFrame, scope_ags: list[str], srid: int) -> pd.DataFrame:
    """Keep units by exact AGS, preserve attributes and add nullable EWKT points."""
    missing = REQUIRED_COLUMNS - set(frame.columns)
    if missing:
        raise ValueError(f"MaStR unit table is missing columns: {', '.join(sorted(missing))}")
    ags = frame["Gemeindeschluessel"].astype("string").str.strip()
    # Restore one missing leading zero, but reject malformed/partial municipality keys.
    ags = ags.where(ags.str.fullmatch(r"\d{7,8}", na=False)).str.zfill(8)
    result = frame.loc[ags.isin(scope_ags)].copy()
    result["Gemeindeschluessel"] = ags.loc[result.index]
    result.columns = result.columns.str.lower()
    longitude = pd.to_numeric(result["laengengrad"], errors="coerce")
    latitude = pd.to_numeric(result["breitengrad"], errors="coerce")
    valid = longitude.between(-180, 180) & latitude.between(-90, 90)
    result["geom"] = None
    if valid.any():
        points = gpd.GeoSeries(
            gpd.points_from_xy(longitude.loc[valid], latitude.loc[valid]),
            index=result.index[valid],
            crs=4326,
        ).to_crs(srid)
        result.loc[valid, "geom"] = points.map(lambda point: f"SRID={srid};{point.wkt}")
    return result


class _MastrLogHandler(logging.Handler):
    """Forward upstream logs and detect XML errors that open-MaStR swallows."""

    def __init__(self, log: logging.Logger) -> None:
        super().__init__()
        self.log = log
        self.failed = False

    def emit(self, record: logging.LogRecord) -> None:
        message = record.getMessage()
        if record.levelno >= logging.ERROR:
            self.failed = True
        self.log.log(record.levelno, "open-MaStR: %s", message, exc_info=record.exc_info)
        # Pinned 1.0.0 logs this before fetching yesterday into today's named ZIP.
        if "retrying with yesterday" in message:
            raise RuntimeError("open-MaStR attempted a date fallback; refusing a misdated snapshot")


def download_registry(options: dict, source_engine, log: logging.Logger) -> None:
    """Use the pinned API with serial parsing and all files in the configured volume."""
    environment = {"MASTR_PROJECT_HOME_DIR": options["base_path"], "NUMBER_OF_PROCESSES": "0"}
    previous = {key: os.environ.get(key) for key in environment}
    snapshot_date = datetime.now().strftime("%Y%m%d") if options["date"] == "today" else options["date"]
    # Old caches may contain yesterday's data under the requested date's filename.
    output_dir = Path(options["base_path"]) / "strict-snapshots"
    handler = _MastrLogHandler(log)
    upstream = None
    previous_propagate = None
    try:
        os.environ.update(environment)
        # Import only after setting project home: open-MaStR writes config/logs on import.
        # Pinned open-mastr 1.0.0 has no stubs or py.typed marker.
        from open_mastr import Mastr  # type: ignore[import-untyped]

        upstream = logging.getLogger("open-MaStR")
        previous_propagate = upstream.propagate
        upstream.propagate = False
        upstream.addHandler(handler)
        registry = Mastr(engine=source_engine, output_dir=str(output_dir))
        registry.download(
            method="bulk",
            data=options["technologies"],
            date=snapshot_date,
            english=False,
            add_views_for_old_table_names=False,
        )
        if handler.failed:
            raise RuntimeError("open-MaStR reported errors; refusing to import an incomplete snapshot")
        archive_path = output_dir / "data" / "xml_download" / f"Gesamtdatenexport_{snapshot_date}.zip"
        with ZipFile(archive_path) as archive:
            # Match the package's XML table-name normalization, including numbered parts.
            present = {
                name.lower().split("_")[0].split(".")[0] for name in archive.namelist() if name.lower().endswith(".xml")
            }
        missing = [name for name in options["tables"] if name.lower() not in present]
        if missing:
            raise RuntimeError(f"MaStR snapshot is missing selected unit XML tables: {', '.join(missing)}")
    finally:
        if upstream is not None and previous_propagate is not None:
            upstream.removeHandler(handler)
            upstream.propagate = previous_propagate
        for key, value in previous.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def import_units(source_engine, target_engine, options: dict, scope_ags: list[str], srid: int, log) -> None:
    """Reflect source types and replace all selected target tables in one transaction."""
    # The only accepted short form has exactly one missing leading zero.
    accepted_ags = sorted(set(scope_ags) | {ags[1:] for ags in scope_ags if ags.startswith("0")})
    tables = [Table(name, MetaData(), autoload_with=source_engine) for name in options["tables"]]
    for table in tables:
        missing = REQUIRED_COLUMNS - set(table.columns.keys())
        if missing:
            raise ValueError(f"MaStR table {table.name} is missing columns: {sorted(missing)}")
    with source_engine.connect() as source, target_engine.begin() as target:
        target.execute(text(f"CREATE SCHEMA IF NOT EXISTS {options['schema']};"))
        for table in tables:
            table_name = f"{options['prefix']}_{table.name.lower()}"
            types = {column.name.lower(): column.type.as_generic() for column in table.columns}
            types["geom"] = Geometry(geometry_type="POINT", srid=srid)
            # pandas accepts TypeEngine instances; its stubs only list TypeEngineMixin.
            pandas_types = cast(Any, types)
            # Create even an empty scoped table, retaining numeric/date source types.
            empty = pd.DataFrame(columns=list(table.columns.keys()))
            transform_units(empty, scope_ags, srid).to_sql(
                table_name,
                target,
                schema=options["schema"],
                if_exists="replace",
                index=False,
                dtype=pandas_types,
            )
            count = 0
            query = select(table).where(func.trim(table.c.Gemeindeschluessel, AGS_WHITESPACE).in_(accepted_ags))
            for frame in pd.read_sql(query, source, chunksize=options["chunksize"]):
                scoped = transform_units(frame, scope_ags, srid)
                if scoped.empty:
                    continue
                scoped.to_sql(
                    table_name,
                    target,
                    schema=options["schema"],
                    if_exists="append",
                    index=False,
                    dtype=pandas_types,
                )
                count += len(scoped)
            log.info("MaStR: loaded %d units into %s.%s", count, options["schema"], table_name)


def load(infdb: InfDB) -> bool:
    """Follow existing loaders: inactive returns True; active exits with status 0/1."""
    log = infdb.get_worker_logger()
    source_engine = None
    try:
        if not utils.if_active("openmastr", infdb):
            return True
        options = read_options(infdb)
        scope_ags = utils.fetch_scope_ags_from_db(infdb)
        if not scope_ags:
            raise ValueError("MaStR requires a non-empty BKG-resolved scope (opendata.bkg_vg5000_gem)")
        srid = int(infdb.get_db_parameters_dict()["epsg"])
        base_path = Path(options["base_path"])
        base_path.mkdir(parents=True, exist_ok=True)
        source_engine = create_engine(URL.create("sqlite", database=str(base_path / "open-mastr.db")))
        log.info("MaStR: downloading nationwide snapshot %s; importing %d AGS", options["date"], len(scope_ags))
        download_registry(options, source_engine, log)
        import_units(source_engine, infdb.get_db_engine(), options, scope_ags, srid, log)
        log.info("MaStR data loaded successfully")
        sys.exit(0)
    except Exception as err:
        log.exception("An error occurred while processing MaStR data: %s", str(err))
        sys.exit(1)
    finally:
        if source_engine is not None:
            source_engine.dispose()
