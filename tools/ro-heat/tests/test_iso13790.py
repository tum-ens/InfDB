"""Hand-calculated 5R1C examples; no database, network or worker processes."""

import sqlite3
import sys
import unittest
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from src import iso13790, tabula_handling


def building():
    return pd.Series(
        {
            "building_objectid": "example",
            "building_type": "SFH",
            "construction_year": 1990,
            "outer_wall": 1990,
            "rooftop": 1990,
            "window": 1990,
            "floor_area": 100.0,
            "floor_number": 2,
            "volume": 600.0,
            "wall_area": 150.0,
            "roof_area": 100.0,
            "window_area": 20.0,
        }
    )


def constructions():
    rows = []
    for component, resistance in [
        ("OuterWall", 2.0),
        ("Rooftop", 4.0),
        ("GroundFloor", 1.0),
        ("Window", 0.5),
        ("Ceiling", 1.0),
        ("Floor", 1.0),
        ("InnerWall", 1.0),
    ]:
        internal = component in ["Ceiling", "Floor", "InnerWall"]
        rows.append(
            {
                "building_type": "standard" if internal else "SFH",
                "element_name": component,
                "construction_data": "tabula_de_standard" if internal else "tabula_de_standard_1_SFH",
                "start_year": 1900,
                "end_year": 2100,
                "R": resistance,
                "C": 10000.0,
            }
        )
    return pd.DataFrame(rows)


class ISO13790Test(unittest.TestCase):
    def test_hand_calculated_network(self):
        result = iso13790.calculate_parameters(constructions(), building(), 0.8)
        # Heated areas: wall 120, roof 80, ground 80, windows 16,
        # slab faces 80 + 80, partition faces 400 m². Opaque total: 840 m².
        # H_op = 120/2 + 80/4 + 0.5 * 80/1 = 120 W/K; all opaque κ = 10000.
        expected = {
            "H_tr_w": 32.0,
            "H_tr_ms": 7644.0,
            "H_tr_is": 2953.2,
            "H_tr_em": 120.0 * 7644.0 / 7524.0,
            "H_ve": 79.2,
            "C_m": 8400000.0,
            "A_m": 840.0,
            "A_t": 856.0,
        }
        self.assertEqual(set(result), set(expected))
        for key, value in expected.items():
            with self.subTest(parameter=key):
                self.assertAlmostEqual(result[key], value)
        self.assertAlmostEqual(1 / (1 / result["H_tr_em"] + 1 / result["H_tr_ms"]), 120.0)

    def test_ground_boundary_changes_conductance_without_scaling_mass_or_area(self):
        # Tin=20, Tout=0 °C: b=(Tin-Tboundary)/(Tin-Tout).
        # 80 m² / R=1 gives 800 W to soil at 10 °C, 1200 W to a cellar
        # at 5 °C, and 1600 W to outdoor air. These are equivalent ground
        # branch losses, not the full dynamic 5R1C heating load.
        for boundary, factor, ground_loss in [
            ("soil", 0.5, 800.0),
            ("cellar", 0.75, 1200.0),
            ("outdoor air", 1.0, 1600.0),
            ("same temperature", 0.0, 0.0),
        ]:
            with self.subTest(boundary=boundary):
                result = iso13790.calculate_parameters(
                    constructions(), building(), 0.8, ground_temperature_factor=factor
                )
                h_op = 1 / (1 / result["H_tr_em"] + 1 / result["H_tr_ms"])
                self.assertAlmostEqual((h_op - 80.0) * 20.0, ground_loss)
                self.assertAlmostEqual(result["H_tr_em"], h_op * 7644.0 / (7644.0 - h_op))
                for key, value in {
                    "C_m": 8400000.0,
                    "A_m": 840.0,
                    "A_t": 856.0,
                    "H_tr_w": 32.0,
                    "H_tr_ms": 7644.0,
                    "H_tr_is": 2953.2,
                    "H_ve": 79.2,
                }.items():
                    self.assertAlmostEqual(result[key], value)

    def test_invalid_ground_temperature_factor_fails_with_building_id(self):
        for factor in [-0.1, 1.1, float("nan"), float("inf")]:
            with (
                self.subTest(factor=factor),
                self.assertRaisesRegex(ValueError, "Building example: .*ground_temperature_factor"),
            ):
                iso13790.calculate_parameters(constructions(), building(), 0.8, ground_temperature_factor=factor)

    def test_mass_area_uses_squared_areal_capacities(self):
        tabula = constructions()
        for component, capacity in [("Rooftop", 20000), ("Ceiling", 30000), ("Floor", 30000), ("InnerWall", 40000)]:
            tabula.loc[tabula.element_name == component, "C"] = capacity
        result = iso13790.calculate_parameters(tabula, building(), 0.8)
        # C_m = 1.2 + 1.6 + 0.8 + 2.4 + 2.4 + 16 = 24.4 MJ/K.
        # Σ κ² A = (12 + 32 + 8 + 72 + 72 + 640) * 10^9.
        self.assertEqual(result["C_m"], 24400000.0)
        self.assertAlmostEqual(result["A_m"], 24400000.0**2 / 836000000000.0)

    def test_area_ratio_and_air_change_rate(self):
        full = iso13790.calculate_parameters(constructions(), building(), 0.8)
        half = iso13790.calculate_parameters(constructions(), building(), 0.4, 1.0)
        for key in full:
            self.assertAlmostEqual(half[key], full[key] if key == "H_ve" else full[key] / 2)

    def test_single_storey_has_no_intermediate_slabs(self):
        row = building()
        row["floor_number"] = 1
        row["volume"] = 300.0
        # Internal floor/ceiling constructions are not needed when their area is zero.
        tabula = constructions().query("element_name not in ['Ceiling', 'Floor']")
        result = iso13790.calculate_parameters(tabula, row, 0.8)
        self.assertEqual(result["C_m"], 4800000.0)
        self.assertEqual(result["A_m"], 480.0)
        self.assertEqual(result["A_t"], 496.0)
        self.assertAlmostEqual(result["H_ve"], 39.6)

    def test_window_capacity_does_not_enter_mass(self):
        tabula = constructions()
        tabula.loc[tabula.element_name == "Window", "C"] = 1e12
        self.assertEqual(iso13790.calculate_parameters(tabula, building(), 0.8)["C_m"], 8400000.0)

    def test_refurbishment_resolves_separate_elements(self):
        tabula = constructions()
        roof = tabula[tabula.element_name == "Rooftop"].copy()
        roof["construction_data"] = "tabula_de_retrofit_1_SFH"
        roof["R"] = 8.0
        row = building()
        row["rooftop"] = 2010
        result = iso13790.calculate_parameters(pd.concat([tabula, roof]), row, 0.8)
        # Only the roof changes: H_op = 60 + 10 + 40 = 110 W/K.
        self.assertAlmostEqual(1 / (1 / result["H_tr_em"] + 1 / result["H_tr_ms"]), 110.0)
        self.assertEqual(result["H_tr_w"], 32.0)

    def test_invalid_geometry_and_singular_network_fail_with_building_id(self):
        for key, value in [
            ("wall_area", -1),
            ("roof_area", float("nan")),
            ("volume", 0),
            ("floor_area", 0),
            ("floor_number", 1.5),
        ]:
            row = building()
            row[key] = value
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, "Building example"):
                iso13790.calculate_parameters(constructions(), row, 0.8)
        tabula = constructions()
        tabula["C"] = 0.0
        with self.assertRaisesRegex(ValueError, "C_m"):
            iso13790.calculate_parameters(tabula, building(), 0.8)
        tabula = constructions()
        tabula["R"] = 0.0001
        with self.assertRaisesRegex(ValueError, "H_tr_op < H_tr_ms"):
            iso13790.calculate_parameters(tabula, building(), 0.8)

    def test_tabula_kilojoules_are_explicitly_converted_for_new_method(self):
        layers = pd.DataFrame(
            [
                {
                    "building_type": "SFH",
                    "element_name": "OuterWall",
                    "construction_data": "tabula_de_standard_1_SFH",
                    "start_year": 1900,
                    "end_year": 2100,
                    "material_name": "masonry",
                    "layer_index": 1,
                    "thickness": 0.1,
                    "thermal_conduc": 1.0,
                    "heat_capac": 1.0,
                    "density": 1000.0,
                }
            ]
        )
        si = tabula_handling.create_tabula_structure(layers, specific_heat_unit="kJ")
        self.assertEqual(si.iloc[0].materials[0].spec_heat, 1000.0)
        self.assertAlmostEqual(si.iloc[0]["R"], 0.1 + 1 / 7.7 + 1 / 25)
        self.assertGreater(si.iloc[0]["C"], 10000.0)
        # The consolidated #179 adapter now interprets default raw TABULA values as kJ.
        legacy = tabula_handling.create_tabula_structure(layers)
        self.assertEqual(legacy.iloc[0].materials[0].spec_heat, 1000.0)
        explicit_j = tabula_handling.create_tabula_structure(layers, specific_heat_unit="J")
        self.assertEqual(explicit_j.iloc[0].materials[0].spec_heat, 1.0)
        self.assertLess(explicit_j.iloc[0]["C"], 100.0)
        self.assertEqual(legacy.iloc[0]["C"], si.iloc[0]["C"])
        r, c = tabula_handling.calculate_rc_values(constructions(), building(), 0.8)
        self.assertAlmostEqual(r, 1 / 192.0)
        self.assertEqual(c, 6560000.0)

    def test_entise_names_and_units(self):
        parameters = pd.DataFrame([iso13790.calculate_parameters(constructions(), building(), 0.8)])
        parameters["building_objectid"] = "example"
        result = iso13790.to_entise_input(parameters)
        self.assertEqual(
            set(result),
            {
                "id",
                "H_tr_w[W K-1]",
                "H_tr_em[W K-1]",
                "H_tr_ms[W K-1]",
                "H_tr_is[W K-1]",
                "H_ve[W K-1]",
                "C_m[J K-1]",
                "area_m[m2]",
                "area_tot[m2]",
            },
        )
        self.assertEqual(result.iloc[0]["C_m[J K-1]"], 8400000.0)
        self.assertAlmostEqual(result.iloc[0]["H_ve[W K-1]"], 79.2)

    def test_building_query_supplies_volume_without_changing_window_estimate(self):
        query = (Path(__file__).resolve().parents[1] / "sql/01_get_building_surface_data.sql").read_text()
        with sqlite3.connect(":memory:") as db:
            db.execute("ATTACH DATABASE ':memory:' AS basedata")
            db.execute(
                "CREATE TABLE basedata.buildings (objectid, floor_area, floor_number, height, "
                "building_type, construction_year, postcode, gemeindeschluessel)"
            )
            db.execute(
                "CREATE TABLE basedata.building_surface_area (building_objectid, area, classname, gemeindeschluessel)"
            )
            db.execute(
                "INSERT INTO basedata.buildings VALUES ('example', 100, 2, 6, 'SFH', '1979-1990', 80333, '09162000')"
            )
            db.executemany(
                "INSERT INTO basedata.building_surface_area VALUES ('example', ?, ?, '09162000')",
                [(174, "WallSurface"), (100, "RoofSurface")],
            )
            result = pd.read_sql(query.format(input_schema="basedata", ags="09162000"), db).iloc[0]
        self.assertEqual(result["volume"], 600.0)
        self.assertEqual(result["wall_area"], 144.0)
        self.assertEqual(result["window_area"], 30.0)


if __name__ == "__main__":
    unittest.main()
