"""Exercise real orchestration functions without GIS/network/PostGIS imports.

Only module imports are replaced; the functions under test are compiled from
their repository source. Real child processes verify the OS-visible exit code.
"""

import ast
import logging
import multiprocessing
import os
import re
import sys
import types
import unittest
from pathlib import Path
from typing import Callable
from unittest.mock import Mock

IMPORT_DIR = Path(__file__).resolve().parents[1]


def source_functions(relative_path, names, namespace):
    from concurrent.futures import ThreadPoolExecutor
    from urllib.parse import urlparse

    from pyinfdb.dependencies import scope_patterns
    from pyinfdb.redaction import add_db_log_filter, db_command_passwords, redact_db_details, redact_db_errors
    from src.shared_files import cached_download, shared_file_lock

    namespace.update(
        cached_download=cached_download,
        shared_file_lock=shared_file_lock,
        Path=Path,
        ThreadPoolExecutor=ThreadPoolExecutor,
        urlparse=urlparse,
    )
    namespace.update(
        scope_patterns=scope_patterns,
        add_db_log_filter=add_db_log_filter,
        db_command_passwords=db_command_passwords,
        redact_db_details=redact_db_details,
        redact_db_errors=redact_db_errors,
    )
    path = IMPORT_DIR / relative_path
    if relative_path == "main.py":
        import importlib.util
        from unittest.mock import Mock

        spec = importlib.util.spec_from_file_location("reporting_state", IMPORT_DIR / "src/import_state.py")
        state = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(state)
        namespace["import_state"] = types.SimpleNamespace(
            **{
                name: getattr(state, name)
                for name in (
                    "resolve_mode",
                    "config_hash",
                    "source_targets",
                    "merge_targets",
                    "should_run",
                    "update_cleanup_targets",
                )
            }
        )
        for name in ("ensure_state", "mark_started", "mark_finished", "drop_outputs", "reset_checkpoints"):
            setattr(namespace["import_state"], name, Mock())
        namespace["import_state"].get_checkpoint = Mock(return_value=None)
        namespace["dependencies"] = Mock()
        namespace["configure_source_resolver"] = Mock()
        namespace.update(os=os, logging=logging, re=re)
        names = {name.replace("_import", "_run_import") if name == "_import" else name for name in names}
        names |= {"_load_source", "_validate_import_config", "_run_import"}
    parsed = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    selected = [node for node in parsed.body if isinstance(node, ast.FunctionDef) and node.name in names]
    assert len(selected) == len(names), (path, names)
    exec(compile(ast.Module(body=selected, type_ignores=[]), str(path), "exec"), namespace)
    if relative_path == "main.py" and "main" in namespace:
        from unittest.mock import patch

        real_main = namespace["main"]

        def opted_in_main():
            with patch.dict(os.environ, INFDB_IMPORT_REPLACE="true", INFDB_IMPORT_MODE="update"):
                return real_main()

        namespace["main"] = opted_in_main
    return namespace


class ListHandler(logging.Handler):
    def __init__(self):
        super().__init__()
        self.messages = []

    def emit(self, record):
        self.messages.append(record.getMessage())


class FakeDB:
    def __init__(self, fail_on=None):
        self.fail_on = fail_on
        self.statements = []

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def execute_query(self, query, params=None):
        self.statements.append(query)
        if query == self.fail_on:
            raise RuntimeError("database failure")
        if "pg_try_advisory_lock" in query or "pg_advisory_unlock" in query:
            return [(True,)]
        if "to_regclass" in query:
            return [(False, False, False, False, False)]
        return []

    def execute_sql_file(self, path, *_args):
        self.statements.append(path)
        if path == self.fail_on:
            raise RuntimeError("database failure")


class FakeInfDB:
    def __init__(self, active=(), fail_on=None):
        self.active = set(active)
        self.fd_active = False
        self.parallel = True
        self.db = FakeDB(fail_on)
        self.handler = ListHandler()
        self.log = logging.Logger("fixture", level=logging.INFO)
        self.log.addHandler(self.handler)
        self.stopped = False

    def get_logger(self):
        return self.log

    def get_worker_logger(self):
        return self.log

    def stop_logger(self):
        self.stopped = True

    def get_toolname(self):
        return "infdb-import"

    def get_db_parameters_dict(self):
        return {"host": "fixture"}

    def connect(self):
        return self.db

    def get_config_value(self, keys):
        if keys == ["infdb-import"]:
            return {
                "mode": "update",
                "sources": {
                    name: {
                        "status": "active" if name in self.active else "not-active",
                        "schema": "opendata",
                        "schema_input": "need_ci_source",
                    }
                    for name in self.active
                },
                "fdw": {"status": "active" if self.fd_active else "not-active"},
            }
        if keys == ["infdb-import", "fdw", "status"]:
            return "active" if self.fd_active else "not-active"
        if len(keys) == 4 and keys[1] == "sources" and keys[-1] == "status":
            return "active" if keys[2] in self.active else "not-active"
        if keys[-1] == "schema":
            return "opendata"
        return None


def child_entry(outcome):
    infdb = FakeInfDB()
    namespace = source_functions(
        "main.py",
        {"_run_loader"},
        {
            "InfDB": lambda **_kwargs: infdb,
            "Callable": Callable,
        },
    )

    def loader(_infdb):
        if outcome == "false":
            return False
        if outcome == "exception":
            raise RuntimeError("provider unavailable")
        if outcome.startswith("exit"):
            sys.exit(int(outcome[-1]))
        return True

    namespace["_run_loader"]("fixture", loader, "update")


class InlineProcess:
    def __init__(self, target, args, name):
        self.target, self.args, self.name = target, args, name
        self.exitcode = None
        self.closed = False

    def start(self):
        try:
            self.target(*self.args)
        except SystemExit as exc:
            self.exitcode = exc.code or 0
        except Exception:
            self.exitcode = 1
        else:
            self.exitcode = 0

    def join(self):
        pass

    def close(self):
        self.closed = True


def main_namespace(infdb, results=None):
    modules = (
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
        "bkg",
    )
    namespace = {
        "re": re,
        "InfDB": lambda **_kwargs: infdb,
        "Callable": Callable,
        "mp": types.SimpleNamespace(Process=InlineProcess, freeze_support=lambda: None),
        "utils": types.SimpleNamespace(
            if_active=lambda source, db: source in db.active,
            if_multiprocesing=lambda db: db.parallel,
            create_building_tables=Mock(),
        ),
        "infdb_fdw_setup": types.SimpleNamespace(setup_fdw=Mock()),
    }
    for module in modules:
        outcome = (results or {}).get(module, True)

        def load(_db, value=outcome):
            if isinstance(value, Exception):
                raise value
            return value

        namespace[module] = types.SimpleNamespace(load=load)
    source_keys = {
        "census2022": "zensus_2022",
        "kwp_nrw": "kwp-nrw",
        "kwp_nrw_oberhausen": "kwp-nrw-oberhausen",
        "gebaeude_neuburg": "gebaeude-neuburg",
        "waermeatlas_hessen_bensheim": "waermeatlas-hessen-bensheim",
        "nrw_opencloud": "nrw-opencloud",
    }
    namespace["LOADERS"] = [(source_keys.get(name, name), namespace[name].load) for name in modules if name != "bkg"]
    return source_functions(
        "main.py",
        {
            "main",
            "_import",
            "_run_loader",
            "_ensure_building_schema",
            "_existing_citydb_has_buildings",
        },
        namespace,
    )


class FailureReportingTests(unittest.TestCase):
    def test_worker_exit_codes_are_visible_to_parent(self):
        context = multiprocessing.get_context("spawn")
        for outcome, expected in (("true", 0), ("false", 1), ("exception", 1), ("exit0", 0), ("exit1", 1)):
            with self.subTest(outcome=outcome):
                process = context.Process(target=child_entry, args=(outcome,))
                process.start()
                process.join(timeout=15)
                try:
                    self.assertFalse(process.is_alive())
                    self.assertEqual(process.exitcode, expected)
                finally:
                    if process.is_alive():
                        process.terminate()
                        process.join()
                    process.close()

    def test_parent_failure_respects_building_tables_dependency_in_both_modes(self):
        for parallel in (True, False):
            for failed in ("osm", "lod2"):
                with self.subTest(parallel=parallel, failed=failed):
                    infdb = FakeInfDB(active=("osm", "lod2"))
                    infdb.parallel = parallel
                    namespace = main_namespace(infdb, {failed: False})
                    with self.assertRaisesRegex(RuntimeError, "sources: " + failed):
                        namespace["main"]()
                    if failed == "lod2":
                        namespace["utils"].create_building_tables.assert_not_called()
                    else:
                        namespace["utils"].create_building_tables.assert_called_once_with(infdb=infdb)
                    self.assertTrue(infdb.stopped)
                    messages = "\n".join(infdb.handler.messages)
                    self.assertIn("status: FAILED, exit code: 1", messages)
                    self.assertIn("Completed processes (1/2):", messages)
                    self.assertNotIn("Import completed without reported errors", messages)

    def test_inactive_sources_are_skipped_not_counted_as_completed(self):
        infdb = FakeInfDB(active=("zensus_2022", "kwp-nrw", "kwp-nrw-oberhausen", "nrw-opencloud"))
        namespace = main_namespace(infdb)
        namespace["main"]()
        messages = "\n".join(infdb.handler.messages)
        self.assertIn("Source lod2: SKIPPED (inactive)", messages)
        self.assertIn("Completed processes (4/4): zensus_2022, kwp-nrw, kwp-nrw-oberhausen, nrw-opencloud", messages)
        self.assertNotIn("Process lod2 done", messages)
        self.assertTrue(infdb.stopped)

    def test_parent_does_not_duplicate_loader_activation_logs(self):
        infdb = FakeInfDB(active=("bkg", "osm"))
        namespace = main_namespace(infdb)
        checked_sources = []

        def activation(source, _db):
            checked_sources.append(source)
            return source in infdb.active

        namespace["utils"].if_active = activation
        namespace["main"]()
        # Activation is logged inside the loaders only; inactive sources get
        # one explicit parent line. FDW has its own configuration flag.
        self.assertEqual(checked_sources, [])
        self.assertEqual(infdb.handler.messages.count("Source lod2: SKIPPED (inactive)"), 1)

    def test_database_failure_flushes_logs_and_starts_no_loaders(self):
        infdb = FakeInfDB(active=("osm",), fail_on="SELECT pg_try_advisory_lock(168, 0);")
        namespace = main_namespace(infdb)
        namespace["osm"].load = Mock()
        with self.assertRaisesRegex(RuntimeError, "database failure"):
            namespace["main"]()
        namespace["osm"].load.assert_not_called()
        self.assertTrue(infdb.stopped)

    def test_fdw_uses_real_config_location_and_failure_aborts_bootstrap(self):
        infdb = FakeInfDB()
        infdb.fd_active = True
        namespace = main_namespace(infdb)
        namespace["infdb_fdw_setup"].setup_fdw.side_effect = RuntimeError("FDW connection failed")
        with self.assertRaisesRegex(RuntimeError, "FDW connection failed"):
            namespace["main"]()
        namespace["infdb_fdw_setup"].setup_fdw.assert_called_once_with(infdb)
        self.assertFalse(any("DROP SCHEMA" in sql for sql in infdb.db.statements))
        self.assertTrue(infdb.stopped)

    def test_bkg_path_failure_is_not_swallowed(self):
        infdb = FakeInfDB(active=("bkg",))
        infdb.get_config_path = Mock(side_effect=OSError("read-only download directory"))
        namespace = source_functions(
            "src/bkg.py",
            {"load"},
            {
                "InfDB": FakeInfDB,
                "utils": types.SimpleNamespace(if_active=lambda *_args: True),
                "os": os,
            },
        )
        with self.assertRaisesRegex(OSError, "read-only download directory"):
            namespace["load"](infdb)
        self.assertIn("An error occurred while processing BKG", "\n".join(infdb.handler.messages))

    def test_building_sql_failure_is_not_swallowed(self):
        for sql_path in ("sql/building_helpers.sql", "sql/building_view.sql", "sql/building_surface.sql"):
            with self.subTest(sql=sql_path):
                infdb = FakeInfDB(fail_on=sql_path)
                namespace = source_functions("src/utils.py", {"create_building_tables"}, {"InfDB": FakeInfDB})
                with self.assertRaisesRegex(RuntimeError, "database failure"):
                    namespace["create_building_tables"](infdb)
                self.assertIn("building_view / building_surface failed", "\n".join(infdb.handler.messages))

    def test_postprocessing_failure_prevents_final_completion_message(self):
        infdb = FakeInfDB(active=("lod2",))
        namespace = main_namespace(infdb)
        namespace["utils"].create_building_tables.side_effect = RuntimeError("building SQL failed")
        with self.assertRaisesRegex(RuntimeError, "Failed sources: lod2"):
            namespace["main"]()
        self.assertNotIn("Import completed without reported errors", "\n".join(infdb.handler.messages))
        self.assertTrue(infdb.stopped)


if __name__ == "__main__":
    unittest.main()
