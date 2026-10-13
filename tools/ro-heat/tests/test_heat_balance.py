"""Hand-calculated coefficients and the actual internal SQL heat balance."""

import re
import sqlite3
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from src.heat_balance import calculate_heat_balance_coefficients, is_heat_balance_enabled

BUILDING = {"building_objectid": "building", "floor_area": 100.0, "floor_number": 2, "height": 6.0}
ENABLED = {"ventilation": {"enabled": True}, "internal_gains": {"enabled": True}}


class HeatBalanceCoefficientsTest(unittest.TestCase):
    def test_tabula_defaults_and_heated_fraction(self):
        # A_ref = 100 * 2 * 0.8 = 160 m²; V = 100 * 6 * 0.8 = 480 m³.
        # H_ve = 0.33 * 0.5 * 480 = 79.2 W/K; gains = 3 * 160 = 480 W.
        h_ve, gains = calculate_heat_balance_coefficients(BUILDING, 0.8, ENABLED)
        self.assertAlmostEqual(h_ve, 79.2)
        self.assertEqual(gains, 480.0)

    def test_defaults_preserve_results_without_new_geometry(self):
        self.assertEqual(calculate_heat_balance_coefficients({}, 0.8), (0.0, 0.0))
        disabled = {"ventilation": {"enabled": False}, "internal_gains": {"enabled": False}}
        self.assertEqual(calculate_heat_balance_coefficients({}, 0.8, disabled), (0.0, 0.0))

    def test_independent_switches(self):
        no_height = {k: v for k, v in BUILDING.items() if k != "height"}
        self.assertEqual(
            calculate_heat_balance_coefficients(no_height, 0.8, {"internal_gains": {"enabled": True}}), (0.0, 480.0)
        )
        no_storeys = {k: v for k, v in BUILDING.items() if k != "floor_number"}
        h_ve, gains = calculate_heat_balance_coefficients(no_storeys, 0.8, {"ventilation": {"enabled": True}})
        self.assertAlmostEqual(h_ve, 79.2)
        self.assertEqual(gains, 0.0)

    def test_custom_values(self):
        config = {
            "ventilation": {"enabled": True, "air_changes_per_hour": 1.0, "air_heat_capacity_wh_per_m3_k": 0.4},
            "internal_gains": {"enabled": True, "watts_per_m2": 5.0},
        }
        self.assertEqual(calculate_heat_balance_coefficients(BUILDING, 0.5, config), (120.0, 500.0))

    def test_no_second_storey_multiplier_for_volume(self):
        taller_storey_count = dict(BUILDING, floor_number=4)
        h_ve, gains = calculate_heat_balance_coefficients(taller_storey_count, 0.8, ENABLED)
        self.assertAlmostEqual(h_ve, 79.2)
        self.assertEqual(gains, 960.0)

    def test_invalid_geometry_fails_instead_of_silently_omitting_losses(self):
        for field, value in (
            ("height", float("nan")),
            ("height", None),
            ("height", -1),
            ("floor_area", 0),
            ("floor_number", float("inf")),
        ):
            with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                calculate_heat_balance_coefficients(dict(BUILDING, **{field: value}), 0.8, ENABLED)

    def test_switch_validation_does_not_short_circuit(self):
        for config in (
            {"ventilation": {"enabled": True}, "internal_gains": {"enabled": "false"}},
            {"ventilation": {"enabled": 0}},
            {"internal_gains": {"enabled": None}},
        ):
            with self.subTest(config=config), self.assertRaises(ValueError):
                is_heat_balance_enabled(config)

    def test_invalid_options_are_rejected(self):
        for config, ratio in (
            ({"ventilation": {"enabled": "false"}}, 0.8),
            ({"ventilation": {"enabled": True, "air_changes_per_hour": -1}}, 0.8),
            ({"internal_gains": {"enabled": True, "watts_per_m2": float("nan")}}, 0.8),
            (ENABLED, 1.1),
        ):
            with self.subTest(config=config, ratio=ratio), self.assertRaises(ValueError):
                calculate_heat_balance_coefficients(BUILDING, ratio, config)


class InternalHeatBalanceSQLTest(unittest.TestCase):
    def demand(self, config, include_legacy=False):
        h_ve, gains = calculate_heat_balance_coefficients(BUILDING, 0.8, config)
        active = is_heat_balance_enabled(config)
        sql_name = "03_heat-demand-r-heat-balance.sql" if active else "03_heat-demand-r.sql"
        sql = (Path(__file__).resolve().parents[1] / "sql" / sql_name).read_text()
        # Run the production SELECT, excluding PostgreSQL's DO/upsert wrapper.
        query = "SELECT\n" + sql.split("    SELECT\n", 1)[1].split("ON CONFLICT", 1)[0]
        query = query.format(
            output_schema="ro_heat",
            ags="09185149",
            temp_in=20,
            start_time="2023-01-01",
            end_time="2024-01-01",
            heating_temperature="ts.value",
            heating_season_join="",
            output_decimal_places=2,
            basedata_schema="basedata",
            opendata_schema="opendata",
        )
        query = re.sub(r"::numeric\b", "", query.replace("v_changelog_id", "1"))
        with sqlite3.connect(":memory:") as db:
            # PostgreSQL GREATEST ignores NULL arguments (the second is always 0).
            db.create_function("GREATEST", 2, lambda a, b: max(v for v in (a, b) if v is not None))
            for schema in ("ro_heat", "basedata", "opendata"):
                db.execute(f"ATTACH DATABASE ':memory:' AS {schema}")
            db.execute("CREATE TABLE ro_heat.buildings_rc (building_objectid TEXT, resistance REAL)")
            if active:
                db.execute(
                    "CREATE TABLE ro_heat.temp_heat_balance_09185149 "
                    "(building_objectid TEXT, ventilation REAL, internal_gains REAL)"
                )
            db.execute("CREATE TABLE basedata.buildings (objectid TEXT, gemeindeschluessel TEXT)")
            db.execute("CREATE TABLE basedata.bld2ts (bld_objectid TEXT, ts_metadata_id INTEGER)")
            db.execute("CREATE TABLE opendata.openmeteo_ts_data (ts_metadata_id INTEGER, time TEXT, value REAL)")
            db.execute("CREATE TABLE opendata.openmeteo_ts_metadata (id INTEGER, name TEXT)")
            db.execute("INSERT INTO ro_heat.buildings_rc VALUES ('building', 0.01)")
            if active:
                db.execute("INSERT INTO ro_heat.temp_heat_balance_09185149 VALUES ('building', ?, ?)", (h_ve, gains))
            db.execute("INSERT INTO basedata.buildings VALUES ('building', '09185149')")
            db.execute("INSERT INTO basedata.bld2ts VALUES ('building', 1)")
            db.execute("INSERT INTO opendata.openmeteo_ts_metadata VALUES (1, 'openmeteo_hourly_temperature_2m')")
            db.executemany(
                "INSERT INTO opendata.openmeteo_ts_data VALUES (1, ?, ?)",
                [(f"2023-01-01 0{i}:00:00", temp) for i, temp in enumerate((0, 10, 19, 25))],
            )
            if include_legacy:
                db.execute("INSERT INTO ro_heat.buildings_rc VALUES ('legacy', 0.01)")
                db.execute("INSERT INTO basedata.buildings VALUES ('legacy', '09185149')")
                db.execute("INSERT INTO basedata.bld2ts VALUES ('legacy', 1)")
            results = db.execute(query).fetchall()
        if include_legacy:
            return {row[0]: (row[1], row[2]) for row in results}
        result = results[0]
        return result[1], result[2]

    def test_parallel_conductance_and_heat_source_before_hourly_clipping(self):
        # H_total = 100 + 79.2 = 179.2 W/K. Loads = 3104, 1312, 0, 0 W.
        demand, peak = self.demand(ENABLED)
        self.assertEqual(demand, 4.42)
        self.assertAlmostEqual(peak, 3104.0)

    def test_disabled_options_keep_original_demand_and_peak(self):
        demand, peak = self.demand({})
        # Original: 3 * 100 * (20 - (0 + 10 + 19)/3) Wh.
        self.assertEqual(demand, round(3 * 100 * (20 - 29 / 3) / 1000, 2))
        self.assertEqual(peak, 2000.0)

    def test_ventilation_only(self):
        demand, peak = self.demand({"ventilation": {"enabled": True}})
        self.assertEqual(demand, 5.56)
        self.assertAlmostEqual(peak, 3584.0)

    def test_gains_only(self):
        demand, peak = self.demand({"internal_gains": {"enabled": True}})
        self.assertAlmostEqual(demand, 2.04)
        self.assertEqual(peak, 1520.0)

    def test_gains_can_cover_all_heating_losses(self):
        self.assertEqual(self.demand({"internal_gains": {"enabled": True, "watts_per_m2": 30.0}}), (0.0, 0.0))

    def test_default_keeps_existing_rc_records_outside_current_input(self):
        results = self.demand({}, include_legacy=True)
        self.assertEqual(set(results), {"building", "legacy"})
        self.assertEqual(results["building"], results["legacy"])

    def test_enabled_terms_only_process_buildings_with_current_coefficients(self):
        self.assertEqual(set(self.demand(ENABLED, include_legacy=True)), {"building"})


if __name__ == "__main__":
    unittest.main()
