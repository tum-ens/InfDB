"""Load only the linear-heat-density inputs for one AGS.

Unlike the general importer entry point, this helper does not drop schemas or
configure/recreate FDW objects. Run stages in order: bkg, basemap, census,
plz, tabula, openmeteo, citydb-derived.
"""

from __future__ import annotations

import argparse
import os

from pyinfdb import InfDB

from src import basemap, bkg, census2022_2011, import_revision, openmeteo, plz, tabula, utils

AGS = "09185149"
REQUIRED_CENSUS_TABLES = {
    "bevoelkerungszahl",
    "durchschn_haushaltsgroesse",
    "gebaeude_baujahr_mikrozensus",
    "gebaeude_typ_groesse",
}


def configure_scope(infdb: InfDB) -> None:
    config = infdb.get_config_dict()[infdb.get_toolname()]
    config["scope"] = [AGS]
    config["multiproccesing"]["status"] = "not-active"
    config["fdw"]["status"] = "not-active"

    sources = config["sources"]
    sources["basemap"]["filter"] = ["by"]
    sources["basemap"]["layer"] = ["verkehrslinie"]
    sources["bkg"]["geogitter"]["resolutions"] = ["100m", "1km"]
    sources["openmeteo"]["data"] = ["temperature_2m"]
    sources["zensus_2022"]["resolutions"] = ["100m", "1km"]
    sources["zensus_2022"]["datasets"] = [
        {**dataset, "status": "active" if dataset.get("table_name") in REQUIRED_CENSUS_TABLES else "not-active"}
        for dataset in sources["zensus_2022"]["datasets"]
    ]
    for name in ("opendata_bavaria", "lod2", "osm", "need"):
        if name in sources:
            sources[name]["status"] = "not-active"

    os.environ["INFDB_IMPORT_SCOPE"] = AGS
    os.environ["INFDB_BENCHMARK_ZENSUS_RESOLUTIONS"] = "100m,1km"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "stage",
        choices=("bkg", "basemap", "census", "plz", "tabula", "openmeteo", "citydb-derived"),
    )
    args = parser.parse_args()

    infdb = InfDB(tool_name="infdb-import", config_path="configs/config-infdb-import.yml")
    configure_scope(infdb)
    import_run_id = import_revision.begin_import_run(infdb)
    try:
        loaders = {
            "bkg": bkg.load,
            "basemap": basemap.load,
            "census": census2022_2011.load,
            "plz": plz.load,
            "tabula": tabula.load,
            "openmeteo": openmeteo.load,
        }
        if args.stage == "citydb-derived":
            utils.create_building_tables(infdb, ags=AGS, citydb_schema="citydb")
        else:
            loaders[args.stage](infdb)
        import_revision.finish_import_run(infdb, import_run_id, "succeeded")
        return 0
    except SystemExit as exc:
        exit_code = int(exc.code or 0)
        import_revision.finish_import_run(
            infdb,
            import_run_id,
            "succeeded" if exit_code == 0 else "failed",
            None if exit_code == 0 else f"loader exited with status {exit_code}",
        )
        return exit_code
    except BaseException as exc:
        import_revision.finish_import_run(infdb, import_run_id, "failed", str(exc)[:4000])
        raise
    finally:
        infdb.stop_logger()


if __name__ == "__main__":
    raise SystemExit(main())
