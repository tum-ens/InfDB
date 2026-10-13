"""Exercise ZIP and raster cache consumers without GIS tools, network or DB."""

import json
import os
import shlex
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import MagicMock
from urllib.parse import unquote
from zipfile import BadZipFile, ZipFile

from test_aria2_cache import load_helpers
from test_aria2_results import actual_functions


class Lod2ZipRefreshTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="qa-lod2-zip-")
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)
        self.archive = self.directory / "tile.zip"
        self.url = "https://example.invalid/tile.zip"
        self.log = MagicMock()
        self.resolver = actual_functions(
            "lod2.py",
            ["_urls_to_local_citygml_paths"],
            dict(
                os=os,
                unquote=unquote,
                ZipFile=ZipFile,
                BadZipFile=BadZipFile,
                utils=types.SimpleNamespace(_aria2_targets=load_helpers()["_aria2_targets"]),
            ),
        )["_urls_to_local_citygml_paths"]

    def write_archive(self, member, contents):
        with ZipFile(self.archive, "w") as archive:
            archive.writestr(member, contents)

    def resolve(self):
        return self.resolver([self.url], str(self.directory), self.log)

    def test_renewed_zip_replaces_already_extracted_gml(self):
        self.write_archive("nested/tile.gml", b"old")
        paths = self.resolve()
        self.assertEqual(paths, [str(self.directory / "tile.gml")])
        self.assertEqual(Path(paths[0]).read_bytes(), b"old")
        self.write_archive("nested/tile.gml", b"new")
        self.assertEqual(self.resolve(), paths)
        self.assertEqual(Path(paths[0]).read_bytes(), b"new")

    def test_only_current_archive_members_are_selected(self):
        self.write_archive("old.gml", b"old")
        self.resolve()
        self.write_archive("new.gml", b"new")
        self.assertEqual(self.resolve(), [str(self.directory / "new.gml")])
        self.assertEqual((self.directory / "new.gml").read_bytes(), b"new")


class DgmCogRefreshTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="qa-dgm-cog-")
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)
        self.source = self.directory / "tile.tif"
        self.output = self.directory / "cog/tile.tif"
        self.marker = Path(str(self.output) + ".infdb-source.json")
        self.source.write_bytes(b"old")

        def convert(cmd, **kwargs):
            Path(cmd[-1]).write_bytes(Path(cmd[-2]).read_bytes())
            return types.SimpleNamespace(returncode=0, stdout="")

        self.gdal = MagicMock(side_effect=convert)
        self.worker = actual_functions(
            "opendata_bavaria.py",
            ["_dgm1_file_stamp", "_convert_dgm1_tile_to_cog_worker"],
            dict(
                Path=Path,
                json=json,
                os=os,
                tempfile=tempfile,
                subprocess=types.SimpleNamespace(run=self.gdal, PIPE=-1, STDOUT=-2),
            ),
        )["_convert_dgm1_tile_to_cog_worker"]

    def convert(self, target_res=None):
        return self.worker(str(self.source), str(self.output), target_res)

    def test_legacy_cog_with_newer_mtime_is_rebuilt_once(self):
        self.output.parent.mkdir()
        self.output.write_bytes(b"stale")
        os.utime(self.source, (1000000000, 1000000000))
        self.source.write_bytes(b"new")
        os.utime(self.source, (1000000000, 1000000000))
        self.assertEqual(self.convert(), (True, str(self.output), None))
        self.assertEqual(self.output.read_bytes(), b"new")
        self.gdal.assert_called_once()
        self.assertTrue(self.marker.is_file())
        self.assertEqual(self.convert(), (True, str(self.output), None))
        self.gdal.assert_called_once()

    def test_renewed_source_with_same_size_and_mtime_invalidates_cog(self):
        self.convert()
        old_stat = self.source.stat()
        self.source.write_bytes(b"new")
        os.utime(self.source, ns=(old_stat.st_atime_ns, old_stat.st_mtime_ns))
        self.assertEqual(self.convert(), (True, str(self.output), None))
        self.assertEqual(self.output.read_bytes(), b"new")
        self.assertEqual(self.gdal.call_count, 2)

    def test_changed_resolution_invalidates_cog(self):
        self.convert()
        self.assertEqual(self.convert(5.0), (True, str(self.output), None))
        cmd = self.gdal.call_args.args[0]
        self.assertEqual(cmd[0], "gdalwarp")
        self.assertEqual(cmd[cmd.index("-tr") + 1 : cmd.index("-tr") + 3], ["5.0", "5.0"])
        self.assertEqual(self.gdal.call_count, 2)

    def test_failed_refresh_does_not_return_or_trust_previous_cog(self):
        self.convert()
        self.source.write_bytes(b"new")

        def fail(cmd, **kwargs):
            Path(cmd[-1]).write_bytes(b"partial")
            self.assertEqual(self.output.read_bytes(), b"old")
            return types.SimpleNamespace(returncode=1, stdout="conversion failed")

        self.gdal.side_effect = fail
        ok, output, error = self.convert()
        self.assertFalse(ok)
        self.assertIsNone(output)
        self.assertIn("conversion failed", error)
        self.assertFalse(self.marker.exists())
        self.assertEqual(self.output.read_bytes(), b"old")
        self.assertEqual(list(self.output.parent.glob(".infdb-cog-*")), [])
        self.convert()
        self.assertEqual(self.gdal.call_count, 3)

    def test_untrusted_or_modified_output_is_rebuilt(self):
        self.convert()
        self.marker.write_text("not JSON")
        self.convert()
        self.output.write_bytes(b"corrupted")
        self.convert()
        self.assertEqual(self.output.read_bytes(), b"old")
        self.assertEqual(self.gdal.call_count, 3)

    def test_source_change_during_conversion_is_rejected(self):
        def changed(cmd, **kwargs):
            Path(cmd[-1]).write_bytes(b"old")
            self.source.write_bytes(b"new")
            return types.SimpleNamespace(returncode=0, stdout="")

        self.gdal.side_effect = changed
        ok, output, error = self.convert()
        self.assertFalse(ok)
        self.assertIsNone(output)
        self.assertIn("changed during", error)
        self.assertFalse(self.output.exists())
        self.assertFalse(self.marker.exists())
        self.assertEqual(list(self.output.parent.glob(".infdb-cog-*")), [])

    def test_actual_dgm_loader_registers_refreshed_cog_at_stable_path(self):
        self.source = self.directory / "gelaendemodell_1m/tile.tif"
        self.output = self.source.parent / "cogs/tile.tif"
        self.marker = Path(str(self.output) + ".infdb-source.json")
        infdb = MagicMock()
        values = {"schema": "opendata", "table_name": "dgm1", "srid": 25832}
        infdb.get_config_value.side_effect = lambda keys: values.get(keys[-1])
        versions = iter((b"old", b"new"))
        events = []

        def download(*args, **kwargs):
            self.source.write_bytes(next(versions))

        def convert_tiles(**kwargs):
            self.assertEqual(kwargs["tile_paths"], [self.source])
            ok, path, error = self.convert(kwargs["target_res"])
            if not ok:
                raise RuntimeError(error)
            return [Path(path)]

        def command(infdb, cmd, **kwargs):
            if isinstance(cmd, list) and cmd[0] == "gdalbuildvrt":
                Path(cmd[-1]).write_bytes(b"vrt")
            elif cmd[0] == "psql":
                self.assertIn("-v", cmd)
                self.assertIn("ON_ERROR_STOP=1", cmd)
            else:
                self.assertEqual(cmd[:4], ["/bin/bash", "-o", "pipefail", "-c"])
                self.assertTrue(cmd[-1].startswith("raster2pgsql "))
                self.assertIn(" -R ", cmd[-1])
                self.assertIn(str(self.output), cmd[-1])
                events.append(("register", self.output.read_bytes()))
            return 0

        infdb.connect.return_value.__enter__.return_value.execute_query.side_effect = lambda sql: events.append(
            ("drop", sql)
        )
        utils = types.SimpleNamespace(
            download_aria2c_many=download,
            do_cmd=command,
            get_number_processes=lambda *args: 1,
            _pg_connstring_for_psql=lambda *args: "postgresql://offline.invalid/test",
        )
        loader = actual_functions(
            "opendata_bavaria.py",
            ["_load_dgm1", "_write_file_list", "_chunk_list"],
            dict(
                InfDB=object,
                Path=Path,
                shlex=shlex,
                utils=utils,
                os=os,
                _build_urls_for_region=lambda *args: ["https://example.invalid/tile.tif"],
                _convert_dgm1_tiles_to_cogs_in_parallel=convert_tiles,
                _build_consolidated_overview=lambda **kwargs: None,
            ),
        )["_load_dgm1"]
        loader(infdb, self.directory, 25832)
        loader(infdb, self.directory, 25832)
        self.assertEqual(
            [event for event in events if event[0] == "register"], [("register", b"old"), ("register", b"new")]
        )
        self.assertEqual([event[0] for event in events], ["drop"] * 4 + ["register"] + ["drop"] * 4 + ["register"])
        self.assertEqual(self.gdal.call_count, 2)


if __name__ == "__main__":
    unittest.main()
