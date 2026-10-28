"""Loads the input data of pyGRETA (https://github.com/tum-ens/pyGRETA) into the database.

The data is read from a local copy of the pyGRETA database folder ("0_database"), which is mounted read-only into the
container. The global datasets are cut to a box around the land area and the exclusive economic zone (EEZ) of the
configured countries. Everything stays in EPSG:4326 on the grid of the source file, so that pyGRETA reads the same
values from the database as from the files:

- rasters: in-db raster tables (raster2pgsql, 400x400 tiles), cut along the pixel grid of the source file
- vectors: ogr2ogr with a spatial filter on the box; geometries are not clipped and keep the order of the file (ogc_fid)
- tables: CSV files via pandas
- MERRA-2: hourly reanalysis data as time series (<prefix>_ts_metadata and the hypertable <prefix>_ts_data)

The target schema is kept across runs of infdb-import; only the tables of the active datasets are replaced.
"""

import datetime
import glob
import io
import json
import math
import os
import subprocess
import sys
import tempfile

import geopandas as gpd
import h5netcdf
import numpy as np
import pandas as pd
from pyinfdb import InfDB

from . import utils

NAME = "pygreta"

# MERRA-2 grid: 361 latitudes from -90° and 576 longitudes from -180°
MERRA_RES = (0.5, 0.625)
MERRA_SHAPE = (361, 576)
MERRA_COLLECTIONS = {"slv": ["T2M", "U50M", "V50M"], "rad": ["SWGDN", "SWTDN"]}
MERRA_PREFIX = "merra2"
TS_METADATA_SUFFIX = "_ts_metadata"
TS_DATA_SUFFIX = "_ts_data"
SRID = 4326
RASTER_TILE_SIZE = "400x400"
# Pixels added around the cut of a raster: pyGRETA addresses pixels by index on the nominal grid, and some global
# rasters deviate from it by a few pixels (e.g. 144002 instead of 144000 columns)
RASTER_MARGIN = 4


def _cfg(infdb: InfDB, *keys):
    return infdb.get_config_value([infdb.get_toolname(), "sources", NAME, *keys])


def _is_active(dataset: dict) -> bool:
    return (dataset or {}).get("status", "active") == "active"


def _psql_env(infdb: InfDB) -> dict:
    """Returns the environment for psql with the connection in PG* variables, so that no password is on the command line."""
    params = infdb.get_db_parameters_dict()
    env = os.environ.copy()
    env.update(
        {
            "PGHOST": str(params["host"]),
            "PGPORT": str(params["exposed_port"]),
            "PGDATABASE": str(params["db"]),
            "PGUSER": str(params["user"]),
            "PGPASSWORD": str(params["password"]),
        }
    )
    return env


# ============================== Extent ==============================


def compute_extent(bounds, buffer_cells):
    """Rounds a box (west, south, east, north) outward to the edges of MERRA-2 cells and adds *buffer_cells* cells.

    The cell edges lie at -90° + 0.25° + k * 0.5° and -180° + 0.3125° + k * 0.625°, i.e. on whole pixels of the
    1/400° grid of pyGRETA (one MERRA-2 cell is 200 x 250 pixels).

    Returns:
        (west, south, east, north) in degrees.
    """
    west, south, east, north = bounds
    lat_res, lon_res = MERRA_RES
    south = (math.floor((south + 90 - lat_res / 2) / lat_res) - buffer_cells) * lat_res + lat_res / 2 - 90
    north = (math.ceil((north + 90 - lat_res / 2) / lat_res) + buffer_cells) * lat_res + lat_res / 2 - 90
    west = (math.floor((west + 180 - lon_res / 2) / lon_res) - buffer_cells) * lon_res + lon_res / 2 - 180
    east = (math.ceil((east + 180 - lon_res / 2) / lon_res) + buffer_cells) * lon_res + lon_res / 2 - 180
    return max(west, -180.0), max(south, -90.0), min(east, 180.0), min(north, 90.0)


def merra_indices(extent):
    """Returns the index ranges (lat_start, lat_stop, lon_start, lon_stop) of the MERRA-2 cells whose centres lie in *extent*."""
    west, south, east, north = extent
    lat_res, lon_res = MERRA_RES
    lat_start = max(math.ceil((south + 90) / lat_res), 0)
    lat_stop = min(math.floor((north + 90) / lat_res) + 1, MERRA_SHAPE[0])
    lon_start = max(math.ceil((west + 180) / lon_res), 0)
    lon_stop = min(math.floor((east + 180) / lon_res) + 1, MERRA_SHAPE[1])
    return lat_start, lat_stop, lon_start, lon_stop


def _read_extent(infdb: InfDB, base: str) -> tuple:
    countries = [str(c) for c in _cfg(infdb, "extent", "countries")]
    buffer_cells = int(_cfg(infdb, "extent", "buffer_cells") or 0)
    in_list = ", ".join(f"'{c}'" for c in countries)
    land = gpd.read_file(os.path.join(base, _cfg(infdb, "extent", "land")), where=f"GID_0 IN ({in_list})")
    eez = gpd.read_file(os.path.join(base, _cfg(infdb, "extent", "eez")), where=f"ISO_Ter1 IN ({in_list})")
    bounds = pd.concat([land.to_crs(SRID).bounds, eez.to_crs(SRID).bounds])
    if bounds.empty:
        raise ValueError(f"No land area or EEZ found for {countries}")
    box = (bounds["minx"].min(), bounds["miny"].min(), bounds["maxx"].max(), bounds["maxy"].max())
    return compute_extent(box, buffer_cells)


# ============================== Rasters ==============================


def pixel_window(geotransform, size, extent, margin=0):
    """Returns the pixel window (xoff, yoff, xsize, ysize) of a north-up raster that covers *extent* completely,
    plus *margin* pixels on each side."""
    origin_x, pixel_x, _, origin_y, _, pixel_y = geotransform
    west, south, east, north = extent
    eps = 1e-6
    xoff = max(math.floor((west - origin_x) / pixel_x + eps) - margin, 0)
    xend = min(math.ceil((east - origin_x) / pixel_x - eps) + margin, size[0])
    yoff = max(math.floor((north - origin_y) / pixel_y + eps) - margin, 0)
    yend = min(math.ceil((south - origin_y) / pixel_y - eps) + margin, size[1])
    return xoff, yoff, xend - xoff, yend - yoff


def _geotransform(path: str) -> tuple:
    """Returns the GDAL geotransform and the size (columns, rows) of a raster."""
    info = json.loads(subprocess.run(["gdalinfo", "-json", path], check=True, capture_output=True, text=True).stdout)
    return info["geoTransform"], info["size"]


def _load_raster(infdb: InfDB, schema: str, table: str, path: str, extent, clip: bool, tmp_dir: str) -> dict:
    """Loads a raster, cut along its pixel grid, and returns the position of the cut in the source file.

    The offsets let pyGRETA address pixels by their index in the source file, as it does when reading the file:
    some global rasters are not exactly on the 1/400° grid (e.g. 144002 instead of 144000 columns).
    """
    log = infdb.get_worker_logger()
    geotransform, size = _geotransform(path)
    xoff = yoff = 0
    if clip:
        xoff, yoff, xsize, ysize = pixel_window(geotransform, size, extent, RASTER_MARGIN)
        cut = os.path.join(tmp_dir, f"{table}.tif")
        log.info("Cutting %s to pixels x %d+%d, y %d+%d", path, xoff, xsize, yoff, ysize)
        subprocess.run(
            ["gdal_translate", "-q", "-srcwin", str(xoff), str(yoff), str(xsize), str(ysize),
             "-co", "TILED=YES", "-co", "COMPRESS=DEFLATE", path, cut],
            check=True,
        )
        path = cut
        geotransform, size = _geotransform(path)

    env = _psql_env(infdb)
    subprocess.run(["psql", "-q", "-X", "-v", "ON_ERROR_STOP=1", "-c", f"DROP TABLE IF EXISTS {schema}.{table};"],
                   check=True, env=env)
    log.info("Loading raster %s into %s.%s", path, schema, table)
    raster2pgsql = subprocess.Popen(
        ["raster2pgsql", "-q", "-k", "-s", str(SRID), "-t", RASTER_TILE_SIZE, "-I", "-C", "-M", path, f"{schema}.{table}"],
        stdout=subprocess.PIPE,
    )
    psql = subprocess.run(["psql", "-q", "-X", "-v", "ON_ERROR_STOP=1"], stdin=raster2pgsql.stdout, env=env,
                          capture_output=True, text=True)
    raster2pgsql.stdout.close()
    if raster2pgsql.wait() != 0 or psql.returncode != 0:
        raise RuntimeError(f"Loading raster {path} failed: {psql.stderr.strip()}")
    origin_x, pixel_x, _, origin_y, _, pixel_y = geotransform
    return {"x_offset": xoff, "y_offset": yoff, "origin_x": origin_x, "origin_y": origin_y,
            "pixel_x": pixel_x, "pixel_y": pixel_y, "width": size[0], "height": size[1]}


# ============================== Vectors and tables ==============================


def _load_vector(infdb: InfDB, schema: str, table: str, path: str, extent, clip: bool):
    """Loads a vector file with ogr2ogr without reprojecting or clipping it (EPSG:4326 is assigned, not transformed)."""
    params = infdb.get_db_parameters_dict()
    # The password is passed in PGPASSWORD, so that it does not end up in the logged command
    connection = f"PG:host={params['host']} port={params['exposed_port']} dbname={params['db']} user={params['user']}"
    args = [
        "ogr2ogr", "-f", "PostgreSQL", connection, path,
        "-nln", f"{schema}.{table}", "-overwrite",
        "-nlt", "PROMOTE_TO_MULTI",
        "-a_srs", f"EPSG:{SRID}",
        "-lco", "GEOMETRY_NAME=geom", "-lco", "FID=ogc_fid", "-lco", "LAUNDER=NO", "-lco", "PRECISION=NO",
    ]
    if clip:
        west, south, east, north = extent
        args += ["-spat", str(west), str(south), str(east), str(north)]
    utils._ogr2ogr(args, infdb, env_extra={"PGPASSWORD": str(params["password"])})


def _load_table(infdb: InfDB, schema: str, table: str, path: str, read_csv: dict):
    """Loads a CSV file as it is read by pandas; row_id keeps the order of the file."""
    df = pd.read_csv(path, **(read_csv or {}))
    df.index.name = "row_id"
    df.to_sql(table, infdb.get_db_engine(), schema=schema, if_exists="replace", index=True, chunksize=10000)


# ============================== MERRA-2 ==============================


def _create_merra_tables(infdb: InfDB, schema: str):
    metadata, data = f"{MERRA_PREFIX}{TS_METADATA_SUFFIX}", f"{MERRA_PREFIX}{TS_DATA_SUFFIX}"
    with infdb.connect() as db:
        db.execute_query(f"""
            CREATE TABLE IF NOT EXISTS {schema}.{metadata} (
                id SERIAL PRIMARY KEY,
                name text,
                decription text,
                grid_id text,
                type text,
                resolution text,
                unit text,
                changelog integer,
                group_id text,
                geom geometry(Polygon, {SRID}),
                UNIQUE(grid_id, name, type)
            );
            CREATE INDEX IF NOT EXISTS {metadata}_name_idx ON {schema}.{metadata} (name);
            CREATE INDEX IF NOT EXISTS {metadata}_geom_idx ON {schema}.{metadata} USING GIST (geom);

            CREATE TABLE IF NOT EXISTS {schema}.{data} (
                ts_metadata_id integer,
                time timestamptz,
                value double precision
            )
            WITH (
                timescaledb.hypertable,
                timescaledb.partition_column='time',
                timescaledb.segmentby='ts_metadata_id'
            );
            CREATE INDEX IF NOT EXISTS {data}_ts_metadata_id_time_idx ON {schema}.{data} (ts_metadata_id, time);
        """)


def _merra_metadata_ids(infdb: InfDB, schema: str, indices, variables: dict) -> dict:
    """Creates the metadata rows (one per cell and variable) and returns {(variable, lat_idx, lon_idx): id}."""
    lat_start, lat_stop, lon_start, lon_stop = indices
    lat_res, lon_res = MERRA_RES
    rows = []
    for variable, (description, unit) in variables.items():
        for i in range(lat_start, lat_stop):
            for j in range(lon_start, lon_stop):
                lat, lon = -90 + i * lat_res, -180 + j * lon_res
                rows.append((f"{MERRA_PREFIX}_{variable}", description, f"{i}_{j}", f"reanalysis:{variable}", unit,
                             lon - lon_res / 2, lat - lat_res / 2, lon + lon_res / 2, lat + lat_res / 2))
    staging = pd.DataFrame(rows, columns=["name", "decription", "grid_id", "type", "unit", "west", "south", "east", "north"])
    metadata = f"{MERRA_PREFIX}{TS_METADATA_SUFFIX}"
    engine = infdb.get_db_engine()
    staging.to_sql(f"{metadata}_staging", engine, schema=schema, if_exists="replace", index=False)
    with infdb.connect() as db:
        db.execute_query(f"""
            INSERT INTO {schema}.{metadata} (name, decription, grid_id, type, resolution, unit, changelog, group_id, geom)
            SELECT name, decription, grid_id, type, '1 hour', unit, 0, '{MERRA_PREFIX}',
                   ST_MakeEnvelope(west, south, east, north, {SRID})
            FROM {schema}.{metadata}_staging
            ON CONFLICT (grid_id, name, type) DO UPDATE SET
                decription = EXCLUDED.decription, unit = EXCLUDED.unit, geom = EXCLUDED.geom;
            DROP TABLE {schema}.{metadata}_staging;
        """)
    ids = pd.read_sql(f"SELECT id, name, grid_id FROM {schema}.{metadata}", engine)
    result = {}
    for row in ids.itertuples():
        i, j = (int(k) for k in row.grid_id.split("_"))
        result[(row.name[len(MERRA_PREFIX) + 1:], i, j)] = row.id
    return result


def _merra_file(folder: str, collection: str, day: datetime.date) -> str:
    """Finds the daily file of a collection; the prefix (MERRA2_300/400/401) and the extension vary between years."""
    files = sorted(glob.glob(os.path.join(folder, f"*tavg1_2d_{collection}_Nx.{day:%Y%m%d}*")))
    if not files:
        raise FileNotFoundError(f"No MERRA-2 {collection} file for {day} in {folder}")
    return files[0]


def _merra_times(variable) -> np.ndarray:
    """Converts the netCDF time axis ('minutes since 2023-01-01 00:30:00') into UTC timestamps."""
    units = variable.attrs["units"]
    if isinstance(units, bytes):
        units = units.decode()
    step, _, start = units.partition(" since ")
    start = pd.Timestamp(start, tz="UTC")
    return start + pd.to_timedelta(variable[:], unit=step.strip())


def _load_merra_year(infdb: InfDB, schema: str, folder: str, year: int, indices):
    log = infdb.get_worker_logger()
    lat_start, lat_stop, lon_start, lon_stop = indices
    data_table = f"{MERRA_PREFIX}{TS_DATA_SUFFIX}"
    first_day = datetime.date(year, 1, 1)

    # Descriptions and units from the files of the first day
    variables = {}
    for collection, names in MERRA_COLLECTIONS.items():
        with h5netcdf.File(_merra_file(folder, collection, first_day), "r") as f:
            lat, lon = f["lat"][:], f["lon"][:]
            if f["lat"].shape[0] != MERRA_SHAPE[0] or f["lon"].shape[0] != MERRA_SHAPE[1] or lat[0] != -90 or lon[0] != -180:
                raise ValueError(f"Unexpected MERRA-2 grid in {folder}: {lat[0]}..{lat[-1]}, {lon[0]}..{lon[-1]}")
            for name in names:
                attrs = f[name].attrs
                variables[name] = tuple(
                    (attrs.get(key, b"").decode() if isinstance(attrs.get(key, ""), bytes) else str(attrs.get(key, "")))
                    for key in ("long_name", "units")
                )
    ids = _merra_metadata_ids(infdb, schema, indices, variables)

    with infdb.connect() as db:
        db.execute_query(
            f"DELETE FROM {schema}.{data_table} WHERE time >= '{year}-01-01' AND time < '{year + 1}-01-01';"
        )

    engine = infdb.get_db_engine()
    id_grids = {
        name: np.array([[ids[(name, i, j)] for j in range(lon_start, lon_stop)] for i in range(lat_start, lat_stop)])
        for name in variables
    }
    day = first_day
    while day.year == year:
        frames = []
        for collection, names in MERRA_COLLECTIONS.items():
            with h5netcdf.File(_merra_file(folder, collection, day), "r") as f:
                times = _merra_times(f["time"])
                for name in names:
                    values = f[name][:, lat_start:lat_stop, lon_start:lon_stop]  # [hour, lat, lon] float32
                    id_grid = id_grids[name]
                    frames.append(pd.DataFrame({
                        "ts_metadata_id": np.broadcast_to(id_grid, values.shape).ravel(),
                        "time": np.repeat(times, id_grid.size),
                        "value": values.astype(np.float64).ravel(),
                    }))
        buf = io.StringIO()
        pd.concat(frames).to_csv(buf, index=False, header=False, date_format="%Y-%m-%d %H:%M:%S+00")
        buf.seek(0)
        conn = engine.raw_connection()
        try:
            cur = conn.cursor()
            cur.copy_expert(f"COPY {schema}.{data_table} (ts_metadata_id, time, value) FROM STDIN WITH (FORMAT csv)", buf)
            conn.commit()
            cur.close()
        finally:
            conn.close()
        if day.day == 1:
            log.info("MERRA-2 %s: loaded up to %s", year, day)
        day += datetime.timedelta(days=1)


# ============================== Entry point ==============================


RASTER_GRID_COLUMNS = {"x_offset": "integer", "y_offset": "integer", "origin_x": "double precision",
                       "origin_y": "double precision", "pixel_x": "double precision", "pixel_y": "double precision",
                       "width": "integer", "height": "integer"}


def _record(infdb: InfDB, schema: str, dataset: str, table: str, source: str, extent, grid: dict = None):
    """Records a loaded table in <schema>.pygreta_import; rasters also get the position of the cut in the source file."""
    west, south, east, north = extent
    grid = grid or {}
    columns = ", ".join(RASTER_GRID_COLUMNS)
    values = [table, dataset, source, west, south, east, north] + [grid.get(c) for c in RASTER_GRID_COLUMNS]
    with infdb.connect() as db:
        db.execute_query(f"""
            CREATE TABLE IF NOT EXISTS {schema}.pygreta_import (
                table_name text PRIMARY KEY, dataset text, source text,
                west double precision, south double precision, east double precision, north double precision,
                imported_at timestamptz
            );
            {" ".join(f"ALTER TABLE {schema}.pygreta_import ADD COLUMN IF NOT EXISTS {c} {t};" for c, t in RASTER_GRID_COLUMNS.items())}
            INSERT INTO {schema}.pygreta_import (table_name, dataset, source, west, south, east, north, {columns}, imported_at)
            VALUES ({", ".join(["%s"] * len(values))}, now())
            ON CONFLICT (table_name) DO UPDATE SET dataset = EXCLUDED.dataset, source = EXCLUDED.source,
                west = EXCLUDED.west, south = EXCLUDED.south, east = EXCLUDED.east, north = EXCLUDED.north,
                {", ".join(f"{c} = EXCLUDED.{c}" for c in RASTER_GRID_COLUMNS)}, imported_at = EXCLUDED.imported_at;
        """, values)


def load(infdb: InfDB) -> bool:
    """Loads the active pyGRETA datasets (rasters, vectors, tables, MERRA-2 years) into the configured schema."""
    log = infdb.get_worker_logger()
    try:
        if not utils.if_active(NAME, infdb):
            return True

        base = infdb.get_config_path([infdb.get_toolname(), "sources", NAME, "path", "base"], type="loader")
        schema = _cfg(infdb, "schema")
        with infdb.connect() as db:
            db.execute_query(f"CREATE SCHEMA IF NOT EXISTS {schema};")
            db.execute_query("CREATE EXTENSION IF NOT EXISTS postgis_raster SCHEMA public CASCADE;")

        extent = _read_extent(infdb, base)
        log.info("pyGRETA extent (west, south, east, north): %s", extent)

        with tempfile.TemporaryDirectory() as tmp_dir:
            for table, dataset in (_cfg(infdb, "rasters") or {}).items():
                if _is_active(dataset):
                    path = os.path.join(base, dataset["file"])
                    grid = _load_raster(infdb, schema, table, path, extent, dataset.get("clip", True), tmp_dir)
                    _record(infdb, schema, "raster", table, dataset["file"], extent, grid)

        for table, dataset in (_cfg(infdb, "vectors") or {}).items():
            if _is_active(dataset):
                _load_vector(infdb, schema, table, os.path.join(base, dataset["file"]), extent, dataset.get("clip", True))
                _record(infdb, schema, "vector", table, dataset["file"], extent)

        for table, dataset in (_cfg(infdb, "tables") or {}).items():
            if _is_active(dataset):
                _load_table(infdb, schema, table, os.path.join(base, dataset["file"]), dataset.get("read_csv"))
                _record(infdb, schema, "table", table, dataset["file"], extent)

        merra = _cfg(infdb, "merra2") or {}
        if _is_active(merra):
            _create_merra_tables(infdb, schema)
            indices = merra_indices(extent)
            for year in merra.get("years", []):
                folder = os.path.join(base, merra["path"].replace("{year}", str(year)))
                log.info("Loading MERRA-2 %s from %s (cells lat %s, lon %s)", year, folder, indices[:2], indices[2:])
                _load_merra_year(infdb, schema, folder, int(year), indices)
                _record(infdb, schema, "time series", f"{MERRA_PREFIX}{TS_DATA_SUFFIX}:{year}", merra["path"], extent)

        log.info("pyGRETA data loaded successfully")
        sys.exit(0)
    except Exception as err:
        log.exception("An error occurred while loading the pyGRETA data: %s", str(err))
        sys.exit(1)
