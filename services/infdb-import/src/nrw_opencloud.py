"""NRW OpenCloud GeoPackage loader with staged recovery."""

import json
import os
import re
import shutil
from pathlib import Path

from pyinfdb import InfDB
from sqlalchemy import MetaData, Table
from sqlalchemy.schema import CreateSchema

from . import utils
from .import_state import ImportMode, ImportStage, ImportState

# Unique loader identifier used to retrieve configuration and import options.
NAME = "nrw-opencloud"


def _identifier(value, label):
    """Validate a schema or table identifier against the permitted character set."""
    value = str(value)

    # Restrict identifiers to ASCII letters, digits, and underscores.
    # This prevents unsupported characters from entering database identifiers.
    if not re.fullmatch(r"[A-Za-z0-9_]+", value):
        raise ValueError(f"Invalid {label}: {value!r}")

    return value


def _optional_config(infdb: InfDB, path, default=None):
    """Read an optional configuration value, falling back when unavailable."""
    try:
        value = infdb.get_config_value(path)
    except Exception:
        # Some optional settings may be absent from the active configuration.
        # Preserve the loader's existing behavior of treating any lookup
        # exception as an indication that the default should be used.
        return default

    # Treat an explicitly configured None the same as a missing value.
    return default if value is None else value


def _get_config(infdb: InfDB):
    """Read, validate, and assemble the NRW OpenCloud loader configuration."""
    source = [infdb.get_toolname(), "sources", NAME]

    # A non-empty URL is required to download the GeoPackage.
    url = infdb.get_config_value(source + ["url"])
    if not isinstance(url, str) or not url:
        raise ValueError("NRW OpenCloud URL is required")

    # Extract the expected local filename and reject paths that could escape
    # the configured loader directory.
    filename = utils.get_file_from_url(url)[0]
    if not filename or Path(filename).name != filename:
        raise ValueError("NRW OpenCloud URL must provide a safe filename")

    # Accept either one layer name or a list of configured layer names.
    layers = infdb.get_config_value(source + ["layer"]) or []
    if isinstance(layers, str):
        layers = [layers]

    # At least one non-empty layer name is required.
    if not layers or any(not isinstance(layer, str) or not layer for layer in layers):
        raise ValueError("NRW OpenCloud requires at least one configured layer")

    # Duplicate source layers could cause conflicting or redundant imports.
    if len(set(layers)) != len(layers):
        raise ValueError("Duplicate NRW OpenCloud layers")

    # Validate the target schema and optional table prefix.
    schema = _identifier(infdb.get_config_value(source + ["schema"]), "schema")
    prefix = str(_optional_config(infdb, source + ["prefix"], "") or "")
    if prefix:
        _identifier(prefix, "prefix")

    # Derive target table names from the prefix and layer names.
    # Normalize names to lowercase and replace hyphens and hash characters
    # with underscores to produce supported PostgreSQL-style identifiers.
    tables = [
        (f"{prefix}_{layer}" if prefix else layer)
        .lower()
        .replace("-", "_")
        .replace("#", "_")
        for layer in layers
    ]

    # Reject collisions after normalization and names exceeding PostgreSQL's
    # 63-byte identifier limit. Byte length matters for non-ASCII characters.
    if len(set(tables)) != len(tables) or any(len(table.encode()) > 63 for table in tables):
        raise ValueError(
            "NRW OpenCloud target tables collide or exceed PostgreSQL's 63-byte limit"
        )

    # Normalize the configured transport protocol and reject unsupported values.
    protocol = str(_optional_config(infdb, source + ["protocol"], "http")).lower()
    if protocol not in ("http", "https", "webdav"):
        raise ValueError(f"Unsupported NRW OpenCloud protocol: {protocol}")

    # Resolve the base directory and working directory for downloads and recovery.
    base = Path(infdb.get_config_path(source + ["path", "base"], type="loader"))
    work = base / "nrw_opencloud_work"

    return {
        "base": base,
        "work": work,
        "file": base / filename,
        "state_file": work / "import_state.json",
        "selection_file": work / "selection.json",
        "url": url,
        "protocol": protocol,
        "username": _optional_config(infdb, source + ["username"]),
        "layers": list(layers),
        "tables": tables,
        "schema": schema,
        "prefix": prefix,
        # Retain the database EPSG setting as part of the saved import selection.
        "epsg": (infdb.get_db_parameters_dict() or {}).get("epsg"),
    }


def _setup(config):
    """Create the working directory if it does not already exist."""
    config["work"].mkdir(parents=True, exist_ok=True)


def _check_selection(config, state):
    """Verify that the current configuration matches the saved import selection."""
    # Record settings that determine the source data and database targets.
    # These values must remain stable when resuming an interrupted import.
    selection = {
        key: config[key]
        for key in ("url", "protocol", "layers", "tables", "schema", "prefix", "epsg")
    }
    path = config["selection_file"]

    if path.exists():
        # Refuse to resume if the source or target configuration has changed.
        saved_selection = json.loads(path.read_text(encoding="utf-8"))
        if saved_selection != selection:
            raise ValueError("NRW OpenCloud configuration changed; use OVERWRITE")

    elif state.state.get("stages"):
        # Existing stage history without selection metadata is ambiguous.
        # Require OVERWRITE rather than risk resuming against different targets.
        raise ValueError("NRW OpenCloud selection file is missing; use OVERWRITE")

    else:
        # Write selection metadata to a temporary file first, then replace
        # the destination to reduce the chance of leaving a partial JSON file.
        temporary = path.with_suffix(".json.tmp")
        temporary.write_text(json.dumps(selection, indent=2), encoding="utf-8")
        temporary.replace(path)


def _download(infdb: InfDB, config):
    """Download the GeoPackage and verify that the file exists and is non-empty."""
    username = access_token = None

    # WebDAV requires a username and access token. Prefer the configured
    # username, then fall back to the corresponding environment variable.
    if config["protocol"] == "webdav":
        username = config["username"] or os.getenv("WEBDAV_NEED_INTERNAL_USERNAME")
        access_token = os.getenv("WEBDAV_NEED_INTERNAL_ACCESS_TOKEN")

        # Do not start an authenticated download without both credentials.
        if not username or not access_token:
            raise ValueError(
                "NRW OpenCloud WebDAV requires WEBDAV_NEED_INTERNAL_USERNAME "
                "and WEBDAV_NEED_INTERNAL_ACCESS_TOKEN"
            )

    # Download directly to the configured destination file.
    utils.download_files(
        [config["url"]],
        str(config["file"]),
        infdb,
        protocol=config["protocol"],
        username=username,
        access_token=access_token,
        destination_is_file=True,
    )

    # Stop the pipeline if the download is missing or empty.
    if not config["file"].is_file() or config["file"].stat().st_size == 0:
        raise IOError(
            f"NRW OpenCloud GeoPackage is missing or empty: {config['file']}"
        )


def _modify(infdb: InfDB, config):
    """Validate all configured GeoPackage layers before changing database targets."""
    # Check every source layer before dropping any existing destination tables.
    # This reduces the risk of removing valid data when the source is unreadable.
    for layer in config["layers"]:
        # ogrinfo runs in read-only summary mode. The utility returns the
        # command's exit status, which indicates whether the layer is readable.
        result = utils.do_cmd(
            infdb,
            ["ogrinfo", "-ro", "-so", str(config["file"]), layer],
        )

        if result != 0:
            raise RuntimeError(
                f"Cannot read configured NRW OpenCloud layer: {layer}"
            )


def _clean_database_target(infdb, config):
    """Drop the configured target tables if they exist."""
    # Associate SQLAlchemy table metadata with the configured destination schema.
    metadata = MetaData(schema=config["schema"])

    # Perform all table-drop operations within a database transaction.
    with infdb.get_db_engine().begin() as connection:
        for table in config["tables"]:
            # checkfirst=True avoids an error when a target table is absent.
            Table(table, metadata).drop(connection, checkfirst=True)


def _import(infdb: InfDB, config):
    """Replace the target tables with data from their corresponding source layers."""
    # Remove existing target tables before importing their replacements.
    _clean_database_target(infdb, config)

    # Ensure the destination schema exists before importing data.
    with infdb.get_db_engine().begin() as connection:
        connection.execute(CreateSchema(config["schema"], if_not_exists=True))

    # Import each source layer separately, pairing it with its target table.
    # strict=True ensures mismatched list lengths raise an error instead of
    # silently ignoring unmatched layers or table names.
    for layer, table in zip(config["layers"], config["tables"], strict=True):
        utils.import_layers(
            str(config["file"]),
            [layer],
            config["schema"],
            infdb,
            # The complete target name is supplied through layer_names,
            # so no additional prefix is applied by the importer.
            prefix="",
            layer_names=[table],
            scope=True,
            overwrite=True,
        )


def _clean_all(infdb, config, state):
    """Remove target tables, recovery state, work files, and download artifacts."""
    # Drop all configured target tables before removing local recovery metadata.
    _clean_database_target(infdb, config)

    # Reset the recorded stage history and delete its state file.
    state.reset(remove_file=True)

    # Remove the working directory, including the saved selection file.
    if config["work"].exists():
        shutil.rmtree(config["work"])

    # Delete the downloaded GeoPackage and known temporary download artifacts.
    # missing_ok=True allows cleanup to run when individual files are absent.
    for suffix in ("", ".part", ".download.json", ".download.json.tmp"):
        Path(str(config["file"]) + suffix).unlink(missing_ok=True)


def load(infdb: InfDB) -> bool:
    """Run RESUME, OVERWRITE, or CLEAN for the NRW OpenCloud GeoPackage."""
    # An inactive loader is treated as a successful no-op.
    if not utils.if_active(NAME, infdb):
        return True

    # Resolve configuration and determine the requested import mode.
    config = _get_config(infdb)
    options = utils.get_import_options(infdb, NAME)

    # Prepare the base and working directories before loading persisted state.
    config["base"].mkdir(parents=True, exist_ok=True)
    _setup(config)
    state = ImportState(path=config["state_file"], loader=NAME)

    # CLEAN and OVERWRITE first remove the existing targets and local artifacts.
    if options.mode in (ImportMode.CLEAN, ImportMode.OVERWRITE):
        _clean_all(infdb, config, state)

        # CLEAN stops after removing database and filesystem artifacts.
        if options.mode == ImportMode.CLEAN:
            return True

        # OVERWRITE starts a fresh run with a recreated workspace and state.
        _setup(config)
        state = ImportState(path=config["state_file"], loader=NAME)

    # Confirm that a resumed run uses the same source and destination selection.
    # On a fresh run, this also creates the selection metadata for recovery.
    _check_selection(config, state)

    # Execute the import pipeline in order:
    # SETUP prepares the workspace;
    # DOWNLOAD retrieves the GeoPackage;
    # MODIFY validates all configured source layers;
    # IMPORT replaces the target database tables.
    #
    # DOWNLOAD is the only stage marked resumable here. The shared stage
    # executor handles stage-state recording and resume behavior.
    for stage, fn, cleanup, resumable in (
        (ImportStage.SETUP, lambda: _setup(config), None, False),
        (ImportStage.DOWNLOAD, lambda: _download(infdb, config), None, True),
        (ImportStage.MODIFY, lambda: _modify(infdb, config), None, False),
        (ImportStage.IMPORT, lambda: _import(infdb, config), None, False),
    ):
        utils.execute_stage(
            stage=stage,
            state=state,
            options=options,
            infdb=infdb,
            fn=fn,
            cleanup_fn=cleanup,
            resumable=resumable,
        )

    # Log completion only after all configured stages have succeeded.
    infdb.get_worker_logger().info("NRW OpenCloud data loaded successfully")
    return True
