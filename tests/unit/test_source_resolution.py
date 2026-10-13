"""DB-free regression tests; SQLite executes the generated regional SELECTs."""

import importlib.util
import json
import sqlite3
import unittest
from pathlib import Path

MODULE_PATH = Path(__file__).resolve().parents[2] / "src/infdb_package/pyinfdb/source_resolution.py"
spec = importlib.util.spec_from_file_location("source_resolution", MODULE_PATH)
if spec is None or spec.loader is None:
    raise ImportError("Repository test module could not be loaded")
sources = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sources)

A, B = "09185149", "09162000"


class SourceResolutionTest(unittest.TestCase):
    def setUp(self):
        self.rule = {"scope_column": "ags", "local_coverage": [A], "fdw_coverage": ["09%"]}
        self.usable = {"local": [A, B], "fdw": [A, B]}

    def test_local_only_does_not_select_fdw(self):
        self.assertEqual(sources.resolve_scopes("buildings", A, self.rule, self.usable), {"local": [A]})

    def test_fdw_only_scope_is_not_hidden_by_local_table(self):
        self.assertEqual(sources.resolve_scopes("buildings", B, self.rule, self.usable), {"fdw": [B]})

    def test_overlap_is_local_first_independent_of_scope_order(self):
        plan = sources.resolve_scopes("buildings", [B, A, A], self.rule, self.usable)
        self.assertEqual(plan, {"fdw": [B], "local": [A]})

    def test_unready_or_empty_local_falls_back(self):
        self.rule["local_ready"] = False
        self.assertEqual(sources.resolve_scopes("buildings", A, self.rule, self.usable), {"fdw": [A]})
        self.rule["local_ready"] = True
        self.usable["local"] = []
        self.assertEqual(sources.resolve_scopes("buildings", A, self.rule, self.usable), {"fdw": [A]})

    def test_unknown_coverage_fails_instead_of_guessing(self):
        with self.assertRaisesRegex(ValueError, "no ready provider"):
            sources.resolve_scopes("buildings", A, {}, self.usable)

    def test_priority_is_configurable(self):
        self.assertEqual(sources.resolve_scopes("buildings", A, self.rule, self.usable, ("fdw", "local")), {"fdw": [A]})

    def test_invalid_or_nonconcrete_scope_is_rejected(self):
        for scope in ([], "09%", 9185149, "09185149' OR TRUE"):
            with self.subTest(scope=scope), self.assertRaises((ValueError, TypeError)):
                sources.resolve_scopes("buildings", scope, self.rule, self.usable)

    def test_generated_sql_returns_local_a_and_remote_b_without_overlap(self):
        with sqlite3.connect(":memory:") as db:
            db.row_factory = sqlite3.Row
            for schema in ("opendata", "opendata_fdw"):
                db.execute(f"ATTACH DATABASE ':memory:' AS {schema}")
                db.execute(f"CREATE TABLE {schema}.buildings (id INTEGER, ags TEXT, value TEXT)")
            db.execute("INSERT INTO opendata.buildings VALUES (1, ?, 'local A')", (A,))
            db.executemany(
                "INSERT INTO opendata_fdw.buildings VALUES (?, ?, ?)", [(1, A, "remote A"), (2, B, "remote B")]
            )
            plan = sources.resolve_scopes("buildings", [A, B], self.rule, self.usable)
            columns = [("id", "int"), ("ags", "text"), ("value", "text")]
            query = sources.relation_query(
                "buildings",
                plan,
                {"buildings": self.rule},
                {"local": "opendata", "fdw": "opendata_fdw"},
                {"local": columns, "fdw": list(reversed(columns))},
            )
            self.assertEqual(
                {(row["id"], row["ags"], row["value"]) for row in db.execute(query)},
                {(1, A, "local A"), (2, B, "remote B")},
            )
            local_query = sources.relation_query(
                "buildings", {"local": [A]}, {"buildings": self.rule}, {"local": "opendata"}, {"local": columns}
            )
            self.assertNotIn("opendata_fdw", local_query)

    def test_incompatible_columns_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "columns/types differ"):
            sources.relation_query(
                "buildings",
                {"local": [A], "fdw": [B]},
                {"buildings": self.rule},
                {"local": "opendata", "fdw": "opendata_fdw"},
                {"local": [("id", "int")], "fdw": [("id", "text")]},
            )

    def test_single_provider_switch_preserves_named_projection_and_values(self):
        with sqlite3.connect(":memory:") as db:
            db.execute("ATTACH DATABASE ':memory:' AS opendata")
            db.execute("ATTACH DATABASE ':memory:' AS opendata_fdw")
            db.execute("CREATE TABLE opendata.buildings (id INTEGER, ags TEXT, value TEXT)")
            db.execute("CREATE TABLE opendata_fdw.buildings (value TEXT, ags TEXT, id INTEGER)")
            db.execute("INSERT INTO opendata.buildings VALUES (1, ?, 'local A')", (A,))
            db.execute("INSERT INTO opendata_fdw.buildings VALUES ('remote B', ?, 2)", (B,))
            schemas = {"local": "opendata", "fdw": "opendata_fdw"}
            columns = [("id", "int"), ("ags", "text"), ("value", "text")]
            projections = []
            for provider, ags, cols, expected in (
                ("local", A, columns, {"id": 1, "ags": A, "value": "local A"}),
                ("fdw", B, list(reversed(columns)), {"id": 2, "ags": B, "value": "remote B"}),
            ):
                query = sources.relation_query(
                    "buildings", {provider: [ags]}, {"buildings": self.rule}, schemas, {provider: cols}
                )
                cursor = db.execute(query)
                names = [column[0] for column in cursor.description]
                projections.append(names)
                self.assertEqual(dict(zip(names, cursor.fetchone(), strict=True)), expected)
            self.assertEqual(projections[0], projections[1])

    def test_spatial_merge_needs_stable_keys(self):
        rule = {"geometry_column": "geom"}
        with self.assertRaisesRegex(ValueError, "stable keys"):
            sources.relation_query(
                "roads",
                {"local": [A], "fdw": [B]},
                {"roads": rule},
                {"local": "opendata", "fdw": "opendata_fdw"},
                {"local": [("geom", "geometry")], "fdw": [("geom", "geometry")]},
            )

    def test_spatial_scope_buffer_retains_road_candidates_outside_boundary(self):
        rule = {"geometry_column": "geom", "scope_buffer_m": 500}
        with sqlite3.connect(":memory:") as db:
            db.execute("ATTACH DATABASE ':memory:' AS opendata")
            db.execute("CREATE TABLE boundaries (ags TEXT, geom TEXT)")
            db.execute("INSERT INTO boundaries VALUES (?, '[0, 0, 1000, 1000]')", (A,))
            db.execute("CREATE TABLE opendata.roads (id INTEGER, geom TEXT)")
            db.executemany(
                "INSERT INTO opendata.roads VALUES (?, ?)",
                [(1, "[1250, 100, 1250, 900]"), (2, "[1600, 100, 1600, 900]")],
            )

            # Restricted EPSG:3035 rectangle/line fixture, not a general PostGIS substitute.
            def transform(geom, srid):
                self.assertEqual(srid, 3035)
                return geom

            def buffer(geom, radius):
                x1, y1, x2, y2 = json.loads(geom)
                return json.dumps([x1 - radius, y1 - radius, x2 + radius, y2 + radius])

            def intersects(left, right):
                x1, y1, x2, y2 = json.loads(left)
                a1, b1, a2, b2 = json.loads(right)
                return x1 <= a2 and x2 >= a1 and y1 <= b2 and y2 >= b1

            db.create_function("ST_Transform", 2, transform)
            db.create_function("ST_SRID", 1, lambda geom: 3035)
            db.create_function("ST_Buffer", 2, buffer)
            db.create_function("ST_Intersects", 2, intersects)
            query = sources.relation_query(
                "roads",
                {"local": [A]},
                {"roads": rule},
                {"local": "opendata"},
                {"local": [("id", "int"), ("geom", "geometry")]},
                "boundaries",
            )
            cursor = db.execute(query)
            names = [column[0] for column in cursor.description]
            self.assertEqual([dict(zip(names, row, strict=True))["id"] for row in cursor], [1])
            rule["scope_buffer_m"] = 0
            query = sources.relation_query(
                "roads",
                {"local": [A]},
                {"roads": rule},
                {"local": "opendata"},
                {"local": [("id", "int"), ("geom", "geometry")]},
                "boundaries",
            )
            self.assertEqual(list(db.execute(query)), [])

    def test_invalid_spatial_scope_buffer_is_rejected(self):
        for radius in (-1, float("nan"), float("inf"), "500", True):
            with self.subTest(radius=radius), self.assertRaisesRegex(ValueError, "scope_buffer_m"):
                sources.scope_predicate(
                    "roads",
                    [A],
                    {"roads": {"geometry_column": "geom", "scope_buffer_m": radius}},
                    "opendata",
                    boundaries="boundaries",
                )

    def test_spatial_merge_excludes_lower_priority_keys(self):
        rule = {"geometry_column": "geom", "keys": ["id"]}
        query = sources.relation_query(
            "roads",
            {"local": [A], "fdw": [B]},
            {"roads": rule},
            {"local": "opendata", "fdw": "opendata_fdw"},
            {p: [("id", "text"), ("geom", "geometry")] for p in ("local", "fdw")},
            boundaries='"pg_temp"."bkg_vg5000_gem"',
        )
        self.assertIn("NOT EXISTS", query)
        self.assertIn('p."id" IS NOT DISTINCT FROM t."id"', query)

    def test_weather_id_namespaces_and_parent_scope_are_consistent(self):
        rules = {
            "bkg_vg5000_gem": {"scope_column": "ags"},
            "metadata": {
                "id_columns": ["id"],
                "scope_reference": {"relation": "bkg_vg5000_gem", "column": "grid_id", "reference_column": "id"},
            },
            "data": {
                "id_columns": ["ts_metadata_id"],
                "scope_reference": {"relation": "metadata", "column": "ts_metadata_id", "reference_column": "id"},
            },
        }
        with sqlite3.connect(":memory:") as db:
            db.row_factory = sqlite3.Row
            db.execute("ATTACH DATABASE ':memory:' AS opendata_fdw")
            db.execute("CREATE TABLE opendata_fdw.bkg_vg5000_gem (id TEXT, ags TEXT)")
            db.execute("CREATE TABLE opendata_fdw.metadata (id INTEGER, grid_id TEXT)")
            db.execute("CREATE TABLE opendata_fdw.data (ts_metadata_id INTEGER, value INTEGER)")
            db.executemany("INSERT INTO opendata_fdw.bkg_vg5000_gem VALUES (?, ?)", [("a", A), ("b", B)])
            db.executemany("INSERT INTO opendata_fdw.metadata VALUES (?, ?)", [(1, "a"), (2, "b")])
            db.executemany("INSERT INTO opendata_fdw.data VALUES (?, ?)", [(1, 10), (2, 20)])
            schemas = {"fdw": "opendata_fdw"}
            meta = sources.relation_query(
                "metadata", {"fdw": [B]}, rules, schemas, {"fdw": [("id", "int"), ("grid_id", "text")]}
            )
            data = sources.relation_query(
                "data", {"fdw": [B]}, rules, schemas, {"fdw": [("ts_metadata_id", "int"), ("value", "int")]}
            )
            self.assertEqual([dict(row) for row in db.execute(meta)], [{"id": -2, "grid_id": "b"}])
            self.assertEqual([dict(row) for row in db.execute(data)], [{"ts_metadata_id": -2, "value": 20}])


if __name__ == "__main__":
    unittest.main()
