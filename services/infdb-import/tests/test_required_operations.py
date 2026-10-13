"""Regression tests for required operations previously logged and ignored."""

import json
import os
import shlex
import subprocess
import sys
import tempfile
import time
import types
import unittest
from functools import partial
from pathlib import Path
from typing import List, Sequence
from unittest.mock import Mock
from urllib.parse import unquote, urlparse
from zipfile import BadZipFile, ZipFile

from test_failure_reporting import IMPORT_DIR, FakeDB, FakeInfDB, source_functions


def command_helpers(infdb):
    return source_functions(
        "src/utils.py",
        {"do_cmd", "infdb_do_cmd"},
        {
            "InfDB": FakeInfDB,
            "List": List,
            "subprocess": subprocess,
            "shlex": shlex,
        },
    )


class RequiredOperationTests(unittest.TestCase):
    def test_external_command_failure_raises_with_code_and_streamed_output(self):
        infdb = FakeInfDB()
        namespace = command_helpers(infdb)
        with self.assertRaises(subprocess.CalledProcessError) as failure:
            namespace["do_cmd"](infdb, [sys.executable, "-c", "import sys; print('provider failure'); sys.exit(7)"])
        self.assertEqual(failure.exception.returncode, 7)
        self.assertIn("provider failure", infdb.handler.messages)

    def test_tolerated_command_returns_nonzero_without_error_log(self):
        infdb = FakeInfDB()
        namespace = command_helpers(infdb)
        result = namespace["do_cmd"](infdb, [sys.executable, "-c", "raise SystemExit(5)"], check=False)
        self.assertEqual(result, 5)
        self.assertIn("Optional command", "\n".join(infdb.handler.messages))
        self.assertNotIn("failed with return code", "\n".join(infdb.handler.messages))

    def test_shell_pipeline_fails_when_producer_fails(self):
        namespace = command_helpers(FakeInfDB())
        with self.assertRaises(subprocess.CalledProcessError) as failure:
            namespace["do_cmd"](FakeInfDB(), "exit 9 | cat", shell=True)
        self.assertEqual(failure.exception.returncode, 9)
        self.assertEqual(namespace["do_cmd"](FakeInfDB(), "exit 9 | cat", shell=True, check=False), 9)

    def test_environment_is_passed_without_logging_password(self):
        infdb = FakeInfDB()
        namespace = command_helpers(infdb)
        result = namespace["do_cmd"](
            infdb,
            [sys.executable, "-c", "import os; assert os.environ['PGPASSWORD'] == 'fixture-secret'"],
            env={**os.environ, "PGPASSWORD": "fixture-secret"},
        )
        self.assertEqual(result, 0)
        self.assertNotIn("fixture-secret", "\n".join(infdb.handler.messages))

    def test_failed_command_exception_does_not_reproduce_secret_arguments(self):
        infdb = FakeInfDB()
        namespace = command_helpers(infdb)
        with self.assertRaises(subprocess.CalledProcessError) as failure:
            namespace["do_cmd"](infdb, [sys.executable, "-c", "raise SystemExit(1)", "fixture-secret"])
        self.assertNotIn("fixture-secret", str(failure.exception))
        self.assertNotIn("fixture-secret", "\n".join(infdb.handler.messages))

    def test_corrupt_zip_raises_instead_of_returning_success(self):
        with tempfile.TemporaryDirectory(dir=IMPORT_DIR) as directory:
            archive = Path(directory) / "broken.zip"
            archive.write_text("an HTML error response", encoding="utf-8")
            namespace = source_functions(
                "src/utils.py",
                {"_ensure_list", "unzip"},
                {
                    "InfDB": FakeInfDB,
                    "List": List,
                    "os": os,
                    "ZipFile": ZipFile,
                    "BadZipFile": BadZipFile,
                },
            )
            with self.assertRaises(BadZipFile):
                namespace["unzip"](str(archive), str(Path(directory) / "extracted"), FakeInfDB())

    def test_webdav_missing_credentials_fails_before_any_download(self):
        infdb = FakeInfDB()
        os_fixture = types.SimpleNamespace(getenv=lambda _key: None, path=os.path, makedirs=os.makedirs)
        downloader = Mock()
        namespace = source_functions(
            "src/utils.py",
            {"_ensure_list", "download_files"},
            {
                "InfDB": FakeInfDB,
                "List": List,
                "Path": Path,
                "os": os_fixture,
                "_requests_download": downloader,
                "get_file_from_url": lambda _path: ("directory", "directory", ""),
            },
        )
        with tempfile.TemporaryDirectory(dir=IMPORT_DIR) as directory:
            with self.assertRaisesRegex(ValueError, "username and access_token"):
                namespace["download_files"]("https://fixture/required.zip", directory, infdb, protocol="webdav")
        downloader.assert_not_called()

    def test_basemap_missing_or_ambiguous_configured_links_fails(self):
        for links in ([], ["https://fixture/one.gpkg", "https://fixture/two.gpkg"]):
            with self.subTest(links=links), tempfile.TemporaryDirectory(dir=IMPORT_DIR) as directory:
                infdb = FakeInfDB()
                infdb.get_config_path = Mock(return_value=directory)
                infdb.get_config_value = lambda keys: ["roads"] if keys[-1] == "filter" else None
                utils = types.SimpleNamespace(if_active=lambda *_args: True, get_links=Mock(return_value=links))
                namespace = source_functions(
                    "src/basemap.py",
                    {"load"},
                    {
                        "InfDB": FakeInfDB,
                        "os": os,
                        "sys": sys,
                        "List": List,
                        "Sequence": Sequence,
                        "utils": utils,
                    },
                )
                with self.assertRaises(SystemExit) as failure:
                    namespace["load"](infdb)
                self.assertEqual(failure.exception.code, 1)
                self.assertNotIn("Basemap data loaded successfully", infdb.handler.messages)

    def test_need_passes_infdb_and_argument_lists_for_dump_and_restore(self):
        with tempfile.TemporaryDirectory(dir=IMPORT_DIR) as directory:
            infdb = FakeInfDB()
            infdb.get_config_path = Mock(return_value=str(Path(directory) / "with spaces"))
            infdb.get_config_value = lambda keys: {
                "host": "source host",
                "port": 5432,
                "database": "source db",
                "user": "source user",
                "password": "source-secret",
                "schema_input": "source schema",
            }[keys[-1]]
            infdb.get_db_parameters_dict = lambda: {
                "host": "target host",
                "exposed_port": 5433,
                "db": "target db",
                "user": "target user",
                "password": "target-secret",
            }
            run_command = Mock(return_value=0)
            namespace = source_functions(
                "src/need.py",
                {"load"},
                {
                    "InfDB": FakeInfDB,
                    "os": os,
                    "sys": sys,
                    "utils": types.SimpleNamespace(if_active=lambda *_args: True, do_cmd=run_command),
                },
            )
            with self.assertRaises(SystemExit) as result:
                namespace["load"](infdb)
            self.assertEqual(result.exception.code, 0)
            self.assertEqual(run_command.call_count, 2)
            dump, restore = run_command.call_args_list
            self.assertIs(dump.args[0], infdb)
            self.assertIs(restore.args[0], infdb)
            self.assertEqual(dump.args[1][0], "pg_dump")
            self.assertEqual(restore.args[1][0], "pg_restore")
            self.assertIn("source db", dump.args[1])
            self.assertIn("target db", restore.args[1])
            self.assertIn("--exit-on-error", restore.args[1])
            self.assertEqual(dump.kwargs["env"]["PGPASSWORD"], "source-secret")
            self.assertEqual(restore.kwargs["env"]["PGPASSWORD"], "target-secret")
            self.assertNotIn("source-secret", json.dumps(dump.args[1]))
            self.assertNotIn("target-secret", json.dumps(restore.args[1]))

    def test_need_failed_dump_does_not_restore_or_report_success(self):
        with tempfile.TemporaryDirectory(dir=IMPORT_DIR) as directory:
            infdb = FakeInfDB()
            infdb.get_config_path = Mock(return_value=directory)
            infdb.get_config_value = lambda _keys: "fixture"
            run_command = Mock(side_effect=subprocess.CalledProcessError(1, "pg_dump"))
            namespace = source_functions(
                "src/need.py",
                {"load"},
                {
                    "InfDB": FakeInfDB,
                    "os": os,
                    "sys": sys,
                    "utils": types.SimpleNamespace(if_active=lambda *_args: True, do_cmd=run_command),
                },
            )
            with self.assertRaises(SystemExit) as failure:
                namespace["load"](infdb)
            self.assertEqual(failure.exception.code, 1)
            run_command.assert_called_once()
            self.assertNotIn("Need data loaded successfully", infdb.handler.messages)

    def test_osm_failed_import_and_unresolved_scope_return_failure(self):
        for staging_after, clip in ((False, "POLYGON EMPTY"), (True, None)):
            with self.subTest(staging_after=staging_after):
                infdb = FakeInfDB()
                infdb.get_db_engine = lambda: types.SimpleNamespace(connect=FakeDB)
                namespace = source_functions(
                    "src/osm.py",
                    {"load"},
                    {
                        "InfDB": FakeInfDB,
                        "utils": types.SimpleNamespace(
                            if_active=lambda *_args: True,
                            get_clip_geometry=Mock(return_value=(clip, None, None)),
                        ),
                        "_staging_is_populated": Mock(side_effect=[False, staging_after]),
                        "_run_pgosm_import": Mock(),
                    },
                )
                self.assertIs(namespace["load"](infdb), False)
                self.assertIn("An error occurred while processing OSM", "\n".join(infdb.handler.messages))

    def test_osm_internal_readiness_timeout_is_a_failure(self):
        namespace = source_functions(
            "src/osm.py",
            {"_wait_for_internal_pg"},
            {
                "subprocess": types.SimpleNamespace(
                    run=Mock(return_value=types.SimpleNamespace(returncode=1)),
                    DEVNULL=None,
                ),
                "time": time,
            },
        )
        with self.assertRaises(TimeoutError):
            namespace["_wait_for_internal_pg"]("fixture", FakeInfDB().log, tries=2, delay=0)

    def test_lod2_corrupt_or_empty_archives_are_failures(self):
        with tempfile.TemporaryDirectory(dir=IMPORT_DIR) as directory:
            invalid = Path(directory) / "invalid.zip"
            invalid.write_text("HTML error", encoding="utf-8")
            empty = Path(directory) / "empty.zip"
            with ZipFile(empty, "w") as archive:
                archive.writestr("readme.txt", "No CityGML")
            namespace = source_functions(
                "src/lod2.py",
                {"_urls_to_local_citygml_paths"},
                {
                    "os": os,
                    "unquote": unquote,
                    "urlparse": urlparse,
                    "ZipFile": ZipFile,
                    "BadZipFile": BadZipFile,
                    "utils": types.SimpleNamespace(
                        **source_functions(
                            "src/utils.py",
                            {"_aria2_targets"},
                            {
                                "List": List,
                                "os": os,
                                "unquote": unquote,
                                "urlparse": urlparse,
                            },
                        )
                    ),
                },
            )
            for filename, error in (("invalid.zip", BadZipFile), ("empty.zip", RuntimeError)):
                with self.subTest(filename=filename), self.assertRaises(error):
                    namespace["_urls_to_local_citygml_paths"](
                        ["https://fixture/" + filename],
                        directory,
                        FakeInfDB().log,
                    )

    def smartdl_fixture(self, directory, failed=()):
        objects = []

        def factory(url, destination, **kwargs):
            name = Path(urlparse(url).path).name
            path = Path(destination)
            if path.is_dir():
                path = path / name
            obj = Mock()
            obj.get_dest.return_value = str(path)
            obj.start.side_effect = lambda **kwargs: path.write_bytes(b"complete provider fixture")
            obj.isSuccessful.return_value = name not in failed
            objects.append((name, obj))
            return obj

        namespace = source_functions(
            "src/utils.py",
            {"_ensure_list", "download_files"},
            {
                "InfDB": FakeInfDB,
                "List": List,
                "Path": Path,
                "os": os,
                "SmartDL": factory,
                "WGET_PROGRESS_BAR": False,
                "get_file_from_url": lambda _path: ("directory", "directory", ""),
            },
        )
        return namespace, objects

    def test_smartdl_failed_completion_is_checked_after_all_transfers_finish(self):
        with tempfile.TemporaryDirectory(dir=IMPORT_DIR) as directory:
            namespace, objects = self.smartdl_fixture(directory, failed={"failed.gpkg"})
            with self.assertRaisesRegex(RuntimeError, "1 download.*failed; first file: failed.gpkg"):
                namespace["download_files"](
                    ["https://fixture/failed.gpkg", "https://fixture/ok.gpkg"],
                    directory,
                    FakeInfDB(),
                )
            started = [obj for _, obj in objects if obj.start.called]
            self.assertEqual(len(started), 2)
            for obj in started:
                obj.wait.assert_called_once_with()
                obj.isSuccessful.assert_called_once_with()
            self.assertFalse((Path(directory) / "failed.gpkg").exists())
            self.assertEqual((Path(directory) / "ok.gpkg").read_bytes(), b"complete provider fixture")

    def test_smartdl_existing_files_preserve_order_and_are_not_checked_as_started(self):
        with tempfile.TemporaryDirectory(dir=IMPORT_DIR) as directory:
            paths = [str(Path(directory) / name) for name in ("existing.gpkg", "new.gpkg")]
            Path(paths[0]).write_bytes(b"cached provider fixture")
            namespace, objects = self.smartdl_fixture(directory)
            result = namespace["download_files"](
                ["https://fixture/existing.gpkg", "https://fixture/new.gpkg"],
                directory,
                FakeInfDB(),
            )
            self.assertEqual(result, paths)
            for name, obj in objects:
                if name == "existing.gpkg":
                    obj.start.assert_not_called()
                    obj.isSuccessful.assert_not_called()
            self.assertEqual(Path(paths[0]).read_bytes(), b"cached provider fixture")
            self.assertEqual(Path(paths[1]).read_bytes(), b"complete provider fixture")

    def test_osm_stale_container_cleanup_is_explicitly_tolerated(self):
        infdb = FakeInfDB()
        infdb.get_db_parameters_dict = lambda: {
            "host": "fixture",
            "exposed_port": 5432,
            "db": "fixture",
            "user": "fixture",
            "password": "fixture",
        }

        def command(_db, args, **kwargs):
            if args[:3] == ["docker", "rm", "-f"]:
                if kwargs.get("check", True):
                    raise subprocess.CalledProcessError(1, "docker")
                return 1
            return 0

        run_command = Mock(side_effect=command)
        namespace = source_functions(
            "src/osm.py",
            {"_run_pgosm_import"},
            {
                "InfDB": FakeInfDB,
                "utils": types.SimpleNamespace(do_cmd=run_command),
                "_PGOSM_CONTAINER": "fixture",
                "_PGOSM_VOLUME": "fixture",
                "_PGOSM_IMAGE": "fixture",
                "_wait_for_internal_pg": Mock(),
                "_docker_server_arch": lambda: "amd64",
                "_PGOSM_PLATFORM": "linux/amd64",
            },
        )
        namespace["_run_pgosm_import"](
            infdb,
            {
                "staging_schema": "fixture",
                "ram": 1,
                "region": "fixture",
                "subregion": "fixture",
                "layerset": "fixture",
                "srid": 25832,
            },
        )
        self.assertEqual(run_command.call_count, 4)
        self.assertFalse(run_command.call_args_list[0].kwargs["check"])
        self.assertFalse(run_command.call_args_list[-1].kwargs["check"])

    def test_optional_bavaria_overview_failure_remains_nonfatal(self):
        with tempfile.TemporaryDirectory(dir=IMPORT_DIR) as directory:
            run_command = Mock(return_value=1)
            namespace = source_functions(
                "src/opendata_bavaria.py",
                {"_build_consolidated_overview"},
                {
                    "InfDB": FakeInfDB,
                    "Path": Path,
                    "utils": types.SimpleNamespace(do_cmd=run_command),
                },
            )
            result = namespace["_build_consolidated_overview"](
                FakeInfDB(),
                Path(directory) / "fixture.vrt",
                Path(directory) / "fixture.tif",
            )
            self.assertIsNone(result)
            self.assertFalse(run_command.call_args.kwargs["check"])

    def test_requested_clip_write_failure_cannot_import_unclipped_data(self):
        infdb = FakeInfDB()
        infdb.get_db_parameters_dict = lambda: {"epsg": 25832}
        importer = Mock()
        clip_frame = Mock()
        clip_frame.to_file.side_effect = OSError("cannot write clip geopackage")
        with tempfile.TemporaryDirectory(dir=IMPORT_DIR) as directory:
            namespace = source_functions(
                "src/utils.py",
                {"import_layers"},
                {
                    "InfDB": FakeInfDB,
                    "os": os,
                    "_pg_connstring_for_gdal": lambda _db: "PG:fixture",
                    "get_clip_geometry": lambda **_kwargs: ("POLYGON ((0 0,1 0,1 1,0 0))", "fixture", None),
                    "gpd": types.SimpleNamespace(GeoDataFrame=Mock(return_value=clip_frame)),
                    "tempfile": types.SimpleNamespace(
                        NamedTemporaryFile=partial(tempfile.NamedTemporaryFile, dir=directory),
                    ),
                    "_ogr2ogr": importer,
                },
            )
            with self.assertRaisesRegex(OSError, "cannot write clip geopackage"):
                namespace["import_layers"]("fixture.gpkg", ["buildings"], "opendata", infdb)
            importer.assert_not_called()
            self.assertEqual(list(Path(directory).iterdir()), [])
            self.assertIn("aborting layer import", "\n".join(infdb.handler.messages))


if __name__ == "__main__":
    unittest.main()
