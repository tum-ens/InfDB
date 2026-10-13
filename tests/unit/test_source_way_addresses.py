"""Execute the real address SELECT with SQLite equivalents of PostgreSQL functions."""

import json
import re
import sqlite3
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
A, B = "09185149", "09162000"


class SourceWayAddressesTest(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.executescript("""
            ATTACH DATABASE ':memory:' AS basedata;
            ATTACH DATABASE ':memory:' AS citydb;
            CREATE TABLE basedata.buildings (
                id INTEGER, feature_id INTEGER, street TEXT, gemeindeschluessel TEXT,
                geom TEXT, centroid TEXT
            );
            CREATE TABLE citydb.property (feature_id INTEGER, val_address_id INTEGER);
            CREATE TABLE citydb.address (id INTEGER, street TEXT);
            INSERT INTO citydb.property VALUES (42, 1);
            INSERT INTO citydb.address VALUES (1, 'Lokale Fremdstraße 7');
        """)
        self.db.create_function(
            "string_to_array", 2, lambda value, separator: json.dumps(value.split(separator) if value else [])
        )
        self.db.create_function(
            "regexp_replace",
            3,
            lambda value, pattern, replacement: re.sub(pattern, replacement, value) if value is not None else None,
        )

    def addresses(self, ags):
        sql = (ROOT / "tools/infdb-basedata-ways/sql/01_a_building_address.sql").read_text()
        query = sql.split("CREATE TEMP TABLE temp_building_addresses AS", 1)[1].split(";\n", 1)[0]
        query = query.format(output_schema="basedata", ags=ags)
        # SQLite's json_each is the table-valued equivalent of unnest for our JSON arrays.
        query = query.replace("CROSS JOIN LATERAL unnest(", "CROSS JOIN json_each(")
        query = query.replace("trim(individual_street)", "trim(individual_street.value)")
        return [(row[0], row[3]) for row in self.db.execute(query)]

    def insert_building(self, building_id, feature_id, street, ags=B):
        self.db.execute(
            "INSERT INTO basedata.buildings VALUES (?, ?, ?, ?, 'geom', 'centroid')",
            (building_id, feature_id, street, ags),
        )

    def test_foreign_feature_id_collision_uses_exported_street(self):
        self.insert_building(1, 42, "Richtige Straße")
        self.assertEqual(self.addresses(B), [(1, "Richtige Straße")])

    def test_foreign_building_without_local_feature_keeps_all_exported_streets(self):
        self.insert_building(2, 99, "Erste Straße, Zweite Straße 3; Dritte Straße 4")
        self.assertEqual(self.addresses(B), [(2, "Erste Straße"), (2, "Zweite Straße 3"), (2, "Dritte Straße 4")])

    def test_numeric_suffix_in_exported_street_selects_the_correct_way(self):
        self.insert_building(7, 42, "Straße 12")
        self.db.executescript("""
            CREATE TABLE ways (id INTEGER, name TEXT);
            INSERT INTO ways VALUES (10, 'Straße 12'), (11, 'Straße');
        """)
        matches = [
            (building, way[0])
            for building, street in self.addresses(B)
            for way in self.db.execute("SELECT id FROM ways WHERE name = ?", (street,))
        ]
        self.assertEqual(matches, [(7, 10)])

    def test_missing_exported_address_does_not_borrow_colliding_local_address(self):
        self.insert_building(3, 42, None)
        self.assertEqual(self.addresses(B), [])

    def test_comma_without_space_is_preserved_in_a_street_name(self):
        self.insert_building(6, 99, "Platz,West")
        self.assertEqual(self.addresses(B), [(6, "Platz,West")])

    def test_local_building_uses_same_parser_and_stays_in_requested_scope(self):
        self.insert_building(4, 42, "Lokale Fremdstraße", A)
        self.insert_building(5, 42, "Richtige Straße", B)
        self.assertEqual(self.addresses(A), [(4, "Lokale Fremdstraße")])


if __name__ == "__main__":
    unittest.main()
