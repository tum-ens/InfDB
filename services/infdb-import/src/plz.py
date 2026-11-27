import os
from pathlib import Path
import sys
import shutil
import time
from typing import Sequence
from urllib.parse import urlparse
from urllib.request import Request, urlopen

from pyinfdb import InfDB
from sqlalchemy import MetaData, Table
from sqlalchemy.schema import CreateSchema

from . import utils
from .import_state import ImportMode, ImportStage, ImportState

# Unique identifier used for loader activation, configuration and progress tracking.
LOADER_NAME = "plz"

# Name of the target layer in the database, independent of the source layer name.
TARGET_LAYER = "germany"


def _get_config(infdb: InfDB) -> dict:
    """Resolve and validate the PLZ loader configuration."""
    source = [infdb.get_toolname(), "sources", LOADER_NAME]
    base_path = Path(infdb.get_config_path(source + ["path", "base"], type="loader"))
    filename = infdb.get_config_value(source + ["filename"])

    # Restrict the configured filename to a single path component.
    # This ensures cleanup can only remove files owned within the base directory.
    if not isinstance(filename, str) or not filename or Path(filename).name != filename or filename in (".", ".."):
        raise ValueError("PLZ filename must be a non-empty filename without directories")

    # Prevent the downloaded dataset from colliding with the import-state file.
    if filename in ("plz_import_state.json", "plz_import_state.tmp"):
        raise ValueError("PLZ filename conflicts with the import state file")

    # PLZ expects exactly one source layer, which will be imported under
    # the standardized target layer name "germany".
    layers = infdb.get_config_value(source + ["layer"])
    if isinstance(layers, str):
        layers = [layers]
    if not isinstance(layers, (list, tuple)) or len(layers) != 1 or not isinstance(layers[0], str) or not layers[0].strip():
        raise ValueError("PLZ requires exactly one source layer mapped to 'germany'")

    prefix = infdb.get_config_value(source + ["prefix"])
    return {
        "base_path": base_path,
        "file_path": base_path / filename,
        "state_file": base_path / "plz_import_state.json",
        "url": infdb.get_config_value(source + ["url"]),
        "schema": infdb.get_config_value(source + ["schema"]),
        "prefix": prefix,
        "layers": list(layers),

        # Apply the configured prefix when naming the destination table.
        "table": f"{prefix}_{TARGET_LAYER}" if prefix else TARGET_LAYER,
    }


def _setup(config: dict) -> None:
    """Create the loader's working directory."""
    config["base_path"].mkdir(parents=True, exist_ok=True)


def _download(infdb: InfDB, config: dict) -> None:
    """Download the configured PLZ dataset to its destination file."""
    destination = config["file_path"]
    infdb.get_worker_logger().info("Downloading PLZ data to %s", destination)

    # Download directly to a file rather than to a directory.
    # The shared downloader manages partial-download/resume behavior.
    utils.download_files(
        [config["url"]], str(destination), infdb, destination_is_file=True,
    )

    # Validate the resulting artifact before allowing the download stage
    # to be marked complete.
    if not destination.is_file() or destination.stat().st_size == 0:
        raise IOError(f"PLZ download is missing or empty: {destination}")


def _cleanup_download(config: dict) -> None:
    """Remove the dataset and its downloader-owned sidecar files."""
    path = config["file_path"]

    # Remove only known files associated with this download.
    # This helper is used for explicit cleanup; resumable downloads should
    # retain their partial file and metadata when appropriate.
    for suffix in ("", ".part", ".download.json", ".download.json.tmp"):
        Path(str(path) + suffix).unlink(missing_ok=True)


def _clean_database_target(infdb: InfDB, config: dict) -> None:
    """Drop the target PLZ table if it exists."""
    # Restrict cleanup to the table owned by this loader.
    # No CASCADE is requested, so dependent objects are not deliberately removed.
    metadata = MetaData(schema=config["schema"])
    with infdb.get_db_engine().begin() as connection:
        Table(config["table"], metadata).drop(connection, checkfirst=True)


def _import(infdb: InfDB, config: dict) -> None:
    """Import the downloaded dataset into the target PostgreSQL table."""
    file_path = config["file_path"]

    # Do not invoke the external importer when the download artifact is absent
    # or empty.
    if not file_path.is_file() or file_path.stat().st_size == 0:
        raise FileNotFoundError(f"PLZ dataset is missing or empty: {file_path}")

    # ogr2ogr manages its own database connection, so its import is not part
    # of the SQLAlchemy transaction used to create the schema.
    # Remove the previous target first to avoid conflicting old data.
    _clean_database_target(infdb, config)

    # Ensure the destination schema exists before invoking ogr2ogr.
    with infdb.get_db_engine().begin() as connection:
        connection.execute(CreateSchema(config["schema"], if_not_exists=True))

    # Map the configured source layer to the standardized destination layer.
    # scope=True and overwrite=True pass the intended import behavior to
    # the shared layer-import utility.
    utils.import_layers(
        str(file_path), config["layers"], config["schema"], infdb,
        prefix=config["prefix"], layer_names=[TARGET_LAYER],
        scope=True, overwrite=True,
    )


def _clean_all(infdb: InfDB, config: dict, state: ImportState) -> None:
    """Remove all database, download and progress state owned by this loader."""
    _clean_database_target(infdb, config)
    _cleanup_download(config)

    # Reset persisted stage progress so the next run starts cleanly.
    state.reset(remove_file=True)


def _is_feature_collection(file_path: str) -> bool:
    """True if the file looks like a complete GeoJSON FeatureCollection (not an ArcGIS status message).

    A heuristic on the start and the end only: the file is ~200 MB, too large to parse just for this
    check. ArcGIS Hub exports end with the closing feature list (`]}`), so a download cut off in the
    middle is rejected; corrupted content inside the file is not detected.
    """
    with open(file_path, "rb") as f:
        head = f.read(512)
        f.seek(max(0, os.path.getsize(file_path) - 64))
        tail = b"".join(f.read().split())  # ignore JSON whitespace, e.g. "]\n}" in pretty-printed files
    return head.lstrip().startswith(b"{") and b'"FeatureCollection"' in head and tail.endswith(b"]}")


def _download_file(url: str, file_path: str, log, attempts: int = 20, wait_seconds: int = 30) -> None:
    """Downloads to a temporary file and keeps it only if it is a GeoJSON FeatureCollection.

    While ArcGIS Hub regenerates an export it answers with a small JSON status
    ("status": "Pending") instead of data; saving that would poison the cache.
    """
    if urlparse(url).scheme not in ("http", "https"):
        raise ValueError("PLZ download requires HTTP or HTTPS")
    tmp_path = f"{file_path}.part"
    for attempt in range(1, attempts + 1):
        request = Request(url, headers={"User-Agent": "Mozilla/5.0"})
        # URL scheme validated above, custom/local protocols rejected.
        with urlopen(request, timeout=60) as response, open(tmp_path, "wb") as out_file:  # nosec B310
            shutil.copyfileobj(response, out_file)
        if _is_feature_collection(tmp_path):
            os.replace(tmp_path, file_path)
            return
        log.warning("No GeoJSON yet from %s (attempt %d/%d), retrying in %ds", url, attempt, attempts, wait_seconds)
        time.sleep(wait_seconds)
    os.remove(tmp_path)
    raise RuntimeError(f"No GeoJSON FeatureCollection from {url} after {attempts} attempts")


def _ensure_consumer_columns(infdb: InfDB, schema: str, table: str) -> None:
    """Keeps the columns downstream tools select (e.g. PyLovo: plz, note, qkm, einwohner, geom).

    ArcGIS layer 4 names the postcode `postal_code` and has no `einwohner`, `qkm` or `note`;
    these columns are created empty so existing queries keep working.
    """
    with infdb.connect() as db:
        db.execute_query(f"""
            DO $$
            BEGIN
                IF EXISTS (SELECT 1 FROM information_schema.columns
                           WHERE table_schema = '{schema}' AND table_name = '{table}' AND column_name = 'postal_code')
                   AND NOT EXISTS (SELECT 1 FROM information_schema.columns
                           WHERE table_schema = '{schema}' AND table_name = '{table}' AND column_name = 'plz') THEN
                    ALTER TABLE {schema}.{table} RENAME COLUMN postal_code TO plz;
                END IF;
            END $$;
            ALTER TABLE {schema}.{table}
                ADD COLUMN IF NOT EXISTS einwohner integer,
                ADD COLUMN IF NOT EXISTS qkm double precision,
                ADD COLUMN IF NOT EXISTS note varchar;
        """)


def load(infdb: InfDB) -> bool:
    """Run SETUP, DOWNLOAD and IMPORT; PLZ needs no MODIFY stage.

    CLEAN removes owned outputs and stops. OVERWRITE cleans and starts afresh.
    RESUME skips completed stages and restarts incomplete work.
    Exceptions propagate to main._run_loader.
    """
    # Respect the shared loader activation setting.
    if not utils.if_active(LOADER_NAME, infdb):
        return True

    log = infdb.get_worker_logger()
    config = _get_config(infdb)

    # Create the state file's parent directory before loading persisted state.
    _setup(config)

    options = utils.get_import_options(infdb, LOADER_NAME)
    state = ImportState(path=config["state_file"], loader=LOADER_NAME)
    log.info("Starting PLZ loader with mode '%s'", options.mode)

    # CLEAN removes the loader's outputs and exits.
    # OVERWRITE performs the same cleanup but continues with a fresh import.
    if options.mode in (ImportMode.CLEAN, ImportMode.OVERWRITE):
        _clean_all(infdb, config, state)

        if options.mode == ImportMode.CLEAN:
            return True

        # Cleanup removes persisted progress; initialize a fresh state object.
        state = ImportState(path=config["state_file"], loader=LOADER_NAME)

    # SETUP: ensure the working directory exists.
    utils.execute_stage(
        stage=ImportStage.SETUP, state=state, options=options, infdb=infdb,
        fn=lambda: _setup(config), resumable=False,
    )

    # DOWNLOAD: download the source dataset.
    # Unlike other stages, this stage is marked resumable so the shared
    # downloader can preserve and continue an incomplete download.
    utils.execute_stage(
        stage=ImportStage.DOWNLOAD, state=state, options=options, infdb=infdb,
        fn=lambda: _download(infdb, config),
        cleanup_fn=lambda: _cleanup_download(config), resumable=True,
    )

    # MODIFY does not exist here because ogr2ogr imports the downloaded
    # dataset directly without an intermediate transformation stage.

    # IMPORT: replace the target table with data from the downloaded dataset.
    # _import() cleans the target before invoking ogr2ogr, including when
    # execute_stage() retries an incomplete import.
    utils.execute_stage(
        stage=ImportStage.IMPORT, state=state, options=options, infdb=infdb,
        fn=lambda: _import(infdb, config), resumable=False,
        # No cleanup callback is needed here: _import() handles target cleanup.
    )

    log.info("PLZ data loaded successfully.")
    return True