import sys
import logging
from open_mastr import Mastr

from pyinfdb import InfDB

from sqlalchemy import text


def load(infdb: InfDB) -> None:
    try:
        schema = infdb.get_config_value([infdb.get_toolname(), "sources", "open_mastr", "schema"])
        data = infdb.get_config_value([infdb.get_toolname(), "sources", "open_mastr", "data"])
        log = infdb.get_worker_logger()

        infdb_engine = infdb.get_db_engine()

        mas = Mastr(engine=infdb_engine)
        logging.getLogger("open-MaStR").setLevel(logging.DEBUG)
        # avaliable = mas.browse_available_downloads()
        # log.info(avaliable)
        mas.download(data=data)


        # TODO: - Why are the table created in the citydb schema?
        #       - Move the tables to a opendata.open-mastr schema
        #       
        #       - place some thought into not redownloading the files
        #       - make them have ags data???
    
    except Exception as err:
        log.exception("An error occurred while processing Census: %s", str(err))
        sys.exit(1)