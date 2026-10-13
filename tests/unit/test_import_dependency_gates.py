"""Regressions for importer gates using real parsers and loader entry points."""

import os
import sys
import types
from datetime import datetime
from typing import Iterable, List, Union
from unittest.mock import Mock

import pytest
from pyinfdb.dependencies import DependencyError, scope_patterns
from test_import_dependency_execution import extract_function, import_main


@pytest.mark.parametrize(
    "scope,expected",
    [
        (None, ()),
        (" 05 ", ("05%",)),
        ("05,09", ("05,09%",)),
        (["05", "09", "05", "", " 09_ "], ("05%", "09%", "09_")),
    ],
)
def test_preflight_and_loader_use_identical_scope_patterns(scope, expected):
    resolve = extract_function(
        "services/infdb-import/src/utils.py",
        "resolve_scope_patterns",
        {
            "Union": Union,
            "Iterable": Iterable,
            "List": List,
            "scope_patterns": scope_patterns,
        },
    )
    assert scope_patterns(scope) == expected
    assert tuple(resolve(scope)) == expected


def test_comma_scope_cannot_pass_preflight_on_separate_prefixes(monkeypatch):
    _, infdb, src, _, _ = import_main(monkeypatch, available_scope=False)
    infdb.config["infdb-import"]["scope"] = "05,09"
    infdb.db.add("opendata", "bkg_vg5000_gem", ("ags", "geom"), [("05", "polygon"), ("09", "polygon")])
    with pytest.raises(DependencyError, match="scope 05,09%"):
        src.dependencies.preflight_import(infdb, "plz")


@pytest.mark.parametrize("scope_cfg", ["missing", None, True, False])
def test_dwd_gate_matches_effective_loader_default(monkeypatch, tmp_path, scope_cfg):
    _, infdb, src, _, _ = import_main(monkeypatch, available_scope=False)
    cfg = {"url": "https://example.invalid/weather.gpkg", "schema": "opendata"}
    if scope_cfg != "missing":
        cfg["scope"] = scope_cfg
    infdb.config["infdb-import"]["sources"]["dwd"] = cfg
    scoped = scope_cfg is not False
    if scoped:
        with pytest.raises(DependencyError, match="scope_boundaries"):
            src.dependencies.preflight_import(infdb, "dwd")
    else:
        assert src.dependencies.preflight_import(infdb, "dwd") == {}

    infdb.get_config_path = lambda *args, **kwargs: str(tmp_path)
    infdb.db.execute_query = Mock()
    utils = types.SimpleNamespace(
        if_active=lambda *args: True,
        get_file_from_url=lambda url: ("weather.gpkg",),
        download_files=Mock(),
        get_gpkg_layers=lambda path: ["weather"],
        import_layers=Mock(),
    )
    load = extract_function(
        "services/infdb-import/src/dwd.py",
        "load",
        {
            "InfDB": object,
            "os": os,
            "sys": sys,
            "utils": utils,
            "NAME": "dwd",
        },
    )
    with pytest.raises(SystemExit) as exc:
        load(infdb)
    assert exc.value.code == 0
    assert utils.import_layers.call_args.kwargs["scope"] is scoped


@pytest.mark.parametrize("region", ["nrw", "bavaria", "baden_wuerttemberg"])
def test_each_active_tiled_lod2_region_requires_scope_even_with_hesse(monkeypatch, region):
    _, infdb, src, _, _ = import_main(monkeypatch, available_scope=False)
    infdb.config["infdb-import"]["sources"]["lod2"] = {
        region: {"status": "active"},
        "hesse_bergstrasse": {"status": "active"},
    }
    with pytest.raises(DependencyError, match="scope_boundaries"):
        src.dependencies.preflight_import(infdb, "lod2")


def add_citydb(infdb):
    for table, columns in (
        ("feature", ("id", "objectid", "objectclass_id")),
        ("property", ("feature_id", "name", "val_feature_id")),
        ("geometry_data", ("feature_id", "geometry")),
        ("address", ("id",)),
    ):
        infdb.db.add("citydb", table, columns, [("data",) * len(columns)])


def test_hesse_only_lod2_raw_import_and_derivation_inputs_need_no_bkg(monkeypatch, tmp_path):
    _, infdb, src, _, _ = import_main(monkeypatch, available_scope=False)
    infdb.config["infdb-import"].update(
        scope=[],
        sources={
            "lod2": {
                "status": "active",
                "schema": "opendata",
                "hesse_bergstrasse": {
                    "status": "active",
                    "base_url": "https://example.invalid/{date}/{city_name}.zip",
                },
            }
        },
    )
    assert src.dependencies.preflight_import(infdb, "lod2") == {}
    add_citydb(infdb)
    assert src.dependencies.preflight_lod2_derivation(infdb)
    infdb.output_schemas.clear()
    with pytest.raises(DependencyError, match="output schema.*missing"):
        src.dependencies.check_lod2_output_schema(infdb)

    infdb.get_config_path = lambda *args, **kwargs: str(tmp_path)
    utils = types.SimpleNamespace(
        if_active=lambda *args: True,
        download_aria2c_many=Mock(),
        get_number_processes=lambda infdb: 1,
        get_clip_geometry=Mock(),
    )
    namespace = {
        "InfDB": object,
        "os": os,
        "sys": sys,
        "datetime": datetime,
        "utils": utils,
        "_urls_to_local_citygml_paths": Mock(return_value=[str(tmp_path / "city.gml")]),
        "_import_lod2_files_in_parallel": Mock(return_value=True),
        "_redownload_invalid_gml_tiles": Mock(),
    }
    path = "services/infdb-import/src/lod2.py"
    for name in ("_build_urls_for_region", "_build_url_for_hesse_bergstrasse", "load"):
        extract_function(path, name, namespace)
    with pytest.raises(SystemExit) as exc:
        namespace["load"](infdb)
    assert exc.value.code == 0
    urls = utils.download_aria2c_many.call_args.args[1]
    assert len(urls) == 22
    utils.get_clip_geometry.assert_not_called()
    namespace["_import_lod2_files_in_parallel"].assert_called_once()


@pytest.mark.parametrize("schema", [None, "", "bad\x00schema", "missing"])
def test_bad_output_schema_blocks_derivation_before_ddl(monkeypatch, schema):
    module, infdb, src, _, _ = import_main(monkeypatch)
    add_citydb(infdb)
    infdb.config["infdb-import"]["sources"]["lod2"]["status"] = "active"
    infdb.config["infdb-import"]["sources"]["lod2"]["schema"] = schema
    with pytest.raises((ValueError, DependencyError, RuntimeError)):
        module.main()
    src.utils.create_building_tables.assert_not_called()
    infdb.stop_logger.assert_called_once()


def test_ready_hesse_only_can_derive_without_scope(monkeypatch):
    module, infdb, src, started, _ = import_main(monkeypatch, ("lod2",), available_scope=False)
    infdb.config["infdb-import"].update(
        scope=[],
        sources={
            "lod2": {
                "status": "active",
                "schema": "opendata",
                "hesse_bergstrasse": {"status": "active"},
            }
        },
    )
    add_citydb(infdb)
    src.dependencies.check_lod2_outputs = Mock()
    module.main()
    assert [process.name for process in started] == ["lod2"]
    src.utils.create_building_tables.assert_called_once()
    src.dependencies.check_lod2_outputs.assert_called_once()
