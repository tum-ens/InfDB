"""Tabula loader using the shared staged import lifecycle."""

import json
from pathlib import Path

import pandas as pd
from pyinfdb import InfDB
from sqlalchemy.schema import CreateSchema
from sqlalchemy import MetaData, Table

from . import utils
from .import_state import ImportMode, ImportStage, ImportState


# Loader identifier used to resolve configuration, check activation,
# and associate persisted import progress with this data source.
LOADER_NAME = "tabula"

# Use a consistent encoding for downloaded JSON and generated CSV files.
FILE_ENCODING = "utf-8"

# Database tables and intermediate CSV files owned by this loader.
TABLES = ("type_elements", "layers", "materials")

# Explicit column definitions keep the generated DataFrames consistent,
# including when a source contains no rows for a particular table.
ELEMENT_COLUMNS = (
    "element_id", "element_name", "construction_data", "inner_radiation",
    "inner_convection", "outer_radiation", "outer_convection", "start_year", "end_year",
)
LAYER_COLUMNS = ("element_id", "material_id", "layer_index", "material_name", "thickness")


def _get_config(infdb: InfDB) -> dict:
    """Resolve Tabula-specific configuration."""
    source = [infdb.get_toolname(), "sources", LOADER_NAME]

    # The base directory contains the loader's intermediate files and state.
    base_path = Path(infdb.get_config_path(source + ["path", "base"], type="loader"))

    # Accept either a single URL or a list of URLs in the configuration.
    urls = infdb.get_config_value(source + ["url"])
    if isinstance(urls, str):
        urls = [urls]

    # Without a source URL, the download stage cannot produce the required
    # JSON inputs, so fail early with a configuration-specific error.
    if not urls:
        raise ValueError("Tabula requires at least one source URL")

    return {
        "base_path": base_path,

        # Keep downloaded files in a dedicated directory so download cleanup
        # cannot accidentally remove unrelated files in the shared base path.
        "download_path": base_path / "tabula_downloads",

        # Store progress separately from other loaders that might share
        # the same base directory.
        "state_file": base_path / "tabula_import_state.json",

        "urls": urls,
        "schema": infdb.get_config_value(source + ["schema"]),
        "prefix": infdb.get_config_value(source + ["prefix"]),
    }


def _setup(config: dict) -> None:
    """Create the directory used for downloaded source files."""
    config["download_path"].mkdir(parents=True, exist_ok=True)


def _read_sources(infdb: InfDB, config: dict) -> tuple[dict, dict]:
    """Read and validate the two JSON files required by the loader."""
    sources = []

    # These source files provide building-element definitions and material
    # templates. Both must exist before transformation or import can proceed.
    for filename in (
        "TypeElements_TABULA_DE.json",
        "MaterialTemplates.json",
    ):
        path = config["download_path"] / filename

        if not path.is_file():
            raise FileNotFoundError(
                f"Missing Tabula source file: {path}"
            )

        # Parse JSON using the expected text encoding.
        with path.open(encoding=FILE_ENCODING) as stream:
            data = json.load(stream)

        # The transformation expects a non-empty object whose values are themselves objects.
        if not isinstance(data, dict) or not data:
            raise ValueError(
                f"Tabula source must be a non-empty JSON object: {path}"
            )

        # Report malformed entries explicitly.
        invalid = [
            (key, type(value).__name__)
            for key, value in data.items()
            if not isinstance(value, dict)
        ]

        if invalid:
            raise ValueError(
                f"Invalid Tabula source {path}: "
                f"non-dictionary entries: {invalid[:10]}"
            )

        sources.append(data)

    # Return the element definitions first and the material templates second.
    return sources[0], sources[1]


def _download(infdb: InfDB, config: dict) -> None:
    """Download and validate the source JSON files."""
    # The downloader's existing-file shortcut does not guarantee that a
    # previous partial download can be safely resumed. Start from a clean
    # directory and validate the downloaded files before marking this stage
    # as successful.
    _cleanup_download(config)
    _setup(config)

    utils.download_files(config["urls"], str(config["download_path"]), infdb)

    # A successful downloader call is not enough: confirm that the required
    # files exist and contain valid JSON with the expected structure.
    _read_sources(infdb, config)


def _cleanup_download(config: dict) -> None:
    """Remove the downloaded files owned by this loader."""
    import shutil

    # This directory is dedicated to Tabula downloads, so it can be removed
    # without deleting unrelated files from the base directory.
    if config["download_path"].exists():
        shutil.rmtree(config["download_path"])


def _frames(infdb: InfDB, config: dict) -> dict[str, pd.DataFrame]:
    """Transform source JSON into the three database table DataFrames."""
    # Re-read the original JSON sources rather than relying on intermediate
    # CSV inference, which can change identifiers and missing-value types.
    type_elements, materials = _read_sources(infdb, config)

    # Convert material-template entries into rows and promote the source
    # dictionary key to an explicit material_id column.
    df_materials = pd.DataFrame.from_dict(materials, orient="index").reset_index()
    df_materials.rename(columns={"index": "material_id"}, inplace=True)

    elements, layers = [], []

    # Assign each element a numeric ID and extract its fields into a row.
    for element_id, (name, data) in enumerate(type_elements.items()):
        start_year, end_year = None, None

        # Building-age ranges are optional. Populate the year columns only
        # when the source provides a list with at least two entries.
        age = data.get("building_age_group")
        if isinstance(age, list) and len(age) >= 2:
            start_year, end_year = age[0], age[1]

        elements.append({
            "element_id": element_id,
            "element_name": name.split("_")[0],
            "construction_data": data.get("construction_data"),
            "inner_radiation": data.get("inner_radiation"),
            "inner_convection": data.get("inner_convection"),
            "outer_radiation": data.get("outer_radiation"),
            "outer_convection": data.get("outer_convection"),
            "start_year": start_year,
            "end_year": end_year,
        })

        # A building element may consist of multiple layers. Each layer
        # becomes a separate row linked to its parent element and material.
        for layer_index, layer in data["layer"].items():
            layers.append({
                "element_id": element_id,
                "material_id": layer["material"]["material_id"],
                "layer_index": int(layer_index),
                "material_name": layer["material"]["name"],
                "thickness": layer["thickness"],
            })

    # Explicit column lists preserve the expected output schema even if
    # elements or layers produce no rows.
    return {
        "type_elements": pd.DataFrame(elements, columns=ELEMENT_COLUMNS),
        "layers": pd.DataFrame(layers, columns=LAYER_COLUMNS),
        "materials": df_materials,
    }


def _modify(infdb: InfDB, config: dict) -> None:
    """Transform JSON sources and write the intermediate CSV files."""
    # Generate all three DataFrames from the validated source JSON.
    for name, frame in _frames(infdb, config).items():
        path = config["base_path"] / f"{name}.csv"

        # Write to a temporary file first. Replacing the destination only
        # after writing completes prevents a partial CSV from appearing under
        # the final filename if the process is interrupted.
        temporary = path.with_suffix(".csv.tmp")
        frame.to_csv(temporary, index=False, encoding=FILE_ENCODING)
        temporary.replace(path)


def _cleanup_modify(config: dict) -> None:
    """Remove generated CSV files and any incomplete temporary files."""
    # Only delete the three explicitly owned filenames, leaving other files
    # in the shared base directory untouched.
    for name in TABLES:
        for suffix in (".csv", ".csv.tmp"):
            (config["base_path"] / f"{name}{suffix}").unlink(missing_ok=True)


def _clean_database_target(infdb: InfDB, config: dict) -> None:
    """Drop the three tables managed by this loader."""
    # Use SQLAlchemy table objects rather than interpolating schema or table
    # names into raw SQL. This lets SQLAlchemy handle identifier quoting.
    # Drop only the loader-owned tables; the schema itself may be shared.
    metadata = MetaData(schema=config["schema"])
    with infdb.get_db_engine().begin() as connection:
        for name in TABLES:
            Table(f"{config['prefix']}_{name}", metadata).drop(connection, checkfirst=True)


def _import(infdb: InfDB, config: dict) -> None:
    """Load the transformed data into PostgreSQL."""
    # Reconstruct from JSON to preserve source values and avoid CSV type
    # inference changing identifiers (for example, '001') or null values.
    frames = _frames(infdb, config)

    # Use one database transaction for all three tables. If a replacement
    # fails, the transaction rolls back instead of leaving a mixed set of
    # old and new tables.
    with infdb.get_db_engine().begin() as connection:

        # Create the target schema if it does not already exist.
        connection.execute(CreateSchema(config["schema"], if_not_exists=True))

        for name, frame in frames.items():
            # Replace each table using its configured prefix and schema.
            # index=False prevents pandas from creating an extra index column.
            frame.to_sql(
                f"{config['prefix']}_{name}", connection,
                schema=config["schema"], if_exists="replace", index=False,
            )

    # The transaction commits only after all three table replacements succeed.


def _clean_all(infdb: InfDB, config: dict, state: ImportState) -> None:
    """Remove all database and filesystem outputs owned by this loader."""
    # Remove target tables, generated CSVs, downloaded JSON and persisted
    # progress so a subsequent run can start from a clean state.
    _clean_database_target(infdb, config)
    _cleanup_modify(config)
    _cleanup_download(config)
    state.reset(remove_file=True)


def load(infdb: InfDB) -> bool:
    """Run SETUP, DOWNLOAD, MODIFY and IMPORT using the shared stage system.

    CLEAN removes owned outputs and stops; OVERWRITE cleans and runs afresh;
    RESUME skips completed stages.
    Download restart is file-level, not HTTP byte-range resume.
    The dedicated download directory and three CSV names are loader-owned.
    """
    # Respect the shared mechanism for enabling or disabling individual loaders.
    if not utils.if_active(LOADER_NAME, infdb):
        return True

    log = infdb.get_worker_logger()
    config = _get_config(infdb)

    # Ensure the state file's parent directory exists before loading state.
    config["base_path"].mkdir(parents=True, exist_ok=True)

    # Resolve the configured import mode and persisted stage progress.
    options = utils.get_import_options(infdb, LOADER_NAME)
    state = ImportState(path=config["state_file"], loader=LOADER_NAME)

    log.info("Starting Tabula loader with mode '%s'", options.mode)

    # CLEAN removes all loader-owned outputs and exits without importing.
    # OVERWRITE performs the same cleanup, then starts with fresh state.
    if options.mode in (ImportMode.CLEAN, ImportMode.OVERWRITE):
        _clean_all(infdb, config, state)

        if options.mode == ImportMode.CLEAN:
            return True

        # Cleanup removed the persisted state file, so create a fresh state
        # instance for the new import run.
        state = ImportState(path=config["state_file"], loader=LOADER_NAME)

    # Define the loader's lifecycle in order. Each stage delegates execution
    # and progress bookkeeping to the common execute_stage() helper.
    for stage, fn, cleanup in (
        # SETUP creates the dedicated download directory.
        (ImportStage.SETUP, lambda: _setup(config), None),

        # DOWNLOAD obtains the JSON inputs. If retried, delete old downloads
        # before creating a new set.
        (ImportStage.DOWNLOAD, lambda: _download(infdb, config), lambda: _cleanup_download(config)),

        # MODIFY transforms JSON into intermediate CSV outputs. Cleanup removes
        # both completed CSVs and temporary files from an interrupted write.
        (ImportStage.MODIFY, lambda: _modify(infdb, config), lambda: _cleanup_modify(config)),

        # IMPORT replaces all three tables in one transaction. No cleanup
        # callback is needed here because failed transactional changes roll back.
        (ImportStage.IMPORT, lambda: _import(infdb, config), None),
    ):
        utils.execute_stage(
            stage=stage, state=state, options=options, infdb=infdb,
            fn=fn, cleanup_fn=cleanup, resumable=False,
        )

    log.info("Tabula data loaded successfully.")
    return True
