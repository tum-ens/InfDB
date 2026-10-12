"""Cross-branch regressions for the consolidated RWTH review branch.

Only optional GIS/import entry points are isolated by AST; the tested function
bodies and source-schema/dependency implementations are production code.
"""
import ast
import importlib.util
import logging
import os
import re
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import unquote, urlparse
from zipfile import BadZipFile, ZipFile

import pytest
from pyinfdb.dependencies import DependencyError, Input, preflight
from pyinfdb.source_resolution import SourceSchema, format_source_sql, temp_view_name
from test_dependencies import Facade

ROOT = Path(__file__).resolve().parents[2]
LOG = logging.getLogger(__name__)


def source_functions(path, names, **namespace):
    tree = ast.parse(path.read_text())
    tree.body = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name in names]
    exec(compile(tree, str(path), "exec"), namespace)
    return namespace


def test_preflight_uses_selected_namespaced_views_in_the_consumers_session():
    infdb = Facade()
    selected = SourceSchema("basedata")
    table = temp_view_name("basedata.buildings")
    infdb.db.add("pg_temp", table, ("id",), [(1,)], "v")
    infdb.connect = lambda: pytest.fail("preflight opened another session")
    result = preflight(infdb, [Input("buildings", "basedata", "buildings", ("id",))],
                       db=infdb.db, schema_bindings={"basedata": selected})
    assert result["buildings"].sql == selected.table("buildings")


def test_preflight_keeps_writes_local_even_when_reads_use_fdw_views():
    infdb = Facade()
    infdb.db.add("basedata", "buildings", ("id",), [(1,)])
    result = preflight(infdb, [Input("output", "basedata", "buildings", writable=True)],
                       db=infdb.db, schema_bindings={"basedata": SourceSchema("basedata")})
    assert result["output"].schema == "basedata"


@pytest.mark.parametrize("mode", ["clean", "update", "resume"])
def test_invalid_lod2_schema_rejected_before_any_database_operation(mode):
    namespace = source_functions(ROOT / "services/infdb-import/main.py", {"_validate_import_config"},
                                 re=re, dependencies=SimpleNamespace(SCOPED_SOURCES=()),
                                 DependencyError=DependencyError)
    with pytest.raises(ValueError, match="schema"):
        namespace["_validate_import_config"]({"sources": {"lod2": {"status": "active", "schema": "bad; DROP SCHEMA opendata"}}}, mode)


def test_clean_cannot_destroy_its_only_scope_provider():
    validate = source_functions(ROOT / "services/infdb-import/main.py", {"_validate_import_config"},
                                re=re, dependencies=SimpleNamespace(SCOPED_SOURCES=("osm",)),
                                DependencyError=DependencyError)["_validate_import_config"]
    config = {"sources": {"osm": {"status": "active"}, "bkg": {"status": "not-active"}}}
    with pytest.raises(DependencyError, match="BKG"):
        validate(config, "clean")
    validate(config, "update")
    validate({**config, "fdw": {"status": "active"}}, "clean")


def test_tabula_legacy_fallback_uses_resolved_opendata_handle():
    namespace = source_functions(ROOT / "tools/ro-heat/src/tabula_data.py", {"load_tabula_elements"}, os=os)
    selected = SourceSchema("opendata")
    queries = []
    def sqlfile(path, format_params):
        sql = format_source_sql((ROOT / "tools/ro-heat" / path).read_text(), format_params)
        queries.append(sql)
        return "result"
    db = SimpleNamespace(execute_query=lambda *args: [(False,)], get_pandas_sqlfile=sqlfile)
    assert namespace["load_tabula_elements"](db, "basedata", LOG, selected) == "result"
    assert selected.table("tabula_materials") in queries[0]
    assert "{opendata_schema}" not in queries[0]


def test_optional_404_is_propagated_but_unproven_missing_or_empty_zip_still_fail(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("release_aria2", ROOT / "services/infdb-import/src/aria2_cache.py")
    driver = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(driver)
    class Aria:
        def __init__(self, *args):
            pass
        def download(self, jobs):
            return [{"status": "error", "errorCode": "3"} for _ in jobs]
        def close(self):
            pass
    monkeypatch.setattr(driver, "_Aria2", Aria)
    url = "https://example.invalid/absent.gml"
    stale = tmp_path / "absent.gml"
    stale.write_text("old cached data")
    missing = driver.download_targets(tmp_path, [(url, "absent.gml")], LOG, allow_missing=True)
    assert missing == {url} and not stale.exists()
    targets = source_functions(ROOT / "services/infdb-import/src/utils.py", {"_aria2_targets"},
                               urlparse=urlparse, unquote=unquote)["_aria2_targets"]
    resolve = source_functions(ROOT / "services/infdb-import/src/lod2.py", {"_urls_to_local_citygml_paths"},
                               os=os, ZipFile=ZipFile, BadZipFile=BadZipFile,
                               utils=SimpleNamespace(_aria2_targets=targets))["_urls_to_local_citygml_paths"]
    assert resolve([url], str(tmp_path), LOG, missing) == []
    with pytest.raises(RuntimeError, match="expected downloads"):
        resolve([url], str(tmp_path), LOG)
    with ZipFile(tmp_path / "empty.zip", "w") as archive:
        archive.writestr("readme.txt", "no GML")
    with pytest.raises(RuntimeError, match="no GML"):
        resolve(["https://example.invalid/empty.zip"], str(tmp_path), LOG)
    with pytest.raises(driver.DownloadBatchError):
        driver.download_targets(tmp_path, [(url, "absent.gml")], LOG, allow_missing=False)


def test_central_tabula_contract_does_not_require_deleted_raw_tables():
    from pyinfdb.tool_dependencies import tool_inputs
    config = {"ro-heat": {"data": {"input": {"schema": "basedata", "simulation_year": 2026, "method": "1R1C"}}}}
    infdb = Facade("ro-heat", config)
    inputs = tool_inputs(infdb, "05119000", tabula_catalogue_schema="basedata")
    tabula = [item for item in inputs if item.logical.startswith("tabula")]
    assert len(tabula) == 1 and tabula[0].table == "tabula_elements"
    columns = tabula[0].columns
    infdb.db.add("basedata", "tabula_elements", columns, [tuple("value" for _ in columns)])
    result = preflight(infdb, tabula, db=infdb.db,
                       schema_bindings={"basedata": SourceSchema("basedata"), "tabula_elements": None})
    assert result["tabula_elements"].schema == "basedata"
