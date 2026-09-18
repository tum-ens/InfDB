"""DWD GeoPackage loader with dynamic layer discovery and staged recovery."""

import json
import re
import shutil
from pathlib import Path

from pyinfdb import InfDB
from sqlalchemy import MetaData, Table
from sqlalchemy.schema import CreateSchema

from . import utils
from .import_state import ImportMode, ImportStage, ImportState

NAME = "dwd"


def _identifier(value, label):
    value = str(value)
    if not re.fullmatch(r"[A-Za-z0-9_]+", value):
        raise ValueError(f"Invalid {label}: {value!r}")
    return value


def _get_config(infdb: InfDB):
    source = [infdb.get_toolname(), "sources", NAME]
    url = infdb.get_config_value(source + ["url"])
    if not isinstance(url, str) or not url:
        raise ValueError("DWD URL is required")
    filename = utils.get_file_from_url(url)[0]
    if not filename or Path(filename).name != filename:
        raise ValueError("DWD URL must provide a safe filename")
    schema = _identifier(infdb.get_config_value(source + ["schema"]), "schema")
    prefix = str(infdb.get_config_value(source + ["prefix"]) or NAME)
    _identifier(prefix, "prefix")
    protocol = str(infdb.get_config_value(source + ["protocol"]) or "http").lower()
    if protocol not in ("http", "https", "webdav"):
        raise ValueError(f"Unsupported DWD protocol: {protocol}")
    scope_value = infdb.get_config_value(source + ["scope"])
    scope = True if scope_value is None else bool(scope_value)
    base = Path(infdb.get_config_path(source + ["path", "base"], type="loader"))
    work = base / "dwd_work"
    return {
        "base": base, "work": work, "file": base / filename,
        "state_file": work / "import_state.json", "selection_file": work / "selection.json",
        "url": url, "filename": filename, "protocol": protocol,
        "username": infdb.get_config_value(source + ["username"]),
        "schema": schema, "prefix": prefix, "scope": scope,
        "layers": None, "tables": None,
    }


def _setup(config):
    config["work"].mkdir(parents=True, exist_ok=True)


def _target_names(config, layers):
    names = []
    for layer in layers:
        if not isinstance(layer, str) or not layer:
            raise ValueError("DWD returned an invalid layer name")
        target = f"{config['prefix']}_{layer}".lower().replace("-", "_").replace("#", "_")
        _identifier(target, "DWD target table")
        names.append(target)
    if len(set(names)) != len(names) or any(len(name.encode()) > 63 for name in names):
        raise ValueError("DWD target names collide or exceed PostgreSQL's 63-byte limit")
    return names


def _discover(infdb, config):
    layers = utils.get_gpkg_layers(str(config["file"]))
    if not layers:
        raise ValueError(f"DWD GeoPackage contains no layers: {config['file']}")
    config["layers"] = layers
    config["tables"] = _target_names(config, layers)
    selection = {key: config[key] for key in ("url", "protocol", "schema", "prefix", "scope", "layers", "tables")}
    path = config["selection_file"]
    if path.exists():
        if json.loads(path.read_text(encoding="utf-8")) != selection:
            raise ValueError("DWD discovered layers changed; use OVERWRITE")
    else:
        temporary = path.with_suffix(".json.tmp")
        temporary.write_text(json.dumps(selection, indent=2), encoding="utf-8")
        temporary.replace(path)

def _load_selection(config, state):
    path = config["selection_file"]

    if not path.exists():
        stages = state.state.get("stages", {})

        # Selection is created during MODIFY, after DOWNLOAD.
        if any(
            str(stage) in stages
            for stage in (ImportStage.MODIFY, ImportStage.IMPORT)
        ):
            raise ValueError(
                "DWD selection metadata is missing after layer discovery; "
                "cannot safely recover database targets"
            )

        return False

    selection = json.loads(path.read_text(encoding="utf-8"))
    expected = {
        "url": config["url"],
        "protocol": config["protocol"],
        "schema": config["schema"],
        "prefix": config["prefix"],
        "scope": config["scope"],
    }

    if any(selection.get(key) != value for key, value in expected.items()):
        raise ValueError("DWD configuration changed; use OVERWRITE")

    config["layers"] = selection.get("layers")
    config["tables"] = selection.get("tables")

    if not isinstance(config["layers"], list) or not isinstance(config["tables"], list):
        raise ValueError("Invalid DWD selection metadata")

    if config["tables"] != _target_names(config, config["layers"]):
        raise ValueError("Invalid DWD target selection")

    return True


def _download(infdb, config):
    username, token = None, None
    if config["protocol"] == "webdav":
        username = config["username"]
        token = infdb.get_env_variable("WEBDAV_NEED_INTERNAL_ACCESS_TOKEN")
        if not username or not token:
            raise ValueError("DWD WebDAV requires username and access token")
    utils.download_files([config["url"]], str(config["file"]), infdb,
                         protocol=config["protocol"], username=username,
                         access_token=token, destination_is_file=True)
    if not config["file"].is_file() or config["file"].stat().st_size == 0:
        raise IOError(f"DWD GeoPackage is missing or empty: {config['file']}")


def _clean_database_target(infdb, config):
    metadata = MetaData(schema=config["schema"])
    with infdb.get_db_engine().begin() as connection:
        for table in config["tables"] or []:
            Table(table, metadata).drop(connection, checkfirst=True)


def _import(infdb, config):
    if not config.get("layers"):
        raise ValueError("DWD layer selection is empty")
    _clean_database_target(infdb, config)
    with infdb.get_db_engine().begin() as connection:
        connection.execute(CreateSchema(config["schema"], if_not_exists=True))
    utils.import_layers(str(config["file"]), config["layers"], config["schema"], infdb,
                        prefix=config["prefix"], scope=config["scope"], overwrite=True)


def _cleanup_all(infdb, config, state):
    _clean_database_target(infdb, config)
    state.reset(remove_file=True)
    if config["work"].exists():
        shutil.rmtree(config["work"])
    for suffix in ("", ".part", ".download.json", ".download.json.tmp"):
        Path(str(config["file"]) + suffix).unlink(missing_ok=True)


def load(infdb: InfDB) -> bool:
    """Run RESUME, OVERWRITE or CLEAN for the dynamically discovered DWD layers."""
    if not utils.if_active(NAME, infdb):
        return True
    config = _get_config(infdb)
    options = utils.get_import_options(infdb, NAME)
    config["base"].mkdir(parents=True, exist_ok=True)
    _setup(config)
    state = ImportState(path=config["state_file"], loader=NAME)
    if options.mode in (ImportMode.CLEAN, ImportMode.OVERWRITE):
        _load_selection(config, state)
        _cleanup_all(infdb, config, state)

        if options.mode == ImportMode.CLEAN:
            return True

        _setup(config)
        state = ImportState(path=config["state_file"], loader=NAME)
    _load_selection(config, state)
    for stage, fn, cleanup, resumable in (
        (ImportStage.SETUP, lambda: _setup(config), None, False),
        (ImportStage.DOWNLOAD, lambda: _download(infdb, config), None, True),
        (ImportStage.MODIFY, lambda: _discover(infdb, config), None, False),
        (ImportStage.IMPORT, lambda: _import(infdb, config), None, False),
    ):
        utils.execute_stage(stage=stage, state=state, options=options, infdb=infdb,
                            fn=fn, cleanup_fn=cleanup, resumable=resumable)
    infdb.get_worker_logger().info("DWD data loaded successfully")
    return True
