"""Build a urbs-compatible JSON input file for a single municipality from InfDB.

The site is resolved automatically from the ``AGS`` environment variable:
- Name and coordinates (lat/lon) come from BKG open municipality data
  (``opendata.bkg_vg5000_gem``).
- The only commodity is heat demand ("Heat"), whose hourly timeseries is the
  sum of the heating load of all buildings in the municipality, aggregated
  from the InfDB heating-load results written by the ro-heat tool.

No processes or storages are added - the resulting JSON only contains the
exogenous heat demand of the site, ready to be extended with supply
technologies in a urbs model.
"""

from __future__ import annotations

import json
import os
import unicodedata
from typing import Any

import pandas as pd
from sqlalchemy import text

# German characters have no direct ASCII equivalent, so they are transliterated
# the way they would be written out in German (ä -> ae, ß -> ss, ...) instead of
# just being stripped.
GERMAN_CHAR_MAP = {
    "ä": "ae",
    "ö": "oe",
    "ü": "ue",
    "Ä": "Ae",
    "Ö": "Oe",
    "Ü": "Ue",
    "ß": "ss",
}


def _quote_ident(identifier: str) -> str:
    """Safely double-quote a PostgreSQL identifier and reject bind-parameter syntax."""
    if not identifier or not isinstance(identifier, str):
        raise ValueError("PostgreSQL identifier must be a non-empty string.")
    if ":" in identifier:
        raise ValueError(f"PostgreSQL identifier must not contain ':': {identifier!r}")
    return '"' + identifier.replace('"', '""') + '"'


def _to_utc_timestamp(value: str) -> pd.Timestamp:
    """Parse a period boundary string into an explicit UTC-aware pandas Timestamp."""
    ts = pd.Timestamp(value)
    if ts.tzinfo is None:
        return ts.tz_localize("UTC")
    return ts.tz_convert("UTC")


def _to_english_name(name: str) -> str:
    """Transliterate a (German) place name into plain ASCII characters."""
    transliterated = "".join(GERMAN_CHAR_MAP.get(char, char) for char in name)
    normalized = unicodedata.normalize("NFKD", transliterated)
    return normalized.encode("ascii", "ignore").decode("ascii").strip()


def get_site_location(infdb: Any, ags: str) -> dict[str, Any]:
    """Resolve the ASCII site name and WGS84 lat/lon of a municipality from BKG data."""
    log = infdb.get_logger()
    toolname = infdb.get_toolname()

    cfg = infdb.get_config_value([toolname, "data", "input", "municipality"])
    q_schema = _quote_ident(str(cfg["schema"]))
    q_table = _quote_ident(str(cfg["table"]))
    q_ags_col = _quote_ident(str(cfg["ags-column"]))
    q_name_col = _quote_ident(str(cfg["name-column"]))
    q_geom_col = _quote_ident(str(cfg["geom-column"]))
    wgs84_epsg = int(cfg["wgs84-epsg"])

    sql = text(f"""
        SELECT
            {q_name_col} AS name,
            ST_Y(ST_Transform(ST_Centroid({q_geom_col}), :wgs84_epsg)) AS lat,
            ST_X(ST_Transform(ST_Centroid({q_geom_col}), :wgs84_epsg)) AS lon
        FROM {q_schema}.{q_table}
        WHERE {q_ags_col} = :ags
    """)

    with infdb.connect() as client:
        engine = client.get_db_engine()
        try:
            municipality = pd.read_sql(
                sql,
                engine,
                params={"wgs84_epsg": wgs84_epsg, "ags": ags},
            )
        finally:
            engine.dispose()

    if municipality.empty:
        raise ValueError(f"No municipality found in {cfg['schema']}.{cfg['table']} for AGS '{ags}'")

    row = municipality.iloc[0]
    site_name = _to_english_name(str(row["name"]))
    log.info(
        "Resolved site '%s' (originally '%s') for AGS %s: lat=%s, lon=%s",
        site_name,
        row["name"],
        ags,
        row["lat"],
        row["lon"],
    )

    return {"name": site_name, "lat": float(row["lat"]), "lon": float(row["lon"])}


def _align_hourly_timeseries(
    heating_load: pd.DataFrame,
    period_start: str | pd.Timestamp,
    period_end: str | pd.Timestamp,
    *,
    fill_missing_hours: float | None = None,
) -> list[float]:
    """Reindex aggregated hourly heat load onto the complete expected UTC hourly grid.

    Prevents missing hours in the database from silently shifting subsequent urbs
    timesteps. Raises ValueError if any expected hour is missing unless
    ``fill_missing_hours`` is explicitly provided.
    """
    start_ts = period_start if isinstance(period_start, pd.Timestamp) else _to_utc_timestamp(period_start)
    end_ts = period_end if isinstance(period_end, pd.Timestamp) else _to_utc_timestamp(period_end)

    expected_index = pd.date_range(start=start_ts, end=end_ts, freq="1h", inclusive="left")
    if len(expected_index) == 0:
        raise ValueError(f"Empty period range: start={period_start!r}, end={period_end!r}")

    series = pd.Series(
        heating_load["heating_load[MW]"].astype(float).to_numpy(),
        index=pd.to_datetime(heating_load["time"], utc=True),
    )
    if series.index.has_duplicates:
        raise ValueError("Duplicate timestamps encountered in aggregated heat demand timeseries.")

    aligned = series.reindex(expected_index)
    missing_mask = aligned.isna()
    if missing_mask.any():
        missing_count = int(missing_mask.sum())
        if fill_missing_hours is None:
            first_missing = expected_index[missing_mask][0].isoformat()
            raise ValueError(
                f"Incomplete heat demand timeseries: {missing_count} of {len(expected_index)} "
                f"expected hours are missing (first missing: {first_missing})."
            )
        aligned = aligned.fillna(float(fill_missing_hours))

    # urbs expects an initial timestep (t=0) in addition to the hourly values
    return [0.0] + aligned.astype(float).tolist()


def get_heat_demand(infdb: Any, ags: str) -> list[float]:
    """Aggregate the hourly heating load (in MW) of all buildings in a municipality."""
    log = infdb.get_logger()
    toolname = infdb.get_toolname()

    heat_cfg = infdb.get_config_value([toolname, "data", "input", "heat-demand"])
    buildings_cfg = infdb.get_config_value([toolname, "data", "input", "buildings"])
    period_cfg = infdb.get_config_value([toolname, "data", "period"])

    unit_divisor = float(heat_cfg["unit-divisor"])
    if unit_divisor <= 0:
        raise ValueError(f"unit-divisor must be > 0, got {unit_divisor}")

    start_ts = _to_utc_timestamp(str(period_cfg["start"]))
    end_ts = _to_utc_timestamp(str(period_cfg["end"]))

    q_heat_schema = _quote_ident(str(heat_cfg["schema"]))
    q_heat_data = _quote_ident(str(heat_cfg["data-table"]))
    q_heat_meta = _quote_ident(str(heat_cfg["metadata-table"]))
    q_bld_schema = _quote_ident(str(buildings_cfg["schema"]))
    q_bld_table = _quote_ident(str(buildings_cfg["table"]))
    q_bld_id = _quote_ident(str(buildings_cfg["id-column"]))
    q_gem_col = _quote_ident(str(buildings_cfg["gemeindeschluessel-column"]))

    sql = text(f"""
        SELECT
            ts.time,
            SUM(ts.value) / :unit_divisor AS "heating_load[MW]"
        FROM {q_heat_schema}.{q_heat_data} AS ts
        JOIN {q_heat_schema}.{q_heat_meta} AS meta
            ON ts.ts_metadata_id = meta.id
        JOIN {q_bld_schema}.{q_bld_table} AS b
            ON meta.objectid = b.{q_bld_id}
        WHERE
            meta.name = :heat_series_name
            AND b.{q_gem_col} = :ags
            AND ts.time >= CAST(:period_start AS TIMESTAMPTZ)
            AND ts.time <  CAST(:period_end AS TIMESTAMPTZ)
        GROUP BY
            ts.time
        ORDER BY
            ts.time
    """)

    with infdb.connect() as client:
        engine = client.get_db_engine()
        try:
            heating_load = pd.read_sql(
                sql,
                engine,
                params={
                    "unit_divisor": unit_divisor,
                    "heat_series_name": str(heat_cfg["series-name"]),
                    "ags": ags,
                    "period_start": start_ts.isoformat(),
                    "period_end": end_ts.isoformat(),
                },
            )
        finally:
            engine.dispose()

    if heating_load.empty:
        raise ValueError(
            f"No heat demand timeseries found for AGS '{ags}' in {heat_cfg['schema']}.{heat_cfg['data-table']}"
        )

    fill_missing = period_cfg.get("fill-missing-hours")
    demand = _align_hourly_timeseries(
        heating_load,
        start_ts,
        end_ts,
        fill_missing_hours=fill_missing,
    )
    log.info("Aggregated heat demand for AGS %s: %d hourly values", ags, len(demand) - 1)
    return demand


def build_urbs_input(infdb: Any) -> dict[str, Any]:
    """Build the full urbs JSON input dict for the site given by the AGS env variable."""
    toolname = infdb.get_toolname()
    ags = infdb.get_env_variable("AGS")

    location = get_site_location(infdb, ags)
    demand = get_heat_demand(infdb, ags)

    global_cfg = infdb.get_config_value([toolname, "urbs", "global"])
    site_cfg = infdb.get_config_value([toolname, "urbs", "site"])
    commodity_cfg = infdb.get_config_value([toolname, "urbs", "commodity"])

    return {
        "c_timesteps": len(demand),
        "global": global_cfg,
        "site": {
            location["name"]: {
                "area": site_cfg["area"],
                "lat": location["lat"],
                "lon": location["lon"],
                "commodity": {
                    commodity_cfg["name"]: {
                        "Type": commodity_cfg["type"],
                        "demand": demand,
                        "unitR": commodity_cfg["unitR"],
                        "unitC": commodity_cfg["unitC"],
                    }
                },
                "process": {},
            }
        },
    }


def write_urbs_input(infdb: Any, urbs_input: dict[str, Any]) -> str:
    """Write the urbs JSON input dict to the configured output file."""
    toolname = infdb.get_toolname()
    output_cfg = infdb.get_config_value([toolname, "data", "output"])
    output_path = os.path.join(output_cfg["path"], output_cfg["file"])

    parent_dir = os.path.dirname(output_path)
    if parent_dir:
        os.makedirs(parent_dir, exist_ok=True)
    with open(output_path, "w", encoding="utf-8") as file:
        json.dump(urbs_input, file)

    return output_path


def generate_urbs_input(infdb: Any) -> str:
    """Generate the urbs JSON input file for the site given by the AGS env variable."""
    log = infdb.get_logger()

    log.info("Building urbs JSON input ...")
    urbs_input = build_urbs_input(infdb)

    output_path = write_urbs_input(infdb, urbs_input)
    log.info("Wrote urbs JSON input to '%s'", output_path)

    return output_path
