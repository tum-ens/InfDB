"""Run real service/tool functions with database and subprocess boundaries replaced."""

import importlib.util
import io
import logging
import os
import shlex
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock
from urllib.parse import quote

import psycopg2
import pyinfdb
import pytest

ROOT = Path(__file__).resolve().parents[2]
PASSWORD = "B01-consumer-fixture:p@ss 'word"


class ProcessResult(SimpleNamespace):
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def load_module(path, name):
    if path.startswith("services/infdb-import/src/"):
        parent = ModuleType(name + "_package")
        parent.__path__ = [str(ROOT / "services/infdb-import/src")]
        sys.modules[parent.__name__] = parent
        name = parent.__name__ + ".utils"
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def log():
    logger = logging.Logger("consumer-redaction-test", logging.DEBUG)
    stream = io.StringIO()
    logger.addHandler(logging.StreamHandler(stream))
    return logger, stream


@pytest.fixture
def infdb(log):
    return SimpleNamespace(
        get_worker_logger=lambda: log[0],
        get_logger=lambda: log[0],
        get_db_parameters_dict=lambda: {"password": PASSWORD},
    )


@pytest.fixture
def import_utils(monkeypatch):
    # Only unused optional download/parsing dependencies are replaced. The real
    # pyinfdb, SQLAlchemy, GeoPandas and psycopg2 imports must still succeed.
    monkeypatch.setitem(sys.modules, "chardet", ModuleType("chardet"))
    monkeypatch.setitem(sys.modules, "requests", ModuleType("requests"))
    monkeypatch.setitem(sys.modules, "bs4", SimpleNamespace(BeautifulSoup=Mock()))
    monkeypatch.setitem(sys.modules, "pySmartDL", SimpleNamespace(SmartDL=Mock()))
    return load_module("services/infdb-import/src/utils.py", "db_redaction_import_utils")


@pytest.mark.parametrize(
    "cmd,shell",
    [
        (["citydb", "import", "-p", PASSWORD, "-P", "5432"], False),
        (["docker", "run", "-e", f"POSTGRES_PASSWORD={PASSWORD}"], False),
        (["psql", f"postgresql://user:{quote(PASSWORD, safe='')}@db.example/db"], False),
        (f"PGPASSWORD={shlex.quote(PASSWORD)} pg_dump -h db.example", True),
        (f'raster2pgsql file | psql "postgresql://user:{quote(PASSWORD, safe="")}@db.example/db"', True),
    ],
)
def test_import_commands_and_child_output(import_utils, infdb, log, monkeypatch, cmd, shell):
    process = ProcessResult(stdout=iter([f"driver echoed {PASSWORD}\n"]), wait=lambda: 0)
    popen = Mock(return_value=process)
    monkeypatch.setattr(import_utils.subprocess, "Popen", popen)
    assert import_utils.infdb_do_cmd(infdb, cmd, is_shell_interpreted=shell) == 0
    assert popen.call_args.args[0] == ("set -o pipefail; " + cmd if shell else cmd)
    assert popen.call_args.kwargs["shell"] == shell
    output = log[1].getvalue()
    assert PASSWORD not in output
    assert repr(PASSWORD)[1:-1] not in output
    assert "***" in output
    assert "Command completed successfully" in output


@pytest.mark.parametrize("command", ["pgpassword", "citydb"])
def test_shellquoted_password_is_fully_masked_in_command_info(
    import_utils,
    infdb,
    log,
    monkeypatch,
    command,
):
    password = "prefix'word whole_secret_tail"
    quoted = shlex.quote(password)
    if command == "pgpassword":
        cmd = f"PGPASSWORD={quoted} pg_dump -h db.example"
    else:
        cmd = f"citydb import -p {quoted} -P 5432"
    monkeypatch.setenv("PGPASSWORD", password)
    env = dict(os.environ)
    # No stdout echo: the INFO command diagnostic itself must catch the leak.
    process = ProcessResult(stdout=iter([]), wait=lambda: 0)
    popen = Mock(return_value=process)
    monkeypatch.setattr(import_utils.subprocess, "Popen", popen)
    assert import_utils.infdb_do_cmd(infdb, cmd, is_shell_interpreted=True) == 0
    assert popen.call_args.args[0] == "set -o pipefail; " + cmd
    assert popen.call_args.kwargs["shell"] is True
    assert popen.call_args.kwargs["env"] is None
    assert dict(os.environ) == env
    output = log[1].getvalue()
    assert "Executing external command:" in output
    for fragment in (password, quoted, "prefix", "word", "whole_secret_tail"):
        assert fragment not in output


def test_ogr2ogr_connection_and_env_are_unchanged(import_utils, infdb, log, monkeypatch):
    command = ["ogr2ogr", "-f", "PostgreSQL", f"PG:host=db.example password={PASSWORD}", "input.gpkg"]
    env_password = "B01-extra-env-fixture"
    process = ProcessResult(stdout=iter([f"driver echoed {env_password}\n"]), wait=lambda: 0)
    popen = Mock(return_value=process)
    monkeypatch.setattr(import_utils.subprocess, "Popen", popen)
    import_utils._ogr2ogr(command, infdb, env_extra={"PGPASSWORD": env_password})
    assert popen.call_args.args[0] == command
    assert popen.call_args.kwargs["env"]["PGPASSWORD"] == env_password
    output = log[1].getvalue()
    assert PASSWORD not in output
    assert env_password not in output
    assert "db.example" in output


def test_command_start_exception_is_safe(import_utils, infdb, monkeypatch):
    command = f"postgresql://user:{quote(PASSWORD, safe='')}@db.example/db"
    error = FileNotFoundError(2, "missing executable", command)
    monkeypatch.setattr(import_utils.subprocess, "Popen", Mock(side_effect=error))
    with pytest.raises(FileNotFoundError) as caught:
        import_utils.infdb_do_cmd(infdb, [command])
    assert PASSWORD not in str(caught.value)
    assert caught.value.errno == 2


def test_non_database_command_does_not_load_db_config(import_utils, infdb, monkeypatch):
    infdb.get_db_parameters_dict = Mock(side_effect=AssertionError("DB config must not be read"))
    process = ProcessResult(stdout=iter([]), wait=lambda: 0)
    monkeypatch.setattr(import_utils.subprocess, "Popen", Mock(return_value=process))
    assert import_utils.do_cmd(infdb, ["aria2c", "https://example.invalid/data"]) == 0


def test_fdw_remote_password_in_error(monkeypatch, infdb, log):
    module = load_module("services/infdb-import/src/infdb_fdw_setup.py", "db_redaction_fdw")
    config = {
        "central_db": {"host": "db.example", "port": "5432", "db": "db", "user": "user", "password": PASSWORD},
        "foreign_schema": "opendata",
        "local_schema": "opendata_fdw",
    }
    infdb.get_toolname = lambda: "import"
    infdb.get_config_value = lambda keys: config
    db = Mock()
    db.__enter__ = Mock(return_value=db)
    db.__exit__ = Mock(return_value=False)
    db.execute_query.side_effect = [
        None,
        None,
        psycopg2.OperationalError(f"remote rejected {PASSWORD}"),
        None,
        None,
        None,
    ]
    infdb.connect = lambda: db
    with pytest.raises(psycopg2.OperationalError) as caught:
        module.setup_fdw(infdb)
    assert PASSWORD not in str(caught.value)
    assert PASSWORD not in log[1].getvalue()
    assert "FDW setup failed" in log[1].getvalue()


@pytest.mark.parametrize("tool", ["framework", "sunpot"])
def test_direct_sqlalchemy_tools_use_safe_urls(monkeypatch, infdb, tool):
    import sqlalchemy

    params = {"user": "user", "password": PASSWORD, "host": "db.example", "port": "5432", "database": "db"}
    infdb.get_db_parameters_dict = lambda: params
    if tool == "framework":
        module = load_module("tools/_framework/src/demo.py", "db_redaction_demo")

        def action():
            return module.database_demo_sqlalchemy(infdb)
    else:
        import dotenv

        monkeypatch.setattr(dotenv, "load_dotenv", Mock())
        monkeypatch.setenv("SUNSET_DIR", "/unused-fixture-output")
        module = load_module("tools/sunpot/exporter.py", "db_redaction_sunpot")
        monkeypatch.setenv("CITYDBV4_PASSWORD", PASSWORD)
        action = module.export_to_csv

    # Stop at engine creation, before any database/filesystem work.
    class Stop(Exception):
        pass

    create_engine = Mock(side_effect=Stop())
    monkeypatch.setattr(module, "create_engine", create_engine)
    with pytest.raises(Stop):
        action()
    url = create_engine.call_args.args[0]
    assert isinstance(url, sqlalchemy.engine.URL)
    assert url.password == PASSWORD
    assert PASSWORD not in str(url)
    assert "***" in str(url)


@pytest.mark.parametrize("operation", ["scope", "envelope", "csv"])
def test_direct_import_connections_redact_errors(import_utils, infdb, monkeypatch, tmp_path, operation):
    params = {
        "password": PASSWORD,
        "user": "user",
        "db": "db",
        "host": "db.example",
        "exposed_port": "5432",
        "epsg": 25832,
    }
    infdb.get_db_parameters_dict = lambda: params
    infdb.get_toolname = lambda: "import"
    infdb.get_config_value = lambda keys: ["09162"]
    connect = Mock(side_effect=psycopg2.OperationalError(f"driver echoed {PASSWORD}"))
    monkeypatch.setattr(import_utils.psycopg2, "connect", connect)
    from pyinfdb.client import InfdbClient

    infdb.connect = lambda: InfdbClient(SimpleNamespace(get_db_parameters=lambda: params), infdb.get_logger())
    if operation == "scope":

        def action():
            return import_utils.fetch_scope_ags_from_db(infdb)
    elif operation == "envelope":
        monkeypatch.setattr(import_utils, "fetch_scope_ags_from_db", lambda infdb: ["09162"])

        def action():
            return import_utils.get_envelop(infdb)
    else:
        path = tmp_path / "points.csv"
        path.write_text("x;y\n1;2\n", encoding="utf-8")

        def action():
            return import_utils.fast_copy_points_csv(infdb, str(path), "opendata", "points", "x", "y")

    with pytest.raises(psycopg2.OperationalError) as caught:
        action()
    assert PASSWORD not in str(caught.value)
    assert connect.call_args.kwargs["password"] == PASSWORD


@pytest.mark.parametrize("use_url", [False, True])
def test_metadata_connection_diagnostics(monkeypatch, log, use_url):
    module = load_module("tools/infdb-metadata/src/infdb_metadata.py", "db_redaction_metadata")
    url = f"postgresql://user:{quote(PASSWORD, safe='')}@db.example/db"
    if use_url:
        monkeypatch.delenv("DB_PASSWORD", raising=False)
    else:
        monkeypatch.setenv("DB_PASSWORD", PASSWORD)
    monkeypatch.setenv("DB_USER", "user")
    monkeypatch.setenv("DB_NAME", "fixture_db")
    if use_url:
        monkeypatch.setenv("DB_URL", url)
    else:
        monkeypatch.delenv("DB_URL", raising=False)
    connect = Mock(side_effect=psycopg2.OperationalError(f"connection failed: {url}"))
    monkeypatch.setattr(module.psycopg2, "connect", connect)
    with pytest.raises(psycopg2.OperationalError) as caught:
        module.get_conn(log[0])
    log[0].error("metadata failed: %s", caught.value)
    assert PASSWORD not in str(caught.value)
    assert repr(PASSWORD)[1:-1] not in log[1].getvalue()
    if use_url:
        connect.assert_called_once_with(url)
    else:
        assert connect.call_args.kwargs["password"] == PASSWORD


@pytest.mark.parametrize("watcher", ["postgrest", "pygeoapi"])
@pytest.mark.parametrize("error_type", [psycopg2.OperationalError, ValueError])
def test_watcher_error_output(monkeypatch, infdb, log, capsys, watcher, error_type):
    # psycopg3 is the DB boundary here, including its annotated connection types.
    class Connection:
        def __class_getitem__(cls, item):
            return cls

    connect = Mock(side_effect=error_type(f"driver echoed {PASSWORD}"))
    driver = ModuleType("psycopg")
    driver.connect = connect
    driver.OperationalError = psycopg2.OperationalError
    driver.Connection = driver.Cursor = Connection
    driver.sql = ModuleType("psycopg.sql")
    monkeypatch.setitem(sys.modules, "psycopg", driver)
    monkeypatch.setitem(sys.modules, "psycopg.rows", SimpleNamespace(dict_row=object()))
    monkeypatch.setattr(pyinfdb, "InfDB", lambda **kwargs: infdb)
    folder = f"services/infdb-api/{watcher}/workspaces/" + ("pgrstwatch" if watcher == "postgrest" else "pygeowatch")
    utils = load_module(f"{folder}/utils.py", "db_redaction_watcher_utils")
    monkeypatch.setattr(utils, "read_env", lambda key, *args, **kwargs: PASSWORD if "PASSWORD" in key else "1234")
    monkeypatch.setitem(sys.modules, "utils", utils)
    filename = (
        "watch_and_update_postgrest_conf.py" if watcher == "postgrest" else ("watch_and_generate_pygeoapi_config.py")
    )
    module = load_module(f"{folder}/{filename}", "db_redaction_watcher")
    if watcher == "postgrest":
        monkeypatch.setattr(module, "ensure_conf_exists", Mock())

    def stop_loop(seconds):
        raise KeyboardInterrupt

    monkeypatch.setattr(module.time, "sleep", stop_loop)
    with pytest.raises(KeyboardInterrupt):
        (module.loop if watcher == "postgrest" else module.listen_and_rebuild)()
    assert PASSWORD in connect.call_args.args[0]
    output = log[1].getvalue() + capsys.readouterr().out
    assert PASSWORD not in output
    assert "driver echoed" in output
    assert "***" in output
