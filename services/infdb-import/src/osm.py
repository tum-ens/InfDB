import hashlib
import logging
import os
import re
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from urllib.parse import urljoin, urlparse

from pyinfdb import InfDB
from sqlalchemy import text

from . import utils

try:
    from .shared_files import cached_download as _cached_download
    from .shared_files import shared_file_lock as _shared_file_lock
except ImportError:  # pragma: no cover - minimal unit-test harnesses that only stub .utils
    _cached_download = None
    _shared_file_lock = None

log = logging.getLogger(__name__)


# ====================================================================================
# OpenStreetMap loader
# ====================================================================================
#   1. DOWNLOAD + FULL IMPORT (only if missing)
#      Launches the pgosm-flex container (osm2pgsql under the hood) as a
#      SIBLING container via the host Docker daemon. pgosm-flex downloads the WHOLE
#      subregion (e.g. Bavaria) from Geofabrik and imports it - in external Postgres
#      mode - directly into a STAGING schema (default "osm") of the infdb database.
#
#   2. SCOPE CLIP (every run)
#      Copies ONLY the features inside the configured scope from the staging schema into
#      the 'opendata' schema (opendata.osm_<table>).
# ====================================================================================

_PGOSM_IMAGE = "rustprooflabs/pgosm-flex"
_PGOSM_PLATFORM = "linux/amd64"  # pgosm-flex publishes amd64 images only
_PGOSM_CONTAINER = "infdb_pgosm"
_PGOSM_VOLUME = "pgosm-data"  # caches the downloaded .osm.pbf between runs
_SAFE_DOCKER_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")


def _pgosm_docker_name(env_var: str, default: str) -> str:
    """Return a validated Docker container or volume name from ``env_var`` or ``default``."""
    raw = os.getenv(env_var, "").strip()
    if not raw:
        return default
    if not _SAFE_DOCKER_NAME_RE.match(raw):
        raise ValueError(f"OSM: invalid {env_var} value {raw!r}")
    return raw


def _pgosm_container() -> str:
    return _pgosm_docker_name("OSM_PGOSM_CONTAINER", _PGOSM_CONTAINER)


def _pgosm_volume() -> str:
    return _pgosm_docker_name("OSM_PGOSM_VOLUME", _PGOSM_VOLUME)


# ------------------------------------------------------------------------------------
# Staging import (pgosm-flex) helpers
# ------------------------------------------------------------------------------------


def _staging_is_populated(conn, schema: str) -> bool:
    """True once pgosm-flex has finished: it writes a metadata table <schema>.pgosm_flex."""
    return bool(
        conn.execute(
            text(
                """
                SELECT 1 FROM information_schema.tables
                WHERE table_schema = :s AND table_name = 'pgosm_flex'
                """
            ),
            {"s": schema},
        ).scalar()
    )


def _wait_for_internal_pg(name: str, log, tries: int = 45, delay: int = 2) -> None:
    """Wait until the pgosm container's internal Postgres is up (needed before exec)."""
    for _ in range(tries):
        rc = subprocess.run(
            ["docker", "exec", name, "pg_isready", "-q"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        ).returncode
        if rc == 0:
            return
        time.sleep(delay)
    log.warning("OSM: pgosm internal Postgres not ready after %ds; proceeding anyway.", tries * delay)


_PROXY_ENV_VARS = ("HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "http_proxy", "https_proxy", "no_proxy")
_GEOFABRIK_BASE_URL = "https://download.geofabrik.de"
_SAFE_REGION_RE = re.compile(r"^[A-Za-z0-9_/-]+$")
_MD5_RE = re.compile(r"^\s*([0-9a-fA-F]{32})\b")
_HASH_CHUNK_BYTES = 1024 * 1024
_IPV4_FALLBACK_LOCK = threading.Lock()


def _canonical_geofabrik_parts(region: str | None, subregion: str | None) -> tuple[str, str, str]:
    """Validate and canonicalize Geofabrik ``(region, subregion, rel_path)``."""
    clean_region = (region or "").strip().strip("/")
    clean_subregion = (subregion or "").strip().strip("/")
    if not clean_region or ".." in clean_region or "//" in clean_region or not _SAFE_REGION_RE.match(clean_region):
        raise ValueError(f"OSM: invalid Geofabrik region {region!r}")
    if clean_subregion and (
        ".." in clean_subregion or "//" in clean_subregion or not _SAFE_REGION_RE.match(clean_subregion)
    ):
        raise ValueError(f"OSM: invalid Geofabrik subregion {subregion!r}")
    rel_path = f"{clean_region}/{clean_subregion}" if clean_subregion else clean_region
    return clean_region, clean_subregion, rel_path


def _geofabrik_base_urls() -> list[str]:
    """Return ordered Geofabrik-compatible base URLs from ``OSM_GEOFABRIK_BASE_URL`` or the default."""
    raw = os.getenv("OSM_GEOFABRIK_BASE_URL", "").strip()
    if not raw:
        return [_GEOFABRIK_BASE_URL]
    urls: list[str] = []
    for item in raw.split(","):
        cleaned = item.strip().rstrip("/")
        if not cleaned:
            continue
        parsed = urlparse(cleaned)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ValueError(f"OSM: invalid OSM_GEOFABRIK_BASE_URL entry {item!r} (must be http(s)://...)")
        if cleaned not in urls:
            urls.append(cleaned)
    return urls or [_GEOFABRIK_BASE_URL]


def _geofabrik_urls(
    region: str | None,
    subregion: str | None,
    *,
    base_url: str = _GEOFABRIK_BASE_URL,
) -> tuple[str, str, str, str]:
    """Return ``(rel_path, pbf_filename, pbf_url, md5_url)`` for a Geofabrik region/subregion pair."""
    _, _, rel_path = _canonical_geofabrik_parts(region, subregion)
    leaf = rel_path.rsplit("/", 1)[-1]
    pbf_name = f"{leaf}-latest.osm.pbf"
    base = base_url.rstrip("/")
    if "{filename}" in base:
        pbf_url = base.replace("{filename}", pbf_name)
    else:
        pbf_url = f"{base}/{rel_path}-latest.osm.pbf"
    md5_url = f"{pbf_url}.md5"
    return rel_path, pbf_name, pbf_url, md5_url


def _parse_md5_text(md5_text: str) -> str:
    """Extract the 32-character lowercase hex MD5 digest from a Geofabrik .md5 file."""
    match = _MD5_RE.match(md5_text)
    if not match:
        raise ValueError(f"OSM: could not parse MD5 checksum from {md5_text!r}")
    return match.group(1).lower()


def _file_md5(path: Path) -> str:
    """Compute the lowercase hex MD5 digest of a file using streaming reads."""
    digest = hashlib.md5(usedforsecurity=False)
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(_HASH_CHUNK_BYTES)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest().lower()


_REDIRECT_STATUS_CODES = {301, 302, 303, 307, 308}


def _redact_url_for_log(url: str) -> str:
    """Strip credentials, query strings, and fragments before logging a URL."""
    parsed = urlparse(url)
    if not parsed.scheme or not parsed.netloc:
        return "<invalid-url>"
    host = parsed.hostname or ""
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    port = f":{parsed.port}" if parsed.port else ""
    return f"{parsed.scheme}://{host}{port}{parsed.path}"


_QUERY_PARAM_RE = re.compile(r"\?[^'\"\s\)\]]+")


def _redact_error_text(err: BaseException) -> str:
    """Strip URL query strings (e.g., presigned tokens) from exception messages before logging."""
    return _QUERY_PARAM_RE.sub("?<redacted>", str(err))


def _download_headers_for_url(url: str) -> dict[str, str]:
    """Return host-scoped auth headers for ``url`` using urllib3's parser (matching requests)."""
    token = os.getenv("OSM_GEOFABRIK_JOB_TOKEN", "").strip()
    auth_host = os.getenv("OSM_GEOFABRIK_AUTH_HOST", "").strip().lower()
    if not token or not auth_host or "\\" in url:
        return {}
    from urllib3.util import parse_url

    try:
        parsed = parse_url(url)
    except Exception:
        return {}
    if (parsed.scheme or "").lower() == "https" and not parsed.auth and (parsed.host or "").lower() == auth_host:
        return {"JOB-TOKEN": token}
    return {}


def _stream_download(url: str, dest: Path, timeout: int, *, max_redirects: int = 5) -> None:
    """Stream an HTTP(S) resource to ``dest`` via requests, re-scoping auth headers on every hop."""
    import requests

    current_url = url
    for _ in range(max_redirects + 1):
        headers = _download_headers_for_url(current_url)
        with requests.get(
            current_url,
            stream=True,
            timeout=timeout,
            headers=headers or None,
            allow_redirects=False,
        ) as resp:
            if resp.status_code in _REDIRECT_STATUS_CODES and resp.headers.get("Location"):
                current_url = urljoin(current_url, resp.headers["Location"])
                continue
            resp.raise_for_status()
            with dest.open("wb") as out:
                for chunk in resp.iter_content(chunk_size=_HASH_CHUNK_BYTES):
                    if chunk:
                        out.write(chunk)
            return
    raise RuntimeError(f"OSM: too many redirects while downloading {_redact_url_for_log(url)}")


def _download_to_path(url: str, dest: Path, log, timeout: int = 60) -> None:
    """Download ``url`` to ``dest``, retrying with forced IPv4 if dual-stack fails."""
    import requests

    safe_url = _redact_url_for_log(url)
    try:
        _stream_download(url, dest, timeout=timeout)
        return
    except requests.exceptions.ConnectionError as first_err:
        log.warning(
            "OSM: download of %s failed (%s); retrying with IPv4 only...",
            safe_url,
            _redact_error_text(first_err),
        )

    import urllib3.util.connection as urllib3_cn

    with _IPV4_FALLBACK_LOCK:
        orig_gai = urllib3_cn.allowed_gai_family
        urllib3_cn.allowed_gai_family = lambda: socket.AF_INET
        try:
            _stream_download(url, dest, timeout=timeout)
        except Exception as retry_err:
            host = urlparse(url).hostname or ""
            try:
                addrs = [(af.name, sa[0]) for af, _, _, _, sa in socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)]
            except OSError as dns_err:
                addrs = [("DNS_ERROR", str(dns_err))]
            log.error(
                "OSM: IPv4 retry failed for %s (resolved=%s): %s",
                safe_url,
                addrs,
                _redact_error_text(retry_err),
            )
            raise
        finally:
            urllib3_cn.allowed_gai_family = orig_gai


def _fetch_remote_md5(md5_url: str, work_dir: Path, md5_filename: str, log) -> str:
    """Download and parse a Geofabrik ``.md5`` file in a disposable temporary directory."""
    with tempfile.TemporaryDirectory(prefix=".osm-md5-", dir=work_dir) as tmpdir:
        tmp_md5 = Path(tmpdir) / md5_filename
        _download_to_path(md5_url, tmp_md5, log, timeout=60)
        return _parse_md5_text(tmp_md5.read_text(encoding="utf-8"))


def _resolve_osm_cache_root(infdb: InfDB) -> Path:
    """Resolve the persistent opendata/osm directory via ``get_config_path``."""
    resolved = None
    get_path = getattr(infdb, "get_config_path", None)
    if callable(get_path):
        try:
            resolved = get_path([infdb.get_toolname(), "path", "opendata"], type="loader")
        except (KeyError, TypeError, ValueError):
            resolved = None
    if not resolved:
        resolved = "/workspaces/data/opendata"
    return Path(resolved) / "osm"


def _prefetch_geofabrik_pbf(infdb: InfDB, cfg: dict, log) -> tuple[Path, str, str] | None:
    """Download and verify the Geofabrik PBF inside infdb-import's shared cache volume.

    Returns ``(cached_pbf_path, container_filename, expected_md5)`` or ``None`` if disabled.
    Verified downloads are stored as immutable ``<md5>-<pbf_name>`` files and published by
    atomically replacing ``<pbf_name>.md5`` so an interrupted refresh never corrupts offline reuse.
    """
    if os.getenv("INFDB_PGOSM_PREFETCH", "1").strip().lower() in {"0", "false", "no"}:
        return None

    if _shared_file_lock is None:
        from .shared_files import shared_file_lock
    else:
        shared_file_lock = _shared_file_lock

    base_urls = _geofabrik_base_urls()
    rel_path, pbf_name, _, _ = _geofabrik_urls(cfg.get("region"), cfg.get("subregion"), base_url=base_urls[0])
    cache_dir = _resolve_osm_cache_root(infdb) / rel_path
    cache_dir.mkdir(parents=True, exist_ok=True)
    lock_target = cache_dir / pbf_name
    md5_path = cache_dir / f"{pbf_name}.md5"

    def _gen_path(digest: str) -> Path:
        return cache_dir / f"{digest}-{pbf_name}"

    with shared_file_lock(lock_target):
        expected_md5: str | None = None
        selected_pbf_url = ""
        selected_md5_url = ""
        last_err: Exception | None = None
        for base_url in base_urls:
            _, _, cand_pbf_url, cand_md5_url = _geofabrik_urls(
                cfg.get("region"), cfg.get("subregion"), base_url=base_url
            )
            try:
                expected_md5 = _fetch_remote_md5(cand_md5_url, cache_dir, md5_path.name, log)
                selected_pbf_url = cand_pbf_url
                selected_md5_url = cand_md5_url
                break
            except Exception as err:
                last_err = err
                if len(base_urls) > 1:
                    log.warning("OSM: mirror %s failed for %s (%s); trying next base URL...", base_url, pbf_name, err)

        if expected_md5 is None:
            if md5_path.is_file():
                try:
                    cached_md5 = _parse_md5_text(md5_path.read_text(encoding="utf-8"))
                    cached_pbf = _gen_path(cached_md5)
                    if cached_pbf.is_file() and _file_md5(cached_pbf) == cached_md5:
                        log.warning(
                            "OSM: could not refresh checksum (%s); reusing MD5-verified cached %s.",
                            last_err,
                            cached_pbf,
                        )
                        return cached_pbf, pbf_name, cached_md5
                except (OSError, ValueError):
                    pass
            raise RuntimeError(f"OSM: failed to fetch Geofabrik checksum from {base_urls}: {last_err}") from last_err

        pbf_url = selected_pbf_url
        md5_url = selected_md5_url

        target_gen = _gen_path(expected_md5)
        if target_gen.is_file() and target_gen.stat().st_size > 0 and _file_md5(target_gen) == expected_md5:
            log.info("OSM: reusing MD5-verified cached Geofabrik extract %s.", target_gen)
            with tempfile.TemporaryDirectory(prefix=".osm-md5-write-", dir=cache_dir) as tmpdir:
                tmp_md5 = Path(tmpdir) / md5_path.name
                tmp_md5.write_text(f"{expected_md5}  {pbf_name}\n", encoding="utf-8")
                os.replace(tmp_md5, md5_path)
            return target_gen, pbf_name, expected_md5

        log.info("OSM: downloading Geofabrik extract %s into %s...", pbf_name, cache_dir)
        with tempfile.TemporaryDirectory(prefix=".download-", dir=cache_dir) as tmpdir:
            tmp_pbf = Path(tmpdir) / pbf_name
            _download_to_path(pbf_url, tmp_pbf, log, timeout=120)
            actual_md5 = _file_md5(tmp_pbf) if tmp_pbf.is_file() and tmp_pbf.stat().st_size > 0 else ""
            if actual_md5 != expected_md5:
                # Geofabrik may have published its daily refresh between the .md5 and .pbf requests.
                try:
                    refreshed_md5 = _fetch_remote_md5(md5_url, cache_dir, md5_path.name, log)
                except Exception:
                    refreshed_md5 = ""
                if refreshed_md5 and actual_md5 == refreshed_md5:
                    expected_md5 = refreshed_md5
                else:
                    raise RuntimeError(
                        f"OSM: downloaded {pbf_name} MD5 mismatch (expected {expected_md5}, got {actual_md5!r})."
                    )
            target_gen = _gen_path(expected_md5)
            tmp_md5 = Path(tmpdir) / md5_path.name
            tmp_md5.write_text(f"{expected_md5}  {pbf_name}\n", encoding="utf-8")
            # Publish the immutable generation first, then atomically flip the .md5 pointer.
            os.replace(tmp_pbf, target_gen)
            os.replace(tmp_md5, md5_path)
            for old_file in cache_dir.glob(f"*-{pbf_name}"):
                if old_file != target_gen:
                    try:
                        old_file.unlink()
                    except OSError:
                        pass

    return target_gen, pbf_name, expected_md5


def _stage_pbf_in_container(
    infdb: InfDB,
    container: str,
    pbf_path: Path,
    container_filename: str,
    expected_md5: str,
    log,
) -> str:
    """Copy the prefetched PBF into pgosm-flex's ``/app/output`` if not already matching; return container path."""
    target_pbf = f"/app/output/{container_filename}"
    try:
        md5_res = subprocess.run(
            ["docker", "exec", container, "md5sum", target_pbf],
            capture_output=True,
            text=True,
            timeout=120,
        )
        if md5_res.returncode == 0:
            container_md5 = md5_res.stdout.strip().split()[0].lower()
            if container_md5 == expected_md5:
                log.info("OSM: %s already staged in %s with matching MD5; skipping copy.", target_pbf, container)
                return target_pbf
    except (OSError, subprocess.SubprocessError, IndexError):
        pass

    log.info("OSM: staging cached %s into %s:%s...", container_filename, container, target_pbf)
    if utils.do_cmd(infdb, ["docker", "cp", str(pbf_path), f"{container}:{target_pbf}"]) != 0:
        raise RuntimeError(f"OSM: failed to copy {pbf_path} into {container}:{target_pbf}")
    return target_pbf


def _docker_server_arch() -> str:
    """Architecture of the Docker daemon (e.g. 'amd64', 'arm64'); '' if unknown."""
    try:
        return subprocess.run(
            ["docker", "version", "--format", "{{.Server.Arch}}"],
            capture_output=True,
            text=True,
            timeout=30,
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def _current_container_network() -> str:
    """Return the non-default Docker network attached to the current container, or '' if unavailable."""
    explicit = os.getenv("INFDB_PGOSM_NETWORK", "").strip()
    if explicit:
        return explicit
    hostname = socket.gethostname().strip()
    if not hostname:
        return ""
    try:
        result = subprocess.run(
            [
                "docker",
                "inspect",
                "--format",
                "{{range $k, $v := .NetworkSettings.Networks}}{{$k}} {{end}}",
                hostname,
            ],
            capture_output=True,
            text=True,
            timeout=15,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    if result.returncode != 0:
        return ""
    for net in result.stdout.split():
        if net not in {"bridge", "none", "host"}:
            return net
    return ""


def _proxy_env_args() -> list[str]:
    """Build ``-e KEY`` flags so Docker inherits proxy env vars without exposing values in argv/logs."""
    args: list[str] = []
    for key in _PROXY_ENV_VARS:
        if os.getenv(key):
            args.extend(["-e", key])
    return args


def _run_pgosm_import(infdb: InfDB, cfg: dict) -> None:
    """Run the two-step pgosm-flex workflow against the infdb database (external mode)."""
    log = infdb.get_worker_logger()
    p = infdb.get_db_parameters_dict()

    staging_schema = cfg["staging_schema"]
    clean_region, clean_subregion, _ = _canonical_geofabrik_parts(cfg.get("region"), cfg.get("subregion"))

    # Prefetch & MD5-verify the Geofabrik PBF in infdb-import (with IPv4 fallback and shared
    # cache) before starting the sibling container so pgosm-flex never depends on container-side
    # dual-stack downloads. On failure, fall back to pgosm-flex's own archive/download path.
    try:
        prefetched = _prefetch_geofabrik_pbf(infdb, {"region": clean_region, "subregion": clean_subregion}, log)
    except Exception as err:
        log.warning("OSM: Geofabrik prefetch failed (%s); falling back to pgosm-flex download/archive.", err)
        prefetched = None

    pgosm_container = _pgosm_container()
    pgosm_volume = _pgosm_volume()

    # Remove any stale container left over from a previous failed run.
    utils.do_cmd(infdb, ["docker", "rm", "-f", pgosm_container])

    # The daemon's architecture matters, not the one of this import container.
    server_arch = _docker_server_arch()
    emulated = server_arch not in ("", "amd64")
    if emulated:
        log.info(
            "OSM: Docker host is %s; running amd64-only pgosm-flex image under emulation (%s). Expect a slower import.",
            server_arch,
            _PGOSM_PLATFORM,
        )

    # Attach pgosm-flex to the same Compose network as infdb-import (when running in Docker)
    # and forward proxy settings so Geofabrik downloads use the same outbound route.
    container_network = _current_container_network()
    network_args = ["--network", container_network] if container_network else []
    proxy_args = _proxy_env_args()
    if container_network:
        log.info("OSM: attaching pgosm-flex container to Docker network '%s'.", container_network)

    # Step 1: start pgosm-flex (boots its internal Postgres, stays alive for exec).
    # POSTGRES_HOST != localhost => pgosm-flex will NOT drop/create the DB; it writes
    # into the already-running infdb database.
    run_cmd = [
        "docker",
        "run",
        "-d",
        "--name",
        pgosm_container,
        "--platform",
        _PGOSM_PLATFORM,
        *network_args,
        # Let the container reach a host-published database via
        # 'host.docker.internal'; ignored when POSTGRES_HOST is a real IP.
        "--add-host",
        "host.docker.internal:host-gateway",
        *proxy_args,
        "-e",
        f"POSTGRES_HOST={p['host']}",
        "-e",
        f"POSTGRES_PORT={p['exposed_port']}",
        "-e",
        f"POSTGRES_DB={p['db']}",
        "-e",
        f"POSTGRES_USER={p['user']}",
        "-e",
        f"POSTGRES_PASSWORD={p['password']}",
        "-v",
        f"{pgosm_volume}:/app/output",
        _PGOSM_IMAGE,
    ]
    if utils.do_cmd(infdb, run_cmd) != 0:
        hint = (
            f" The Docker host is {server_arch}: enable amd64 emulation (Docker Desktop: "
            "'Use Rosetta for x86_64/amd64 emulation'; Linux: "
            "'docker run --privileged --rm tonistiigi/binfmt --install amd64')."
            if emulated
            else ""
        )
        raise RuntimeError(f"OSM: failed to start pgosm-flex container.{hint}")

    try:
        _wait_for_internal_pg(pgosm_container, log)
        staged_input_file: str | None = None
        if prefetched is not None:
            pbf_path, container_filename, expected_md5 = prefetched
            staged_input_file = _stage_pbf_in_container(
                infdb, pgosm_container, pbf_path, container_filename, expected_md5, log
            )

        # Step 2: run the import (imports the whole subregion into staging).
        exec_cmd = [
            "docker",
            "exec",
            pgosm_container,
            "python3",
            "docker/pgosm_flex.py",
            f"--ram={cfg['ram']}",
            f"--region={clean_region}",
        ]
        if clean_subregion:
            exec_cmd.append(f"--subregion={clean_subregion}")
        if staged_input_file:
            exec_cmd.append(f"--input-file={staged_input_file}")
        exec_cmd.extend(
            [
                f"--layerset={cfg['layerset']}",
                f"--schema-name={staging_schema}",
                f"--srid={cfg['srid']}",
            ]
        )
        log.info(
            "OSM: staging schema '%s' missing -> importing whole %s via pgosm-flex (this can take a while)...",
            staging_schema,
            f"{clean_region}/{clean_subregion}" if clean_subregion else clean_region,
        )
        if utils.do_cmd(infdb, exec_cmd) != 0:
            raise RuntimeError("OSM: pgosm_flex.py import failed")
    finally:
        # Always remove the helper container; the .osm.pbf stays cached in the volume.
        utils.do_cmd(infdb, ["docker", "rm", "-f", pgosm_container])


# ------------------------------------------------------------------------------------
# Scope clip helpers
# ------------------------------------------------------------------------------------


def _list_base_tables(conn, schema: str) -> list[str]:
    """Return all base table names in the given schema (materialized views excluded)."""
    return list(
        conn.execute(
            text(
                """
                SELECT table_name
                FROM information_schema.tables
                WHERE table_schema = :schema AND table_type = 'BASE TABLE'
                ORDER BY table_name
                """
            ),
            {"schema": schema},
        )
        .scalars()
        .all()
    )


def _spatial_columns(conn, schema: str) -> dict[str, tuple[str, int]]:
    """Map every spatial table to its (geometry_column, srid) via geometry_columns."""
    rows = conn.execute(
        text(
            """
            SELECT f_table_name, f_geometry_column, srid
            FROM geometry_columns
            WHERE f_table_schema = :schema
            """
        ),
        {"schema": schema},
    ).all()
    return {r[0]: (r[1], int(r[2])) for r in rows}


# ------------------------------------------------------------------------------------
# Entry point
# ------------------------------------------------------------------------------------


def load(infdb: InfDB) -> bool:
    """Ensure OSM data is present (download whole subregion if missing), then clip to scope."""
    log = infdb.get_worker_logger()

    try:
        if not utils.if_active("osm", infdb):
            return True

        source_cfg = [infdb.get_toolname(), "sources", "osm"]
        cfg = {
            "staging_schema": infdb.get_config_value(source_cfg + ["staging_schema"]) or "osm",
            "schema": infdb.get_config_value(source_cfg + ["schema"]) or "opendata",
            "prefix": infdb.get_config_value(source_cfg + ["prefix"]) or "osm",
            "srid": int(infdb.get_config_value(source_cfg + ["srid"]) or 25832),
            "region": infdb.get_config_value(source_cfg + ["region"]) or "europe/germany",
            "subregion": infdb.get_config_value(source_cfg + ["subregion"]) or "bayern",
            "layerset": infdb.get_config_value(source_cfg + ["layerset"]) or "everything",
            "ram": infdb.get_config_value(source_cfg + ["ram"]) or 8,
        }
        staging_schema = cfg["staging_schema"]
        target_schema = cfg["schema"]
        prefix = cfg["prefix"]
        srid = cfg["srid"]

        engine = infdb.get_db_engine()

        # ---------- 1. Download + import the whole subregion if not present yet ----------
        with engine.connect() as conn:
            already_present = _staging_is_populated(conn, staging_schema)

        if not already_present:
            _run_pgosm_import(infdb, cfg)
            with engine.connect() as conn:
                if not _staging_is_populated(conn, staging_schema):
                    raise RuntimeError(
                        f"OSM: staging schema '{staging_schema}' is still not populated after the pgosm-flex "
                        f"import of {cfg['region']}/{cfg['subregion']} (no {staging_schema}.pgosm_flex table)."
                    )
        else:
            log.info("OSM: staging schema '%s' already present; skipping download.", staging_schema)

        # ---------- 2. Resolve scope geometry (uses global config 'scope:' list) ----------
        clip_wkt, _, _ = utils.get_clip_geometry(target_crs=srid, infdb=infdb)
        if not clip_wkt:
            log.warning("OSM: no scope geometry resolved; skipping OSM scope clip.")
            return True

        # ---------- 3. Materialize scope geometry once (indexed) for fast joins ----------
        scope_table = f"_{prefix}_scope"
        with engine.connect() as conn:
            conn.execute(text(f"CREATE SCHEMA IF NOT EXISTS {target_schema};"))
            conn.execute(text(f"DROP TABLE IF EXISTS {target_schema}.{scope_table};"))
            conn.execute(text(f"CREATE TABLE {target_schema}.{scope_table} (geom geometry(Geometry, {srid}));"))
            conn.execute(
                text(f"INSERT INTO {target_schema}.{scope_table} (geom) VALUES (ST_GeomFromText(:wkt, {srid}));"),
                {"wkt": clip_wkt},
            )
            conn.execute(text(f"CREATE INDEX ON {target_schema}.{scope_table} USING GIST (geom);"))
            conn.commit()

            tables = _list_base_tables(conn, staging_schema)
            spatial = _spatial_columns(conn, staging_schema)

        log.info(
            "OSM: %d staging tables in '%s' (%d spatial) -> clipping into '%s'.",
            len(tables),
            staging_schema,
            len(spatial),
            target_schema,
        )

        # ---------- 4. Copy each table into the target schema ----------
        clipped, copied = 0, 0
        for tbl in tables:
            dest = f"{prefix}_{tbl}"
            with engine.connect() as conn:
                conn.execute(text(f'DROP TABLE IF EXISTS {target_schema}."{dest}";'))

                if tbl in spatial:
                    geom_col, tsrid = spatial[tbl]
                    # Keep only features intersecting the scope. Everything was
                    # imported with --srid, but some pgosm tables (e.g.
                    # place_polygon_nested) declare SRID 0 in geometry_columns.
                    # - unknown (0) or already == srid: label the staged geom as
                    #   `srid` and compare against the scope directly.
                    # - a different, valid SRID: transform the scope to it.
                    if tsrid and tsrid > 0 and tsrid != srid:
                        t_geom = f't."{geom_col}"'
                        s_geom = f"ST_Transform(s.geom, {tsrid})"
                    else:
                        t_geom = f'ST_SetSRID(t."{geom_col}", {srid})'
                        s_geom = "s.geom"
                    conn.execute(
                        text(
                            f'CREATE TABLE {target_schema}."{dest}" AS '
                            f'SELECT t.* FROM {staging_schema}."{tbl}" t '
                            f"JOIN {target_schema}.{scope_table} s "
                            f"ON ST_Intersects({t_geom}, {s_geom});"
                        )
                    )
                    conn.execute(text(f'CREATE INDEX ON {target_schema}."{dest}" USING GIST ("{geom_col}");'))
                    clipped += 1
                else:
                    # Non-spatial metadata / lookup tables: copy in full.
                    conn.execute(
                        text(f'CREATE TABLE {target_schema}."{dest}" AS SELECT * FROM {staging_schema}."{tbl}";')
                    )
                    copied += 1
                conn.commit()

        # ---------- 5. Clean up helper objects ----------
        with engine.connect() as conn:
            conn.execute(text(f"DROP TABLE IF EXISTS {target_schema}.{scope_table};"))
            # pgosm-flex auto-creates the 'pgosm' schema (routing reference table);
            # routing is currently not used, so drop it.
            conn.execute(text("DROP SCHEMA IF EXISTS pgosm CASCADE;"))
            conn.commit()

        log.info(
            "OSM: done. %d spatial tables clipped, %d non-spatial copied into '%s'.",
            clipped,
            copied,
            target_schema,
        )
        return True

    except Exception as err:
        log.exception("An error occurred while processing OSM data: %s", str(err))
        sys.exit(1)
