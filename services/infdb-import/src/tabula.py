"""Tabula loader using the shared staged import lifecycle."""

import json
from pathlib import Path

import pandas as pd
from pyinfdb import InfDB
from sqlalchemy.schema import CreateSchema
from sqlalchemy import MetaData, Table

from . import utils
from .import_state import ImportMode, ImportStage, ImportState

LOADER_NAME = "tabula"
FILE_ENCODING = "utf-8"
TABLES = ("type_elements", "layers", "materials")
ELEMENT_COLUMNS = (
    "element_id", "element_name", "construction_data", "inner_radiation",
    "inner_convection", "outer_radiation", "outer_convection", "start_year", "end_year",
)
LAYER_COLUMNS = ("element_id", "material_id", "layer_index", "material_name", "thickness")


def _get_config(infdb: InfDB) -> dict:
    source = [infdb.get_toolname(), "sources", LOADER_NAME]
    base_path = Path(infdb.get_config_path(source + ["path", "base"], type="loader"))
    urls = infdb.get_config_value(source + ["url"])
    if isinstance(urls, str):
        urls = [urls]
    if not urls:
        raise ValueError("Tabula requires at least one source URL")
    return {
        "base_path": base_path,
        # Isolate downloader files so cleanup cannot remove unrelated base files.
        "download_path": base_path / "tabula_downloads",
        "state_file": base_path / "tabula_import_state.json",
        "urls": urls,
        "schema": infdb.get_config_value(source + ["schema"]),
        "prefix": infdb.get_config_value(source + ["prefix"]),
    }


def _setup(config: dict) -> None:
    config["download_path"].mkdir(parents=True, exist_ok=True)


def _read_sources(infdb: InfDB, config: dict) -> tuple[dict, dict]:
    sources = []

    for filename in (
        "TypeElements_TABULA_DE.json",
        "MaterialTemplates.json",
    ):
        path = config["download_path"] / filename

        if not path.is_file():
            raise FileNotFoundError(
                f"Missing Tabula source file: {path}"
            )

        with path.open(encoding=FILE_ENCODING) as stream:
            data = json.load(stream)

        if not isinstance(data, dict) or not data:
            raise ValueError(
                f"Tabula source must be a non-empty JSON object: {path}"
            )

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

    return sources[0], sources[1]


def _download(infdb: InfDB, config: dict) -> None:
    # SmartDL's existing-file shortcut does not establish safe partial resume.
    # Restart this stage from scratch; only completed stages are skipped.
    _cleanup_download(config)
    _setup(config)
    utils.download_files(config["urls"], str(config["download_path"]), infdb)
    _read_sources(infdb, config)


def _cleanup_download(config: dict) -> None:
    import shutil

    if config["download_path"].exists():
        shutil.rmtree(config["download_path"])


def _frames(infdb: InfDB, config: dict) -> dict[str, pd.DataFrame]:
    type_elements, materials = _read_sources(infdb, config)
    df_materials = pd.DataFrame.from_dict(materials, orient="index").reset_index()
    df_materials.rename(columns={"index": "material_id"}, inplace=True)
    elements, layers = [], []
    for element_id, (name, data) in enumerate(type_elements.items()):
        start_year, end_year = None, None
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
        for layer_index, layer in data["layer"].items():
            layers.append({
                "element_id": element_id,
                "material_id": layer["material"]["material_id"],
                "layer_index": int(layer_index),
                "material_name": layer["material"]["name"],
                "thickness": layer["thickness"],
            })
    return {
        "type_elements": pd.DataFrame(elements, columns=ELEMENT_COLUMNS),
        "layers": pd.DataFrame(layers, columns=LAYER_COLUMNS),
        "materials": df_materials,
    }


def _modify(infdb: InfDB, config: dict) -> None:
    for name, frame in _frames(infdb, config).items():
        path = config["base_path"] / f"{name}.csv"
        temporary = path.with_suffix(".csv.tmp")
        frame.to_csv(temporary, index=False, encoding=FILE_ENCODING)
        temporary.replace(path)


def _cleanup_modify(config: dict) -> None:
    for name in TABLES:
        for suffix in (".csv", ".csv.tmp"):
            (config["base_path"] / f"{name}{suffix}").unlink(missing_ok=True)


def _clean_database_target(infdb: InfDB, config: dict) -> None:
    # SQLAlchemy quotes identifiers. Do not drop a potentially shared schema.
    metadata = MetaData(schema=config["schema"])
    with infdb.get_db_engine().begin() as connection:
        for name in TABLES:
            Table(f"{config['prefix']}_{name}", metadata).drop(connection, checkfirst=True)


def _import(infdb: InfDB, config: dict) -> None:
    # Reconstruct from JSON to preserve the original pandas types (CSV inference
    # can turn material IDs such as '001' into integers or strings into NaN).
    frames = _frames(infdb, config)
    with infdb.get_db_engine().begin() as connection:
        connection.execute(CreateSchema(config["schema"], if_not_exists=True))
        for name, frame in frames.items():
            frame.to_sql(
                f"{config['prefix']}_{name}", connection,
                schema=config["schema"], if_exists="replace", index=False,
            )
    # PostgreSQL commits all three replacements together, or rolls them all back.


def _clean_all(infdb: InfDB, config: dict, state: ImportState) -> None:
    _clean_database_target(infdb, config)
    _cleanup_modify(config)
    _cleanup_download(config)
    state.reset(remove_file=True)


def load(infdb: InfDB) -> bool:
    """Run SETUP, DOWNLOAD, MODIFY and IMPORT with NEED's mode semantics.

    CLEAN removes owned outputs and stops; OVERWRITE cleans and runs afresh;
    RESUME skips completed stages;
    Download restart is file-level, not HTTP byte-range resume.
    The dedicated download directory and three CSV names are loader-owned.
    """
    if not utils.if_active(LOADER_NAME, infdb):
        return True
    log = infdb.get_worker_logger()
    config = _get_config(infdb)
    config["base_path"].mkdir(parents=True, exist_ok=True)
    options = utils.get_import_options(infdb, LOADER_NAME)
    state = ImportState(path=config["state_file"], loader=LOADER_NAME)
    log.info("Starting Tabula loader with mode '%s'", options.mode)
    if options.mode in (ImportMode.CLEAN, ImportMode.OVERWRITE):
        _clean_all(infdb, config, state)
        if options.mode == ImportMode.CLEAN:
            return True
        state = ImportState(path=config["state_file"], loader=LOADER_NAME)

    for stage, fn, cleanup in (
        (ImportStage.SETUP, lambda: _setup(config), None),
        (ImportStage.DOWNLOAD, lambda: _download(infdb, config), lambda: _cleanup_download(config)),
        (ImportStage.MODIFY, lambda: _modify(infdb, config), lambda: _cleanup_modify(config)),
        # Atomic replacement makes interrupted imports safe to rerun without
        # dropping the previously committed tables before the transaction.
        (ImportStage.IMPORT, lambda: _import(infdb, config), None),
    ):
        utils.execute_stage(
            stage=stage, state=state, options=options, infdb=infdb,
            fn=fn, cleanup_fn=cleanup, resumable=False,
        )
    log.info("Tabula data loaded successfully.")
    return True
