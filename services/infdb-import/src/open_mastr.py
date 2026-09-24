import sys
import os
import logging
from open_mastr import Mastr, format_mastr_table_to_db_table

from . import utils
from pyinfdb import InfDB

from sqlalchemy import event, text


def load(infdb: InfDB) -> None:
    try:
        log = infdb.get_worker_logger()
        logging.getLogger("open-MaStR").parent = log
        logging.getLogger("open-MaStR").setLevel(logging.DEBUG)

        if not utils.if_active("open_mastr", infdb):
            return

        schema = infdb.get_config_value([infdb.get_toolname(), "sources", "open_mastr", "schema"])
        data = infdb.get_config_value([infdb.get_toolname(), "sources", "open_mastr", "data"])
        download_path = infdb.get_config_path([infdb.get_toolname(), "sources", "open_mastr", "path"])

        # create schema if it doesn't exist
        with infdb.get_db_engine().connect() as connection:
            connection.execute(text(f"DROP SCHEMA IF EXISTS {schema} CASCADE"))
            connection.execute(text(f"CREATE SCHEMA IF NOT EXISTS {schema}"))
            connection.commit()

        infdb_engine = infdb.get_db_engine()
        mas = Mastr(engine=infdb_engine)

        # Generate SQLAlchemy table definitions without creating the tables
        mastr_table_to_db_table = mas.generate_data_model()
        mastr_table_to_infdb_table = {}

        for key, table in mastr_table_to_db_table.items():
            mastr_table_to_infdb_table[key] = table.to_metadata(
                table.metadata,
                schema=schema,
                referred_schema_fn=lambda t, schema, fk: schema,
            )

        any_table = next(iter(mastr_table_to_infdb_table.values()))
        any_table.metadata.create_all(bind=infdb.get_db_engine())

        # Print the tables so that you can see what was generated.
        log.error("HERREEEE")
        # log.error(type(mastr_table_to_db_table))
        # log.error(type(format_mastr_table_to_db_table(mastr_table_to_db_table)))
        # log.error(mastr_table_to_db_table)
        # log.error(format_mastr_table_to_db_table(mastr_table_to_infdb_table))



        mas.download(
            data=data,
            mastr_table_to_db_table=mastr_table_to_infdb_table
        )


        # TODO: - Why are the table created in the citydb schema? (most tables are in correct schema, but not all)
        #       - Move the tables to a opendata.open-mastr schema (what table were created exactly?)

        # Done:        
        #       - place some thought into not redownloading the files and their locations(for some reason they seem to be persistant??)
        #       - make them have ags data???
        #       - open-mastr logging -> ingegrate into infdb_logger  
        #       - maybe actually download into sqlite and then transfer to postgres
        #       - my wrapper makes it so that all tables are created in the correct schema, but they are empty. citydb still contains the filled ones
        #       - open-mastr logging -> ingegrate into infdb_logger  
        #        
        #       - support the import active function
        #       - make them have ags data???
        #       - creates a lot of tables
        #       - tables are empty??? creates empty tables for everything and fills them later??
    
    except Exception as err:
        log.exception("An error occurred while processing Census: %s", str(err))
        sys.exit(1)