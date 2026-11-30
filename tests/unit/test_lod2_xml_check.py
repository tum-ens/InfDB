"""Unit tests for the LoD2 XML well-formedness check (valid, broken, missing, and XXE safety)."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import patch

import pyinfdb

SOURCE = Path(__file__).resolve().parents[2] / "services" / "infdb-import" / "src"


def _load_lod2():
    package = ModuleType("lod2_fixture")
    package.__path__ = [str(SOURCE)]
    dependencies = {
        "lod2_fixture": package,
        "chardet": ModuleType("chardet"),
        "geopandas": SimpleNamespace(GeoDataFrame=object),
        "psycopg2": ModuleType("psycopg2"),
        "requests": ModuleType("requests"),
        "bs4": SimpleNamespace(BeautifulSoup=object),
        "pySmartDL": SimpleNamespace(SmartDL=object),
        "pyinfdb": pyinfdb,
    }
    with patch.dict(sys.modules, dependencies):
        for name in ("utils", "lod2"):
            spec = importlib.util.spec_from_file_location(f"{package.__name__}.{name}", SOURCE / f"{name}.py")
            assert spec is not None and spec.loader is not None
            module = importlib.util.module_from_spec(spec)
            sys.modules[spec.name] = module
            spec.loader.exec_module(module)
    return module


def test_lod2_is_valid_xml_accepts_valid_and_rejects_broken_or_missing(tmp_path: Path) -> None:
    lod2 = _load_lod2()
    valid = tmp_path / "valid.gml"
    valid.write_text('<?xml version="1.0"?><CityModel><member/></CityModel>', encoding="utf-8")
    assert lod2._is_valid_xml(str(valid)) is True

    truncated = tmp_path / "truncated.gml"
    truncated.write_text('<?xml version="1.0"?><CityModel><member>', encoding="utf-8")
    assert lod2._is_valid_xml(str(truncated)) is False

    assert lod2._is_valid_xml(str(tmp_path / "missing.gml")) is False


def test_lod2_is_valid_xml_does_not_resolve_external_entities(tmp_path: Path) -> None:
    lod2 = _load_lod2()
    missing = tmp_path / "missing.txt"
    xxe = tmp_path / "xxe.gml"
    xxe.write_text(
        f'<?xml version="1.0"?><!DOCTYPE m [<!ENTITY x SYSTEM "{missing.as_uri()}">]><m>&x;</m>',
        encoding="utf-8",
    )
    # A parser resolving external entities would fail trying to open missing.txt; a safe parser skips it.
    assert lod2._is_valid_xml(str(xxe)) is True
