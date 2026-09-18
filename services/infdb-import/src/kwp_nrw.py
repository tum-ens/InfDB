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

LOADER_NAME = "kwp-nrw"
WORKER_CONFIG_PATH = Path("../configs/config-infdb-import.yml")


def _identifier(value, label: str) -> str:
    value = str(value)
    if not re.fullmatch(r"[A-Za-z0-9_]+", value):
        raise ValueError(f"Invalid {label}: {value!r}")
    return value


def _get_config(infdb: InfDB, dataset: dict) -> dict:
    source = [infdb.get_toolname(), "sources", LOADER_NAME]
    key = _identifier(dataset["table_name"], "dataset table_name")
    layers = dataset.get("layer") or []
    if isinstance(layers, str):
        layers = [layers]
    if not layers or any(not isinstance(layer, str) or not layer for layer in layers):
        raise ValueError("KWP NRW requires non-empty source layers")
    if len(set(layers)) != len(layers):
        raise ValueError("Duplicate KWP NRW source layers")
    
    names = [f"{key}_{layer}" if len(layers) > 1 else key for layer in layers]
    # Preserve the original suffix removal. GDAL's PostgreSQL driver defaults
    # to lowercase laundering; use those physical names for imports and cleanup.
    names = [name.replace("_Energietraeger_OpenData", "").lower() for name in names]
    for name in names:
        _identifier(name, "target layer")
    
    prefix = str(infdb.get_config_value(source + ["prefix"]) or "")
    if prefix:
        _identifier(prefix, "prefix")
    schema = _identifier(infdb.get_config_value(source + ["schema"]), "schema")
    tables = [(f"{prefix}_{name}" if prefix else name).lower() for name in names]
    if len(set(tables)) != len(tables) or any(len(name.encode()) > 63 for name in tables):
        raise ValueError("KWP NRW target names collide or exceed 63 bytes")
    
    zip_base = Path(infdb.get_config_path(source + ["path", "zip"], type="loader"))
    unzip_base = Path(infdb.get_config_path(source + ["path", "unzip"], type="loader"))
    work = zip_base / LOADER_NAME / key
    extracted = unzip_base / LOADER_NAME / key
    
    if work.resolve() == extracted.resolve():
        extracted = work / "extracted"
    elif work.resolve().is_relative_to(extracted.resolve()) or extracted.resolve().is_relative_to(work.resolve()):
        raise ValueError("KWP NRW download/extraction paths must not overlap")
    
    return {
        "key": key, "work": work, "archive": work / "source.zip",
        "extracted": extracted, "state_file": work / "import_state.json",
        "selection_file": work / "selection.json", "url": dataset["url"],
        "layers": list(layers), "layer_names": names, "tables": tables,
        "schema": schema, "prefix": prefix.lower(),
        "epsg": (infdb.get_db_parameters_dict() or {}).get("epsg"),
    }


def _setup(config: dict) -> None:
    config["work"].mkdir(parents=True, exist_ok=True)


def _check_selection(config: dict, state: ImportState) -> None:
    selection = {key: config[key] for key in ("url", "layers", "tables", "schema", "epsg")}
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


def _gdb_path(config: dict) -> Path:
    matches = sorted(path for path in config["extracted"].rglob("*")
                     if path.is_dir() and path.suffix.lower() == ".gdb")
    
    if len(matches) != 1:
        raise ValueError(f"{config['key']}: expected exactly one .gdb directory, found {len(matches)}")
    if not any(matches[0].iterdir()):
        raise ValueError(f"Empty geodatabase: {matches[0]}")
    
    return matches[0]


def _cleanup_modify(config: dict) -> None:
    if config["extracted"].exists():
        shutil.rmtree(config["extracted"])


def _modify(config: dict) -> None:
    # Never reuse partially extracted geodatabases. Unlike utils.unzip(), ZIP errors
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
    _gdb_path(config)


def _clean_database_target(infdb: InfDB, config: dict) -> None:
    metadata = MetaData(schema=config["schema"])
    with infdb.get_db_engine().begin() as connection:
        for name in config["tables"]:
            Table(name, metadata).drop(connection, checkfirst=True)


def _import(infdb: InfDB, config: dict) -> None:
    gdb = _gdb_path(config)
    # Check readability and every configured source layer before deleting tables.
    for layer in config["layers"]:
        if utils.do_cmd(infdb, ["ogrinfo", "-ro", "-so", str(gdb), layer]) != 0:
            raise RuntimeError(f"Cannot read KWP NRW layer {layer!r} in {gdb}")
    for layer in config["layers"]:
        result = subprocess.run(
            ["ogrinfo", "-ro", "-so", str(gdb), layer],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            check=False,
        )

        if result.returncode != 0:
            infdb.get_worker_logger().error(
                "ogrinfo validation failed for layer %r in %s:\n%s",
                layer,
                gdb,
                result.stdout.strip(),
            )
            raise RuntimeError(
                f"Cannot read KWP NRW layer {layer!r} in {gdb}"
            )
    _clean_database_target(infdb, config)
    with infdb.get_db_engine().begin() as connection:
        connection.execute(CreateSchema(config["schema"], if_not_exists=True))
    # The shared helper applies overwrite only to its first layer. Calling it
    # once per layer makes replacement explicit and consistent for every table.
    for layer, target in zip(config["layers"], config["tables"], strict=True):
        utils.import_layers(str(gdb), [layer], config["schema"], infdb,
                            prefix="", layer_names=[target], scope=True, overwrite=True)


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
    dataset_name = dataset.get("name") or dataset["table_name"]
    process.name = f"KWP-NRW-{dataset_name}"

    infdb = None
    try:
        infdb = InfDB(tool_name=tool_name, config_path=str(WORKER_CONFIG_PATH))
        if dataset.get("status") != "active":
            return True
        return _run_dataset(infdb, dataset)
    
    except Exception:
        if infdb is not None:
            infdb.get_worker_logger().exception("KWP NRW dataset failed: %s", dataset.get("name"))
        else:
            import logging
            logging.getLogger(__name__).exception("Could not initialize KWP NRW worker")
        return False
    
    finally:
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
    if not utils.if_active(LOADER_NAME, infdb):
        return True
    log = infdb.get_worker_logger()
    source = [infdb.get_toolname(), "sources", LOADER_NAME]
    datasets = infdb.get_config_value(source + ["datasets"]) or []
    selected = [dataset for dataset in datasets if dataset.get("status") == "active"]
    if not selected:
        log.info("No active KWP NRW datasets.")
        return True
    options = utils.get_import_options(infdb, LOADER_NAME)
    keys, targets = set(), set()
    
    for dataset in selected:
        config = _get_config(infdb, dataset)
        target_names = {(config["schema"], name) for name in config["tables"]}
        if config["key"] in keys or targets.intersection(target_names):
            raise ValueError("Active KWP NRW datasets share a state directory or database table")
        keys.add(config["key"])
        targets.update(target_names)
    
    if not WORKER_CONFIG_PATH.is_file():
        raise FileNotFoundError(f"Worker config not found: {WORKER_CONFIG_PATH}")
    
    processes = max(1, min(int(utils.get_number_processes(infdb)), len(selected)))
    with mp.Pool(processes=processes) as pool:
        results = pool.starmap(process_dataset, [(dataset, infdb.get_toolname()) for dataset in selected])
    failed = [dataset.get("name", dataset["table_name"]) for dataset, ok in zip(selected, results, strict=True) if not ok]
    
    if failed:
        raise RuntimeError(f"KWP NRW datasets failed: {', '.join(failed)}")
    log.info("KWP NRW datasets completed in mode '%s'.", options.mode)
    
    return True
