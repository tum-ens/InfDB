"""Multi-schema FDW regressions using recording clients and in-memory SQLite."""

import os
import sqlite3
import unittest
from pathlib import Path
from unittest.mock import MagicMock

import test_source_import_workflow as workflow
import test_source_ro_heat as weather_tests
from test_source_views import COLUMNS, A, B, RecordingDB, sources, views

ROOT = Path(__file__).resolve().parents[2]
MAPPINGS = [{"foreign_schema": name, "local_schema": name + "_fdw"} for name in ("opendata", "basedata", "citydb")]


def database(rules, available, empty=()):
    db = RecordingDB(available=available, empty=empty)
    db.options = views.resolver_options({"foreign_schemas": MAPPINGS, "resolver": {"relations": rules}})
    return db


class SchemaSetupTest(unittest.TestCase):
    def setup(self, **config):
        infdb, setup = workflow.ImportWorkflowTest().setup_namespace("opendata_fdw")
        infdb.get_config_value.return_value.update(config)
        infdb.connect.return_value.__enter__.return_value.conn.autocommit = True
        return infdb, setup

    def test_legacy_and_default_configuration_import_only_opendata(self):
        for config in ({}, {"foreign_schema": "opendata", "local_schema": "custom_fdw"}):
            with self.subTest(config=config):
                options = views.resolver_options(config)
                self.assertEqual(set(options["providers"]), {"opendata"})
                self.assertEqual(options["schemas"]["fdw"], config.get("local_schema", "opendata_fdw"))

    def test_imports_each_schema_and_registers_only_after_all_imports(self):
        infdb, setup = self.setup(foreign_schemas=MAPPINGS, extensions=["postgis"])
        setup(infdb)
        db = infdb.connect.return_value.__enter__.return_value
        sql = [call.args[0] for call in db.execute_query.call_args_list]
        imports = [q for q in sql if "IMPORT FOREIGN SCHEMA" in q]
        self.assertEqual(len(imports), 3)
        for mapping, query in zip(MAPPINGS, imports, strict=True):
            self.assertIn("IMPORT FOREIGN SCHEMA " + mapping["foreign_schema"], query)
            self.assertIn("INTO " + mapping["local_schema"], query)
        self.assertGreater(
            next(i for i, q in enumerate(sql) if "INSERT INTO public.infdb_source_config" in q),
            max(i for i, q in enumerate(sql) if "IMPORT FOREIGN SCHEMA" in q),
        )
        self.assertEqual(sum("GRANT SELECT ON ALL TABLES" in q for q in sql), 3)
        self.assertTrue(any("SET extensions 'postgis'" in q and "ADD extensions 'postgis'" in q for q in sql))
        self.assertFalse(any(q.startswith("DROP SCHEMA IF EXISTS basedata CASCADE") for q in sql))
        db.conn.commit.assert_called_once_with()
        db.conn.rollback.assert_not_called()
        self.assertIs(db.conn.autocommit, True)

    def test_internal_targets_are_rejected_before_connecting(self):
        for target in (
            "information_schema",
            "citydb_pkg",
            "public",
            "pg_catalog",
            "pg_temp_1",
            "opendata",
            "basedata",
            "citydb",
        ):
            with self.subTest(target=target):
                infdb, setup = self.setup(foreign_schemas=[{"foreign_schema": "citydb", "local_schema": target}])
                with self.assertRaisesRegex(ValueError, "separate provider schema"):
                    setup(infdb)
                infdb.connect.assert_not_called()

    def test_third_import_failure_preserves_preexisting_mapping_and_registry(self):
        infdb, setup = self.setup(foreign_schemas=MAPPINGS)
        db = infdb.connect.return_value.__enter__.return_value
        # Journal only committed mutations. The connection models transaction rollback.
        committed = ["existing providers, server, mapping and resolver metadata"]
        pending = []
        db.conn.autocommit = True
        db.conn.commit.side_effect = lambda: committed.extend(pending)
        db.conn.rollback.side_effect = pending.clear

        def execute(query, *args):
            if "IMPORT FOREIGN SCHEMA citydb" in query:
                raise RuntimeError("third import failed")
            (committed if db.conn.autocommit else pending).append(query)
            return []

        db.execute_query.side_effect = execute
        with self.assertRaisesRegex(RuntimeError, "third import failed"):
            setup(infdb)
        self.assertEqual(committed, ["existing providers, server, mapping and resolver metadata"])
        self.assertEqual(pending, [])
        self.assertIs(db.conn.autocommit, True)
        db.conn.rollback.assert_called_once_with()
        db.conn.commit.assert_not_called()

    def test_extensions_are_opt_in_and_validated_before_connecting(self):
        infdb, setup = self.setup()
        setup(infdb)
        db = infdb.connect.return_value.__enter__.return_value
        self.assertFalse(any("ALTER SERVER" in call.args[0] for call in db.execute_query.call_args_list))
        infdb, setup = self.setup(extensions=["unsupported"])
        with self.assertRaisesRegex(ValueError, "extensions"):
            setup(infdb)
        infdb.connect.assert_not_called()

    def test_invalid_schema_lists_fail_before_connecting(self):
        invalid = [
            [],
            ["opendata"],
            [{"foreign_schema": "opendata"}],
            MAPPINGS + [MAPPINGS[1]],
            [{"foreign_schema": "citydb", "local_schema": "basedata"}],
            [{"foreign_schema": "citydb; DROP SCHEMA public", "local_schema": "citydb_fdw"}],
            [{"foreign_schema": "citydb", "local_schema": "a" * 64}],
            [
                {"foreign_schema": "opendata", "local_schema": "custom"},
                {"foreign_schema": "custom", "local_schema": "custom_fdw"},
            ],
        ]
        for mappings in invalid:
            with self.subTest(mappings=mappings):
                infdb, setup = self.setup(foreign_schemas=mappings)
                with self.assertRaises(ValueError):
                    setup(infdb)
                infdb.connect.assert_not_called()

    def test_failed_import_rolls_back_without_destructive_cleanup(self):
        infdb, setup = self.setup(foreign_schemas=MAPPINGS)
        db = infdb.connect.return_value.__enter__.return_value

        def execute(query, *args):
            if "IMPORT FOREIGN SCHEMA basedata" in query:
                raise RuntimeError("import failed")
            return []

        db.execute_query.side_effect = execute
        with self.assertRaisesRegex(RuntimeError, "import failed"):
            setup(infdb)
        sql = [call.args[0] for call in db.execute_query.call_args_list]
        db.conn.rollback.assert_called_once_with()
        db.conn.commit.assert_not_called()
        self.assertNotIn("DROP TABLE IF EXISTS public.infdb_source_config;", sql)
        self.assertEqual(sql.count("DROP SCHEMA IF EXISTS opendata_fdw CASCADE;"), 1)
        self.assertEqual(sql.count("DROP SCHEMA IF EXISTS basedata_fdw CASCADE;"), 1)
        self.assertFalse(any("DROP USER MAPPING" in q or "DROP SERVER" in q for q in sql))
        self.assertFalse(any("citydb_fdw" in q for q in sql))
        self.assertFalse(any("INSERT INTO public.infdb_source_config" in q for q in sql))


class SchemaViewsTest(unittest.TestCase):
    def test_sole_local_weather_retains_the_unconfigured_local_path(self):
        available = {("opendata", name): COLUMNS for name in ("openmeteo_ts_metadata", "openmeteo_ts_data")}
        db = database({}, available)
        views.prepare_source_views(db, ["openmeteo_ts_metadata", "openmeteo_ts_data"], A)
        self.assertEqual(len(db.created_views()), 2)
        self.assertFalse(any("_fdw" in q for q in db.data_queries()))

    def test_basedata_local_only_foreign_only_and_overlap(self):
        rule = {"scope_column": "ags", "local_coverage": [A], "fdw_coverage": ["09%"]}
        available = {(schema, "buildings"): COLUMNS for schema in ("basedata", "basedata_fdw")}
        for scope, expected in (
            (A, ['"basedata"']),
            (B, ['"basedata_fdw"']),
            ([A, B], ['"basedata"', '"basedata_fdw"']),
        ):
            with self.subTest(scope=scope):
                db = database({"basedata.buildings": rule}, available)
                self.assertEqual(views.prepare_source_views(db, ["buildings"], scope, "basedata"), "pg_temp")
                ddl = db.created_views()[0]
                for schema in expected:
                    self.assertIn(schema + '."buildings"', ddl)
                if scope == A:
                    self.assertFalse(any('"basedata_fdw"' in q for q in db.data_queries()))

    def test_repeated_provider_switch_keeps_view_column_order(self):
        rule = {"scope_column": "ags", "local_coverage": [A], "fdw_coverage": [B]}
        db = database(
            {"basedata.buildings": rule},
            {("basedata", "buildings"): COLUMNS, ("basedata_fdw", "buildings"): list(reversed(COLUMNS))},
        )
        views.prepare_source_views(db, ["buildings"], A, "basedata")
        views.prepare_source_views(db, ["buildings"], B, "basedata")
        projections = [q.split("SELECT ", 1)[1].split(" FROM ", 1)[0] for q in db.created_views()]
        self.assertEqual(projections[0], projections[1])

    def test_same_named_inputs_from_different_schemas_keep_distinct_temp_views(self):
        available = {(schema, "objects"): COLUMNS for schema in ("opendata", "basedata")}
        db = database({}, available)
        streets = views.prepare_source_views(db, ["objects"], A)
        buildings = views.prepare_source_views(db, ["objects"], A, "basedata")
        sql = sources.format_source_sql(
            "SELECT s.value, b.value FROM {streets}.objects s CROSS JOIN {buildings}.objects b",
            {"streets": streets, "buildings": buildings},
        )
        with sqlite3.connect(":memory:") as connection:
            for schema, value in (("opendata", "road"), ("basedata", "building")):
                connection.execute(f"ATTACH DATABASE ':memory:' AS {schema}")
                connection.execute(f"CREATE TABLE {schema}.objects (id INTEGER, ags TEXT, value TEXT)")
                connection.execute(f"INSERT INTO {schema}.objects VALUES (1, ?, ?)", (A, value))
            for ddl in db.created_views():
                connection.execute(ddl.replace("CREATE OR REPLACE TEMP VIEW", "CREATE TEMP VIEW"))
            self.assertEqual(
                connection.execute(sql.replace('"pg_temp"', '"temp"').replace("pg_temp.", "temp.")).fetchall(),
                [("road", "building")],
            )
        views.prepare_source_views(db, ["objects"], A, "basedata")
        self.assertEqual(db.created_views()[1], db.created_views()[2])
        self.assertNotEqual(db.created_views()[0].split(" AS ")[0], db.created_views()[1].split(" AS ")[0])

    def weather_rules(self):
        coverage = {"local_coverage": [A], "fdw_coverage": ["09%"]}
        return {
            "basedata.buildings": dict(coverage, scope_column="ags"),
            "basedata.bld2ts": dict(
                coverage,
                group="weather",
                id_columns=["ts_metadata_id"],
                scope_reference={"relation": "buildings", "column": "bld_objectid", "reference_column": "objectid"},
            ),
            "openmeteo_ts_metadata": dict(coverage, scope_column="ags", group="weather", id_columns=["id"]),
            "openmeteo_ts_data": dict(
                coverage,
                group="weather",
                id_columns=["ts_metadata_id"],
                scope_reference={
                    "relation": "openmeteo_ts_metadata",
                    "column": "ts_metadata_id",
                    "reference_column": "id",
                },
            ),
        }

    def test_foreign_basedata_mapping_selects_its_weather_despite_ready_local_weather(self):
        rules = self.weather_rules()
        columns = {
            "buildings": [("objectid", 25, -1), ("ags", 25, -1)],
            "bld2ts": [("bld_objectid", 25, -1), ("ts_metadata_id", 23, -1)],
            "openmeteo_ts_metadata": [("id", 23, -1), ("ags", 25, -1)],
            "openmeteo_ts_data": [("ts_metadata_id", 23, -1)],
        }
        available = {
            (schema, name): columns[name]
            for schema, names in (
                ("basedata_fdw", ["buildings", "bld2ts"]),
                ("opendata", ["openmeteo_ts_metadata", "openmeteo_ts_data"]),
                ("opendata_fdw", ["openmeteo_ts_metadata", "openmeteo_ts_data"]),
            )
            for name in names
        }
        for source in ("basedata", "regional_basedata"):
            with self.subTest(source=source):
                aliased = {name.replace("basedata.", source + "."): rule for name, rule in rules.items()}
                db = database(aliased, available)
                db.options["providers"][source] = db.options["providers"].pop("basedata")
                views.prepare_source_views(db, ["bld2ts"], A, source)
                self.assertEqual(len(db.created_views()), 3)
                self.assertTrue(all("_fdw" in q for q in db.created_views()))
                alias = views.temp_view_name(source + ".bld2ts")
                mapping = next(q for q in db.created_views() if f'VIEW "{alias}"' in q)
                self.assertIn('-t."ts_metadata_id" AS "ts_metadata_id"', mapping)
                self.assertIn('"basedata_fdw"."buildings"', mapping)

    def test_foreign_mapping_without_weather_group_is_rejected(self):
        rules = self.weather_rules()
        rules["basedata.bld2ts"].pop("group")
        db = database(rules, {})
        with self.assertRaisesRegex(ValueError, "foreign mappings require the weather group"):
            views.prepare_source_views(db, ["bld2ts"], A, "basedata")

    def test_custom_basedata_schema_requires_coupled_weather_and_namespaced_ids(self):
        for source in ("basedata", "regional_basedata"):
            for invalid in ("missing_group", "missing_ids", "different_weather_group"):
                with self.subTest(source=source, invalid=invalid):
                    rules = {
                        name.replace("basedata.", source + "."): rule for name, rule in self.weather_rules().items()
                    }
                    mapping = rules[source + ".bld2ts"]
                    if invalid == "missing_group":
                        mapping.pop("group")
                    elif invalid == "missing_ids":
                        mapping.pop("id_columns")
                    else:
                        rules["openmeteo_ts_data"]["group"] = "other_weather"
                        rules["openmeteo_ts_metadata"]["group"] = "other_weather"
                    db = database(rules, {})
                    db.options["providers"][source] = db.options["providers"].pop("basedata")
                    db.options["providers"][source]["local"] = source
                    with self.assertRaisesRegex(ValueError, source + r"\.bld2ts: foreign mappings require"):
                        views.prepare_source_views(db, ["bld2ts"], A, source)
                    self.assertEqual(db.created_views(), [])

    def test_citydb_feature_and_property_fall_back_together(self):
        rule = {"global": True, "group": "surfaces", "local_coverage": ["*"], "fdw_coverage": ["*"]}
        rules = {
            "citydb.feature": dict(rule, id_columns=["id"]),
            "citydb.property": dict(rule, id_columns=["feature_id"]),
        }
        available = {
            (schema, name): cols
            for schema in ("citydb", "citydb_fdw")
            for name, cols in (
                ("feature", [("id", 20, -1), ("objectid", 25, -1)]),
                ("property", [("feature_id", 20, -1), ("val_string", 25, -1)]),
            )
        }
        db = database(rules, available, empty=[("citydb", "property")])
        views.prepare_source_views(db, ["feature", "property"], B, "citydb")
        self.assertTrue(all('"citydb_fdw"' in q for q in db.created_views()))
        self.assertIn('-t."id" AS "id"', db.created_views()[0])
        self.assertIn('-t."feature_id" AS "feature_id"', db.created_views()[1])
        rules["citydb.property"].pop("group")
        with self.assertRaisesRegex(ValueError, "same provider group"):
            views.prepare_source_views(database(rules, available), ["feature", "property"], B, "citydb")

    def test_empty_citydb_properties_can_explicitly_preserve_geometry_fallback(self):
        rule = {"global": True, "group": "surfaces", "fdw_coverage": ["*"]}
        rules = {
            "citydb.feature": dict(rule, id_columns=["id"]),
            "citydb.property": dict(rule, id_columns=["feature_id"], allow_empty=True),
        }
        available = {("citydb_fdw", "feature"): [("id", 20, -1)], ("citydb_fdw", "property"): [("feature_id", 20, -1)]}
        db = database(rules, available, empty=[("citydb_fdw", "property")])
        views.prepare_source_views(db, ["feature", "property"], B, "citydb")
        self.assertEqual(len(db.created_views()), 2)
        self.assertTrue(all('"citydb_fdw"' in q for q in db.created_views()))

    def test_actual_cross_schema_scoped_citydb_join_with_colliding_feature_ids(self):
        rules = {
            "opendata.building_surface": {"scope_column": "ags"},
            "citydb.feature": {
                "id_columns": ["id"],
                "scope_reference": {
                    "relation": "opendata.building_surface",
                    "column": "objectid",
                    "reference_column": "surface_gmlid",
                },
            },
            "citydb.property": {
                "id_columns": ["feature_id"],
                "scope_reference": {"relation": "citydb.feature", "column": "feature_id", "reference_column": "id"},
            },
        }
        schemas = {
            p: {name: name + ("_fdw" if p == "fdw" else "") for name in ("opendata", "citydb")}
            for p in ("local", "fdw")
        }
        with sqlite3.connect(":memory:") as db:
            for provider, ags, gmlid, area in (("local", A, "local-surface", "10"), ("fdw", B, "remote-surface", "20")):
                for schema in schemas[provider].values():
                    db.execute(f"ATTACH DATABASE ':memory:' AS {schema}")
                opendata, citydb = schemas[provider]["opendata"], schemas[provider]["citydb"]
                db.execute(f"CREATE TABLE {opendata}.building_surface (surface_gmlid TEXT, ags TEXT)")
                db.execute(f"INSERT INTO {opendata}.building_surface VALUES (?, ?)", (gmlid, ags))
                db.execute(f"CREATE TABLE {citydb}.feature (id INTEGER, objectid TEXT)")
                db.execute(f"CREATE TABLE {citydb}.property (feature_id INTEGER, val_string TEXT)")
                db.execute(f"INSERT INTO {citydb}.feature VALUES (42, ?)", (gmlid,))
                db.execute(f"INSERT INTO {citydb}.property VALUES (42, ?)", (area,))
            for name, columns in (
                ("feature", [("id", "int"), ("objectid", "text")]),
                ("property", [("feature_id", "int"), ("val_string", "text")]),
            ):
                query = views.relation_query(
                    "citydb." + name, {"local": [A], "fdw": [B]}, rules, schemas, {p: columns for p in schemas}
                )
                db.execute(f"CREATE TEMP VIEW {name} AS {query}")
            rows = db.execute(
                "SELECT f.objectid, p.val_string FROM temp.feature f JOIN temp.property p ON p.feature_id = f.id"
            ).fetchall()
            self.assertEqual(set(rows), {("local-surface", "10"), ("remote-surface", "20")})


class SchemaConsumerTest(unittest.TestCase):
    def run_heat(self, method):
        infdb, db = MagicMock(), MagicMock()
        infdb.connect.return_value = db
        infdb.get_env_variable.return_value = B
        values = {
            "schema": "basedata",
            "simulation_year": 2025,
            "refurbishment": {},
            "method": method,
            "random_seed": 42,
            "heating_setpoint": 20,
            "Heated_Area_Ratio": 0.8,
            "storage": {"store_timeseries": False},
        }
        infdb.get_config_value.side_effect = lambda keys: (
            "ro_heat" if keys[-2:] == ["output", "schema"] else values.get(keys[-1])
        )
        db.prepare_source_views.return_value = "pg_temp"
        db.get_pandas_sqlfile.return_value.__len__.return_value = 1
        timedata = MagicMock()
        timedata.get_simulation_period.return_value = ("2025-01-01", "2026-01-01")
        namespace = {
            "InfDB": lambda **kwargs: infdb,
            "os": os,
            "np": MagicMock(),
            "pd": MagicMock(),
            "refurbishment": MagicMock(),
            "tabula_handling": MagicMock(),
            "timedata": timedata,
            "construction_year_col": "construction_year",
            "Generator": MagicMock(),
            "OUTPUT_DECIMAL_PLACES": 2,
            "preflight_tool": MagicMock(),
            "tabula_data": MagicMock(),
            "windows": MagicMock(),
            "window_weather": MagicMock(),
            "heat_balance": MagicMock(),
            "heating_season": MagicMock(),
            "iso13790": MagicMock(),
            "shared_walls": MagicMock(),
        }
        namespace["heat_balance"].is_heat_balance_enabled.return_value = False
        namespace["Generator"].return_value.generate.return_value = (MagicMock(), None)
        workflow.load_functions(ROOT / "tools/ro-heat/main.py", namespace)["main"]()
        return db, timedata

    def test_ro_heat_internal_routes_building_surface_and_mapping_inputs(self):
        db, _ = self.run_heat("1R0C_internal")
        self.assertEqual(
            db.prepare_source_views.call_args_list[0].args,
            (["buildings", "building_surface_area", "bld2ts"], B, "basedata"),
        )
        self.assertEqual(db.get_pandas_sqlfile.call_args_list[0].kwargs["format_params"]["input_schema"], "pg_temp")
        self.assertEqual(db.execute_sql_file.call_args.kwargs["format_params"]["basedata_schema"], "pg_temp")
        self.assertEqual(db.execute_sql_file.call_args.kwargs["format_params"]["output_schema"], "ro_heat")

    def test_ro_heat_entise_reads_mapping_and_weather_on_the_view_connection(self):
        db, timedata = self.run_heat("1R0C")
        for reader in (timedata.get_bld2ts, timedata.get_all_timeseries_data):
            self.assertIs(reader.call_args.kwargs["database_connection"], db.conn)
            self.assertEqual(reader.call_args.kwargs["basedata_schema"], "pg_temp")

    def test_actual_weather_reader_accepts_foreign_derived_inputs(self):
        test = weather_tests.RoHeatSourcesTest()
        test.setUp()
        try:
            db = test.db
            db.execute("ATTACH DATABASE ':memory:' AS basedata_fdw")
            db.execute("CREATE TABLE basedata_fdw.buildings (objectid TEXT, gemeindeschluessel TEXT)")
            db.execute("CREATE TABLE basedata_fdw.bld2ts (bld_objectid TEXT, ts_metadata_id INTEGER)")
            db.execute("INSERT INTO basedata_fdw.buildings VALUES ('remote', ?)", (B,))
            db.execute("INSERT INTO basedata_fdw.bld2ts VALUES ('remote', 1)")
            for name, columns, rule in (
                (
                    "buildings",
                    [("objectid", "text"), ("gemeindeschluessel", "text")],
                    {"scope_column": "gemeindeschluessel"},
                ),
                (
                    "bld2ts",
                    [("bld_objectid", "text"), ("ts_metadata_id", "int")],
                    {"global": True, "id_columns": ["ts_metadata_id"]},
                ),
            ):
                query = views.relation_query(
                    name, {"fdw": [B]}, {name: rule}, {"fdw": "basedata_fdw"}, {"fdw": columns}
                )
                db.execute(f"CREATE TEMP VIEW {name} AS {query}")
            self.assertEqual(
                test.read(B, opendata_schema="temp", basedata_schema="temp"),
                [{"ts_metadata_id": -1, "time": "2025-01-01", "value": 20.0}],
            )
            self.assertEqual(
                test.namespace["get_bld2ts"](db, B, basedata_schema="temp").rows,
                [{"bld_objectid": "remote", "ts_metadata_id": -1}],
            )
        finally:
            test.tearDown()

    def test_surface_sql_and_ways_use_resolved_or_exported_data(self):
        sql = (ROOT / "tools/infdb-basedata-buildings/sql/buildings_sql/04_a_fill_building_surface.sql").read_text()
        sql = sql.format(input_schema="pg_temp", citydb_schema="pg_temp", output_schema="basedata", ags=B)
        self.assertIn("LEFT JOIN pg_temp.feature", sql)
        self.assertIn("FROM pg_temp.property", sql)
        self.assertNotIn("citydb.", sql)
        ways = (ROOT / "tools/infdb-basedata-ways/sql/01_a_building_address.sql").read_text()
        self.assertIn("replace(b.street, ';', ', ')", ways)
        self.assertNotIn("b.feature_id", ways)
        self.assertNotIn("JOIN citydb.", ways)
        initialization = (ROOT / "tools/ro-heat/sql/00_initialization.sql").read_text()
        self.assertIn("IF to_regclass('basedata.buildings') IS NOT NULL THEN", initialization)

    def test_actual_heat_building_query_reads_precomputed_foreign_surface_areas(self):
        sql = (ROOT / "tools/ro-heat/sql/01_get_building_surface_data.sql").read_text()
        with sqlite3.connect(":memory:") as db:
            for schema in ("basedata", "basedata_fdw"):
                db.execute(f"ATTACH DATABASE ':memory:' AS {schema}")
                db.execute(
                    f"CREATE TABLE {schema}.building_surface_area "
                    "(building_objectid TEXT, area REAL, classname TEXT, gemeindeschluessel TEXT)"
                )
            db.execute(
                "CREATE TABLE basedata_fdw.buildings (objectid TEXT, floor_area REAL, floor_number INTEGER, "
                "height REAL, building_type TEXT, construction_year INTEGER, postcode INTEGER, gemeindeschluessel TEXT)"
            )
            db.execute("INSERT INTO basedata_fdw.buildings VALUES ('remote', 100, 2, 6, 'house', 2000, 80331, ?)", (B,))
            for schema, wall, roof in (("basedata", 1000, 1000), ("basedata_fdw", 80, 40)):
                db.executemany(
                    f"INSERT INTO {schema}.building_surface_area VALUES ('remote', ?, ?, ?)",
                    [(wall, "WallSurface", B), (roof, "RoofSurface", B)],
                )
            rows = db.execute(sql.format(input_schema="basedata_fdw", ags=B)).fetchall()
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0][-3:], (50.0, 40.0, 30.0))


if __name__ == "__main__":
    unittest.main()
