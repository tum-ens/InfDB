"""Run the actual download helpers with real aria2c against a local HTTP server."""

import ast
import email.utils
import http.server
import importlib.util
import json
import multiprocessing
import os
import shutil
import tempfile
import threading
import time
import typing
import unittest
from pathlib import Path
from unittest.mock import MagicMock
from urllib.parse import unquote, urlparse


def helpers_from_source():
    path = Path(__file__).resolve().parents[1] / "src/utils.py"
    spec = importlib.util.spec_from_file_location("aria2_cache", path.with_name("aria2_cache.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    tree = ast.parse(path.read_text())
    tree.body = [
        node
        for node in tree.body
        if isinstance(node, ast.FunctionDef)
        and node.name in ("download_aria2c", "download_aria2c_many", "_aria2_targets")
    ]
    namespace = dict(
        Path=Path,
        List=typing.List,
        InfDB=object,
        urlparse=urlparse,
        unquote=unquote,
        download_targets=module.download_targets,
    )
    exec(compile(tree, str(path), "exec"), namespace)
    return namespace, module


def simultaneous_download(url, directory, ready, start):
    helpers, _module = helpers_from_source()
    ready.put("ready")
    start.wait(timeout=15)
    helpers["download_aria2c_many"](MagicMock(), [url], directory, connections=1, max_connection_per_server=1)


@unittest.skipUnless(shutil.which("aria2c"), "requires aria2c")
class Aria2CacheTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Execute the actual helpers without importing unrelated GIS/DB modules.
        cls.helpers, cls.driver = helpers_from_source()

    def setUp(self):
        self.modified = 1788811200
        self.content = b"<tile>new provider contents</tile>\n"
        self.requests = []
        self.events = []
        self.resources = {}
        test = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_HEAD(self):
                self.serve(head=True)

            def do_GET(self):
                self.serve(head=False)

            def serve(self, head):
                resource = test.resources.get(self.path, {})
                content = resource.get("content", test.content)
                modified = resource.get("modified", test.modified)
                status = resource.get("status", 200)
                if not head:
                    test.requests.append(dict(self.headers))
                    time.sleep(resource.get("delay", 0))
                modified_since = self.headers.get("If-Modified-Since")
                if (
                    status == 200
                    and modified is not None
                    and modified_since
                    and (email.utils.parsedate_to_datetime(modified_since).timestamp() >= modified)
                ):
                    test.events.append(("HEAD" if head else "GET", self.path, dict(self.headers), 304))
                    self.send_response(304)
                    self.end_headers()
                    return
                test.events.append(("HEAD" if head else "GET", self.path, dict(self.headers), status))
                self.send_response(status)
                self.send_header("Content-Length", str(len(content)) if status == 200 else "0")
                if status == 200 and modified is not None:
                    self.send_header("Last-Modified", email.utils.formatdate(modified, usegmt=True))
                self.end_headers()
                if not head and status == 200:
                    self.wfile.write(content)

            def log_message(self, *args):
                pass

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.temp = tempfile.TemporaryDirectory(prefix=".qa-aria2-", dir=Path(__file__).resolve().parents[1])
        self.directory = Path(self.temp.name)
        self.url = f"http://127.0.0.1:{self.server.server_port}/tile.gml"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()
        self.temp.cleanup()

    def download(self, many=True, continue_download=True):
        name = "download_aria2c_many" if many else "download_aria2c"
        source = [self.url] if many else self.url
        self.helpers[name](
            MagicMock(),
            source,
            self.directory,
            connections=1,
            max_connection_per_server=1,
            continue_download=continue_download,
        )

    def check_changed(self, old, many):
        target = self.directory / "tile.gml"
        target.write_bytes(old)
        os.utime(target, (self.modified - 86400, self.modified - 86400))
        self.download(many)
        self.assertEqual(target.read_bytes(), self.content)
        self.assertEqual(int(target.stat().st_mtime), self.modified)
        self.assertEqual(list(self.directory.glob("tile.*.gml")), [])
        self.assertFalse(any("Range" in headers for headers in self.requests))
        # The second run should leave the same file untouched (HTTP 304).
        self.download(many)
        self.assertEqual(target.read_bytes(), self.content)
        self.assertIn("If-Modified-Since", self.requests[-1])

    def test_many_replaces_smaller_stale_file(self):
        self.check_changed(b"<old>", many=True)

    def test_many_replaces_larger_stale_file(self):
        self.check_changed(b"<old>" * 100, many=True)

    def test_single_replaces_stale_file(self):
        self.check_changed(b"<old>", many=False)

    def test_many_full_redownload_replaces_existing_name(self):
        (self.directory / "tile.gml").write_bytes(b"old")
        self.download(continue_download=False)
        self.assertEqual((self.directory / "tile.gml").read_bytes(), self.content)
        self.assertFalse(any("If-Modified-Since" in headers for headers in self.requests))

    def test_unknown_cache_with_newer_local_timestamp_is_refreshed(self):
        target = self.directory / "tile.gml"
        target.write_bytes(b"stale")
        os.utime(target, (self.modified + 86400, self.modified + 86400))
        self.download()
        self.assertEqual(target.read_bytes(), self.content)
        self.assertNotIn("If-Modified-Since", self.requests[0])

    def test_changed_provider_after_trusted_download_replaces_same_size_file(self):
        self.download()
        self.content = self.content.replace(b"new", b"NEW")
        self.modified += 86400
        self.download()
        self.assertEqual((self.directory / "tile.gml").read_bytes(), self.content)
        self.assertEqual(int((self.directory / "tile.gml").stat().st_mtime), self.modified)

    def test_interrupted_cache_is_restarted(self):
        (self.directory / "tile.gml").write_bytes(b"partial-old")
        control = self.directory / "tile.gml.aria2"
        control.write_bytes(b"untrusted control file")
        self.download()
        self.assertEqual((self.directory / "tile.gml").read_bytes(), self.content)
        self.assertFalse(control.exists())
        self.assertFalse(any("Range" in headers for headers in self.requests))

    def download_named(self, names, *, allow_missing=False):
        urls = [self.url.rsplit("/", 1)[0] + "/" + name for name in names]
        self.helpers["download_aria2c_many"](
            MagicMock(),
            urls,
            self.directory,
            connections=1,
            max_connection_per_server=1,
            allow_missing=allow_missing,
        )

    def state(self):
        return json.loads((self.directory / ".infdb-aria2-cache.json").read_text())["files"]

    def test_explicit_missing_tile_policy_keeps_successful_cache_and_removes_stale_file(self):
        self.resources["/missing.gml"] = {"status": 404}
        self.resources["/missing%20tile.gml"] = {"status": 404}
        (self.directory / "missing.gml").write_bytes(b"stale content from removed tile")
        for name in ("missing tile.gml", "missing%20tile.gml"):
            (self.directory / name).write_bytes(b"stale legacy URL naming")
        self.download_named(["tile.gml", "missing.gml", "missing%20tile.gml"], allow_missing=True)
        self.assertEqual((self.directory / "tile.gml").read_bytes(), self.content)
        self.assertFalse((self.directory / "missing.gml").exists())
        self.assertFalse((self.directory / "missing tile.gml").exists())
        self.assertFalse((self.directory / "missing%20tile.gml").exists())
        self.assertEqual(set(self.state()), {"tile.gml"})
        self.download()
        self.assertIn("If-Modified-Since", self.requests[-1])

    def test_required_missing_tile_is_fatal_by_default(self):
        self.resources["/missing.gml"] = {"status": 404}
        with self.assertRaises(self.driver.DownloadBatchError) as failure:
            self.download_named(["missing.gml"])
        self.assertEqual(failure.exception.failures, [("missing.gml", "3")])
        self.assertEqual(self.state(), {})

    def test_forbidden_and_server_errors_cannot_hide_behind_a_later_missing_tile(self):
        for status in (403, 500, 503):
            with self.subTest(status=status):
                self.resources["/forbidden.gml"] = {"status": status}
                self.resources["/missing.gml"] = {"status": 404, "delay": 0.2}
                (self.directory / "forbidden.gml").write_bytes(b"stale forbidden data")
                with self.assertRaises(self.driver.DownloadBatchError) as failure:
                    self.download_named(["tile.gml", "forbidden.gml", "missing.gml"], allow_missing=True)
                self.assertEqual([name for name, _code in failure.exception.failures], ["forbidden.gml"])
                self.assertNotEqual(failure.exception.failures[0][1], "3")
                self.assertFalse((self.directory / "forbidden.gml").exists())
                self.assertEqual(set(self.state()), {"tile.gml"})

    def test_new_unknown_target_does_not_force_redownload_of_trusted_target(self):
        self.download()
        self.events.clear()
        (self.directory / "new.gml").write_bytes(b"untrusted local version")
        self.download_named(["tile.gml", "new.gml"])
        gets = {path: (headers, code) for method, path, headers, code in self.events if method == "GET"}
        self.assertEqual(gets["/tile.gml"][1], 304)
        self.assertNotIn("If-Modified-Since", gets["/new.gml"][0])
        self.assertEqual(gets["/new.gml"][1], 200)
        self.assertEqual((self.directory / "new.gml").read_bytes(), self.content)

    def test_missing_last_modified_never_trusts_local_download_timestamp(self):
        self.resources["/tile.gml"] = {"modified": None}
        self.download()
        self.assertEqual(self.state(), {})
        self.resources["/tile.gml"] = {"modified": self.modified, "content": b"changed remote version"}
        self.download()
        self.assertNotIn("If-Modified-Since", self.requests[-1])
        self.assertEqual((self.directory / "tile.gml").read_bytes(), b"changed remote version")

    def test_simultaneous_imports_preserve_both_cache_records(self):
        context = multiprocessing.get_context("spawn")
        ready, start = context.Queue(), context.Event()
        self.resources["/one.gml"] = {"delay": 0.3}
        self.resources["/two.gml"] = {"delay": 0.3}
        processes = [
            context.Process(
                target=simultaneous_download,
                args=(
                    self.url.rsplit("/", 1)[0] + "/" + name,
                    self.directory,
                    ready,
                    start,
                ),
            )
            for name in ("one.gml", "two.gml")
        ]
        try:
            for process in processes:
                process.start()
            self.assertEqual(ready.get(timeout=15), "ready")
            self.assertEqual(ready.get(timeout=15), "ready")
            start.set()
            for process in processes:
                process.join(timeout=30)
                self.assertFalse(process.is_alive())
                self.assertEqual(process.exitcode, 0)
            self.assertEqual(set(self.state()), {"one.gml", "two.gml"})
            self.assertEqual((self.directory / "one.gml").read_bytes(), self.content)
            self.assertEqual((self.directory / "two.gml").read_bytes(), self.content)
        finally:
            for process in processes:
                if process.is_alive():
                    process.terminate()
                    process.join()
                process.close()
            ready.close()
            ready.join_thread()


if __name__ == "__main__":
    unittest.main()


def load_helpers():
    return helpers_from_source()[0]
