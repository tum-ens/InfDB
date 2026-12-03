"""Regression checks for the TABULA kJ to EUReCA J interface in ro-heat (#179)."""

import importlib.util
import sys
import unittest
from pathlib import Path
from types import ModuleType

import pandas as pd

SOURCE = Path(__file__).resolve().parents[2] / "tools/ro-heat/src"


def load_ro_heat(*names):
    """Load ro-heat modules from ``tools/ro-heat/src`` under a private package name (no clash with other ``src``)."""
    package = ModuleType("ro_heat_fixture")
    package.__path__ = [str(SOURCE)]
    sys.modules[package.__name__] = package
    modules = []
    for name in names:
        full_name = package.__name__ + "." + name
        if full_name not in sys.modules:
            spec = importlib.util.spec_from_file_location(full_name, SOURCE / (name + ".py"))
            if spec is None or spec.loader is None:
                raise RuntimeError("Missing fixture loader")
            module = importlib.util.module_from_spec(spec)
            sys.modules[full_name] = module
            spec.loader.exec_module(module)
        modules.append(sys.modules[full_name])
    return modules


eureca_code, tabula_handling = load_ro_heat("eureca_code", "tabula_handling")


class TabulaUnitsTest(unittest.TestCase):
    def setUp(self):
        layer = dict(
            building_type="SFH",
            element_name="OuterWall",
            construction_data="tabula_de_standard_1_SFH",
            start_year=2000,
            end_year=2020,
        )
        self.layers = pd.DataFrame(
            [
                dict(layer, material_name="masonry", layer_index=1, thickness=0.2, thermal_conduc=0.8),
                dict(layer, material_name="insulation", layer_index=2, thickness=0.1, thermal_conduc=0.04),
            ]
        ).assign(heat_capac=[0.84, 1.45], density=[1800, 30])

    def test_construction_from_u_value_uses_numeric_film_coefficients(self):
        construction = eureca_code.Construction.from_U_value("fixture-wall", 1.0)
        self.assertAlmostEqual(construction.thermal_resistance, 1.0)
        self.assertAlmostEqual(construction._u_value, 1.0)

    def test_specific_heat_and_layer_capacity_use_si_units(self):
        result = tabula_handling.create_tabula_structure(self.layers)
        outer, inner = result.iloc[0]["materials"]
        self.assertEqual(outer.name, "insulation")
        self.assertEqual(outer.spec_heat, 1450.0)
        self.assertEqual(inner.spec_heat, 840.0)
        self.assertAlmostEqual(inner.capacity, 0.2 * 1800 * 840)
        # Reusing the source must not apply a second conversion.
        repeated = tabula_handling.create_tabula_structure(self.layers)
        self.assertEqual(repeated.iloc[0]["materials"][1].spec_heat, 840.0)
        self.assertEqual(self.layers.iloc[0].heat_capac, 0.84)

    def test_construction_matches_explicit_si_reference(self):
        expected = eureca_code.Construction(
            "reference",
            [
                eureca_code.Material("insulation", 0.1, 0.04, 1450.0, 30),
                eureca_code.Material("masonry", 0.2, 0.8, 840.0, 1800),
            ],
            construction_type="ExtWall",
        )
        result = tabula_handling.create_tabula_structure(self.layers).iloc[0]
        self.assertAlmostEqual(result["R"], expected.thermal_resistance)
        self.assertAlmostEqual(result["C"], expected.k_int)
        self.assertGreater(result["C"], 1000)

    def test_building_coefficients_apply_area_in_si_units(self):
        structure = tabula_handling.create_tabula_structure(self.layers)
        building = pd.Series(dict(building_type="SFH", construction_year=2010, outer_wall=2010, wall_area=100))
        resistance, capacitance = tabula_handling.calculate_rc_values(structure, building)
        self.assertAlmostEqual(resistance, structure.iloc[0]["R"] / 100)
        self.assertAlmostEqual(capacitance, structure.iloc[0]["C"] * 100)
        half_r, half_c = tabula_handling.calculate_rc_values(structure, building, 0.5)
        self.assertAlmostEqual(half_r, resistance * 2)
        self.assertAlmostEqual(half_c, capacitance / 2)


if __name__ == "__main__":
    unittest.main()
