"""Wärmeatlas Hessen Bensheim GeoPackage loader with staged recovery."""

import json
import re
import shutil
import subprocess
from pathlib import Path

from pyinfdb import InfDB
from sqlalchemy import MetaData, Table
from sqlalchemy.schema import CreateSchema

from . import utils
from .import_state import ImportMode, ImportStage, ImportState

# Unique loader identifier used to retrieve configuration and import options.
NAME = "waermeatlas-hessen-bensheim"


def _identifier(value, label):
    """Validate a PostgreSQL-style schema or prefix identifier."""
    value = str(value)

    # Restrict identifiers to ASCII letters, digits, and underscores.
    # This prevents unsafe identifiers from entering generated SQL operations.
    if not re.fullmatch(r"[A-Za-z0-9_]+", value):
        raise ValueError(f"Invalid {label}: {value!r}")

    return value


def _get_config(infdb: InfDB):
    """Read, validate, and assemble the loader configuration."""
    source = [infdb.get_toolname(), "sources", NAME]

    # The source URL is mandatory because the GeoPackage is downloaded from it.
    url = infdb.get_config_value(source + ["url"])
    if not isinstance(url, str) or not url:
        raise ValueError("Wärmeatlas Hessen Bensheim URL is required")

    # Extract the expected local filename and reject paths or unsafe filenames.
    filename = utils.get_file_from_url(url)[0]
    if not filename or Path(filename).name != filename:
        raise ValueError("Wärmeatlas Hessen Bensheim URL must provide a safe filename")

    # Accept either one configured layer name or a list of layer names.
    layers = infdb.get_config_value(source + ["layer"]) or []
    if isinstance(layers, str):
        layers = [layers]

    # At least one non-empty layer name is required.
    if not layers or any(not isinstance(layer, str) or not layer for layer in layers):
        raise ValueError("Wärmeatlas Hessen Bensheim requires at least one configured layer")

    # Duplicate source layers can lead to conflicting import targets.
    if len(set(layers)) != len(layers):
        raise ValueError("Duplicate Wärmeatlas Hessen Bensheim layers")

    # Validate the destination schema and optional table-name prefix.
    schema = _identifier(infdb.get_config_value(source + ["schema"]), "schema")
    prefix = str(infdb.get_config_value(source + ["prefix"]) or "")
    if prefix:
        _identifier(prefix, "prefix")

    # Derive target table names using the same naming convention as the importer.
    # Hyphens are converted to underscores and names are normalized to lowercase.
    tables = [
        (f"{prefix}_{layer}" if prefix else layer).lower().replace("-", "_")
        for layer in layers
    ]

    # PostgreSQL limits identifiers to 63 bytes. Check encoded byte length,
    # rather than character count, and reject names that normalize to collisions.
    if len(set(tables)) != len(tables) or any(len(table.encode()) > 63 for table in tables):
        raise ValueError(
            "Wärmeatlas Hessen Bensheim target tables collide or exceed PostgreSQL's 63-byte limit"
        )

    # Resolve the loader's configured base directory and construct paths
    # for the downloaded file, working directory, and recovery metadata.
    base = Path(infdb.get_config_path(source + ["path", "base"], type="loader"))
    return {
        "base": base,
        "work": base / "waermeatlas_hessen_bensheim_work",
        "file": base / filename,
        "filename": filename,
        "state_file": base / "waermeatlas_hessen_bensheim_work" / "import_state.json",
        "selection_file": base / "waermeatlas_hessen_bensheim_work" / "selection.json",
        "url": url,
        "protocol": infdb.get_config_value(source + ["protocol"]) or "http",
        "username": infdb.get_config_value(source + ["username"]),
        "layers": list(layers),
        "tables": tables,
        "schema": schema,
        "prefix": prefix,
        # Preserve the configured database EPSG value for selection consistency.
        "epsg": (infdb.get_db_parameters_dict() or {}).get("epsg"),
    }


def _setup(config):
    """Create the working directory if it does not already exist."""
    config["work"].mkdir(parents=True, exist_ok=True)


def _check_selection(config, state):
    """Ensure a resumed import uses the same selection as the original run."""
    # Persist the settings that determine which source data and target tables
    # are selected. Changes to these settings require an OVERWRITE operation.
    selection = {
        key: config[key]
        for key in (
            "url", "protocol", "username", "layers",
            "tables", "schema", "prefix", "epsg",
        )
    }
    path = config["selection_file"]

    if path.exists():
        # Do not resume if the configured selection differs from the saved one.
        saved_selection = json.loads(path.read_text(encoding="utf-8"))
        if saved_selection != selection:
            raise ValueError("Wärmeatlas Hessen Bensheim configuration changed; use OVERWRITE")

    elif state.state.get("stages"):
        # Existing stage history without its selection metadata is ambiguous:
        # require a clean overwrite rather than risk resuming the wrong import.
        raise ValueError("Selection file is missing; use OVERWRITE")

    else:
        # Write to a temporary file first, then replace the destination.
        # This reduces the chance of leaving a partially written selection file.
        temp = path.with_suffix(".json.tmp")
        temp.write_text(json.dumps(selection, indent=2), encoding="utf-8")
        temp.replace(path)


def _download(infdb: InfDB, config):
    """Download the GeoPackage and verify that the resulting file is non-empty."""
    username, token = None, None

    # WebDAV requires credentials and an access token supplied through
    # the configured environment-variable mechanism.
    if str(config["protocol"]).lower() == "webdav":
        username = config["username"]
        token = infdb.get_env_variable("WEBDAV_NEED_INTERNAL_ACCESS_TOKEN")

        if not username or not token:
            raise ValueError("WebDAV requires configured username and access token")

    # Download directly to the configured file path.
    utils.download_files(
        [config["url"]],
        str(config["file"]),
        infdb,
        protocol=config["protocol"],
        username=username,
        access_token=token,
        destination_is_file=True,
    )

    # Reject missing or empty downloads before attempting GeoPackage validation.
    if not config["file"].is_file() or config["file"].stat().st_size == 0:
        raise IOError(
            f"Wärmeatlas Hessen Bensheim file is missing or empty: {config['file']}"
        )


def _modify(infdb: InfDB, config):
    """Validate configured GeoPackage layers without logging metadata dumps."""
    log = infdb.get_worker_logger()

    for layer in config["layers"]:
        # ogrinfo checks whether each configured layer can be read.
        # -ro keeps the source read-only; -so requests summary information only.
        # stderr is merged into stdout so diagnostic output is captured together.
        result = subprocess.run(
            ["ogrinfo", "-ro", "-so", str(config["file"]), layer],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            check=False,
        )

        # Report details only on failure to avoid logging full metadata output
        # for every layer during a successful import.
        if result.returncode != 0:
            log.error(
                "ogrinfo validation failed for layer %r in %s:\n%s",
                layer,
                config["file"],
                result.stdout.strip(),
            )
            raise RuntimeError(
                f"Cannot read configured GeoPackage layer: {layer}"
            )


def _clean_database_target(infdb, config):
    """Drop the configured target tables if they exist."""
    # Bind table metadata to the destination schema so SQLAlchemy addresses
    # the intended schema-qualified tables.
    metadata = MetaData(schema=config["schema"])

    # Use a transaction for the table-drop operations.
    with infdb.get_db_engine().begin() as connection:
        for table in config["tables"]:
            # checkfirst=True avoids an error if a target table does not exist.
            Table(table, metadata).drop(connection, checkfirst=True)


def _import(infdb: InfDB, config):
    """Replace the target tables with data from the configured GeoPackage layers."""
    # Remove existing targets before importing their replacements.
    _clean_database_target(infdb, config)

    # Ensure the destination schema exists before the layer import begins.
    with infdb.get_db_engine().begin() as connection:
        connection.execute(CreateSchema(config["schema"], if_not_exists=True))

    # Import only the configured layers. Scope and overwrite options constrain
    # the operation to the intended targets and permit replacing existing data.
    utils.import_layers(
        str(config["file"]),
        config["layers"],
        config["schema"],
        infdb,
        prefix=config["prefix"],
        layer_names=config["layers"],
        scope=True,
        overwrite=True,
    )


def _cleanup_all(infdb, config, state):
    """Remove imported tables, recovery metadata, work files, and download artifacts."""
    # Drop the configured database targets first.
    _clean_database_target(infdb, config)

    # Reset recorded stage history and remove its state file.
    state.reset(remove_file=True)

    # Delete the working directory, including saved selection metadata.
    if config["work"].exists():
        shutil.rmtree(config["work"])

    # Remove the downloaded file and any known temporary or sidecar files.
    # Missing artifacts are allowed so cleanup can run repeatedly.
    for suffix in ("", ".part", ".download.json", ".download.json.tmp"):
        Path(str(config["file"]) + suffix).unlink(missing_ok=True)


def load(infdb: InfDB) -> bool:
    """Run RESUME, OVERWRITE, or CLEAN for the configured GeoPackage."""
    # An inactive loader is a successful no-op.
    if not utils.if_active(NAME, infdb):
        return True

    # Resolve configuration and determine the requested import mode.
    config = _get_config(infdb)
    options = utils.get_import_options(infdb, NAME)

    # Ensure the base and working directories are available before state handling.
    config["base"].mkdir(parents=True, exist_ok=True)
    _setup(config)

    # Load persisted stage information to support recovery after interrupted runs.
    state = ImportState(path=config["state_file"], loader=NAME)

    # CLEAN removes database and filesystem artifacts; OVERWRITE performs
    # the same cleanup before starting a fresh import.
    if options.mode in (ImportMode.CLEAN, ImportMode.OVERWRITE):
        _cleanup_all(infdb, config, state)

        # CLEAN stops after cleanup without downloading or importing anything.
        if options.mode == ImportMode.CLEAN:
            return True

        # Recreate the work directory and initialize fresh recovery state.
        _setup(config)
        state = ImportState(path=config["state_file"], loader=NAME)

    # Prevent resuming an import with changed source or destination settings.
    _check_selection(config, state)

    # Execute the import pipeline in order. Only DOWNLOAD is marked resumable;
    # later stages are rerun according to the shared stage-management logic.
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

    # Log completion only after every configured stage has succeeded.
    infdb.get_worker_logger().info(
        "Wärmeatlas Hessen Bensheim data loaded successfully"
    )
    return True
