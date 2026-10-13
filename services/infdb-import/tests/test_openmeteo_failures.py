"""Execute the real Open-Meteo importer with controlled API and database failures."""

import ast
import io
import logging
import os
import sys
import unittest
from pathlib import Path
from typing import Any, Dict
from unittest.mock import MagicMock, patch

import numpy as np
import pandas as pd

SOURCE = Path(__file__).resolve().parents[1] / "src" / "openmeteo.py"


def importer_namespace():
    # Omit application imports: these tests need neither GIS dependencies nor network access.
    tree = ast.parse(SOURCE.read_text())
    tree.body = [node for node in tree.body if not isinstance(node, (ast.Import, ast.ImportFrom))]
    namespace = {
        "io": io,
        "os": os,
        "sys": sys,
        "Any": Any,
        "Dict": Dict,
        "pd": pd,
        "InfDB": object,
        "openmeteo_requests": MagicMock(),
        "create_session": MagicMock(),
        "location_batch_size": MagicMock(return_value=100),
        "utils": MagicMock(),
    }
    exec(compile(tree, str(SOURCE), "exec"), namespace)
    return namespace


class OpenMeteoFailureTests(unittest.TestCase):
    def setUp(self):
        self.namespace = importer_namespace()
        self.locations = pd.DataFrame({"id": ["09185149"], "latitude": [48.7], "longitude": [11.2]})
        self.infdb = MagicMock()
        self.infdb.get_worker_logger.return_value = logging.getLogger("openmeteo-test")
        self.infdb.get_toolname.return_value = "infdb-import"
        values = {"schema": "opendata", "prefix": "openmeteo", "start_time": "2025-01-01", "end_time": "2025-01-01"}
        self.infdb.get_config_value.side_effect = lambda keys: values[keys[-1]]
        hourly = MagicMock()
        hourly.Time.return_value = 0
        hourly.TimeEnd.return_value = 7200
        hourly.Interval.return_value = 3600
        hourly.Variables.return_value.ValuesAsNumpy.return_value = np.array([1.0, 2.0])
        response = MagicMock()
        response.Latitude.return_value = 48.7
        response.Longitude.return_value = 11.2
        response.Elevation.return_value = 300.0
        response.UtcOffsetSeconds.return_value = 0
        response.Hourly.return_value = hourly
        self.client = self.namespace["openmeteo_requests"].Client.return_value
        self.client.weather_api.return_value = [response]
        self.engine = MagicMock()
        self.raw = self.engine.raw_connection.return_value
        self.cursor = self.raw.cursor.return_value

    def fetch(self):
        self.namespace["fetch_timeseries"](self.locations, self.engine, self.infdb, ["temperature_2m"])

    def test_metadata_ddl_errors_abort_before_api_requests(self):
        db = self.infdb.connect.return_value.__enter__.return_value
        for failed_call in (0, 1):
            with self.subTest(failed_call=failed_call):
                db.execute_query.side_effect = [None] * failed_call + [RuntimeError("DDL denied")]
                with self.assertLogs("openmeteo-test", level="ERROR"):
                    with self.assertRaisesRegex(RuntimeError, "DDL denied"):
                        self.fetch()
                self.client.weather_api.assert_not_called()

    def test_missing_api_locations_are_not_reported_as_complete(self):
        self.client.weather_api.return_value = []
        with self.assertRaisesRegex(RuntimeError, "0 locations for 1"):
            self.fetch()
        self.engine.begin.assert_not_called()

    def test_metadata_insert_error_aborts_without_copy(self):
        with patch.object(pd, "read_sql", side_effect=RuntimeError("INSERT denied")):
            with self.assertLogs("openmeteo-test", level="ERROR"):
                with self.assertRaisesRegex(RuntimeError, "INSERT denied"):
                    self.fetch()
        self.engine.raw_connection.assert_not_called()

    def test_empty_metadata_id_aborts_without_null_timeseries(self):
        with patch.object(pd, "read_sql", return_value=pd.DataFrame({"id": []})):
            with self.assertLogs("openmeteo-test", level="ERROR"):
                with self.assertRaisesRegex(RuntimeError, "No metadata id"):
                    self.fetch()
        self.engine.raw_connection.assert_not_called()

    def test_copy_error_rolls_back_closes_and_propagates(self):
        self.cursor.copy_expert.side_effect = RuntimeError("COPY failed")
        with patch.object(pd, "read_sql", return_value=pd.DataFrame({"id": [17]})):
            with self.assertLogs("openmeteo-test", level="ERROR"):
                with self.assertRaisesRegex(RuntimeError, "COPY failed"):
                    self.fetch()
        self.raw.rollback.assert_called_once()
        self.raw.commit.assert_not_called()
        self.cursor.close.assert_called_once()
        self.raw.close.assert_called_once()

    def test_load_exits_with_failure_and_never_logs_success(self):
        self.namespace["utils"].if_active.return_value = True
        self.namespace["utils"].fetch_scope_ags_from_db.return_value = ["09185149"]
        self.infdb.get_config_path.return_value = str(SOURCE.parent)
        self.infdb.get_config_value.side_effect = None
        self.infdb.get_config_value.return_value = ["temperature_2m"]
        self.namespace["fetch_timeseries"] = MagicMock(side_effect=RuntimeError("COPY failed"))
        with patch.object(pd, "read_sql", return_value=self.locations):
            with self.assertLogs("openmeteo-test", level="INFO") as records:
                with self.assertRaises(SystemExit) as raised:
                    self.namespace["load"](self.infdb)
        self.assertEqual(raised.exception.code, 1)
        self.assertFalse(any("loaded successfully" in entry for entry in records.output))


if __name__ == "__main__":
    unittest.main()
