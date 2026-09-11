import sys
import os
import logging
from open_mastr import Mastr
from . import utils
from pyinfdb import InfDB

from sqlalchemy import event, text


def load(infdb: InfDB) -> None:
    try:
        log = infdb.get_worker_logger()

        if not utils.if_active("open_mastr", infdb):
            return

        schema = infdb.get_config_value([infdb.get_toolname(), "sources", "open_mastr", "schema"])
        data = infdb.get_config_value([infdb.get_toolname(), "sources", "open_mastr", "data"])
        download_path = infdb.get_config_path([infdb.get_toolname(), "sources", "open_mastr", "path"])

        # create schema if it doesn't exist
        with infdb.get_db_engine().connect() as connection:
            connection.execute(text(f"CREATE SCHEMA IF NOT EXISTS {schema}"))
            connection.commit()


        infdb_engine = infdb.get_db_engine()

        # Overwrite the weird default citydb behaviour
        @event.listens_for(infdb_engine, "connect")
        def set_search_path(dbapi_connection, connection_record):
            cursor = dbapi_connection.cursor()
            cursor.execute(f"SET search_path TO {schema};")
            cursor.close()

        os.environ["OUTPUT_PATH"] = download_path
        mas = Mastr(engine=infdb_engine)
        logging.getLogger("open-MaStR").setLevel(logging.DEBUG)
        mas.download(data=data)


        # TODO: - Why are the table created in the citydb schema? (most tables are in correct schema, but not all)
        #       - Move the tables to a opendata.open-mastr schema (what table were created exactly?)
        #       - maybe actually download into sqlite and then transfer to postgres
        #       - my wrapper makes it so that all tables are created in the correct schema, but they are empty. citydb still contains the filled ones
        #       - open-mastr logging -> ingegrate into infdb_logger  
        #        
        #       - make them have ags data???
        #       - creates a lot of tables
        #       - tables are empty??? creates empty tables for everything and fills them later??


        # DONE:
        #       - support the import active function
        #       - place some thought into not redownloading the files and their locations(for some reason they seem to be persistant??)
        #                                                                               /root/.open-MaStR/data/xml_download
    
    except Exception as err:
        log.exception("An error occurred while processing Census: %s", str(err))
        sys.exit(1)