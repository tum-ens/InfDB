import os

import pandas as pd
from dotenv import load_dotenv
from sqlalchemy import URL, create_engine, inspect, text

load_dotenv()
CITYDBV4_DB = os.environ.get("CITYDBV4_DB", "citydb")
CITYDBV4_USER = os.environ.get("CITYDBV4_USER", "citydb_user")
CITYDBV4_EPSG = 25832
CITYDBV4_HOST = os.environ.get("CITYDBV4_HOST", "citydbv4")
CITYDBV4_PORT = "5432"

SCHEMA = "sunpot"
OUTPUT_DIR = os.environ.get("SUNSET_DIR")


def export_to_csv():
    password = os.environ.get("CITYDBV4_PASSWORD")
    if not password:
        raise RuntimeError("CITYDBV4_PASSWORD must be set for the Sunpot export.")
    engine_url = URL.create(
        "postgresql",
        username=CITYDBV4_USER,
        password=password,
        host=CITYDBV4_HOST,
        port=int(CITYDBV4_PORT),
        database=CITYDBV4_DB,
    )
    if not OUTPUT_DIR:
        raise RuntimeError("SUNSET_DIR must be set for the Sunpot CSV export.")
    engine = create_engine(engine_url)
    os.makedirs(OUTPUT_DIR, exist_ok=True)

    inspector = inspect(engine)
    tables = inspector.get_table_names(schema=SCHEMA)

    for table in tables:
        with engine.connect() as conn:
            columns_query = text("""
                SELECT column_name
                FROM information_schema.columns
                WHERE table_schema = :schema AND table_name = :table
            """)
            result = conn.execute(columns_query, {"schema": SCHEMA, "table": table})
            columns = [row[0] for row in result]

        # fetch columns related geometry data properly
        select_parts = []
        for col in columns:
            if col.lower() in ("geom", "the_geom", "geometry"):
                select_parts.append(f'ST_AsText("{col}") AS "{col}"')
            else:
                select_parts.append(f'"{col}"')

        select_sql = f'SELECT {", ".join(select_parts)} FROM "{SCHEMA}"."{table}"'
        df = pd.read_sql_query(select_sql, con=engine)

        output_file = os.path.join(OUTPUT_DIR, f"{table}.csv")
        df.to_csv(output_file, index=False)
        print(f"Exported {output_file}")
