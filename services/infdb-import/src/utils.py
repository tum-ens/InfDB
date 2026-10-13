import csv
import json
import math
import multiprocessing
import os
import random
import shlex
import subprocess  # nosec B404 - GDAL and database CLI tools are required by the importer.
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Iterable, List, Optional, Union
from urllib.parse import quote, unquote, urljoin, urlparse
from xml.parsers import expat
from zipfile import BadZipFile, ZipFile

import chardet
import geopandas as gpd
import psycopg2
import requests
from bs4 import BeautifulSoup
from pyinfdb import InfDB
from pyinfdb.dependencies import scope_patterns
from pyinfdb.redaction import add_db_log_filter, db_command_passwords, redact_db_details, redact_db_errors
from pySmartDL import SmartDL

from .aria2_cache import download_targets
from .shared_files import cached_download, shared_file_lock

# ============================== Constants ==============================
HTTP_TIMEOUT_SECONDS: int = 60
WGET_PROGRESS_BAR: bool = True  # preserve SmartDL progress bar behavior

GPKG_EXT: str = ".gpkg"
SQL_SCHEMA_GEOMETRY_COL: str = "geom"

# ============================== Internal helpers ==============================


def _ensure_list(value) -> List:
    """Returns value as list (wraps scalars); passes through lists unchanged."""
    if isinstance(value, list):
        return value
    return [value]


def _fetch_html(url: str) -> BeautifulSoup:
    """Fetches a URL and returns a BeautifulSoup parser (html.parser)."""
    resp = requests.get(url, timeout=HTTP_TIMEOUT_SECONDS)
    resp.raise_for_status()
    return BeautifulSoup(resp.content, "html.parser")


def _pg_connstring_for_gdal(infdb: InfDB) -> str:
    """Builds a GDAL/OGR PostgreSQL connection string.

    ogr2ogr expects 'dbname', not 'db'.
    """
    # use InfDB helper that returns merged DB params
    params = infdb.get_db_parameters_dict()
    return (
        f"PG:host={params['host']} "
        f"port={params['exposed_port']} "
        f"dbname={params['db']} "
        f"user={params['user']} "
        f"password={params['password']}"
    )


def _pg_connstring_for_psql(infdb: InfDB) -> str:
    """Builds a PostgreSQL connection string for psql/libpq tools (URI format).

    Used by: psql, raster2pgsql, pg_dump, pg_restore, etc.
    """
    params = infdb.get_db_parameters_dict()
    return (
        f"postgresql://{quote(str(params['user']), safe='')}:{quote(str(params['password']), safe='')}"
        f"@{params['host']}:{params['exposed_port']}/{quote(str(params['db']), safe='')}"
    )


def _ogr2ogr(cmd_args, infdb, env_extra=None):
    """Executes ogr2ogr with environment tuned for speed.

      - PG_USE_COPY=YES : streams via COPY (very fast)
      - OGR_ENABLE_PARTIAL_REPROJECTION=TRUE : small perf boost

    Handles spaces in arguments safely (no shell) and logs output line by line.
    Raises RuntimeError if ogr2ogr exits with non-zero code.
    """
    log = infdb.get_worker_logger()

    # Normalize input to a proper list of strings
    if isinstance(cmd_args, str):
        cmd_args = shlex.split(cmd_args)
    elif not isinstance(cmd_args, (list, tuple)) or not cmd_args:
        raise ValueError("ogr2ogr expects a non-empty list or command string")

    # Build environment
    env = os.environ.copy()
    env["PG_USE_COPY"] = "YES"
    env["OGR_ENABLE_PARTIAL_REPROJECTION"] = "TRUE"
    if env_extra:
        env.update(env_extra)

    # Log the command for debugging (shell-escaped for readability only)
    passwords = db_command_passwords(cmd_args) + (env.get("PGPASSWORD"),)
    add_db_log_filter(log, passwords)
    log.info("Executing ogr2ogr: %s", shlex.join(map(str, redact_db_details(cmd_args, passwords))))

    with redact_db_errors(passwords):
        # Run safely (no shell), capture stdout/stderr merged
        proc = subprocess.Popen(  # nosec B603 - Importer-built ogr2ogr argv; arguments are passed without a shell.
            list(map(str, cmd_args)),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            env=env,
        )

        for line in proc.stdout or []:
            log.info(line.rstrip())

        rc = proc.wait()
        if rc != 0:
            raise RuntimeError(f"ogr2ogr failed with code {rc}")
        log.info("ogr2ogr completed successfully.")


# ======================== toggles & config helpers ========================


def if_multiprocesing(infdb: InfDB) -> bool:
    """Returns True if multiprocessing is enabled via config (original spelling/API)."""
    status = infdb.get_config_value([infdb.get_toolname(), "multiproccesing", "status"])
    return status == "active"


def if_active(service: str, infdb: InfDB) -> bool:
    """Tells whether a given source service is active; logs decision.

    Args:
        service: Service key under `loader.sources`.

    Returns:
        True if active; False otherwise (with informational log).
    """
    status = infdb.get_config_value([infdb.get_toolname(), "sources", service, "status"])
    log = infdb.get_worker_logger()
    if status == "active":
        log.info("Loading %s data...", service)
        return True
    log.info("%s skips, status not active", service)
    return False


def any_element_in_string(target_string: str, elements: Iterable[str]) -> bool:
    """Returns True if any element is a substring of the target string."""
    return any(element in target_string for element in elements)


# ======================== downloading / scraping ========================


def get_links(url: str, ending: str, flt: str, infdb: InfDB) -> list[str]:
    """Scrapes links from a page matching an ending and substring filter.

    Args:
        url: Page URL to scrape.
        ending: Required file suffix (e.g., '.zip').
        flt: Case-insensitive substring that must appear in the href.

    Returns:
        List of absolute link URLs, de-duplicated.
    """
    log = infdb.get_worker_logger()
    soup = _fetch_html(url)
    links: list[str] = []
    for a in soup.find_all("a", href=True):
        href = a.get("href")
        if not isinstance(href, str):
            continue
        if href.endswith(ending) and flt in href.lower():
            full_url = urljoin(url, href)
            if full_url not in links:
                links.append(full_url)
    log.debug(links)
    return links


def _requests_download(
    url: str,
    dest_dir: str,
    infdb: InfDB,
    username: str,
    access_token: str,
    timeout=60,
    max_retries=5,
    backoff_base=1.5,
    chunk=1024 * 1024,
) -> str:
    """Fetches HEAD (size if available) → streamed GET with retries/backoff."""
    os.makedirs(dest_dir, exist_ok=True)

    # filename from URL path
    filename = os.path.basename(urlparse(url).path) or "download"
    dest = os.path.join(dest_dir, filename)
    with shared_file_lock(dest):
        log = infdb.get_worker_logger()

        auth = (username, access_token)
        session = requests.Session()
        session.auth = auth

        # HEAD: get size if available
        size = None
        try:
            with session.head(url, allow_redirects=True, timeout=timeout) as r:
                if r.ok and "content-length" in r.headers:
                    size = int(r.headers["content-length"])
        except Exception as exc:
            log.exception("Exception occurred during _requests_download(): %s", exc)

        # short-circuit if already present with same size
        if size and os.path.exists(dest) and os.path.getsize(dest) == size:
            log.info("File %s already exists (size match).", dest)
            return dest
        if os.path.exists(dest):
            log.info("File %s already exists (size unknown); skipping re-download.", dest)
            return dest

        # GET with retries
        for attempt in range(max_retries + 1):
            try:
                with session.get(url, stream=True, timeout=timeout) as resp:
                    resp.raise_for_status()
                    tmp = dest + ".part"
                    with open(tmp, "wb") as f:
                        for b in resp.iter_content(chunk_size=chunk):
                            if b:
                                f.write(b)
                    if size and os.path.getsize(tmp) != size:
                        raise IOError(f"Size mismatch: expected {size}, got {os.path.getsize(tmp)}")
                    os.replace(tmp, dest)
                    log.info("Downloaded %s", dest)
                    return dest
            except Exception as e:
                if attempt >= max_retries:
                    # don’t leak creds in logs
                    log.error("Download failed for %s: %s", url, e.__class__.__name__)
                    raise
                sleep_s = (backoff_base**attempt) + random.uniform(0, 0.25 * backoff_base)  # nosec B311 - Retry jitter, no security token.
                log.warning("Retry %d/%d for %s in %.1fs", attempt + 1, max_retries, url, sleep_s)
                time.sleep(sleep_s)

        session.close()
        raise ValueError("max_retries must allow at least one download attempt")


def download_files(
    urls,
    file_path: str,
    infdb: InfDB,
    protocol: str = "http",
    username: str | None = None,
    access_token: str | None = None,
) -> list[str]:
    """Downloads files using either the requests library (WebDAV) or SmartDL.

    If `webdav` provided → use requests (supports WebDAV basic auth).
    Else → use SmartDL (your current async flow).
    """
    # Create base path if base_path is supposed to be a directory
    filename, name, extension = get_file_from_url(file_path)
    log = infdb.get_worker_logger()
    if extension:
        base_path = os.path.dirname(file_path)
    else:
        base_path = file_path
    os.makedirs(base_path, exist_ok=True)

    url_list = _ensure_list(urls)

    # Auth path (WebDAV or protected HTTP)
    if protocol == "webdav":
        if not username:
            username = os.getenv("WEBDAV_NEED_INTERNAL_USERNAME")
            log.debug("Using username from environment: %s", username)
        if not access_token:
            access_token = os.getenv("WEBDAV_NEED_INTERNAL_ACCESS_TOKEN")
            log.debug("Using WebDAV access token from environment")

        if not username or not access_token:
            raise ValueError("WebDAV protocol requires username and access_token for authentication.")

        results = []
        for url in url_list:
            results.append(_requests_download(url, base_path, infdb, username=username, access_token=access_token))
        return results

    def download_one(url: str) -> str:
        target = SmartDL(url, file_path, progress_bar=WGET_PROGRESS_BAR).get_dest()

        def fetch(temporary: Path) -> None:
            downloader = SmartDL(url, str(temporary), progress_bar=WGET_PROGRESS_BAR)
            downloader.start(blocking=False)
            downloader.wait()
            if not downloader.isSuccessful():
                raise RuntimeError("Download provider reported failure")

        return cached_download(target, fetch)

    if not url_list:
        return []
    files: list[str] = []
    failures: list[str] = []
    with ThreadPoolExecutor(max_workers=min(8, len(url_list))) as downloads:
        pending = [downloads.submit(download_one, url) for url in url_list]
        for url, future in zip(url_list, pending, strict=True):
            try:
                files.append(future.result())
            except Exception:
                failures.append(os.path.basename(urlparse(url).path))
    if failures:
        raise RuntimeError(f"{len(failures)} download(s) failed; first file: {failures[0]}")
    return files


def unzip(zip_files, unzip_dir: str, infdb: InfDB) -> None:
    """Extracts one or more zip files into `unzip_dir`, skipping if already extracted.

    Args:
        zip_files: A single .zip path or list of .zip paths.
        unzip_dir: Destination directory for extracted files.
    """
    log = infdb.get_worker_logger()
    os.makedirs(unzip_dir, exist_ok=True)
    with shared_file_lock(Path(unzip_dir) / ".extract"):
        for zip_file in _ensure_list(zip_files):
            try:
                with ZipFile(zip_file, "r") as zf:
                    members = zf.infolist()
                    all_exist = all(
                        info.is_dir()
                        or (
                            os.path.isfile(os.path.join(unzip_dir, info.filename))
                            and os.path.getsize(os.path.join(unzip_dir, info.filename)) == info.file_size
                        )
                        for info in members
                    )
                    if all_exist:
                        log.info("Skipping %s — all files already extracted.", zip_file)
                        continue
                    log.info("Unzipping %s", zip_file)
                    zf.extractall(unzip_dir)
            except BadZipFile as e:
                log.error("Error unzipping %s: %s", zip_file, e)
                raise


def _aria2_targets(urls: list[str], output_filename: str | None = None) -> list[tuple[str, str]]:
    """Validate canonical target names and legacy URL-encoded aliases before I/O."""
    targets = []
    names: set[str] = set()
    for url in urls:
        if any(char in url for char in "\r\n\0"):
            raise ValueError("Download URLs must not contain control characters")
        encoded_name = urlparse(url).path.rsplit("/", 1)[-1]
        filename = output_filename if output_filename is not None else unquote(encoded_name)
        aliases = {filename}
        if output_filename is None:
            aliases.add(encoded_name)
        if any(
            not name
            or name in (".", "..")
            or "/" in name
            or "\\" in name
            or any(ord(char) < 32 or ord(char) == 127 for char in name)
            for name in aliases
        ):
            raise ValueError("Download targets require non-empty local filenames")
        if names & aliases:
            raise ValueError("Download targets require distinct local filenames")
        names.update(aliases)
        targets.append((url, filename))
    return targets


def download_aria2c(
    infdb: InfDB,
    url: str,
    output_dir: str | Path,
    output_filename: str | None = None,
    connections: int = 4,
    max_connection_per_server: int = 4,
    continue_download: bool = True,
    allow_overwrite: bool = False,
    auto_file_renaming: bool = False,
    quiet: bool = True,
) -> None:
    """Download a required resource using verified, serialized cache revalidation."""
    targets = _aria2_targets([url], output_filename)
    download_targets(
        Path(output_dir),
        targets,
        infdb.get_worker_logger(),
        connections=connections,
        split=max_connection_per_server,
        use_cache=continue_download,
        allow_overwrite=True if continue_download else allow_overwrite,
        auto_file_renaming=False if continue_download else auto_file_renaming,
        quiet=quiet,
    )


def download_aria2c_many(
    infdb: InfDB,
    urls: List[str],
    output_dir: str | Path,
    connections: int = 8,
    max_connection_per_server: int = 8,
    continue_download: bool = True,
    quiet: bool = True,
    *,
    allow_missing: bool = False,
) -> set[str]:
    """Download resources concurrently, optionally tolerating per-resource HTTP 404.

    Permission, network, and server errors remain fatal, including in a batch
    that also contains expected missing tiles. Failed files cannot become cache
    hits or supply stale input to a loader.
    """
    targets = _aria2_targets([url.strip() for url in urls])
    return download_targets(
        Path(output_dir),
        targets,
        infdb.get_worker_logger(),
        connections=connections,
        split=max_connection_per_server,
        use_cache=continue_download,
        quiet=quiet,
        allow_missing=allow_missing,
    )


def is_well_formed_xml(path: str | Path) -> bool:
    """Checks that a file is well-formed XML by streaming it through expat (no tree is built)."""
    parser = expat.ParserCreate()
    try:
        with open(path, "rb") as f:
            parser.ParseFile(f)
        return True
    except (expat.ExpatError, OSError):
        return False


def do_cmd(
    infdb: InfDB,
    cmd: str | List[str],
    shell: bool = False,
    *,
    check: bool = True,
    env: dict[str, str] | None = None,
) -> int:
    """Executes a shell command.

    - If `cmd` is a string and shell=False: split into argv via shlex.split (safe).
    - If `cmd` is a string and shell=True: pass directly to shell (needed for pipes, redirections).
    - If `cmd` is a list: passed as-is.
    """
    if isinstance(cmd, str) and not shell:
        cmd = shlex.split(cmd)
    return infdb_do_cmd(infdb, cmd, is_shell_interpreted=shell, check=check, env=env)


# =================== geospatial / DB import helpers ===================


def resolve_scope_patterns(scope: Union[str, Iterable[str], None]) -> List[str]:
    """Turns config scope into a list of SQL LIKE patterns.

    Backward compatible behavior:
      - "05"        -> "05%"
      - "09474126"  -> "09474126%"
      - "05%"       -> "05%"   (already a LIKE pattern)
      - "09_"       -> "09_"   (already a LIKE pattern)
    """
    return list(scope_patterns(scope))


def fetch_scope_ags_from_db(infdb: InfDB) -> List[str]:
    """Resolves configured scope into the concrete list of municipality AGS values by querying opendata.bkg_vg5000_gem.

    Returns a list of AGS strings (unique, stable order).
    """
    log = infdb.get_worker_logger()
    scope_raw = infdb.get_config_value([infdb.get_toolname(), "scope"])
    patterns = resolve_scope_patterns(scope_raw)

    if not patterns:
        log.warning("No scope configured; returning empty AGS list.")
        return []

    # Build: ags LIKE %s OR ags LIKE %s ...
    where_sql = " OR ".join(["ags LIKE %s"] * len(patterns))
    log.info("Resolving scope -> AGS via DB (patterns=%s)", patterns)
    with infdb.connect() as db:
        schema = db.prepare_source_views(["bkg_vg5000_gem"], None)
        sql = f"""
            SELECT DISTINCT ags
            FROM {schema}.bkg_vg5000_gem
            WHERE {where_sql}
            ORDER BY ags;
        """
        rows = db.execute_query(sql, tuple(patterns))
        return [str(r[0]) for r in rows]


def materialize_scope_table(infdb: InfDB) -> None:
    """Creates `opendata.scope` once from the resolved AGS selection.

    This is run before multiprocessing to avoid race conditions where multiple processes
    try to `replace` (drop/create) the `opendata.scope` table at the same time.
    """
    log = infdb.get_worker_logger()
    engine = infdb.get_db_engine()

    ags_list = fetch_scope_ags_from_db(infdb)
    if not ags_list:
        log.warning("Scope resolved to 0 AGS rows. Skipping opendata.scope materialization.")
        return

    with infdb.connect() as db:
        schema = db.prepare_source_views(["bkg_vg5000_gem"], None)
        sql = f"""
            SELECT *
            FROM {schema}.bkg_vg5000_gem
            WHERE ags = ANY(%s)
        """
        gdf_scope = gpd.read_postgis(sql, con=db.conn, geom_col="geom", params=(ags_list,))

    gdf_scope.to_postgis(
        "scope",
        engine,
        schema="opendata",
        if_exists="replace",
        index=False,
    )
    log.info("Materialized opendata.scope (%d rows).", len(gdf_scope))


def get_envelop(infdb: InfDB) -> gpd.GeoDataFrame:
    """Returns one combined GeoDataFrame for the configured scope, loaded from DB.

    Uses a short-lived psycopg2 connection and closes it explicitly to avoid
    keeping SQLAlchemy engine/pool connections alive in multiprocessing code.
    """
    log = infdb.get_worker_logger()
    ags_list = fetch_scope_ags_from_db(infdb)
    if not ags_list:
        log.warning("Scope resolved to 0 AGS rows. Returning empty GeoDataFrame.")
        return gpd.GeoDataFrame()

    with infdb.connect() as db:
        schema = db.prepare_source_views(["bkg_vg5000_gem"], None)
        sql = f"""
            SELECT *
            FROM {schema}.bkg_vg5000_gem
            WHERE ags = ANY(%s)
        """
        gdf_scope = gpd.read_postgis(
            sql,
            con=db.conn,
            geom_col="geom",
            params=(ags_list,),
        )
        return gdf_scope


# ============================== file helpers ==============================


def get_subdirectories_by_suffix(folder, suffix):
    """Returns all subdirectories in `folder` whose names end with `suffix`."""
    folder = Path(folder)
    return [str(p) for p in folder.iterdir() if p.is_dir() and p.name.endswith(suffix)]


def get_all_files(folder_path: str, ending: str) -> list[str]:
    """Recursively collects all files under `folder_path` with the given ending."""
    files: list[str] = []
    for dirpath, _, filenames in os.walk(folder_path):
        for filename in filenames:
            if filename.lower().endswith(ending):
                files.append(os.path.join(dirpath, filename))
    files.sort()
    return files


def get_file(folder_path: str, filename: str, ending: str, infdb: InfDB) -> Optional[str]:
    """Returns the newest file path in `folder_path` containing `filename` and ending with `ending`.
    Necessary for data that was updated by provider:
    All data is saved in files -> selects newest to save in database."""
    files = get_all_files(folder_path, ending)
    log = infdb.get_worker_logger()
    matching = [f for f in files if filename.lower() in Path(f).stem.lower()]
    if not matching:
        # This lookup is also used for optional Census resolutions. The caller
        # decides whether absence is fatal; required operations will raise.
        log.warning("No files found containing '%s' with ending '%s' in %s", filename, ending, folder_path)
        return None
    newest = max(matching, key=os.path.getmtime)
    return newest


def get_website_links(url: str, infdb: InfDB) -> list[str]:
    """Returns all .zip links found on the given page (absolute or relative hrefs)."""
    soup = _fetch_html(url)
    log = infdb.get_worker_logger()
    links = [
        href for a in soup.find_all("a", href=True) if isinstance(href := a.get("href"), str) and href.endswith(".zip")
    ]
    for link in links:
        log.debug(link)
    return links


def get_file_from_url(url: str):
    """Splits a URL into (filename, stem, extension) triple."""
    path = urlparse(url).path
    filename = os.path.basename(path)
    name, extension = os.path.splitext(filename)
    return filename, name, extension


# ======================= encoding / processes =======================


def ensure_utf8_encoding(filepath: str, infdb: InfDB) -> str:
    """Detects file encoding; if not UTF-8, re-encodes to a temp UTF-8 CSV and returns its path."""
    log = infdb.get_worker_logger()
    with open(filepath, "rb") as f:
        raw = f.read()
        result = chardet.detect(raw)
        source_encoding = result["encoding"]

    if source_encoding is None:
        raise ValueError(f"Could not detect encoding of file: {filepath}")

    if source_encoding.lower() != "utf-8":
        log.info("Re-encoding file from %s to UTF-8: %s", source_encoding, filepath)
        temp_path = filepath + "_utf8.csv"
        with (
            open(filepath, "r", encoding=source_encoding, errors="replace") as src,
            open(temp_path, "w", encoding="utf-8") as dst,
        ):
            for line in src:
                dst.write(line)
        return temp_path

    return filepath


def get_number_processes(infdb: InfDB) -> int:
    """Determines worker process count based on CPU count and config max_cores."""
    log = infdb.get_worker_logger()
    number_processes = 1
    max_processes = infdb.get_config_value([infdb.get_toolname(), "multiproccesing", "max_cores"]) or 1
    if infdb.get_config_value([infdb.get_toolname(), "multiproccesing", "status"]) == "active":
        number_processes = min(multiprocessing.cpu_count(), max_processes)
    log.debug("Max processes: %s, Number of processes: %s", max_processes, number_processes)
    return number_processes


# ======================= import / export to PostGIS =======================
# --------------------------------------------------------------------------


def get_gpkg_layers(gpkg: str) -> List[str]:
    """List all layer names in a GeoPackage via ogrinfo (JSON, with a text fallback)."""
    try:
        out = subprocess.check_output(["ogrinfo", "-ro", "-q", "-json", str(gpkg)], text=True)  # nosec B603, B607 - Fixed ogrinfo argv; deployment PATH supplies GDAL, no shell.
        data = json.loads(out)
        return [lyr["name"] for lyr in data.get("layers", []) if "name" in lyr]
    except Exception:
        # Fallback: parse "1: layer_name (Geometry Type)" lines.
        out = subprocess.check_output(["ogrinfo", "-ro", "-q", str(gpkg)], text=True, stderr=subprocess.STDOUT)  # nosec B603, B607 - Fixed ogrinfo argv; deployment PATH supplies GDAL, no shell.
        return [line.split(":", 1)[1].split("(")[0].strip() for line in out.splitlines() if ":" in line and "(" in line]


def import_layers(
    input_file,
    layers,
    schema,
    infdb: InfDB,
    prefix="",
    layer_names=None,
    scope=True,
    overwrite=True,
    clip_buffer_m=0,
):
    epsg = (infdb.get_db_parameters_dict() or {}).get("epsg")
    if epsg is None:
        raise ValueError("Database EPSG is required for spatial CSV import")
    dst = _pg_connstring_for_gdal(infdb)
    log = infdb.get_worker_logger()

    # Prepare destination table names
    if layer_names is None:
        layer_names = layers
    if prefix:
        layer_names = [f"{prefix}_{name}" for name in layer_names]

    # Get clipping geometry if requested
    clipsrc_opt = []
    tmp_gpkg = None

    if scope:
        clip_wkt, clip_method, _ = get_clip_geometry(target_crs=epsg, infdb=infdb, buffer_m=clip_buffer_m)

        if not clip_wkt:
            raise RuntimeError("Requested scope has no usable clip geometry")
        if clip_wkt:
            tmp_gpkg = tempfile.NamedTemporaryFile(
                prefix="clip_boundary_",
                suffix=".gpkg",
                delete=False,
            ).name
            try:
                from shapely import wkt as shapely_wkt

                clip_geom = shapely_wkt.loads(clip_wkt)
                clip_gdf = gpd.GeoDataFrame([{"geom": clip_geom}], geometry="geom", crs=f"EPSG:{epsg}")
                clip_gdf.to_file(tmp_gpkg, layer="clip_boundary", driver="GPKG")
                clipsrc_opt = ["-clipsrc", tmp_gpkg, "-clipsrclayer", "clip_boundary"]
                log.info(f"Clipping enabled: {clip_method} method")
            except Exception:
                log.exception("Could not prepare requested scope clip; aborting layer import")
                try:
                    os.remove(tmp_gpkg)
                except OSError:
                    pass
                raise

    # Import each layer
    written = set()
    for src_layer, dst_name in zip(layers, layer_names, strict=True):
        log.info(f"Importing '{src_layer}' → {schema}.{dst_name}")

        # Overwrite each destination table once; further layers into the same table append
        layer_overwrite = overwrite and dst_name not in written
        written.add(dst_name)

        args = (
            [
                "ogr2ogr",
                "-progress",
                "-f",
                "PostgreSQL",
                dst,
                input_file,
                "-nln",
                f"{schema}.{dst_name}",
                "-nlt",
                "PROMOTE_TO_MULTI",
                "-lco",
                "GEOMETRY_NAME=geom",
                "-lco",
                "PRECISION=NO",
                "-t_srs",
                f"EPSG:{epsg}",
                # "-makevalid",
            ]
            + (["-overwrite"] if layer_overwrite else ["-append"])
            + clipsrc_opt
            + [src_layer]
        )

        _ogr2ogr(args, infdb)

    # Cleanup temp file
    if tmp_gpkg and os.path.exists(tmp_gpkg):
        try:
            os.remove(tmp_gpkg)
        except Exception:  # nosec B110 - Best-effort deletion of the temporary clipping GeoPackage after import.
            pass


def fast_copy_points_csv(
    infdb: InfDB,
    csv_path: str,
    schema: str,
    table_name: str,
    x_col: str,
    y_col: str,
    srid_src: int = 3035,
    epsg: int | None = None,
    drop_existing: bool = True,
    create_spatial_index: bool = True,
    clip_to_scope: bool = True,
    column_types: dict | None = None,
):
    log = infdb.get_worker_logger()
    params = infdb.get_db_parameters_dict()
    epsg = (infdb.get_db_parameters_dict() or {}).get("epsg")
    if epsg is None:
        raise ValueError("Database EPSG is required for spatial CSV import")

    # Read CSV header
    with open(csv_path, "r", encoding="utf-8", errors="replace", newline="") as f:
        reader = csv.reader(f, delimiter=";")
        header = [h.strip().lower() for h in next(reader)]

    if x_col.lower() not in header or y_col.lower() not in header:
        raise ValueError(f"Missing coordinate columns: {x_col}, {y_col}")

    # Connect to database
    with redact_db_errors((params["password"],)):
        conn = psycopg2.connect(
            dbname=params["db"],
            user=params["user"],
            password=params["password"],
            host=params["host"],
            port=params["exposed_port"],
        )
    conn.autocommit = True
    cur = conn.cursor()

    staging = f"{table_name}__staging"

    try:
        # Step 1: Drop existing tables
        if drop_existing:
            cur.execute(f'DROP TABLE IF EXISTS "{schema}"."{table_name}" CASCADE;')
        cur.execute(f'DROP TABLE IF EXISTS "{schema}"."{staging}" CASCADE;')

        # Step 2: Create UNLOGGED staging table (all TEXT columns)
        cols_sql = ", ".join(f'"{c}" text' for c in header)
        cur.execute(f'CREATE UNLOGGED TABLE "{schema}"."{staging}" ({cols_sql});')

        # Step 3: COPY data from CSV
        log.info(f"Importing {csv_path} → staging table...")
        with open(csv_path, "r", encoding="utf-8", errors="replace") as f:
            cur.copy_expert(
                f'COPY "{schema}"."{staging}" ({", ".join(f"""\"{c}\"""" for c in header)}) '
                f"FROM STDIN WITH (FORMAT csv, DELIMITER ';', HEADER true);",
                f,
            )

        # Step 4: Build SELECT with type casts (x/y + YAML-driven types)
        x_l = x_col.lower()
        y_l = y_col.lower()

        column_types = column_types or {}
        # make keys lowercase and types lowercase
        column_types = {k.strip().lower(): v.strip().lower() for k, v in column_types.items()}

        def cast_expr(c: str) -> str:
            # Always cast coordinates (usually safe)
            if c in (x_l, y_l):
                return f'"{c}"::double precision AS "{c}"'

            t = column_types.get(c)
            if not t:
                return f'"{c}"'

            if t in ("bigint", "integer", "int"):
                pg_t = "bigint" if t == "bigint" else "integer"
                # treat '-' as NULL, then strip non-digits, then cast
                return (
                    f"NULLIF(regexp_replace("
                    f"NULLIF(NULLIF(NULLIF(\"{c}\", '-'), '–'), '—'),"
                    f"'[^0-9-]', '', 'g'), '')"
                    f'::{pg_t} AS "{c}"'
                )

            if t in ("double precision", "numeric", "real"):
                pg_t = "double precision" if t == "double precision" else t
                # treat '-' as NULL, convert comma decimals, then cast
                return (
                    f"NULLIF(replace(NULLIF(NULLIF(NULLIF(\"{c}\", '-'), '–'), '—'),',', '.'), '')::{pg_t} AS \"{c}\""
                )

            if t in ("text", "varchar"):
                return f'"{c}"'

            return f'"{c}"::{t} AS "{c}"'

        select_cols = ", ".join(cast_expr(c) for c in header)

        # Step 5: Get clipping WHERE clause
        where_clause = ""
        if clip_to_scope:
            clip_wkt, clip_method, _ = get_clip_geometry(target_crs=epsg, infdb=infdb)

            if clip_wkt:
                where_clause = f"""
                    WHERE ST_Intersects(
                        ST_Transform(
                            ST_SetSRID(
                                ST_MakePoint(
                                    "{x_col}"::double precision,
                                    "{y_col}"::double precision
                                ),
                                {srid_src}
                            ),
                            {epsg}
                        ),
                        ST_GeomFromText('{clip_wkt}', {epsg})
                    )
                """
                log.info(f"Clipping enabled: {clip_method} method")

        # Step 6: Create final table with geometry + clipping in one SQL
        log.info(f"Creating final table{' with clipping' if where_clause else ''}...")
        cur.execute(f"""
            CREATE TABLE "{schema}"."{table_name}" AS
            SELECT
                {select_cols},
                ST_Transform(
                    ST_SetSRID(
                        ST_MakePoint(
                            "{x_col}"::double precision,
                            "{y_col}"::double precision
                        ),
                        {srid_src}
                    ),
                    {epsg}
                )::geometry(Point, {epsg}) AS geom
            FROM "{schema}"."{staging}"
            {where_clause};
        """)

        # Step 8: Create spatial index
        if create_spatial_index:
            log.info("Creating spatial index...")
            cur.execute(f'CREATE INDEX "{table_name}_geom_gix" ON "{schema}"."{table_name}" USING GIST (geom);')

        # Step 9: Index the grid coordinates, which is how downstream tools join these tables
        cur.execute(f'CREATE INDEX "{table_name}_mp_idx" ON "{schema}"."{table_name}" ("{x_col}", "{y_col}");')

        # Refresh statistics before downstream tools join the newly loaded rows.
        cur.execute(f'ANALYZE "{schema}"."{table_name}";')

    finally:
        # Cleanup: Drop staging table
        cur.execute(f'DROP TABLE IF EXISTS "{schema}"."{staging}" CASCADE;')
        cur.close()
        conn.close()


def fast_copy_pivoted_grid_csv(
    infdb: InfDB,
    csv_path: str,
    schema: str,
    table_name: str,
    x_col: str,
    y_col: str,
    id_col: str,
    merkmal_col: str,
    code_col: str,
    value_col: str,
    merkmal_filter: str,
    pivot_codes: dict,
    delimiter: str = ",",
    srid_src: int = 3035,
    epsg: int | None = None,
    drop_existing: bool = True,
    create_spatial_index: bool = True,
    clip_to_scope: bool = True,
):
    """Loads a long-format Zensus grid CSV (one row per cell/attribute/code)
    into a wide per-cell table, same staging-then-server-side-SELECT approach
    as fast_copy_points_csv. Two differences from that source shape drive the
    two extra steps below: there is no x/y column, only an INSPIRE grid id
    (e.g. CRS3035RES100mN2686500E4335700) encoding the cell's lower-left
    corner, and the value we want is spread across several rows instead of
    several columns, so it has to be pivoted rather than cast.

    pivot_codes maps output column name -> the Auspraegung_Code (as it
    appears in the CSV) to sum into that column, restricted to rows where
    merkmal_col equals merkmal_filter.
    """
    log = infdb.get_worker_logger()
    params = infdb.get_db_parameters_dict()
    epsg = (infdb.get_db_parameters_dict() or {}).get("epsg")
    if epsg is None:
        raise ValueError("Database EPSG is required for spatial CSV import")

    # Read CSV header
    with open(csv_path, "r", encoding="utf-8", errors="replace", newline="") as f:
        reader = csv.reader(f, delimiter=delimiter)
        header = [h.strip().lower() for h in next(reader)]

    id_l, merkmal_l, code_l, value_l = (c.lower() for c in (id_col, merkmal_col, code_col, value_col))
    for required in (id_l, merkmal_l, code_l, value_l):
        if required not in header:
            raise ValueError(f"Missing column: {required}")

    # Connect to database
    conn = psycopg2.connect(
        dbname=params["db"],
        user=params["user"],
        password=params["password"],
        host=params["host"],
        port=params["exposed_port"],
    )
    conn.autocommit = True
    cur = conn.cursor()

    staging = f"{table_name}__staging"

    try:
        # Step 1: Drop existing tables
        if drop_existing:
            cur.execute(f'DROP TABLE IF EXISTS "{schema}"."{table_name}" CASCADE;')
        cur.execute(f'DROP TABLE IF EXISTS "{schema}"."{staging}" CASCADE;')

        # Step 2: Create UNLOGGED staging table (all TEXT columns), one row
        # per cell/attribute/code triple exactly as the source CSV has it
        cols_sql = ", ".join(f'"{c}" text' for c in header)
        cur.execute(f'CREATE UNLOGGED TABLE "{schema}"."{staging}" ({cols_sql});')

        # Step 3: COPY data from CSV
        log.info(f"Importing {csv_path} → staging table...")
        with open(csv_path, "r", encoding="utf-8", errors="replace") as f:
            cur.copy_expert(
                f'COPY "{schema}"."{staging}" ({", ".join(f"""\"{c}\"""" for c in header)}) '
                f"FROM STDIN WITH (FORMAT csv, DELIMITER '{delimiter}', HEADER true);",
                f,
            )

        # Step 4: Build the pivot columns, one SUM(...) FILTER per requested code
        pivot_cols_sql = ",\n                ".join(
            f"""sum(NULLIF(regexp_replace("{value_l}", '[^0-9-]', '', 'g'), '')::bigint)
                    FILTER (WHERE "{code_l}" = '{code}') AS "{column}\""""
            for column, code in pivot_codes.items()
        )

        # Step 5: Get clipping WHERE clause
        where_clause = ""
        if clip_to_scope:
            clip_wkt, clip_method, _ = get_clip_geometry(target_crs=epsg, infdb=infdb)

            if clip_wkt:
                where_clause = f"""
                    WHERE ST_Intersects(
                        ST_Transform(
                            ST_SetSRID(
                                ST_MakePoint("{x_col}", "{y_col}"),
                                {srid_src}
                            ),
                            {epsg}
                        ),
                        ST_GeomFromText('{clip_wkt}', {epsg})
                    )
                """
                log.info(f"Clipping enabled: {clip_method} method")

        # Step 6: Pivot to one row per cell and create the final table with
        # geometry + clipping in one SQL. The grid id's lower-left corner
        # (…N<northing>E<easting>) plus 50m gives the cell centre, matching
        # the +50 convention the wide Zensus tables already use for x_mp/y_mp,
        # so the two line up in downstream joins.
        log.info(f"Creating final table{' with clipping' if where_clause else ''}...")
        cur.execute(f"""
            CREATE TABLE "{schema}"."{table_name}" AS
            WITH pivoted AS (
                SELECT
                    (substring("{id_l}" from 'E(\\d+)$')::double precision + 50) AS "{x_col}",
                    (substring("{id_l}" from 'N(\\d+)E')::double precision + 50) AS "{y_col}",
                    {pivot_cols_sql}
                FROM "{schema}"."{staging}"
                WHERE "{merkmal_l}" = '{merkmal_filter}'
                GROUP BY "{id_l}"
            )
            SELECT
                *,
                ST_Transform(
                    ST_SetSRID(
                        ST_MakePoint("{x_col}", "{y_col}"),
                        {srid_src}
                    ),
                    {epsg}
                )::geometry(Point, {epsg}) AS geom
            FROM pivoted
            {where_clause};
        """)

        # Step 7: Create spatial index
        if create_spatial_index:
            log.info("Creating spatial index...")
            cur.execute(f'CREATE INDEX "{table_name}_geom_gix" ON "{schema}"."{table_name}" USING GIST (geom);')

        # Step 8: Index the grid coordinates, which is how downstream tools join these tables
        cur.execute(f'CREATE INDEX "{table_name}_mp_idx" ON "{schema}"."{table_name}" ("{x_col}", "{y_col}");')

    finally:
        # Cleanup: Drop staging table
        cur.execute(f'DROP TABLE IF EXISTS "{schema}"."{staging}" CASCADE;')
        cur.close()
        conn.close()


def get_clip_buffer_m(infdb: InfDB, source: str) -> float:
    """Read a non-negative road clip buffer in meters (also for older configs)."""
    value = infdb.get_config_value([infdb.get_toolname(), "sources", source, "clip_buffer_m"])
    buffer_m = float(500 if value is None else value)
    if not math.isfinite(buffer_m) or buffer_m < 0:
        raise ValueError(f"{source}.clip_buffer_m must be finite and non-negative")
    return buffer_m


def get_clip_geometry(target_crs: int, infdb: InfDB, state_prefix: Optional[str] = None, buffer_m: float = 0):
    """Gets clipping geometry for the configured scope.

    This is the single source of truth for spatial clipping used by both
    import_layers() and fast_copy_points_csv().

    Parameters:
        target_crs: Target EPSG code (e.g., 25832 for UTM32N)
        buffer_m: Optional outward buffer in meters; applied in EPSG:3035 before output reprojection.

    Returns:
        tuple: (geometry_wkt, method_used, row_count_estimate) or (None, None, None) if no clipping
    """
    gdf_envelope = get_envelop(infdb)
    log = infdb.get_worker_logger()

    if state_prefix:
        p = str(state_prefix).strip().replace("%", "").replace("_", "")
        # if they pass "05" => keep "05"; if "05780139" => keep full string
        gdf_envelope = gdf_envelope[gdf_envelope["ags"].astype(str).str.startswith(p)]

    if gdf_envelope is None or gdf_envelope.empty:
        log.info("Scope envelope is empty; no clipping applied.")
        return None, None, None

    # Road clips need a margin around generalized BKG boundaries. Buffer in a
    # meter-based CRS even when the requested output CRS is geographic.
    if buffer_m:
        clip_geom = gdf_envelope.to_crs(epsg=3035).unary_union.buffer(buffer_m)
        clip_geom = gpd.GeoSeries([clip_geom], crs=3035).to_crs(epsg=target_crs).iloc[0]
    else:
        clip_geom = gdf_envelope.to_crs(epsg=target_crs).unary_union
    method = "buffered" if buffer_m else "exact"
    clip_wkt = clip_geom.wkt
    area_km2 = clip_geom.area / 1_000_000
    log.info(f"Using {method} geometry clip: {len(gdf_envelope)} polygons, {area_km2:.1f} km², buffer {buffer_m} m")
    return clip_wkt, method, len(gdf_envelope)


def get_clip_geometries_per_scope(target_crs: int, infdb: InfDB):
    """Returns one exact clipping geometry per resolved municipality AGS.

    Returns a list of dicts:
      {
        "scope": "<resolved AGS>",
        "landkreis": "<first 5 digits>",
        "geom": shapely geometry (in target_crs),
        "bbox": (minx, miny, maxx, maxy),
      }
    Intended for cases where you need to process each scope separately:
    For DGM1: build a separate -te + -cutline + output raster for each AGS.
    That avoids one huge raster with a lot of NoData; you get one small raster per municipality.
    """
    log = infdb.get_worker_logger()

    gdf = get_envelop(infdb)
    if gdf is None or gdf.empty:
        log.info("No valid per-scope clip geometries; no clipping will be applied.")
        return []

    results = []
    for ags, sub in gdf.groupby("ags", sort=False):
        if sub is None or sub.empty:
            log.warning("No envelope polygons found for scope %s", ags)
            continue

        gdf_tr = sub.to_crs(epsg=target_crs)
        geom = gdf_tr.unary_union
        minx, miny, maxx, maxy = geom.bounds

        ags = str(ags).strip()

        results.append(
            {
                "scope": ags,
                "landkreis": ags[:5],
                "geom": geom,
                "bbox": (minx, miny, maxx, maxy),
            }
        )

    if not results:
        log.info("No valid per-scope clip geometries; no clipping will be applied.")
    else:
        log.info("Prepared %d per-scope clip geometries (exact).", len(results))

    return results


def create_building_tables(infdb: InfDB) -> None:
    """Creates {schema}.building_view and {schema}.building_surface directly from
    citydb using the fortiss method.

    Steps:
    - Build per-attribute helper tables (one row per feature_id) in the helper
      schema (building_helpers.sql).
    - building_view: one row per building (or per 902 part), attributes +
      lod2Solid geometry (building_view.sql). No residential/scope filter — the
      table holds ALL buildings; residential selection happens downstream.
    - building_surface: classified surfaces (709/710/712) linked via the
      boundary FK, including 902 parts (building_surface.sql). gemeindeschluessel
      is attached in the same CREATE via a helper join (no post-hoc UPDATE).
    """
    log = infdb.get_worker_logger()

    output_schema = infdb.get_config_value([infdb.get_toolname(), "sources", "lod2", "schema"])
    helper_schema = "building_helpers"

    try:
        with infdb.connect() as db:
            log.info(f"building tables: building helper tables in schema '{helper_schema}'...")
            db.execute_sql_file(
                "sql/building_helpers.sql",
                {"helper_schema": helper_schema},
            )

            log.info(f"building tables: creating {output_schema}.building_view...")
            db.execute_sql_file(
                "sql/building_view.sql",
                {"output_schema": output_schema, "helper_schema": helper_schema},
            )
            log.info(f"{output_schema}.building_view completed")

            log.info(f"building tables: creating {output_schema}.building_surface...")
            db.execute_sql_file(
                "sql/building_surface.sql",
                {"output_schema": output_schema, "helper_schema": helper_schema},
            )
            log.info(f"{output_schema}.building_surface completed")
    except Exception:
        infdb.get_logger().exception(f"{output_schema}.building_view / building_surface failed")
        raise


# ============================== Shell helper ==============================


def infdb_do_cmd(
    infdb: InfDB,
    cmd: str | List[str],
    is_shell_interpreted: bool = False,
    *,
    check: bool = True,
    env: dict[str, str] | None = None,
) -> int:
    """
    Executes a shell command, streaming output to the logger.

    Args:
        cmd: Command to run. Can be a string or a list of strings.
        is_shell_interpreted: If True, run command through the shell.
               Default is False for security. **Warning:** Setting is_shell_interpreted=True
                 is considered unsafe in general and should be used with caution!

    Returns:
        Zero on success. With check=False, returns any process exit code.

    Raises:
        ValueError: If `cmd` is empty.
        OSError: If the process cannot be started (e.g., command not found).
        subprocess.CalledProcessError: For a non-zero exit with check=True.
        ValueError: If shell mode receives a list instead of a command string.
    """

    log = infdb.get_worker_logger()

    if not cmd:
        raise ValueError("cmd must be a non-empty string")

    run_cmd: str | list[str]
    passwords = db_command_passwords(cmd) + ((env or {}).get("PGPASSWORD"),)
    add_db_log_filter(log, passwords)
    if is_shell_interpreted:
        if not isinstance(cmd, str):
            raise ValueError("shell mode requires a command string")
        command_name = shlex.split(cmd)[0]
        # A raster2pgsql | psql pipeline must also fail when the producer fails.
        run_cmd = "set -o pipefail; " + cmd
    else:
        command_name = cmd[0] if isinstance(cmd, list) else shlex.split(cmd)[0]
        run_cmd = cmd

    # GDAL/libpq arguments can contain database passwords. Record the executable
    # and status without reproducing their full arguments in logs or exceptions.
    log.info("Executing external command: %s (shell=%s)", command_name, is_shell_interpreted)
    with (
        redact_db_errors(passwords),
        subprocess.Popen(
            run_cmd,
            shell=is_shell_interpreted,  # nosec B602
            executable="/bin/bash" if is_shell_interpreted else None,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
            env=env,
        ) as process,
    ):
        if process.stdout:
            for line in process.stdout:
                log.info(line.rstrip())
        return_code = process.wait()
    if return_code == 0:
        log.info("Command completed successfully.")
    else:
        if check:
            log.error("Command %s failed with return code %s", command_name, return_code)
            raise subprocess.CalledProcessError(return_code, command_name)
        log.warning("Optional command %s returned %s", command_name, return_code)
    return return_code
