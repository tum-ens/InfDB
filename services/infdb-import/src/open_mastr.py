import sys
import os
import logging
from open_mastr import Mastr, format_mastr_table_to_db_table

from . import utils
from pyinfdb import InfDB

from sqlalchemy import text, MetaData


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
        os.environ["OUTPUT_PATH"] = download_path
        mas = Mastr(engine=infdb_engine)

        # Generate SQLAlchemy table definitions without creating the tables
        default_tables = mas.generate_data_model()
        custom_metadata = MetaData(schema=schema)
        custom_tables = {
            mastr_name: table.to_metadata(custom_metadata, schema=schema)
            for mastr_name, table in default_tables.items()
        }

        # Print the tables so that you can see what was generated.
        log.error("HERREEEE")
        # log.error(type(mastr_table_to_db_table))
        # log.error(type(format_mastr_table_to_db_table(mastr_table_to_db_table)))
        # log.error(mastr_table_to_db_table)
        # log.error(format_mastr_table_to_db_table(mastr_table_to_infdb_table))

        custom_metadata.create_all(infdb.get_db_engine())

        # for (a, b) in custom_tables.items():
        #     log.error(a)
        #     log.error(repr(b))

        mas.download(
            data=data,
            mastr_table_to_db_table=custom_tables,
            # alter_database_tables=False,
            add_views_for_old_table_names=False,
        )


        # TODO: - Why are the table created in the citydb schema? (most tables are in correct schema, but not all)
        #       - Move the tables to a opendata.open-mastr schema (what table were created exactly?)

        # Done:        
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