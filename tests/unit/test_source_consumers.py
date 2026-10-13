"""Execute active consumer entrypoints with a recording DB, without heavy imports."""

import ast
import os
import re
import sys
import types
import unittest
from pathlib import Path
from typing import Any, Dict, Optional, cast
from unittest.mock import MagicMock

from test_source_views import sources

ROOT = Path(__file__).resolve().parents[2]
A = "09185149"


def functions(path, namespace):
    import math

    from pyinfdb.output_precision import OUTPUT_DECIMAL_PLACES
    from pyinfdb.redaction import redact_db_errors

    namespace.update(
        math=math,
        OUTPUT_DECIMAL_PLACES=OUTPUT_DECIMAL_PLACES,
        redact_db_errors=redact_db_errors,
        preflight_tool=MagicMock(),
    )
    if path.parent.name == "infdb-basedata-ways":
        spec = __import__("importlib.util", fromlist=["util"]).spec_from_file_location(
            "consumer_street_matching", path.parent / "src/street_matching.py"
        )
        module = __import__("importlib.util", fromlist=["util"]).module_from_spec(spec)
        spec.loader.exec_module(module)
        namespace["execute_sql_scripts"] = module.execute_sql_scripts
    tree = ast.parse(path.read_text())
    tree.body = [node for node in tree.body if isinstance(node, ast.FunctionDef)]
    exec(compile(tree, str(path), "exec"), namespace)
    return namespace


class SourceConsumerTest(unittest.TestCase):
    def run_tool(self, tool):
        infdb, db = MagicMock(), MagicMock()
        infdb.get_toolname.return_value = tool
        infdb.get_env_variable.return_value = A
        infdb.connect.return_value.__enter__.return_value = db
        db.prepare_source_views.side_effect = lambda relations, scope, schema="opendata", **kwargs: (
            "pg_temp" if schema == "opendata" else schema
        )

        def value(keys):
            if keys[-1] == "input_schema" or keys[-1] == "schema" and keys[-2] == "streets":
                return "opendata"
            if keys[-1] == "schema" or keys[-1] == "output_schema":
                return "basedata"
            if keys[-1] == "mixed_use":
                import yaml

                return yaml.safe_load((ROOT / "tools" / tool / "configs" / f"config-{tool}.yml").read_text())[tool][
                    "mixed_use"
                ]
            if keys[-1] == "census_building_type_resolution":
                return "1km"
            if keys[-1] == "table":
                return "basemap_verkehrslinie" if keys[-2] == "streets" else "buildings"
            return None

        infdb.get_config_value.side_effect = value
        namespace = {
            "InfDB": lambda **kwargs: infdb,
            "Any": Any,
            "cast": cast,
            "Dict": Dict,
            "os": types.SimpleNamespace(path=os.path, listdir=lambda path: ["00_init.sql"], getpid=lambda: 1),
            "time": types.SimpleNamespace(time=lambda: 0),
            "buildings_to_street": MagicMock(),
        }
        import contextlib

        with contextlib.chdir(ROOT / "tools" / tool):
            functions(ROOT / "tools" / tool / "main.py", namespace)["main"]()
        return db

    def test_building_pipeline_resolves_all_actual_inputs_before_sql(self):
        db = self.run_tool("infdb-basedata-buildings")
        relations, scope, schema = db.prepare_source_views.call_args_list[0].args
        self.assertEqual((scope, schema), (A, "opendata"))
        self.assertIn("zensus_2022_1km_gebaeude_typ_groesse", relations)
        self.assertIn("zensus_2022_100m_gebaeude_typ_groesse", relations)
        self.assertIn("openmeteo_ts_metadata", relations)
        self.assertIn("grid_cells", relations)
        self.assertEqual(db.execute_sql_files.call_args.kwargs["format_params"]["input_schema"], "pg_temp")
        self.assertIn("osm_poi_point", db.prepare_source_views.call_args_list[0].kwargs["optional"])
        self.assertIn("basemap_verkehrslinie", db.prepare_source_views.call_args_list[0].kwargs["optional"])
        self.assertEqual(db.prepare_source_views.call_args_list[1].args, (["feature", "property"], A, "citydb"))
        self.assertEqual(db.execute_sql_files.call_args.kwargs["format_params"]["citydb_schema"], "citydb")

    def test_building_pipeline_declares_sql_inputs_and_optional_pedestrian_evidence(self):
        db = self.run_tool("infdb-basedata-buildings")
        call = db.prepare_source_views.call_args_list[0]
        relations = set(call.args[0])
        sql_dir = ROOT / "tools/infdb-basedata-buildings/sql/buildings_sql"
        sql = "\n".join(path.read_text() for path in sorted(sql_dir.glob("*.sql")))
        sql = sql.replace("{census_building_type_resolution}", "1km")
        inputs = set(re.findall(r'\{input_schema\}\."?([a-z0-9_]+)', sql))
        self.assertEqual(inputs - relations, set())
        self.assertIn("basemap_verkehrslinie", call.kwargs["optional"])

    def test_ways_pipeline_runs_on_view_connection(self):
        db = self.run_tool("infdb-basedata-ways")
        db.prepare_source_views.assert_called_once_with(
            ["basemap_verkehrslinie", "bkg_vg5000_gem", "postcodes_germany"], A, "opendata"
        )
        self.assertEqual(db.execute_sql_files.call_args.kwargs["format_params"]["input_schema"], "pg_temp")

    def test_street_assignment_resolves_opendata_and_preserves_basedata(self):
        db = self.run_tool("buildings-to-street")
        params = db.execute_sql_files.call_args.kwargs["format_params"]
        self.assertEqual(params["streets_schema"], "pg_temp")
        self.assertEqual(params["buildings_schema"], "basedata")

    def test_client_pandas_reads_view_connection_and_keeps_default_engine_path(self):
        helper = types.ModuleType("consumer_client_test.source_views")
        helper.prepare_source_views = MagicMock(side_effect=["pg_temp", "basedata"])
        sys.modules[helper.__name__] = helper
        pd = MagicMock()
        tree = ast.parse((ROOT / "src/infdb_package/pyinfdb/client.py").read_text())
        client = next(node for node in tree.body if isinstance(node, ast.ClassDef))
        client.body = [
            node
            for node in client.body
            if isinstance(node, ast.FunctionDef) and node.name in ("prepare_source_views", "get_pandas")
        ]
        namespace = {
            "pd": pd,
            "Optional": Optional,
            "Dict": Dict,
            "Any": Any,
            "cast": cast,
            "__package__": "consumer_client_test",
            "format_source_sql": sources.format_source_sql,
            "redact_db_errors": __import__("pyinfdb.redaction", fromlist=["redact_db_errors"]).redact_db_errors,
        }
        exec(compile(ast.Module(body=[client], type_ignores=[]), "client.py", "exec"), namespace)
        db = namespace["InfdbClient"]()
        db._passwords = ()
        db.conn, db.get_db_engine = object(), MagicMock(return_value=object())
        db.get_pandas("SELECT 1")
        self.assertIs(pd.read_sql.call_args.args[1], db.get_db_engine.return_value)
        db.prepare_source_views(["buildings"], A)
        db.prepare_source_views(["derived"], A, "basedata")
        db.get_pandas("SELECT * FROM {schema}.buildings", {"schema": "pg_temp"})
        self.assertEqual(pd.read_sql.call_args.args[0], "SELECT * FROM pg_temp.buildings")
        self.assertIs(pd.read_sql.call_args.args[1], db.conn)
        db.get_db_engine.assert_called_once()


if __name__ == "__main__":
    unittest.main()
