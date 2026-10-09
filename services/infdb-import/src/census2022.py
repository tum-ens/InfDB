"""Zensus 2011/2022 loader with an independent staged lifecycle per dataset."""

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

LOADER_NAME = "zensus_2022"
WORKER_CONFIG_PATH = "../configs/config-infdb-import.yml"

# Zensus 2011 grid data is long-form: each grid cell has one row per
# Merkmal/Auspraegung_Code. These datasets must be pivoted during import.
CENSUS_2011_PIVOTS: dict[str, dict[str, Any]] = {
    "gebaeude_art": {
        "merkmal": "GEBAEUDEART_SYS",
        "codes": {
            "wohngebaeude_ohne_wohnheime": "111",
            "wohnheime": "112",
            "sonstige_gebaeude_mit_wohnraum": "12",
        },
    },
}


def _identifier(value: Any, label: str) -> str:
    """Validate an identifier before using it in a database object name."""
    value = str(value)
    if not re.fullmatch(r"[A-Za-z0-9_]+", value):
        raise ValueError(f"Invalid {label}: {value!r}")
    return value


def _config_bool(infdb: InfDB, key: str, default: bool) -> bool:
    value = infdb.get_config_value(
        [infdb.get_toolname(), "sources", LOADER_NAME, "import", key]
    )
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"true", "1", "yes", "active"}


def _get_options(infdb: InfDB) -> SimpleNamespace:
    """Build the boolean options expected by the current utils.execute_stage().

    The uploaded import_state.py defines an enum-based ImportOptions, while
    utils.execute_stage() expects clean/overwrite/resume booleans. Reading the
    three config flags here avoids relying on those conflicting interfaces.
    """
    clean = _config_bool(infdb, "clean", False)
    overwrite = _config_bool(infdb, "overwrite", False)
    resume = _config_bool(infdb, "resume", True)
    if clean and overwrite:
        raise ValueError("Zensus import modes 'clean' and 'overwrite' are mutually exclusive")
    return SimpleNamespace(clean=clean, overwrite=overwrite, resume=resume)


def _get_config(infdb: InfDB, dataset: dict) -> dict:
    source = [infdb.get_toolname(), "sources", LOADER_NAME]
    resolutions = infdb.get_config_value(source + ["resolutions"])

    if isinstance(resolutions, str):
        resolutions = [resolutions]
    if not resolutions:
        raise ValueError("Zensus requires at least one resolution")

    resolutions = [_identifier(value, "resolution") for value in resolutions]

    if len(set(resolutions)) != len(resolutions):
        raise ValueError("Duplicate Zensus resolutions")
    
    year = _identifier(dataset["year"], "year")
    dataset_table = _identifier(dataset["table_name"], "dataset table_name")
    prefix = str(infdb.get_config_value(source + ["prefix"]) or "")
    if prefix:
        _identifier(prefix, "prefix")
    schema = _identifier(infdb.get_config_value(source + ["schema"]), "schema")

    # Keep the existing naming expression for compatibility with current tables.
    tables = {resolution: f"{prefix}_{year}_{resolution}_{dataset_table}" for resolution in resolutions}
    if any(len((name + "__staging").encode("utf-8")) > 63 for name in tables.values()):
        raise ValueError("Zensus table/staging name exceeds PostgreSQL's 63-byte limit")

    key = f"{year}_{dataset_table}"
    zip_base = Path(infdb.get_config_path(source + ["path", "zip"], type="loader"))
    unzip_base = Path(infdb.get_config_path(source + ["path", "unzip"], type="loader"))

    work = zip_base / LOADER_NAME / key
    extracted = unzip_base / LOADER_NAME / key
    if work.resolve() == extracted.resolve():
        extracted = work / "extracted"

    column_types = {
        str(name).strip().lower(): str(value).strip().lower()
        for name, value in (dataset.get("types") or {}).items()
    }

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
        "epsg": (infdb.get_db_parameters_dict() or {}).get("epsg"),
    }


def _setup(config: dict) -> None:
    config["work"].mkdir(parents=True, exist_ok=True)


def _check_selection(config: dict, state: ImportState) -> None:
    selection = {
        key: config[key]
        for key in ("url", "resolutions", "tables", "schema", "types", "epsg")
    }
    path = config["selection_file"]
    if path.exists():
        if json.loads(path.read_text(encoding="utf-8")) != selection:
            raise ValueError(
                "Dataset configuration changed; clean the old configuration before "
                "changing targets, then use OVERWRITE"
            )
        return

    if state.state.get("stages"):
        raise ValueError("Dataset selection file is missing; use OVERWRITE")
    temporary = path.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(selection, indent=2), encoding="utf-8")
    temporary.replace(path)


def _download(infdb: InfDB, config: dict) -> None:
    # utils.download_files treats a path with an extension as a destination file.
    utils.download_files([config["url"]], str(config["archive"]), infdb)
    if not config["archive"].is_file() or config["archive"].stat().st_size == 0:
        raise IOError(f"Missing or empty ZIP for {config['key']}")


def _cleanup_download(config: dict) -> None:
    archive = config["archive"]
    if archive.exists():
        archive.unlink()
    # SmartDL may leave sidecar/partial files next to the archive.
    for candidate in archive.parent.glob(archive.name + "*"):
        if candidate.is_file():
            candidate.unlink()


def _csv_paths(config: dict) -> dict[str, Path]:
    candidates = sorted(config["extracted"].rglob("*.csv"))
    paths: dict[str, Path] = {}
    pivot = CENSUS_2011_PIVOTS.get(config["dataset_table"])

    for resolution in config["resolutions"]:
        matches = [path for path in candidates if resolution.lower() in path.stem.lower()]
        if len(matches) != 1:
            raise ValueError(
                f"{config['key']}: expected one CSV for {resolution}, found {len(matches)}"
            )
        path = matches[0]
        delimiter = "," if pivot else ";"
        try:
            with path.open("r", encoding="utf-8-sig", newline="") as stream:
                header = next(csv.reader(stream, delimiter=delimiter), [])
        except UnicodeDecodeError:
            with path.open("r", encoding="cp1252", newline="") as stream:
                header = next(csv.reader(stream, delimiter=delimiter), [])

        header = [value.strip().lower() for value in header]
        if pivot:
            required = {
                "gitter_id_100m_neu", "merkmal", "auspraegung_code", "anzahl"
            }
            if not required.issubset(header):
                raise ValueError(f"Missing pivot columns in {path.name}: {sorted(required - set(header))}")
        else:
            required = {f"x_mp_{resolution}".lower(), f"y_mp_{resolution}".lower()}
            if not required.issubset(header):
                raise ValueError(f"Missing coordinates for {resolution} in {path.name}")
        paths[resolution] = path

    if len(set(paths.values())) != len(paths):
        raise ValueError("One CSV matched multiple resolutions")
    return paths


def _cleanup_modify(config: dict) -> None:
    extracted = config["extracted"]
    if extracted.exists():
        shutil.rmtree(extracted)


def _modify(config: dict) -> None:
    # Always start from a clean extraction. Reject traversal and symlink entries.
    _cleanup_modify(config)
    root = config["extracted"]
    root.mkdir(parents=True, exist_ok=True)
    root_resolved = root.resolve()

    with ZipFile(config["archive"]) as archive:
        for member in archive.infolist():
            target = (root / member.filename).resolve()
            if not target.is_relative_to(root_resolved) or stat.S_ISLNK(member.external_attr >> 16):
                raise ValueError(f"Unsafe ZIP member: {member.filename}")
        bad_member = archive.testzip()
        if bad_member is not None:
            raise ValueError(f"ZIP CRC check failed: {bad_member}")
        archive.extractall(root)

    _csv_paths(config)


def _clean_database_target(infdb: InfDB, config: dict) -> None:
    metadata = MetaData(schema=config["schema"])
    with infdb.get_db_engine().begin() as connection:
        for name in config["tables"].values():
            for table_name in (name + "__staging", name):
                Table(table_name, metadata).drop(connection, checkfirst=True)


def _import(infdb: InfDB, config: dict) -> None:
    # Validate every selected CSV before dropping any existing target tables.
    paths = _csv_paths(config)
    with infdb.get_db_engine().begin() as connection:
        connection.execute(CreateSchema(config["schema"], if_not_exists=True))
    _clean_database_target(infdb, config)

    for resolution, path in paths.items():
        table_name = config["tables"][resolution]
        pivot = CENSUS_2011_PIVOTS.get(config["dataset_table"])
        if pivot:
            pivot_loader = getattr(utils, "fast_copy_pivoted_grid_csv", None)
            if pivot_loader is None:
                raise RuntimeError(
                    "This Zensus 2011 dataset requires "
                    "utils.fast_copy_pivoted_grid_csv(), which is not present in the "
                    "current utils.py. Merge that helper before importing pivot datasets."
                )
            pivot_loader(
                infdb,
                csv_path=str(path),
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

        infdb.get_worker_logger().info("Processed successfully %s", path)


def _clean_all(infdb: InfDB, config: dict, state: ImportState) -> None:
    _clean_database_target(infdb, config)
    _cleanup_modify(config)
    # ImportState in the supplied shared file has no reset() method.
    if state.path.exists():
        state.path.unlink()
    if config["work"].exists():
        shutil.rmtree(config["work"])


def _run_dataset(infdb: InfDB, dataset: dict) -> bool:
    config = _get_config(infdb, dataset)
    options = _get_options(infdb)
    _setup(config)
    state = ImportState(
        path=config["state_file"], loader=f"{LOADER_NAME}:{config['key']}"
    )

    if options.clean or options.overwrite:
        _clean_all(infdb, config, state)
        if options.clean:
            return True
        _setup(config)
        state = ImportState(
            path=config["state_file"], loader=f"{LOADER_NAME}:{config['key']}"
        )

    _check_selection(config, state)
    stages = (
        (ImportStage.SETUP, lambda: _setup(config), None, False),
        (ImportStage.DOWNLOAD, lambda: _download(infdb, config), lambda: _cleanup_download(config), False),
        (ImportStage.MODIFY, lambda: _modify(config), lambda: _cleanup_modify(config), False),
        (ImportStage.IMPORT, lambda: _import(infdb, config), lambda: _clean_database_target(infdb, config), False),
    )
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
    return True


def process_dataset(dataset: dict, tool_name: str) -> bool:
    """Run one dataset in a worker-owned InfDB instance."""
    process = mp.current_process()
    original_name = process.name
    process.name = f"Zensus-{dataset.get('name', dataset.get('table_name', 'dataset'))}"
    infdb = None
    try:
        infdb = InfDB(tool_name=tool_name, config_path=WORKER_CONFIG_PATH)
        if dataset.get("status") != "active":
            return True
        years = infdb.get_config_value([tool_name, "sources", LOADER_NAME, "years"]) or []
        if dataset["year"] not in years:
            return True
        return _run_dataset(infdb, dataset)
    except Exception:
        if infdb is not None:
            infdb.get_worker_logger().exception(
                "Zensus dataset failed: %s", dataset.get("name", dataset.get("table_name"))
            )
        return False
    finally:
        if infdb is not None:
            try:
                infdb.stop_logger()
            except Exception:
                pass
        process.name = original_name


def load(infdb: InfDB) -> bool:
    """Run configured Zensus datasets through SETUP/DOWNLOAD/MODIFY/IMPORT."""
    if not utils.if_active(LOADER_NAME, infdb):
        return True

    log = infdb.get_worker_logger()
    source = [infdb.get_toolname(), "sources", LOADER_NAME]
    datasets = infdb.get_config_value(source + ["datasets"]) or []
    years = infdb.get_config_value(source + ["years"]) or []
    selected = [
        dataset for dataset in datasets
        if dataset.get("status") == "active" and dataset.get("year") in years
    ]
    if not selected:
        log.info("No Zensus datasets selected.")
        return True

    options = _get_options(infdb)
    # Validate target/state collisions before starting any workers.
    keys: set[str] = set()
    targets: set[tuple[str, str]] = set()
    for dataset in selected:
        config = _get_config(infdb, dataset)
        target_names = {
            (config["schema"], name)
            for table in config["tables"].values()
            for name in (table, table + "__staging")
        }
        if config["key"] in keys or targets.intersection(target_names):
            raise ValueError("Selected Zensus datasets share a state directory or database table")
        keys.add(config["key"])
        targets.update(target_names)

    # Website comparison is advisory and deliberately skipped for CLEAN.
    if not options.clean:
        try:
            website_url = infdb.get_config_value(source + ["url"])
            links = set(utils.get_website_links(website_url, infdb))
            configured_links = {dataset["url"] for dataset in datasets}
            for link in sorted(links - configured_links):
                log.warning("Link on website but not in YAML: %s", link)
            for link in sorted(configured_links - links):
                log.warning("Link in YAML but not on website: %s", link)
        except Exception:
            log.warning(
                "Could not compare website links; continuing with configured dataset URLs",
                exc_info=True,
            )

    process_count = max(1, min(int(utils.get_number_processes(infdb)), len(selected)))
    with mp.Pool(processes=process_count) as pool:
        results = pool.starmap(
            process_dataset,
            [(dataset, infdb.get_toolname()) for dataset in selected],
        )

    failed = [
        dataset.get("name", dataset.get("table_name", "unknown"))
        for dataset, success in zip(selected, results, strict=True)
        if not success
    ]
    if failed:
        raise RuntimeError(f"Zensus datasets failed: {', '.join(failed)}")

    log.info("Zensus datasets completed successfully.")
    return True
