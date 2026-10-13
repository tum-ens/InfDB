import os

import geopandas as gpd
import pandas as pd
from pyinfdb.config import InfdbConfig
from sqlalchemy import URL, create_engine, text

SCHEMA = "sunpot"
INPUT_DIR = os.environ.get("SUNSET_DIR")


def import_to_v5():
    if not INPUT_DIR:
        raise RuntimeError("SUNSET_DIR must be set for the Sunpot CSV import.")
    config = InfdbConfig(tool_name="sunpot", config_path=os.environ.get("CONFIG_INFDB_PATH"))
    params = config.get_db_parameters("postgres")
    engine = create_engine(
        URL.create(
            "postgresql",
            username=params["user"],
            password=params["password"],
            host=params["host"],
            port=int(params["exposed_port"]),
            database=params["db"],
        )
    )
    os.makedirs(INPUT_DIR, exist_ok=True)

    create_schema_sql = text(f'CREATE SCHEMA IF NOT EXISTS "{SCHEMA}";')
    run_query(create_schema_sql, engine)
    for filename in os.listdir(INPUT_DIR):
        table_name = filename.split(".")[0]
        csv_path = os.path.join(INPUT_DIR, filename)

        print(f"Importing table '{table_name}'")

        df = pd.read_csv(csv_path)
        geometry_cols = [col for col in df.columns if col.lower().startswith("geom")]
        if geometry_cols:
            for col in geometry_cols:
                df[col] = gpd.GeoSeries.from_wkt(df[col])

            gdf = gpd.GeoDataFrame(
                df,
                geometry=geometry_cols[0],
                crs=f"EPSG:{params['epsg']}",
            )
            gdf.to_postgis(table_name, engine, schema=SCHEMA, if_exists="replace", index=False)
        else:
            df.to_sql(table_name, engine, schema=SCHEMA, if_exists="replace", index=False)

        print(f"Imported {len(df)} rows into '{SCHEMA}.{table_name}'")


def run_query(query, engine):
    with engine.begin() as conn:
        conn.execute(query)
