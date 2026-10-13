"""Importer scheduling and failure propagation tests without downloads."""

import types
from unittest.mock import Mock

import pytest
from dependency_helpers import ROOT, load_module, stub_src
from pyinfdb.dependencies import DependencyError
from test_dependencies import Facade


def import_main(monkeypatch, active=(), available_scope=True, lod2_exit=0):
    names = (
        "basemap",
        "bkg",
        "census2022_2011",
        "census2022_regional",
        "dwd",
        "dwd_cdc",
        "openmastr",
        "import_state",
        "gebaeude_neuburg",
        "infdb_fdw_setup",
        "kwp_nrw",
        "kwp_nrw_oberhausen",
        "lod2",
        "need",
        "nrw_opencloud",
        "opendata_bavaria",
        "openmeteo",
        "osm",
        "plz",
        "tabula",
        "utils",
        "waermeatlas_hessen_bensheim",
    )
    src = stub_src(monkeypatch, names)
    monkeypatch.setenv("INFDB_IMPORT_REPLACE", "true")
    monkeypatch.setenv("INFDB_IMPORT_MODE", "update")
    src.census2022 = src.census2022_2011
    src.import_state = load_module(monkeypatch, "fixture_import_state", "services/infdb-import/src/import_state.py")
    for function in ("ensure_state", "mark_started", "mark_finished", "drop_outputs", "reset_checkpoints"):
        monkeypatch.setattr(src.import_state, function, Mock())
    monkeypatch.setattr(src.import_state, "get_checkpoint", Mock(return_value=None))
    src.dependencies = load_module(monkeypatch, "import_dependencies", "services/infdb-import/src/dependencies.py")
    module = load_module(monkeypatch, "import_main", "services/infdb-import/main.py")
    infdb = Facade(
        "infdb-import",
        {
            "infdb-import": {
                "scope": ["05119000"],
                "sources": {"lod2": {"schema": "opendata", "nrw": {"status": "active"}}},
                "multiproccesing": {"max_cores": 2},
            }
        },
    )
    for source in (*active, "bkg"):
        infdb.config["infdb-import"]["sources"].setdefault(source, {})["status"] = "active"
    infdb.config["infdb-import"]["fdw"] = {"status": "active" if "fdw" in active else "not-active"}
    infdb.output_schemas = {"opendata"}
    infdb.get_db_parameters_dict = lambda: {}
    infdb.get_worker_logger = infdb.get_logger
    infdb.stop_logger = Mock()
    if available_scope:
        infdb.db.add("opendata", "bkg_vg5000_gem", ("ags", "geom"), [("05119000", "polygon")])
    # Bootstrap statements are recorded; source/readiness probes execute real SQL.
    original_execute = infdb.db.execute_query

    def execute(query, params=None):
        if "pg_try_advisory_lock" in query or "pg_advisory_unlock" in query:
            return [(True,)]
        if "to_regclass('citydb.feature')" in query:
            names = ("feature", "property", "geometry_data", "address")
            present = tuple(f'"citydb"."{name}"' in infdb.db.relations for name in names)
            return [(*present, all(present))]
        if "SELECT EXISTS (SELECT 1 FROM citydb.feature" in query:
            return [(True,)]
        if query.startswith("CREATE SCHEMA"):
            return []
        if "FROM pg_namespace" in query:
            return [(1,)] if params[0] in infdb.output_schemas else []
        if query == "SELECT 1;":
            return [(1,)]
        if query.startswith("DROP SCHEMA") or "pg_terminate_backend" in query:
            return []
        return original_execute(query, params)

    infdb.db.execute_query = execute
    infdb.db.execute_sql_file = Mock()
    monkeypatch.setattr(module, "InfDB", lambda **kwargs: infdb)
    src.utils.if_active = lambda source, infdb: source in active
    src.utils.if_multiprocesing = lambda infdb: True
    src.utils.create_building_tables = Mock()
    started, events, running = [], [], []

    class Process:
        def __init__(self, target, args, name):
            self.name = name
            self.exitcode = lod2_exit if name == "lod2" else 0
            self.args = args
            self.target = target

        def start(self):
            started.append(self)
            running.append(self)
            assert len(running) <= 2
            events.append(("start", self.name))
            if self.exitcode == 0:
                try:
                    source, loader, mode = self.args
                    module._load_source(infdb, source, loader, mode)
                except BaseException:
                    self.exitcode = 1

        def join(self):
            events.append(("join", self.name))
            running.remove(self)

        def close(self):
            events.append(("close", self.name))

    monkeypatch.setattr(module.mp, "Process", Process)
    src.lod2.load.side_effect = lambda infdb: events.append(("load", "lod2"))
    src.bkg.load.side_effect = lambda infdb: events.append(("bkg", "done"))
    return module, infdb, src, started, events


def test_scope_dependent_tasks_do_not_start_when_boundaries_are_missing(monkeypatch):
    module, infdb, src, started, events = import_main(monkeypatch, ("plz", "tabula"), available_scope=False)
    with pytest.raises(RuntimeError, match="Failed sources: plz"):
        module.main()
    assert [process.name for process in started] == ["tabula"]
    src.utils.create_building_tables.assert_not_called()
    infdb.stop_logger.assert_called_once()


def test_bkg_precedes_loaders_and_configured_parallel_limit_is_observed(monkeypatch):
    active = ("plz", "basemap", "zensus_2022", "kwp-nrw", "kwp-nrw-oberhausen", "nrw-opencloud")
    module, _, src, started, events = import_main(monkeypatch, active)
    module.main()
    assert events[0] == ("bkg", "done")
    assert {process.name for process in started} == set(active)
    assert len([event for event in events if event[0] == "close"]) == len(active)
    src.utils.create_building_tables.assert_not_called()


@pytest.mark.parametrize("exitcode", [0, 1])
def test_lod2_derivation_waits_for_successful_raw_import(monkeypatch, exitcode):
    module, _, src, _, events = import_main(monkeypatch, ("lod2",), lod2_exit=exitcode)
    src.dependencies.preflight_lod2_derivation = Mock(side_effect=lambda infdb: events.append(("preflight", "lod2")))
    src.dependencies.check_lod2_outputs = Mock(side_effect=lambda infdb: events.append(("output", "lod2")))
    if exitcode:
        with pytest.raises(RuntimeError, match="Failed sources: lod2"):
            module.main()
        src.utils.create_building_tables.assert_not_called()
        src.dependencies.preflight_lod2_derivation.assert_not_called()
    else:
        module.main()
        assert events.index(("load", "lod2")) < events.index(("preflight", "lod2")) < events.index(("join", "lod2"))
        src.utils.create_building_tables.assert_called_once()
        src.dependencies.check_lod2_outputs.assert_called_once()


def test_lod2_derivation_is_blocked_when_citydb_is_not_ready(monkeypatch):
    module, _, src, _, _ = import_main(monkeypatch, ("lod2",))
    with pytest.raises(RuntimeError, match="Failed sources: lod2"):
        module.main()
    src.utils.create_building_tables.assert_not_called()


def test_worker_checks_dependencies_before_loader_and_cleans_up(monkeypatch):
    module, infdb, _, _, _ = import_main(monkeypatch, available_scope=False)
    loader = Mock()
    with pytest.raises(DependencyError, match="scope_boundaries"):
        module._run_loader("plz", loader)
    loader.assert_not_called()
    infdb.stop_logger.assert_called_once()


def test_worker_false_result_is_a_failure(monkeypatch):
    module, infdb, _, _, _ = import_main(monkeypatch)
    with pytest.raises(RuntimeError, match="reported failure"):
        module._run_loader("tabula", Mock(return_value=False))
    infdb.stop_logger.assert_called_once()


def test_dwd_scope_is_required_only_when_configured_and_empty_scope_blocks(monkeypatch):
    module, infdb, src, _, _ = import_main(monkeypatch, available_scope=False)
    infdb.config["infdb-import"]["sources"] = {"dwd": {"scope": False}}
    assert src.dependencies.preflight_import(infdb, "dwd") == {}
    infdb.config["infdb-import"]["sources"]["dwd"]["scope"] = True
    with pytest.raises(DependencyError, match="scope_boundaries"):
        src.dependencies.preflight_import(infdb, "dwd")
    infdb.config["infdb-import"]["scope"] = []
    with pytest.raises(DependencyError, match="scope is empty"):
        src.dependencies.preflight_import(infdb, "osm")


def extract_function(path, name, namespace):
    # Execute the actual function while excluding unrelated heavy module imports.
    import ast

    tree = ast.parse((ROOT / path).read_text())
    function = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == name)
    exec(compile(ast.Module(body=[function], type_ignores=[]), str(path), "exec"), namespace)
    return namespace[name]


def test_bkg_failure_propagates_to_orchestrator(tmp_path):
    import os

    infdb = Facade("infdb-import")
    infdb.get_worker_logger = infdb.get_logger
    infdb.get_config_path = lambda *args, **kwargs: str(tmp_path / "bkg")
    infdb.db.execute_query = Mock()
    utils = types.SimpleNamespace(
        if_active=lambda *args: True, download_files=Mock(side_effect=RuntimeError("download failed"))
    )
    load = extract_function("services/infdb-import/src/bkg.py", "load", {"InfDB": object, "os": os, "utils": utils})
    with pytest.raises(RuntimeError, match="download failed"):
        load(infdb)


def test_derivation_sql_failure_is_not_swallowed():
    infdb = Facade("infdb-import")
    infdb.get_worker_logger = infdb.get_logger
    infdb.db.execute_sql_file = Mock(side_effect=RuntimeError("derivation failed"))
    derive = extract_function("services/infdb-import/src/utils.py", "create_building_tables", {"InfDB": object})
    with pytest.raises(RuntimeError, match="derivation failed"):
        derive(infdb)


def test_update_preserves_existing_citydb_without_running_inactive_lod2(monkeypatch):
    module, infdb, src, started, _ = import_main(monkeypatch)
    for table, columns in (
        ("feature", ("id", "objectid", "objectclass_id")),
        ("property", ("feature_id", "name", "val_feature_id")),
        ("geometry_data", ("feature_id", "geometry")),
        ("address", ("id",)),
    ):
        infdb.db.add("citydb", table, columns, [("data",) * len(columns)])
    src.dependencies.check_lod2_outputs = Mock()
    module.main()
    assert not started
    src.utils.create_building_tables.assert_not_called()
    src.dependencies.check_lod2_outputs.assert_not_called()


@pytest.mark.parametrize("providers", ["opendata", {"scope_boundaries": "opendata"}])
def test_validation_failure_joins_started_processes_before_stopping_logger(monkeypatch, providers):
    module, infdb, src, started, events = import_main(monkeypatch, ("need", "plz"))
    infdb.config["infdb-import"]["dependencies"] = {"providers": providers}
    infdb.stop_logger.side_effect = lambda: events.append(("logger", "stop"))
    with pytest.raises(ValueError, match="providers must be a mapping|Invalid provider list"):
        module.main()
    assert [process.name for process in started] == ["need"]
    assert events == [("bkg", "done"), ("start", "need"), ("join", "need"), ("close", "need"), ("logger", "stop")]
    src.utils.create_building_tables.assert_not_called()
    infdb.stop_logger.assert_called_once()


def test_invalid_parallel_limit_stops_logger_without_starting_loaders(monkeypatch):
    module, infdb, _, started, _ = import_main(monkeypatch, ("need",))
    infdb.config["infdb-import"]["multiproccesing"]["max_cores"] = "invalid"
    with pytest.raises(ValueError, match="invalid literal"):
        module.main()
    assert not started
    infdb.stop_logger.assert_called_once()


@pytest.mark.parametrize("stage", ["database", "fdw", "bkg"])
def test_bootstrap_failure_stops_logger_and_preserves_exception(monkeypatch, stage):
    module, infdb, src, started, _ = import_main(monkeypatch, ("fdw",))
    error = RuntimeError(f"{stage} failed")
    if stage == "database":
        infdb.db.execute_query = Mock(side_effect=error)
    elif stage == "fdw":
        src.infdb_fdw_setup.setup_fdw = Mock(side_effect=error)
    else:
        src.infdb_fdw_setup.setup_fdw = Mock()
        src.bkg.load.side_effect = error
    with pytest.raises(RuntimeError) as exc:
        module.main()
    assert exc.value is error
    assert not started
    infdb.stop_logger.assert_called_once()
