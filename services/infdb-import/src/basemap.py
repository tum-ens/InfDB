"""Basemap: resumable downloads and restartable multi-file database import."""

import json
import shutil
from pathlib import Path

from pyinfdb import InfDB
from sqlalchemy import Column, Index, MetaData, Table
from sqlalchemy.schema import CreateSchema

from . import utils
from .import_state import ImportMode, ImportStage, ImportState

# Loader identifier used for configuration and import-state management.
LOADER_NAME = "basemap"


def _get_config(infdb: InfDB) -> dict:
    """Read the Basemap configuration and derive its working paths."""
    source = [infdb.get_toolname(), "sources", LOADER_NAME]
    base = Path(infdb.get_config_path(source + ["path", "base"], type="loader"))

    def string_list(key):
        # Accept either a single string or a list of strings.
        values = infdb.get_config_value(source + [key]) or []
        if isinstance(values, str):
            values = [values]

        # Require at least one non-empty string and reject duplicate values.
        if not isinstance(values, (list, tuple)) or not values or any(
            not isinstance(value, str) or not value.strip() for value in values
        ):
            raise ValueError(f"Basemap {key} must contain non-empty strings")
        if len(set(values)) != len(values):
            raise ValueError(f"Basemap {key} contains duplicates")
        return list(values)

    return {
        "base_path": base,
        "download_path": base / "basemap_downloads",
        "state_file": base / "basemap_import_state.json",
        "manifest_file": base / "basemap_downloads" / "manifest.json",
        "site_url": infdb.get_config_value(source + ["url"]),
        "ending": infdb.get_config_value(source + ["ending"]),
        "filters": string_list("filter"),
        "layers": string_list("layer"),
        "schema": infdb.get_config_value(source + ["schema"]),
        "prefix": infdb.get_config_value(source + ["prefix"]),
    }


def _setup(config: dict) -> None:
    """Create the directory used to store downloads and the manifest."""
    config["download_path"].mkdir(parents=True, exist_ok=True)


def _selection(config: dict) -> dict:
    # A resumed import must use the same source selection and database targets.
    # Otherwise, old downloads or completed stages could be applied incorrectly.
    return {key: config[key] for key in (
        "site_url", "ending", "filters", "layers", "schema", "prefix",
    )}


def _read_manifest(config: dict) -> list[dict]:
    """Load and validate the manifest that pins the selected download URLs."""
    with config["manifest_file"].open(encoding="utf-8") as stream:
        manifest = json.load(stream)

    # Prevent resuming with configuration that differs from the original run.
    if manifest.get("selection") != _selection(config):
        raise ValueError("Basemap configuration changed; use OVERWRITE to start a new import")

    files = manifest.get("files")

    # There must be exactly one manifest entry for each configured filter.
    if not isinstance(files, list) or len(files) != len(config["filters"]):
        raise ValueError("Invalid Basemap download manifest")

    names, urls = set(), set()
    for expected_filter, item in zip(config["filters"], files, strict=True):
        name = item.get("filename")
        url = item.get("url")

        # Validate the filter mapping, filename, and URL. Restrict filenames to
        # individual path components to prevent writing outside the download directory.
        # Reserve manifest filenames and reject duplicate destinations or URLs.
        if (
            item.get("filter") != expected_filter
            or not isinstance(name, str) or not name
            or Path(name).name != name or name in (".", "..", "manifest.json", "manifest.json.tmp")
            or not isinstance(url, str) or not url
            or name in names or url in urls
        ):
            raise ValueError("Invalid or duplicate Basemap manifest entry")

        names.add(name)
        urls.add(url)

    return files


def _prepare_manifest(infdb: InfDB, config: dict) -> list[dict]:
    """Reuse an existing manifest or create one for the selected source files."""
    if config["manifest_file"].exists():
        # Keep URLs stable across restarts instead of resolving potentially
        # different links from the source website on every attempt.
        return _read_manifest(config)

    files = []
    names, selected_urls = set(), set()

    for flt in config["filters"]:
        # Each filter must identify exactly one source file.
        urls = utils.get_links(config["site_url"], config["ending"], flt, infdb)
        if len(urls) != 1:
            raise ValueError(f"Basemap filter {flt!r} selected {len(urls)} links; expected exactly one")

        url = urls[0]
        _, name, extension = utils.get_file_from_url(url)

        # Remove the trailing source-specific suffix to derive the local filename.
        filename = name.rsplit("-", 1)[0] + extension

        # Reject unsafe names and collisions before creating the manifest.
        if not filename or Path(filename).name != filename or filename in (".", "..", "manifest.json", "manifest.json.tmp"):
            raise ValueError("Invalid Basemap destination filename")
        if filename in names or url in selected_urls:
            raise ValueError(f"Basemap filters select duplicate URLs or colliding filename: {filename}")

        files.append({"filter": flt, "url": url, "filename": filename})
        names.add(filename)
        selected_urls.add(url)

    # Write to a temporary file first so an interrupted write does not leave
    # a partially written manifest at the final path.
    temporary = config["manifest_file"].with_suffix(".json.tmp")
    temporary.write_text(json.dumps({"selection": _selection(config), "files": files}, indent=2), encoding="utf-8")
    temporary.replace(config["manifest_file"])

    return files


def _download(infdb: InfDB, config: dict) -> None:
    """Download all manifest files, allowing the utility to resume transfers."""
    _setup(config)

    for item in _prepare_manifest(infdb, config):
        destination = config["download_path"] / item["filename"]

        # Download to a specific file path so partial transfers can be resumed.
        utils.download_files(
            [item["url"]], str(destination), infdb, destination_is_file=True,
        )

        # Do not mark the download stage successful if a file is missing or empty.
        if not destination.is_file() or destination.stat().st_size == 0:
            raise IOError(f"Basemap download is missing or empty: {destination}")


def _cleanup_download(config: dict) -> None:
    """Remove downloaded files, the manifest, and download-related sidecars."""
    # This directory belongs exclusively to this loader, so it can be removed
    # as a whole without affecting other loaders' files.
    if config["download_path"].exists():
        shutil.rmtree(config["download_path"])


def _table_name(config: dict, layer: str) -> str:
    """Return the destination table name, including an optional prefix."""
    return f"{config['prefix']}_{layer}" if config["prefix"] else layer


def _clean_database_target(infdb: InfDB, config: dict) -> None:
    """Drop all configured destination tables before rebuilding the import."""
    metadata = MetaData(schema=config["schema"])

    with infdb.get_db_engine().begin() as connection:
        # checkfirst makes cleanup safe when some or all tables do not exist.
        for layer in config["layers"]:
            Table(_table_name(config, layer), metadata).drop(connection, checkfirst=True)


def _create_index(infdb: InfDB, config: dict) -> None:
    """Create the ID index for the verkehrslinie table when it is configured."""
    if "verkehrslinie" not in config["layers"]:
        return

    table_name = _table_name(config, "verkehrslinie")
    table = Table(table_name, MetaData(schema=config["schema"]), Column("id"))

    # Create the index only after all source files have been imported.
    with infdb.get_db_engine().begin() as connection:
        Index(f"{table_name}_id_idx", table.c.id).create(connection, checkfirst=True)


def _import(infdb: InfDB, config: dict) -> None:
    """Rebuild the configured database tables from every manifest file."""
    files = _read_manifest(config)
    paths = [config["download_path"] / item["filename"] for item in files]

    # Validate every input before dropping existing tables. This avoids losing
    # the current database output because a required download is already missing.
    for path in paths:
        if not path.is_file() or path.stat().st_size == 0:
            raise FileNotFoundError(f"Basemap input missing or empty: {path}")

    # Start from a clean target so a restart cannot append duplicate data.
    _clean_database_target(infdb, config)

    # Ensure the destination schema exists before importing any layers.
    with infdb.get_db_engine().begin() as connection:
        connection.execute(CreateSchema(config["schema"], if_not_exists=True))

    # Source layers use the "_bdlm" suffix; import them into the configured
    # destination layer names, applying the optional prefix and schema.
    source_layers = [f"{layer}_bdlm" for layer in config["layers"]]

    # Import every selected file. Since ogr2ogr uses separate connections,
    # the overall multi-file import is not one atomic database transaction.
    for path in paths:
        utils.import_layers(
            str(path), source_layers, config["schema"], infdb,
            prefix=config["prefix"], layer_names=config["layers"],
            overwrite=False, scope=True,
        )

    # Build the index only after all files have been imported successfully.
    _create_index(infdb, config)

    # If any import operation fails, the next IMPORT attempt must clean the
    # owned tables and reprocess every manifest file from the beginning.


def _clean_all(infdb: InfDB, config: dict, state: ImportState) -> None:
    """Remove the loader's database output, downloads, and saved import state."""
    _clean_database_target(infdb, config)
    _cleanup_download(config)
    state.reset(remove_file=True)


def load(infdb: InfDB) -> bool:
    """Run the Basemap loader according to the configured import mode.

    RESUME (default) continues incomplete stages using the saved state.
    OVERWRITE removes existing output and starts a new import.
    CLEAN removes the loader's output and stops without importing.
    SETUP prepares the download directory.
    DOWNLOAD pins source URLs in a manifest and supports resumable transfers.
    IMPORT rebuilds all configured tables from the downloaded files.
    """
    # Skip this loader when it is not active in the current configuration.
    if not utils.if_active(LOADER_NAME, infdb):
        return True

    log = infdb.get_worker_logger()
    config = _get_config(infdb)

    # Ensure the base directory exists before writing state or downloads.
    config["base_path"].mkdir(parents=True, exist_ok=True)

    options = utils.get_import_options(infdb, LOADER_NAME)
    state = ImportState(path=config["state_file"], loader=LOADER_NAME)
    log.info("Starting Basemap loader with mode '%s'", options.mode)

    if options.mode in (ImportMode.CLEAN, ImportMode.OVERWRITE):
        # Both modes remove previous output; CLEAN then exits, while OVERWRITE
        # initializes a fresh state object and proceeds with the import.
        _clean_all(infdb, config, state)

        if options.mode == ImportMode.CLEAN:
            return True

        state = ImportState(path=config["state_file"], loader=LOADER_NAME)

    elif config["manifest_file"].exists():
        # Validate the pinned source selection even when saved state indicates
        # that every stage has already completed.
        _read_manifest(config)

    # SETUP is safe to rerun and ensures the download directory exists.
    utils.execute_stage(
        stage=ImportStage.SETUP, state=state, options=options, infdb=infdb,
        fn=lambda: _setup(config), resumable=False,
    )

    # DOWNLOAD is resumable: partial transfers can continue after a restart.
    # If this stage fails, remove its partial output so the next attempt starts clean.
    utils.execute_stage(
        stage=ImportStage.DOWNLOAD, state=state, options=options, infdb=infdb,
        fn=lambda: _download(infdb, config),
        cleanup_fn=lambda: _cleanup_download(config), resumable=True,
    )

    # IMPORT is not resumed file by file. Each attempt rebuilds all configured
    # tables because a previous failure may have left a partially imported database.
    # _import owns database cleanup, so no separate stage cleanup is needed here.
    utils.execute_stage(
        stage=ImportStage.IMPORT, state=state, options=options, infdb=infdb,
        fn=lambda: _import(infdb, config), resumable=False,
    )

    log.info("Basemap data loaded successfully.")
    return True