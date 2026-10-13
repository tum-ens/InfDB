"""Run importer orchestration with fake loaders/processes, without its dependencies."""

import ast
import importlib.util
import sys
import types
import unittest
from pathlib import Path
from typing import Callable, Iterable, List, Union
from unittest.mock import MagicMock

ROOT = Path(__file__).resolve().parents[2]
PACKAGE = ROOT / "src/infdb_package/pyinfdb"
package = types.ModuleType("import_source_test_package")
package.__path__ = [str(PACKAGE)]
sys.modules[package.__name__] = package
spec = importlib.util.spec_from_file_location(package.__name__ + ".source_views", PACKAGE / "source_views.py")
if spec is None or spec.loader is None:
    raise ImportError("Repository test module could not be loaded")
views = importlib.util.module_from_spec(spec)
spec.loader.exec_module(views)


def load_functions(path, namespace, names=None):
    import logging
    import os
    import re

    from pyinfdb.dependencies import DependencyError, scope_patterns
    from pyinfdb.redaction import add_db_log_filter, redact_db_details, redact_db_errors

    namespace.update(
        logging=logging,
        os=os,
        re=re,
        DependencyError=DependencyError,
        scope_patterns=scope_patterns,
        add_db_log_filter=add_db_log_filter,
        redact_db_details=redact_db_details,
        redact_db_errors=redact_db_errors,
    )
    tree = ast.parse(path.read_text())
    functions = ast.Module(
        body=[
            node for node in tree.body if isinstance(node, ast.FunctionDef) and (names is None or node.name in names)
        ],
        type_ignores=[],
    )
    exec(compile(functions, str(path), "exec"), namespace)
    return namespace


class ImportWorkflowTest(unittest.TestCase):
    def run_workflow(self, fdw):
        events = []
        infdb = MagicMock()
        infdb.connect.return_value.__enter__.return_value = MagicMock()

        class Process:
            def __init__(self, target, args, name):
                self.target, self.args, self.name, self.exitcode = target, args, name, 0

            def start(self):
                self.target(*self.args)

            def join(self):
                pass

            def close(self):
                pass

        namespace = {
            "InfDB": lambda **kwargs: infdb,
            "Callable": Callable,
            "List": List,
            "mp": types.SimpleNamespace(Process=Process, freeze_support=lambda: None),
            "configure_source_resolver": lambda db: events.append("resolver disabled"),
            "utils": types.SimpleNamespace(
                if_active=lambda name, db: fdw,
                if_multiprocesing=lambda db: False,
                create_building_tables=lambda **kwargs: events.append("flat buildings"),
            ),
            "infdb_fdw_setup": types.SimpleNamespace(setup_fdw=lambda db: events.append("fdw")),
        }
        names = (
            "bkg",
            "need",
            "tabula",
            "plz",
            "basemap",
            "census2022",
            "openmeteo",
            "kwp_nrw",
            "kwp_nrw_oberhausen",
            "gebaeude_neuburg",
            "waermeatlas_hessen_bensheim",
            "dwd",
            "nrw_opencloud",
            "opendata_bavaria",
            "osm",
            "lod2",
            "census2022_regional",
            "dwd_cdc",
            "openmastr",
        )
        for name in names:

            def loader(db, name=name):
                events.append(name)

            namespace[name] = types.SimpleNamespace(load=loader)
        from pyinfdb.dependencies import DependencyError

        state_spec = importlib.util.spec_from_file_location(
            "workflow_state", ROOT / "services/infdb-import/src/import_state.py"
        )
        if state_spec is None or state_spec.loader is None:
            raise ImportError("Repository test module could not be loaded")
        state = importlib.util.module_from_spec(state_spec)
        state_spec.loader.exec_module(state)
        namespace["import_state"] = MagicMock(wraps=state)
        namespace["import_state"].get_checkpoint.return_value = None
        for operation in ("ensure_state", "mark_started", "mark_finished", "drop_outputs", "reset_checkpoints"):
            setattr(namespace["import_state"], operation, MagicMock())
        namespace["dependencies"] = MagicMock(DependencyError=DependencyError)
        pairs = [
            (
                "zensus_2022"
                if name == "census2022"
                else "zensus_2022_regional"
                if name == "census2022_regional"
                else name.replace("_", "-")
                if name
                in (
                    "kwp_nrw",
                    "kwp_nrw_oberhausen",
                    "gebaeude_neuburg",
                    "waermeatlas_hessen_bensheim",
                    "nrw_opencloud",
                    "dwd_cdc",
                )
                else name,
                namespace[name].load,
            )
            for name in names
            if name != "bkg"
        ]
        namespace["LOADERS"] = pairs
        config = {
            "mode": "update",
            "scope": ["09185149"],
            "sources": {source: {"status": "active", "schema_input": "need_ci_source"} for source, _ in pairs},
            "fdw": {"status": "active" if fdw else "not-active"},
        }
        config["sources"].update(bkg={"status": "active"}, lod2={"status": "active", "schema": "opendata"})
        infdb.get_toolname.return_value = "infdb-import"
        infdb.get_config_value.side_effect = lambda keys: (
            config if len(keys) == 1 else config["fdw"]["status"] if keys[-1] == "status" else 2
        )
        infdb.connect.return_value.__enter__.return_value.execute_query.return_value = [(True,)]
        import os
        from unittest.mock import patch

        with patch.dict(os.environ, INFDB_IMPORT_REPLACE="true", INFDB_IMPORT_MODE="update"):
            load_functions(ROOT / "services/infdb-import/main.py", namespace)["main"]()
        self.assertTrue(set(names).issubset(events))
        return events

    def test_fdw_setup_and_all_local_loaders_run_in_same_workflow(self):
        events = self.run_workflow(True)
        self.assertEqual(events[0], "fdw")
        self.assertEqual(events[1], "bkg")
        self.assertLess(events.index("lod2"), events.index("flat buildings"))

    def test_no_fdw_disables_old_resolver_but_keeps_local_loaders(self):
        events = self.run_workflow(False)
        self.assertNotIn("fdw", events)
        self.assertEqual(events[0], "resolver disabled")

    def setup_namespace(self, schema):
        infdb = MagicMock()
        infdb.get_config_value.return_value = {
            "local_schema": schema,
            "foreign_schema": "opendata",
            "central_db": {"host": "example", "port": 5432, "db": "example", "user": "example", "password": "dummy"},
            "resolver": {"relations": {}},
        }
        namespace = {
            "InfDB": object,
            "configure_source_resolver": views.configure_source_resolver,
            "resolver_options": views.resolver_options,
        }
        setup = load_functions(ROOT / "services/infdb-import/src/infdb_fdw_setup.py", namespace)["setup_fdw"]
        return infdb, setup

    def test_fdw_setup_imports_separate_schema_and_registers_no_opendata_views(self):
        infdb, setup = self.setup_namespace("opendata_fdw")
        setup(infdb)
        db = infdb.connect.return_value.__enter__.return_value
        sql = [call.args[0] for call in db.execute_query.call_args_list]
        self.assertTrue(
            any("IMPORT FOREIGN SCHEMA opendata" in query and "INTO opendata_fdw" in query for query in sql)
        )
        self.assertTrue(any("INSERT INTO public.infdb_source_config" in query for query in sql))
        self.assertFalse(any("CREATE VIEW" in query for query in sql))

    def test_invalid_provider_schema_is_rejected_before_setup_mutations(self):
        infdb, setup = self.setup_namespace("opendata")
        with self.assertRaisesRegex(ValueError, "separate provider schema"):
            setup(infdb)
        infdb.connect.assert_not_called()

    def boundary_helpers(self, infdb, gpd=None):
        names = ["resolve_scope_patterns", "fetch_scope_ags_from_db", "materialize_scope_table", "get_envelop"]
        namespace = {"InfDB": object, "List": List, "Union": Union, "Iterable": Iterable, "gpd": gpd or MagicMock()}
        return load_functions(ROOT / "services/infdb-import/src/utils.py", namespace, names)

    def test_import_scope_queries_resolved_bkg_on_same_connection(self):
        infdb = MagicMock()
        infdb.get_config_value.return_value = ["09", "05119000"]
        db = infdb.connect.return_value.__enter__.return_value
        db.prepare_source_views.return_value = "pg_temp"
        db.execute_query.return_value = [("09185149",), ("05119000",)]
        result = self.boundary_helpers(infdb)["fetch_scope_ags_from_db"](infdb)
        self.assertEqual(result, ["09185149", "05119000"])
        db.prepare_source_views.assert_called_once_with(["bkg_vg5000_gem"], None)
        query, params = db.execute_query.call_args.args
        self.assertIn("FROM pg_temp.bkg_vg5000_gem", query)
        self.assertEqual(params, ("09%", "05119000%"))

    def test_geometry_read_uses_view_connection_while_scope_write_stays_local(self):
        infdb, gpd = MagicMock(), MagicMock()
        db = infdb.connect.return_value.__enter__.return_value
        db.prepare_source_views.return_value = "pg_temp"
        helpers = self.boundary_helpers(infdb, gpd)
        helpers["fetch_scope_ags_from_db"] = lambda infdb: ["09185149"]
        for name in ("get_envelop", "materialize_scope_table"):
            helpers[name](infdb)
            self.assertIs(gpd.read_postgis.call_args.kwargs["con"], db.conn)
            self.assertIn("FROM pg_temp.bkg_vg5000_gem", gpd.read_postgis.call_args.args[0])
        self.assertEqual(gpd.read_postgis.return_value.to_postgis.call_args.kwargs["schema"], "opendata")


if __name__ == "__main__":
    unittest.main()
