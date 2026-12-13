import os
import sys
from typing import List, Sequence

from pyinfdb import InfDB

from . import utils


def load(infdb: InfDB) -> None:
    """Downloads and imports basemap data based on configuration."""
    log = infdb.get_worker_logger()
    try:
        if not utils.if_active("basemap", infdb):
            log.info("Basemap loader inactive → skipping.")
            return
        base_path = infdb.get_config_path([infdb.get_toolname(), "sources", "basemap", "path", "base"], type="loader")
        os.makedirs(base_path, exist_ok=True)

        site_url = infdb.get_config_value([infdb.get_toolname(), "sources", "basemap", "url"])
        ending = infdb.get_config_value([infdb.get_toolname(), "sources", "basemap", "ending"])
        filters: Sequence[str] = infdb.get_config_value([infdb.get_toolname(), "sources", "basemap", "filter"]) or []

        schema = infdb.get_config_value([infdb.get_toolname(), "sources", "basemap", "schema"])
        prefix = infdb.get_config_value([infdb.get_toolname(), "sources", "basemap", "prefix"])
        layer_names: Sequence[str] = infdb.get_config_value([infdb.get_toolname(), "sources", "basemap", "layer"]) or []

        # make sure schema exists
        with infdb.connect() as db:
            db.execute_query(f"CREATE SCHEMA IF NOT EXISTS {schema};")

        # Download all files first so a failed download keeps the existing tables
        cached_file = os.environ.get("INFDB_BENCHMARK_BASEMAP_FILE")
        if cached_file:
            if not os.path.isfile(cached_file):
                raise FileNotFoundError(f"Benchmark basemap cache does not exist: {cached_file}")
            log.info("Basemap: reusing explicitly selected cached file %s", cached_file)
            selected_files = [(cached_file, filters[0] if filters else "")]
        else:
            selected_files = []
            for flt in filters:
                urls: List[str] = utils.get_links(site_url, ending, flt, infdb)
                if len(urls) != 1:
                    log.warning("Basemap: filter '%s' produced %d links → %s (skipping)", flt, len(urls), urls)
                    continue
                url = urls[0]
                log.info("Basemap: selected %s for filter '%s'", url, flt)

                filename, name, extension = utils.get_file_from_url(url)
                name_no_day = name.rsplit("-", 1)[0]
                expected_monthly_path = os.path.join(base_path, name_no_day + extension)

                log.info("Basemap: downloading to path %s", expected_monthly_path)
                utils.download_files(url, expected_monthly_path, infdb)
                selected_files.append((utils.get_file(base_path, flt, ".gpkg", infdb), flt))

        # First file replaces the tables, the following files append to them
        layers = [layer + "_bdlm" for layer in layer_names]
        for i, (download_file, _flt) in enumerate(selected_files):
            log.info("Basemap: importing %s into schema %s", download_file, schema)
            utils.import_layers(
                download_file,
                layers,
                schema,
                infdb,
                prefix=prefix,
                layer_names=layer_names,
                overwrite=(i == 0),
                fid_column="ogc_fid",
                unset_fid=True,
            )

        with infdb.connect() as db:
            log.info("Creating index on id column for %s.%s_verkehrslinie", schema, prefix)
            ddl = f"""
                CREATE INDEX IF NOT EXISTS {prefix}_verkehrslinie_id_idx
                ON {schema}.{prefix}_verkehrslinie (id);
            """
            db.execute_query(ddl)

        log.info("Basemap data loaded successfully")
        sys.exit(0)
    except Exception as err:
        log.exception("An error occurred while processing BASEMAP data: %s", str(err))
        sys.exit(1)
