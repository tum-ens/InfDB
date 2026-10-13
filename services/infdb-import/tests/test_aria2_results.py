"""Exercise per-resource RPC results without network, GIS modules or a DB.

The consolidated branch uses aria2 RPC instead of parsing a process-wide log.
Real HTTP/binary and simultaneous-process cases remain in test_aria2_cache.
"""

import ast
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from test_aria2_cache import helpers_from_source


def actual_functions(filename, names, namespace):
    path = Path(__file__).resolve().parents[1] / "src" / filename
    tree = ast.parse(path.read_text())
    tree.body = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name in names]
    exec(compile(tree, str(path), "exec"), namespace)
    return namespace


class Aria2ResultsTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="qa-aria2-results-")
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)
        self.helpers, self.driver = helpers_from_source()
        self.infdb = MagicMock()
        self.good = "https://example.invalid/good.gml"
        self.missing = "https://example.invalid/missing.gml"
        self.error = "https://example.invalid/error.gml"
        self.jobs = []
        self.aria = MagicMock()
        self.failures = {}
        self.aria.download.side_effect = self.results
        factory = patch.object(self.driver, "_Aria2", return_value=self.aria)
        factory.start()
        self.addCleanup(factory.stop)
        # Server metadata verification is covered by the real HTTP tests.
        verifier = patch.object(
            self.driver,
            "_verified_entry",
            side_effect=lambda directory, target: {
                "url": target[0],
                "verified": True,
                "size": (directory / target[1]).stat().st_size,
                "mtime_ns": (directory / target[1]).stat().st_mtime_ns,
            },
        )
        verifier.start()
        self.addCleanup(verifier.stop)

    def results(self, jobs):
        self.jobs.append(jobs)
        results = []
        for url, options in jobs:
            if url in self.failures:
                results.append({"status": "error", "errorCode": str(self.failures[url])})
            else:
                (Path(options["dir"]) / options["out"]).write_bytes(b"complete")
                results.append({"status": "complete"})
        return results

    def download(self, urls=None, **kwargs):
        return self.helpers["download_aria2c_many"](
            self.infdb,
            urls or [self.good, self.missing],
            self.directory,
            connections=1,
            max_connection_per_server=1,
            **kwargs,
        )

    def test_optional_missing_reports_exact_url_and_keeps_success(self):
        self.failures = {self.missing: 3}
        self.assertEqual(self.download(allow_missing=True), {self.missing})
        self.assertEqual((self.directory / "good.gml").read_bytes(), b"complete")
        self.assertEqual(set(self.driver._read_state(self.directory)), {"good.gml"})
        self.aria.close.assert_called_once()

    def test_missing_requires_explicit_opt_in(self):
        self.failures = {self.missing: 3}
        with self.assertRaises(self.driver.DownloadBatchError):
            self.download()

    def test_mixed_500_and_404_does_not_hide_fatal_failure(self):
        self.failures = {self.error: 22, self.missing: 3}
        with self.assertRaises(self.driver.DownloadBatchError):
            self.download([self.good, self.error, self.missing], allow_missing=True)
        self.assertEqual(set(self.driver._read_state(self.directory)), {"good.gml"})

    def test_unknown_failure_is_fatal_and_removes_stale_output(self):
        (self.directory / "good.gml").write_bytes(b"old")
        self.failures = {self.good: "unknown"}
        with self.assertRaises(self.driver.DownloadBatchError):
            self.download([self.good], allow_missing=True)
        self.assertFalse((self.directory / "good.gml").exists())
        self.assertEqual(self.driver._read_state(self.directory), {})

    def test_current_404_removes_previously_cached_and_encoded_tiles(self):
        url = "https://example.invalid/missing%20tile.gml"
        for name in ("missing tile.gml", "missing%20tile.gml"):
            (self.directory / name).write_bytes(b"old")
            (self.directory / (name + ".aria2")).write_bytes(b"partial")
        self.failures = {url: 3}
        self.assertEqual(self.download([url], allow_missing=True), {url})
        self.assertEqual(list(self.directory.glob("*.gml*")), [])

    def test_non_http_missing_resource_remains_fatal(self):
        url = "ftp://example.invalid/missing.gml"
        self.failures = {url: 3}
        with self.assertRaises(self.driver.DownloadBatchError):
            self.download([url], allow_missing=True)

    def test_unsafe_names_fail_before_rpc_or_file_access(self):
        for url in (
            "https://example.invalid/%2e%2e",
            "https://example.invalid/a%2fb.gml",
            "https://example.invalid/a%0ab.gml",
        ):
            with self.subTest(url=url), self.assertRaises(ValueError):
                self.download([url])
        self.aria.download.assert_not_called()

    def test_duplicate_names_fail_before_rpc(self):
        with self.assertRaises(ValueError):
            self.download([self.good, "https://other.invalid/good.gml"])
        self.aria.download.assert_not_called()

    def test_rpc_exception_closes_child_and_propagates(self):
        self.aria.download.side_effect = RuntimeError("RPC failure")
        with self.assertRaisesRegex(RuntimeError, "RPC failure"):
            self.download()
        self.aria.close.assert_called_once()
