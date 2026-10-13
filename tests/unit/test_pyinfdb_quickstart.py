"""Exercise the documented quickstart with controlled environment and DB I/O."""

import importlib
import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path
from unittest.mock import Mock, call

import pytest
import yaml
from pyinfdb import InfdbClient

QUICKSTART = Path(__file__).resolve().parents[2] / "docs/mkdocs/docs/api/pyinfdb/index.md"
DB_VALUES = {
    "host": "yaml-host",
    "exposed_port": 15432,
    "user": "yaml-user",
    "password": "yaml-password",
    "db": "yaml-db",
    "epsg": 25832,
}


def example(language):
    return re.findall(rf"```{language}[^\n]*\n(.*?)```", QUICKSTART.read_text(), re.S)


@pytest.mark.parametrize("override", [False, True])
def test_quickstart_configuration(tmp_path, monkeypatch, override):
    config = yaml.safe_load(example("yaml")[0])
    if override:
        tool = next(iter(config))
        config[tool]["hosts"]["postgres"].update(DB_VALUES)
    monkeypatch.chdir(tmp_path)
    config_dir = tmp_path / "configs"
    config_dir.mkdir()
    (config_dir / "config-my-tool.yml").write_text(yaml.safe_dump(config))
    expected = {key: f"env-{key}" for key in DB_VALUES}
    for key, value in expected.items():
        monkeypatch.setenv(f"SERVICES_POSTGRES_{key.upper()}", value)
    logger = Mock()
    logger_class = Mock(return_value=logger)
    monkeypatch.setattr(importlib.import_module("pyinfdb.infdb"), "InfdbLogger", logger_class)

    namespace = {}
    exec(example("python")[0], namespace)

    assert namespace["infdb"].get_db_parameters_dict() == (DB_VALUES if override else expected)
    logger_class.assert_called_once_with(log_path="logs/my_tool.log", level="INFO")
    assert namespace["log"] is logger.root_logger


def test_quickstart_executes_sql_file(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    sql = "CREATE TABLE quickstart (id integer);"
    (scripts / "setup_schema.sql").write_text(sql)
    client = InfdbClient.__new__(InfdbClient)
    client._passwords = ()
    client.cur = Mock()
    client.cur.fetchall.return_value = [(1,)]
    client.conn = Mock()
    client.log = Mock()
    infdb = Mock()
    infdb.connect.return_value = client
    log = Mock()

    exec(example("python")[1], {"infdb": infdb, "log": log})

    log.error.assert_not_called()
    assert client.cur.execute.call_args_list == [call("SELECT * FROM my_table LIMIT 5", None), call(sql)]
    client.conn.commit.assert_called_once_with()
    client.cur.close.assert_called_once_with()
    client.conn.close.assert_called_once_with()


@pytest.mark.parametrize("override", [False, True])
def test_quickstart_env_file(tmp_path, override):
    config = yaml.safe_load(example("yaml")[0])
    if override:
        config["my-tool"]["hosts"]["postgres"].update(DB_VALUES)
    config_dir = tmp_path / "configs"
    config_dir.mkdir()
    (config_dir / "config-my-tool.yml").write_text(yaml.safe_dump(config))
    (tmp_path / ".env").write_text(example("bash")[1])
    env = {key: value for key, value in os.environ.items() if not key.startswith("SERVICES_POSTGRES_")}
    env["PYTHONPATH"] = str(QUICKSTART.parents[5] / "src/infdb_package")
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    python = (
        example("python")[0]
        + """
import json
from pathlib import Path
try:
    Path("parameters.json").write_text(json.dumps(infdb.get_db_parameters_dict()))
finally:
    infdb.stop_logger()
"""
    )
    # Execute the documented export, followed by Python in the very same shell.
    shell = "\n".join(example("bash")[2:])
    command = f"{shell}\n{shlex.quote(sys.executable)} - <<'PYTHON'\n{python}\nPYTHON\n"
    result = subprocess.run(
        ["bash", "-e", "-c", command], cwd=tmp_path, env=env, capture_output=True, text=True, timeout=30
    )

    assert result.returncode == 0, result.stdout + result.stderr
    expected = {
        "host": "host.docker.internal",
        "exposed_port": "54328",
        "user": "infdb_user",
        "password": "infdb",
        "db": "infdb",
        "epsg": "25832",
    }
    assert json.loads((tmp_path / "parameters.json").read_text()) == (DB_VALUES if override else expected)
    assert (tmp_path / "logs/my_tool.log").is_file()
