"""Downloader, validation, and optional PostgreSQL transaction tests."""

import hashlib
import importlib
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
import zipfile
from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest.mock import Mock, patch

TOOL = Path(__file__).resolve().parents[2] / "tools" / "synthetic-building-import"
sys.path.insert(0, str(TOOL))
settings_module = importlib.import_module("src.settings")
zenodo = importlib.import_module("src.zenodo")
importer = importlib.import_module("src.importer")
Settings = settings_module.Settings
COLUMNS = settings_module.COLUMNS


def settings(directory: Path) -> Any:
    """Return isolated settings without using credentials from the host."""
    return Settings(
        "123",
        "predictions.gpkg.zip",
        "https://zenodo.org",
        "building_probabilities",
        directory,
        False,
        "synthetic_import_test",
        ("09185149%",),
        {},
    )


def make_gpkg(path: Path, rows: list[tuple]) -> None:
    """Create a minimal attribute-layer fixture with the expected columns."""
    with sqlite3.connect(path) as source:
        source.execute(
            "CREATE TABLE building_probabilities ("
            + ", ".join(f'"{column}" ' + ("REAL" if column.startswith("p_") else "TEXT") for column in COLUMNS)
            + ")"
        )
        source.execute("CREATE INDEX ON_PLACEHOLDER ON building_probabilities(lod2_id)")
        source.executemany("INSERT INTO building_probabilities VALUES (" + ",".join("?" for _ in COLUMNS) + ")", rows)


class DownloadTests(unittest.TestCase):
    """Verify public metadata, cache integrity, and safe archive handling."""

    def test_missing_public_file_fails(self) -> None:
        response = Mock()
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock(return_value=False)
        response.json.return_value = {"files": []}
        with patch.object(zenodo, "get_response", return_value=response), self.assertRaises(ValueError):
            zenodo.file_metadata(Mock(), settings(Path(".")))

    def test_published_metadata(self) -> None:
        config = settings(Path("."))
        response = Mock()
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock(return_value=False)
        response.json.return_value = {
            "files": [
                {"key": config.filename, "checksum": "a" * 32, "size": 42, "links": {"self": "https://zenodo.org/file"}}
            ]
        }
        with patch.object(zenodo, "get_response", return_value=response):
            self.assertEqual(zenodo.file_metadata(Mock(), config)["size"], 42)

    def test_requests_are_anonymous_and_foreign_hosts_rejected(self) -> None:
        config = settings(Path("."))
        session = Mock()
        session.get.return_value.status_code = 200
        with patch.dict(os.environ, {"SYNTHETIC_ZENODO_TOKEN": "unused-legacy-token"}):
            zenodo.get_response(session, "https://zenodo.org/example", config)
        self.assertNotIn("Authorization", session.get.call_args.kwargs["headers"])
        self.assertIsInstance(session.get.call_args.kwargs["auth"], zenodo.AnonymousAuth)
        with self.assertRaises(ValueError):
            zenodo.get_response(session, "https://example.com/file", config)
        self.assertEqual(session.get.call_count, 1)

    def test_netrc_authentication_is_not_used(self) -> None:
        import requests

        with requests.Session() as session:
            session.auth = zenodo.AnonymousAuth()
            with patch("requests.sessions.get_netrc_auth", side_effect=AssertionError("netrc must not be read")):
                request = session.prepare_request(requests.Request("GET", "https://zenodo.org/api/records/123"))
            self.assertNotIn("Authorization", request.headers)
            self.assertTrue(session.trust_env)

    def test_failed_download_does_not_replace_good_cache(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            destination = Path(directory) / "file.zip"
            destination.write_bytes(b"old-good-cache")
            response = Mock()
            response.__enter__ = Mock(return_value=response)
            response.__exit__ = Mock(return_value=False)
            response.iter_content.return_value = [b"corrupt"]
            metadata = {
                "checksum": hashlib.md5(b"expected", usedforsecurity=False).hexdigest(),
                "size": 0,
                "url": "https://zenodo.org/file",
            }
            with patch.object(zenodo, "get_response", return_value=response), self.assertRaises(ValueError):
                zenodo.download(Mock(), replace(settings(Path(directory)), refresh=True), metadata, destination)
            self.assertEqual(destination.read_bytes(), b"old-good-cache")
            self.assertFalse(destination.with_name("file.zip.partial").exists())

    def test_verified_cache_skips_file_download(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            destination = Path(directory) / "file.zip"
            destination.write_bytes(b"good")
            metadata = {"checksum": hashlib.md5(b"good", usedforsecurity=False).hexdigest()}
            with patch.object(zenodo, "get_response") as get:
                zenodo.download(Mock(), settings(Path(directory)), metadata, destination)
            get.assert_not_called()

    def test_zip_cannot_write_outside_destination(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            archive, output = Path(directory) / "file.zip", Path(directory) / "file.gpkg"
            with zipfile.ZipFile(archive, "w") as zipped:
                zipped.writestr("../escape.gpkg", b"contents")
                zipped.writestr("../other.txt", b"ignored")
            zenodo.extract_geopackage(archive, output)
            self.assertEqual(output.read_bytes(), b"contents")
            self.assertFalse((Path(directory).parent / "escape.gpkg").exists())

    def test_successful_download_and_refresh(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            destination = Path(directory) / "file.zip"
            content = b"verified-file"
            metadata = {
                "checksum": "md5:" + hashlib.md5(content, usedforsecurity=False).hexdigest(),
                "size": len(content),
                "url": "https://zenodo.org/file",
            }
            response = Mock()
            response.__enter__ = Mock(return_value=response)
            response.__exit__ = Mock(return_value=False)
            response.iter_content.return_value = [content]
            with patch.object(zenodo, "get_response", return_value=response) as get:
                zenodo.download(Mock(), settings(Path(directory)), metadata, destination)
                self.assertEqual(destination.read_bytes(), content)
                zenodo.download(Mock(), settings(Path(directory)), metadata, destination)
                self.assertEqual(get.call_count, 1)
                zenodo.download(Mock(), replace(settings(Path(directory)), refresh=True), metadata, destination)
                self.assertEqual(get.call_count, 2)

    def test_macos_metadata_does_not_count_as_a_geopackage(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            archive, output = Path(directory) / "file.zip", Path(directory) / "file.gpkg"
            with zipfile.ZipFile(archive, "w") as zipped:
                zipped.writestr("folder/data.gpkg", b"real database")
                zipped.writestr("__MACOSX/folder/._data.gpkg", b"metadata")
                zipped.writestr("folder/._data.gpkg", b"metadata")
            zenodo.extract_geopackage(archive, output)
            self.assertEqual(output.read_bytes(), b"real database")

    def test_multiple_geopackages_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            archive = Path(directory) / "file.zip"
            with zipfile.ZipFile(archive, "w") as zipped:
                zipped.writestr("one.gpkg", b"one")
                zipped.writestr("two.gpkg", b"two")
            with self.assertRaises(ValueError):
                zenodo.extract_geopackage(archive, Path(directory) / "file.gpkg")


class ValidationTests(unittest.TestCase):
    """Reject invalid source rows and incorrect environment settings."""

    def test_probability_checks(self) -> None:
        row = dict(zip(COLUMNS, ("uid", "id", "id", "tile", *([0.125] * 8), *([0.25] * 4)), strict=True))
        importer.validate_probabilities(row)
        for value in [None, float("nan"), float("inf"), -0.01, 1.01, 0.0]:
            with self.subTest(value=value), self.assertRaises(ValueError):
                importer.validate_probabilities({**row, "p_age_pre1919": value})
        with self.assertRaises(ValueError):
            importer.validate_probabilities({**row, "lod2_id": ""})

    def test_scope_and_environment(self) -> None:
        environment = {
            "SYNTHETIC_ZENODO_RECORD_ID": "123",
            "SYNTHETIC_ZENODO_FILENAME": "data.gpkg.zip",
            "AGS": "09185149,09%",
            "SERVICES_POSTGRES_HOST": "localhost",
            "SERVICES_POSTGRES_EXPOSED_PORT": "54328",
            "SERVICES_POSTGRES_DB": "test",
            "SERVICES_POSTGRES_USER": "test",
            "SERVICES_POSTGRES_PASSWORD": "test",
        }
        with patch.dict(os.environ, environment, clear=True):
            self.assertEqual(Settings.from_env().patterns, ("09185149%", "09%"))
            os.environ["SYNTHETIC_ZENODO_MODE"] = "draft"
            self.assertEqual(Settings.from_env().mode, "published")
            os.environ["SYNTHETIC_ZENODO_TOKEN"] = "unused"
            os.environ["SYNTHETIC_ZENODO_FILENAME"] = "../escape.zip"
            with self.assertRaises(ValueError):
                Settings.from_env()


class CommandTests(unittest.TestCase):
    """Exercise the import wrapper using a fake Docker command in a temporary repo."""

    def run_wrapper(self, arguments: list[str], failure: str = "0") -> tuple:
        """Run the actual wrapper without touching Docker or the real repository."""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            shutil.copyfile(TOOL.parents[1] / "infdb.sh", root / "infdb.sh")
            (root / ".env.template").write_text("COMPOSE_PROFILES=db\nBASE_NAME=test\n")
            paths = [
                "services/infdb-db/compose.yml",
                "services/infdb-import/compose.yml",
                "tools/synthetic-building-import/compose.yml",
                "configs/config-infdb-import.yml.template",
            ]
            for path in paths:
                target = root / path
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text("{}\n")
            binary = root / "bin"
            binary.mkdir()
            docker = binary / "docker"
            docker.write_text(
                '#!/usr/bin/env bash\nprintf "%s\\n" "$*" >> "$DOCKER_CALL_LOG"\n'
                'if [[ "$*" == *"run --rm --build infdb-import"* ]]; then\n'
                '  exit "$SOURCE_IMPORT_STATUS"\nfi\n'
            )
            docker.chmod(0o755)
            log = root / "calls.log"
            result = subprocess.run(
                ["bash", "infdb.sh", "import", *arguments],
                cwd=root,
                capture_output=True,
                text=True,
                env={
                    **os.environ,
                    "PATH": str(binary) + os.pathsep + os.environ["PATH"],
                    "DOCKER_CALL_LOG": str(log),
                    "SOURCE_IMPORT_STATUS": failure,
                },
            )
            calls = log.read_text() if log.exists() else ""
            compose = (root / "compose.yml").read_text() if (root / "compose.yml").exists() else ""
            return result, calls, compose

    def test_source_then_predictions(self) -> None:
        result, calls, compose = self.run_wrapper(["--synthetic"])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertLess(calls.index("--build infdb-import"), calls.index("--build synthetic-building-import"))
        self.assertNotIn("synthetic-building-import", compose)

    def test_source_failure_prevents_predictions(self) -> None:
        result, calls, compose = self.run_wrapper(["--synthetic"], "42")
        self.assertEqual(result.returncode, 42)
        self.assertNotIn("--build synthetic-building-import", calls)
        self.assertNotIn("synthetic-building-import", compose)

    def test_synthetic_only_skips_source(self) -> None:
        result, calls, _ = self.run_wrapper(["--synthetic-only"])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("--build infdb-import", calls)
        self.assertIn("--build synthetic-building-import", calls)

    def test_normal_import_keeps_compose_arguments(self) -> None:
        result, calls, _ = self.run_wrapper(["--build"])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("--exit-code-from infdb-import --build infdb-import", calls)
        self.assertNotIn("synthetic-building-import", calls)

    def test_ambiguous_compose_arguments_rejected(self) -> None:
        result, calls, _ = self.run_wrapper(["--synthetic", "--detach"])
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(calls, "")


@unittest.skipUnless(os.getenv("SYNTHETIC_TEST_DB") == "1", "Requires a local PostgreSQL test database")
class TransactionTests(unittest.TestCase):
    """Test reruns, scope isolation, duplicates, and rollback against real PostgreSQL."""

    def test_scoped_import_and_rollback(self) -> None:
        import psycopg2
        from psycopg2 import sql

        config = Settings.from_env()
        config = replace(config, schema="synthetic_review_" + os.urandom(6).hex(), patterns=("09185149%",))
        database = psycopg2.connect(**config.database)
        try:
            with database.cursor() as cursor:
                cursor.execute(
                    "SELECT DISTINCT objectid FROM opendata.building_view "
                    "WHERE gemeindeschluessel='09185149' AND building_function_code='31001_1000' "
                    "AND geometry IS NOT NULL ORDER BY objectid LIMIT 2"
                )
                ids = [row[0] for row in cursor.fetchall()]
            self.assertEqual(len(ids), 2)
            provenance = {
                "base_url": config.base_url,
                "record_id": "123",
                "mode": "published",
                "filename": "fixture.gpkg",
                "checksum": "md5:" + "a" * 32,
                "gpkg_sha256": "b" * 64,
            }
            with tempfile.TemporaryDirectory() as directory:
                gpkg = Path(directory) / "fixture.gpkg"
                rows = [(f"tile::{item}", item, item, "tile", *([0.125] * 8), *([0.25] * 4)) for item in ids]
                make_gpkg(gpkg, rows)
                with database:
                    first = importer.import_dataset(database, gpkg, provenance, config)
                with database:
                    second = importer.import_dataset(database, gpkg, provenance, config)
                self.assertEqual(first["matched"], 2)
                self.assertEqual(first, second)
                # A row belonging to another AGS must survive a scoped rerun.
                with database, database.cursor() as cursor:
                    cursor.execute(
                        sql.SQL(
                            "INSERT INTO {}.building_probabilities "
                            "SELECT '99999999', dataset_version_id, building_uid, citygml_id, lod2_id, tile_id, "
                            "{}, imported_at FROM {}.building_probabilities LIMIT 1"
                        ).format(
                            sql.Identifier(config.schema),
                            sql.SQL(", ").join(
                                map(sql.Identifier, (*settings_module.AGE_COLUMNS, *settings_module.HEAT_COLUMNS))
                            ),
                            sql.Identifier(config.schema),
                        )
                    )
                with database:
                    importer.import_dataset(database, gpkg, provenance, config)
                with database.cursor() as cursor:
                    cursor.execute(
                        sql.SQL("SELECT count(*) FROM {}.building_probabilities").format(sql.Identifier(config.schema))
                    )
                    self.assertEqual(cursor.fetchone()[0], 3)
                database.commit()
                with sqlite3.connect(gpkg) as source:
                    source.execute("UPDATE building_probabilities SET p_age_pre1919=2")
                with self.assertRaises(ValueError), database:
                    importer.import_dataset(database, gpkg, provenance, config)
                with sqlite3.connect(gpkg) as source:
                    source.execute("UPDATE building_probabilities SET p_age_pre1919=0.125")
                    source.execute("INSERT INTO building_probabilities SELECT * FROM building_probabilities LIMIT 1")
                with self.assertRaises(ValueError), database:
                    importer.import_dataset(database, gpkg, provenance, config)
                with database.cursor() as cursor:
                    cursor.execute(
                        sql.SQL("SELECT count(*) FROM {}.building_probabilities").format(sql.Identifier(config.schema))
                    )
                    self.assertEqual(cursor.fetchone()[0], 3)
        finally:
            database.rollback()
            with database, database.cursor() as cursor:
                cursor.execute(sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(sql.Identifier(config.schema)))
            database.close()


if __name__ == "__main__":
    unittest.main()
