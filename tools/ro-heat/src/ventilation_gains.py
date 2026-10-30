"""Ventilation and internal gains for the EnTiSe input after TABULA / DIN EN 12831 (#158)."""

from pandas import DataFrame

AIR_HEAT_CAPACITY = 0.34  # Wh/(m3 K), volume-specific heat capacity of air
VENTILATION = "ventilation[W K-1]"
GAINS_INTERNAL = "gains_internal[W]"


def add_ventilation_and_gains(
    entise_input: DataFrame,
    buildings: DataFrame,
    air_change_rate: float | None,
    internal_gains: float | None,
) -> DataFrame:
    """Set ventilation and internal gains per building in ``entise_input`` (in place, matched on ``id``).

    - Ventilation heat transfer coefficient in W/K: 0.34 Wh/(m3 K) x air changes per hour x building volume
      (``height`` x ``floor_area``).
    - Constant internal gains in W: gains per m2 x reference floor area (``floor_number`` x ``floor_area``).

    ``air_change_rate`` None keeps the previous ventilation of 0 W/K; ``internal_gains`` None leaves internal gains
    to EnTiSe (none). Buildings without height or floor data get 0.

    Args:
        entise_input: EnTiSe objects with the building id in column ``id``.
        buildings: One row per building with ``building_objectid``, ``height``, ``floor_area`` and ``floor_number``.
        air_change_rate: Air changes per hour in 1/h.
        internal_gains: Internal gains in W per m2 of reference floor area.
    """
    geometry = buildings.set_index("building_objectid").reindex(entise_input["id"])
    if air_change_rate is None:
        entise_input[VENTILATION] = 0.0
    else:
        volume = geometry["height"] * geometry["floor_area"]
        entise_input[VENTILATION] = (AIR_HEAT_CAPACITY * air_change_rate * volume).fillna(0.0).to_numpy()
    if internal_gains is not None:
        reference_area = geometry["floor_number"] * geometry["floor_area"]
        entise_input[GAINS_INTERNAL] = (internal_gains * reference_area).fillna(0.0).to_numpy()
    return entise_input
