"""Offline SQL contract for upgrading already initialized building databases."""

import re
import unittest
from pathlib import Path

SQL_PATH = Path(__file__).resolve().parents[1] / "sql" / "buildings_sql" / "00_initalization.sql"


class InitializationUpgradeTest(unittest.TestCase):
    def test_surface_index_is_reachable_when_resources_already_exist(self):
        for schema in ("basedata", "custom_basedata"):
            with self.subTest(schema=schema):
                sql = SQL_PATH.read_text(encoding="utf-8").format(
                    output_schema=schema,
                    input_schema="opendata",
                    EPSG=25832,
                )
                # The existing-table/function path ends here. DDL before this
                # END IF is skipped on an already initialized installation.
                existing_path = sql.index("Resources already exist, skipping creation")
                guard_end = sql.index("END IF;", existing_path) + len("END IF;")
                unlock = sql.index("PERFORM pg_advisory_unlock(lock_key);", guard_end)
                upgrade_sql = sql[guard_end:unlock]
                index = re.compile(
                    r"CREATE INDEX IF NOT EXISTS building_surface_gemeindeschluessel_idx\s+"
                    rf"ON {re.escape(schema)}\.building_surface_area\s*\(gemeindeschluessel\);"
                )
                # The same idempotent DDL must serve fresh and existing databases,
                # while still serialized by the initialization advisory lock.
                self.assertEqual(len(index.findall(sql)), 1)
                self.assertRegex(upgrade_sql, index)


if __name__ == "__main__":
    unittest.main()
