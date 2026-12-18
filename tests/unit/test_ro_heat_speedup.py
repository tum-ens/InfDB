"""Equivalence and regression tests for ro-heat RC batch calculation and 1R0C SQL pre-aggregation."""

from __future__ import annotations

import importlib.util
import sys
import unittest
from pathlib import Path
from types import ModuleType

import numpy as np
import pandas as pd

REPO = Path(__file__).resolve().parents[2]
SOURCE = REPO / "tools/ro-heat/src"
SQL_PATH = REPO / "tools/ro-heat/sql/03_heat-demand-r.sql"


def _load_ro_heat(*names: str):
    package = ModuleType("ro_heat_speedup_fixture")
    package.__path__ = [str(SOURCE)]
    sys.modules[package.__name__] = package
    modules = []
    for name in names:
        full_name = f"{package.__name__}.{name}"
        if full_name not in sys.modules:
            spec = importlib.util.spec_from_file_location(full_name, SOURCE / f"{name}.py")
            if spec is None or spec.loader is None:
                raise RuntimeError(f"Missing fixture loader for {name}")
            module = importlib.util.module_from_spec(spec)
            sys.modules[full_name] = module
            spec.loader.exec_module(module)
        modules.append(sys.modules[full_name])
    return modules


(_, tabula_handling) = _load_ro_heat("eureca_code", "tabula_handling")


def _sample_tabula_structure() -> pd.DataFrame:
    """Build a synthetic TABULA structure covering all 7 elements, standard + retrofit, and tie-break cases."""
    rows = []
    # Building-type-independent elements
    for elem, r_base, c_base in [
        ("Ceiling", 0.5, 90_000.0),
        ("Floor", 0.6, 110_000.0),
        ("InnerWall", 0.4, 80_000.0),
    ]:
        rows.append(
            dict(
                building_type="standard",
                element_name=elem,
                construction_data="tabula_de_standard",
                start_year=1900,
                end_year=1978,
                R=r_base,
                C=c_base,
            )
        )
        rows.append(
            dict(
                building_type="standard",
                element_name=elem,
                construction_data="tabula_de_standard",
                start_year=1984,
                end_year=2020,
                R=r_base * 1.2,
                C=c_base * 1.1,
            )
        )

    # Building-type-specific elements (including overlapping intervals & gaps for fallback tie-breaking)
    for bt, bt_mult in [("SFH", 1.0), ("MFH", 1.15)]:
        for elem, r_base, c_base in [
            ("GroundFloor", 1.1, 150_000.0),
            ("OuterWall", 0.8, 120_000.0),
            ("Rooftop", 1.3, 60_000.0),
            ("Window", 0.35, 0.0),
        ]:
            for mode, m_mult in [("standard", 1.0), ("retrofit", 1.8)]:
                cd = f"tabula_de_{mode}_1_{bt}"
                # Interval 1
                rows.append(
                    dict(
                        building_type=bt,
                        element_name=elem,
                        construction_data=cd,
                        start_year=1950,
                        end_year=1970,
                        R=r_base * bt_mult * m_mult,
                        C=c_base * bt_mult,
                    )
                )
                # Overlapping interval at year 1970 (must prefer first match, iloc[0])
                rows.append(
                    dict(
                        building_type=bt,
                        element_name=elem,
                        construction_data=cd,
                        start_year=1970,
                        end_year=1990,
                        R=r_base * bt_mult * m_mult * 1.3,
                        C=c_base * bt_mult * 1.05,
                    )
                )
                # Gap 1991..1999: year 1995 is equidistant (dist=5) to 1990 and 2000 -> lexsort picks start_year=1970
                rows.append(
                    dict(
                        building_type=bt,
                        element_name=elem,
                        construction_data=cd,
                        start_year=2000,
                        end_year=2025,
                        R=r_base * bt_mult * m_mult * 2.1,
                        C=c_base * bt_mult * 1.1,
                    )
                )

    return pd.DataFrame(rows)


def _sample_buildings(n: int = 200, seed: int = 42) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    years = rng.choice([1920, 1950, 1965, 1970, 1981, 1995, 2010, 2030], size=n)
    rooftop = np.where(rng.random(n) < 0.4, rng.choice([1985, 1995, 2015, 2030], size=n), years)
    outer_wall = np.where(rng.random(n) < 0.4, rng.choice([1980, 1995, 2018], size=n), years)
    window = np.where(rng.random(n) < 0.5, rng.choice([1975, 1995, 2012, 2024], size=n), years)
    return pd.DataFrame(
        {
            "building_objectid": [f"DEBY_{i:05d}" for i in range(n)],
            "building_type": rng.choice(["SFH", "MFH"], size=n),
            "construction_year": years,
            "rooftop": rooftop,
            "outer_wall": outer_wall,
            "window": window,
            "floor_area": rng.uniform(40.0, 400.0, size=n),
            "floor_number": rng.choice([0, 1, 2, 3, 5], size=n),
            "roof_area": rng.uniform(50.0, 450.0, size=n),
            "wall_area": rng.uniform(80.0, 900.0, size=n),
            "window_area": rng.uniform(10.0, 150.0, size=n),
        },
        index=[f"row_{i}" for i in range(n)],
    )


class TabulaBatchEquivalenceTest(unittest.TestCase):
    def test_batch_matches_rowwise_reference_across_all_edge_cases(self):
        tabula = _sample_tabula_structure()
        buildings = _sample_buildings(n=250, seed=123)

        for area_ratio in (1.0, 0.85):
            expected = buildings.apply(
                lambda row, ratio=area_ratio: tabula_handling.calculate_rc_values(tabula, row, ratio),
                axis=1,
                result_type="expand",
            )
            expected.columns = ["resistance", "capacitance"]

            actual = tabula_handling.calculate_rc_values_df(tabula, buildings, area_ratio)

            self.assertEqual(list(actual.columns), ["resistance", "capacitance"])
            self.assertTrue(actual.index.equals(buildings.index))
            np.testing.assert_allclose(
                actual["resistance"].to_numpy(), expected["resistance"].to_numpy(), rtol=0, atol=0
            )
            np.testing.assert_allclose(
                actual["capacitance"].to_numpy(), expected["capacitance"].to_numpy(), rtol=0, atol=0
            )

    def test_empty_and_interior_only_tabula_raise_zero_division_error(self):
        tabula = _sample_tabula_structure()
        buildings = _sample_buildings(n=3)

        empty_tabula = tabula.iloc[0:0]
        with self.assertRaises(ZeroDivisionError):
            tabula_handling.calculate_rc_values_df(empty_tabula, buildings, 1.0)

        interior_only = tabula[tabula["element_name"].isin(["Ceiling", "Floor", "InnerWall"])].copy()
        with self.assertRaises(ZeroDivisionError):
            tabula_handling.calculate_rc_values_df(interior_only, buildings, 1.0)

    def test_nan_years_floors_zero_areas_and_nullable_int64(self):
        tabula = _sample_tabula_structure()
        buildings = _sample_buildings(n=5, seed=7)
        buildings["construction_year"] = buildings["construction_year"].astype(float)
        buildings["rooftop"] = buildings["rooftop"].astype(float)
        buildings["floor_number"] = buildings["floor_number"].astype(float)
        buildings.iloc[0, buildings.columns.get_loc("rooftop")] = np.nan
        buildings.iloc[1, buildings.columns.get_loc("construction_year")] = np.nan
        buildings.iloc[2, buildings.columns.get_loc("floor_number")] = np.nan
        # All R-contributing areas set to 0.0 -> matches legacy np.inf behavior
        for col in ("floor_area", "roof_area", "wall_area", "window_area"):
            buildings.iloc[3, buildings.columns.get_loc(col)] = 0.0

        expected = buildings.apply(
            lambda row: tabula_handling.calculate_rc_values(tabula, row, 0.85),
            axis=1,
            result_type="expand",
        )
        expected.columns = ["resistance", "capacitance"]
        actual = tabula_handling.calculate_rc_values_df(tabula, buildings, 0.85)
        np.testing.assert_allclose(
            actual["resistance"].to_numpy(), expected["resistance"].to_numpy(), rtol=0, atol=0, equal_nan=True
        )
        np.testing.assert_allclose(
            actual["capacitance"].to_numpy(), expected["capacitance"].to_numpy(), rtol=0, atol=0, equal_nan=True
        )
        self.assertTrue(np.isinf(actual["resistance"].iloc[3]))

        # Nullable Int64 with pd.NA must convert cleanly without raising
        nullable_buildings = _sample_buildings(n=3, seed=9)
        nullable_buildings["floor_number"] = pd.array([2, pd.NA, 3], dtype="Int64")
        nullable_buildings["rooftop"] = pd.array([1995, pd.NA, 2010], dtype="Int64")
        res = tabula_handling.calculate_rc_values_df(tabula, nullable_buildings, 1.0)
        self.assertTrue(np.isfinite(res["resistance"].iloc[0]))
        self.assertTrue(np.isnan(res["capacitance"].iloc[1]))

    def test_categorical_tabula_columns_ignore_unobserved_groups(self):
        tabula = _sample_tabula_structure()
        tabula["element_name"] = pd.Categorical(
            tabula["element_name"],
            categories=[*tabula["element_name"].unique(), "UnusedElement"],
        )
        tabula["building_type"] = pd.Categorical(
            tabula["building_type"],
            categories=[*tabula["building_type"].unique(), "UnusedType"],
        )
        tabula["construction_data"] = pd.Categorical(tabula["construction_data"])

        buildings = _sample_buildings(n=10, seed=11)
        expected = buildings.apply(
            lambda row: tabula_handling.calculate_rc_values(_sample_tabula_structure(), row, 1.0),
            axis=1,
            result_type="expand",
        )
        expected.columns = ["resistance", "capacitance"]
        actual = tabula_handling.calculate_rc_values_df(tabula, buildings, 1.0)
        np.testing.assert_allclose(actual["resistance"].to_numpy(), expected["resistance"].to_numpy(), rtol=0, atol=0)
        np.testing.assert_allclose(actual["capacitance"].to_numpy(), expected["capacitance"].to_numpy(), rtol=0, atol=0)

    def test_empty_buildings_returns_empty_aligned_dataframe(self):
        tabula = _sample_tabula_structure()
        empty = _sample_buildings(n=0)
        actual = tabula_handling.calculate_rc_values_df(tabula, empty, 1.0)
        self.assertEqual(list(actual.columns), ["resistance", "capacitance"])
        self.assertEqual(len(actual), 0)

    def test_missing_tabula_construction_raises_value_error(self):
        tabula = _sample_tabula_structure()
        buildings = _sample_buildings(n=3)
        buildings.iloc[1, buildings.columns.get_loc("building_type")] = "UNKNOWN_TYPE"
        with self.assertRaises(ValueError):
            tabula_handling.calculate_rc_values_df(tabula, buildings, 1.0)

    def test_unknown_component_raises_value_error(self):
        tabula = _sample_tabula_structure()
        tabula = pd.concat(
            [
                tabula,
                pd.DataFrame(
                    [
                        dict(
                            building_type="standard",
                            element_name="Balcony",
                            construction_data="tabula_de_standard",
                            start_year=1900,
                            end_year=2025,
                            R=1.0,
                            C=1000.0,
                        )
                    ]
                ),
            ],
            ignore_index=True,
        )
        buildings = _sample_buildings(n=2)
        with self.assertRaises(ValueError):
            tabula_handling.calculate_rc_values_df(tabula, buildings, 1.0)


class HeatDemandSqlStructureTest(unittest.TestCase):
    def test_03_heat_demand_sql_preaggregates_weather_per_ts_metadata_id(self):
        sql = SQL_PATH.read_text(encoding="utf-8")
        # All original format placeholders must remain intact.
        for placeholder in (
            "{tool_name}",
            "{ags}",
            "{process_id}",
            "{output_schema}",
            "{input_schema}",
            "{opendata_schema}",
            "{temp_in}",
            "{heating_season}",
            "{start_time}",
            "{end_time}",
        ):
            self.assertIn(placeholder, sql, f"Missing SQL placeholder {placeholder}")

        # Must pre-aggregate openmeteo_ts_data by ts_metadata_id in a materialized CTE before joining to buildings.
        self.assertIn("WITH ", sql)
        self.assertIn("needed_ts AS MATERIALIZED", sql)
        self.assertIn("weather_agg AS MATERIALIZED", sql)
        self.assertIn("AS hdd_min", sql)
        self.assertIn("WHEN tb.resistance < 0 THEN min(wa.hdd_min)", sql)
        self.assertIn("GROUP BY ts.ts_metadata_id", sql)
        self.assertIn("ON CONFLICT (building_objectid)", sql)


if __name__ == "__main__":
    unittest.main()
