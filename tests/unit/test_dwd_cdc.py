"""DWD CDC parsing and loader orchestration, with synthetic ZIPs and no DB/network."""

import csv
import importlib.util
import io
import logging
import tempfile
import unittest
import weakref
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch
from zipfile import ZipFile

MODULE_PATH = Path(__file__).resolve().parents[2] / "services/infdb-import/src/dwd_cdc.py"
SPEC = importlib.util.spec_from_file_location("dwd_cdc", MODULE_PATH)
if SPEC is None or SPEC.loader is None:
    raise ImportError("Repository test module could not be loaded")
dwd_cdc = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(dwd_cdc)

STATIONS = """Stations_id von_datum bis_datum Stationshoehe geoBreite geoLaenge Stationsname Bundesland
----------- --------- --------- ------------- --------- --------- ----------------------------------------- ----------
01048 19340101 20251231            227     51.1278   13.7543 Dresden-Klotzsche                         Sachsen
"""
TEMPERATURE = """STATIONS_ID;MESS_DATUM;QN_9;  TT_TU;RF_TU;eor
1048;2022123123;10;9.0;80;eor
1048;2023010100;10;-2.5;80;eor
1048;2023010101; 3; -999;80;eor
1048;2023010102;-999;0.0;80;eor
1048;2023010103;10;8.0;80;eor
"""
SOLAR = """STATIONS_ID;MESS_DATUM;QN_592;FG_LBERG;MESS_DATUM_WOZ;eor
1048;2023010100:32;10;360.0;2023010101:00;eor
1048;2023010101:32;3;-999;2023010102:00;eor
1048;2023010102:32;10;0;2023010103:00;eor
"""
START = datetime(2023, 1, 1, tzinfo=timezone.utc)
END = datetime(2023, 1, 1, 3, tzinfo=timezone.utc)
ARCHIVE = "stundenwerte_TU_01048_19340101_20251231_hist.zip"


def product_zip(path, product=TEMPERATURE, code="tu", name=None):
    with ZipFile(path, "w") as archive:
        archive.writestr("Metadaten_Geographie_01048.txt", "not a data product")
        archive.writestr(name or f"produkt_{code}_stunde_19340101_20251231_01048.txt", product)


class DwdCdcTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="test-dwd-cdc-")
        self.addCleanup(self.temporary.cleanup)
        self.directory = Path(self.temporary.name)
        self.archive_path = self.directory / ARCHIVE
        product_zip(self.archive_path)

    def read(self, variable="temperature_2m"):
        return dwd_cdc.read_observations(self.archive_path, variable, "01048", START, END)

    def test_temperature_utc_bounds_missing_values_and_quality(self):
        rows = self.read()
        self.assertEqual(
            rows,
            [
                (START, -2.5, 10),
                (datetime(2023, 1, 1, 1, tzinfo=timezone.utc), None, 3),
                (datetime(2023, 1, 1, 2, tzinfo=timezone.utc), 0.0, None),
            ],
        )

    def test_solar_preserves_utc_minutes_and_energy_unit(self):
        product_zip(self.archive_path, SOLAR, "st")
        rows = self.read("global_radiation")
        self.assertEqual(rows[0], (datetime(2023, 1, 1, 0, 32, tzinfo=timezone.utc), 360.0, 10))
        self.assertEqual(rows[1][1], None)
        self.assertEqual(rows[2][1], 0.0)
        self.assertEqual(dwd_cdc.DATASETS["global_radiation"][4], "J/cm²")

    def test_station_metadata_and_archive_discovery(self):
        station = dwd_cdc.read_stations(STATIONS)["01048"]
        self.assertEqual(
            station, {"name": "Dresden-Klotzsche", "height": 227.0, "latitude": 51.1278, "longitude": 13.7543}
        )
        listing = f'<a href="{ARCHIVE}">{ARCHIVE}</a> stundenwerte_TU_09999_20200101_20251231_hist.zip'
        self.assertEqual(dwd_cdc.archive_names(listing, "temperature_2m", "01048"), [ARCHIVE])
        self.assertEqual(
            dwd_cdc.archive_names("stundenwerte_ST_01048_row.zip", "global_radiation", "01048"),
            ["stundenwerte_ST_01048_row.zip"],
        )
        self.assertEqual(dwd_cdc.station_id(1048), "01048")
        with self.assertRaises(ValueError):
            dwd_cdc.station_id("../1048")

    def test_bad_products_fail_instead_of_silently_skipping_data(self):
        bad_products = [
            TEMPERATURE.replace("TT_TU", "WRONG_COLUMN"),
            TEMPERATURE.replace("1048;2023010100", "9999;2023010100"),
            TEMPERATURE.replace("-2.5", "nan"),
            TEMPERATURE + "1048;2023010100;10;12.5;80;eor\n",
        ]
        for product in bad_products:
            with self.subTest(product=product):
                product_zip(self.archive_path, product)
                with self.assertRaises(ValueError):
                    self.read()
        product_zip(self.archive_path, name="unrelated.txt")
        with self.assertRaises(ValueError):
            self.read()

    def fake_infdb(self, active=True):
        config = {
            "status": "active" if active else "not-active",
            "station_ids": ["01048"],
            "data": ["temperature_2m"],
            "schema": "opendata",
            "prefix": "dwd_cdc",
            "timing": {"start_time": "2023-01-01", "end_time": "2023-01-01T03:00:00+00:00"},
        }
        infdb = MagicMock()
        infdb.get_toolname.return_value = "infdb-import"
        infdb.get_worker_logger.return_value = logging.getLogger("test.dwd-cdc")
        infdb.get_config_path.return_value = str(self.directory)

        def get_value(keys):
            value = config
            for key in keys[3:]:
                value = value.get(key)
            return value

        infdb.get_config_value.side_effect = get_value
        cursor = infdb.get_db_engine.return_value.raw_connection.return_value.cursor.return_value.__enter__.return_value
        cursor.fetchone.return_value = (7,)
        return infdb, config, cursor

    def fake_download(self, url, path):
        if url.endswith(".zip"):
            product_zip(path)
        elif url.endswith(".txt"):
            path.write_bytes(STATIONS.encode("latin-1"))
        else:
            path.write_text(f'<a href="{ARCHIVE}">{ARCHIVE}</a>', encoding="utf-8")

    def test_inactive_or_missing_source_has_no_io(self):
        infdb, _, _ = self.fake_infdb(active=False)
        with patch.object(dwd_cdc, "download") as download:
            self.assertTrue(dwd_cdc.load(infdb))
            infdb.get_config_value.side_effect = None
            infdb.get_config_value.return_value = None
            self.assertTrue(dwd_cdc.load(infdb))
            download.assert_not_called()
        infdb.get_db_engine.assert_not_called()
        infdb.get_config_path.assert_not_called()

    def test_load_copies_nulls_utc_times_and_station_coordinates(self):
        infdb, _, cursor = self.fake_infdb()
        copied = []
        cursor.copy_expert.side_effect = lambda sql, buffer: copied.extend(csv.reader(buffer))
        with patch.object(dwd_cdc, "download", side_effect=self.fake_download):
            self.assertTrue(dwd_cdc.load(infdb))
        self.assertEqual(
            copied,
            [
                ["7", "2023-01-01T00:00:00+00:00", "-2.5", "10"],
                ["7", "2023-01-01T01:00:00+00:00", "", "3"],
                ["7", "2023-01-01T02:00:00+00:00", "0.0", ""],
            ],
        )
        inserts = [call.args for call in cursor.execute.call_args_list if "INSERT INTO" in call.args[0]]
        self.assertEqual(len(inserts), 1)
        self.assertEqual(inserts[0][1][-2:], (13.7543, 51.1278))
        self.assertIn(dwd_cdc.BASE_URL + "air_temperature/historical/" + ARCHIVE, inserts[0][1])
        connection = infdb.get_db_engine.return_value.raw_connection.return_value
        connection.commit.assert_called_once()
        connection.rollback.assert_not_called()
        connection.close.assert_called_once()
        self.assertEqual(list(self.directory.iterdir()), [self.archive_path])

    def test_failure_rolls_back_and_propagates(self):
        infdb, _, cursor = self.fake_infdb()
        cursor.copy_expert.side_effect = RuntimeError("COPY failed")
        with patch.object(dwd_cdc, "download", side_effect=self.fake_download), self.assertLogs("test.dwd-cdc"):
            with self.assertRaisesRegex(RuntimeError, "COPY failed"):
                dwd_cdc.load(infdb)
        connection = infdb.get_db_engine.return_value.raw_connection.return_value
        connection.commit.assert_not_called()
        connection.rollback.assert_called_once()
        connection.close.assert_called_once()

    def multiple_series(self):
        infdb, config, cursor = self.fake_infdb()
        config["station_ids"] = ["01048", "01049"]
        config["data"] = ["temperature_2m", "global_radiation"]
        cursor.fetchone.side_effect = [(7,), (8,), (9,), (10,)]

        def download(url, path):
            solar = "/solar/" in url
            if url.endswith(".zip"):
                station = path.name.split("_")[2]
                product = (SOLAR if solar else TEMPERATURE).replace("1048;", f"{int(station)};")
                product_zip(path, product, "st" if solar else "tu")
            elif url.endswith(".txt"):
                path.write_bytes(
                    (STATIONS + STATIONS.splitlines()[-1].replace("01048", "01049") + "\n").encode("latin-1")
                )
            else:
                names = (
                    [f"stundenwerte_ST_{station}_row.zip" for station in config["station_ids"]]
                    if solar
                    else [ARCHIVE.replace("01048", station) for station in config["station_ids"]]
                )
                path.write_text("\n".join(names), encoding="utf-8")

        return infdb, cursor, download

    def test_multiple_series_release_observations_and_use_file_backed_copy(self):
        infdb, cursor, download = self.multiple_series()
        references = []
        parsed = []
        copied = []
        read_observations = dwd_cdc.read_observations

        class Rows(list):
            pass

        def read(*args):
            self.assertTrue(all(reference() is None for reference in references))
            rows = Rows(read_observations(*args))
            references.append(weakref.ref(rows))
            parsed.append(args[1:3])
            return rows

        def copy(sql, stream):
            self.assertTrue(all(reference() is None for reference in references))
            self.assertNotIsInstance(stream, io.StringIO)
            self.assertGreaterEqual(stream.fileno(), 0)
            # Model COPY's bounded reads rather than consuming the whole stream at once.
            chunks = []
            while chunk := stream.read(17):
                chunks.append(chunk)
            copied.append(list(csv.reader(io.StringIO("".join(chunks)))))

        with (
            patch.object(dwd_cdc, "download", side_effect=download),
            patch.object(dwd_cdc, "read_observations", side_effect=read),
        ):
            cursor.copy_expert.side_effect = copy
            self.assertTrue(dwd_cdc.load(infdb))
        self.assertEqual(
            parsed,
            [
                (variable, station)
                for variable in ("temperature_2m", "global_radiation")
                for station in ("01048", "01049")
            ],
        )
        self.assertEqual([len(rows) for rows in copied], [3, 3, 3, 3])
        self.assertEqual([rows[0][0] for rows in copied], ["7", "8", "9", "10"])
        self.assertEqual([rows[0][1] for rows in copied], [START.isoformat()] * 2 + ["2023-01-01T00:32:00+00:00"] * 2)
        self.assertEqual([rows[0][2] for rows in copied], ["-2.5", "-2.5", "360.0", "360.0"])
        self.assertEqual(list(self.directory.iterdir()), [self.archive_path])

    def test_later_parse_failure_keeps_database_unopened_and_removes_spool(self):
        infdb, _, download = self.multiple_series()
        read_observations = dwd_cdc.read_observations

        def read(*args):
            if args[2] == "01049":
                raise ValueError("later product failed")
            return read_observations(*args)

        with (
            patch.object(dwd_cdc, "download", side_effect=download),
            patch.object(dwd_cdc, "read_observations", side_effect=read),
            self.assertLogs("test.dwd-cdc"),
            self.assertRaisesRegex(ValueError, "later product failed"),
        ):
            dwd_cdc.load(infdb)
        infdb.get_db_engine.assert_not_called()
        self.assertEqual(list(self.directory.iterdir()), [self.archive_path])

    def test_later_copy_failure_rolls_back_all_series_and_removes_spool(self):
        infdb, cursor, download = self.multiple_series()
        cursor.copy_expert.side_effect = [None, RuntimeError("later COPY failed")]
        with (
            patch.object(dwd_cdc, "download", side_effect=download),
            self.assertLogs("test.dwd-cdc"),
            self.assertRaisesRegex(RuntimeError, "later COPY failed"),
        ):
            dwd_cdc.load(infdb)
        self.assertEqual(cursor.copy_expert.call_count, 2)
        connection = infdb.get_db_engine.return_value.raw_connection.return_value
        connection.commit.assert_not_called()
        connection.rollback.assert_called_once()
        connection.close.assert_called_once()
        self.assertEqual(list(self.directory.iterdir()), [self.archive_path])

    def test_invalid_selection_and_empty_period_do_not_open_database(self):
        for change in (
            {"station_ids": []},
            {"data": ["unknown"]},
            {"timing": {"start_time": "2024-01-01", "end_time": "2023-01-01"}},
            {"timing": {"start_time": "2025-01-01", "end_time": "2026-01-01"}},
        ):
            infdb, config, _ = self.fake_infdb()
            config.update(change)
            with patch.object(dwd_cdc, "download", side_effect=self.fake_download), self.assertLogs("test.dwd-cdc"):
                with self.assertRaises(ValueError):
                    dwd_cdc.load(infdb)
            infdb.get_db_engine.assert_not_called()

    def test_sql_identifiers_are_validated_before_connecting(self):
        engine = MagicMock()
        with self.assertRaises(ValueError):
            dwd_cdc.write_timeseries(engine, "opendata; DROP SCHEMA other", "dwd_cdc", [])
        engine.raw_connection.assert_not_called()

    def test_download_limit(self):
        response = MagicMock()
        response.__enter__.return_value = io.BytesIO(b"12345")
        with patch.object(dwd_cdc, "urlopen", return_value=response), patch.object(dwd_cdc, "MAX_DOWNLOAD_BYTES", 4):
            with self.assertRaises(ValueError):
                dwd_cdc.download("https://example.invalid", self.directory / "bounded")


if __name__ == "__main__":
    unittest.main()
