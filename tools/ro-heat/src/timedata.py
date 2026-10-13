# Get time series data for a given location and time range
#
# Writing EnTiSe output time series to the database now lives in EnTiSe itself
# (entise.io.storage.PostgresTimescaleStorage). ro-heat only injects the
# domain-specific StorageConfig and hands over the engine; see main.py.

import pandas as pd
from pyinfdb.source_resolution import identifier, source_table


def get_simulation_period(simulation_year):
    """Return the full calendar year's half-open [start, end) date bounds."""
    year = int(simulation_year)
    return f"{year}-01-01", f"{year + 1}-01-01"


def get_hourly_temperature_2m(
    objectid, database_connection, start_time=None, end_time=None, opendata_schema="opendata"
):
    source_schema = identifier(opendata_schema)
    query = f"""
        SELECT time, value from {source_schema}.openmeteo_ts_data
        JOIN {source_schema}.openmeteo_ts_metadata
        ON {source_schema}.openmeteo_ts_data.ts_metadata_id = {source_schema}.openmeteo_ts_metadata.id
        JOIN basedata.bld2grid ON {source_schema}.openmeteo_ts_metadata.grid_id = basedata.bld2grid.id
        WHERE objectid='{objectid}' and
            openmeteo_ts_metadata.name='openmeteo_hourly_temperature_2m' and
                time >= '{start_time}'
            AND time <  '{end_time}'
        ORDER BY time ASC;
    """
    df = pd.read_sql(sql=query, con=database_connection)
    df.set_index("time", inplace=True)

    return df


def get_distinct_building_ids(database_connection, opendata_schema="opendata"):
    query = f"""
            SELECT DISTINCT objectid
            FROM {identifier(opendata_schema)}.building_lod2 \
            """
    df = pd.read_sql(sql=query, con=database_connection)
    return df["objectid"].tolist()


def get_all_timeseries_data(
    database_connection, start, end, ags, opendata_schema="opendata", basedata_schema="basedata"
):
    # Restrict to the weather grids referenced by the AGS's buildings, so a run
    # loads only the series it actually needs rather than every grid in the database.
    query = f"""
        SELECT d.*
        FROM {source_table(opendata_schema, "openmeteo_ts_data")} d
        WHERE d.time >= '{start}' AND d.time < '{end}'
          AND d.ts_metadata_id IN (
              SELECT DISTINCT bt.ts_metadata_id
              FROM {source_table(basedata_schema, "bld2ts")} bt
              JOIN {source_table(basedata_schema, "buildings")} b ON b.objectid = bt.bld_objectid
              WHERE b.gemeindeschluessel LIKE '{ags}'
          )
    """
    df = pd.read_sql(sql=query, con=database_connection)
    df.set_index("time", inplace=True)

    return df


def get_bld2ts(database_connection, ags, basedata_schema="basedata"):
    # Restrict to the AGS's buildings, so the mapping loaded here matches the
    # buildings being processed instead of the full basedata.bld2ts table.
    query = f"""
        SELECT bt.*
        FROM {source_table(basedata_schema, "bld2ts")} bt
        JOIN {source_table(basedata_schema, "buildings")} b ON b.objectid = bt.bld_objectid
        WHERE b.gemeindeschluessel LIKE '{ags}'
    """
    df = pd.read_sql(sql=query, con=database_connection)

    return df


def get_window_weather(database_connection, start, end, ags, opendata_schema="opendata", basedata_schema="basedata"):
    # Load sibling variables at the mapped location, not the independently
    # nearest location of each variable. bld2ts may reference any variable.
    query = f"""
        SELECT anchor.id AS weather_id, m.type AS variable, d.time, d.value,
               ST_Y(ST_Transform(anchor.geom, 4326)) AS latitude,
               ST_X(ST_Transform(anchor.geom, 4326)) AS longitude
        FROM {source_table(opendata_schema, "openmeteo_ts_metadata")} anchor
        JOIN {source_table(opendata_schema, "openmeteo_ts_metadata")} m ON m.grid_id = anchor.grid_id
        JOIN {source_table(opendata_schema, "openmeteo_ts_data")} d ON d.ts_metadata_id = m.id
        WHERE anchor.id IN (
            SELECT DISTINCT bt.ts_metadata_id
            FROM {source_table(basedata_schema, "bld2ts")} bt
            JOIN {source_table(basedata_schema, "buildings")} b ON b.objectid = bt.bld_objectid
            WHERE b.gemeindeschluessel LIKE '{ags}'
        )
          AND m.type IN ('measurement:temperature_2m',
                         'measurement:shortwave_radiation_instant',
                         'measurement:diffuse_radiation_instant',
                         'measurement:direct_normal_irradiance_instant')
          AND d.time >= '{start}' AND d.time < '{end}'
    """
    return pd.read_sql(sql=query, con=database_connection)


def post_timeseries_data(database_connection, df_timeseries):
    df_timeseries.to_sql(
        "openmeteo_ts_data", con=database_connection, schema="opendata", if_exists="append", index=False
    )
