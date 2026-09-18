"""Zensus 2022: independent staged lifecycle for every selected dataset."""

import csv
import json
import multiprocessing as mp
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

LOADER_NAME = "zensus_2022"
WORKER_CONFIG_PATH = "../configs/config-infdb-import.yml"


def _identifier(value, label: str) -> str:
    value = str(value)
    if not re.fullmatch(r"[A-Za-z0-9_]+", value):
        raise ValueError(f"Invalid {label}: {value!r}")
    return value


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

    # Preserve the original table-name expression, including an empty prefix.
    tables = {r: f"{prefix}_{year}_{r}_{dataset_table}" for r in resolutions}
    if any(len((table + "__staging").encode()) > 63 for table in tables.values()):
        raise ValueError("Zensus table/staging name exceeds PostgreSQL's 63-byte limit")
    key = f"{year}_{dataset_table}"
    zip_base = Path(infdb.get_config_path(source + ["path", "zip"], type="loader"))
    unzip_base = Path(infdb.get_config_path(source + ["path", "unzip"], type="loader"))

    # Separate datasets, including different years of the same table, cannot
    # overwrite each other's archive, extraction, or progress files.
    work = zip_base / LOADER_NAME / key
    extracted = unzip_base / LOADER_NAME / key
    if work.resolve() == extracted.resolve():
        extracted = work / "extracted"
    column_types = {k.strip().lower(): v.strip().lower() for k, v in (dataset.get("types") or {}).items()}

    return {
        "key": key, "work": work, "archive": work / "source.zip",
        "extracted": extracted, "state_file": work / "import_state.json",
        "selection_file": work / "selection.json",
        "url": dataset["url"], "resolutions": resolutions,
        "tables": tables, "schema": schema, "types": column_types,
        "epsg": (infdb.get_db_parameters_dict() or {}).get("epsg"),
    }


def _setup(config: dict) -> None:
    config["work"].mkdir(parents=True, exist_ok=True)


def _check_selection(config: dict, state: ImportState) -> None:
    selection = {key: config[key] for key in ("url", "resolutions", "tables", "schema", "types", "epsg")}
    path = config["selection_file"]

    if path.exists():
        if json.loads(path.read_text(encoding="utf-8")) != selection:
            raise ValueError("Dataset configuration changed; clean the old configuration before changing targets, then use OVERWRITE")
    else:
        if state.state.get("stages"):
            raise ValueError("Dataset selection file is missing; use OVERWRITE")
        temporary = path.with_suffix(".json.tmp")
        temporary.write_text(json.dumps(selection, indent=2), encoding="utf-8")
        temporary.replace(path)


def _download(infdb: InfDB, config: dict) -> None:
    utils.download_files([config["url"]], str(config["archive"]), infdb, destination_is_file=True)
    if not config["archive"].is_file() or config["archive"].stat().st_size == 0:
        raise IOError(f"Missing or empty ZIP for {config['key']}")


def _csv_paths(config: dict) -> dict[str, Path]:
    candidates = sorted(config["extracted"].rglob("*.csv"))
    paths = {}
    for resolution in config["resolutions"]:
        matches = [path for path in candidates if resolution.lower() in path.stem.lower()]

        if len(matches) != 1:
            raise ValueError(f"{config['key']}: expected one CSV for {resolution}, found {len(matches)}")

        path = matches[0]
        with path.open("r", encoding="utf-8") as stream:
            try:
                header = next(csv.reader(stream, delimiter=";"), [])
            except UnicodeDecodeError:
                with path.open("r", encoding="cp1252") as fallback:
                    header = next(csv.reader(fallback, delimiter=";"), [])

        header = [value.strip().lower() for value in header]
        if not {f"x_mp_{resolution}".lower(), f"y_mp_{resolution}".lower()}.issubset(header):
            raise ValueError(f"Missing coordinates for {resolution} in {path.name}")
        paths[resolution] = path

    if len(set(paths.values())) != len(paths):
        raise ValueError("One CSV matched multiple resolutions")
    return paths


def _cleanup_modify(config: dict) -> None:
    if config["extracted"].exists():
        shutil.rmtree(config["extracted"])


def _modify(config: dict) -> None:
    # Never reuse partially extracted CSVs. Unlike utils.unzip(), ZIP errors
    # propagate and cannot mark this stage completed.
    _cleanup_modify(config)
    root = config["extracted"]
    root.mkdir(parents=True, exist_ok=True)
    with ZipFile(config["archive"]) as archive:
        for member in archive.infolist():
            target = (root / member.filename).resolve()
            if not target.is_relative_to(root.resolve()) or stat.S_ISLNK(member.external_attr >> 16):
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
            for table in (name + "__staging", name):
                Table(table, metadata).drop(connection, checkfirst=True)


def _import(infdb: InfDB, config: dict) -> None:
    paths = _csv_paths(config)  # Verify every resolution before dropping tables.
    _clean_database_target(infdb, config)
    with infdb.get_db_engine().begin() as connection:
        connection.execute(CreateSchema(config["schema"], if_not_exists=True))
    for resolution, path in paths.items():
        utils.fast_copy_points_csv(
            infdb, csv_path=str(path), schema=config["schema"],
            table_name=config["tables"][resolution],
            x_col=f"x_mp_{resolution}", y_col=f"y_mp_{resolution}",
            srid_src=3035, epsg=config["epsg"], drop_existing=True,
            create_spatial_index=True, clip_to_scope=True, column_types=config["types"],
        )


def _clean_all(infdb: InfDB, config: dict, state: ImportState) -> None:
    _clean_database_target(infdb, config)
    _cleanup_modify(config)
    state.reset(remove_file=True)
    # This directory is dataset-owned; includes ZIP, HTTP sidecars and selection.
    if config["work"].exists():
        shutil.rmtree(config["work"])


def _run_dataset(infdb: InfDB, dataset: dict) -> bool:
    config = _get_config(infdb, dataset)
    options = utils.get_import_options(infdb, LOADER_NAME)
    _setup(config)
    state = ImportState(path=config["state_file"], loader=f"{LOADER_NAME}:{config['key']}")
    if options.mode in (ImportMode.CLEAN, ImportMode.OVERWRITE):
        _clean_all(infdb, config, state)
        if options.mode == ImportMode.CLEAN:
            return True
        _setup(config)
        state = ImportState(path=config["state_file"], loader=f"{LOADER_NAME}:{config['key']}")
    _check_selection(config, state)
    for stage, fn, cleanup, resumable in (
        (ImportStage.SETUP, lambda: _setup(config), None, False),
        (ImportStage.DOWNLOAD, lambda: _download(infdb, config), None, True),
        (ImportStage.MODIFY, lambda: _modify(config), lambda: _cleanup_modify(config), False),
        (ImportStage.IMPORT, lambda: _import(infdb, config), None, False),
    ):
        utils.execute_stage(stage=stage, state=state, options=options, infdb=infdb,
                            fn=fn, cleanup_fn=cleanup, resumable=resumable)
    return True


def process_dataset(dataset: dict, tool_name: str) -> bool:
    """Create/close each worker's own InfDB; report failures to the parent."""
    process = mp.current_process()
    original_name = process.name

    process.name = f"Zensus-{dataset['name']}"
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
            infdb.get_worker_logger().exception("Zensus dataset failed: %s", dataset.get("name"))
        else:
            import logging
            logging.getLogger(__name__).exception("Could not initialize Zensus worker")
        return False
    finally:
        if infdb is not None:
            try:
                infdb.stop_logger()
                process.name = original_name
            except Exception:
                pass


def load(infdb: InfDB) -> bool:
    """Run selected datasets independently with RESUME, OVERWRITE or CLEAN.

    Dataset status/year filters apply to every mode, including CLEAN. Each
    dataset has SETUP/DOWNLOAD/MODIFY/IMPORT state; resolutions are imported as
    one restartable group. No new YAML keys are required.
    """
    if not utils.if_active(LOADER_NAME, infdb):
        return True
    log = infdb.get_worker_logger()
    source = [infdb.get_toolname(), "sources", LOADER_NAME]
    datasets = infdb.get_config_value(source + ["datasets"]) or []
    years = infdb.get_config_value(source + ["years"]) or []
    selected = [d for d in datasets if d.get("status") == "active" and d["year"] in years]
    if not selected:
        log.info("No Zensus datasets selected.")
        return True
    
    options = utils.get_import_options(infdb, LOADER_NAME)
    
    # Reject conflicting paths/tables before launching any workers.
    keys, targets = set(), set()
    for dataset in selected:
        config = _get_config(infdb, dataset)
        target_names = {(config["schema"], name) for table in config["tables"].values() for name in (table, table + "__staging")}
        if config["key"] in keys or targets.intersection(target_names):
            raise ValueError("Selected Zensus datasets share a state directory or database table")
        keys.add(config["key"])
        targets.update(target_names)

    # Link comparison remains advisory; CLEAN requires no website access.
    if options.mode != ImportMode.CLEAN:
        try:
            links = set(utils.get_website_links(infdb.get_config_value(source + ["url"]), infdb))
            yaml_links = {dataset["url"] for dataset in datasets}
            for link in sorted(links - yaml_links):
                log.warning("Link on website but not in YAML: %s", link)
            for link in sorted(yaml_links - links):
                log.warning("Link in YAML but not on website: %s", link)
        except Exception:
            log.warning("Could not compare website links; continuing with configured dataset URLs", exc_info=True)

    processes = max(1, min(int(utils.get_number_processes(infdb)), len(selected)))
    with mp.Pool(processes=processes) as pool:
        results = pool.starmap(process_dataset, [(dataset, infdb.get_toolname()) for dataset in selected])
    failed = [dataset.get("name", dataset["table_name"]) for dataset, ok in zip(selected, results, strict=True) if not ok]
    if failed:
        raise RuntimeError(f"Zensus datasets failed: {', '.join(failed)}")
    log.info("Zensus datasets completed successfully in mode '%s'.", options.mode)
    return True
