"""KWP NRW Oberhausen: resumable ZIP download and restartable shapefile import."""

import json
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


# Loader name used to locate configuration and import options.
# Also identifies the persisted import state for this dataset.
NAME = "kwp-nrw-oberhausen"
LOADER_NAME = NAME


def _identifier(value, label: str) -> str:
    """Validate an identifier before using it as a database name."""
    # Convert the value to a string so the validation operates consistently.
    value = str(value)

    # Allow only letters, digits, and underscores to avoid unsafe identifiers.
    if not re.fullmatch(r"[A-Za-z0-9_]+", value):
        raise ValueError(f"Invalid {label}: {value!r}")

    return value


def _get_config(infdb: InfDB) -> dict:
    """Resolve source layers, target tables, paths, and database settings."""
    # Build the configuration path for this loader:
    # <tool_name>.sources.kwp-nrw-oberhausen
    source = [infdb.get_toolname(), "sources", NAME]

    # Read configured layer selectors and normalize a single string to a list.
    layers = infdb.get_config_value(source + ["layer"]) or []
    if isinstance(layers, str):
        layers = [layers]

    # At least one non-empty layer selector is required.
    if not layers or any(not isinstance(layer, str) or not layer for layer in layers):
        raise ValueError("Oberhausen requires non-empty layer selectors")

    # Duplicate selectors could resolve to the same source shapefile or target table.
    if len(set(layers)) != len(layers):
        raise ValueError("Duplicate Oberhausen layer selectors")

    # Read the optional prefix and derive the PostgreSQL target names.
    # Match GDAL PostgreSQL's default laundering for these configured names:
    # lowercase names and replace hyphens and hash characters with underscores.
    prefix = str(infdb.get_config_value(source + ["prefix"]) or "")
    tables = [(f"{prefix}_{layer}" if prefix else layer).lower().replace("-", "_").replace("#", "_") for layer in layers]

    # Validate each normalized target name before database operations.
    for table in tables:
        _identifier(table, "target table")

    # Reject names that collide after normalization or exceed PostgreSQL's
    # 63-byte identifier limit.
    if len(set(tables)) != len(tables) or any(len(table.encode()) > 63 for table in tables):
        raise ValueError("Oberhausen target names collide or exceed 63 bytes")

    # Resolve the target schema and the configured ZIP/extraction base directories.
    schema = _identifier(infdb.get_config_value(source + ["schema"]), "schema")
    zip_base = Path(infdb.get_config_path(source + ["path", "zip"], type="loader"))
    unzip_base = Path(infdb.get_config_path(source + ["path", "unzip"], type="loader"))

    # This loader uses dedicated working directories rather than per-dataset subdirectories.
    work = zip_base / "oberhausen_downloads"
    extracted = unzip_base / "oberhausen_extracted"

    # Prevent overlapping download and extraction directories.
    # This avoids cleanup operations accidentally deleting the other directory's contents.
    if work.resolve() == extracted.resolve() or work.resolve().is_relative_to(extracted.resolve()) or extracted.resolve().is_relative_to(work.resolve()):
        raise ValueError("Oberhausen working directories must not overlap")

    # Return a single configuration object shared by all lifecycle stages.
    return {
        "key": NAME, "work": work, "archive": work / "source.zip",
        "extracted": extracted, "state_file": work / "import_state.json",
        "selection_file": work / "selection.json",
        # Source URL from the existing loader configuration.
        "url": infdb.get_config_value(source + ["url"]),
        "layers": list(layers), "tables": tables, "schema": schema,
        # Database coordinate reference system, when configured.
        "epsg": (infdb.get_db_parameters_dict() or {}).get("epsg"),
    }


def _setup(config: dict) -> None:
    """Create the working directory if it does not already exist."""
    # exist_ok=True allows this stage to run safely during a resumed import.
    config["work"].mkdir(parents=True, exist_ok=True)


def _check_selection(config: dict, state: ImportState) -> None:
    """Ensure the persisted import state still matches the configured source and targets."""
    # Store the settings that determine which source data and target tables
    # belong to this import state.
    selection = {key: config[key] for key in ("url", "layers", "tables", "schema", "epsg")}
    path = config["selection_file"]

    if path.exists():
        # Do not reuse existing progress if the source, layers, or database targets changed.
        if json.loads(path.read_text(encoding="utf-8")) != selection:
            raise ValueError("Dataset configuration changed; clean the old configuration before changing targets, then use OVERWRITE")
    else:
        # If stages already exist, the missing selection file makes it unsafe
        # to assume that the current configuration matches the previous import.
        if state.state.get("stages"):
            raise ValueError("Dataset selection file is missing; use OVERWRITE")

        # Write the selection to a temporary file, then atomically replace the
        # destination to avoid leaving a partially written selection file.
        temporary = path.with_suffix(".json.tmp")
        temporary.write_text(json.dumps(selection, indent=2), encoding="utf-8")
        temporary.replace(path)


def _download(infdb: InfDB, config: dict) -> None:
    """Download the source ZIP and verify that the resulting file is non-empty."""
    # Download directly to the configured archive path.
    # destination_is_file=True tells the helper that the destination is a file,
    # rather than a directory.
    utils.download_files([config["url"]], str(config["archive"]), infdb, destination_is_file=True)

    # Fail the DOWNLOAD stage if the expected archive is missing or empty.
    if not config["archive"].is_file() or config["archive"].stat().st_size == 0:
        raise IOError(f"Missing or empty ZIP for {config['key']}")


def _shapefiles(config: dict) -> list[Path]:
    """Find exactly one valid shapefile for each configured layer selector."""
    # Search recursively through the extraction tree for .shp files.
    # Sorting makes candidate processing deterministic.
    candidates = sorted(path for path in config["extracted"].rglob("*")
                        if path.is_file() and path.suffix.lower() == ".shp")

    # Collect the validated shapefile path corresponding to each configured selector.
    selected = []
    for layer in config["layers"]:
        # Preserve case-sensitive substring matching, but match against the filename
        # stem rather than parent directory names.
        # Require exactly one match so the loader never selects a file arbitrarily.
        matches = [path for path in candidates if layer in path.stem]
        if len(matches) != 1:
            raise ValueError(f"Oberhausen selector {layer!r} matched {len(matches)} shapefiles; expected one")

        path = matches[0]

        # Index files in the same directory by lowercase filename so required
        # components can be checked without depending on filename case.
        siblings = {p.name.lower(): p for p in path.parent.iterdir() if p.is_file()}

        # A usable shapefile requires its geometry, index, attribute table,
        # and projection files. Each component must exist and be non-empty.
        for extension in (".shp", ".shx", ".dbf", ".prj"):
            component = siblings.get((path.stem + extension).lower())
            if component is None or component.stat().st_size == 0:
                raise ValueError(f"Missing/empty shapefile component: {path.stem}{extension}")

        # Add the shapefile only after all required components have been validated.
        selected.append(path)

    # Different selectors must not resolve to the same source shapefile.
    if len(set(selected)) != len(selected):
        raise ValueError("Multiple Oberhausen selectors matched the same shapefile")

    return selected


def _cleanup_modify(config: dict) -> None:
    """Remove extracted files so a subsequent extraction starts from a clean directory."""
    # The extraction directory is owned by this loader's MODIFY stage.
    if config["extracted"].exists():
        shutil.rmtree(config["extracted"])


def _modify(config: dict) -> None:
    """Safely extract the downloaded ZIP and validate the shapefiles."""
    # Never reuse a partially extracted shapefile set.
    # Unlike utils.unzip(), ZIP errors propagate and cannot mark this stage completed.
    _cleanup_modify(config)

    # Recreate the extraction root from scratch.
    root = config["extracted"]
    root.mkdir(parents=True, exist_ok=True)

    with ZipFile(config["archive"]) as archive:
        # Validate every ZIP entry before extracting files.
        # Resolving the destination and checking that it remains inside the
        # extraction root prevents path-traversal entries from escaping the directory.
        for member in archive.infolist():
            target = (root / member.filename).resolve()

            # Reject paths outside the extraction root and symbolic-link entries.
            if not target.is_relative_to(root.resolve()) or stat.S_ISLNK(member.external_attr >> 16):
                raise ValueError(f"Unsafe ZIP member: {member.filename}")

        # Verify member CRC values before extraction to detect corrupted ZIP contents.
        bad_member = archive.testzip()
        if bad_member is not None:
            raise ValueError(f"ZIP CRC check failed: {bad_member}")

        # Extract only after the archive passes the path-safety and integrity checks.
        archive.extractall(root)

    # Confirm that each configured selector resolves to a valid shapefile
    # with all required sidecar components.
    _shapefiles(config)


def _clean_database_target(infdb: InfDB, config: dict) -> None:
    """Drop the configured target tables from the destination schema."""
    # Associate SQLAlchemy table definitions with the configured target schema.
    metadata = MetaData(schema=config["schema"])

    # Execute all table drops in one database transaction.
    # checkfirst=True prevents errors when a target table does not yet exist.
    with infdb.get_db_engine().begin() as connection:
        for name in config["tables"]:
            Table(name, metadata).drop(connection, checkfirst=True)


def _import(infdb: InfDB, config: dict) -> None:
    """Validate all shapefiles, then replace and import the configured target tables."""
    # Resolve and validate the source shapefile paths before modifying the database.
    paths = _shapefiles(config)

    # Validate every input with GDAL before any target cleanup.
    # This reduces the risk of deleting existing tables when a source shapefile
    # cannot be opened or inspected.
    for path in paths:
        if utils.do_cmd(infdb, ["ogrinfo", "-ro", "-so", str(path), path.stem]) != 0:
            raise RuntimeError(f"Cannot read Oberhausen shapefile: {path}")

    # Remove the existing target tables only after all input files pass validation.
    _clean_database_target(infdb, config)

    # Ensure that the target schema exists before importing replacement tables.
    with infdb.get_db_engine().begin() as connection:
        connection.execute(CreateSchema(config["schema"], if_not_exists=True))

    # Import each shapefile separately and map it to its configured target name.
    # Per-layer calls make overwrite behavior explicit for every table.
    for path, target in zip(paths, config["tables"], strict=True):
        utils.import_layers(str(path), [path.stem], config["schema"], infdb,
                            prefix="", layer_names=[target], scope=True, overwrite=True)


def _clean_all(infdb: InfDB, config: dict, state: ImportState) -> None:
    """Remove the dataset's database tables, extracted files, import state, and work directory."""
    # Drop only the tables registered as targets for this loader.
    _clean_database_target(infdb, config)

    # Remove the extracted shapefiles and their sidecar files.
    _cleanup_modify(config)

    # Reset stage progress and remove the persisted state file.
    state.reset(remove_file=True)

    # This directory is owned by the loader and can contain the ZIP,
    # HTTP sidecar files, selection metadata, and other download artifacts.
    if config["work"].exists():
        shutil.rmtree(config["work"])


def load(infdb: InfDB) -> bool:
    """RESUME / OVERWRITE / CLEAN, using the existing YAML keys.

    SETUP prepares local state; DOWNLOAD resumes ZIP bytes; MODIFY validates
    and extracts shapefiles; IMPORT replaces all configured target tables.
    An interrupted import restarts as a whole, without duplicate appends.
    """
    # Skip processing when the loader is inactive.
    if not utils.if_active(NAME, infdb):
        return True

    # Resolve the current dataset configuration and import mode.
    config = _get_config(infdb)
    options = utils.get_import_options(infdb, NAME)

    # Ensure the work directory exists before initializing persistent stage state.
    _setup(config)
    state = ImportState(path=config["state_file"], loader=NAME)

    # CLEAN removes the existing outputs and state, then exits.
    # OVERWRITE performs the same cleanup before beginning a fresh import.
    if options.mode in (ImportMode.CLEAN, ImportMode.OVERWRITE):
        _clean_all(infdb, config, state)
        if options.mode == ImportMode.CLEAN:
            return True

        # Recreate the work directory and initialize fresh state after cleanup.
        _setup(config)
        state = ImportState(path=config["state_file"], loader=NAME)

    # Prevent saved progress from being reused with changed source or target settings.
    _check_selection(config, state)

    # Execute the dataset lifecycle in order:
    # SETUP -> DOWNLOAD -> MODIFY -> IMPORT.
    # DOWNLOAD is resumable; MODIFY and IMPORT restart rather than continuing
    # from potentially incomplete extracted or database contents.
    for stage, fn, cleanup, resumable in (
        (ImportStage.SETUP, lambda: _setup(config), None, False),
        (ImportStage.DOWNLOAD, lambda: _download(infdb, config), None, True),
        (ImportStage.MODIFY, lambda: _modify(config), lambda: _cleanup_modify(config), False),
        (ImportStage.IMPORT, lambda: _import(infdb, config), None, False),
    ):
        # The shared executor records stage progress and handles failures according
        # to each stage's resumability and cleanup configuration.
        utils.execute_stage(stage=stage, state=state, options=options, infdb=infdb,
                            fn=fn, cleanup_fn=cleanup, resumable=resumable)

    # Record successful completion after all configured stages have finished.
    infdb.get_worker_logger().info("KWP NRW Oberhausen data loaded successfully.")

    return True
