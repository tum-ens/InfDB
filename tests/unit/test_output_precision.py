"""Exercise final SQL expressions with an in-memory SQLite database.

Only PostgreSQL casts/DO wrappers and logging are adapted; the output SELECTs
and calculations are read directly from the production SQL files.
"""

import re
import runpy
import sqlite3
import unittest
from pathlib import Path
from string import Formatter

ROOT = Path(__file__).resolve().parents[2]
PRECISION = runpy.run_path(str(ROOT / "src/infdb_package/pyinfdb/output_precision.py"))["OUTPUT_DECIMAL_PLACES"]


def sql(path, **params):
    source = (ROOT / path).read_text()
    values = {key: key for _, key, _, _ in Formatter().parse(source) if key}
    values.update(output_decimal_places=PRECISION, output_schema="main", ags="123", **params)
    return re.sub(r"::(?:numeric|text)\b", "", source.format(**values))


class OutputPrecisionTest(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)

    def test_basedata_output_does_not_change_calculation_table(self):
        source = sql("tools/infdb-basedata-buildings/sql/buildings_sql/15_flush_temp_tables.sql")
        self.db.executescript("""
            CREATE TABLE temp_buildings (height, floor_area, residential_floor_area,
                                        nonresidential_floor_area, changelog_id, gemeindeschluessel);
            INSERT INTO temp_buildings VALUES (12.3456, 100.4567, 80.1234, NULL, NULL, '123');
            CREATE TABLE buildings AS SELECT * FROM temp_buildings;
        """)
        update = source[
            source.index("UPDATE main.buildings") : source.index("-- =====", source.index("UPDATE main.buildings"))
        ]
        self.db.executescript(update.replace("v_changelog_id", "1"))
        self.assertEqual(self.db.execute("SELECT * FROM buildings").fetchone(), (12.35, 100.46, 80.12, None, 1, "123"))
        self.assertEqual(
            self.db.execute("SELECT height, floor_area FROM temp_buildings").fetchone(), (12.3456, 100.4567)
        )
        self.db.execute(
            (
                "CREATE TABLE temp_building_surface (building_objectid, objec"
                "tclass_id, classname, area, gemeindeschluessel, is_synthetic)"
            )
        )
        self.db.execute("INSERT INTO temp_building_surface VALUES ('b', 710, 'GroundSurface', 100.4567, '123', 0)")
        selection = source[
            source.index("SELECT building_objectid, objectclass_id") : source.index("FROM temp_building_surface;")
            + len("FROM temp_building_surface;")
        ]
        self.assertEqual(self.db.execute(selection).fetchone(), ("b", 710, "GroundSurface", 100.46, "123", 0))
        self.db.execute("CREATE TABLE temp_bld2ts (bld_objectid, ts_metadata_id, ts_metadata_name, dist, geom)")
        self.db.execute("INSERT INTO temp_bld2ts VALUES ('b', 1, 'weather', 234.5678, 'unchanged geometry')")
        selection = source[
            source.index("SELECT bld_objectid, ts_metadata_id") : source.index("FROM temp_bld2ts")
            + len("FROM temp_bld2ts")
        ]
        self.assertEqual(
            self.db.execute(selection.replace("v_changelog_id", "1")).fetchone(),
            ("b", 1, "weather", 234.57, "unchanged geometry", 1),
        )

    def test_entise_insert_and_conflict_update(self):
        source = sql("tools/ro-heat/sql/upsert_entise_summary.sql")
        columns = (
            '(building_objectid TEXT PRIMARY KEY, "heating:demand[Wh]", "hea'
            'ting:load_max[W]", "cooling:demand[Wh]", "cooling:load_max[W]")'
        )
        self.db.execute("CREATE TABLE entise_summary " + columns)
        self.db.execute("CREATE TABLE temp_entise_summary_123 " + columns)
        self.db.execute("INSERT INTO temp_entise_summary_123 VALUES ('b', 12345.6789, 123.4567, NULL, 0.004)")
        # SQLite needs WHERE to disambiguate SELECT ... ON CONFLICT.
        source = source[
            source.index("INSERT INTO main.entise_summary") : source.index("-- Publish the same calculation")
        ]
        source = source.replace("ON CONFLICT", "WHERE TRUE ON CONFLICT")
        source += "\nDROP TABLE temp_entise_summary_123;"
        self.db.executescript(source)
        self.assertEqual(self.db.execute("SELECT * FROM entise_summary").fetchone(), ("b", 12345.68, 123.46, None, 0.0))
        self.db.execute("CREATE TABLE temp_entise_summary_123 " + columns)
        self.db.execute("INSERT INTO temp_entise_summary_123 VALUES ('b', 99.8765, 45.6789, 12.3456, NULL)")
        self.db.executescript(source)
        self.assertEqual(self.db.execute("SELECT * FROM entise_summary").fetchone(), ("b", 99.88, 45.68, 12.35, None))

    def test_refurbishment_output_areas(self):
        source = sql("tools/ro-heat/sql/upsert_buildings_refurbished_status.sql")
        selection = source[source.index("SELECT building_objectid,") : source.index("ON CONFLICT")]
        self.db.execute(
            (
                "CREATE TABLE temp_buildings_refurbished_status_123 (building_objectid, floor_area, floor_number, b"
                'uilding_type, construction_year, wall_area, roof_area, window_area, outer_wall, rooftop, "window")'
            )
        )
        self.db.execute(
            (
                "INSERT INTO temp_buildings_refurbished_status_123 VALUES ('b', 123"
                ".4567, 2, 'SFH', 1980, 200.1234, 140.9876, NULL, 1990, 1995, 2000)"
            )
        )
        self.assertEqual(
            self.db.execute(selection.replace("v_changelog_id", "1")).fetchone(),
            ("b", 123.46, 2, "SFH", 1980, 200.12, 140.99, None, 1990, 1995, 2000, 1),
        )

    def test_internal_heat_demand_rounds_after_aggregation(self):
        source = sql(
            "tools/ro-heat/sql/03_heat-demand-r.sql",
            temp_in=20,
            start_time="2025-01-01",
            end_time="2026-01-01",
            heating_temperature="ts.value",
            heating_season_join="",
            basedata_schema="basedata",
            opendata_schema="opendata",
        )
        selection = source[source.index("    SELECT") : source.index("ON CONFLICT")].replace("v_changelog_id", "1")
        for schema in ("basedata", "opendata"):
            self.db.execute(f"ATTACH DATABASE ':memory:' AS {schema}")
        self.db.executescript("""
            CREATE TABLE buildings_rc (building_objectid, resistance);
            INSERT INTO buildings_rc VALUES ('b', 0.0034567);
            CREATE TABLE basedata.bld2ts (bld_objectid, ts_metadata_id);
            INSERT INTO basedata.bld2ts VALUES ('b', 1);
            CREATE TABLE basedata.buildings (objectid, gemeindeschluessel);
            INSERT INTO basedata.buildings VALUES ('b', '123');
            CREATE TABLE opendata.openmeteo_ts_metadata (id, name);
            INSERT INTO opendata.openmeteo_ts_metadata VALUES (1, 'openmeteo_hourly_temperature_2m');
            CREATE TABLE opendata.openmeteo_ts_data (ts_metadata_id, time, value);
            INSERT INTO opendata.openmeteo_ts_data VALUES (1, '2025-01-01', 4.5678), (1, '2025-01-02', 5.6789);
        """)
        demand = ((20 - 4.5678) + (20 - 5.6789)) / 0.0034567 / 1000
        peak = (20 - 4.5678) / 0.0034567
        self.assertEqual(self.db.execute(selection).fetchone(), ("b", round(demand, 2), round(peak, 2), 1))

    def test_lhd_divides_full_precision_values_before_rounding(self):
        source = sql(
            "tools/linear-heat-density/sql/01_calc_linear_heat_density.sql",
            streets_id_expr="s.id",
            streets_geom="geom",
            streets_schema="main",
            streets_table="streets",
            buildings_to_streets_ways_id_column="street_id",
            buildings_to_streets_schema="main",
            buildings_to_streets_table="connections",
            heat_demand_column="demand",
            heat_demand_schema="main",
            heat_demand_table="heat",
            buildings_to_streets_building_id_column="building_id",
            heat_demand_id_expr="h.id",
        )
        query = source[source.index("WITH street_lengths") : source.index("ON CONFLICT")]
        query = re.sub(r"INSERT INTO main\.output_table\s*\([^)]*\)\s*", "", query).replace("v_changelog_id", "1")
        self.db.executescript("""
            CREATE TABLE streets (id, geom, length_geo, ags, klasse);
            INSERT INTO streets VALUES ('s', 'unchanged geometry', 0.0149, '123', 'street');
            CREATE TABLE connections (street_id, building_id, gemeindeschluessel);
            INSERT INTO connections VALUES ('s', 'b', '123');
            CREATE TABLE heat (id, demand);
            INSERT INTO heat VALUES ('b', 1.2345);
        """)
        self.assertEqual(
            self.db.execute(query).fetchone(),
            ("s", "unchanged geometry", 1.23, 0.01, round(1.2345 / 0.0149, 2), "123", 1),
        )


if __name__ == "__main__":
    unittest.main()
