"""Real processes exercise shared-volume downloads and extraction."""

import importlib.util
import io
import multiprocessing
import queue
import sys
import tempfile
import unittest
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import patch
from zipfile import ZipFile

SOURCE = Path(__file__).resolve().parents[2] / "services/infdb-import/src"


def load_sources():
    package = ModuleType("shared_import_fixture")
    package.__path__ = [str(SOURCE)]
    dependencies = {
        "shared_import_fixture": package,
        "chardet": ModuleType("chardet"),
        "geopandas": SimpleNamespace(GeoDataFrame=object),
        "psycopg2": ModuleType("psycopg2"),
        "requests": ModuleType("requests"),
        "bs4": SimpleNamespace(BeautifulSoup=object),
        "pySmartDL": SimpleNamespace(SmartDL=object),
        "pyinfdb": SimpleNamespace(InfDB=object),
    }
    modules = []
    with patch.dict(sys.modules, dependencies):
        for name in ("utils", "plz"):
            spec = importlib.util.spec_from_file_location(package.__name__ + "." + name, SOURCE / (name + ".py"))
            if spec is None or spec.loader is None:
                raise RuntimeError("Missing fixture loader")
            module = importlib.util.module_from_spec(spec)
            sys.modules[spec.name] = module
            spec.loader.exec_module(module)
            modules.append(module)
    return modules


class SharedImportFilesTest(unittest.TestCase):
    def setUp(self):
        self.utils, self.plz = load_sources()
        self.ctx = multiprocessing.get_context("fork")
        self.started = self.ctx.Event()
        self.release = self.ctx.Event()
        self.results = self.ctx.Queue()
        self.infdb = SimpleNamespace(
            get_worker_logger=lambda: SimpleNamespace(
                info=lambda *args: None, error=lambda *args: None, warning=lambda *args: None
            )
        )
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)

    def overlap(self, operation, target, expected):
        def worker():
            try:
                operation()
                self.results.put(("ok", target.read_bytes()))
            except Exception as error:
                self.results.put(("error", type(error).__name__))

        a = self.ctx.Process(target=worker, name="writer-a")
        b = self.ctx.Process(target=worker, name="writer-b")
        a.start()
        try:
            self.assertTrue(self.started.wait(5), "first writer never started")
            b.start()
            with self.assertRaises(queue.Empty, msg="second process observed an unfinished shared file"):
                self.results.get(timeout=0.3)
        finally:
            self.release.set()
            a.join(10)
            if b.pid is not None:
                b.join(10)
            for process in (a, b):
                if process.pid is not None and process.is_alive():
                    process.terminate()
                    process.join()
        self.assertEqual(a.exitcode, 0)
        self.assertEqual(b.exitcode, 0)
        self.assertEqual(
            [self.results.get(timeout=2), self.results.get(timeout=2)], [("ok", expected), ("ok", expected)]
        )

    def test_smartdl_readers_wait_for_complete_download(self):
        target = Path(self.directory.name) / "dataset.zip"
        started, release = self.started, self.release

        class Downloader:
            def __init__(self, url, destination, **kwargs):
                self.destination = Path(destination)

            def get_dest(self):
                return str(self.destination)

            def start(self, blocking=False):
                self.destination.write_bytes(b"partial")
                if multiprocessing.current_process().name == "writer-a":
                    started.set()
                    if not release.wait(5):
                        raise RuntimeError("writer timed out")
                self.destination.write_bytes(b"complete dataset")

            def wait(self):
                return None

            def isSuccessful(self):
                return True

            def get_errors(self):
                return []

        with patch.object(self.utils, "SmartDL", Downloader):
            self.overlap(
                lambda: self.utils.download_files("https://fixture/dataset.zip", str(target), self.infdb),
                target,
                b"complete dataset",
            )

    def test_plz_writers_do_not_share_partial_download(self):
        target = Path(self.directory.name) / "postcodes.geojson"
        expected = b'{"type":"FeatureCollection","features":[]}'
        started, release = self.started, self.release

        def copy(source, destination):
            destination.write(source.read(10))
            destination.flush()
            if multiprocessing.current_process().name == "writer-a":
                started.set()
                if not release.wait(5):
                    raise RuntimeError("writer timed out")
            destination.write(source.read())

        with (
            patch.object(self.plz, "urlopen", lambda *args, **kwargs: io.BytesIO(expected)),
            patch.object(self.plz.shutil, "copyfileobj", copy),
        ):
            self.overlap(
                lambda: self.plz._download_file(
                    "https://fixture/postcodes", str(target), self.infdb.get_worker_logger()
                ),
                target,
                expected,
            )

    def test_zip_readers_wait_for_finished_extraction(self):
        archive = Path(self.directory.name) / "dataset.zip"
        destination = Path(self.directory.name) / "extracted"
        destination.mkdir()
        target = destination / "dataset.gpkg"
        expected = b"complete geopackage fixture"
        with ZipFile(archive, "w") as output:
            output.writestr(target.name, expected)
        started, release = self.started, self.release

        class SlowArchive(ZipFile):
            def extractall(self, path=None, members=None, pwd=None):
                target.write_bytes(b"partial")
                if multiprocessing.current_process().name == "writer-a":
                    started.set()
                    if not release.wait(5):
                        raise RuntimeError("writer timed out")
                return super().extractall(path, members, pwd)

        with patch.object(self.utils, "ZipFile", SlowArchive):
            self.overlap(lambda: self.utils.unzip(str(archive), str(destination), self.infdb), target, expected)

    def test_failed_download_never_publishes_partial_cache(self):
        target = Path(self.directory.name) / "failed.zip"

        class BrokenDownloader:
            def __init__(self, url, destination, **kwargs):
                self.destination = Path(destination)

            def get_dest(self):
                return str(self.destination)

            def start(self, blocking=False):
                self.destination.write_bytes(b"partial")
                raise RuntimeError("provider failed")

        with (
            patch.object(self.utils, "SmartDL", BrokenDownloader),
            self.assertRaisesRegex(RuntimeError, "download.*failed"),
        ):
            self.utils.download_files("https://fixture/failed.zip", str(target), self.infdb)
        self.assertFalse(target.exists())
