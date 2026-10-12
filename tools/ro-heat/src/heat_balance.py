"""Optional constant ventilation losses and sensible internal gains."""

from math import isfinite


def is_heat_balance_enabled(config=None):
    """Validate both switches and report whether coefficients are needed."""
    config = config or {}
    switches = [config.get(term, {}).get("enabled", False)
                for term in ("ventilation", "internal_gains")]
    if any(not isinstance(value, bool) for value in switches):
        raise ValueError("Heat balance 'enabled' must be a boolean")
    return any(switches)


def calculate_heat_balance_coefficients(row, area_ratio, config=None):
    """Return H_ve [W/K] and internal gains [W], without changing envelope R/C.

    Reference area is approximated by footprint * storeys * heated fraction;
    heated air volume by footprint * total building height * heated fraction.
    The data contains neither a TABULA reference area nor a net heated volume.
    """
    config = config or {}
    ventilation = config.get("ventilation", {})
    internal_gains = config.get("internal_gains", {})

    if not is_heat_balance_enabled(config):
        return 0.0, 0.0

    def number(value, name, positive=False):
        try:
            value = float(value)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"Invalid {name} for building {row['building_objectid']}: {value}") from exc
        if not isfinite(value) or value < 0 or (positive and value == 0):
            raise ValueError(f"Invalid {name} for building {row['building_objectid']}: {value}")
        return value

    area_ratio = number(area_ratio, "Heated_Area_Ratio")
    if area_ratio > 1:
        raise ValueError("Heated_Area_Ratio must be between 0 and 1")
    footprint = number(row["floor_area"], "floor_area [m²]", positive=True)

    h_ve = 0.0
    if ventilation.get("enabled", False):
        height = number(row["height"], "height [m]", positive=True)
        air_changes = number(ventilation.get("air_changes_per_hour", 0.5), "air_changes_per_hour [1/h]")
        air_capacity = number(
            ventilation.get("air_heat_capacity_wh_per_m3_k", 0.33), "air_heat_capacity [Wh/(m³ K)]"
        )
        # Wh/(m³ K) * 1/h * m³ = W/K; no factor 3600 is needed.
        h_ve = air_capacity * air_changes * footprint * height * area_ratio

    gains = 0.0
    if internal_gains.get("enabled", False):
        storeys = number(row["floor_number"], "floor_number", positive=True)
        gains_per_area = number(internal_gains.get("watts_per_m2", 3.0), "internal gains [W/m²]")
        gains = gains_per_area * footprint * storeys * area_ratio

    return h_ve, gains
