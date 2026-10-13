"""Metadata export must keep the catalog/schema/table tuple contract and start its CLI."""

import importlib.util
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest

ROOT = Path(__file__).resolve().parents[2]
PATH = ROOT / "tools/infdb-metadata/src/infdb_metadata.py"


def load_metadata():
    spec = importlib.util.spec_from_file_location("metadata_contracts", PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("use_client", [False, True])
def test_metadata_export_handles_catalog_schema_table_rows(monkeypatch, use_client):
    module = load_metadata()
    monkeypatch.setenv("DB_NAME", "fixture_db")
    rows = [
        [("fixture_db", "basedata")],
        [("fixture_db", "basedata", "buildings", "BASE TABLE")],
        [("fixture_db", "basedata", "buildings", "id", "integer", "NO", None, 1)],
        [("id",)],
    ]
    if use_client:
        client = Mock()
        client.execute_query.side_effect = rows
        data = module.fetch_metadata_infdb(Mock(), client)
    else:
        cursor = Mock()
        cursor.fetchall.side_effect = rows
        conn = Mock()
        conn.cursor.return_value = cursor
        conn.get_dsn_parameters.return_value = {"dbname": "fixture_db"}
        data = module.fetch_metadata(Mock(), conn)
        cursor.close.assert_called_once()
    table = data["schemas"][0]["tables"][0]
    assert table["table_name"] == "buildings"
    assert table["primary_key"][0]["column_name"] == "id"
    assert table["columns"][0]["is_nullable"] is False


def test_metadata_cli_help_does_not_require_database_credentials():
    env = dict(os.environ, PYTHONPATH=str(ROOT / "src/infdb_package"))
    result = subprocess.run([sys.executable, str(PATH), "--help"], capture_output=True, text=True, env=env, check=False)
    assert result.returncode == 0, result.stderr
    assert "--schemas" in result.stdout
