"""Heating season from the ro-heat config (#156): heating only between two annual MM-DD dates.

Both boundary days count as whole heating days; a start after the end wraps over New Year
(e.g. 10-01 to 04-30). Calendar days are taken in UTC, in Python and in SQL alike.
Without ``heating_season_start`` and ``heating_season_end`` in the config, heating runs all year.
"""

import re
from typing import Any

import numpy as np
import pandas as pd

HEATING_LOAD = "heating:load[W]"
HEATING_DEMAND = "heating:demand[Wh]"
HEATING_LOAD_MAX = "heating:load_max[W]"

_MONTH_DAY = re.compile(r"(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01])")

Season = tuple[int, int] | None


def parse_season(start: Any, end: Any) -> Season:
    """Return the season as (start, end) in MMDD form, or None if neither date is configured."""
    if start is None and end is None:
        return None
    bounds = []
    for value in (start, end):
        if not isinstance(value, str) or not _MONTH_DAY.fullmatch(value):
            raise ValueError(f"heating_season_start and heating_season_end must both be MM-DD strings, got {value!r}")
        bounds.append(int(value.replace("-", "")))
    return bounds[0], bounds[1]


def in_season(timestamps: Any, season: Season) -> np.ndarray:
    """Boolean array: True where heating is allowed."""
    index = pd.DatetimeIndex(timestamps)
    if season is None:
        return np.ones(len(index), dtype=bool)
    if index.tz is not None:
        index = index.tz_convert("UTC")
    start, end = season
    day = index.month * 100 + index.day
    allowed = (day >= start) & (day <= end) if start <= end else (day >= start) | (day <= end)
    return np.asarray(allowed, dtype=bool)


def sql_condition(season: Season, column: str) -> str:
    """SQL predicate matching ``in_season`` for a timestamptz column ("TRUE" without season)."""
    if season is None:
        return "TRUE"
    utc = f"({column} AT TIME ZONE 'UTC')"
    day = f"(EXTRACT(MONTH FROM {utc}) * 100 + EXTRACT(DAY FROM {utc}))"
    start, end = season
    return f"({day} >= {start} {'AND' if start <= end else 'OR'} {day} <= {end})"


def mask_heating(result: dict, season: Season) -> dict:
    """Zero the heating load of one EnTiSe result outside the season and recompute its heating summary.

    The simulation itself is unchanged (indoor temperature and cooling stay as computed): EnTiSe's 1R0C and
    1R1C methods only accept a constant heating power limit per building.
    """
    if season is None:
        return result
    for frame in result["timeseries"].values():
        if HEATING_LOAD not in frame:
            continue
        frame.loc[~in_season(frame.index, season), HEATING_LOAD] = 0
        load = frame[HEATING_LOAD]
        hours = (frame.index[1] - frame.index[0]) / pd.Timedelta(hours=1) if len(frame) > 1 else 1.0
        result["summary"][HEATING_DEMAND] = int(round(load.sum() * hours))
        result["summary"][HEATING_LOAD_MAX] = int(load.max()) if len(load) else 0
    return result
