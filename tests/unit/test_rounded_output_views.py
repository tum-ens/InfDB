"""Output views round for display while the tables keep full precision (#137).

Runs the tools' real initialization and view SQL against a disposable PostGIS
database; skipped unless INFDB_TEST_POSTGIS_DSN is set (see postgis_scratch.py).
"""

import sys
import unittest
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from postgis_scratch import DSN, SKIP_REASON, connect, execute, query, run_sql_file, scratch_database  # noqa: E402

LHD_SQL = "tools/linear-heat-density/sql"
RO_HEAT_SQL = "tools/ro-heat/sql"
BASEDATA_SQL = "tools/infdb-basedata-buildings/sql/buildings_sql"


@unittest.skipUnless(DSN, SKIP_REASON)
class RoundedOutputViewTest(unittest.TestCase):
    def setUp(self):
        database = scratch_database()
        dsn = database.__enter__()
        self.addCleanup(database.__exit__, None, None, None)
        self.conn = connect(dsn)
        self.addCleanup(self.conn.close)

    def test_linear_heat_density_view_rounds_and_table_keeps_precision(self):
        params = dict(output_schema="linear_heat_density", output_table="linear_heat_density")
        run_sql_file(self.conn, f"{LHD_SQL}/00_initialization.sql", **params)
        execute(
            self.conn,
            "INSERT INTO linear_heat_density.linear_heat_density "
            "VALUES ('s1', NULL, 12345.6789, 87.654321, 140.84371, '09185149', NULL)",
        )
        run_sql_file(self.conn, f"{LHD_SQL}/02_output_views.sql", **params)
        run_sql_file(self.conn, f"{LHD_SQL}/02_output_views.sql", **params)  # rerun is idempotent

        rounded = query(
            self.conn,
            "SELECT total_heat_demand, street_length, linear_heat_density "
            "FROM linear_heat_density.linear_heat_density_rounded",
        )
        self.assertEqual(rounded, [(Decimal("12346"), Decimal("87.7"), Decimal("140.8"))])
        stored = query(
            self.conn,
            "SELECT total_heat_demand, street_length, linear_heat_density FROM linear_heat_density.linear_heat_density",
        )
        self.assertEqual(stored, [(Decimal("12345.6789"), Decimal("87.654321"), Decimal("140.84371"))])

    def test_ro_heat_views_follow_the_configured_method(self):
        execute(
            self.conn,
            """
            CREATE SCHEMA basedata;
            CREATE TABLE basedata.buildings (
                objectid TEXT, id INT, feature_id INT, height DOUBLE PRECISION, building_use TEXT,
                building_use_id TEXT, occupants INT, households INT, postcode INT, address_street_id BIGINT,
                street TEXT, house_number TEXT, gemeindeschluessel TEXT, centroid GEOMETRY, geom GEOMETRY
            );
            """,
        )
        run_sql_file(
            self.conn,
            f"{RO_HEAT_SQL}/00_initialization.sql",
            output_schema="ro_heat",
            input_schema="basedata",
            method="1R0C_internal",
        )
        execute(
            self.conn,
            """
            INSERT INTO ro_heat.buildings_refurbished_status (building_objectid, floor_area, wall_area, roof_area,
                window_area) VALUES ('b1', 101.26, 250.04, 80.55, 20.149);
            INSERT INTO ro_heat.annual_heating_demand VALUES ('b1', 15234.567, 8123.49, NULL);
            """,
        )
        run_sql_file(self.conn, f"{RO_HEAT_SQL}/04_output_views.sql", output_schema="ro_heat")

        self.assertEqual(
            query(
                self.conn,
                "SELECT floor_area, wall_area, roof_area, window_area "
                "FROM ro_heat.buildings_refurbished_status_rounded",
            ),
            [(Decimal("101.3"), Decimal("250.0"), Decimal("80.6"), Decimal("20.1"))],
        )
        self.assertEqual(
            query(self.conn, 'SELECT "heating:demand[kWh]", pmax FROM ro_heat.annual_heating_demand_rounded'),
            [(Decimal("15235"), Decimal("8123"))],
        )
        self.assertEqual(
            query(self.conn, 'SELECT "heating:demand[kWh]", pmax FROM ro_heat.annual_heating_demand'),
            [(15234.567, 8123.49)],
        )
        # The EnTiSe table does not exist for this method, so neither does its view.
        self.assertEqual(query(self.conn, "SELECT to_regclass('ro_heat.entise_summary_rounded')"), [(None,)])

    def test_ro_heat_entise_summary_view(self):
        run_sql_file(
            self.conn,
            f"{RO_HEAT_SQL}/00_initialization.sql",
            output_schema="ro_heat",
            input_schema="basedata",
            method="1R1C",
        )
        execute(self.conn, "INSERT INTO ro_heat.entise_summary VALUES ('b1', 1.5e7 + 0.4, 9000.6, 12.5, 0.4)")
        run_sql_file(self.conn, f"{RO_HEAT_SQL}/04_output_views.sql", output_schema="ro_heat")
        self.assertEqual(
            query(self.conn, "SELECT * FROM ro_heat.entise_summary_rounded"),
            [("b1", Decimal("15000000"), Decimal("9001"), Decimal("13"), Decimal("0"))],
        )
        # Since #172 the EnTiSe methods also write annual_heating_demand, so its rounded view exists as well.
        self.assertEqual(
            query(self.conn, "SELECT to_regclass('ro_heat.annual_heating_demand_rounded')"),
            [("ro_heat.annual_heating_demand_rounded",)],
        )

    def test_basedata_buildings_view_rounds_and_table_keeps_precision(self):
        execute(
            self.conn,
            "CREATE SCHEMA opendata; CREATE TABLE opendata.building_surface (building_objectid TEXT, "
            "objectclass_id BIGINT, surface_type TEXT, area DOUBLE PRECISION, gemeindeschluessel TEXT)",
        )
        run_sql_file(
            self.conn,
            f"{BASEDATA_SQL}/00_initalization.sql",
            output_schema="basedata",
            input_schema="opendata",
            EPSG=3035,
        )
        execute(
            self.conn,
            """
            INSERT INTO basedata.buildings (objectid, height, floor_area, residential_floor_area,
                nonresidential_floor_area, building_use, building_use_id, gemeindeschluessel)
            VALUES ('DEBY_1', 9.87654, 123.456, 100.04, 23.416, 'Residential', '31001_1000', '09185149');
            """,
        )
        run_sql_file(self.conn, f"{BASEDATA_SQL}/17_output_views.sql", output_schema="basedata")

        self.assertEqual(
            query(
                self.conn,
                "SELECT objectid, height, floor_area, residential_floor_area, nonresidential_floor_area "
                "FROM basedata.buildings_rounded",
            ),
            [("DEBY_1", Decimal("9.9"), Decimal("123.5"), Decimal("100.0"), Decimal("23.4"))],
        )
        self.assertEqual(
            query(self.conn, "SELECT height, floor_area FROM basedata.buildings"),
            [(9.87654, 123.456)],
        )


if __name__ == "__main__":
    unittest.main()
