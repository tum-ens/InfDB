"""Import PLZ using the shared NEED/Tabula staged lifecycle."""

from pathlib import Path

from pyinfdb import InfDB
from sqlalchemy import MetaData, Table
from sqlalchemy.schema import CreateSchema

from . import utils
from .import_state import ImportMode, ImportStage, ImportState

LOADER_NAME = "plz"
TARGET_LAYER = "germany"


def _get_config(infdb: InfDB) -> dict:
    source = [infdb.get_toolname(), "sources", LOADER_NAME]
    base_path = Path(infdb.get_config_path(source + ["path", "base"], type="loader"))
    filename = infdb.get_config_value(source + ["filename"])
    # Cleanup owns one file, never an arbitrary path outside the base directory.
    if not isinstance(filename, str) or not filename or Path(filename).name != filename or filename in (".", ".."):
        raise ValueError("PLZ filename must be a non-empty filename without directories")
    if filename in ("plz_import_state.json", "plz_import_state.tmp"):
        raise ValueError("PLZ filename conflicts with the import state file")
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
        "table": f"{prefix}_{TARGET_LAYER}" if prefix else TARGET_LAYER,
    }


def _setup(config: dict) -> None:
    config["base_path"].mkdir(parents=True, exist_ok=True)


def _download(infdb: InfDB, config: dict) -> None:
    """Resume the configured destination through the shared HTTP downloader."""
    destination = config["file_path"]
    infdb.get_worker_logger().info("Downloading PLZ data to %s", destination)
    utils.download_files(
        [config["url"]], str(destination), infdb, destination_is_file=True,
    )
    if not destination.is_file() or destination.stat().st_size == 0:
        raise IOError(f"PLZ download is missing or empty: {destination}")


def _cleanup_download(config: dict) -> None:
    """Remove owned files only for CLEAN/OVERWRITE, never on resume."""
    path = config["file_path"]
    for suffix in ("", ".part", ".download.json", ".download.json.tmp"):
        Path(str(path) + suffix).unlink(missing_ok=True)


def _clean_database_target(infdb: InfDB, config: dict) -> None:
    """Drop only the PLZ table, without cascading to dependent objects."""
    metadata = MetaData(schema=config["schema"])
    with infdb.get_db_engine().begin() as connection:
        Table(config["table"], metadata).drop(connection, checkfirst=True)


def _import(infdb: InfDB, config: dict) -> None:
    file_path = config["file_path"]
    if not file_path.is_file() or file_path.stat().st_size == 0:
        raise FileNotFoundError(f"PLZ dataset is missing or empty: {file_path}")

    # ogr2ogr uses its own connection: this import is not enclosed in the
    # schema-creation transaction and may leave partial output on failure.
    _clean_database_target(infdb, config)
    with infdb.get_db_engine().begin() as connection:
        connection.execute(CreateSchema(config["schema"], if_not_exists=True))
    utils.import_layers(
        str(file_path), config["layers"], config["schema"], infdb,
        prefix=config["prefix"], layer_names=[TARGET_LAYER],
        scope=True, overwrite=True,
    )


def _clean_all(infdb: InfDB, config: dict, state: ImportState) -> None:
    _clean_database_target(infdb, config)
    _cleanup_download(config)
    state.reset(remove_file=True)


def load(infdb: InfDB) -> bool:
    """Run SETUP, DOWNLOAD and IMPORT; PLZ needs no MODIFY stage.

    CLEAN removes owned outputs and stops. OVERWRITE cleans and starts afresh.
    RESUME skips completed stages and restarts incomplete work.
    Exceptions propagate to main._run_loader.
    """
    if not utils.if_active(LOADER_NAME, infdb):
        return True
    log = infdb.get_worker_logger()
    config = _get_config(infdb)
    _setup(config)  # The progress file lives in this directory.
    options = utils.get_import_options(infdb, LOADER_NAME)
    state = ImportState(path=config["state_file"], loader=LOADER_NAME)
    log.info("Starting PLZ loader with mode '%s'", options.mode)

    if options.mode in (ImportMode.CLEAN, ImportMode.OVERWRITE):
        _clean_all(infdb, config, state)
        if options.mode == ImportMode.CLEAN:
            return True
        state = ImportState(path=config["state_file"], loader=LOADER_NAME)

    utils.execute_stage(
        stage=ImportStage.SETUP, state=state, options=options, infdb=infdb,
        fn=lambda: _setup(config), resumable=False,
    )
    utils.execute_stage(
        stage=ImportStage.DOWNLOAD, state=state, options=options, infdb=infdb,
        fn=lambda: _download(infdb, config),
        cleanup_fn=lambda: _cleanup_download(config), resumable=True,
    )
    # MODIFY is not required: ogr2ogr reads the downloaded dataset directly.
    utils.execute_stage(
        stage=ImportStage.IMPORT, state=state, options=options, infdb=infdb,
        fn=lambda: _import(infdb, config), resumable=False,
        # _import always cleans its target, including on interrupted retries.
    )
    log.info("PLZ data loaded successfully.")
    return True
