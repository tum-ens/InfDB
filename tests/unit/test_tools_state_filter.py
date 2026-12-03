"""Unit tests for federal-state AGS filtering in tools/tools.py."""

from __future__ import annotations

import argparse
import importlib.util
import sys
from pathlib import Path
from types import ModuleType

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
TOOLS_PY = REPO_ROOT / "tools" / "tools.py"


def _load_tools_module() -> ModuleType:
    spec = importlib.util.spec_from_file_location("infdb_tools_cli", TOOLS_PY)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_parse_state_prefix_accepts_valid_states() -> None:
    tools = _load_tools_module()
    assert tools.parse_state_prefix("01") == "01"
    assert tools.parse_state_prefix(" 09 ") == "09"
    assert tools.parse_state_prefix("16") == "16"


@pytest.mark.parametrize("raw", ["", "00", "17", "9", "091", "BY", "-1", "²²"])
def test_parse_state_prefix_rejects_invalid_values(raw: str) -> None:
    tools = _load_tools_module()
    with pytest.raises(argparse.ArgumentTypeError):
        tools.parse_state_prefix(raw)


def test_filter_ags_by_state_filters_and_normalizes() -> None:
    tools = _load_tools_module()
    codes = [" 09185149 ", "09162000", "05315000", "11000000"]
    assert tools.filter_ags_by_state(codes, None) == ["09185149", "09162000", "05315000", "11000000"]
    assert tools.filter_ags_by_state(codes, "09") == ["09185149", "09162000"]
    assert tools.filter_ags_by_state(codes, "02") == []


def test_parse_arguments_state_and_ags_list_are_mutually_exclusive() -> None:
    tools = _load_tools_module()
    args = tools.parse_arguments(["-p", "linear", "--state", "09", "--db-host", "localhost"])
    assert args.profile == "linear"
    assert args.state_prefix == "09"
    assert args.ags_list is None

    args_alias = tools.parse_arguments(["-t", "ro-heat", "--state-prefix", "05", "--db-host", "localhost"])
    assert args_alias.state_prefix == "05"

    with pytest.raises(SystemExit):
        tools.parse_arguments(["-p", "linear", "-a", "09185149", "-s", "09", "--db-host", "localhost"])


def test_empty_state_selection_checked_before_clean_drops_schemas() -> None:
    source = TOOLS_PY.read_text(encoding="utf-8")
    check_pos = source.index("if not todo_ags:")
    drop_pos = source.index("DROP SCHEMA IF EXISTS basedata CASCADE;")
    assert check_pos < drop_pos


def test_host_db_default_maps_docker_bridge_alias_to_localhost(monkeypatch: pytest.MonkeyPatch) -> None:
    tools = _load_tools_module()
    monkeypatch.delenv("INFDB_BENCHMARK_DB_HOST", raising=False)
    monkeypatch.setenv("SERVICES_POSTGRES_HOST", "host.docker.internal")
    args = tools.parse_arguments(["-p", "linear", "-a", "09185149"])
    assert args.db_host == "localhost"

    monkeypatch.setenv("INFDB_BENCHMARK_DB_HOST", "db.example.org")
    args_override = tools.parse_arguments(["-p", "linear", "-a", "09185149"])
    assert args_override.db_host == "db.example.org"
