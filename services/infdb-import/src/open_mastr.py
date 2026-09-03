import sys
import logging
from open_mastr import Mastr

from pyinfdb import InfDB

from sqlalchemy import text


def load(infdb: InfDB) -> None:
    try:
        log = infdb.get_worker_logger()
        log.error("Jonas made it")

        infdb_engine = infdb.get_db_engine()

        with infdb_engine.connect() as connection:
            result = connection.execute(text("select * from opendata.grid_cells limit 10"))
            for row in result:
                log.info(row)
            connection.execute(text("create table opendata.jonaswashere(name varchar(255))"))

        mas = Mastr(engine=infdb_engine)
        logging.getLogger("open-MaStR").setLevel(logging.DEBUG)
        # avaliable = mas.browse_available_downloads()
        # log.info(avaliable)
        mas.download(data="wind")
    
    except Exception as err:
        log.exception("An error occurred while processing Census: %s", str(err))
        sys.exit(1)