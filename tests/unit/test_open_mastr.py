"""Unit tests for services/infdb-import/src/open_mastr.py (MR !152)."""

from __future__ import annotations

import importlib.util
import logging
import os
import sys
import types
from pathlib import Path
from unittest.mock import MagicMock

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]


def _load_open_mastr_module():
    # Create lightweight package stub so `from . import utils` resolves cleanly.
    pkg_name = "_open_mastr_test_pkg"
    pkg = types.ModuleType(pkg_name)
    pkg.__path__ = [str(ROOT / "services/infdb-import/src")]
    utils_stub = types.ModuleType(f"{pkg_name}.utils")
    utils_stub.if_active = lambda name, infdb: True  # type: ignore[attr-defined]
    sys.modules[pkg_name] = pkg
    sys.modules[f"{pkg_name}.utils"] = utils_stub

    spec = importlib.util.spec_from_file_location(
        f"{pkg_name}.open_mastr",
        ROOT / "services/infdb-import/src/open_mastr.py",
    )
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_open_mastr_default_config_is_not_active() -> None:
    cfg = yaml.safe_load((ROOT / "configs/config-infdb-import.yml.template").read_text(encoding="utf-8"))
    assert cfg["infdb-import"]["sources"]["open_mastr"]["status"] == "not-active"


def test_quote_ident_escapes_embedded_quotes() -> None:
    mod = _load_open_mastr_module()
    assert mod._quote_ident("open_mastr") == '"open_mastr"'
    assert mod._quote_ident('bad"name') == '"bad""name"'
    with pytest.raises(ValueError):
        mod._quote_ident("")


def test_load_sets_number_of_processes_as_string(monkeypatch: pytest.MonkeyPatch) -> None:
    mod = _load_open_mastr_module()
    # Set sentinels via monkeypatch so pytest restores/cleans both vars after the test.
    monkeypatch.setenv("NUMBER_OF_PROCESSES", "")
    monkeypatch.setenv("USE_RECOMMENDED_NUMBER_OF_PROCESSES", "")
    monkeypatch.delenv("NUMBER_OF_PROCESSES", raising=False)
    monkeypatch.delenv("USE_RECOMMENDED_NUMBER_OF_PROCESSES", raising=False)

    infdb = MagicMock()
    infdb.get_toolname.return_value = "infdb-import"
    infdb.get_config_value.return_value = 4  # YAML integer

    called: list[str] = []
    monkeypatch.setattr(mod, "download_and_import_mastr_data", lambda _i: called.append("download"))
    monkeypatch.setattr(mod, "add_geom_from_long_lat_schema", lambda _i: called.append("geom"))

    mod.load(infdb)

    assert os.environ["NUMBER_OF_PROCESSES"] == "4"
    assert os.environ["USE_RECOMMENDED_NUMBER_OF_PROCESSES"] == "False"
    assert called == ["download", "geom"]


def test_add_geom_from_long_lat_schema_reuses_single_engine() -> None:
    mod = _load_open_mastr_module()

    conn = MagicMock()
    conn.execute.return_value.fetchall.return_value = [("wind",), ("solar",)]
    conn.execute.return_value.rowcount = 5

    ctx = MagicMock()
    ctx.__enter__.return_value = conn
    ctx.__exit__.return_value = False

    engine = MagicMock()
    engine.connect.return_value = ctx
    engine.begin.return_value = ctx

    infdb = MagicMock()
    infdb.get_toolname.return_value = "infdb-import"
    infdb.get_config_value.return_value = "open_mastr"
    infdb.get_worker_logger.return_value = logging.getLogger("test_open_mastr")
    infdb.get_db_engine.return_value = engine

    mod.add_geom_from_long_lat_schema(infdb)

    # Engine must be created exactly once for the schema + all matching tables.
    assert infdb.get_db_engine.call_count == 1
    assert engine.begin.call_count == 2


def test_add_geom_from_long_lat_table_reraises_db_errors() -> None:
    mod = _load_open_mastr_module()

    engine = MagicMock()
    engine.begin.side_effect = RuntimeError("db unavailable")

    infdb = MagicMock()
    infdb.get_toolname.return_value = "infdb-import"
    infdb.get_config_value.return_value = "open_mastr"
    infdb.get_worker_logger.return_value = logging.getLogger("test_open_mastr")

    with pytest.raises(RuntimeError, match="db unavailable"):
        mod.add_geom_from_long_lat_table(infdb, "wind", engine=engine)
