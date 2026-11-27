"""Load Zensus 2011/2022 datasets using an independent staged lifecycle per dataset.

Each dataset maintains its own download files, extracted data, import state,
and database targets so that imports can be managed independently.
"""

from __future__ import annotations

import csv
import json
import multiprocessing as mp
import re
import shutil
import stat
from pathlib import Path
from types import SimpleNamespace
from zipfile import ZipFile
from typing import Any

from pyinfdb import InfDB
from sqlalchemy import MetaData, Table
from sqlalchemy.schema import CreateSchema

from . import utils
from .import_state import ImportStage, ImportState


# Identifier used to locate this loader's configuration and import-state files.
LOADER_NAME = "zensus_2022"

# Configuration path used when creating a separate InfDB instance in each worker.
WORKER_CONFIG_PATH = "../configs/config-infdb-import.yml"

# Zensus 2011 grid data is long-form: each grid cell has one row per
# Merkmal/Auspraegung_Code. These datasets must be pivoted during import.
CENSUS_2011_PIVOTS: dict[str, dict[str, Any]] = {
    "gebaeude_art": {
        "merkmal": "GEBAEUDEART_SYS",
        "codes": {
            "wohngebaeude_ohne_wohnheime": "111",  # Wohngebaeude, >= Haelfte Nutzflaeche Wohnzwecke, ohne Wohnheime
            "wohnheime": "112",  # Wohnheime (Studierende, Arbeiter, ...), eigene Haushaltsfuehrung
            "sonstige_gebaeude_mit_wohnraum": "12",  # < Haelfte Nutzflaeche Wohnzwecke, z.B. ueberwiegend Laeden/Bueros
        },
    },
}


def _identifier(value: Any, label: str) -> str:
    """Validate a value before using it as part of a database object name."""
    # Convert the value to a string so that all identifiers use the same validation.
    value = str(value)

    # Allow only letters, numbers, and underscores to prevent invalid or unsafe names.
    if not re.fullmatch(r"[A-Za-z0-9_]+", value):
        raise ValueError(f"Invalid {label}: {value!r}")

    return value


def _config_bool(infdb: InfDB, key: str, default: bool) -> bool:
    """Read a boolean import option from the loader configuration."""
    # Build the configuration path dynamically for the requested option.
    value = infdb.get_config_value(
        [infdb.get_toolname(), "sources", LOADER_NAME, "import", key]
    )

    # Use the supplied default when the option is not configured.
    if value is None:
        return default

    # Return boolean configuration values directly.
    if isinstance(value, bool):
        return value

    # Support common string representations of enabled boolean values.
    return str(value).strip().lower() in {"true", "1", "yes", "active"}


def _get_options(infdb: InfDB) -> SimpleNamespace:
    """Build the boolean options expected by utils.execute_stage()."""
    # Read import modes directly because the shared ImportState interface uses
    # an enum-based ImportOptions, whereas execute_stage() expects boolean flags.
    clean = _config_bool(infdb, "clean", False)
    overwrite = _config_bool(infdb, "overwrite", False)
    resume = _config_bool(infdb, "resume", True)

    # CLEAN removes the existing dataset, while OVERWRITE resets it before
    # starting a new import. These modes must not be enabled simultaneously.
    if clean and overwrite:
        raise ValueError(
            "Zensus import modes 'clean' and 'overwrite' are mutually exclusive"
        )

    # Provide the attributes expected by execute_stage() without changing
    # the shared import-state implementation.
    return SimpleNamespace(clean=clean, overwrite=overwrite, resume=resume)


def _get_config(infdb: InfDB, dataset: dict) -> dict:
    """Resolve the configuration and file paths for one dataset."""
    # Base path for all Zensus loader configuration values.
    source = [infdb.get_toolname(), "sources", LOADER_NAME]

    # Read the configured spatial resolutions, such as 100m or 1km.
    resolutions = infdb.get_config_value(source + ["resolutions"])

    # Accept either a single resolution string or a list of resolutions.
    if isinstance(resolutions, str):
        resolutions = [resolutions]

    # A dataset cannot be imported without at least one resolution.
    if not resolutions:
        raise ValueError("Zensus requires at least one resolution")

    # Validate the resolution names before using them in table names or file matching.
    resolutions = [_identifier(value, "resolution") for value in resolutions]

    # Duplicate resolutions would result in duplicate targets or redundant imports.
    if len(set(resolutions)) != len(resolutions):
        raise ValueError("Duplicate Zensus resolutions")

    # Validate the year and configured dataset table name.
    year = _identifier(dataset["year"], "year")
    dataset_table = _identifier(dataset["table_name"], "dataset table_name")

    # An optional prefix allows Zensus tables to follow the existing naming convention.
    prefix = str(infdb.get_config_value(source + ["prefix"]) or "")
    if prefix:
        _identifier(prefix, "prefix")

    # Resolve and validate the target database schema.
    schema = _identifier(infdb.get_config_value(source + ["schema"]), "schema")

    # Build one target table name per resolution.
    # The naming expression is retained for compatibility with existing tables.
    tables = {
        resolution: f"{prefix}_{year}_{resolution}_{dataset_table}"
        for resolution in resolutions
    }

    # PostgreSQL limits identifiers to 63 bytes. Reserve enough space for
    # the additional "__staging" suffix used by intermediate import tables.
    if any(
        len((name + "__staging").encode("utf-8")) > 63
        for name in tables.values()
    ):
        raise ValueError("Zensus table/staging name exceeds PostgreSQL's 63-byte limit")

    # Combine the year and dataset name to create a unique dataset key.
    # This key separates the import state and working files of individual datasets.
    key = f"{year}_{dataset_table}"

    # Resolve the configured base directories for downloaded ZIP files and extraction.
    zip_base = Path(
        infdb.get_config_path(source + ["path", "zip"], type="loader")
    )
    unzip_base = Path(
        infdb.get_config_path(source + ["path", "unzip"], type="loader")
    )

    # Store all temporary files and state for this dataset in its own directory.
    work = zip_base / LOADER_NAME / key
    extracted = unzip_base / LOADER_NAME / key

    # Prevent the ZIP working directory from being overwritten by extracted files
    # when both configured base paths resolve to the same location.
    if work.resolve() == extracted.resolve():
        extracted = work / "extracted"

    # Normalize configured column names and data types for case-insensitive matching.
    column_types = {
        str(name).strip().lower(): str(value).strip().lower()
        for name, value in (dataset.get("types") or {}).items()
    }

    # Return all settings required by the dataset lifecycle.
    return {
        "key": key,
        "work": work,
        "archive": work / "source.zip",
        "extracted": extracted,
        "state_file": work / "import_state.json",
        "selection_file": work / "selection.json",
        "url": dataset["url"],
        "year": year,
        "dataset_table": dataset_table,
        "resolutions": resolutions,
        "tables": tables,
        "schema": schema,
        "types": column_types,
        # Read the target coordinate reference system from the database configuration.
        "epsg": (infdb.get_db_parameters_dict() or {}).get("epsg"),
    }


def _setup(config: dict) -> None:
    """Create the working directory required for the dataset import."""
    # parents=True creates missing parent directories; exist_ok=True makes
    # setup safe to execute repeatedly when resuming an import.
    config["work"].mkdir(parents=True, exist_ok=True)


def _check_selection(config: dict, state: ImportState) -> None:
    """Ensure that a resumed import uses the same dataset configuration."""
    # Record configuration values that determine the source data and import targets.
    # Changes to these values could make resuming an earlier import unsafe.
    selection = {
        key: config[key]
        for key in ("url", "resolutions", "tables", "schema", "types", "epsg")
    }

    path = config["selection_file"]

    # If a selection file exists, compare it with the current configuration.
    if path.exists():
        if json.loads(path.read_text(encoding="utf-8")) != selection:
            raise ValueError(
                "Dataset configuration changed; clean the old configuration before "
                "changing targets, then use OVERWRITE"
            )
        return

    # Existing stage history without a selection file indicates that the
    # import state cannot be safely associated with the current configuration.
    if state.state.get("stages"):
        raise ValueError("Dataset selection file is missing; use OVERWRITE")

    # Write to a temporary file first, then replace the destination to reduce
    # the chance of leaving a partially written selection file.
    temporary = path.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(selection, indent=2), encoding="utf-8")
    temporary.replace(path)


def _download(infdb: InfDB, config: dict) -> None:
    """Download the source ZIP archive for the dataset."""
    # Pass the full archive path because download_files treats paths with
    # file extensions as destination files rather than directories.
    utils.download_files([config["url"]], str(config["archive"]), infdb)

    # Verify that the download produced a non-empty file before extraction.
    if (
        not config["archive"].is_file()
        or config["archive"].stat().st_size == 0
    ):
        raise IOError(f"Missing or empty ZIP for {config['key']}")


def _cleanup_download(config: dict) -> None:
    """Remove the downloaded archive and any associated partial-download files."""
    archive = config["archive"]

    # Remove the completed archive if it exists.
    if archive.exists():
        archive.unlink()

    # SmartDL may also create sidecar or partially downloaded files using
    # the archive name as a prefix, so remove those files as well.
    for candidate in archive.parent.glob(archive.name + "*"):
        if candidate.is_file():
            candidate.unlink()


def _csv_paths(config: dict) -> dict[str, Path]:
    """Find and validate the CSV file corresponding to each resolution."""
    # Search recursively because ZIP archives may contain nested directories.
    candidates = sorted(config["extracted"].rglob("*.csv"))
    paths: dict[str, Path] = {}

    # Identify whether this dataset requires the special Zensus 2011 pivot.
    pivot = CENSUS_2011_PIVOTS.get(config["dataset_table"])

    for resolution in config["resolutions"]:
        # Match the resolution against the CSV filename, ignoring letter case.
        matches = [
            path
            for path in candidates
            if resolution.lower() in path.stem.lower()
        ]

        # Require exactly one matching file to avoid importing the wrong dataset.
        if len(matches) != 1:
            raise ValueError(
                f"{config['key']}: expected one CSV for {resolution}, "
                f"found {len(matches)}"
            )

        path = matches[0]

        # Zensus 2011 pivot datasets use commas; other supported datasets use
        # semicolons as their CSV delimiter.
        delimiter = "," if pivot else ";"

        # Read the header using UTF-8 with an optional byte-order mark.
        # Fall back to Windows-1252 for files using that character encoding.
        try:
            with path.open(
                "r", encoding="utf-8-sig", newline=""
            ) as stream:
                header = next(csv.reader(stream, delimiter=delimiter), [])
        except UnicodeDecodeError:
            with path.open(
                "r", encoding="cp1252", newline=""
            ) as stream:
                header = next(csv.reader(stream, delimiter=delimiter), [])

        # Normalize header names so that column validation is case-insensitive.
        header = [value.strip().lower() for value in header]

        if pivot:
            # Long-form grid files need the grid ID, characteristic, category
            # code, and value columns to construct the pivoted table.
            required = {
                "gitter_id_100m_neu",
                "merkmal",
                "auspraegung_code",
                "anzahl",
            }
            if not required.issubset(header):
                raise ValueError(
                    f"Missing pivot columns in {path.name}: "
                    f"{sorted(required - set(header))}"
                )
        else:
            # Standard point datasets must contain projected X and Y coordinates
            # for the currently selected resolution.
            required = {
                f"x_mp_{resolution}".lower(),
                f"y_mp_{resolution}".lower(),
            }
            if not required.issubset(header):
                raise ValueError(
                    f"Missing coordinates for {resolution} in {path.name}"
                )

        # Store the validated file path under its corresponding resolution.
        paths[resolution] = path

    # Prevent one CSV file from being assigned to multiple resolutions.
    if len(set(paths.values())) != len(paths):
        raise ValueError("One CSV matched multiple resolutions")

    return paths


def _cleanup_modify(config: dict) -> None:
    """Remove the extracted files belonging to this dataset."""
    extracted = config["extracted"]

    # Remove the complete extraction directory so that stale files from an
    # earlier run cannot be mistaken for files from the current archive.
    if extracted.exists():
        shutil.rmtree(extracted)


def _modify(config: dict) -> None:
    """Extract the ZIP archive safely and validate its CSV files."""
    # Always start with a clean extraction directory.
    _cleanup_modify(config)

    root = config["extracted"]
    root.mkdir(parents=True, exist_ok=True)
    root_resolved = root.resolve()

    with ZipFile(config["archive"]) as archive:
        # Validate every ZIP member before extracting anything.
        # Reject path traversal entries and symbolic links to prevent files
        # from being written outside the intended extraction directory.
        for member in archive.infolist():
            target = (root / member.filename).resolve()

            if (
                not target.is_relative_to(root_resolved)
                or stat.S_ISLNK(member.external_attr >> 16)
            ):
                raise ValueError(f"Unsafe ZIP member: {member.filename}")

        # Check the CRC of archive members to detect corrupted ZIP contents.
        bad_member = archive.testzip()
        if bad_member is not None:
            raise ValueError(f"ZIP CRC check failed: {bad_member}")

        # Extract the archive only after all members pass the safety checks.
        archive.extractall(root)

    # Validate the extracted CSV files before the IMPORT stage begins.
    _csv_paths(config)


def _clean_database_target(infdb: InfDB, config: dict) -> None:
    """Drop the target and staging tables associated with this dataset."""
    # Restrict table operations to the configured schema.
    metadata = MetaData(schema=config["schema"])

    # Use a transaction so the table-drop operations are executed together.
    with infdb.get_db_engine().begin() as connection:
        for name in config["tables"].values():
            # Drop both the intermediate staging table and the final target table.
            # checkfirst=True avoids errors when either table does not exist.
            for table_name in (name + "__staging", name):
                Table(table_name, metadata).drop(
                    connection,
                    checkfirst=True,
                )


def _import(infdb: InfDB, config: dict) -> None:
    """Import the validated CSV files into their resolution-specific tables."""
    # Validate all CSV files before modifying any existing database tables.
    # This prevents missing or ambiguous files from causing premature table deletion.
    paths = _csv_paths(config)

    # Ensure the destination schema exists before creating the target tables.
    with infdb.get_db_engine().begin() as connection:
        connection.execute(
            CreateSchema(config["schema"], if_not_exists=True)
        )

    # Clear existing targets before importing the selected dataset.
    # This implements replacement behavior rather than appending duplicate data.
    _clean_database_target(infdb, config)

    for resolution, path in paths.items():
        # Select the destination table corresponding to the current resolution.
        table_name = config["tables"][resolution]

        # Determine whether the dataset needs long-to-wide pivoting.
        pivot = CENSUS_2011_PIVOTS.get(config["dataset_table"])

        if pivot:
            # Import the Zensus 2011 long-form grid data by converting the
            # configured category codes into separate output columns.
            utils.fast_copy_pivoted_grid_csv(
                infdb,
                csv_path=path,
                schema=config["schema"],
                table_name=table_name,
                x_col=f"x_mp_{resolution}",
                y_col=f"y_mp_{resolution}",
                id_col="Gitter_ID_100m_neu",
                merkmal_col="Merkmal",
                code_col="Auspraegung_Code",
                value_col="Anzahl",
                merkmal_filter=pivot["merkmal"],
                pivot_codes=pivot["codes"],
                delimiter=",",
                srid_src=3035,
                epsg=config["epsg"],
                drop_existing=True,
                create_spatial_index=True,
                clip_to_scope=True,
            )
        else:
            # Import standard point-based CSV data without pivoting.
            utils.fast_copy_points_csv(
                infdb,
                csv_path=str(path),
                schema=config["schema"],
                table_name=table_name,
                x_col=f"x_mp_{resolution}",
                y_col=f"y_mp_{resolution}",
                srid_src=3035,
                epsg=config["epsg"],
                drop_existing=True,
                create_spatial_index=True,
                clip_to_scope=True,
                column_types=config["types"],
            )

        # Log successful processing of the current resolution's CSV file.
        infdb.get_worker_logger().info(
            "Processed successfully %s",
            path,
        )


def _clean_all(
    infdb: InfDB,
    config: dict,
    state: ImportState,
) -> None:
    """Remove all database and filesystem state belonging to this dataset."""
    # Drop final and staging tables without touching other datasets.
    _clean_database_target(infdb, config)

    # Remove extracted CSV files.
    _cleanup_modify(config)

    # Delete the import-state file because the dataset lifecycle is being reset.
    # The shared ImportState implementation does not provide a reset() method.
    if state.path.exists():
        state.path.unlink()

    # Remove the dataset's complete working directory, including downloaded files
    # and the saved configuration selection.
    if config["work"].exists():
        shutil.rmtree(config["work"])


def _run_dataset(infdb: InfDB, dataset: dict) -> bool:
    """Run the complete staged lifecycle for one dataset."""
    # Resolve paths, target tables, and configuration values for this dataset.
    config = _get_config(infdb, dataset)
    options = _get_options(infdb)

    # Ensure the working directory exists before initializing import state.
    _setup(config)

    # Give each dataset its own import-state identity so that stage completion
    # for one dataset does not affect the lifecycle of another.
    state = ImportState(
        path=config["state_file"],
        loader=f"{LOADER_NAME}:{config['key']}",
    )

    # CLEAN removes existing state and stops without importing.
    # OVERWRITE removes existing state, then starts a fresh import.
    if options.clean or options.overwrite:
        _clean_all(infdb, config, state)

        if options.clean:
            return True

        # Re-create the working directory and initialize fresh import state.
        _setup(config)
        state = ImportState(
            path=config["state_file"],
            loader=f"{LOADER_NAME}:{config['key']}",
        )

    # Confirm that the current dataset configuration matches the saved selection.
    _check_selection(config, state)

    # Define the ordered import stages.
    # Each stage provides its execution function and, where applicable, a cleanup
    # function that can remove its outputs if the stage must be retried.
    stages = (
        # SETUP: ensure that the working directory exists.
        (ImportStage.SETUP, lambda: _setup(config), None, False),

        # DOWNLOAD: retrieve the source ZIP and remove partial downloads on cleanup.
        (
            ImportStage.DOWNLOAD,
            lambda: _download(infdb, config),
            lambda: _cleanup_download(config),
            False,
        ),

        # MODIFY: extract and validate the archive, with cleanup removing extracted files.
        (
            ImportStage.MODIFY,
            lambda: _modify(config),
            lambda: _cleanup_modify(config),
            False,
        ),

        # IMPORT: load data into the database, with cleanup dropping the target tables.
        (
            ImportStage.IMPORT,
            lambda: _import(infdb, config),
            lambda: _clean_database_target(infdb, config),
            False,
        ),
    )

    # Delegate stage execution, completion tracking, and resume behavior to
    # the shared utility function.
    for stage, fn, cleanup, resumable in stages:
        utils.execute_stage(
            stage=stage,
            state=state,
            options=options,
            infdb=infdb,
            fn=fn,
            cleanup_fn=cleanup,
            resumable=resumable,
        )

    # Return success only after all configured stages have completed.
    return True


def process_dataset(dataset: dict, tool_name: str) -> bool:
    """Run one dataset in a worker-owned InfDB instance."""
    # Give each worker a descriptive process name for easier log identification.
    process = mp.current_process()
    original_name = process.name
    process.name = (
        f"Zensus-{dataset.get('name', dataset.get('table_name', 'dataset'))}"
    )

    infdb = None

    try:
        # Create a separate InfDB instance inside the worker process.
        # This avoids sharing the parent's database and logger objects across workers.
        infdb = InfDB(
            tool_name=tool_name,
            config_path=WORKER_CONFIG_PATH,
        )

        # Skip datasets that are not explicitly marked as active.
        if dataset.get("status") != "active":
            return True

        # Skip datasets whose year is not enabled in the loader configuration.
        years = (
            infdb.get_config_value(
                [tool_name, "sources", LOADER_NAME, "years"]
            )
            or []
        )
        if dataset["year"] not in years:
            return True

        # Execute this dataset's independent staged import.
        return _run_dataset(infdb, dataset)

    except Exception:
        # Log the full exception traceback and identify the dataset that failed.
        if infdb is not None:
            infdb.get_worker_logger().exception(
                "Zensus dataset failed: %s",
                dataset.get("name", dataset.get("table_name")),
            )

        # Report failure to the parent process so the overall load can fail.
        return False

    finally:
        # Stop the worker-owned logger to release its resources.
        if infdb is not None:
            try:
                infdb.stop_logger()
            except Exception:
                # Logger shutdown failures should not mask the original result.
                pass

        # Restore the original multiprocessing process name before returning.
        process.name = original_name


def load(infdb: InfDB) -> bool:
    """Run configured Zensus datasets through SETUP/DOWNLOAD/MODIFY/IMPORT."""
    # Skip the loader entirely when it is disabled in the configuration.
    if not utils.if_active(LOADER_NAME, infdb):
        return True

    log = infdb.get_worker_logger()

    # Read the loader's dataset definitions and enabled years.
    source = [infdb.get_toolname(), "sources", LOADER_NAME]
    datasets = infdb.get_config_value(source + ["datasets"]) or []
    years = infdb.get_config_value(source + ["years"]) or []

    # Only schedule datasets that are active and belong to an enabled year.
    selected = [
        dataset
        for dataset in datasets
        if dataset.get("status") == "active"
        and dataset.get("year") in years
    ]

    # A valid configuration with no selected datasets is not an import failure.
    if not selected:
        log.info("No Zensus datasets selected.")
        return True

    # Validate the global import modes before starting worker processes.
    options = _get_options(infdb)

    # Check that selected datasets do not share import-state directories
    # or database target/staging tables.
    keys: set[str] = set()
    targets: set[tuple[str, str]] = set()

    for dataset in selected:
        # Resolve each dataset's targets using the same logic used by its worker.
        config = _get_config(infdb, dataset)

        # Track both final and staging tables because either could conflict.
        target_names = {
            (config["schema"], name)
            for table in config["tables"].values()
            for name in (table, table + "__staging")
        }

        # Reject collisions before workers run, preventing concurrent imports
        # from writing to the same database tables or state directory.
        if (
            config["key"] in keys
            or targets.intersection(target_names)
        ):
            raise ValueError(
                "Selected Zensus datasets share a state directory or database table"
            )

        keys.add(config["key"])
        targets.update(target_names)

    # Compare configured dataset URLs with the links published on the website.
    # This check is advisory: differences produce warnings rather than stopping
    # the import. CLEAN deliberately skips the network comparison.
    if not options.clean:
        try:
            website_url = infdb.get_config_value(source + ["url"])
            links = set(utils.get_website_links(website_url, infdb))
            configured_links = {dataset["url"] for dataset in datasets}

            # Report links published on the website but missing from the YAML.
            for link in sorted(links - configured_links):
                log.warning("Link on website but not in YAML: %s", link)

            # Report configured URLs that are no longer found on the website.
            for link in sorted(configured_links - links):
                log.warning("Link in YAML but not on website: %s", link)

        except Exception:
            # A website comparison failure is non-fatal because configured URLs
            # remain the authoritative inputs for this import run.
            log.warning(
                "Could not compare website links; continuing with configured dataset URLs",
                exc_info=True,
            )

    # Determine the worker count from the configured process limit.
    # Use at least one worker and never create more workers than selected datasets.
    process_count = max(
        1,
        min(int(utils.get_number_processes(infdb)), len(selected)),
    )

    # Process datasets in parallel. Each worker creates its own InfDB instance
    # and manages its assigned dataset's import lifecycle independently.
    with mp.Pool(processes=process_count) as pool:
        results = pool.starmap(
            process_dataset,
            [
                (dataset, infdb.get_toolname())
                for dataset in selected
            ],
        )

    # Collect the names of datasets whose worker returned a failure result.
    failed = [
        dataset.get("name", dataset.get("table_name", "unknown"))
        for dataset, success in zip(selected, results, strict=True)
        if not success
    ]

    # Fail the overall loader if any selected dataset failed.
    if failed:
        raise RuntimeError(
            f"Zensus datasets failed: {', '.join(failed)}"
        )

    # Log success only after every selected dataset has completed successfully.
    log.info("Zensus datasets completed successfully.")
    return True