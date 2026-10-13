from typing import Any, cast

import numpy as np
from pandas import DataFrame, Series

from . import eureca_code


def create_tabula_structure(tabula_rows: DataFrame, *, specific_heat_unit: str = "kJ") -> DataFrame:
    """Build EUReCA constructions from TABULA material layers.

    Column names and units follow the TABULA/TEASER format
    (see https://github.com/RWTH-EBC/TEASER/blob/main/teaser/logic/buildingobjects/buildingphysics/material.py)
    and are converted to the units expected by ``eureca_code.Material``:

    ==============  ===========  ===============  ===========  ==========
    TABULA column   TABULA unit  EUReCA argument  EUReCA unit  Conversion
    ==============  ===========  ===============  ===========  ==========
    material_name   -            name             -            none
    thickness       m            thick            m            none
    thermal_conduc  W/(m K)      cond             W/(m K)      none
    heat_capac      kJ/(kg K)    spec_heat        J/(kg K)     x 1000
    density         kg/m3        dens             kg/m3        none
    ==============  ===========  ===============  ===========  ==========

    Procedure:
        1. Sort layers from outside to inside (descending layer_index) as EUReCA requires.
        2. Create an EUReCA Material per layer, converting heat_capac to J/(kg K).
        3. Group layers by building_type, element_name, construction_data, start_year and end_year into one material
           list per construction.
        4. Create an EUReCA Construction per group, mapping the TABULA element name to the EUReCA construction type.
        5. Extract R and C per construction (missing Cs are set to 0).

    Args:
        tabula_rows: One row per material layer with the material columns from the table above plus layer_index,
            building_type, element_name, construction_data, start_year and end_year. Sorted and extended with a
            ``materials`` column in place.
        specific_heat_unit: Input heat_capac unit, kJ/(kg K) by default or J/(kg K) for SI inputs.

    Returns:
        One row per construction with the grouping columns, ``materials`` (list of EUReCA Materials, outside to
        inside), ``R`` (thermal resistance in m2 K/W) and ``C`` (heat capacity k_int in J/(m2 K)).

    Raises:
        ValueError: If specific_heat_unit is neither J nor kJ.
        KeyError: If element_name is not one of GroundFloor, OuterWall, Rooftop, Ceiling, Floor, InnerWall, Window.
    """
    if specific_heat_unit not in ["J", "kJ"]:
        raise ValueError("specific_heat_unit must be J or kJ")
    specific_heat_factor = 1000.0 if specific_heat_unit == "kJ" else 1.0

    def _as_str(value: Any) -> str:
        return cast(str, value)

    def _as_float(value: Any) -> float:
        return float(value)

    # Explicitly sort by layer_index according to EUReCA specification
    # EUReCA requires Materials sorted from outside (highest layer_index) to inside (lowest layer_index)
    tabula_rows = tabula_rows.sort_values("layer_index", ascending=False)

    materials = [
        eureca_code.Material(
            _as_str(row.material_name),
            _as_float(row.thickness),
            _as_float(row.thermal_conduc),
            _as_float(row.heat_capac) * specific_heat_factor,
            _as_float(row.density),
        )
        for row in tabula_rows.itertuples(index=False)
    ]
    tabula_rows["materials"] = Series(materials, index=tabula_rows.index, dtype="object")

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
    constructions["C"] = constructions["C"].fillna(0.0)

    return constructions


def calculate_rc_values(tabula: DataFrame, row: Series, area_ratio: float = 1.0) -> tuple[float, float]:
    """Return building resistance in K/W and capacitance in J/K."""
    overall_r = 0.0
    overall_c = 0.0
    components = tabula["element_name"].unique()
    for component in components:
        component_tabula = tabula[tabula.element_name == component]
        match = resolve_construction(component_tabula, component, row)

        if component in ["Ceiling", "Floor"]:
            area = row["floor_area"] * max(row["floor_number"] - 1, 1)
        elif component == "InnerWall":
            area = row["floor_area"] * max(row["floor_number"] - 1, 1) * 2.5
            area += row.get("shared_wall_area", 0.0)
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

        # Only "OuterWall", "GroundFloor", "Rooftop", "Window" contribute to R value
        if component in ["OuterWall", "GroundFloor", "Rooftop", "Window"]:
            overall_r = overall_r + (area * area_ratio / match["R"])
        overall_c = overall_c + (match["C"] * area * area_ratio)

    return 1 / overall_r, overall_c


def resolve_construction(tabula: DataFrame, component: str, row: Series) -> Series:
    # Get the corresponding refurbishment year
    # 'GroundFloor', 'Ceiling', 'Floor', 'InnerWall' are not refurbished, therefore, refurb_year = construction_year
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

    # 'Ceiling', 'Floor', 'InnerWall' are not building type-specific and have no refurbishment options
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
