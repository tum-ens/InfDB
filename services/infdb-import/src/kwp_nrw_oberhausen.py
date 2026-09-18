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

NAME = "kwp-nrw-oberhausen"
LOADER_NAME = NAME


def _identifier(value, label: str) -> str:
    value = str(value)
    if not re.fullmatch(r"[A-Za-z0-9_]+", value):
        raise ValueError(f"Invalid {label}: {value!r}")
    return value


def _get_config(infdb: InfDB) -> dict:
    source = [infdb.get_toolname(), "sources", NAME]
    layers = infdb.get_config_value(source + ["layer"]) or []
    if isinstance(layers, str):
        layers = [layers]
    if not layers or any(not isinstance(layer, str) or not layer for layer in layers):
        raise ValueError("Oberhausen requires non-empty layer selectors")
    if len(set(layers)) != len(layers):
        raise ValueError("Duplicate Oberhausen layer selectors")

    prefix = str(infdb.get_config_value(source + ["prefix"]) or "")
    # Match GDAL PostgreSQL's default laundering for these configured names.
    tables = [(f"{prefix}_{layer}" if prefix else layer).lower().replace("-", "_").replace("#", "_") for layer in layers]
    for table in tables:
        _identifier(table, "target table")
    if len(set(tables)) != len(tables) or any(len(table.encode()) > 63 for table in tables):
        raise ValueError("Oberhausen target names collide or exceed 63 bytes")

    schema = _identifier(infdb.get_config_value(source + ["schema"]), "schema")
    zip_base = Path(infdb.get_config_path(source + ["path", "zip"], type="loader"))
    unzip_base = Path(infdb.get_config_path(source + ["path", "unzip"], type="loader"))
    work = zip_base / "oberhausen_downloads"
    extracted = unzip_base / "oberhausen_extracted"

    if work.resolve() == extracted.resolve() or work.resolve().is_relative_to(extracted.resolve()) or extracted.resolve().is_relative_to(work.resolve()):
        raise ValueError("Oberhausen working directories must not overlap")

    return {
        "key": NAME, "work": work, "archive": work / "source.zip",
        "extracted": extracted, "state_file": work / "import_state.json",
        "selection_file": work / "selection.json",
        "url": infdb.get_config_value(source + ["url"]),
        "layers": list(layers), "tables": tables, "schema": schema,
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


def _shapefiles(config: dict) -> list[Path]:
    candidates = sorted(path for path in config["extracted"].rglob("*")
                        if path.is_file() and path.suffix.lower() == ".shp")
    selected = []
    for layer in config["layers"]:
        # Preserve case-sensitive substring matching, but match the filename
        # stem rather than unrelated parent directories. Never choose arbitrarily.
        matches = [path for path in candidates if layer in path.stem]
        if len(matches) != 1:
            raise ValueError(f"Oberhausen selector {layer!r} matched {len(matches)} shapefiles; expected one")
        path = matches[0]
        siblings = {p.name.lower(): p for p in path.parent.iterdir() if p.is_file()}
        for extension in (".shp", ".shx", ".dbf", ".prj"):
            component = siblings.get((path.stem + extension).lower())
            if component is None or component.stat().st_size == 0:
                raise ValueError(f"Missing/empty shapefile component: {path.stem}{extension}")
        selected.append(path)
    if len(set(selected)) != len(selected):
        raise ValueError("Multiple Oberhausen selectors matched the same shapefile")
    return selected


def _cleanup_modify(config: dict) -> None:
    if config["extracted"].exists():
        shutil.rmtree(config["extracted"])


def _modify(config: dict) -> None:
    # Never reuse partially extracted shapefiles. Unlike utils.unzip(), ZIP errors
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
    _shapefiles(config)


def _clean_database_target(infdb: InfDB, config: dict) -> None:
    metadata = MetaData(schema=config["schema"])
    with infdb.get_db_engine().begin() as connection:
        for name in config["tables"]:
            Table(name, metadata).drop(connection, checkfirst=True)


def _import(infdb: InfDB, config: dict) -> None:
    paths = _shapefiles(config)
    # Validate every input with GDAL before any target cleanup.
    for path in paths:
        if utils.do_cmd(infdb, ["ogrinfo", "-ro", "-so", str(path), path.stem]) != 0:
            raise RuntimeError(f"Cannot read Oberhausen shapefile: {path}")
    _clean_database_target(infdb, config)
    with infdb.get_db_engine().begin() as connection:
        connection.execute(CreateSchema(config["schema"], if_not_exists=True))
    for path, target in zip(paths, config["tables"], strict=True):
        utils.import_layers(str(path), [path.stem], config["schema"], infdb,
                            prefix="", layer_names=[target], scope=True, overwrite=True)


def _clean_all(infdb: InfDB, config: dict, state: ImportState) -> None:
    _clean_database_target(infdb, config)
    _cleanup_modify(config)
    state.reset(remove_file=True)
    # This directory is loader-owned; includes ZIP, HTTP sidecars and selection.
    if config["work"].exists():
        shutil.rmtree(config["work"])


def load(infdb: InfDB) -> bool:
    """RESUME / OVERWRITE / CLEAN, using the existing YAML keys.

    SETUP prepares local state; DOWNLOAD resumes ZIP bytes; MODIFY validates
    and extracts shapefiles; IMPORT replaces all configured target tables.
    An interrupted import restarts as a whole, without duplicate appends.
    """
    if not utils.if_active(NAME, infdb):
        return True
    config = _get_config(infdb)
    options = utils.get_import_options(infdb, NAME)
    _setup(config)
    state = ImportState(path=config["state_file"], loader=NAME)
    if options.mode in (ImportMode.CLEAN, ImportMode.OVERWRITE):
        _clean_all(infdb, config, state)
        if options.mode == ImportMode.CLEAN:
            return True
        _setup(config)
        state = ImportState(path=config["state_file"], loader=NAME)
    _check_selection(config, state)
    for stage, fn, cleanup, resumable in (
        (ImportStage.SETUP, lambda: _setup(config), None, False),
        (ImportStage.DOWNLOAD, lambda: _download(infdb, config), None, True),
        (ImportStage.MODIFY, lambda: _modify(config), lambda: _cleanup_modify(config), False),
        (ImportStage.IMPORT, lambda: _import(infdb, config), None, False),
    ):
        utils.execute_stage(stage=stage, state=state, options=options, infdb=infdb,
                            fn=fn, cleanup_fn=cleanup, resumable=resumable)
    infdb.get_worker_logger().info("KWP NRW Oberhausen data loaded successfully.")
    return True
