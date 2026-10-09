"""KWP NRW: independent staged lifecycle for each configured geodatabase."""

import json
import multiprocessing as mp
import subprocess
import re
import shutil
import stat
from pathlib import Path
from zipfile import ZipFile

from pyinfdb import InfDB
from sqlalchemy import MetaData, Table
from sqlalchemy.schema import CreateSchema

from . import utils
from .import_state import ImportMode, ImportStage, ImportState


# Identifier used to locate this loader's configuration and import options.
LOADER_NAME = "kwp-nrw"

# Configuration file passed to each multiprocessing worker when creating its
# own InfDB instance.
WORKER_CONFIG_PATH = Path("../configs/config-infdb-import.yml")


def _identifier(value, label: str) -> str:
    """Validate a database-related identifier against a conservative character set."""
    # Normalize the input to a string before validating it.
    value = str(value)

    # Allow only letters, digits, and underscores to prevent unsafe SQL identifiers.
    if not re.fullmatch(r"[A-Za-z0-9_]+", value):
        raise ValueError(f"Invalid {label}: {value!r}")

    return value


def _get_config(infdb: InfDB, dataset: dict) -> dict:
    """Resolve paths, source layers, target tables, and database settings for one dataset."""
    # Build the configuration path for this loader:
    # <tool_name>.sources.kwp-nrw
    source = [infdb.get_toolname(), "sources", LOADER_NAME]

    # The table name identifies the dataset's working directory and import state.
    key = _identifier(dataset["table_name"], "dataset table_name")

    # Accept either one layer name or a list of layer names in the configuration.
    layers = dataset.get("layer") or []
    if isinstance(layers, str):
        layers = [layers]

    # Every dataset must specify at least one non-empty source layer.
    if not layers or any(not isinstance(layer, str) or not layer for layer in layers):
        raise ValueError("KWP NRW requires non-empty source layers")

    # Duplicate layer names could cause duplicate target names and redundant imports.
    if len(set(layers)) != len(layers):
        raise ValueError("Duplicate KWP NRW source layers")

    # When multiple layers are configured, append each layer name to the dataset key.
    # A single-layer dataset retains the dataset key as its initial target name.
    names = [f"{key}_{layer}" if len(layers) > 1 else key for layer in layers]

    # Preserve the original suffix removal.
    # GDAL's PostgreSQL driver defaults to lowercase name laundering, so use the
    # resulting physical names consistently for imports and cleanup.
    names = [name.replace("_Energietraeger_OpenData", "").lower() for name in names]

    # Validate the resulting layer names before using them in database operations.
    for name in names:
        _identifier(name, "target layer")

    # Read and validate the optional target-table prefix.
    prefix = str(infdb.get_config_value(source + ["prefix"]) or "")
    if prefix:
        _identifier(prefix, "prefix")

    # Resolve the target schema from the loader configuration.
    schema = _identifier(infdb.get_config_value(source + ["schema"]), "schema")

    # Apply the prefix when configured, and normalize all target names to lowercase.
    tables = [(f"{prefix}_{name}" if prefix else name).lower() for name in names]

    # PostgreSQL identifiers are limited to 63 bytes. Also reject collisions that
    # could arise after normalization or suffix removal.
    if len(set(tables)) != len(tables) or any(len(name.encode()) > 63 for name in tables):
        raise ValueError("KWP NRW target names collide or exceed 63 bytes")

    # Resolve the base directories for downloaded ZIP files and extracted content.
    zip_base = Path(infdb.get_config_path(source + ["path", "zip"], type="loader"))
    unzip_base = Path(infdb.get_config_path(source + ["path", "unzip"], type="loader"))

    # Give each dataset its own download and extraction directories.
    work = zip_base / LOADER_NAME / key
    extracted = unzip_base / LOADER_NAME / key

    # If both paths resolve to the same location, keep downloads and extraction
    # separate by placing the extracted files in a child directory.
    if work.resolve() == extracted.resolve():
        extracted = work / "extracted"

    # Otherwise, reject nested or overlapping paths to prevent cleanup operations
    # from accidentally deleting downloaded files or unrelated extracted content.
    elif work.resolve().is_relative_to(extracted.resolve()) or extracted.resolve().is_relative_to(work.resolve()):
        raise ValueError("KWP NRW download/extraction paths must not overlap")

    # Return all resolved settings in one dictionary so each stage uses the same
    # dataset-specific configuration.
    return {
        "key": key, "work": work, "archive": work / "source.zip",
        "extracted": extracted, "state_file": work / "import_state.json",
        "selection_file": work / "selection.json", "url": dataset["url"],
        "layers": list(layers), "layer_names": names, "tables": tables,
        "schema": schema, "prefix": prefix.lower(),
        # Use the configured database EPSG value when available.
        "epsg": (infdb.get_db_parameters_dict() or {}).get("epsg"),
    }


def _setup(config: dict) -> None:
    """Create the dataset's working directory if it does not already exist."""
    # exist_ok=True makes this safe to call when resuming an existing import.
    config["work"].mkdir(parents=True, exist_ok=True)


def _check_selection(config: dict, state: ImportState) -> None:
    """Ensure a dataset's persisted selection still matches its current configuration."""
    # These values determine which source data and database targets belong to
    # this import state. A change requires an explicit overwrite/reset.
    selection = {key: config[key] for key in ("url", "layers", "tables", "schema", "epsg")}
    path = config["selection_file"]

    if path.exists():
        # Prevent an existing state file from being reused with different targets
        # or a different source selection.
        if json.loads(path.read_text(encoding="utf-8")) != selection:
            raise ValueError("Dataset configuration changed; clean the old configuration before changing targets, then use OVERWRITE")
    else:
        # A missing selection file is safe only if no import stages have been recorded.
        if state.state.get("stages"):
            raise ValueError("Dataset selection file is missing; use OVERWRITE")

        # Write to a temporary file first, then replace the destination so readers
        # do not see a partially written selection file.
        temporary = path.with_suffix(".json.tmp")
        temporary.write_text(json.dumps(selection, indent=2), encoding="utf-8")
        temporary.replace(path)


def _download(infdb: InfDB, config: dict) -> None:
    """Download the source ZIP and verify that a non-empty archive exists."""
    # Download directly to the dataset-specific archive path.
    utils.download_files([config["url"]], str(config["archive"]), infdb, destination_is_file=True)

    # Treat missing or empty downloads as failures rather than continuing to extraction.
    if not config["archive"].is_file() or config["archive"].stat().st_size == 0:
        raise IOError(f"Missing or empty ZIP for {config['key']}")


def _gdb_path(config: dict) -> Path:
    """Locate and validate the single file-geodatabase directory in the extraction tree."""
    # Search recursively because the ZIP may contain one or more enclosing directories.
    # Sorting makes the candidate order deterministic.
    matches = sorted(path for path in config["extracted"].rglob("*")
                     if path.is_dir() and path.suffix.lower() == ".gdb")

    # Each configured dataset is expected to contain exactly one geodatabase.
    if len(matches) != 1:
        raise ValueError(f"{config['key']}: expected exactly one .gdb directory, found {len(matches)}")

    # An empty .gdb directory is not a usable source dataset.
    if not any(matches[0].iterdir()):
        raise ValueError(f"Empty geodatabase: {matches[0]}")

    return matches[0]


def _cleanup_modify(config: dict) -> None:
    """Remove the extracted source tree so the next extraction starts cleanly."""
    # The extracted directory is owned by this dataset's MODIFY stage.
    if config["extracted"].exists():
        shutil.rmtree(config["extracted"])


def _modify(config: dict) -> None:
    """Safely extract the ZIP and verify the resulting geodatabase."""
    # Never reuse a partially extracted geodatabase.
    # Unlike utils.unzip(), ZIP errors propagate and cannot mark this stage completed.
    _cleanup_modify(config)

    # Recreate the extraction root from scratch.
    root = config["extracted"]
    root.mkdir(parents=True, exist_ok=True)

    with ZipFile(config["archive"]) as archive:
        # Validate every member before extracting anything.
        # Resolving each destination and checking containment prevents ZIP path
        # traversal entries from writing outside the extraction directory.
        for member in archive.infolist():
            target = (root / member.filename).resolve()

            # Reject paths that escape the extraction root and symbolic-link entries.
            if not target.is_relative_to(root.resolve()) or stat.S_ISLNK(member.external_attr >> 16):
                raise ValueError(f"Unsafe ZIP member: {member.filename}")

        # Check member CRC values before extraction to detect corrupted ZIP contents.
        bad_member = archive.testzip()
        if bad_member is not None:
            raise ValueError(f"ZIP CRC check failed: {bad_member}")

        # Extract only after the archive has passed the safety and integrity checks.
        archive.extractall(root)

    # Confirm that extraction produced exactly one usable geodatabase.
    _gdb_path(config)


def _clean_database_target(infdb: InfDB, config: dict) -> None:
    """Drop this dataset's target tables without affecting unrelated tables."""
    # Bind SQLAlchemy metadata to the configured target schema.
    metadata = MetaData(schema=config["schema"])

    # Use a transaction so the table cleanup is performed within one database
    # transaction. checkfirst=True avoids errors when a target table is absent.
    with infdb.get_db_engine().begin() as connection:
        for name in config["tables"]:
            Table(name, metadata).drop(connection, checkfirst=True)


def _import(infdb: InfDB, config: dict) -> None:
    """Validate all source layers, then replace and import their target tables."""
    # Locate the geodatabase again so the IMPORT stage does not rely on a stale path.
    gdb = _gdb_path(config)

    # Check readability of every configured source layer before deleting target tables.
    # This first pass uses the shared command helper and fails immediately on errors.
    for layer in config["layers"]:
        if utils.do_cmd(infdb, ["ogrinfo", "-ro", "-so", str(gdb), layer]) != 0:
            raise RuntimeError(f"Cannot read KWP NRW layer {layer!r} in {gdb}")

    # Run a second validation pass that captures command output for detailed logging.
    # This preserves diagnostic output if ogrinfo reports a failure.
    for layer in config["layers"]:
        result = subprocess.run(
            ["ogrinfo", "-ro", "-so", str(gdb), layer],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            check=False,
        )

        if result.returncode != 0:
            # Record ogrinfo's output to help diagnose missing or unreadable layers.
            infdb.get_worker_logger().error(
                "ogrinfo validation failed for layer %r in %s:\n%s",
                layer,
                gdb,
                result.stdout.strip(),
            )
            raise RuntimeError(
                f"Cannot read KWP NRW layer {layer!r} in {gdb}"
            )

    # Only remove existing target tables after all configured layers pass validation.
    _clean_database_target(infdb, config)

    # Ensure the target schema exists before importing the replacement tables.
    with infdb.get_db_engine().begin() as connection:
        connection.execute(CreateSchema(config["schema"], if_not_exists=True))

    # The shared helper applies overwrite only to its first layer when given
    # multiple layers at once. Import each layer separately so overwrite behavior
    # is explicit and consistent for every target table.
    for layer, target in zip(config["layers"], config["tables"], strict=True):
        utils.import_layers(str(gdb), [layer], config["schema"], infdb,
                            prefix="", layer_names=[target], scope=True, overwrite=True)


def _clean_all(infdb: InfDB, config: dict, state: ImportState) -> None:
    """Remove a dataset's database tables, extracted files, import state, and work directory."""
    # Drop only the tables registered as targets for this dataset.
    _clean_database_target(infdb, config)

    # Remove the extracted geodatabase, if present.
    _cleanup_modify(config)

    # Reset the stage state and remove its persisted state file.
    state.reset(remove_file=True)

    # This directory is owned by this dataset and may contain the ZIP,
    # HTTP sidecar files, selection metadata, and other download artifacts.
    if config["work"].exists():
        shutil.rmtree(config["work"])


def _run_dataset(infdb: InfDB, dataset: dict) -> bool:
    """Execute the configured import stages for one dataset."""
    # Resolve the dataset's paths, source layers, and database targets.
    config = _get_config(infdb, dataset)

    # Read the loader's import mode and related execution options.
    options = utils.get_import_options(infdb, LOADER_NAME)

    # Ensure the dataset working directory exists before initializing import state.
    _setup(config)
    state = ImportState(path=config["state_file"], loader=f"{LOADER_NAME}:{config['key']}")

    # CLEAN removes this dataset's outputs and state, then stops without importing.
    # OVERWRITE performs the same cleanup but continues with a fresh import lifecycle.
    if options.mode in (ImportMode.CLEAN, ImportMode.OVERWRITE):
        _clean_all(infdb, config, state)
        if options.mode == ImportMode.CLEAN:
            return True

        # Recreate the work directory and initialize a fresh state after cleanup.
        _setup(config)
        state = ImportState(path=config["state_file"], loader=f"{LOADER_NAME}:{config['key']}")

    # Confirm that a saved import state still refers to the same dataset selection.
    _check_selection(config, state)

    # Define the ordered lifecycle for this dataset:
    # SETUP -> DOWNLOAD -> MODIFY -> IMPORT.
    # Each stage is delegated to the shared executor, which manages stage state,
    # resume behavior, and optional cleanup after a failed stage.
    for stage, fn, cleanup, resumable in (
        (ImportStage.SETUP, lambda: _setup(config), None, False),
        (ImportStage.DOWNLOAD, lambda: _download(infdb, config), None, True),
        (ImportStage.MODIFY, lambda: _modify(config), lambda: _cleanup_modify(config), False),
        (ImportStage.IMPORT, lambda: _import(infdb, config), None, False),
    ):
        utils.execute_stage(stage=stage, state=state, options=options, infdb=infdb,
                            fn=fn, cleanup_fn=cleanup, resumable=resumable)

    # A successful return indicates that every required stage completed.
    return True


def process_dataset(dataset: dict, tool_name: str) -> bool:
    """Create and close a worker's own InfDB instance; report failures to the parent."""
    # Preserve the multiprocessing process name so it can be restored when finished.
    process = mp.current_process()
    original_name = process.name

    # Use the configured dataset name for clearer worker logs, falling back to its key.
    dataset_name = dataset.get("name") or dataset["table_name"]
    process.name = f"KWP-NRW-{dataset_name}"

    # Initialize to None so exception handling can distinguish setup failures from
    # errors that occur after the InfDB instance has been created.
    infdb = None
    try:
        # Each worker creates its own database/configuration object rather than
        # sharing the parent's InfDB instance across processes.
        infdb = InfDB(tool_name=tool_name, config_path=str(WORKER_CONFIG_PATH))

        # Inactive datasets are treated as successful no-ops.
        if dataset.get("status") != "active":
            return True

        # Run this dataset's independent staged import lifecycle.
        return _run_dataset(infdb, dataset)

    except Exception:
        # Log the full exception traceback and return False so the parent process
        # can aggregate failures across all selected datasets.
        if infdb is not None:
            infdb.get_worker_logger().exception("KWP NRW dataset failed: %s", dataset.get("name"))
        else:
            # If InfDB initialization failed, use the standard module logger.
            import logging
            logging.getLogger(__name__).exception("Could not initialize KWP NRW worker")
        return False

    finally:
        # Stop the worker logger and restore the original process name.
        # Suppress cleanup errors so they do not mask the dataset's actual result.
        if infdb is not None:
            try:
                infdb.stop_logger()
                process.name = original_name
            except Exception:
                pass


def load(infdb: InfDB) -> bool:
    """Run active datasets with RESUME, OVERWRITE or CLEAN; no new YAML keys.

    Every dataset owns SETUP/DOWNLOAD/MODIFY/IMPORT progress. CLEAN respects
    the loader and dataset activation flags. Imports restart as a whole dataset.
    """
    # If the loader itself is inactive, skip all dataset processing.
    if not utils.if_active(LOADER_NAME, infdb):
        return True

    # Read the loader's configuration and select only explicitly active datasets.
    log = infdb.get_worker_logger()
    source = [infdb.get_toolname(), "sources", LOADER_NAME]
    datasets = infdb.get_config_value(source + ["datasets"]) or []
    selected = [dataset for dataset in datasets if dataset.get("status") == "active"]

    # Nothing needs to be imported when no datasets are active.
    if not selected:
        log.info("No active KWP NRW datasets.")
        return True

    # Resolve import options once in the parent process for logging and lifecycle setup.
    options = utils.get_import_options(infdb, LOADER_NAME)

    # Track dataset keys and database targets to detect conflicts before starting workers.
    keys, targets = set(), set()

    for dataset in selected:
        # Resolve each dataset's configuration to determine its state directory and tables.
        config = _get_config(infdb, dataset)
        target_names = {(config["schema"], name) for name in config["tables"]}

        # Distinct datasets must not share state directories or target database tables.
        if config["key"] in keys or targets.intersection(target_names):
            raise ValueError("Active KWP NRW datasets share a state directory or database table")

        keys.add(config["key"])
        targets.update(target_names)

    # Workers need access to the configured InfDB YAML file.
    if not WORKER_CONFIG_PATH.is_file():
        raise FileNotFoundError(f"Worker config not found: {WORKER_CONFIG_PATH}")

    # Do not create more worker processes than there are active datasets.
    # Ensure at least one worker is requested.
    processes = max(1, min(int(utils.get_number_processes(infdb)), len(selected)))

    # Distribute datasets across worker processes. Each worker initializes and
    # closes its own InfDB instance through process_dataset().
    with mp.Pool(processes=processes) as pool:
        results = pool.starmap(process_dataset, [(dataset, infdb.get_toolname()) for dataset in selected])

    # Pair each dataset with its worker result and collect unsuccessful imports.
    failed = [dataset.get("name", dataset["table_name"]) for dataset, ok in zip(selected, results, strict=True) if not ok]

    # Report all failed datasets together instead of hiding failures behind a
    # successful result from another worker.
    if failed:
        raise RuntimeError(f"KWP NRW datasets failed: {', '.join(failed)}")

    # Log successful completion with the configured import mode.
    log.info("KWP NRW datasets completed in mode '%s'.", options.mode)

    return True
