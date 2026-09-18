"""Gebäude Neuburg GeoPackage loader with staged recovery."""

import json
import re
import shutil
from pathlib import Path

from pyinfdb import InfDB
from sqlalchemy import MetaData, Table
from sqlalchemy.schema import CreateSchema

from . import utils
from .import_state import ImportMode, ImportStage, ImportState

NAME = "gebaeude-neuburg"


def _identifier(value, label):
    value = str(value)
    if not re.fullmatch(r"[A-Za-z0-9_]+", value):
        raise ValueError(f"Invalid {label}: {value!r}")
    return value


def _get_config(infdb: InfDB):
    source = [infdb.get_toolname(), "sources", NAME]
    url = infdb.get_config_value(source + ["url"])
    if not isinstance(url, str) or not url:
        raise ValueError("Gebäude Neuburg URL is required")
    
    filename = utils.get_file_from_url(url)[0]
    if not filename or Path(filename).name != filename:
        raise ValueError("Gebäude Neuburg URL must provide a safe filename")
    
    layers = infdb.get_config_value(source + ["layer"]) or []
    if isinstance(layers, str):
        layers = [layers]
    
    if not layers or any(not isinstance(layer, str) or not layer for layer in layers):
        raise ValueError("Gebäude Neuburg requires at least one configured layer")
    if len(set(layers)) != len(layers):
        raise ValueError("Duplicate Gebäude Neuburg layers")
    
    schema = _identifier(infdb.get_config_value(source + ["schema"]), "schema")
    prefix = str(infdb.get_config_value(source + ["prefix"]) or "")
    if prefix:
        _identifier(prefix, "prefix")
    tables = [(f"{prefix}_{layer}" if prefix else layer).lower().replace("-", "_") for layer in layers]
    if len(set(tables)) != len(tables) or any(len(table.encode()) > 63 for table in tables):
        raise ValueError("Gebäude Neuburg target tables collide or exceed PostgreSQL's 63-byte limit")
    base = Path(infdb.get_config_path(source + ["path", "base"], type="loader"))
    
    return {
        "base": base, "work": base / "gebaeude_neuburg_work",
        "file": base / filename, "filename": filename,
        "state_file": base / "gebaeude_neuburg_work" / "import_state.json",
        "selection_file": base / "gebaeude_neuburg_work" / "selection.json",
        "url": url, "protocol": infdb.get_config_value(source + ["protocol"]) or "http",
        "username": infdb.get_config_value(source + ["username"]),
        "layers": list(layers), "tables": tables, "schema": schema, "prefix": prefix,
        "epsg": (infdb.get_db_parameters_dict() or {}).get("epsg"),
    }


def _setup(config):
    config["work"].mkdir(parents=True, exist_ok=True)


def _check_selection(config, state):
    selection = {key: config[key] for key in ("url", "protocol", "username", "layers", "tables", "schema", "prefix", "epsg")}
    path = config["selection_file"]
    if path.exists():
        if json.loads(path.read_text(encoding="utf-8")) != selection:
            raise ValueError("Gebäude Neuburg configuration changed; use OVERWRITE")
    elif state.state.get("stages"):
        raise ValueError("Selection file is missing; use OVERWRITE")
    else:
        temp = path.with_suffix(".json.tmp")
        temp.write_text(json.dumps(selection, indent=2), encoding="utf-8")
        temp.replace(path)


def _download(infdb: InfDB, config):
    username, token = None, None
    if str(config["protocol"]).lower() == "webdav":
        username = config["username"]
        token = infdb.get_env_variable("WEBDAV_NEED_INTERNAL_ACCESS_TOKEN")
        if not username or not token:
            raise ValueError("WebDAV requires configured username and access token")
    
    utils.download_files(
        [config["url"]], str(config["file"]), infdb,
        protocol=config["protocol"], username=username, access_token=token,
        destination_is_file=True,
    )
    if not config["file"].is_file() or config["file"].stat().st_size == 0:
        raise IOError(f"Gebäude Neuburg file is missing or empty: {config['file']}")


def _modify(infdb: InfDB, config):
    # Probe every configured layer before database cleanup. ogrinfo exits nonzero
    # when the layer is absent or the GeoPackage is unreadable.
    for layer in config["layers"]:
        if utils.do_cmd(infdb, ["ogrinfo", "-ro", "-so", str(config["file"]), layer]) != 0:
            raise RuntimeError(f"Cannot read configured GeoPackage layer: {layer}")


def _clean_database_target(infdb: InfDB, config):
    metadata = MetaData(schema=config["schema"])
    with infdb.get_db_engine().begin() as connection:
        for table in config["tables"]:
            Table(table, metadata).drop(connection, checkfirst=True)


def _import(infdb: InfDB, config):
    _clean_database_target(infdb, config)
    with infdb.get_db_engine().begin() as connection:
        connection.execute(CreateSchema(config["schema"], if_not_exists=True))
    utils.import_layers(
        str(config["file"]), config["layers"], config["schema"], infdb,
        prefix=config["prefix"], layer_names=config["layers"], scope=True, overwrite=True,
    )


def _cleanup_all(infdb: InfDB, config, state):
    _clean_database_target(infdb, config)
    state.reset(remove_file=True)
    if config["work"].exists():
        shutil.rmtree(config["work"])
    for suffix in ("", ".part", ".download.json", ".download.json.tmp"):
        Path(str(config["file"]) + suffix).unlink(missing_ok=True)


def load(infdb: InfDB) -> bool:
    """Run RESUME, OVERWRITE or CLEAN for the configured GeoPackage."""
    if not utils.if_active(NAME, infdb):
        return True
    config = _get_config(infdb)
    options = utils.get_import_options(infdb, NAME)
    config["base"].mkdir(parents=True, exist_ok=True)
    _setup(config)
    state = ImportState(path=config["state_file"], loader=NAME)
    if options.mode in (ImportMode.CLEAN, ImportMode.OVERWRITE):
        _cleanup_all(infdb, config, state)
        if options.mode == ImportMode.CLEAN:
            return True
        _setup(config)
        state = ImportState(path=config["state_file"], loader=NAME)
    _check_selection(config, state)
    for stage, fn, cleanup, resumable in (
        (ImportStage.SETUP, lambda: _setup(config), None, False),
        (ImportStage.DOWNLOAD, lambda: _download(infdb, config), None, True),
        (ImportStage.MODIFY, lambda: _modify(infdb, config), None, False),
        (ImportStage.IMPORT, lambda: _import(infdb, config), None, False),
    ):
        utils.execute_stage(stage=stage, state=state, options=options, infdb=infdb,
                            fn=fn, cleanup_fn=cleanup, resumable=resumable)
    infdb.get_worker_logger().info("Gebäude Neuburg data loaded successfully")
    return True
