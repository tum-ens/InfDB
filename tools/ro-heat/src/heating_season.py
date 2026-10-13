"""Shared heating-season mask for hourly weather data and heating results."""

import math
import re
from datetime import datetime

import pandas as pd


def _month_day(value):
    if not isinstance(value, str) or not re.fullmatch(r"\d{2}-\d{2}", value):
        raise ValueError("Heating-season dates must use MM-DD")
    # A leap year permits February 29 as an annual boundary.
    date = datetime.strptime(f"2000-{value}", "%Y-%m-%d")
    return date.month * 100 + date.day


def get_heating_mask(timestamps, temperatures, config=None):
    """Return allowed heating hours; date boundaries include both whole days.

    Temperature mode uses the mean of the available samples of each calendar
    day, in the weather timestamps' timezone. Heating is allowed strictly below
    the limit. Call separately for each weather series.
    """
    config = config or {}
    mode = config.get("mode", "disabled")
    index = pd.DatetimeIndex(timestamps)
    if mode == "disabled":
        return pd.Series(True, index=index)
    if index.hasnans:
        raise ValueError("Heating-season timestamps must not be missing")
    if mode == "date_window":
        start = _month_day(config.get("start", "10-01"))
        end = _month_day(config.get("end", "04-30"))
        dates = index.month * 100 + index.day
        if start <= end:
            allowed = (dates >= start) & (dates <= end)
        else:
            allowed = (dates >= start) | (dates <= end)
        return pd.Series(allowed, index=index)
    if mode == "temperature":
        limit = float(config.get("limit_temperature", 15.0))
        values = pd.Series(temperatures, dtype=float).to_numpy()
        if not math.isfinite(limit) or not pd.Series(values).map(math.isfinite).all():
            raise ValueError("Heating-season temperatures and limit must be finite")
        daily_mean = pd.Series(values, index=index).groupby(index.normalize()).transform("mean")
        return daily_mean < limit
    raise ValueError("Heating-season mode must be disabled, date_window or temperature")


def get_heating_masks(weather, config):
    """Build the one mask consumed by SQL and EnTiSe, per weather series/hour."""
    get_heating_mask([], [], config)  # Validate config even when weather is empty.
    masks = []
    for metadata_id, series in weather.groupby("ts_metadata_id"):
        allowed = get_heating_mask(series.index, series["value"], config)
        masks.append(
            pd.DataFrame(
                {
                    "time": allowed.index,
                    "ts_metadata_id": metadata_id,
                    "heating_enabled": allowed.to_numpy(),
                }
            )
        )
    if not masks:
        return pd.DataFrame(
            {
                "time": pd.Series(dtype="datetime64[ns]"),
                "ts_metadata_id": pd.Series(dtype="int64"),
                "heating_enabled": pd.Series(dtype=bool),
            }
        )
    result = pd.concat(masks, ignore_index=True)
    if result.duplicated(["time", "ts_metadata_id"]).any():
        raise ValueError("Heating-season weather must have unique series/timestamp pairs")
    return result


def mask_heating_result(timeseries, summary, allowed):
    """Mask only heating, then update its hourly Wh sum and W peak in place."""
    timestamps = timeseries["datetime"] if "datetime" in timeseries else timeseries.index
    aligned = allowed.reindex(pd.DatetimeIndex(timestamps))
    if aligned.isna().any():
        raise ValueError("Heating result has timestamps without a weather mask")
    timeseries.loc[~aligned.to_numpy(), "heating:load[W]"] = 0.0
    load = timeseries["heating:load[W]"]
    summary["heating:demand[Wh]"] = load.sum()
    summary["heating:load_max[W]"] = load.max() if len(load) else 0.0
