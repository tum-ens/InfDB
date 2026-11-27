import csv
import json
import multiprocessing
import os
import random
import shlex
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any, Callable, Iterable, List, Optional, Union
from urllib.parse import urljoin, urlparse
from zipfile import BadZipFile, ZipFile

import chardet
import geopandas as gpd
import psycopg2
import requests
from bs4 import BeautifulSoup
from pyinfdb import InfDB
from pySmartDL import SmartDL
from .import_state import ImportOptions, ImportStage, ImportState, ImportMode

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
        f"postgresql://{params['user']}:{params['password']}@{params['host']}:{params['exposed_port']}/{params['db']}"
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
    log.info("Executing ogr2ogr: %s", shlex.join(map(str, cmd_args)))

    # Run safely (no shell), capture stdout/stderr merged
    proc = subprocess.Popen(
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
        href = a["href"]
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
    username: str | None = None,
    access_token: str | None = None,
    timeout: int = 60,
    max_retries: int = 5,
    backoff_base: float = 1.5,
    chunk: int = 1024 * 1024,
    *,
    filename: str | None = None,
) -> str:
    """Resume HTTP/WebDAV downloads using byte ranges and verified lengths.

    Partial bytes and response metadata persist across process restarts. Strong
    ETags (or Last-Modified) protect against appending a changed representation.
    Without validators, size-based resume assumes the remote content is stable.
    Do not run concurrent writers for the same destination.
    """
    import hashlib
    import re

    if chunk <= 0 or max_retries < 0:
        raise ValueError("chunk must be positive and max_retries non-negative")

    filename = filename or os.path.basename(urlparse(url).path) or "download"
    if Path(filename).name != filename or filename in (".", ".."):
        raise ValueError("filename must be a basename")

    destination = Path(dest_dir) / filename
    destination.parent.mkdir(parents=True, exist_ok=True)
    part = Path(str(destination) + ".part")
    metadata_path = Path(str(destination) + ".download.json")
    metadata_tmp = Path(str(metadata_path) + ".tmp")
    source_id = hashlib.sha256(url.encode()).hexdigest()
    log = infdb.get_worker_logger()

    def read_metadata():
        try:
            value = json.loads(metadata_path.read_text(encoding="utf-8"))
            return value if isinstance(value, dict) else {}
        except (OSError, ValueError):
            return {}

    def save_metadata(value):
        metadata_tmp.write_text(json.dumps(value), encoding="utf-8")
        metadata_tmp.replace(metadata_path)

    def length(headers):
        value = headers.get("Content-Length")
        if value is None:
            return None
        result = int(value)
        if result < 0:
            raise ValueError("Negative Content-Length")
        return result

    def validator(headers):
        etag = headers.get("ETag")
        if etag and not etag.startswith("W/"):
            return etag
        return headers.get("Last-Modified")

    metadata = read_metadata()
    with requests.Session() as session:
        session.headers.update({"Accept-Encoding": "identity", "User-Agent": "Mozilla/5.0"})
        if username is not None or access_token is not None:
            if not username or not access_token:
                raise ValueError("Both username and access_token are required")
            session.auth = (username, access_token)
        last_error = None
        for attempt in range(max_retries + 1):
            try:
                total, current_validator = None, None
                try:
                    with session.head(url, allow_redirects=True, timeout=timeout) as head:
                        head.raise_for_status()
                        if head.headers.get("Content-Encoding", "identity").lower() == "identity":
                            total = length(head.headers)
                            current_validator = validator(head.headers)
                except (requests.RequestException, ValueError):
                    # HEAD is optional. A GET may still support byte ranges.
                    pass

                same_source = metadata.get("source") in (None, source_id)
                changed = not same_source or (
                    metadata.get("validator") is not None
                    and current_validator is not None
                    and metadata["validator"] != current_validator
                ) or (
                    metadata.get("total") is not None and total is not None
                    and metadata["total"] != total
                )
                if changed:
                    part.unlink(missing_ok=True)
                    metadata = {"source": source_id, "validator": current_validator,
                                "total": total, "complete": False}
                    save_metadata(metadata)
                elif metadata.get("complete", not metadata) and destination.is_file() and total is not None and destination.stat().st_size == total:
                    log.info("Download already complete: %s (%d bytes)", destination, total)
                    return str(destination)

                # Old helpers wrote directly to the destination. Adopt a shorter
                # legacy file only when HEAD supplies a usable expected size.
                if not changed and metadata.get("complete", not metadata) and not part.exists() and destination.is_file() and total is not None:
                    if 0 < destination.stat().st_size < total:
                        destination.replace(part)
                offset = part.stat().st_size if part.exists() else 0
                if total is not None and offset > total:
                    part.unlink()
                    offset = 0
                # Do not finalize solely from file size: the last response may
                # have failed validation. A range request confirms EOF below.
                headers = {}
                if offset:
                    headers["Range"] = f"bytes={offset}-"
                    saved_validator = metadata.get("validator")
                    if saved_validator:
                        headers["If-Range"] = saved_validator
                    log.info("Resuming %s from byte %d", destination.name, offset)

                with session.get(url, headers=headers, stream=True, timeout=timeout) as response:
                    if response.status_code == 416 and offset:
                        match = re.fullmatch(r"bytes \*/(\d+)", response.headers.get("Content-Range", ""))
                        response_validator = validator(response.headers)
                        validator_changed = (metadata.get("validator") and response_validator
                                             and metadata["validator"] != response_validator)
                        if match and int(match[1]) == offset and not validator_changed and (total is None or total == offset):
                            part.replace(destination)
                            save_metadata({"source": source_id, "validator": response_validator or current_validator or metadata.get("validator"), "total": offset, "complete": True})
                            return str(destination)
                        part.unlink(missing_ok=True)
                        metadata = {}
                        raise IOError("Unsatisfied range; retrying the download from zero")
                    response.raise_for_status()
                    if response.headers.get("Content-Encoding", "identity").lower() != "identity":
                        raise IOError("Server ignored identity encoding; byte resume is unsafe")
                    body_length = length(response.headers)
                    response_validator = validator(response.headers)
                    if response.status_code == 206:
                        match = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", response.headers.get("Content-Range", ""))
                        if not match:
                            raise IOError("Missing or invalid Content-Range")
                        start, end, response_total = map(int, match.groups())
                        if start != offset or end < start or end >= response_total:
                            raise IOError("Unexpected Content-Range bounds")
                        if total is not None and total != response_total:
                            part.unlink(missing_ok=True)
                            metadata = {}
                            raise IOError("Remote size changed during resume")
                        if offset and metadata.get("validator") and response_validator and metadata["validator"] != response_validator:
                            part.unlink(missing_ok=True)
                            metadata = {}
                            raise IOError("Remote validator changed during resume")
                        expected_body = end - start + 1
                        if body_length is not None and body_length != expected_body:
                            raise IOError("Content-Length disagrees with Content-Range")
                        total = response_total
                        mode = "ab" if offset else "wb"
                    elif response.status_code == 200:
                        # A server may ignore Range or return a new representation
                        # after If-Range. Never append a full response.
                        offset, mode = 0, "wb"
                        expected_body = body_length
                        if body_length is not None:
                            total = body_length  # GET is authoritative over HEAD.
                        elif current_validator and response_validator and current_validator != response_validator:
                            total = None  # HEAD described an older representation.
                    else:
                        raise IOError(f"Unexpected download status {response.status_code}")
                    metadata = {"source": source_id, "validator": response_validator, "total": total, "complete": False}
                    # Truncate before updating metadata for a new representation.
                    with part.open(mode) as output:
                        save_metadata(metadata)
                        received = 0

                        progress_interval = 15.0  # seconds
                        started_at = time.monotonic()
                        last_progress = started_at

                        for block in response.iter_content(chunk_size=chunk):
                            if not block:
                                continue

                            if expected_body is not None and received + len(block) > expected_body:
                                raise IOError("Response exceeds its declared length")

                            output.write(block)
                            received += len(block)

                            now = time.monotonic()
                            if now - last_progress >= progress_interval:
                                elapsed = max(now - started_at, 0.001)

                                # Bytes transferred during this HTTP response.
                                speed_mib = received / elapsed / (1024 * 1024)

                                # Includes bytes already downloaded before a resumed request.
                                current_bytes = offset + received
                                current_mib = current_bytes / (1024 * 1024)

                                if total is not None and total > 0:
                                    log.info(
                                        "Download progress %s: %.1f%% "
                                        "(%.1f / %.1f MiB, %.1f MiB/s)",
                                        filename,
                                        min(current_bytes / total * 100, 100.0),
                                        current_mib,
                                        total / (1024 * 1024),
                                        speed_mib,
                                    )
                                else:
                                    log.info(
                                        "Download progress %s: %.1f MiB downloaded "
                                        "(%.1f MiB/s, total size unknown)",
                                        filename,
                                        current_mib,
                                        speed_mib,
                                    )

                                last_progress = now

                    if expected_body is not None and received != expected_body:
                        raise IOError("Response ended before its declared length")
                    if total is not None and part.stat().st_size != total:
                        raise IOError("Download is not yet complete")
                part.replace(destination)
                metadata["complete"] = True
                save_metadata(metadata)
                return str(destination)
            except (requests.RequestException, OSError, ValueError) as exc:
                last_error = exc
                # Avoid logging signed URLs or credentials embedded in exceptions.
                log.warning("Download attempt %d failed for %s (%s)", attempt + 1, destination.name, type(exc).__name__)
                if attempt < max_retries:
                    time.sleep(min(backoff_base ** attempt, 30))
        raise RuntimeError(f"Unable to download {destination.name} after {max_retries + 1} attempts") from last_error


def download_files(
    urls, file_path: str, infdb: InfDB, protocol: str = "http",
    username: str = None, access_token: str = None,
    *, destination_is_file: bool | None = None,
) -> list[str]:
    """Use shared resumable requests for HTTP(S)/WebDAV.

    A directory downloads URL basenames. A file destination requires one URL.
    Explicit destination_is_file resolves extensionless files/dotted directories;
    otherwise the existing extension-based convention is retained.
    Non-HTTP URLs retain the SmartDL backend. HTTP downloads run sequentially.
    """
    url_list = _ensure_list(urls)
    if not url_list:
        return []
    destination = Path(file_path)
    if destination_is_file is None:
        destination_is_file = not destination.is_dir() and bool(destination.suffix)
    if destination_is_file and len(url_list) != 1:
        raise ValueError("A file destination requires exactly one URL")
    base = destination.parent if destination_is_file else destination
    base.mkdir(parents=True, exist_ok=True)
    log = infdb.get_worker_logger()
    if protocol == "webdav":
        if not username:
            username = os.getenv("WEBDAV_NEED_INTERNAL_USERNAME")
            log.debug("Using username from environment: %s", username)
        if not access_token:
            access_token = os.getenv("WEBDAV_NEED_INTERNAL_ACCESS_TOKEN")
            log.debug("Using access token from environment: %s", access_token)

        if not username or not access_token:
            raise ValueError("WebDAV requires username and access_token")
    names = [destination.name if destination_is_file else os.path.basename(urlparse(u).path) or "download" for u in url_list]
    if len(set(names)) != len(names):
        raise ValueError("Download URLs have colliding destination filenames")
    results = []
    for url, name in zip(url_list, names, strict=True):
        if urlparse(url).scheme.lower() in ("http", "https"):
            results.append(_requests_download(url, str(base), infdb, username, access_token, filename=name))
        else:
            obj = SmartDL(url, str(base / name), progress_bar=WGET_PROGRESS_BAR)
            obj.start(blocking=True)
            if not obj.isSuccessful():
                raise RuntimeError(f"Download failed: {name}")
            results.append(obj.get_dest())
    return results


def unzip(zip_files, unzip_dir: str, infdb: InfDB) -> None:
    """Extracts one or more zip files into `unzip_dir`, skipping if already extracted.

    Args:
        zip_files: A single .zip path or list of .zip paths.
        unzip_dir: Destination directory for extracted files.
    """
    log = infdb.get_worker_logger()
    os.makedirs(unzip_dir, exist_ok=True)
    for zip_file in _ensure_list(zip_files):
        try:
            with ZipFile(zip_file, "r") as zf:
                members = zf.namelist()
                all_exist = all(os.path.exists(os.path.join(unzip_dir, m)) for m in members)
                if all_exist:
                    log.info("Skipping %s — all files already extracted.", zip_file)
                    continue
                log.info("Unzipping %s", zip_file)
                zf.extractall(unzip_dir)
        except BadZipFile as e:
            log.error("Error unzipping %s: %s", zip_file, e)


def download_aria2c(
    infdb: InfDB,
    url: str,
    output_dir: str | Path,
    output_filename: str = None,
    connections: int = 4,
    max_connection_per_server: int = 4,
    continue_download: bool = True,
    allow_overwrite: bool = False,
    auto_file_renaming: bool = False,
    quiet: bool = True,
) -> None:
    """Downloads files using aria2c with configurable options."""

    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    # Build command
    cmd_parts: list[str] = ["aria2c", "--auto-save-interval=5", "--always-resume=false"]

    # Connection settings
    if continue_download:
        cmd_parts.append("-c")

    if connections > 1:
        cmd_parts.extend(["-x", str(connections)])

    if max_connection_per_server > 1:
        cmd_parts.extend(["-s", str(max_connection_per_server)])

    # Overwrite behavior
    cmd_parts.append(f"--allow-overwrite={str(allow_overwrite).lower()}")

    cmd_parts.append(f"--auto-file-renaming={str(auto_file_renaming).lower()}")

    # Logging
    if quiet:
        cmd_parts.extend(["--summary-interval=60", "--console-log-level=warn"])

    # Output location
    cmd_parts.extend(["-d", str(output_dir)])

    if output_filename:
        cmd_parts.extend(["-o", output_filename])

    # URL (last argument) – no quotes here, just a normal arg
    cmd_parts.append(url)

    # Execute: pass argv list so subprocess can find `aria2c`
    return_code = do_cmd(infdb, cmd_parts)
    if return_code != 0:
        raise RuntimeError(f"aria2c download failed with return code {return_code}")


def download_aria2c_many(
    infdb: InfDB,
    urls: List[str],
    output_dir: str | Path,
    connections: int = 8,
    max_connection_per_server: int = 8,
    continue_download: bool = True,
    quiet: bool = True,
) -> int:
    """Downloads many URLs using aria2c in one shot (-i input_file).

    Much faster than calling aria2c once per file. Returns the aria2c exit code.
    """
    if not urls:
        return
    if any("\n" in u or "\r" in u for u in urls):
        raise ValueError("aria2 URLs must not contain newlines")
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    # write URL list
    url_file = output_dir / "_aria2_urls.txt"
    with open(url_file, "w", encoding="utf-8") as f:
        for u in urls:
            f.write(u.strip() + "\n")

    cmd_parts: list[str] = ["aria2c", "--auto-save-interval=5", "--always-resume=false", "--auto-file-renaming=false", "--allow-overwrite=false"]

    if continue_download:
        # Plain -c treats an older local file as a partial download and appends the
        # server's tail to it (corrupted hybrid) or saves the new version as X.1.gml.
        # Instead, re-download a file only when the server copy changed:
        #   --remote-time     sets the local mtime to the server's Last-Modified
        #   --conditional-get sends If-Modified-Since (304 -> skipped, 200 -> replaced)
        # Interrupted downloads still resume through aria2's .aria2 control file.
        cmd_parts.extend(
            [
                "--conditional-get=true",
                "--remote-time=true",
                "--allow-overwrite=true",
                "--auto-file-renaming=false",
            ]
        )
    cmd_parts.extend(["-x", str(connections), "-s", str(max_connection_per_server)])

    if quiet:
        cmd_parts.extend(["--summary-interval=60", "--console-log-level=warn"])

    cmd_parts.extend(["-d", str(output_dir), "-i", str(url_file)])

    # Non-zero is expected when some tiles do not exist on the server (e.g. grid cells
    # without data), so it is returned instead of raised. do_cmd already logs it.
    return do_cmd(infdb, cmd_parts)


def do_cmd(infdb: InfDB, cmd: str | List[str], shell: bool = False) -> int:
    """Executes a shell command.

    - If `cmd` is a string and shell=False: split into argv via shlex.split (safe).
    - If `cmd` is a string and shell=True: pass directly to shell (needed for pipes, redirections).
    - If `cmd` is a list: passed as-is.
    """
    if isinstance(cmd, str) and not shell:
        cmd = shlex.split(cmd)
    return infdb_do_cmd(infdb, cmd, is_shell_interpreted=shell)

def do_cmd(infdb: InfDB, cmd: str | List[str], shell: bool = False, env: dict | None = None) -> int:
    """Executes a shell command.

    - If `cmd` is a string and shell=False: split into argv via shlex.split (safe).
    - If `cmd` is a string and shell=True: pass directly to shell (needed for pipes, redirections).
    - If `cmd` is a list: passed as-is.
    """
    if isinstance(cmd, str) and not shell:
        cmd = shlex.split(cmd)

    return infdb_do_cmd(infdb, cmd, is_shell_interpreted=shell, env=env)


# =================== geospatial / DB import helpers ===================


def resolve_scope_patterns(scope: Union[str, Iterable[str], None]) -> List[str]:
    """Turns config scope into a list of SQL LIKE patterns.

    Backward compatible behavior:
      - "05"        -> "05%"
      - "09474126"  -> "09474126%"
      - "05%"       -> "05%"   (already a LIKE pattern)
      - "09_"       -> "09_"   (already a LIKE pattern)
    """
    if scope is None:
        return []

    if isinstance(scope, str):
        items = [scope]
    else:
        items = list(scope)

    patterns: List[str] = []
    for s in items:
        s = str(s).strip()
        if not s:
            continue
        if "%" in s or "_" in s:
            patterns.append(s)
        else:
            patterns.append(f"{s}%")
    return patterns


def fetch_scope_ags_from_db(infdb: InfDB) -> List[str]:
    """Resolves configured scope into the concrete list of municipality AGS values by querying opendata.bkg_vg5000_gem.

    Returns a list of AGS strings (unique, stable order).
    """
    log = infdb.get_worker_logger()
    params = infdb.get_db_parameters_dict() or {}

    scope_raw = infdb.get_config_value([infdb.get_toolname(), "scope"])
    patterns = resolve_scope_patterns(scope_raw)

    if not patterns:
        log.warning("No scope configured; returning empty AGS list.")
        return []

    # Build: ags LIKE %s OR ags LIKE %s ...
    where_sql = " OR ".join(["ags LIKE %s"] * len(patterns))
    sql = f"""
        SELECT DISTINCT ags
        FROM opendata.bkg_vg5000_gem
        WHERE {where_sql}
        ORDER BY ags;
    """

    log.info("Resolving scope -> AGS via DB (patterns=%s)", patterns)

    conn = psycopg2.connect(
        dbname=params["db"],
        user=params["user"],
        password=params["password"],
        host=params["host"],
        port=params["exposed_port"],
    )
    try:
        with conn.cursor() as cur:
            cur.execute(sql, patterns)
            rows = cur.fetchall()
            return [str(r[0]) for r in rows]
    finally:
        conn.close()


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

    sql = """
        SELECT *
        FROM opendata.bkg_vg5000_gem
        WHERE ags = ANY(%s)
    """
    gdf_scope = gpd.read_postgis(sql, con=engine, geom_col="geom", params=(ags_list,))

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
    params = infdb.get_db_parameters_dict() or {}

    ags_list = fetch_scope_ags_from_db(infdb)
    if not ags_list:
        log.warning("Scope resolved to 0 AGS rows. Returning empty GeoDataFrame.")
        return gpd.GeoDataFrame()

    sql = """
        SELECT *
        FROM opendata.bkg_vg5000_gem
        WHERE ags = ANY(%s)
    """

    conn = psycopg2.connect(
        dbname=params["db"],
        user=params["user"],
        password=params["password"],
        host=params["host"],
        port=params["exposed_port"],
    )

    try:
        gdf_scope = gpd.read_postgis(
            sql,
            con=conn,
            geom_col="geom",
            params=(ags_list,),
        )
        return gdf_scope
    finally:
        conn.close()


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
        log.error("No files found containing '%s' with ending '%s' in %s", filename, ending, folder_path)
        return None
    newest = max(matching, key=os.path.getmtime)
    return newest


def get_website_links(url: str, infdb: InfDB) -> list[str]:
    """Returns all .zip links found on the given page (absolute or relative hrefs)."""
    soup = _fetch_html(url)
    log = infdb.get_worker_logger()
    links = [a["href"] for a in soup.find_all("a", href=True) if a["href"].endswith(".zip")]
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
        out = subprocess.check_output(["ogrinfo", "-ro", "-q", "-json", str(gpkg)], text=True)
        data = json.loads(out)
        return [lyr["name"] for lyr in data.get("layers", []) if "name" in lyr]
    except Exception:
        # Fallback: parse "1: layer_name (Geometry Type)" lines.
        out = subprocess.check_output(["ogrinfo", "-ro", "-q", str(gpkg)], text=True, stderr=subprocess.STDOUT)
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
):
    epsg = (infdb.get_db_parameters_dict() or {}).get("epsg")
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
        clip_wkt, clip_method, _ = get_clip_geometry(target_crs=epsg, infdb=infdb)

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
            except Exception as e:
                log.warning(f"Could not prepare clip geometry; proceeding without clip. Error: {e}")
                clipsrc_opt = []

    # Import each layer
    first = True
    for src_layer, dst_name in zip(layers, layer_names, strict=True):
        log.info(f"Importing '{src_layer}' → {schema}.{dst_name}")

        # Only the first layer uses -overwrite; subsequent ones append
        layer_overwrite = overwrite and first
        first = False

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
        except Exception:
            pass


def fast_copy_points_csv(
    infdb: InfDB,
    csv_path: str,
    schema: str,
    table_name: str,
    x_col: str,
    y_col: str,
    srid_src: int = 3035,
    epsg: int = None,
    drop_existing: bool = True,
    create_spatial_index: bool = True,
    clip_to_scope: bool = True,
    column_types: dict | None = None,
):
    log = infdb.get_worker_logger()
    params = infdb.get_db_parameters_dict()
    epsg = (infdb.get_db_parameters_dict() or {}).get("epsg")

    # Read CSV header
    with open(csv_path, "r", encoding="utf-8", errors="replace", newline="") as f:
        reader = csv.reader(f, delimiter=";")
        header = [h.strip().lower() for h in next(reader)]

    if x_col.lower() not in header or y_col.lower() not in header:
        raise ValueError(f"Missing coordinate columns: {x_col}, {y_col}")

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
    epsg: int = None,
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


def get_clip_geometry(target_crs: int, infdb: InfDB, state_prefix: Optional[str] = None):
    """Gets clipping geometry for the configured scope.

    This is the single source of truth for spatial clipping used by both
    import_layers() and fast_copy_points_csv().

    Parameters:
        target_crs: Target EPSG code (e.g., 25832 for UTM32N)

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

    # Transform to target CRS
    gdf_transformed = gdf_envelope.to_crs(epsg=target_crs)

    # Use actual boundary polygons (most accurate)
    clip_geom = gdf_transformed.unary_union
    clip_wkt = clip_geom.wkt
    area_km2 = clip_geom.area / 1_000_000
    log.info(f"Using exact geometry clip: {len(gdf_transformed)} polygons, {area_km2:.1f} km²")
    return clip_wkt, "exact", len(gdf_transformed)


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

def infdb_do_cmd(infdb: InfDB, cmd: str | List[str], is_shell_interpreted: bool = False, env: dict | None = None) -> int:
    """
    Executes a shell command, streaming output to the logger.

    Args:
        cmd: Command to run. Can be a string or a list of strings.
        is_shell_interpreted: If True, run command through the shell.
               Default is False for security. **Warning:** Setting is_shell_interpreted=True
                 is considered unsafe in general and should be used with caution!

    Returns:
        The process exit code (0 indicates success; non-zero indicates failure).

    Raises:
        ValueError: If `cmd` is empty.
        OSError: If the process cannot be started (e.g., command not found).
    """

    log = infdb.get_worker_logger()

    if not cmd:
        raise ValueError("cmd must be a non-empty string")

    log.info("Executing command: %s", cmd)
    process = subprocess.Popen(
        cmd,
        shell=is_shell_interpreted,  # nosec B602
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
        env=env,
    )
    if process.stdout:
        for line in process.stdout:
            log.info(line.rstrip())
    return_code = process.wait()
    if return_code == 0:
        log.info("Command completed successfully.")
    else:
        log.error("Command failed with return code %s", return_code)
    return return_code

# ============================== Stateful Import helpers ==============================

def get_import_options(
    infdb: InfDB,
    source: str,
    *,
    clean: bool | None = None,
    overwrite: bool | None = None,
    resume: bool | None = None,
) -> ImportOptions:
    """Resolve the loader's three-mode import behavior.

    Resolution order:
    1. Source-specific ``import_mode``.
    2. Global ``infdb-import.import_mode``.
    3. ``resume`` as the default.

    Explicit keyword arguments are primarily useful for tests and internal
    callers. Enabling one explicitly disables the other two modes.
    """
    tool_name = infdb.get_toolname()

    configured_mode = infdb.get_config_value(
        [tool_name, "sources", source, "import_mode"]
    )

    if configured_mode is None:
        configured_mode = infdb.get_config_value(
            [tool_name, "import_mode"]
        )

    mode_text = str(configured_mode or ImportMode.RESUME).strip().lower()

    try:
        mode = ImportMode(mode_text)
    except ValueError as exc:
        valid_modes = ", ".join(item.value for item in ImportMode)
        raise ValueError(
            f"Invalid import_mode {configured_mode!r} for loader "
            f"{source!r}. Expected one of: {valid_modes}."
        ) from exc

    flags = {
        "clean": mode == ImportMode.CLEAN,
        "overwrite": mode == ImportMode.OVERWRITE,
        "resume": mode == ImportMode.RESUME,
    }

    explicit = {
        "clean": clean,
        "overwrite": overwrite,
        "resume": resume,
    }

    explicitly_enabled = [
        name for name, value in explicit.items() if value is True
    ]

    if len(explicitly_enabled) > 1:
        raise ValueError(
            "Only one import mode may be explicitly enabled."
        )

    if explicitly_enabled:
        selected = explicitly_enabled[0]
        flags = {
            "clean": selected == "clean",
            "overwrite": selected == "overwrite",
            "resume": selected == "resume",
        }
    else:
        for name, value in explicit.items():
            if value is False:
                flags[name] = False

    return ImportOptions(**flags)

def clean_target(infdb: InfDB, schema: str, target: str | None = None, *, target_type: str = "table", cascade: bool = True,) -> None:
    """Remove an imported target from the database."""

    log = infdb.get_worker_logger()

    if target_type == "schema":
        statement = f'DROP SCHEMA IF EXISTS "{schema}" CASCADE;'
        target_name = schema
    elif target_type == "table":
        if not target:
            raise ValueError("target is required when target_type='table'")

        cascade_sql = " CASCADE" if cascade else ""
        statement = (
            f'DROP TABLE IF EXISTS "{schema}"."{target}"{cascade_sql};'
        )
        target_name = f"{schema}.{target}"
    else:
        raise ValueError(f"Unsupported target type: {target_type}")

    log.info("Cleaning import target %s (%s)", target_name, target_type)

    with infdb.connect() as db:
        db.execute_query(statement)

def execute_stage(
    *,
    stage: ImportStage,
    state: ImportState,
    options: ImportOptions,
    infdb: InfDB,
    fn: Callable[..., Any],
    cleanup_fn: Callable[[], None] | None = None,
    resumable: bool = False,
    **kwargs,
) -> Any:
    """
    Executes a loader stage with resume/overwrite handling.
    Parameters
    ----------
    stage:
        Current import stage.
    state:
        ImportState instance.
    options:
        ImportOptions instance.
    infdb:
        Current InfDB instance.
    fn:
        Function implementing the stage.
    cleanup_fn:
        Optional cleanup function executed before a non-resumable stage
        is restarted.
    resumable:
        Whether the stage can resume from partial progress.
    kwargs:
        Passed directly to fn().
    """
    log = infdb.get_worker_logger()

    # Resume mode
    if options.resume and state.is_complete(stage):
        log.info(
            "Skipping stage '%s' because it is already completed.",
            stage,
        )
        return None
    
    # Overwrite mode
    if options.overwrite:
        if cleanup_fn:
            log.info(
                "Overwrite enabled; cleaning stage '%s'.",
                stage,
            )
            cleanup_fn()

    # Resume handling for non-resumable stages
    elif options.resume and not resumable:
        stage_info = (
            state.state
            .get("stages", {})
            .get(str(stage), {})
        )

        if stage_info.get("status") in (
            "failed",
            "interrupted",
            "running",
        ):
            if cleanup_fn:
                log.info("Restarting non-resumable stage '%s' from scratch.", stage)
                cleanup_fn()

    # Execute
    log.info("Starting stage '%s'.", stage)
    state.start(stage)

    try:
        result = fn(**kwargs)
        state.complete(stage)
        log.info("Completed stage '%s'.", stage)
        return result

    except Exception as exc:
        state.fail(stage, exc)
        log.exception(
            "Stage '%s' failed: %s",
            stage,
            exc,
        )
        raise