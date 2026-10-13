"""Check the COPY loader's statistics lifecycle without a database or GIS imports."""

import ast
import csv
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

UTILS_PATH = Path(__file__).resolve().parents[1] / "src" / "utils.py"


class BulkLoadStatisticsTest(unittest.TestCase):
    def setUp(self):
        self.cursor = Mock()
        self.connection = Mock()
        self.connection.cursor.return_value = self.cursor
        self.infdb = Mock()
        self.infdb.get_db_parameters_dict.return_value = {
            "db": "test",
            "user": "test",
            "password": "test",
            "host": "localhost",
            "exposed_port": 5432,
            "epsg": 25832,
        }
        # Compile the actual function, isolating unrelated optional GIS dependencies.
        source = ast.parse(UTILS_PATH.read_text(encoding="utf-8"))
        function = next(
            node for node in source.body if isinstance(node, ast.FunctionDef) and node.name == "fast_copy_points_csv"
        )
        from pyinfdb.redaction import add_db_log_filter, redact_db_errors

        namespace = {
            "add_db_log_filter": add_db_log_filter,
            "redact_db_errors": redact_db_errors,
            "InfDB": object,
            "csv": csv,
            "psycopg2": SimpleNamespace(connect=Mock(return_value=self.connection)),
        }
        exec(compile(ast.Module(body=[function], type_ignores=[]), str(UTILS_PATH), "exec"), namespace)
        self.load = namespace["fast_copy_points_csv"]

    def run_load(self, spatial_index=True):
        with tempfile.TemporaryDirectory(prefix="infdb-103-", dir=tempfile.gettempdir()) as directory:
            path = Path(directory) / "points.csv"
            path.write_text("x_mp_100m;y_mp_100m;einwohner\n4000000;3000000;5\n", encoding="utf-8")
            self.load(
                self.infdb,
                str(path),
                "opendata",
                "population",
                "x_mp_100m",
                "y_mp_100m",
                create_spatial_index=spatial_index,
                clip_to_scope=False,
            )

    def statements(self):
        return [" ".join(call.args[0].split()) for call in self.cursor.execute.call_args_list]

    def test_statistics_follow_the_final_load_and_indexes(self):
        for spatial_index in (True, False):
            with self.subTest(spatial_index=spatial_index):
                self.cursor.reset_mock()
                self.run_load(spatial_index)
                statements = self.statements()
                analyze = 'ANALYZE "opendata"."population";'
                self.assertEqual([sql for sql in statements if sql.startswith("ANALYZE ")], [analyze])
                load = next(
                    i for i, sql in enumerate(statements) if sql.startswith('CREATE TABLE "opendata"."population" AS')
                )
                indexes = [i for i, sql in enumerate(statements) if sql.startswith("CREATE INDEX ")]
                self.assertEqual(len(indexes), 2 if spatial_index else 1)
                self.assertLess(load, min(indexes))
                self.assertLess(max(indexes), statements.index(analyze))
                self.assertLess(statements.index(analyze), len(statements) - 1)
                self.assertTrue(statements[-1].startswith('DROP TABLE IF EXISTS "opendata"."population__staging"'))
                self.cursor.copy_expert.assert_called_once()

    def test_analyze_failure_is_reported_and_resources_are_closed(self):
        def execute(sql):
            if sql.startswith("ANALYZE "):
                raise RuntimeError("statistics failed")

        self.cursor.execute.side_effect = execute
        with self.assertRaisesRegex(RuntimeError, "statistics failed"):
            self.run_load()
        self.assertTrue(self.statements()[-1].startswith("DROP TABLE IF EXISTS "))
        self.cursor.close.assert_called_once()
        self.connection.close.assert_called_once()

    def test_failed_final_load_does_not_analyze_incomplete_data(self):
        def execute(sql):
            if sql.strip().startswith('CREATE TABLE "opendata"."population" AS'):
                raise RuntimeError("load failed")

        self.cursor.execute.side_effect = execute
        with self.assertRaisesRegex(RuntimeError, "load failed"):
            self.run_load()
        self.assertFalse(any(sql.startswith("ANALYZE ") for sql in self.statements()))
        self.cursor.close.assert_called_once()
        self.connection.close.assert_called_once()


if __name__ == "__main__":
    unittest.main()
