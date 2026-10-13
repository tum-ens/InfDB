"""Exercise the DB adapter with a recording client; no network/DB dependencies."""

import importlib.util
import logging
import re
import sys
import types
import unittest
from pathlib import Path

PACKAGE_PATH = Path(__file__).resolve().parents[2] / "src/infdb_package/pyinfdb"
package = types.ModuleType("source_test_package")
package.__path__ = [str(PACKAGE_PATH)]
sys.modules[package.__name__] = package
spec = importlib.util.spec_from_file_location("source_test_package.source_views", PACKAGE_PATH / "source_views.py")
if spec is None or spec.loader is None:
    raise ImportError("Repository test module could not be loaded")
views = importlib.util.module_from_spec(spec)
spec.loader.exec_module(views)
sources = sys.modules[package.__name__ + ".source_resolution"]

A, B = "09185149", "09162000"
COLUMNS = [("id", 23, -1), ("ags", 25, -1), ("value", 25, -1)]


class RecordingDB:
    def __init__(self, rules=None, available=None, empty=(), enabled=True):
        self.options = {"schemas": {"local": "opendata", "fdw": "opendata_fdw"}, "relations": rules or {}}
        self.available = (
            available
            if available is not None
            else {("opendata", "buildings"): COLUMNS, ("opendata_fdw", "buildings"): COLUMNS}
        )
        self.empty = set(empty)
        self.enabled = enabled
        self.calls = []
        self.log = logging.getLogger("source_views_test")

    def execute_query(self, query, params=None):
        self.calls.append((query, params))
        if "to_regclass" in query:
            return [(views.CONFIG_TABLE if self.enabled else None,)]
        if query.startswith("SELECT config"):
            return [(self.options,)]
        if "FROM pg_attribute" in query:
            return self.available.get(params, [])
        if query.startswith("SELECT EXISTS"):
            return [(not any(f'"{schema}"."{relation}" t' in query for schema, relation in self.empty),)]
        return []

    def data_queries(self):
        return [query for query, _ in self.calls if query.startswith("SELECT EXISTS")]

    def created_views(self):
        return [query for query, _ in self.calls if query.startswith("CREATE OR REPLACE TEMP VIEW")]


class SourceViewsTest(unittest.TestCase):
    def setUp(self):
        self.rule = {"scope_column": "ags", "local_coverage": [A], "fdw_coverage": ["09%"]}

    def test_without_fdw_retains_input_schema_and_creates_no_views(self):
        db = RecordingDB(enabled=False)
        self.assertEqual(views.prepare_source_views(db, ["buildings"], A), "opendata")
        self.assertEqual(len(db.calls), 1)
        self.assertEqual(db.created_views(), [])

    def test_custom_input_schema_is_preserved(self):
        db = RecordingDB()
        self.assertEqual(views.prepare_source_views(db, ["buildings"], A, "custom"), "custom")
        self.assertEqual(db.data_queries(), [])

    def test_fully_local_request_never_queries_foreign_data(self):
        db = RecordingDB({"buildings": self.rule})
        self.assertEqual(views.prepare_source_views(db, ["buildings"], A), "pg_temp")
        self.assertTrue(db.data_queries())
        self.assertFalse(any("opendata_fdw" in query for query in db.data_queries() + db.created_views()))

    def test_fdw_only_and_missing_local_table(self):
        db = RecordingDB({"buildings": self.rule}, {("opendata_fdw", "buildings"): COLUMNS})
        views.prepare_source_views(db, ["buildings"], A)
        self.assertIn('"opendata_fdw"."buildings"', db.created_views()[0])

    def test_partial_overlap_creates_combined_view_with_local_first(self):
        db = RecordingDB({"buildings": self.rule})
        views.prepare_source_views(db, ["buildings"], [A, B])
        query = db.created_views()[0]
        self.assertIn("UNION ALL", query)
        self.assertLess(query.index('"opendata"."buildings"'), query.index('"opendata_fdw"."buildings"'))

    def test_empty_local_falls_back_despite_confirmed_coverage(self):
        db = RecordingDB({"buildings": self.rule}, empty=[("opendata", "buildings")])
        views.prepare_source_views(db, ["buildings"], A)
        self.assertIn('"opendata_fdw"."buildings"', db.created_views()[0])

    def test_repeated_scope_switch_keeps_view_columns_in_the_same_order(self):
        db = RecordingDB(
            {"buildings": self.rule},
            {
                ("opendata", "buildings"): COLUMNS,
                ("opendata_fdw", "buildings"): list(reversed(COLUMNS)),
            },
        )
        for scope in (A, B, [A, B], A):
            views.prepare_source_views(db, ["buildings"], scope)
        projections = [re.findall(r' AS "([^"]+)"', query.split(" UNION ALL ")[0]) for query in db.created_views()]
        self.assertEqual(len(projections), 4)
        self.assertTrue(all(names == projections[0] for names in projections), projections)

    def test_local_source_absent_from_fdw_remains_accessible(self):
        db = RecordingDB(available={("opendata", "local_extra"): COLUMNS})
        views.prepare_source_views(db, ["local_extra"], A)
        self.assertIn('"opendata"."local_extra"', db.created_views()[0])

    def test_overlapping_tables_without_coverage_raise(self):
        with self.assertRaisesRegex(ValueError, "confirmed coverage"):
            views.prepare_source_views(RecordingDB(), ["buildings"], A)

    def test_optional_missing_input_is_not_exposed(self):
        db = RecordingDB(available={})
        views.prepare_source_views(db, ["extra"], A, optional=["extra"])
        self.assertEqual(db.created_views(), [])

    def test_provider_group_falls_back_together_when_one_member_is_empty(self):
        rules = {name: dict(self.rule, group="pair") for name in ("metadata", "data")}
        available = {(schema, name): COLUMNS for schema in ("opendata", "opendata_fdw") for name in rules}
        db = RecordingDB(rules, available, empty=[("opendata", "data")])
        views.prepare_source_views(db, ["metadata"], A)
        self.assertEqual(len(db.created_views()), 2)
        self.assertTrue(all('"opendata_fdw"' in query for query in db.created_views()))

    def test_weather_cannot_be_resolved_independently(self):
        db = RecordingDB({"openmeteo_ts_metadata": self.rule})
        with self.assertRaisesRegex(ValueError, "same provider group"):
            views.prepare_source_views(db, ["openmeteo_ts_metadata"], A)

    def test_weather_group_scopes_data_and_metadata_through_boundary_view(self):
        rules = {
            "bkg_vg5000_gem": {"global": True, "local_coverage": ["*"], "fdw_coverage": ["*"]},
            "openmeteo_ts_metadata": dict(
                self.rule,
                scope_column=None,
                group="weather",
                id_columns=["id"],
                scope_reference={"relation": "bkg_vg5000_gem", "column": "grid_id", "reference_column": "id"},
            ),
            "openmeteo_ts_data": dict(
                self.rule,
                scope_column=None,
                group="weather",
                id_columns=["ts_metadata_id"],
                scope_reference={
                    "relation": "openmeteo_ts_metadata",
                    "column": "ts_metadata_id",
                    "reference_column": "id",
                },
            ),
        }
        available = {
            (schema, name): cols
            for schema in ("opendata", "opendata_fdw")
            for name, cols in (
                ("bkg_vg5000_gem", COLUMNS),
                ("openmeteo_ts_metadata", [("id", 23, -1), ("grid_id", 25, -1)]),
                ("openmeteo_ts_data", [("ts_metadata_id", 23, -1), ("value", 25, -1)]),
            )
        }
        db = RecordingDB(rules, available)
        views.prepare_source_views(db, ["openmeteo_ts_metadata"], [A, B])
        self.assertEqual(len(db.created_views()), 3)
        metadata = next(q for q in db.created_views() if 'VIEW "openmeteo_ts_metadata"' in q)
        data = next(q for q in db.created_views() if 'VIEW "openmeteo_ts_data"' in q)
        self.assertIn('-t."id" AS "id"', metadata)
        self.assertIn('-t."ts_metadata_id" AS "ts_metadata_id"', data)
        self.assertIn('"pg_temp"."bkg_vg5000_gem"', data)
        self.assertIn("UNION ALL", data)

    def test_provider_schema_cannot_replace_local_or_public_schema(self):
        for schema in ("opendata", "public", "pg_temp", "pg_catalog"):
            with self.subTest(schema=schema), self.assertRaises(ValueError):
                views.resolver_options({"local_schema": schema})

    def test_readiness_and_view_use_the_same_metric_scope_buffer(self):
        rules = {
            "bkg_vg5000_gem": {"global": True, "local_coverage": ["*"], "fdw_coverage": ["*"]},
            "roads": {"geometry_column": "geom", "scope_buffer_m": 500, "local_coverage": [A], "fdw_coverage": ["09%"]},
        }
        available = {
            ("opendata", "bkg_vg5000_gem"): COLUMNS,
            ("opendata", "roads"): [("id", 23, -1), ("geom", 1234, -1)],
        }
        db = RecordingDB(rules, available)
        views.prepare_source_views(db, ["roads"], A)
        readiness = next(query for query in db.data_queries() if '"roads" t' in query)
        view = next(query for query in db.created_views() if 'VIEW "roads"' in query)
        buffered_boundary = 'ST_Transform(ST_Buffer(ST_Transform(b.geom, 3035), 500), ST_SRID(t."geom"))'
        self.assertIn(buffered_boundary, readiness)
        self.assertIn(buffered_boundary, view)
        self.assertFalse(any("opendata_fdw" in query for query in db.data_queries()))

    def test_registry_contains_no_central_credentials(self):
        options = views.resolver_options(
            {
                "local_schema": "opendata_fdw",
                "central_db": {"password": "secret"},
                "resolver": {"relations": {"buildings": self.rule}},
            }
        )
        self.assertNotIn("secret", str(options))
        self.assertEqual(options["schemas"]["local"], "opendata")
        db = RecordingDB()
        views.configure_source_resolver(db, options)
        self.assertEqual(db.calls[1][1], (__import__("json").dumps(options),))


if __name__ == "__main__":
    unittest.main()
