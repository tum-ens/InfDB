"""DWD GeoPackage loader with dynamic layer discovery and staged recovery."""

import json
import re
import shutil
from pathlib import Path

from pyinfdb import InfDB
from sqlalchemy import MetaData, Table
from sqlalchemy.schema import CreateSchema

from . import utils
from .import_state import ImportMode, ImportStage, ImportState

# Unique loader identifier used to retrieve source configuration and import options.
NAME = "dwd"


def _identifier(value, label):
    """Validate a schema or table identifier against the permitted character set."""
    value = str(value)

    # Allow only ASCII letters, digits, and underscores to prevent unsafe
    # identifiers from being used in database operations.
    if not re.fullmatch(r"[A-Za-z0-9_]+", value):
        raise ValueError(f"Invalid {label}: {value!r}")

    return value


def _get_config(infdb: InfDB):
    """Read and validate configuration, then construct loader paths and settings."""
    source = [infdb.get_toolname(), "sources", NAME]

    # The source URL is required to retrieve the DWD GeoPackage.
    url = infdb.get_config_value(source + ["url"])
    if not isinstance(url, str) or not url:
        raise ValueError("DWD URL is required")

    # Extract the download filename and reject values containing directory paths.
    filename = utils.get_file_from_url(url)[0]
    if not filename or Path(filename).name != filename:
        raise ValueError("DWD URL must provide a safe filename")

    # Validate the target schema and table-name prefix.
    schema = _identifier(infdb.get_config_value(source + ["schema"]), "schema")
    prefix = str(infdb.get_config_value(source + ["prefix"]) or NAME)
    _identifier(prefix, "prefix")

    # Normalize the protocol and allow only explicitly supported transports.
    protocol = str(infdb.get_config_value(source + ["protocol"]) or "http").lower()
    if protocol not in ("http", "https", "webdav"):
        raise ValueError(f"Unsupported DWD protocol: {protocol}")

    # Default to scoped imports unless the configuration explicitly specifies
    # a value. bool() preserves the existing truth-value conversion behavior.
    scope_value = infdb.get_config_value(source + ["scope"])
    scope = True if scope_value is None else bool(scope_value)

    # Define the base directory and paths used for downloads and recovery metadata.
    base = Path(infdb.get_config_path(source + ["path", "base"], type="loader"))
    work = base / "dwd_work"

    return {
        "base": base,
        "work": work,
        "file": base / filename,
        "state_file": work / "import_state.json",
        "selection_file": work / "selection.json",
        "url": url,
        "filename": filename,
        "protocol": protocol,
        "username": infdb.get_config_value(source + ["username"]),
        "schema": schema,
        "prefix": prefix,
        "scope": scope,
        # Layer names and target tables are populated after the GeoPackage
        # has been downloaded and its contents have been discovered.
        "layers": None,
        "tables": None,
    }


def _setup(config):
    """Create the loader's working directory if necessary."""
    config["work"].mkdir(parents=True, exist_ok=True)


def _target_names(config, layers):
    """Generate and validate database table names for discovered source layers."""
    names = []

    for layer in layers:
        # Each discovered layer must have a usable, non-empty string name.
        if not isinstance(layer, str) or not layer:
            raise ValueError("DWD returned an invalid layer name")

        # Apply the configured prefix and normalize characters that are
        # explicitly supported by this loader's table-naming convention.
        target = (
            f"{config['prefix']}_{layer}"
            .lower()
            .replace("-", "_")
            .replace("#", "_")
        )

        # Reject any remaining characters outside the permitted identifier set.
        _identifier(target, "DWD target table")
        names.append(target)

    # PostgreSQL identifiers are limited to 63 bytes. Also reject duplicate
    # names that may result when different layer names normalize identically.
    if len(set(names)) != len(names) or any(len(name.encode()) > 63 for name in names):
        raise ValueError("DWD target names collide or exceed PostgreSQL's 63-byte limit")

    return names


def _discover(infdb, config):
    """Discover GeoPackage layers and persist the resolved import selection."""
    # Inspect the downloaded GeoPackage instead of relying on a static layer list.
    layers = utils.get_gpkg_layers(str(config["file"]))

    # An empty or unreadable layer listing cannot produce a meaningful import.
    if not layers:
        raise ValueError(f"DWD GeoPackage contains no layers: {config['file']}")

    # Store the discovered layers and derive their corresponding target tables.
    config["layers"] = layers
    config["tables"] = _target_names(config, layers)

    # Persist the resolved selection so a later run can verify that it is
    # importing the same source, schema, prefix, scope, and set of layers.
    selection = {
        key: config[key]
        for key in (
            "url", "protocol", "schema", "prefix", "scope", "layers", "tables"
        )
    }
    path = config["selection_file"]

    if path.exists():
        # If the source contents or effective selection differ from the saved
        # metadata, require OVERWRITE instead of silently changing targets.
        if json.loads(path.read_text(encoding="utf-8")) != selection:
            raise ValueError("DWD discovered layers changed; use OVERWRITE")
    else:
        # Write to a temporary file before replacing the selection file to
        # reduce the risk of leaving partially written recovery metadata.
        temporary = path.with_suffix(".json.tmp")
        temporary.write_text(json.dumps(selection, indent=2), encoding="utf-8")
        temporary.replace(path)


def _load_selection(config, state):
    """Restore and validate saved layer selection for recovery or cleanup."""
    path = config["selection_file"]

    if not path.exists():
        # Discovery occurs during MODIFY, after the DOWNLOAD stage.
        # Missing metadata after MODIFY or IMPORT means the loader cannot
        # reliably determine which database tables belong to this import.
        stages = state.state.get("stages", {})

        if any(
            str(stage) in stages
            for stage in (ImportStage.MODIFY, ImportStage.IMPORT)
        ):
            raise ValueError(
                "DWD selection metadata is missing after layer discovery; "
                "cannot safely recover database targets"
            )

        # Before discovery has been recorded, there is no saved selection
        # to restore. The caller may continue toward download and discovery.
        return False

    # Load the previously resolved source layers and target tables.
    selection = json.loads(path.read_text(encoding="utf-8"))

    # These configuration values must match the saved selection before
    # the loader can safely resume or remove the previously selected targets.
    expected = {
        "url": config["url"],
        "protocol": config["protocol"],
        "schema": config["schema"],
        "prefix": config["prefix"],
        "scope": config["scope"],
    }

    if any(selection.get(key) != value for key, value in expected.items()):
        raise ValueError("DWD configuration changed; use OVERWRITE")

    # Restore the dynamically discovered names into the active configuration.
    config["layers"] = selection.get("layers")
    config["tables"] = selection.get("tables")

    # Validate the structure of the persisted metadata before using it.
    if not isinstance(config["layers"], list) or not isinstance(config["tables"], list):
        raise ValueError("Invalid DWD selection metadata")

    # Recompute target names from the saved layers to ensure the saved table
    # list still matches the loader's naming rules and configured prefix.
    if config["tables"] != _target_names(config, config["layers"]):
        raise ValueError("Invalid DWD target selection")

    return True


def _download(infdb, config):
    """Download the DWD GeoPackage and verify that the file is non-empty."""
    username, token = None, None

    # WebDAV downloads require both a configured username and an access token
    # obtained from the environment-variable interface provided by InfDB.
    if config["protocol"] == "webdav":
        username = config["username"]
        token = infdb.get_env_variable("WEBDAV_NEED_INTERNAL_ACCESS_TOKEN")

        if not username or not token:
            raise ValueError("DWD WebDAV requires username and access token")

    # Download directly to the expected local file path.
    utils.download_files(
        [config["url"]],
        str(config["file"]),
        infdb,
        protocol=config["protocol"],
        username=username,
        access_token=token,
        destination_is_file=True,
    )

    # Stop the pipeline if the download is missing or produces an empty file.
    if not config["file"].is_file() or config["file"].stat().st_size == 0:
        raise IOError(f"DWD GeoPackage is missing or empty: {config['file']}")


def _clean_database_target(infdb, config):
    """Drop the selected destination tables if they exist."""
    # Associate the table metadata with the configured destination schema.
    metadata = MetaData(schema=config["schema"])

    # Execute all requested drops within a database transaction.
    with infdb.get_db_engine().begin() as connection:
        # The table list may not be known before discovery. In that case,
        # there are no saved target tables available for this cleanup call.
        for table in config["tables"] or []:
            # checkfirst=True makes cleanup safe when a target table is absent.
            Table(table, metadata).drop(connection, checkfirst=True)


def _import(infdb, config):
    """Import the selected GeoPackage layers into the configured database schema."""
    # Refuse to import if discovery did not produce a valid layer selection.
    if not config.get("layers"):
        raise ValueError("DWD layer selection is empty")

    # Remove the previous versions of the selected target tables.
    _clean_database_target(infdb, config)

    # Ensure the destination schema exists before creating imported tables.
    with infdb.get_db_engine().begin() as connection:
        connection.execute(CreateSchema(config["schema"], if_not_exists=True))

    # Import the discovered layers with the configured prefix and scope.
    # overwrite=True allows the importer to replace existing target data.
    utils.import_layers(
        str(config["file"]),
        config["layers"],
        config["schema"],
        infdb,
        prefix=config["prefix"],
        scope=config["scope"],
        overwrite=True,
    )


def _cleanup_all(infdb, config, state):
    """Remove selected database targets, recovery state, and download artifacts."""
    # Drop targets identified by the saved selection, if available.
    _clean_database_target(infdb, config)

    # Reset recorded stage history and remove the state file.
    state.reset(remove_file=True)

    # Delete the working directory, including selection metadata.
    if config["work"].exists():
        shutil.rmtree(config["work"])

    # Remove the downloaded GeoPackage and known temporary download sidecars.
    # missing_ok=True allows cleanup to run when some or all files are absent.
    for suffix in ("", ".part", ".download.json", ".download.json.tmp"):
        Path(str(config["file"]) + suffix).unlink(missing_ok=True)


def load(infdb: InfDB) -> bool:
    """Run RESUME, OVERWRITE, or CLEAN for dynamically discovered DWD layers."""
    # Treat an inactive loader as a successful no-op.
    if not utils.if_active(NAME, infdb):
        return True

    # Load source configuration and determine the requested import mode.
    config = _get_config(infdb)
    options = utils.get_import_options(infdb, NAME)

    # Prepare the base and working directories before loading recovery state.
    config["base"].mkdir(parents=True, exist_ok=True)
    _setup(config)

    # Restore the stage history used to coordinate recovery after interruptions.
    state = ImportState(path=config["state_file"], loader=NAME)

    # CLEAN and OVERWRITE first restore the saved target selection, if possible,
    # so cleanup can identify tables created by a previous import.
    if options.mode in (ImportMode.CLEAN, ImportMode.OVERWRITE):
        _load_selection(config, state)
        _cleanup_all(infdb, config, state)

        # CLEAN stops after removing database and filesystem artifacts.
        if options.mode == ImportMode.CLEAN:
            return True

        # OVERWRITE starts again with a fresh working directory and state object.
        _setup(config)
        state = ImportState(path=config["state_file"], loader=NAME)

    # Restore the saved selection on resume, or allow discovery to establish
    # it later if this run has not yet reached the MODIFY stage.
    _load_selection(config, state)

    # Run the pipeline in order:
    # SETUP prepares the workspace;
    # DOWNLOAD retrieves the GeoPackage;
    # MODIFY discovers layers and records the selection;
    # IMPORT replaces the selected database tables.
    #
    # DOWNLOAD is the only stage marked resumable here. The shared stage
    # executor controls how completed stages are handled on subsequent runs.
    for stage, fn, cleanup, resumable in (
        (ImportStage.SETUP, lambda: _setup(config), None, False),
        (ImportStage.DOWNLOAD, lambda: _download(infdb, config), None, True),
        (ImportStage.MODIFY, lambda: _discover(infdb, config), None, False),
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

    # Log successful completion only after all stages have returned successfully.
    infdb.get_worker_logger().info("DWD data loaded successfully")
    return True