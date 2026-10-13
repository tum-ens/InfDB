"""Source-level resume and removal checks without a database or optional dependencies."""

import copy
import importlib.util
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch
from zipfile import BadZipFile, ZipFile

REPO = Path(__file__).resolve().parents[2]


def load_module(name, relative):
    if name in ("src.utils", "src.openmeteo"):
        from types import ModuleType

        parent = ModuleType(name.replace(".", "_") + "_fixture")
        parent.__path__ = [str(REPO / "services/infdb-import/src")]
        sys.modules[parent.__name__] = parent
        if name == "src.openmeteo":
            parent.utils = MagicMock()
            sys.modules[parent.__name__ + ".utils"] = parent.utils
        name = parent.__name__ + "." + name.split(".")[-1]
    spec = importlib.util.spec_from_file_location(name, REPO / relative)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


state = load_module("import_state", "services/infdb-import/src/import_state.py")


def load_lod2():
    dependencies = {name: MagicMock() for name in ("pyinfdb", "src", "shapely", "shapely.wkt", "shapely.geometry")}
    with patch.dict(sys.modules, dependencies):
        lod2 = load_module("src.lod2", "services/infdb-import/src/lod2.py")
    from urllib.parse import urlparse

    lod2.utils._aria2_targets.side_effect = lambda urls: [(url, Path(urlparse(url).path).name) for url in urls]
    lod2.utils.download_aria2c_many.return_value = set()
    lod2._redownload_invalid_gml_tiles = MagicMock()
    return lod2


class ModeDecisionTest(unittest.TestCase):
    def test_default_and_environment_override(self):
        self.assertEqual(state.resolve_mode(), ("clean", None))
        self.assertEqual(state.resolve_mode("", "update"), ("update", None))
        self.assertEqual(state.resolve_mode(" UPDATE ", "clean"), ("update", None))
        self.assertEqual(state.resolve_mode(None, "remove kwp-nrw"), ("remove", "kwp-nrw"))
        self.assertEqual(state.resolve_mode("remove bkg", "update"), ("remove", "bkg"))

    def test_invalid_modes_fail_closed(self):
        for value in ("remove", "remove a b", "update a", "typo", " "):
            with self.subTest(value=value), self.assertRaises(ValueError):
                state.resolve_mode(config_mode=value)

    def test_only_complete_unchanged_active_sources_are_skipped(self):
        for checkpoint in (
            None,
            {"status": "running", "config_hash": "same"},
            {"status": "failed", "config_hash": "same"},
            {"status": "complete", "config_hash": "changed"},
        ):
            self.assertTrue(state.should_run("update", True, "same", checkpoint))
        complete = {"status": "complete", "config_hash": "same"}
        self.assertFalse(state.should_run("update", True, "same", complete))
        self.assertTrue(state.should_run("clean", True, "same", complete))
        self.assertFalse(state.should_run("clean", False, "same", None))

    def test_hash_covers_scope_epsg_source_and_bkg_but_not_mode_or_other_sources(self):
        config = {
            "scope": ["09185149"],
            "sources": {"basemap": {"status": "active", "url": "old"}, "bkg": {"url": "boundary"}},
        }
        digest = state.config_hash(config, "basemap", 25832)
        reordered = {"sources": config["sources"], "scope": config["scope"], "mode": "update"}
        reordered["sources"]["tabula"] = {"status": "active"}
        self.assertEqual(digest, state.config_hash(reordered, "basemap", 25832))
        for change in ("scope", "source", "bkg", "epsg"):
            with self.subTest(change=change):
                changed = copy.deepcopy(config)
                epsg = 25832
                if change == "scope":
                    changed["scope"] = ["05119000"]
                elif change == "epsg":
                    epsg = 3035
                else:
                    changed["sources"]["basemap" if change == "source" else "bkg"]["url"] = "new"
                self.assertNotEqual(digest, state.config_hash(changed, "basemap", epsg))


class SourceOutputTest(unittest.TestCase):
    def targets(self, source, **config):
        return state.source_targets(source, {"sources": {source: config}})

    def test_census_inventory_version_invalidates_only_census_checkpoints(self):
        config = {"sources": {"zensus_2022": {}, "basemap": {}}}
        census_hash = state.config_hash(config, "zensus_2022", 25832)
        basemap_hash = state.config_hash(config, "basemap", 25832)
        with patch.object(state, "CENSUS_OUTPUT_LAYOUT_VERSION", 3, create=True):
            self.assertNotEqual(census_hash, state.config_hash(config, "zensus_2022", 25832))
            self.assertEqual(basemap_hash, state.config_hash(config, "basemap", 25832))

    def test_bkg_unprefixed_grid_and_openmeteo_fixed_table(self):
        bkg = self.targets(
            "bkg",
            schema="opendata",
            prefix="bkg",
            vg5000={"layer": ["vg5000_gem"]},
            geogitter={"table_name": "grid_cells"},
        )
        self.assertIn({"schema": "opendata", "name": "grid_cells"}, bkg)
        meteo = self.targets("openmeteo", schema="weather", prefix="custom")
        self.assertIn({"schema": "weather", "name": "openmeteo_ts_data"}, meteo)
        self.assertIn({"schema": "weather", "name": "custom_ts_metadata"}, meteo)

    def test_kwp_does_not_match_oberhausen_prefix(self):
        targets = self.targets(
            "kwp-nrw",
            schema="opendata",
            prefix="kwp_nrw",
            datasets=[{"table_name": "waermebedarf", "layer": ["input"]}],
        )
        self.assertTrue(any(state.matches_target("opendata", "kwp_nrw_waermebedarf", t) for t in targets))
        self.assertFalse(any(state.matches_target("opendata", "kwp_nrw_oberhausen_waermebedarf", t) for t in targets))

    def test_unprefixed_cloud_layers_and_dynamic_dwd(self):
        self.assertEqual(
            self.targets("nrw-opencloud", schema="need_intern", layer=["Raumwaermebedarf_ist"]),
            [{"schema": "need_intern", "name": "raumwaermebedarf_ist"}],
        )
        dwd = self.targets("dwd", schema="need_intern", status="active")
        self.assertTrue(state.matches_target("need_intern", "dwd_new_layer", dwd[0]))
        self.assertFalse(state.matches_target("opendata", "dwd_new_layer", dwd[0]))

    def test_lod2_preserves_shared_citydb(self):
        targets = self.targets("lod2", schema="opendata")
        self.assertIn({"schema": "opendata", "name": "building_surface"}, targets)
        self.assertFalse(any(t["schema"] == "citydb" for t in targets))

    def test_census_staging_and_bavaria_outputs(self):
        census = self.targets(
            "zensus_2022",
            schema="opendata",
            prefix="zensus",
            resolutions=["100m"],
            datasets=[{"year": 2022, "table_name": "population"}],
        )
        self.assertIn({"schema": "opendata", "name": "zensus_2022_100m_population__staging"}, census)
        bavaria = self.targets(
            "opendata_bavaria",
            schema="custom",
            datasets={"gelaendemodell_1m": {"table_name": "dgm"}, "tatsaechliche_nutzung": {"table_name": "tn"}},
        )
        self.assertIn({"schema": "custom", "name": "o_4_dgm"}, bavaria)
        self.assertIn({"schema": "opendata", "name": "tn"}, bavaria)

    def test_quoted_tabula_and_census_identifiers_preserve_case(self):
        tabula = self.targets("tabula", schema="opendata", prefix="Custom")
        self.assertIn({"schema": "opendata", "name": "Custom_layers"}, tabula)
        census = self.targets(
            "zensus_2022",
            schema="opendata",
            prefix="Custom",
            resolutions=["100m"],
            datasets=[{"year": 2022, "table_name": "Population"}],
        )
        self.assertIn({"schema": "opendata", "name": "Custom_2022_100m_Population"}, census)

    def test_census_inventory_covers_both_layouts_and_omitted_resolutions(self):
        targets = self.targets(
            "zensus_2022",
            schema="opendata",
            prefix="Custom",
            resolutions=["100m"],
            datasets=[{"year": 2022, "table_name": "Population"}],
        )
        self.assertIn({"schema": "opendata", "name": "Custom_2022_Population"}, targets)
        for resolution in ("100m", "1km", "10km"):
            for suffix in ("", "__staging", "_cells"):
                self.assertIn({"schema": "opendata", "name": f"Custom_2022_{resolution}_Population{suffix}"}, targets)
        self.assertFalse(any(state.matches_target("opendata", "Custom_2022_Population_extra", t) for t in targets))

    def test_census_removal_drops_cells_then_compatibility_views_then_category(self):
        targets = self.targets(
            "zensus_2022",
            schema="opendata",
            prefix="zensus",
            resolutions=["100m"],
            datasets=[{"year": 2022, "table_name": "population"}],
        )
        infdb = MagicMock()
        db = infdb.connect.return_value.__enter__.return_value
        db.execute_query.return_value = [
            ("opendata", "zensus_2022_population", "r"),
            ("opendata", "zensus_2022_100m_population", "v"),
            ("opendata", "zensus_2022_100m_population_cells", "m"),
            ("opendata", "zensus_2022_1km_population", "v"),
            ("opendata", "zensus_2022_1km_population_cells", "m"),
            ("opendata", "other_source", "r"),
        ]
        state.drop_outputs(infdb, targets, remove_source="zensus_2022")
        queries = [call.args[0] for call in db.execute_query.call_args_list]
        self.assertEqual(
            queries[1:4],
            [
                'DROP MATERIALIZED VIEW IF EXISTS "opendata"."zensus_2022_100m_population_cells", '
                '"opendata"."zensus_2022_1km_population_cells" RESTRICT;',
                'DROP VIEW IF EXISTS "opendata"."zensus_2022_100m_population", '
                '"opendata"."zensus_2022_1km_population" RESTRICT;',
                'DROP TABLE IF EXISTS "opendata"."zensus_2022_population" RESTRICT;',
            ],
        )
        self.assertTrue(queries[4].startswith("DELETE FROM infdb_import.source_checkpoint"))
        self.assertFalse(any("CASCADE" in query or "other_source" in query for query in queries))
        db.conn.commit.assert_called_once()

    def test_checkpoint_persistence_clears_finish_time_and_guards_hash(self):
        infdb = MagicMock()
        db = infdb.connect.return_value.__enter__.return_value
        targets = [{"schema": "opendata", "name": "old_layers"}]
        state.mark_started(infdb, "tabula", "newhash", targets)
        query, params = db.execute_query.call_args.args
        self.assertIn("finished_at = NULL", query)
        self.assertEqual(params[:2], ("tabula", "newhash"))
        state.mark_finished(infdb, "tabula", "newhash", True, [])
        query, params = db.execute_query.call_args.args
        self.assertIn("CURRENT_TIMESTAMP", query)
        self.assertIn("WHERE source = %s AND config_hash = %s", query)
        self.assertEqual(params, ("complete", True, "[]", "tabula", "newhash"))

    def test_schema_wide_cleanup_refuses_shared_schemas(self):
        for schema in ("opendata", "public", "citydb", "infdb_import", "pg_catalog"):
            with self.subTest(schema=schema), self.assertRaises(ValueError):
                self.targets("osm", staging_schema=schema)

    def test_removal_is_transactional_and_preserves_other_sources(self):
        infdb = MagicMock()
        db = infdb.connect.return_value.__enter__.return_value
        db.execute_query.return_value = [("opendata", "bkg_vg5000_gem", "r"), ("opendata", "tabula_layers", "r")]
        targets = [{"schema": "opendata", "name": "bkg_vg5000_gem"}]
        state.drop_outputs(infdb, targets, remove_source="bkg")
        queries = [call.args[0] for call in db.execute_query.call_args_list]
        self.assertIn('DROP TABLE IF EXISTS "opendata"."bkg_vg5000_gem" RESTRICT;', queries)
        self.assertFalse(any("tabula_layers" in q or "CASCADE" in q for q in queries))
        self.assertEqual(db.execute_query.call_args.args[1], ("bkg",))
        self.assertFalse(db.conn.autocommit)
        db.conn.commit.assert_called_once()
        db.conn.rollback.assert_not_called()

        db.reset_mock()
        db.execute_query.side_effect = [db.execute_query.return_value, RuntimeError("dependency")]
        with self.assertRaisesRegex(RuntimeError, "dependency"):
            state.drop_outputs(infdb, targets, remove_source="bkg")
        db.conn.rollback.assert_called_once()
        db.conn.commit.assert_not_called()
        self.assertFalse(any("DELETE" in call.args[0] for call in db.execute_query.call_args_list))


class ImportLifecycleTest(unittest.TestCase):
    def setUp(self):
        with patch.dict(sys.modules, {"pyinfdb": MagicMock(), "src": MagicMock(import_state=state)}):
            self.main = load_module("import_main", "services/infdb-import/main.py")
        self.infdb = self.main.InfDB.return_value
        self.infdb.get_toolname.return_value = "infdb-import"
        self.config = {
            "sources": {
                source: {"status": "active", "schema": "opendata", "prefix": source}
                for source in ("bkg", "tabula", "osm")
            }
        }
        self.infdb.get_config_value.return_value = self.config
        self.infdb.get_db_parameters_dict.return_value = {"epsg": 25832}
        self.db = self.infdb.connect.return_value.__enter__.return_value
        self.db.execute_query.return_value = [(True,)]
        self.main.utils.if_active.return_value = False
        self.main.utils.if_multiprocesing.return_value = False
        self.checkpoints = {}
        self.events = []

        def started(infdb, source, digest, targets):
            self.events.append((source, "running"))
            self.checkpoints[source] = {"status": "running", "config_hash": digest, "targets": targets}

        def finished(infdb, source, digest, success, targets=None):
            self.events.append((source, "complete" if success else "failed"))
            self.checkpoints[source]["status"] = "complete" if success else "failed"

        for name, kwargs in (
            ("ensure_state", {}),
            ("reset_checkpoints", {}),
            ("drop_outputs", {}),
            ("get_checkpoint", {"side_effect": lambda infdb, source: self.checkpoints.get(source)}),
            ("mark_started", {"side_effect": started}),
            ("mark_finished", {"side_effect": finished}),
        ):
            patcher = patch.object(state, name, **kwargs)
            patcher.start()
            self.addCleanup(patcher.stop)

    def run_update(self):
        class InlineProcess:
            def __init__(self, target, args, name):
                self.target, self.args, self.name = target, args, name
                self.exitcode = None

            def start(self):
                try:
                    self.target(*self.args)
                    self.exitcode = 0
                except BaseException:
                    self.exitcode = 1

            def join(self):
                pass

            def close(self):
                pass

            def is_alive(self):
                return False

        with (
            patch.dict(os.environ, INFDB_IMPORT_REPLACE="true", INFDB_IMPORT_MODE="update"),
            patch.object(self.main.mp, "Process", InlineProcess),
        ):
            self.main.main()

    def test_update_resumes_only_failed_source_and_keeps_completed_sources(self):
        self.main.tabula.load.side_effect = SystemExit(0)
        self.main.osm.load.return_value = False
        with self.assertRaisesRegex(RuntimeError, "osm"):
            self.run_update()
        self.assertEqual(
            self.events,
            [
                ("bkg", "running"),
                ("bkg", "complete"),
                ("tabula", "running"),
                ("tabula", "complete"),
                ("osm", "running"),
                ("osm", "failed"),
            ],
        )
        self.events.clear()
        self.main.osm.load.return_value = True
        self.run_update()
        self.assertEqual(self.events, [("osm", "running"), ("osm", "complete")])
        self.main.bkg.load.assert_called_once()
        self.main.tabula.load.assert_called_once()
        self.assertEqual(self.main.osm.load.call_count, 2)
        self.assertFalse(
            any(
                "DROP SCHEMA" in call.args[0] or "pg_terminate_backend" in call.args[0]
                for call in self.db.execute_query.call_args_list
            )
        )
        state.reset_checkpoints.assert_not_called()

    def test_lod2_derived_table_failure_keeps_source_unfinished(self):
        self.config["sources"]["lod2"] = {"status": "active", "schema": "opendata"}
        self.main.utils.create_building_tables.side_effect = RuntimeError("derived tables")
        with self.assertRaisesRegex(RuntimeError, "derived tables"):
            self.main._load_source(self.infdb, "lod2", self.main.lod2.load, "update")
        self.assertEqual(self.checkpoints["lod2"]["status"], "failed")

    def test_lod2_missing_download_is_retried_by_update(self):
        lod2 = load_lod2()
        self.config["sources"] = {"lod2": {"status": "active", "schema": "opendata"}}
        self.main.LOADERS = [("lod2", lod2.load)]
        lod2.utils.get_number_processes.return_value = 1
        urls = ["https://example.test/first.gml", "https://example.test/second.gml"]
        with (
            tempfile.TemporaryDirectory() as folder,
            patch.object(lod2, "_build_urls_for_region", return_value=urls),
            patch.object(lod2, "_build_url_for_hesse_bergstrasse", return_value=[]),
            patch.object(lod2, "_import_lod2_files_in_parallel", return_value=True) as citydb,
        ):
            self.infdb.get_config_path.return_value = folder
            Path(folder, "first.gml").write_text("<CityModel/>")
            with self.assertRaisesRegex(RuntimeError, "lod2"):
                self.run_update()
            self.assertEqual(self.checkpoints["lod2"]["status"], "failed")
            citydb.assert_not_called()
            self.main.utils.create_building_tables.assert_not_called()

            Path(folder, "second.gml").write_text("<CityModel/>")
            self.events.clear()
            self.run_update()
            self.assertEqual(self.events, [("lod2", "running"), ("lod2", "complete")])
            self.assertEqual(
                citydb.call_args.kwargs["gml_files"], [str(Path(folder, name)) for name in ("first.gml", "second.gml")]
            )
            self.main.utils.create_building_tables.assert_called_once()
            self.run_update()
            citydb.assert_called_once()

    def test_census_missing_resolution_is_retried_by_update(self):
        with patch.dict(sys.modules, {"pyinfdb": MagicMock(), "src": MagicMock()}):
            census = load_module("src.census2022", "services/infdb-import/src/census2022_2011.py")
        dataset = {
            "name": "Population",
            "status": "active",
            "year": 2022,
            "table_name": "population",
            "url": "https://example.test/population.zip",
        }
        self.config["sources"] = {
            "zensus_2022": {
                "status": "active",
                "schema": "opendata",
                "prefix": "zensus",
                "years": [2022],
                "resolutions": ["100m", "1km"],
                "datasets": [dataset],
                "url": "https://example.test/census",
            }
        }
        self.main.LOADERS = [("zensus_2022", census.load)]
        census.InfDB.return_value = self.infdb
        census.census_tables.RESOLUTIONS = ("100m", "1km", "10km")

        def config_value(keys):
            value = self.config
            for key in keys[1:]:
                value = value.get(key) if isinstance(value, dict) else None
            return value

        self.infdb.get_config_value.side_effect = config_value
        census.utils.get_website_links.return_value = [dataset["url"]]
        census.utils.get_number_processes.return_value = 1
        pool_patcher = patch.object(census.mp, "Pool")
        pool = pool_patcher.start().return_value.__enter__.return_value
        self.addCleanup(pool_patcher.stop)
        pool.starmap.side_effect = lambda fn, args: [fn(*arg) for arg in args]
        with tempfile.TemporaryDirectory() as folder:
            self.infdb.get_config_path.return_value = folder
            census.utils.download_files.return_value = [str(Path(folder, "population.zip"))]
            census.utils.get_file.side_effect = lambda _, resolution, *_args: (
                str(Path(folder, resolution + ".csv")) if Path(folder, resolution + ".csv").is_file() else None
            )
            Path(folder, "100m.csv").write_text("x_mp_100m;y_mp_100m\n")
            with self.assertRaisesRegex(RuntimeError, "zensus_2022"):
                self.run_update()
            self.assertEqual(self.checkpoints["zensus_2022"]["status"], "failed")
            census.utils.fast_copy_points_csv.assert_called_once()

            Path(folder, "1km.csv").write_text("x_mp_1km;y_mp_1km\n")
            self.events.clear()
            self.run_update()
            self.assertEqual(self.events, [("zensus_2022", "running"), ("zensus_2022", "complete")])
            self.assertEqual(census.utils.fast_copy_points_csv.call_count, 3)
            self.run_update()
            self.assertEqual(census.utils.fast_copy_points_csv.call_count, 3)

    def test_dwd_empty_geopackage_is_retried_by_update(self):
        with patch.dict(sys.modules, {"pyinfdb": MagicMock(), "src": MagicMock()}):
            dwd = load_module("src.dwd", "services/infdb-import/src/dwd.py")
        self.config["sources"] = {"dwd": {"status": "active", "schema": "opendata", "prefix": "dwd"}}
        self.main.LOADERS = [("dwd", dwd.load)]
        dwd.utils.get_file_from_url.return_value = ["data.gpkg"]
        dwd.utils.get_gpkg_layers.return_value = []
        with tempfile.TemporaryDirectory() as folder:
            self.infdb.get_config_path.return_value = folder
            with self.assertRaisesRegex(RuntimeError, "dwd"):
                self.run_update()
            self.assertEqual(self.checkpoints["dwd"]["status"], "failed")
            dwd.utils.import_layers.assert_not_called()

            dwd.utils.get_gpkg_layers.return_value = ["weather"]
            self.events.clear()
            self.run_update()
            self.assertEqual(self.events, [("dwd", "running"), ("dwd", "complete")])
            dwd.utils.import_layers.assert_called_once()
            self.run_update()
            dwd.utils.import_layers.assert_called_once()

    def test_census_transactional_publisher_keeps_2022_outputs_during_update(self):
        self.config["sources"] = {
            "zensus_2022": {
                "status": "active",
                "schema": "opendata",
                "prefix": "zensus",
                "resolutions": ["100m"],
                "datasets": [{"year": 2022, "table_name": "population"}, {"year": 2011, "table_name": "population"}],
            }
        }
        publisher = MagicMock()
        namespace = {"census_tables": publisher}
        exec("def load(infdb):\n    census_tables.publish_category(infdb)\n", namespace)
        for failure in (None, RuntimeError("publication failed")):
            with self.subTest(failure=failure):
                state.drop_outputs.reset_mock()
                publisher.publish_category.side_effect = failure
                if failure:
                    with self.assertRaisesRegex(RuntimeError, "publication failed"):
                        self.main._load_source(self.infdb, "zensus_2022", namespace["load"], "update")
                    self.assertEqual(self.checkpoints["zensus_2022"]["status"], "failed")
                else:
                    self.main._load_source(self.infdb, "zensus_2022", namespace["load"], "update")
                    self.assertEqual(self.checkpoints["zensus_2022"]["status"], "complete")
                self.assertEqual(
                    state.drop_outputs.call_args.args[1],
                    [
                        {"schema": "opendata", "name": "zensus_2011_100m_population"},
                        {"schema": "opendata", "name": "zensus_2011_100m_population__staging"},
                    ],
                )
        self.assertEqual(publisher.publish_category.call_count, 2)

    def test_interruption_and_nonzero_system_exit_are_not_complete(self):
        for failure in (KeyboardInterrupt(), SystemExit(1)):
            with self.subTest(failure=failure):
                self.main.tabula.load.side_effect = failure
                with self.assertRaises(type(failure)):
                    self.main._load_source(self.infdb, "tabula", self.main.tabula.load, "update")
                self.assertEqual(self.checkpoints["tabula"]["status"], "failed")

    def test_changed_configuration_cleans_both_previous_and_current_targets(self):
        old = [{"schema": "old", "name": "old_layers"}]
        self.checkpoints["tabula"] = {"status": "complete", "config_hash": "old", "targets": old}
        self.main._load_source(self.infdb, "tabula", self.main.tabula.load, "update")
        targets = state.drop_outputs.call_args.args[1]
        self.assertIn(old[0], targets)
        self.assertIn({"schema": "opendata", "name": "tabula_layers"}, targets)
        completed_targets = state.mark_finished.call_args.args[4]
        self.assertNotIn(old[0], completed_targets)

    def test_remove_inactive_source_never_runs_loaders_or_global_cleanup(self):
        self.config["sources"]["tabula"]["status"] = "not-active"
        with patch.dict(os.environ, INFDB_IMPORT_REPLACE="true", INFDB_IMPORT_MODE="remove tabula"):
            self.main.main()
        state.drop_outputs.assert_called_once()
        self.assertEqual(state.drop_outputs.call_args.kwargs, {"remove_source": "tabula"})
        self.main.bkg.load.assert_not_called()
        self.db.execute_sql_file.assert_not_called()

    def test_invalid_mode_or_source_never_connects(self):
        for value in ("typo", "remove unknown"):
            with (
                self.subTest(value=value),
                patch.dict(os.environ, INFDB_IMPORT_REPLACE="true", INFDB_IMPORT_MODE=value),
                self.assertRaises(ValueError),
            ):
                self.main.main()
        self.infdb.connect.assert_not_called()

    def test_busy_import_lock_never_modifies_state(self):
        self.db.execute_query.return_value = [(False,)]
        with (
            patch.dict(os.environ, INFDB_IMPORT_REPLACE="true", INFDB_IMPORT_MODE="update"),
            self.assertRaisesRegex(RuntimeError, "already running"),
        ):
            self.main.main()
        state.ensure_state.assert_not_called()


class LoaderFailureTest(unittest.TestCase):
    def test_lod2_unresolved_expected_files_fail(self):
        lod2 = load_lod2()
        with tempfile.TemporaryDirectory() as folder:
            with ZipFile(Path(folder, "empty.zip"), "w") as archive:
                archive.writestr("readme.txt", "No GML")
            Path(folder, "invalid.zip").write_text("Not a ZIP")
            Path(folder, "unsupported.txt").write_text("Not GML")
            for filename in ("missing.gml", "empty.zip", "invalid.zip", "unsupported.txt"):
                with (
                    self.subTest(filename=filename),
                    self.assertRaises(BadZipFile if filename == "invalid.zip" else RuntimeError),
                ):
                    lod2._urls_to_local_citygml_paths(["https://example.test/" + filename], folder, MagicMock())

    def test_bkg_failure_reaches_checkpoint_wrapper(self):
        with patch.dict(sys.modules, {"pyinfdb": MagicMock(), "src": MagicMock()}):
            bkg = load_module("src.bkg", "services/infdb-import/src/bkg.py")
        infdb = MagicMock()
        infdb.get_config_path.side_effect = RuntimeError("failed download path")
        with self.assertRaisesRegex(RuntimeError, "failed download path"):
            bkg.load(infdb)

    def test_building_table_failure_is_not_swallowed(self):
        dependencies = {
            name: MagicMock()
            for name in ("pyinfdb", "chardet", "geopandas", "psycopg2", "requests", "bs4", "pySmartDL")
        }
        with patch.dict(sys.modules, dependencies):
            utils = load_module("src.utils", "services/infdb-import/src/utils.py")
        infdb = MagicMock()
        infdb.get_config_value.return_value = "opendata"
        infdb.connect.return_value.__enter__.return_value.execute_sql_file.side_effect = RuntimeError("building SQL")
        with self.assertRaisesRegex(RuntimeError, "building SQL"):
            utils.create_building_tables(infdb)

    def test_openmeteo_metadata_failure_does_not_report_success(self):
        dependencies = {
            name: MagicMock()
            for name in ("pyinfdb", "src", "openmeteo_requests", "pandas", "requests_cache", "retry_requests")
        }
        with patch.dict(sys.modules, dependencies):
            meteo = load_module("src.openmeteo", "services/infdb-import/src/openmeteo.py")
        meteo.create_session = MagicMock()
        for query_number in (1, 2):
            infdb = MagicMock()
            infdb.get_config_value.side_effect = lambda keys: {
                "start_time": "2025-01-01",
                "end_time": "2025-12-31",
                "schema": "opendata",
                "prefix": "openmeteo",
            }.get(keys[-1])
            db = infdb.connect.return_value.__enter__.return_value
            db.execute_query.side_effect = [None] * (query_number - 1) + [RuntimeError("metadata")] + [None] * 3
            with self.subTest(query_number=query_number), self.assertRaisesRegex(RuntimeError, "metadata"):
                meteo.fetch_timeseries(MagicMock(), MagicMock(), infdb, ["temperature_2m"])


if __name__ == "__main__":
    unittest.main()
