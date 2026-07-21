"""
Build a urbs-compatible JSON input file for a single municipality from InfDB.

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

import json
import os
import unicodedata
from typing import Any, Dict, List

# German characters have no direct ASCII equivalent, so they are transliterated
# the way they would be written out in German (ä -> ae, ß -> ss, ...) instead of
# just being stripped.
GERMAN_CHAR_MAP = {
    "ä": "ae", "ö": "oe", "ü": "ue",
    "Ä": "Ae", "Ö": "Oe", "Ü": "Ue",
    "ß": "ss",
}


def _to_english_name(name: str) -> str:
    """Transliterates a (German) place name into plain English/ASCII characters.

    Args:
        name: Original site/municipality name, e.g. as read from BKG open data.

    Returns:
        The name with umlauts/sharp-s spelled out and any other remaining
        accents stripped, containing only ASCII characters.
    """
    transliterated = "".join(GERMAN_CHAR_MAP.get(char, char) for char in name)
    normalized = unicodedata.normalize("NFKD", transliterated)
    return normalized.encode("ascii", "ignore").decode("ascii").strip()


def get_site_location(infdb, ags: str) -> Dict[str, Any]:
    """Resolves the English site name and WGS84 lat/lon of a municipality.

    Uses the open BKG municipality data stored in InfDB and filters it by the
    given AGS ("Amtlicher Gemeindeschluessel").

    Args:
        infdb: InfDB client instance.
        ags: Amtlicher Gemeindeschluessel identifying the municipality.

    Returns:
        A dict with keys "name" (English site name), "lat" and "lon".

    Raises:
        ValueError: If no municipality is found for the given AGS.
    """
    log = infdb.get_logger()
    toolname = infdb.get_toolname()

    cfg = infdb.get_config_value([toolname, "data", "input", "municipality"])
    format_params = {
        "schema": cfg["schema"],
        "table": cfg["table"],
        "ags_column": cfg["ags-column"],
        "name_column": cfg["name-column"],
        "geom_column": cfg["geom-column"],
        "wgs84_epsg": cfg["wgs84-epsg"],
        "ags": ags,
    }

    sql = """
        SELECT
            {name_column} AS name,
            ST_Y(ST_Transform(ST_Centroid({geom_column}), {wgs84_epsg})) AS lat,
            ST_X(ST_Transform(ST_Centroid({geom_column}), {wgs84_epsg})) AS lon
        FROM {schema}.{table}
        WHERE {ags_column} = '{ags}'
    """

    with infdb.connect() as client:
        municipality = client.get_pandas(sql, format_params=format_params)

    if municipality.empty:
        raise ValueError(f"No municipality found in {cfg['schema']}.{cfg['table']} for AGS '{ags}'")

    row = municipality.iloc[0]
    site_name = _to_english_name(str(row["name"]))
    log.info("Resolved site '%s' (originally '%s') for AGS %s: lat=%s, lon=%s", site_name, row["name"], ags, row["lat"], row["lon"])

    return {"name": site_name, "lat": float(row["lat"]), "lon": float(row["lon"])}


def get_heat_demand(infdb, ags: str) -> List[float]:
    """Aggregates the hourly heating load of all buildings of a municipality.

    Sums the InfDB heating-load timeseries (produced by the ro-heat tool)
    across all buildings belonging to the given AGS, over the configured
    period, and converts it from W to MW.

    Args:
        infdb: InfDB client instance.
        ags: Amtlicher Gemeindeschluessel identifying the municipality.

    Returns:
        The hourly heat demand in MW, prefixed with a leading 0.0 for the
        initial timestep (t=0), as expected by urbs.
    """
    log = infdb.get_logger()
    toolname = infdb.get_toolname()

    heat_cfg = infdb.get_config_value([toolname, "data", "input", "heat-demand"])
    buildings_cfg = infdb.get_config_value([toolname, "data", "input", "buildings"])
    period_cfg = infdb.get_config_value([toolname, "data", "period"])

    format_params = {
        "heat_schema": heat_cfg["schema"],
        "heat_data_table": heat_cfg["data-table"],
        "heat_metadata_table": heat_cfg["metadata-table"],
        "heat_series_name": heat_cfg["series-name"],
        "unit_divisor": heat_cfg["unit-divisor"],
        "buildings_schema": buildings_cfg["schema"],
        "buildings_table": buildings_cfg["table"],
        "buildings_id_column": buildings_cfg["id-column"],
        "gemeindeschluessel_column": buildings_cfg["gemeindeschluessel-column"],
        "period_start": period_cfg["start"],
        "period_end": period_cfg["end"],
        "ags": ags,
    }

    sql = """
        SELECT
            ts.time,
            SUM(ts.value)/{unit_divisor} AS "heating_load[MW]"
        FROM {heat_schema}.{heat_data_table} AS ts
        JOIN {heat_schema}.{heat_metadata_table} AS meta
            ON ts.ts_metadata_id = meta.id
        JOIN {buildings_schema}.{buildings_table} AS b
            ON meta.objectid = b.{buildings_id_column}
        WHERE
            meta.name = '{heat_series_name}'
            AND b.{gemeindeschluessel_column} LIKE '{ags}'
            AND ts.time >= TIMESTAMPTZ '{period_start}'
            AND ts.time <  TIMESTAMPTZ '{period_end}'
        GROUP BY
            ts.time
        ORDER BY
            ts.time
    """

    with infdb.connect() as client:
        heating_load = client.get_pandas(sql, format_params=format_params)

    if heating_load.empty:
        raise ValueError(f"No heat demand timeseries found for AGS '{ags}' in {heat_cfg['schema']}.{heat_cfg['data-table']}")

    log.info("Aggregated heat demand for AGS %s: %d hourly values", ags, len(heating_load))

    # urbs expects an initial timestep (t=0) in addition to the hourly values
    demand = [0.0] + heating_load["heating_load[MW]"].astype(float).tolist()
    return demand


def build_urbs_input(infdb) -> Dict[str, Any]:
    """Builds the full urbs JSON input dict for the site given by the AGS env variable.

    Combines the site name/location resolved from BKG open data with the heat
    demand timeseries aggregated from InfDB, and the remaining (non-site,
    non-demand) parameters read from the tool configuration. The resulting
    site only contains a single "Heat" demand commodity and an empty
    "process" placeholder - no processes or storages are added.

    Args:
        infdb: InfDB client instance.

    Returns:
        A dict following the urbs JSON input format.
    """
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


def write_urbs_input(infdb, urbs_input: Dict[str, Any]) -> str:
    """Writes the urbs JSON input dict to the configured output file.

    Args:
        infdb: InfDB client instance.
        urbs_input: The urbs JSON input dict, as returned by `build_urbs_input`.

    Returns:
        The path of the written JSON file.
    """
    toolname = infdb.get_toolname()
    output_cfg = infdb.get_config_value([toolname, "data", "output"])
    output_path = os.path.join(output_cfg["path"], output_cfg["file"])

    os.makedirs(os.path.dirname(output_path), exist_ok=True)
    with open(output_path, "w", encoding="utf-8") as file:
        json.dump(urbs_input, file)

    return output_path


def generate_urbs_input(infdb) -> str:
    """Generates the urbs JSON input file for the site given by the AGS env variable.

    Args:
        infdb: InfDB client instance.

    Returns:
        The path of the written JSON file.
    """
    log = infdb.get_logger()

    log.info("Building urbs JSON input ...")
    urbs_input = build_urbs_input(infdb)

    output_path = write_urbs_input(infdb, urbs_input)
    log.info("Wrote urbs JSON input to '%s'", output_path)

    return output_path
