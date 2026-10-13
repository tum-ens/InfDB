"""Logical schema namespaces for TEMP inputs and consumer SQL templates."""

import unittest
from pathlib import Path

from test_source_views import sources

ROOT = Path(__file__).resolve().parents[2]


class SourceNamespaceTest(unittest.TestCase):
    def test_dynamic_and_quoted_table_names_keep_their_logical_schema(self):
        handle = sources.SourceSchema("regional_basedata")
        sql = sources.format_source_sql(
            'SELECT * FROM {input_schema}.{table} JOIN {input_schema}."Some Table" t ON TRUE; '
            "SELECT to_regclass('{input_schema}.{table}');",
            {"input_schema": handle, "table": "buildings"},
        )
        self.assertIn('FROM "pg_temp"."regional_basedata.buildings"', sql)
        self.assertIn('JOIN "pg_temp"."regional_basedata.Some Table"', sql)
        self.assertIn('to_regclass(\'"pg_temp"."regional_basedata.buildings"\')', sql)

    def test_long_names_are_stable_distinct_and_fit_the_identifier_limit(self):
        relation = "s" * 63 + "." + "r" * 63
        first = sources.temp_view_name(relation)
        second = sources.temp_view_name(relation[:-1] + "x")
        self.assertLessEqual(len(first.encode()), 63)
        self.assertEqual(sources.temp_view_name(relation), first)
        self.assertNotEqual(first, second)
        self.assertEqual(sources.temp_view_name("opendata.objects"), "objects")

    def test_actual_street_assignment_sql_uses_distinct_same_named_inputs(self):
        sql = (ROOT / "tools/buildings-to-street/sql/01_buildings_to_street.sql").read_text()
        sql = sources.format_source_sql(
            sql,
            {
                "streets_schema": sources.SourceSchema("roads"),
                "streets_table": "objects",
                "buildings_schema": sources.SourceSchema("basedata"),
                "buildings_table": "objects",
                "streets_id_expr": "s.id",
                "buildings_id_expr": "b.id",
                "streets_geom": "geom",
                "buildings_geom": "geom",
                "ags": "09185149",
                "output_schema": "output",
                "output_table": "assignments",
            },
        )
        self.assertIn('"pg_temp"."roads.objects" s', sql)
        self.assertIn('"pg_temp"."basedata.objects" b', sql)
        self.assertNotIn("__infdb_source_", sql)
        self.assertIn("INSERT INTO output.assignments", sql)


if __name__ == "__main__":
    unittest.main()
