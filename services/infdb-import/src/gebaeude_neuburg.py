"""Gebäude Neuburg GeoPackage loader with staged recovery."""

import json
import re
import shutil
from pathlib import Path

from pyinfdb import InfDB
from sqlalchemy import MetaData, Table
from sqlalchemy.schema import CreateSchema

from . import utils
from .import_state import ImportMode, ImportStage, ImportState


# Loader identifier used to retrieve configuration and import options.
NAME = "gebaeude-neuburg"


def _identifier(value, label):
    """Validate a database identifier using a conservative character set."""
    # Convert the value to a string so validation is consistent.
    value = str(value)

    # Allow only letters, digits, and underscores in schema and prefix names.
    if not re.fullmatch(r"[A-Za-z0-9_]+", value):
        raise ValueError(f"Invalid {label}: {value!r}")

    return value


def _get_config(infdb: InfDB):
    """Resolve the source URL, GeoPackage file, layers, target tables, and paths."""
    # Build the configuration path for this loader:
    # <tool_name>.sources.gebaeude-neuburg
    source = [infdb.get_toolname(), "sources", NAME]

    # Read the configured GeoPackage URL and ensure it is a non-empty string.
    url = infdb.get_config_value(source + ["url"])
    if not isinstance(url, str) or not url:
        raise ValueError("Gebäude Neuburg URL is required")

    # Derive the local filename from the URL.
    # Reject empty filenames and path components to prevent writing outside the
    # intended base directory when constructing the download destination.
    filename = utils.get_file_from_url(url)[0]
    if not filename or Path(filename).name != filename:
        raise ValueError("Gebäude Neuburg URL must provide a safe filename")

    # Read configured GeoPackage layer names.
    # Normalize a single layer string to a list for consistent processing.
    layers = infdb.get_config_value(source + ["layer"]) or []
    if isinstance(layers, str):
        layers = [layers]

    # Require at least one non-empty layer name.
    if not layers or any(not isinstance(layer, str) or not layer for layer in layers):
        raise ValueError("Gebäude Neuburg requires at least one configured layer")

    # Duplicate source layers could result in conflicting or redundant imports.
    if len(set(layers)) != len(layers):
        raise ValueError("Duplicate Gebäude Neuburg layers")

    # Validate the destination schema name.
    schema = _identifier(infdb.get_config_value(source + ["schema"]), "schema")

    # Read the optional prefix used to construct target table names.
    prefix = str(infdb.get_config_value(source + ["prefix"]) or "")
    if prefix:
        _identifier(prefix, "prefix")

    # Construct target names from the optional prefix and configured layer names.
    # Normalize to lowercase and replace hyphens with underscores to match the
    # loader's existing PostgreSQL naming convention.
    tables = [(f"{prefix}_{layer}" if prefix else layer).lower().replace("-", "_") for layer in layers]

    # Reject target-name collisions and names exceeding PostgreSQL's 63-byte limit.
    if len(set(tables)) != len(tables) or any(len(table.encode()) > 63 for table in tables):
        raise ValueError("Gebäude Neuburg target tables collide or exceed PostgreSQL's 63-byte limit")

    # Resolve the configured base directory for the downloaded GeoPackage and
    # the loader's temporary state files.
    base = Path(infdb.get_config_path(source + ["path", "base"], type="loader"))

    # Return the resolved configuration so every stage uses consistent paths
    # and database settings.
    return {
        "base": base,
        "work": base / "gebaeude_neuburg_work",
        "file": base / filename,
        "filename": filename,
        # Persist stage progress and the selected configuration in the work directory.
        "state_file": base / "gebaeude_neuburg_work" / "import_state.json",
        "selection_file": base / "gebaeude_neuburg_work" / "selection.json",
        "url": url,
        # Default to HTTP if no download protocol is explicitly configured.
        "protocol": infdb.get_config_value(source + ["protocol"]) or "http",
        "username": infdb.get_config_value(source + ["username"]),
        "layers": list(layers),
        "tables": tables,
        "schema": schema,
        "prefix": prefix,
        # Use the configured database EPSG value when available.
        "epsg": (infdb.get_db_parameters_dict() or {}).get("epsg"),
    }


def _setup(config):
    """Create the working directory used to persist import state."""
    # exist_ok=True allows setup to run repeatedly during resumed imports.
    config["work"].mkdir(parents=True, exist_ok=True)


def _check_selection(config, state):
    """Ensure the saved import state matches the current source and target configuration."""
    # Record all configuration values that determine the identity of this import.
    # Changes to these values require a fresh import rather than reusing old progress.
    selection = {key: config[key] for key in ("url", "protocol", "username", "layers", "tables", "schema", "prefix", "epsg")}
    path = config["selection_file"]

    if path.exists():
        # Refuse to resume when the saved selection differs from the current settings.
        if json.loads(path.read_text(encoding="utf-8")) != selection:
            raise ValueError("Gebäude Neuburg configuration changed; use OVERWRITE")

    elif state.state.get("stages"):
        # Existing stage progress without its selection file cannot be safely matched
        # to the current configuration.
        raise ValueError("Selection file is missing; use OVERWRITE")

    else:
        # No previous progress exists, so persist the current selection.
        # Write to a temporary file first to avoid leaving a partially written file.
        temp = path.with_suffix(".json.tmp")
        temp.write_text(json.dumps(selection, indent=2), encoding="utf-8")

        # Replace the destination with the completed file.
        temp.replace(path)


def _download(infdb: InfDB, config):
    """Download the GeoPackage using the configured protocol and verify the result."""
    # HTTP downloads do not require the WebDAV-specific credentials below.
    username, token = None, None

    # WebDAV downloads require both a configured username and an access token
    # retrieved from the environment through the InfDB configuration interface.
    if str(config["protocol"]).lower() == "webdav":
        username = config["username"]
        token = infdb.get_env_variable("WEBDAV_NEED_INTERNAL_ACCESS_TOKEN")

        # Do not attempt an authenticated download if either credential is missing.
        if not username or not token:
            raise ValueError("WebDAV requires configured username and access token")

    # Download the source file to the configured destination.
    # destination_is_file=True indicates that the destination is a filename,
    # not a directory.
    utils.download_files(
        [config["url"]], str(config["file"]), infdb,
        protocol=config["protocol"], username=username, access_token=token,
        destination_is_file=True,
    )

    # Treat a missing or empty file as a failed download stage.
    if not config["file"].is_file() or config["file"].stat().st_size == 0:
        raise IOError(f"Gebäude Neuburg file is missing or empty: {config['file']}")


def _modify(infdb: InfDB, config):
    """Validate that every configured layer can be read from the GeoPackage."""
    # Probe each configured layer before database cleanup.
    # ogrinfo exits with a non-zero status if the layer is missing or the
    # GeoPackage cannot be read.
    for layer in config["layers"]:
        if utils.do_cmd(infdb, ["ogrinfo", "-ro", "-so", str(config["file"]), layer]) != 0:
            raise RuntimeError(f"Cannot read configured GeoPackage layer: {layer}")


def _clean_database_target(infdb: InfDB, config):
    """Drop the configured destination tables without affecting other tables."""
    # Associate SQLAlchemy table definitions with the destination schema.
    metadata = MetaData(schema=config["schema"])

    # Drop all configured target tables in a database transaction.
    # checkfirst=True avoids errors when a table does not exist.
    with infdb.get_db_engine().begin() as connection:
        for table in config["tables"]:
            Table(table, metadata).drop(connection, checkfirst=True)


def _import(infdb: InfDB, config):
    """Replace the configured target tables and import the selected GeoPackage layers."""
    # Remove the previous target tables before importing replacement data.
    _clean_database_target(infdb, config)

    # Ensure the destination schema exists before the import helper creates tables.
    with infdb.get_db_engine().begin() as connection:
        connection.execute(CreateSchema(config["schema"], if_not_exists=True))

    # Import the configured layers into the target schema.
    # The configured prefix and layer names are passed to the shared helper,
    # with overwrite enabled to make replacement behavior explicit.
    utils.import_layers(
        str(config["file"]), config["layers"], config["schema"], infdb,
        prefix=config["prefix"], layer_names=config["layers"], scope=True, overwrite=True,
    )


def _cleanup_all(infdb: InfDB, config, state):
    """Remove target tables, persisted state, working files, and download artifacts."""
    # Drop the tables managed by this loader.
    _clean_database_target(infdb, config)

    # Clear the persisted stage state and remove its state file.
    state.reset(remove_file=True)

    # Remove the work directory containing the selection file and other stage metadata.
    if config["work"].exists():
        shutil.rmtree(config["work"])

    # Remove the downloaded file and any known partial-download or download-metadata
    # files associated with it.
    for suffix in ("", ".part", ".download.json", ".download.json.tmp"):
        Path(str(config["file"]) + suffix).unlink(missing_ok=True)


def load(infdb: InfDB) -> bool:
    """Run RESUME, OVERWRITE or CLEAN for the configured GeoPackage."""
    # Skip processing when this loader is inactive.
    if not utils.if_active(NAME, infdb):
        return True

    # Resolve the source settings and the selected import mode.
    config = _get_config(infdb)
    options = utils.get_import_options(infdb, NAME)

    # Ensure the base and working directories exist before initializing state.
    config["base"].mkdir(parents=True, exist_ok=True)
    _setup(config)
    state = ImportState(path=config["state_file"], loader=NAME)

    # CLEAN removes database targets, local files, and import state, then exits.
    # OVERWRITE performs the same cleanup before starting a fresh import lifecycle.
    if options.mode in (ImportMode.CLEAN, ImportMode.OVERWRITE):
        _cleanup_all(infdb, config, state)

        if options.mode == ImportMode.CLEAN:
            return True

        # Recreate the working directory and initialize a new state after cleanup.
        _setup(config)
        state = ImportState(path=config["state_file"], loader=NAME)

    # Confirm that the persisted selection still matches the current configuration.
    _check_selection(config, state)

    # Run the staged lifecycle in order:
    # SETUP -> DOWNLOAD -> MODIFY -> IMPORT.
    # DOWNLOAD is resumable; the validation and import stages are rerun when needed.
    for stage, fn, cleanup, resumable in (
        (ImportStage.SETUP, lambda: _setup(config), None, False),
        (ImportStage.DOWNLOAD, lambda: _download(infdb, config), None, True),
        (ImportStage.MODIFY, lambda: _modify(infdb, config), None, False),
        (ImportStage.IMPORT, lambda: _import(infdb, config), None, False),
    ):
        # The shared stage executor manages progress tracking and recovery behavior
        # according to the stage's resumability and cleanup settings.
        utils.execute_stage(stage=stage, state=state, options=options, infdb=infdb,
                            fn=fn, cleanup_fn=cleanup, resumable=resumable)

    # Log successful completion after every stage finishes.
    infdb.get_worker_logger().info("Gebäude Neuburg data loaded successfully")

    return True
