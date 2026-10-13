"""Offline tests: real YAML config, synthetic unit rows and an in-memory source."""

import importlib
import logging
import os
import sys
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import MagicMock, patch
from zipfile import ZipFile

import pandas as pd
from pyinfdb.config import InfdbConfig
from shapely import wkt
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.dialects import postgresql

# The repo also has a regular `src` package; give this service's namespace a unique name.
package = ModuleType("infdb_import_src")
package.__path__ = [str(Path(__file__).resolve().parents[1] / "src")]
sys.modules[package.__name__] = package
openmastr = importlib.import_module("infdb_import_src.openmastr")

ROOT = Path(__file__).resolve().parents[3]


class ConfigInfDB:
    def __init__(self):
        self.config = InfdbConfig("infdb-import", str(ROOT / "configs/config-infdb-import.yml.template"))
        self.log = MagicMock()

    def get_toolname(self):
        return "infdb-import"

    def get_config_value(self, keys):
        return self.config.get_value(keys)

    def get_config_path(self, keys, type):
        return self.config.get_path(keys, type)

    def get_worker_logger(self):
        return self.log


def unit(identifier, ags, lon="11.5", lat="48.5"):
    return {
        "EinheitMastrNummer": identifier,
        "Gemeindeschluessel": ags,
        "Laengengrad": lon,
        "Breitengrad": lat,
        "Nettonennleistung": 3.5,
    }


class OpenMastrTest(unittest.TestCase):
    def setUp(self):
        self.infdb = ConfigInfDB()
        self.options = self.infdb.config.get_value(["infdb-import", "sources", "openmastr"])

    def test_template_inactive_and_path_resolved(self):
        options = openmastr.read_options(self.infdb)
        self.assertEqual(self.options["status"], "inactive")
        self.assertEqual(options["schema"], "opendata")
        self.assertEqual(options["prefix"], "mastr")
        self.assertEqual(options["tables"][0], "EinheitenSolar")
        self.assertEqual(Path(options["base_path"]).name, "openmastr")
        self.assertNotIn("{", options["base_path"])
        with patch.object(openmastr, "download_registry") as download:
            self.assertTrue(openmastr.load(self.infdb))
            download.assert_not_called()

    def test_old_config_without_openmastr_skips(self):
        del self.infdb.config.get_config()["infdb-import"]["sources"]["openmastr"]
        self.assertTrue(openmastr.load(self.infdb))

    def test_invalid_options(self):
        cases = [
            ("technologies", []),
            ("technologies", "solar"),
            ("technologies", ["market"]),
            ("technologies", ["solar", "solar"]),
            ("technologies", [[]]),
            ("schema", "opendata; DROP SCHEMA x"),
            ("prefix", "A"),
            ("prefix", "x" * 63),
            ("chunksize", 0),
            ("chunksize", True),
            ("date", 20261003),
            ("date", "20260230"),
        ]
        for key, value in cases:
            with self.subTest(key=key, value=value):
                previous = self.options[key]
                self.options[key] = value
                with self.assertRaises(ValueError):
                    openmastr.read_options(self.infdb)
                self.options[key] = previous
        self.options["date"] = "20261003"
        self.assertEqual(openmastr.read_options(self.infdb)["date"], "20261003")

    def test_exact_ags_selection_and_missing_coordinates(self):
        frame = pd.DataFrame(
            [
                unit("inside", "09185149"),
                unit("zero", "9185149"),
                unit("other", "09185148"),
                unit("missing", None),
                unit("partial", "09"),
                unit("float", "9185149.0"),
                unit("hidden", "09185149", None, None),
                unit("invalid", "09185149", "bad", "91"),
                unit("second", "05119000"),
            ]
        )
        result = openmastr.transform_units(frame, ["09185149", "05119000"], 4326)
        self.assertEqual(result["einheitmastrnummer"].tolist(), ["inside", "zero", "hidden", "invalid", "second"])
        self.assertEqual(result.loc[1, "gemeindeschluessel"], "09185149")
        self.assertEqual(result.loc[0, "geom"], "SRID=4326;POINT (11.5 48.5)")
        self.assertIsNone(result.loc[6, "geom"])
        self.assertIsNone(result.loc[7, "geom"])
        self.assertEqual(result.loc[0, "nettonennleistung"], 3.5)
        self.assertNotIn("geom", frame.columns)
        self.assertTrue(openmastr.transform_units(frame, [], 4326).empty)

    def test_geometry_reprojection(self):
        frame = pd.DataFrame([unit("point", "09185149", lon="10", lat="52")])
        result = openmastr.transform_units(frame, ["09185149"], 3035)
        self.assertTrue(result.loc[0, "geom"].startswith("SRID=3035;"))
        point = wkt.loads(result.loc[0, "geom"].split(";", 1)[1])
        # EPSG:3035's projection centre (10 E, 52 N) has these false easting/northing values.
        self.assertAlmostEqual(point.x, 4321000, delta=1)
        self.assertAlmostEqual(point.y, 3210000, delta=1)

    def test_missing_columns_fail(self):
        with self.assertRaisesRegex(ValueError, "Gemeindeschluessel"):
            openmastr.transform_units(pd.DataFrame({"EinheitMastrNummer": ["id"]}), ["09185149"], 4326)

    def test_empty_scope_fails_before_download(self):
        self.options["status"] = "active"
        with (
            patch.object(openmastr.utils, "fetch_scope_ags_from_db", return_value=[]),
            patch.object(openmastr, "download_registry") as download,
        ):
            with self.assertRaises(SystemExit) as exited:
                openmastr.load(self.infdb)
            self.assertEqual(exited.exception.code, 1)
            download.assert_not_called()
            self.infdb.log.exception.assert_called_once()

    def test_download_failure_has_existing_exit_contract(self):
        self.options["status"] = "active"
        self.infdb.get_db_parameters_dict = lambda: {"epsg": 3035}
        with tempfile.TemporaryDirectory(prefix="infdb-161-") as directory:
            self.options["path"]["base"] = directory
            with (
                patch.object(openmastr.utils, "fetch_scope_ags_from_db", return_value=["09185149"]),
                patch.object(openmastr, "download_registry", side_effect=RuntimeError("download failed")),
                patch.object(openmastr, "import_units") as import_units,
            ):
                with self.assertRaises(SystemExit) as exited:
                    openmastr.load(self.infdb)
                self.assertEqual(exited.exception.code, 1)
                import_units.assert_not_called()

    def test_active_success_has_existing_exit_contract(self):
        self.options["status"] = "active"
        self.infdb.get_db_parameters_dict = lambda: {"epsg": 3035}
        self.infdb.get_db_engine = MagicMock()
        with tempfile.TemporaryDirectory(prefix="infdb-161-") as directory:
            self.options["path"]["base"] = directory
            with (
                patch.object(openmastr.utils, "fetch_scope_ags_from_db", return_value=["09185149"]),
                patch.object(openmastr, "download_registry") as download,
                patch.object(openmastr, "import_units") as import_units,
            ):
                with self.assertRaises(SystemExit) as exited:
                    openmastr.load(self.infdb)
                self.assertEqual(exited.exception.code, 0)
                download.assert_called_once()
                import_units.assert_called_once()
                self.assertEqual(import_units.call_args.args[3:5], (["09185149"], 3035))

    def test_pinned_download_arguments_and_logged_error_detection(self):
        fake_registry = MagicMock()
        fake_module = SimpleNamespace(Mastr=MagicMock(return_value=fake_registry))
        previous_home = os.environ.get("MASTR_PROJECT_HOME_DIR")
        with tempfile.TemporaryDirectory(prefix="infdb-161-") as directory:
            options = openmastr.read_options(self.infdb)
            options["base_path"] = directory
            options["date"] = "20261002"

            def local_download(**kwargs):
                folder = Path(directory) / "strict-snapshots" / "data" / "xml_download"
                folder.mkdir(parents=True, exist_ok=True)
                self.write_xml_archive(folder / "Gesamtdatenexport_20261002.zip", options["tables"])

            fake_registry.download.side_effect = local_download
            engine = create_engine("sqlite://")
            try:
                with patch.dict(sys.modules, {"open_mastr": fake_module}):
                    openmastr.download_registry(options, engine, self.infdb.log)
                    fake_module.Mastr.assert_called_once_with(
                        engine=engine,
                        output_dir=str(Path(directory) / "strict-snapshots"),
                    )
                    fake_registry.download.assert_called_once_with(
                        method="bulk",
                        data=options["technologies"],
                        date="20261002",
                        english=False,
                        add_views_for_old_table_names=False,
                    )

                    def swallowed_error(**kwargs):
                        self.assertEqual(os.environ["NUMBER_OF_PROCESSES"], "0")
                        logging.getLogger("open-MaStR").error("Error processing file")

                    fake_registry.download.side_effect = swallowed_error
                    with self.assertRaisesRegex(RuntimeError, "incomplete snapshot"):
                        openmastr.download_registry(options, engine, self.infdb.log)
            finally:
                engine.dispose()
        self.assertEqual(os.environ.get("MASTR_PROJECT_HOME_DIR"), previous_home)

    def test_chunked_import_preserves_types_and_empty_table(self):
        source = create_engine("sqlite://")
        target = MagicMock()
        options = openmastr.read_options(self.infdb)
        options.update(tables=["EinheitenSolar"], chunksize=1)
        fixture = pd.DataFrame([unit("outside", "09185148"), unit("inside", "09185149")])
        fixture.to_sql("EinheitenSolar", source, index=False)
        try:
            with patch.object(pd.DataFrame, "to_sql", autospec=True) as write:
                openmastr.import_units(source, target, options, ["09185149"], 3035, self.infdb.log)
                self.assertEqual(write.call_count, 2)
                empty_call, data_call = write.call_args_list
                self.assertTrue(empty_call.args[0].empty)
                self.assertEqual(empty_call.kwargs["if_exists"], "replace")
                self.assertEqual(data_call.kwargs["if_exists"], "append")
                self.assertEqual(data_call.args[0]["einheitmastrnummer"].tolist(), ["inside"])
                self.assertEqual(data_call.args[1], "mastr_einheitensolar")
                self.assertEqual(data_call.kwargs["schema"], "opendata")
                self.assertEqual(str(data_call.kwargs["dtype"]["nettonennleistung"]), "FLOAT")
                self.assertEqual(data_call.kwargs["dtype"]["geom"].srid, 3035)
                self.assertIs(data_call.args[2], target.begin.return_value.__enter__.return_value)
            with patch.object(pd.DataFrame, "to_sql", autospec=True) as write:
                openmastr.import_units(source, target, options, ["05119000"], 3035, self.infdb.log)
                self.assertEqual(write.call_count, 1)
                self.assertTrue(write.call_args.args[0].empty)
            with source.begin() as connection:
                connection.execute(text('ALTER TABLE "EinheitenSolar" DROP COLUMN "Gemeindeschluessel"'))
            with patch.object(pd.DataFrame, "to_sql", autospec=True) as write:
                with self.assertRaisesRegex(ValueError, "missing columns"):
                    openmastr.import_units(source, target, options, ["09185149"], 3035, self.infdb.log)
                write.assert_not_called()
        finally:
            source.dispose()

    def test_ags_filter_runs_before_rows_reach_pandas(self):
        source = create_engine("sqlite://")
        target = MagicMock()
        options = openmastr.read_options(self.infdb)
        options.update(tables=["EinheitenSolar"], chunksize=2)
        fixture = pd.DataFrame(
            [
                unit("outside", "09185148"),
                unit("inside", "09185149"),
                unit("zero", "9185149"),
                unit("space", " 09185149 "),
                unit("tabs", "\t9185149\n"),
                unit("unicode", "\u00a009185149\u3000"),
                unit("partial", "09"),
                unit("float", "9185149.0"),
                unit("missing", None),
                unit("second", "05119000"),
                unit("double-zero", "185149"),
            ]
        )
        fixture.to_sql("EinheitenSolar", source, index=False)
        expected = ["inside", "zero", "space", "tabs", "unicode", "second"]
        try:
            with (
                patch.object(pd.DataFrame, "to_sql", autospec=True) as write,
                patch.object(pd, "read_sql", wraps=pd.read_sql) as read,
                patch.object(openmastr, "transform_units", wraps=openmastr.transform_units) as transform,
            ):
                openmastr.import_units(source, target, options, ["09185149", "05119000"], 4326, self.infdb.log)
                # Observe actual SQLite results at the pandas-to-transform boundary.
                inputs = [call.args[0] for call in transform.call_args_list if not call.args[0].empty]
                self.assertEqual(pd.concat(inputs)["EinheitMastrNummer"].tolist(), expected)
                self.assertTrue(all(len(frame) <= 2 for frame in inputs))
                outputs = [call.args[0] for call in write.call_args_list if call.kwargs["if_exists"] == "append"]
                self.assertEqual(pd.concat(outputs)["einheitmastrnummer"].tolist(), expected)
                self.assertIn("WHERE", str(read.call_args.args[0]))
        finally:
            source.dispose()

    @contextmanager
    def real_package(self):
        # Real bulk API and bundled XSDs; isolate package logs, HTTP and DB ingestion.
        root_log = logging.getLogger()
        previous_handlers, previous_level = root_log.handlers[:], root_log.level
        source = create_engine("sqlite://")
        try:
            with (
                tempfile.TemporaryDirectory(prefix="infdb-161-api-") as directory,
                patch.dict(os.environ, {"MASTR_PROJECT_HOME_DIR": directory}),
                patch("logging.StreamHandler.emit"),
            ):
                # Pinned open-mastr 1.0.0 has no stubs or py.typed marker.
                from open_mastr import mastr  # type: ignore[import-untyped]

                # Pinned open-mastr 1.0.0 has no stubs or py.typed marker.
                from open_mastr.xml_download import utils_download_bulk as bulk  # type: ignore[import-untyped]

                def local_docs(zipped_docs_file_path, **kwargs):
                    with ZipFile(zipped_docs_file_path, "w") as archive:
                        for path in mastr._get_fallback_xsd().glob("*.xsd"):
                            archive.write(path, f"xsd/{path.name}")

                self.options["path"]["base"] = directory
                with (
                    patch.object(mastr, "download_documentation", side_effect=local_docs),
                    patch.object(mastr, "write_mastr_xml_to_database") as write,
                ):
                    yield directory, source, mastr, bulk, write
        finally:
            source.dispose()
            for handler in root_log.handlers:
                if handler not in previous_handlers:
                    handler.close()
            root_log.handlers = previous_handlers
            root_log.setLevel(previous_level)

    @staticmethod
    def write_xml_archive(path, tables):
        with ZipFile(path, "w") as archive:
            for table in tables:
                archive.writestr(f"{table}_1.xml", f"<{table}/>")

    def test_real_package_api_and_all_unit_table_names_offline(self):
        with self.real_package() as (_, source, mastr, _, write):
            self.options["technologies"] = list(openmastr.UNIT_TABLES)
            options = openmastr.read_options(self.infdb)

            def local_xml(path, *args):
                self.write_xml_archive(path, options["tables"])

            with patch.object(mastr, "download_xml_Mastr", side_effect=local_xml):
                openmastr.download_registry(options, source, self.infdb.log)
            for names in openmastr.UNIT_TABLES.values():
                for name in names:
                    columns = inspect(source).get_columns(name)
                    self.assertTrue(openmastr.REQUIRED_COLUMNS <= {column["name"] for column in columns}, name)
                    for column in columns:
                        column["type"].as_generic().compile(dialect=postgresql.dialect())
            write.assert_called_once()
            self.assertTrue(write.call_args.kwargs["bulk_cleansing"])

    def test_missing_selected_xml_fails_before_target_import(self):
        with self.real_package() as (_, source, _, bulk, _):
            self.options.update(status="active", technologies=["solar", "wind"], date="20261002")
            self.infdb.get_db_parameters_dict = lambda: {"epsg": 3035}
            self.infdb.get_db_engine = MagicMock()

            def missing_wind(path, url, tables):
                self.write_xml_archive(path, ["EinheitenSolar", "AnlagenEegSolar", "Katalogwerte"])

            with (
                patch.object(openmastr, "create_engine", return_value=source),
                patch.object(openmastr.utils, "fetch_scope_ags_from_db", return_value=["09185149"]),
                patch.object(bulk.requests, "get", return_value=SimpleNamespace(status_code=200)),
                patch.object(bulk, "partial_download_with_unzip_http", side_effect=missing_wind),
                patch.object(openmastr, "import_units") as import_units,
            ):
                with self.assertRaises(SystemExit) as exited:
                    openmastr.load(self.infdb)
                self.assertEqual(exited.exception.code, 1)
                import_units.assert_not_called()
                self.infdb.get_db_engine.assert_not_called()
                self.assertIn("EinheitenWind", str(self.infdb.log.exception.call_args))

    def test_previous_day_fallback_fails_before_download_or_target_import(self):
        with self.real_package() as (directory, source, _, bulk, _):
            self.options.update(status="active", technologies=["solar"], date="20261002")
            self.infdb.get_db_parameters_dict = lambda: {"epsg": 3035}
            self.infdb.get_db_engine = MagicMock()

            def local_xml(path, url, tables):
                self.write_xml_archive(path, ["EinheitenSolar", "AnlagenEegSolar", "Katalogwerte"])

            with (
                patch.object(openmastr, "create_engine", return_value=source),
                patch.object(openmastr.utils, "fetch_scope_ags_from_db", return_value=["09185149"]),
                patch.object(
                    bulk.requests,
                    "get",
                    side_effect=[
                        SimpleNamespace(status_code=404),
                        SimpleNamespace(status_code=200),
                    ],
                ) as http,
                patch.object(bulk, "partial_download_with_unzip_http", side_effect=local_xml) as download,
                patch.object(openmastr, "import_units") as import_units,
            ):
                with self.assertRaises(SystemExit) as exited:
                    openmastr.load(self.infdb)
                self.assertEqual(exited.exception.code, 1)
                self.assertEqual(http.call_count, 1)
                self.assertIn("20261002", http.call_args.args[0])
                download.assert_not_called()
                import_units.assert_not_called()
                self.infdb.get_db_engine.assert_not_called()
                self.assertEqual(list(Path(directory).rglob("Gesamtdatenexport_*.zip")), [])

    def test_legacy_cached_snapshot_is_not_reused(self):
        with self.real_package() as (directory, source, _, bulk, _):
            self.options.update(technologies=["solar"], date="20261002")
            options = openmastr.read_options(self.infdb)
            legacy = Path(directory) / "data" / "xml_download" / "Gesamtdatenexport_20261002.zip"
            legacy.parent.mkdir(parents=True)
            tables = ["EinheitenSolar", "AnlagenEegSolar", "Katalogwerte"]
            self.write_xml_archive(legacy, tables)
            legacy_bytes = legacy.read_bytes()

            def local_xml(path, url, missing):
                self.write_xml_archive(path, tables)

            with (
                patch.object(bulk.requests, "get", return_value=SimpleNamespace(status_code=200)) as http,
                patch.object(bulk, "partial_download_with_unzip_http", side_effect=local_xml),
            ):
                openmastr.download_registry(options, source, self.infdb.log)
                http.assert_called_once()
                self.assertIn("20261002", http.call_args.args[0])
            self.assertEqual(legacy.read_bytes(), legacy_bytes)
            # Only archives created under the strict date policy may be reused.
            with patch.object(bulk.requests, "get") as http:
                openmastr.download_registry(options, source, self.infdb.log)
                http.assert_not_called()

    def test_logger_and_environment_restored_after_transport_error(self):
        upstream = logging.getLogger("open-MaStR")
        original_propagate = upstream.propagate
        original_handlers = upstream.handlers[:]
        fake_module = SimpleNamespace(Mastr=MagicMock(side_effect=RuntimeError("transport")))
        options = openmastr.read_options(self.infdb)
        environment = {"MASTR_PROJECT_HOME_DIR": "old-home", "NUMBER_OF_PROCESSES": "3"}
        with tempfile.TemporaryDirectory(prefix="infdb-161-") as directory:
            options["base_path"] = directory
            try:
                for propagate in (False, True):
                    upstream.propagate = propagate
                    with (
                        self.subTest(propagate=propagate),
                        patch.dict(os.environ, environment),
                        patch.dict(sys.modules, {"open_mastr": fake_module}),
                    ):
                        with self.assertRaisesRegex(RuntimeError, "transport"):
                            openmastr.download_registry(options, MagicMock(), self.infdb.log)
                        self.assertEqual(upstream.propagate, propagate)
                        self.assertEqual(upstream.handlers, original_handlers)
                        self.assertEqual(os.environ["MASTR_PROJECT_HOME_DIR"], "old-home")
                        self.assertEqual(os.environ["NUMBER_OF_PROCESSES"], "3")
            finally:
                upstream.propagate = original_propagate


if __name__ == "__main__":
    unittest.main()
