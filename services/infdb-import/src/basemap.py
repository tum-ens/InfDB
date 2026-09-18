"""Basemap: resumable downloads and restartable multi-file database import."""

import json
import shutil
from pathlib import Path

from pyinfdb import InfDB
from sqlalchemy import Column, Index, MetaData, Table
from sqlalchemy.schema import CreateSchema

from . import utils
from .import_state import ImportMode, ImportStage, ImportState

LOADER_NAME = "basemap"


def _get_config(infdb: InfDB) -> dict:
    source = [infdb.get_toolname(), "sources", LOADER_NAME]
    base = Path(infdb.get_config_path(source + ["path", "base"], type="loader"))

    def string_list(key):
        values = infdb.get_config_value(source + [key]) or []
        if isinstance(values, str):
            values = [values]
        if not isinstance(values, (list, tuple)) or not values or any(
            not isinstance(value, str) or not value.strip() for value in values
        ):
            raise ValueError(f"Basemap {key} must contain non-empty strings")
        if len(set(values)) != len(values):
            raise ValueError(f"Basemap {key} contains duplicates")
        return list(values)

    return {
        "base_path": base,
        "download_path": base / "basemap_downloads",
        "state_file": base / "basemap_import_state.json",
        "manifest_file": base / "basemap_downloads" / "manifest.json",
        "site_url": infdb.get_config_value(source + ["url"]),
        "ending": infdb.get_config_value(source + ["ending"]),
        "filters": string_list("filter"),
        "layers": string_list("layer"),
        "schema": infdb.get_config_value(source + ["schema"]),
        "prefix": infdb.get_config_value(source + ["prefix"]),
    }


def _setup(config: dict) -> None:
    config["download_path"].mkdir(parents=True, exist_ok=True)


def _selection(config: dict) -> dict:
    # Changing any of these while resuming could mix different source selections
    # or skip a previously completed import into a new target.
    return {key: config[key] for key in (
        "site_url", "ending", "filters", "layers", "schema", "prefix",
    )}


def _read_manifest(config: dict) -> list[dict]:
    with config["manifest_file"].open(encoding="utf-8") as stream:
        manifest = json.load(stream)
    if manifest.get("selection") != _selection(config):
        raise ValueError("Basemap configuration changed; use OVERWRITE to start a new import")
    files = manifest.get("files")
    if not isinstance(files, list) or len(files) != len(config["filters"]):
        raise ValueError("Invalid Basemap download manifest")
    names, urls = set(), set()
    for expected_filter, item in zip(config["filters"], files, strict=True):
        name = item.get("filename")
        url = item.get("url")
        if (
            item.get("filter") != expected_filter
            or not isinstance(name, str) or not name
            or Path(name).name != name or name in (".", "..", "manifest.json", "manifest.json.tmp")
            or not isinstance(url, str) or not url
            or name in names or url in urls
        ):
            raise ValueError("Invalid or duplicate Basemap manifest entry")
        names.add(name)
        urls.add(url)
    return files


def _prepare_manifest(infdb: InfDB, config: dict) -> list[dict]:
    if config["manifest_file"].exists():
        return _read_manifest(config)
    files = []
    names, selected_urls = set(), set()
    for flt in config["filters"]:
        urls = utils.get_links(config["site_url"], config["ending"], flt, infdb)
        if len(urls) != 1:
            raise ValueError(f"Basemap filter {flt!r} selected {len(urls)} links; expected exactly one")
        url = urls[0]
        _, name, extension = utils.get_file_from_url(url)
        filename = name.rsplit("-", 1)[0] + extension
        if not filename or Path(filename).name != filename or filename in (".", "..", "manifest.json", "manifest.json.tmp"):
            raise ValueError("Invalid Basemap destination filename")
        if filename in names or url in selected_urls:
            raise ValueError(f"Basemap filters select duplicate URLs or colliding filename: {filename}")
        files.append({"filter": flt, "url": url, "filename": filename})
        names.add(filename)
        selected_urls.add(url)
    temporary = config["manifest_file"].with_suffix(".json.tmp")
    temporary.write_text(json.dumps({"selection": _selection(config), "files": files}, indent=2), encoding="utf-8")
    temporary.replace(config["manifest_file"])
    return files


def _download(infdb: InfDB, config: dict) -> None:
    _setup(config)
    for item in _prepare_manifest(infdb, config):
        destination = config["download_path"] / item["filename"]
        utils.download_files(
            [item["url"]], str(destination), infdb, destination_is_file=True,
        )
        if not destination.is_file() or destination.stat().st_size == 0:
            raise IOError(f"Basemap download is missing or empty: {destination}")


def _cleanup_download(config: dict) -> None:
    # Dedicated loader-owned directory includes manifest and HTTP sidecars.
    if config["download_path"].exists():
        shutil.rmtree(config["download_path"])


def _table_name(config: dict, layer: str) -> str:
    return f"{config['prefix']}_{layer}" if config["prefix"] else layer


def _clean_database_target(infdb: InfDB, config: dict) -> None:
    metadata = MetaData(schema=config["schema"])
    with infdb.get_db_engine().begin() as connection:
        for layer in config["layers"]:
            Table(_table_name(config, layer), metadata).drop(connection, checkfirst=True)


def _create_index(infdb: InfDB, config: dict) -> None:
    if "verkehrslinie" not in config["layers"]:
        return
    table_name = _table_name(config, "verkehrslinie")
    table = Table(table_name, MetaData(schema=config["schema"]), Column("id"))
    with infdb.get_db_engine().begin() as connection:
        Index(f"{table_name}_id_idx", table.c.id).create(connection, checkfirst=True)


def _import(infdb: InfDB, config: dict) -> None:
    files = _read_manifest(config)
    paths = [config["download_path"] / item["filename"] for item in files]
    # Validate all local inputs before removing existing database output.
    for path in paths:
        if not path.is_file() or path.stat().st_size == 0:
            raise FileNotFoundError(f"Basemap input missing or empty: {path}")
    _clean_database_target(infdb, config)
    with infdb.get_db_engine().begin() as connection:
        connection.execute(CreateSchema(config["schema"], if_not_exists=True))

    source_layers = [f"{layer}_bdlm" for layer in config["layers"]]
    for path in paths:
        utils.import_layers(
            str(path), source_layers, config["schema"], infdb,
            prefix=config["prefix"], layer_names=config["layers"],
            overwrite=False, scope=True,
        )
    _create_index(infdb, config)
    # ogr2ogr uses separate connections. Any failure restarts the entire IMPORT,
    # cleaning all owned tables before appending all manifest files again.


def _clean_all(infdb: InfDB, config: dict, state: ImportState) -> None:
    _clean_database_target(infdb, config)
    _cleanup_download(config)
    state.reset(remove_file=True)


def load(infdb: InfDB) -> bool:
    """RESUME by default; OVERWRITE cleans and reruns; CLEAN cleans and stops.

    SETUP prepares directories. DOWNLOAD pins URLs and resumes partial transfers.
    No MODIFY is needed. IMPORT rebuilds the configured tables from all files,
    then creates the traffic-line index. Exceptions reach main._run_loader.
    """
    if not utils.if_active(LOADER_NAME, infdb):
        return True
    log = infdb.get_worker_logger()
    config = _get_config(infdb)
    config["base_path"].mkdir(parents=True, exist_ok=True)
    options = utils.get_import_options(infdb, LOADER_NAME)
    state = ImportState(path=config["state_file"], loader=LOADER_NAME)
    log.info("Starting Basemap loader with mode '%s'", options.mode)
    if options.mode in (ImportMode.CLEAN, ImportMode.OVERWRITE):
        _clean_all(infdb, config, state)
        if options.mode == ImportMode.CLEAN:
            return True
        state = ImportState(path=config["state_file"], loader=LOADER_NAME)
    elif config["manifest_file"].exists():
        _read_manifest(config)  # Check even if every stage is already complete.

    utils.execute_stage(
        stage=ImportStage.SETUP, state=state, options=options, infdb=infdb,
        fn=lambda: _setup(config), resumable=False,
    )
    utils.execute_stage(
        stage=ImportStage.DOWNLOAD, state=state, options=options, infdb=infdb,
        fn=lambda: _download(infdb, config),
        cleanup_fn=lambda: _cleanup_download(config), resumable=True,
    )
    utils.execute_stage(
        stage=ImportStage.IMPORT, state=state, options=options, infdb=infdb,
        fn=lambda: _import(infdb, config), resumable=False,
        # _import owns cleanup, so it happens once on every import attempt.
    )
    log.info("Basemap data loaded successfully.")
    return True
