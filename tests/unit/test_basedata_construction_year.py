"""Configuration and PostgreSQL tests for the actual basedata construction-period SQL."""

import importlib.util
import os
import re
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

import psycopg2
from psycopg2 import sql

ROOT = Path(__file__).resolve().parents[2]
TOOL = ROOT / "tools" / "infdb-basedata-buildings"
spec = importlib.util.spec_from_file_location("basedata_construction_year", TOOL / "src/construction_year.py")
assert spec is not None and spec.loader is not None
construction = importlib.util.module_from_spec(spec)
spec.loader.exec_module(construction)
CENSUS = (
    "vor1919",
    "a1919bis1948",
    "a1949bis1978",
    "a1979bis1990",
    "a1991bis2000",
    "a2001bis2010",
    "a2011bis2019",
    "a2020undspaeter",
)


class ConfigurationTests(unittest.TestCase):
    """Default census behavior and explicit synthetic selection."""

    def test_default_and_overrides(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(construction.resolve_settings(None, None), ("census", "synthetic_building_energy"))
            self.assertEqual(construction.resolve_settings("synthetic", "predictions"), ("synthetic", "predictions"))
            os.environ["BUILDINGS_CONSTRUCTION_YEAR_SOURCE"] = "census"
            os.environ["SYNTHETIC_DB_SCHEMA"] = "another_schema"
            self.assertEqual(construction.resolve_settings("synthetic", "predictions"), ("census", "another_schema"))

    def test_invalid_configuration(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(ValueError):
                construction.resolve_settings("unknown", None)
            with self.assertRaises(ValueError):
                construction.resolve_settings("synthetic", "bad;schema")


@unittest.skipUnless(os.getenv("SYNTHETIC_TEST_DB") == "1", "Requires local PostgreSQL with PostGIS")
class ConstructionPeriodSQLTests(unittest.TestCase):
    """Run repository stage 09 and its real sampler in an isolated fixture schema."""

    def setUp(self) -> None:
        """Create minimal spatial/census inputs and one synthetic prediction."""
        self.database = psycopg2.connect(
            host=os.environ["SERVICES_POSTGRES_HOST"],
            port=os.environ["SERVICES_POSTGRES_EXPOSED_PORT"],
            dbname=os.environ["SERVICES_POSTGRES_DB"],
            user=os.environ["SERVICES_POSTGRES_USER"],
            password=os.environ["SERVICES_POSTGRES_PASSWORD"],
        )
        self.schema = "construction_review_" + uuid.uuid4().hex[:12]
        self.identifier = sql.Identifier(self.schema)
        with self.database.cursor() as cursor:
            cursor.execute(sql.SQL("CREATE SCHEMA {}").format(self.identifier))
            original = (TOOL / "sql/buildings_sql/00_initalization.sql").read_text()
            function_match = re.search(
                r"CREATE OR REPLACE FUNCTION \{output_schema\}\.assign_weighted_year\(.*?"
                r"\$func\$ LANGUAGE plpgsql;",
                original,
                re.S,
            )
            assert function_match is not None
            function = function_match.group()
            cursor.execute(function.format(output_schema=self.schema))
            columns = sql.SQL(", ").join(sql.SQL("{} double precision").format(sql.Identifier(col)) for col in CENSUS)
            cursor.execute(
                sql.SQL(
                    "CREATE TABLE {}.zensus_2022_gebaeude_baujahr_mikrozensus "
                    "(resolution_meters integer, geom geometry, {})"
                ).format(self.identifier, columns)
            )
            cursor.execute(
                sql.SQL(
                    "INSERT INTO {}.zensus_2022_gebaeude_baujahr_mikrozensus "
                    "VALUES (100, ST_MakeEnvelope(0,0,10,10,25832),0,0,0,0,0,0,0,1)"
                ).format(self.identifier)
            )
            cursor.execute(sql.SQL("CREATE TABLE {}.bkg_vg5000_gem (ags text, geom geometry)").format(self.identifier))
            cursor.execute(
                sql.SQL("INSERT INTO {}.bkg_vg5000_gem VALUES ('09185149',ST_MakeEnvelope(0,0,50,50,25832))").format(
                    self.identifier
                )
            )
            fields = sql.SQL(", ").join(
                sql.SQL("{} double precision").format(sql.Identifier(col)) for col in construction.AGE_COLUMNS
            )
            cursor.execute(
                sql.SQL(
                    "CREATE TABLE {}.building_probabilities (ags text,lod2_id text,dataset_version_id bigint,{})"
                ).format(self.identifier, fields)
            )
            cursor.execute(
                sql.SQL(
                    "INSERT INTO {}.building_probabilities VALUES ('09185149','synthetic',7,1,0,0,0,0,0,0,0)"
                ).format(self.identifier)
            )
            cursor.execute(
                "CREATE TEMP TABLE temp_buildings "
                "(id int,objectid text,construction_year text,geom geometry,centroid geometry)"
            )
            cursor.execute(
                "INSERT INTO temp_buildings VALUES "
                "(1,'synthetic',NULL,ST_SetSRID(ST_Point(1,1),25832),ST_SetSRID(ST_Point(1,1),25832)),"
                "(2,'grid',NULL,ST_SetSRID(ST_Point(2,2),25832),ST_SetSRID(ST_Point(2,2),25832)),"
                "(3,'nearest',NULL,ST_SetSRID(ST_Point(20,20),25832),ST_SetSRID(ST_Point(20,20),25832))"
            )
            cursor.execute(
                sql.SQL("CREATE TEMP TABLE temp_buildings_grid_100m (id text,geom geometry,{})").format(columns)
            )
            cursor.execute(
                "INSERT INTO temp_buildings_grid_100m VALUES ('grid',ST_MakeEnvelope(0,0,10,10,25832),0,0,1,0,0,0,0,0)"
            )
        self.database.commit()

    def tearDown(self) -> None:
        """Remove only this test's schema and close its session-local tables."""
        self.database.rollback()
        with self.database, self.database.cursor() as cursor:
            cursor.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(self.identifier))
        self.database.close()

    def assign(self, source: str = "synthetic", seed: float = 0.98) -> tuple:
        """Prepare predictions, execute stage 09, and return labels and counts."""
        prepared = construction.prepare_predictions(self.database, source, self.schema, "09185149")
        query = (
            (TOOL / "sql/buildings_sql/09_fill_construction_year.sql")
            .read_text()
            .format(output_schema=self.schema, input_schema=self.schema, ags="09185149", random_seed=seed)
        )
        with self.database.cursor() as cursor:
            cursor.execute(query)
            cursor.execute("SELECT objectid,construction_year FROM temp_buildings ORDER BY objectid")
            labels = dict(cursor.fetchall())
            cursor.execute("SELECT * FROM temp_construction_year_assignment_summary")
            summary = cursor.fetchone()
        return prepared, labels, summary

    def test_synthetic_wins_and_unmatched_use_grid_and_nearest(self) -> None:
        # Match the real pyinfdb client: it commits between SQL files.
        self.database.autocommit = True
        prepared, labels, counts = self.assign()
        self.assertEqual(prepared, (1, [7]))
        self.assertEqual(labels, {"synthetic": "-1919", "grid": "1949-1978", "nearest": "1949-1978"})
        self.assertEqual(counts, (1, 2, 0))

    def test_census_mode_does_not_require_prediction_table(self) -> None:
        with self.database.cursor() as cursor:
            cursor.execute(sql.SQL("DROP TABLE {}.building_probabilities").format(self.identifier))
        prepared, labels, counts = self.assign("census")
        self.assertEqual(prepared, (0, []))
        self.assertEqual(set(labels.values()), {"1949-1978"})
        self.assertEqual(counts, (0, 3, 0))

    def test_state_fallback_does_not_overwrite_synthetic(self) -> None:
        with self.database.cursor() as cursor:
            cursor.execute("TRUNCATE temp_buildings_grid_100m")
        _, labels, counts = self.assign()
        self.assertEqual(labels, {"synthetic": "-1919", "grid": "2020-", "nearest": "2020-"})
        self.assertEqual(counts, (1, 2, 0))

    def test_repeatability_and_valid_downstream_periods(self) -> None:
        with self.database.cursor() as cursor:
            fields = sql.SQL(", ").join(
                sql.SQL("{}=0.125").format(sql.Identifier(col)) for col in construction.AGE_COLUMNS
            )
            cursor.execute(sql.SQL("UPDATE {}.building_probabilities SET {}").format(self.identifier, fields))
        first = self.assign()
        with self.database.cursor() as cursor:
            cursor.execute("UPDATE temp_buildings SET construction_year=NULL")
        self.assertEqual(self.assign(), first)
        allowed = {"-1919", "1919-1948", "1949-1978", "1979-1990", "1991-2000", "2001-2010", "2011-2019", "2020-"}
        self.assertTrue(set(first[1].values()).issubset(allowed))

    def test_invalid_or_ambiguous_predictions_fail_before_assignment(self) -> None:
        for mutation, error in [
            ("UPDATE {}.building_probabilities SET p_age_pre1919=2", psycopg2.errors.CheckViolation),
            (
                "INSERT INTO {}.building_probabilities SELECT * FROM {}.building_probabilities",
                psycopg2.errors.UniqueViolation,
            ),
        ]:
            with self.subTest(mutation=mutation):
                self.database.commit()
                with self.assertRaises(error), self.database:
                    with self.database.cursor() as cursor:
                        cursor.execute(sql.SQL(mutation).format(self.identifier, self.identifier))
                    construction.prepare_predictions(self.database, "synthetic", self.schema, "09185149")
                with self.database.cursor() as cursor:
                    cursor.execute("SELECT count(*) FROM temp_buildings WHERE construction_year IS NOT NULL")
                    row = cursor.fetchone()
                    assert row is not None
                    self.assertEqual(row[0], 0)

    def test_run_changelog_records_source_versions_and_seed(self) -> None:
        original = (TOOL / "sql/buildings_sql/15_flush_temp_tables.sql").read_text()
        call_match = re.search(r"SELECT public\.fn_begin_changelog\(.*?INTO v_changelog_id;", original, re.S)
        assert call_match is not None
        call = call_match.group()
        call = call.format(
            tool_name="infdb-basedata-buildings",
            construction_year_source="synthetic",
            construction_year_schema=self.schema,
            construction_year_dataset_versions="7,8",
            random_seed=0.98,
            ags="09185149",
            process_id="123",
        )
        call = call.replace("public.fn_begin_changelog", self.schema + ".fn_begin_changelog")
        with self.database.cursor() as cursor:
            cursor.execute(sql.SQL("CREATE TABLE {}.run_comments (description text)").format(self.identifier))
            cursor.execute(
                sql.SQL("""CREATE FUNCTION {}.fn_begin_changelog(text,text,text,text,text)
                RETURNS bigint AS $func$ BEGIN
                    INSERT INTO {}.run_comments VALUES ($2); RETURN 1;
                END $func$ LANGUAGE plpgsql""").format(self.identifier, self.identifier)
            )
            cursor.execute("DO $$ DECLARE v_changelog_id bigint; BEGIN " + call + " END $$")
            cursor.execute(sql.SQL("SELECT description FROM {}.run_comments").format(self.identifier))
            row = cursor.fetchone()
            assert row is not None
            self.assertEqual(
                row[0],
                "construction_year_source=synthetic; prediction_schema="
                + self.schema
                + "; dataset_versions=7,8; seed=0.98",
            )

    def test_missing_predictions_fail_explicitly(self) -> None:
        with self.database.cursor() as cursor:
            cursor.execute(sql.SQL("TRUNCATE {}.building_probabilities").format(self.identifier))
        with self.assertRaisesRegex(ValueError, "No imported synthetic predictions"):
            construction.prepare_predictions(self.database, "synthetic", self.schema, "09185149")

    def test_assign_weighted_year_returns_null_when_all_weights_are_null(self) -> None:
        with self.database.cursor() as cursor:
            cursor.execute(
                sql.SQL("SELECT {}.assign_weighted_year(NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, 0.5)").format(
                    self.identifier
                )
            )
            row = cursor.fetchone()
            assert row is not None
            self.assertIsNone(row[0])


if __name__ == "__main__":
    unittest.main()
