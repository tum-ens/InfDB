"""Optional LoD2 shared-wall detection and RC surface-area allocation."""

import math
import re

from pandas import DataFrame


def get_query_parameters(config: dict, ags: str) -> dict | None:
    enabled = config.get("enabled", False)
    if not isinstance(enabled, bool):
        raise ValueError("shared_walls.enabled must be a boolean")
    if not enabled:
        return None

    schema = config.get("surface_schema", "opendata")
    if not isinstance(schema, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", schema):
        raise ValueError("shared_walls.surface_schema must be a SQL schema identifier")

    parameters: dict = {"ags": ags, "surface_schema": schema}
    neighbor_ids = config.get("adiabatic_neighbor_ids", [])
    if not isinstance(neighbor_ids, list) or any(
        not isinstance(value, str) or not re.fullmatch(r"[\w.:-]+", value) for value in neighbor_ids
    ):
        raise ValueError(
            "shared_walls.adiabatic_neighbor_ids must be a list of building identifiers (letters/digits/_.:-)"
        )
    # Only operator-confirmed equal-temperature neighbors may lose transmission.
    # The identifier whitelist excludes quotes/backslashes and SQL operators.
    parameters["adiabatic_neighbor_ids"] = ", ".join(f"'{value}'" for value in neighbor_ids) or "NULL"
    for name, default in [("distance_tolerance", 0.05), ("angle_tolerance_degrees", 1.0), ("min_overlap_area", 0.1)]:
        value = float(config.get(name, default))
        if not math.isfinite(value) or value < 0:
            raise ValueError(f"shared_walls.{name} must be finite and non-negative")
        parameters[name] = value
    if parameters["angle_tolerance_degrees"] >= 90:
        raise ValueError("shared_walls.angle_tolerance_degrees must be less than 90")
    return parameters


def apply_shared_walls(buildings: DataFrame, wall_flags: DataFrame) -> DataFrame:
    """Move actual shared contact areas from the facade to InnerWall.

    Window and opaque facade areas retain their original proportions on the
    remaining exposed facade. The legacy query/model is untouched when disabled.
    """
    shared_area = wall_flags.loc[wall_flags["is_shared"].astype(bool)].groupby("building_objectid")["shared_area"].sum()
    buildings = buildings.copy()
    facade_area = buildings["wall_area"] + buildings["window_area"]
    buildings["shared_wall_area"] = (
        buildings["building_objectid"].map(shared_area).fillna(0.0).clip(lower=0.0, upper=facade_area.clip(lower=0.0))
    )
    # Only change affected buildings; a no-overlap run retains the original areas.
    affected = buildings["shared_wall_area"] > 0
    exposed_area = facade_area[affected] - buildings.loc[affected, "shared_wall_area"]
    window_fraction = (buildings.loc[affected, "window_area"] / facade_area[affected]).clip(lower=0.0, upper=1.0)
    buildings.loc[affected, "window_area"] = exposed_area * window_fraction
    buildings.loc[affected, "wall_area"] = exposed_area * (1.0 - window_fraction)
    return buildings
