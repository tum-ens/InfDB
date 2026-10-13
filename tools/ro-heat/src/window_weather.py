"""Assemble EnTiSe weather at one Open-Meteo location per building mapping."""

import numpy as np
import pandas as pd

WEATHER_COLUMNS = {
    "measurement:temperature_2m": "air_temperature[C]",
    "measurement:shortwave_radiation_instant": "global_horizontal_irradiance[W m-2]",
    "measurement:diffuse_radiation_instant": "diffuse_horizontal_irradiance[W m-2]",
    "measurement:direct_normal_irradiance_instant": "direct_normal_irradiance[W m-2]",
}


def prepare_weather(rows, mapping, building_ids, start, end):
    """Require complete hourly UTC weather; never interpolate solar inputs.

    weather_id is the metadata ID already referenced by bld2ts. The query loads
    temperature and irradiance siblings from that metadata record's grid_id,
    even when bld2ts happens to reference another variable at that location.
    """
    selected = (
        mapping[mapping["bld_objectid"].isin(building_ids)][["bld_objectid", "ts_metadata_id"]]
        .drop_duplicates()
        .rename(columns={"bld_objectid": "id", "ts_metadata_id": "weather"})
    )
    if selected["id"].duplicated().any() or selected["weather"].isna().any():
        raise ValueError("Window weather requires one unambiguous bld2ts mapping per building")
    if set(selected["id"]) != set(building_ids):
        raise ValueError("Missing bld2ts mapping for window weather")

    expected = pd.date_range(start, end, freq="h", inclusive="left", tz="UTC")
    if len(expected) < 2:
        raise ValueError("Window weather requires at least two hourly timesteps")
    data = {}
    locations = []
    for weather_id in selected["weather"].unique():
        group = rows[rows["weather_id"] == weather_id].copy()
        coords = group[["latitude", "longitude"]].drop_duplicates()
        if len(coords) != 1 or not np.isfinite(coords.to_numpy(dtype=float)).all():
            raise ValueError(f"Missing or inconsistent coordinates for weather {weather_id}")
        latitude, longitude = coords.iloc[0]
        if not -90 <= latitude <= 90 or not -180 <= longitude <= 180:
            raise ValueError(f"Invalid coordinates for weather {weather_id}")
        group = group[group["variable"].isin(WEATHER_COLUMNS)]
        group["datetime"] = pd.to_datetime(group["time"], utc=True)
        if group.duplicated(["datetime", "variable"]).any():
            raise ValueError(f"Duplicate window weather samples for weather {weather_id}")
        weather = group.pivot(index="datetime", columns="variable", values="value")
        weather = weather.reindex(index=expected, columns=list(WEATHER_COLUMNS)).astype(float)
        if not np.isfinite(weather.to_numpy()).all():
            raise ValueError(f"Missing or non-finite window weather samples for weather {weather_id}")
        if (weather.iloc[:, 1:] < 0).any().any():
            raise ValueError(f"Negative irradiance for weather {weather_id}")
        weather = weather.rename(columns=WEATHER_COLUMNS).rename_axis("datetime").reset_index()
        weather.columns.name = None
        data[weather_id] = weather
        locations.append([weather_id, latitude, longitude])

    location_frame = pd.DataFrame(locations, columns=["weather", "latitude[degree]", "longitude[degree]"])
    objects = selected.merge(location_frame, on="weather", validate="many_to_one")
    return objects, data
