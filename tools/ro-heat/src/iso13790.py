"""Estimate ISO 13790:2008's single-zone 5R1C parameters from TABULA elements."""

import math

from pandas import DataFrame, Series

from .tabula_handling import resolve_construction


def calculate_parameters(
    tabula: DataFrame,
    row: Series,
    area_ratio: float = 1.0,
    air_change_rate: float = 0.5,
    *,
    ground_temperature_factor: float = 0.5,
) -> dict[str, float]:
    """Use R in m² K/W, internal areal C in J/(m² K), geometry in m²/m³.

    Interior partitions are estimated as 2.5 times the heated floor area
    (both exposed faces combined). Ceiling and floor each represent one face
    of the storey slabs, which do not exist in a single-storey building.
    Ground transmission uses a constant temperature reduction factor b_tr
    (TABULA soil-contact default: 0.5); ground surface area and mass stay intact.
    """
    building_id = row["building_objectid"]

    def checked(value: float, name: str, *, positive: bool = False) -> float:
        value = float(value)
        if not math.isfinite(value) or value < 0 or (positive and value == 0):
            raise ValueError(f"Building {building_id}: invalid {name}: {value}")
        return value

    area_ratio = checked(area_ratio, "Heated_Area_Ratio", positive=True)
    if area_ratio > 1:
        raise ValueError(f"Building {building_id}: Heated_Area_Ratio must not exceed 1")
    air_change_rate = checked(air_change_rate, "air_change_rate", positive=True)
    ground_temperature_factor = checked(ground_temperature_factor, "ground_temperature_factor")
    if ground_temperature_factor > 1:
        raise ValueError(f"Building {building_id}: ground_temperature_factor must not exceed 1")
    footprint = checked(row["floor_area"], "floor_area", positive=True)
    floors = checked(row["floor_number"], "floor_number", positive=True)
    if floors < 1 or not floors.is_integer():
        raise ValueError(f"Building {building_id}: floor_number must be a positive integer")
    volume = checked(row["volume"], "volume", positive=True) * area_ratio
    floor_area = footprint * floors * area_ratio
    slab_area = footprint * (floors - 1) * area_ratio
    areas = {
        "OuterWall": checked(row["wall_area"], "wall_area") * area_ratio,
        "Rooftop": checked(row["roof_area"], "roof_area") * area_ratio,
        "GroundFloor": footprint * area_ratio,
        "Window": checked(row["window_area"], "window_area") * area_ratio,
        "Ceiling": slab_area,
        "Floor": slab_area,
        "InnerWall": 2.5 * floor_area,
    }

    h_tr_w = 0.0
    h_tr_op = 0.0
    c_m = 0.0
    mass_area_denominator = 0.0
    for component, area in areas.items():
        if area == 0:
            continue
        match = resolve_construction(tabula[tabula.element_name == component], component, row)
        if component in ["OuterWall", "Rooftop", "GroundFloor", "Window"]:
            resistance = checked(match["R"], f"{component} R", positive=True)
            if component == "Window":
                h_tr_w = area / resistance
            else:
                # R contains material/surface resistance, not the ground boundary.
                factor = ground_temperature_factor if component == "GroundFloor" else 1.0
                h_tr_op += factor * area / resistance
        # ISO 13790 (66): only opaque surfaces in contact with the zone store heat.
        if component != "Window":
            kappa = checked(match["C"], f"{component} C")
            c_m += kappa * area
            mass_area_denominator += kappa**2 * area

    checked(c_m, "C_m", positive=True)
    # ISO 13790 (65), (64), (63): preserve the opaque steady-state conductance.
    a_m = c_m**2 / mass_area_denominator
    h_tr_ms = 9.1 * a_m
    if not 0 < h_tr_op < h_tr_ms:
        raise ValueError(f"Building {building_id}: 5R1C requires 0 < H_tr_op < H_tr_ms")
    # Total exposed area, including both faces of the estimated interior surfaces.
    a_t = sum(areas.values())
    return {
        "H_tr_w": h_tr_w,
        "H_tr_em": 1.0 / (1.0 / h_tr_op - 1.0 / h_tr_ms),
        "H_tr_ms": h_tr_ms,
        "H_tr_is": 3.45 * a_t,
        "H_ve": 0.33 * air_change_rate * volume,
        "C_m": c_m,
        "A_m": a_m,
        "A_t": a_t,
    }


def to_entise_input(parameters: DataFrame) -> DataFrame:
    """Map standard symbols to EnTiSe's 5R1C object keys, including units."""
    return parameters.rename(
        columns={
            "building_objectid": "id",
            "H_tr_w": "H_tr_w[W K-1]",
            "H_tr_em": "H_tr_em[W K-1]",
            "H_tr_ms": "H_tr_ms[W K-1]",
            "H_tr_is": "H_tr_is[W K-1]",
            "H_ve": "H_ve[W K-1]",
            "C_m": "C_m[J K-1]",
            "A_m": "area_m[m2]",
            "A_t": "area_tot[m2]",
        }
    )
