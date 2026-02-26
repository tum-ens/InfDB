from typing import Any, cast

import numpy as np
from pandas import DataFrame, Series

from . import eureca_code


def create_tabula_structure(tabula_rows: DataFrame) -> DataFrame:
    def _as_str(value: Any) -> str:
        return cast(str, value)

    def _as_float(value: Any) -> float:
        return float(value)

    materials = [
        eureca_code.Material(
            _as_str(row.material_name),
            _as_float(row.thickness),
            _as_float(row.thermal_conduc),
            _as_float(row.heat_capac),
            _as_float(row.density),
        )
        for row in tabula_rows.itertuples(index=False)
    ]
    tabula_rows["materials"] = Series(materials, index=tabula_rows.index, dtype="object")

    # TODO: Explicitly sort by layer_index according to EUReCA specification
    constructions = (
        tabula_rows.groupby(["building_type", "element_name", "construction_data", "start_year", "end_year"])[
            "materials"
        ]
        .apply(list)
        .reset_index()
    )

    # Map tabula to EUReCA names
    tabula_eureca_element_name_mapping = {
        "GroundFloor": "GroundFloor",
        "OuterWall": "ExtWall",
        "Rooftop": "Roof",
        "Ceiling": "IntCeiling",
        "Floor": "IntFloor",
        "InnerWall": "IntWall",
        "Window": "Window",
    }

    # Create a EUReCA Constructions from the list of materials and assign the correct EUReCA type
    construction_objects = [
        eureca_code.Construction(
            name=f"B{row.construction_data}_{row.element_name}_{row.start_year}_{row.end_year}",
            materials_list=cast(list[Any], row.materials),
            construction_type=tabula_eureca_element_name_mapping[_as_str(row.element_name)],
        )
        for row in constructions.itertuples(index=False)
    ]

    # Extract construction R and C values
    constructions["R"] = Series(
        [obj.thermal_resistance for obj in construction_objects],
        index=constructions.index,
    )
    constructions["C"] = Series(
        [obj.k_int for obj in construction_objects],
        index=constructions.index,
    )
    constructions["k_est"] = Series(
        [obj.k_est for obj in construction_objects],
        index=constructions.index,
    )
    constructions["u_value"] = Series(
        [obj._u_value for obj in construction_objects],
        index=constructions.index,
    )
    constructions["C"] = constructions["C"].fillna(0.0)

    return constructions


def calculate_rc_values(tabula: DataFrame, row: Series, method: str) -> tuple[float, ...]:
    if method in ["1R0C", "1R1C"]:
        return calculate_rc_values_1r1c(row, tabula)
    elif method in ["5R1C"]:
        return calculate_rc_values_iso(row, tabula)
    raise ValueError(f"Method {method} not supported")


def calculate_rc_values_1r1c(row: Series, tabula: DataFrame) -> tuple[float, float]:
    overall_r = 0.0
    overall_c = 0.0
    components = tabula["element_name"].unique()
    for component in components:
        component_tabula = tabula[tabula.element_name == component]
        match = resolve_construction(component_tabula, component, row)

        area = get_component_area(component, row)

        # Only "OuterWall","GroundFloor", "Rooftop","Window" contribute to R value
        if component in ["OuterWall", "GroundFloor", "Rooftop", "Window"]:
            overall_r = overall_r + (area / match["R"])
        overall_c = overall_c + (match["C"] * area)

    return 1 / overall_r, overall_c


def calculate_rc_values_iso(row: Series, tabula: DataFrame) -> tuple[float, float, float, float, float, float, float]:
    Htr_w = 0.
    Cm = 0.
    DenAm = 0.
    Atot = 0.
    Htr_op = 0.

    components = tabula["element_name"].unique()
    for component in components:
        component_tabula = tabula[tabula.element_name == component]
        match = resolve_construction(component_tabula, component, row)
        area = get_component_area(component, row)

        if component == "Window":
            Htr_w += area * match.u_value
            # Windows should not contribute to Cm, therefore continue here
            # TODO: Check for a smarter way to do this
            # TODO: Is there an agreement mistake? EUReCA (wall surface contains windows), inf-db (wall surface and windows separately)
            continue

        if component == 'Floor':
            Cm += area * match.k_est
            DenAm += area * match.k_est ** 2
        else:
            Cm += area * match.C
            DenAm += area * match.C ** 2
        Atot += area

        if component in ["OuterWall", "GroundFloor", "Rooftop"]:
            Htr_op += area * match.u_value

    # Final calculation
    htr_ms = 9.1  # heat tranfer coeff. ISO 13790 [W/(m2 K)]
    h_is = 3.45  # heat tranfer coeff. ISO 13790 [W/(m2 K)
    Am = Cm ** 2 / DenAm
    Htr_ms = Am * htr_ms
    Htr_em = 1 / (1 / Htr_op - 1 / Htr_ms)
    Htr_is = h_is * Atot

    return Htr_is, Htr_ms, Htr_w, Htr_em, Cm, Am, Atot


def get_component_area(component, row: Series) -> float:
    if component in ["Ceiling", "Floor"]:
        area = row["floor_area"] * max(row["floor_number"] - 1, 1)
    elif component == "InnerWall":
        area = row["floor_area"] * max(row["floor_number"] - 1, 1) * 2.5
    elif component == "Rooftop":
        area = row["roof_area"]
    elif component == "OuterWall":
        area = row["wall_area"]
    elif component == "Window":
        area = row["window_area"]
    elif component == "GroundFloor":
        area = row["floor_area"]
    else:
        raise Exception(f"Unknown component: {component}")
    return area


def resolve_construction(tabula: DataFrame, component: str, row: Series) -> Series:
    # Get the corresponding refurbishment year
    # 'GroundFloor', 'Ceiling', 'Floor', 'InnerWall' are not refurbished, therefore,  refurb_year = construction_year
    if component in ["GroundFloor", "Ceiling", "Floor", "InnerWall"]:
        refurb_year = row["construction_year"]
    elif component == "Rooftop":
        refurb_year = row["rooftop"]
    elif component == "OuterWall":
        refurb_year = row["outer_wall"]
    elif component == "Window":
        refurb_year = row["window"]
    else:
        raise ValueError(f"Unknown construction type: {component}")

    # 'Ceiling', 'Floor', 'InnerWall' are not building type specific and have no refurbishment options
    if component in ["Ceiling", "Floor", "InnerWall"]:
        building_type = "standard"
        construction_string = "tabula_de_standard"
    # For all other components check if refurb_year == construction year and build the corresponding string
    else:
        building_type = row["building_type"]
        if refurb_year == row["construction_year"]:
            construction_string = f"tabula_de_standard_1_{building_type}"
        else:
            construction_string = f"tabula_de_retrofit_1_{building_type}"

    candidates = tabula[(tabula.building_type == building_type) & (tabula.construction_data == construction_string)]

    if candidates.empty:
        raise ValueError(f"No TABULA construction found for row: {row}")

    # Check for direct match, i.e., refurb year in TABULA interval
    match = candidates[(candidates.start_year <= refurb_year) & (candidates.end_year >= refurb_year)]

    # If there's no direct match, fall back to closest
    if match.empty:
        dist = np.where(
            refurb_year < candidates.start_year.to_numpy(),
            candidates.start_year.to_numpy() - refurb_year,
            refurb_year - candidates.end_year.to_numpy(),
        )

        # argmin = index of closest range
        i = np.lexsort((candidates.start_year.to_numpy(), dist))[0]
        match = candidates.iloc[i]
    else:
        # Convert DataFrame to Series for equal return types
        match = match.iloc[0]

    return match
