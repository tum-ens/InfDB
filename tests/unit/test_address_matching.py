"""Exercise the ways tool's address join in memory, without a DB server.

Only database transport and spatial primitives are replaced. The tool entry
point, normalization and matching SQL run from the repository. Preparation of
CityDB/PostGIS input tables is outside this test; fixtures represent its output.
"""

import contextlib
import importlib.util
import logging
import re
import sqlite3
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
TOOL = ROOT / "tools/infdb-basedata-ways"


class MemoryClient:
    def __init__(self, ways, addresses, buildings):
        self.conn = sqlite3.connect(":memory:")
        self.conn.create_function("ST_DWithin", 3, lambda a, b, radius: abs(a - b) <= radius)
        self.conn.create_function("ST_Distance", 2, lambda a, b: abs(a - b))
        self.conn.execute("ATTACH DATABASE ':memory:' AS basedata")
        self.conn.executescript("""
            CREATE TABLE basedata.buildings (
                id INTEGER PRIMARY KEY, gemeindeschluessel TEXT, address_street_id INTEGER
            );
            CREATE TEMP TABLE temp_way_names (way_id INTEGER, geom REAL, name TEXT, name_kurz TEXT);
            CREATE TEMP TABLE temp_building_addresses (building_id INTEGER, centroid REAL, street TEXT);
        """)
        self.conn.executemany("INSERT INTO temp_way_names VALUES (?, ?, ?, ?)", ways)
        self.conn.executemany("INSERT INTO temp_building_addresses VALUES (?, ?, ?)", addresses)
        self.conn.executemany("INSERT INTO basedata.buildings VALUES (?, ?, ?)", buildings)
        self.scripts = []

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def prepare_source_views(self, relations, scope, schema="opendata", **kwargs):
        return schema

    def execute_query(self, query, params=None):
        # psycopg2 binds two arrays for bulk insertion; SQLite binds rows instead.
        if "unnest(%s::text[], %s::text[])" in query:
            self.conn.executemany("INSERT INTO temp_street_keys VALUES (?, ?)", zip(*params, strict=True))
            return []
        query = query.replace("CREATE INDEX ON temp_street_keys", "CREATE INDEX street_key_index ON temp_street_keys")
        cursor = self.conn.execute(query, params or ())
        return cursor.fetchall() if cursor.description else []

    def execute_sql_files(self, sql_dir, file_list=None, format_params=None):
        files = file_list if file_list is not None else sorted(p.name for p in Path(sql_dir).glob("*.sql"))
        for name in files:
            self.scripts.append(name)
            if name not in ("01_a_building_address.sql", "01_a_match_building_address.sql"):
                continue
            sql = (Path(sql_dir) / name).read_text().format(**format_params)
            if name == "01_a_building_address.sql":
                # Use prepared fixture tables. Support the old embedded UPDATE
                # for the before-fix regression run, translating DISTINCT ON.
                if "UPDATE basedata.buildings AS b" not in sql:
                    continue
                sql = sql[sql.index("UPDATE basedata.buildings AS b") :]
                sql = sql.replace("SELECT DISTINCT ON (ba.building_id)", "SELECT")
                sql = sql.replace(
                    "wn.way_id\n    FROM",
                    """wn.way_id,
                    ROW_NUMBER() OVER (PARTITION BY ba.building_id
                        ORDER BY ST_Distance(wn.geom, ba.centroid), wn.way_id) AS choice
                    FROM""",
                )
                sql = re.sub(r"    ORDER BY ba.building_id[^\n]*\n", "", sql)
                sql = sql.replace("WHERE b.id = w.building_id", "WHERE w.choice = 1 AND b.id = w.building_id")
            self.conn.executescript(sql)


class AddressMatchingTest(unittest.TestCase):
    def run_tool(self, ways, addresses, buildings=None):
        if buildings is None:
            buildings = [(1, "09162000", None)]
        client = MemoryClient(ways, addresses, buildings)
        self.addCleanup(client.conn.close)
        infdb = types.SimpleNamespace(
            get_logger=lambda: logging.getLogger("address-test"),
            get_toolname=lambda: "infdb-basedata-ways",
            get_env_variable=lambda name: "09162000",
            get_config_value=lambda path: {"input_schema": "opendata", "output_schema": "basedata"}.get(path[-1]),
            connect=lambda: client,
            stop_logger=lambda: None,
        )
        package = types.ModuleType("pyinfdb")
        package.__path__ = [str(ROOT / "src/infdb_package/pyinfdb")]
        package.InfDB = lambda **kwargs: infdb
        tool_package = types.ModuleType("src")
        tool_package.__path__ = [str(TOOL / "src")]
        with (
            contextlib.chdir(TOOL),
            patch.dict(sys.modules, {"pyinfdb": package, "src": tool_package}),
            patch.object(sys, "path", [str(TOOL)] + sys.path),
        ):
            spec = importlib.util.spec_from_file_location("ways_main", TOOL / "main.py")
            main = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(main)
            # These fixtures represent already prepared inputs; retain the actual matching pipeline.
            with patch.object(main, "preflight_tool"):
                main.main()
        return client, client.conn.execute(
            "SELECT id, address_street_id FROM basedata.buildings ORDER BY id"
        ).fetchall()

    def test_normalized_match_in_productive_tool(self):
        _, result = self.run_tool([(10, 5, "Muellerstraße", None)], [(1, 0, "Müllerstr.")])
        self.assertEqual(result, [(1, 10)])

    def test_exact_match_precedes_closer_normalized_match(self):
        _, result = self.run_tool(
            [(10, 50, "Müllerstr.", None), (11, 1, "Muellerstraße", None)], [(1, 0, "Müllerstr.")]
        )
        self.assertEqual(result, [(1, 10)])

    def test_multiple_segments_of_one_street_choose_nearest(self):
        _, result = self.run_tool(
            [(10, 50, "Muellerstraße", "Muellerstr."), (11, 5, "Muellerstraße", "Muellerstr.")],
            [(1, 0, "Müllerstr.")],
        )
        self.assertEqual(result, [(1, 11)])

    def test_long_and_short_names_both_generate_candidates(self):
        _, result = self.run_tool([(10, 5, "Johann-Müller-Straße", "Müllerstr.")], [(1, 0, "Mueller Straße")])
        self.assertEqual(result, [(1, 10)])

    def test_collision_across_distinct_streets_is_rejected(self):
        _, result = self.run_tool([(10, 5, "Maßeweg", None), (11, 20, "Masseweg", None)], [(1, 0, "MASSEWEG")])
        self.assertEqual(result, [(1, None)])

    def test_collision_of_short_names_is_rejected(self):
        _, result = self.run_tool(
            [(10, 5, "Johann-Müller-Straße", "Müllerstr."), (11, 20, "Franz-Müller-Straße", "Muellerstr.")],
            [(1, 0, "MUELLERSTRASSE")],
        )
        self.assertEqual(result, [(1, None)])

    def test_conflicting_multiple_addresses_do_not_use_fallback(self):
        _, result = self.run_tool(
            [(10, 5, "Muellerstraße", None), (11, 20, "Hauptstraße", None)],
            [(1, 0, "Müllerstr."), (1, 0, "Hauptstr.")],
        )
        self.assertEqual(result, [(1, None)])

    def test_duplicate_address_variants_allow_fallback(self):
        _, result = self.run_tool([(10, 5, "Muellerstraße", None)], [(1, 0, "Müllerstr."), (1, 0, "MUELLERSTRASSE")])
        self.assertEqual(result, [(1, 10)])

    def test_multiple_exact_addresses_keep_nearest_match(self):
        _, result = self.run_tool(
            [(10, 50, "Müllerstr.", None), (11, 5, "Hauptstraße", None)],
            [(1, 0, "Müllerstr."), (1, 0, "Hauptstraße")],
        )
        self.assertEqual(result, [(1, 11)])

    def test_null_or_empty_keys_do_not_match(self):
        _, result = self.run_tool([(10, 5, None, "--")], [(1, 0, " - "), (1, 0, None)])
        self.assertEqual(result, [(1, None)])

    def test_radius_and_municipality_restrict_fallback(self):
        _, result = self.run_tool([(10, 1001, "Muellerstraße", None)], [(1, 0, "Müllerstr.")])
        self.assertEqual(result, [(1, None)])
        _, result = self.run_tool([(10, 5, "Muellerstraße", None)], [(1, 0, "Müllerstr.")], [(1, "other", None)])
        self.assertEqual(result, [(1, None)])

    def test_apostrophes_are_bound_as_values(self):
        _, result = self.run_tool([(10, 5, "O'Brienstraße", None)], [(1, 0, "O'Brienstr.")])
        self.assertEqual(result, [(1, 10)])

    def test_missing_address_blocks_fallback(self):
        _, result = self.run_tool([(10, 5, "Muellerstraße", None)], [(1, 0, "Müllerstr."), (1, 0, None)])
        self.assertEqual(result, [(1, None)])

    def test_empty_input_and_existing_assignment(self):
        _, result = self.run_tool([], [], [(1, "09162000", 99)])
        self.assertEqual(result, [(1, 99)])

    def test_exact_match_outside_radius_does_not_block_fallback(self):
        _, result = self.run_tool(
            [(10, 1001, "Müllerstr.", None), (11, 1000, "Muellerstraße", None)],
            [(1, 0, "Müllerstr.")],
        )
        # This key is ambiguous across these road names, so no normalized match.
        self.assertEqual(result, [(1, None)])
        _, result = self.run_tool(
            [(10, 1001, "Muellerstraße", "Müllerstr."), (11, 1000, "Muellerstraße", None)],
            [(1, 0, "Müllerstr.")],
        )
        self.assertEqual(result, [(1, 11)])

    def test_equal_distances_choose_lowest_way_id(self):
        _, result = self.run_tool(
            [(11, 5, "Muellerstraße", None), (10, -5, "Muellerstraße", None)], [(1, 0, "Müllerstr.")]
        )
        self.assertEqual(result, [(1, 10)])

    def test_sql_pipeline_order(self):
        client, _ = self.run_tool([(10, 5, "Muellerstraße", None)], [(1, 0, "Müllerstr.")])
        self.assertLess(
            client.scripts.index("01_a_building_address.sql"),
            client.scripts.index("01_a_match_building_address.sql"),
        )
        self.assertLess(
            client.scripts.index("01_a_match_building_address.sql"),
            client.scripts.index("01_b_assign_buildings_to_ways.sql"),
        )
        with self.assertRaises(sqlite3.OperationalError):
            client.conn.execute("SELECT * FROM temp_street_keys")


if __name__ == "__main__":
    unittest.main()
