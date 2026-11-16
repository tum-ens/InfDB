import sys
import os
import logging
from open_mastr import Mastr, format_mastr_table_to_db_table

from . import utils
from pyinfdb import InfDB


from sqlalchemy import text, MetaData

def load (infdb: InfDB):
    if not utils.if_active("open_mastr", infdb):
        return

    # set the number of Processes
    number_of_processes = infdb.get_config_value([infdb.get_toolname(), "sources", "open_mastr", "number_of_processes"])
    if int(number_of_processes) == 0:
        os.environ['USE_RECOMMENDED_NUMBER_OF_PROCESSES'] = "True"
    else:
        os.environ['NUMBER_OF_PROCESSES'] = number_of_processes

    download_and_import_mastr_data(infdb)
    add_geom_from_long_lat_schema(infdb)


def add_geom_from_long_lat_schema(infdb: InfDB):
    log = infdb.get_worker_logger()
    schema = infdb.get_config_value([infdb.get_toolname(), "sources", "open_mastr", "schema"])

    # Query to find all tables in the schema that have BOTH columns
    find_tables_sql = text("""
        SELECT table_name 
        FROM information_schema.columns 
        WHERE table_schema = :schema
          AND column_name IN ('Laengengrad', 'Breitengrad')
        GROUP BY table_name
        HAVING COUNT(DISTINCT column_name) = 2;
    """)

    with infdb.get_db_engine().connect() as conn:
        # Fetch matching tables
        result = conn.execute(find_tables_sql, {"schema": schema})
        matching_tables = [row[0] for row in result.fetchall()]

    if not matching_tables:
        log.info(f"No tables found in schema '{schema}' with both columns.")
        return

    log.info(f"Found {len(matching_tables)} tables with long-lat info: {matching_tables}. Starting update...")
    
    # Iterate and apply the method to each
    for table_name in matching_tables:
        add_geom_from_long_lat_table(infdb, table_name)



def add_geom_from_long_lat_table(infdb: InfDB, table_name: str):
    log = infdb.get_worker_logger()
    schema = infdb.get_config_value([infdb.get_toolname(), "sources", "open_mastr", "schema"])

    engine = infdb.get_db_engine()

    # 1. ADD COLUMN IF NOT EXISTS prevents errors if it was already created
    add_col_sql = text(f"""
        ALTER TABLE "{schema}"."{table_name}" 
        ADD COLUMN IF NOT EXISTS geom geometry(Point, 4326);
    """)

    # 2. geom IS NULL makes it incremental (skips rows that already have geometry)
    update_sql = text(f"""
        UPDATE "{schema}"."{table_name}"
        SET geom = ST_SetSRID(ST_MakePoint("Laengengrad", "Breitengrad"), 4326)
        WHERE "Laengengrad" IS NOT NULL 
        AND "Breitengrad" IS NOT NULL
        AND geom IS NULL;
    """)

    # 3. CREATE INDEX IF NOT EXISTS prevents duplicate index errors
    index_sql = text(f"""
        CREATE INDEX IF NOT EXISTS "idx_{table_name}_geom"
        ON "{schema}"."{table_name}" USING GIST(geom);
    """)

    # Execute within a transaction block
    # engine.begin() automatically commits on success and rolls back on failure
    try:
        with engine.begin() as conn:
            conn.execute(add_col_sql)
            
            # Capture the result to see how many rows were actually updated this run
            result = conn.execute(update_sql)
            
            conn.execute(index_sql)
            
            log.info(f"{table_name}: {result.rowcount} new rows were geocoded from long-lat.")

    except Exception as e:
        log.error(f"Database operation failed: {e}")

def download_and_import_mastr_data(infdb: InfDB) -> None:
    try:
        log = infdb.get_worker_logger()
        logging.getLogger("open-MaStR").parent = log
        logging.getLogger("open-MaStR").setLevel(logging.DEBUG)

        schema = infdb.get_config_value([infdb.get_toolname(), "sources", "open_mastr", "schema"])
        data = infdb.get_config_value([infdb.get_toolname(), "sources", "open_mastr", "data"])
        date = infdb.get_config_value([infdb.get_toolname(), "sources", "open_mastr", "date"])
        download_path = infdb.get_config_path([infdb.get_toolname(), "sources", "open_mastr", "path"])

        # create schema if it doesn't exist
        with infdb.get_db_engine().connect() as connection:
            # connection.execute(text(f"DROP SCHEMA IF EXISTS {schema} CASCADE"))
            connection.execute(text(f"CREATE SCHEMA IF NOT EXISTS {schema}"))
            connection.commit()

        infdb_engine = infdb.get_db_engine()
        os.environ["OUTPUT_PATH"] = download_path
        mas = Mastr(engine=infdb_engine)

        # Generate SQLAlchemy table definitions without creating the tables
        default_tables = mas.generate_data_model()
        custom_metadata = MetaData(schema=schema)
        custom_tables = {
            mastr_name: table.to_metadata(custom_metadata, schema=schema)
            for mastr_name, table in default_tables.items()
        }
        custom_metadata.create_all(infdb.get_db_engine())

        # Print the avaliable Downloads
        # mas.browse_available_downloads()

        # Test whether user supplied a specific date
        # log.error(f"this is date: {date}")
        if date in ("latest", "current", "today"):
            date = None
        else:
            log.info("Be carefull when downloading a specific date from open-mastr. Only these days are avaliable for Download:")
            mas.browse_available_downloads()

        log.error("starting now")
        log.error(f"Downloading: {data}")

        mas.download(
            data=data,
            mastr_table_to_db_table=custom_tables,
            # alter_database_tables=False,
            date=date,
            add_views_for_old_table_names=False,
        )

        log.error("done")

        # TODO: 
        #       - nothing :)

        # Done:        
        #       - Why are the table created in the citydb schema? (most tables are in correct schema, but not all)
        #       - Move the tables to a opendata.open-mastr schema (what table were created exactly?)
        #       - place some thought into not redownloading the files and their locations(for some reason they seem to be persistant??)
        #       - make them have ags data???
        #       - open-mastr logging -> ingegrate into infdb_logger  
        #       - maybe actually download into sqlite and then transfer to postgres
        #       - my wrapper makes it so that all tables are created in the correct schema, but they are empty. citydb still contains the filled ones
        #        
        #       - support the import active function
        #       - make them have ags data???
        #       - creates a lot of tables
        #       - tables are empty??? creates empty tables for everything and fills them later??
    
    except Exception as err:
        log.exception("An error occurred while processing Census: %s", str(err))
        sys.exit(1)
