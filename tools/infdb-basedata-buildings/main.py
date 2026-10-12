import os
import time
from typing import Any, Dict

from pyinfdb import InfDB
from pyinfdb.output_precision import OUTPUT_DECIMAL_PLACES

from pyinfdb.tool_dependencies import preflight_tool


def main() -> None:
    """Run base-data SQL pipelines (WAYS, BUILDINGS, CONNECTIONS) against Postgres.

    Loads configuration and logging via `InfDB`, prepares format parameters, drops
    the output schema (if present), and executes the SQL directories in sequence.
    """
    # Load InfDB facade (config + logging)
    infdb = InfDB(tool_name="infdb-basedata-buildings", config_path="configs/config-infdb-basedata-buildings.yml")

    # Logger
    log = infdb.get_logger()
    ags = infdb.get_env_variable("AGS")
    log.info("Starting %s tool", infdb.get_toolname())
    log.info("AGS environment variable: %s", ags)

    # Config
    input_schema = infdb.get_config_value([infdb.get_toolname(), "data", "input_schema"])
    output_schema = infdb.get_config_value([infdb.get_toolname(), "data", "output_schema"])
    census_building_type_resolution = infdb.get_config_value(
        [infdb.get_toolname(), "data", "census_building_type_resolution"]
    )
    random_seed = infdb.get_config_value([infdb.get_toolname(), "data", "random_seed"])
    epsg = infdb.get_db_parameters_dict().get("epsg")

    # Mixed-use parameters consumed by 06_z_fill_mixed_use.sql
    mixed_use = infdb.get_config_value([infdb.get_toolname(), "mixed_use"])
    mu_share = mixed_use["share"]

    format_params: Dict[str, Any] = {
        "ags": ags,
        "output_decimal_places": OUTPUT_DECIMAL_PLACES,
        "input_schema": input_schema,
        "output_schema": output_schema,
        "list_gemeindeschluessel": ags,
        "EPSG": epsg,
        "census_building_type_resolution": census_building_type_resolution,
        "random_seed": random_seed,
        "tool_name": infdb.get_toolname(),
        "process_id": os.getpid(),
        "mu_status": mixed_use["status"],
        "mu_max_false_positive_rate": mixed_use["max_false_positive_rate"],
        "mu_pedestrian_buffer_m": mu_share["pedestrian_buffer_m"],
        "mu_commercial_floors_pedestrian": mu_share["commercial_floors_pedestrian"],
        "mu_commercial_floors_default": mu_share["commercial_floors_default"],
        "mu_min_residential_share": mu_share["min_residential_share"],
        "mu_max_residential_share": mu_share["max_residential_share"],
    }

    log.info("Input schema: %s", input_schema)
    log.info("Output schema: %s", output_schema)
    BUILDINGS_SQL_DIR: str = os.path.join("sql", "buildings_sql")
    # Database work (context-managed)
    with infdb.connect() as db:
        optional_inputs = [
            "osm_building_polygon", "osm_poi_point", "osm_poi_polygon", "basemap_siedlungsflaeche",
            "basemap_verkehrslinie", "osm_amenity_polygon", "osm_landuse_polygon", "osm_infrastructure_polygon",
            "osm_amenity_point", "osm_leisure_point", "osm_infrastructure_point", "zensus_2011_100m_gebaeude_art",
        ]
        source_inputs = [
            "building_view", "building_surface", "bkg_vg5000_gem", "grid_cells", "postcodes_germany",
            "openmeteo_ts_metadata", "zensus_2022_100m_bevoelkerungszahl",
            "zensus_2022_100m_durchschn_haushaltsgroesse", "zensus_2022_100m_gebaeude_baujahr_mikrozensus",
            "zensus_2022_100m_gebaeude_typ_groesse",
            f"zensus_2022_{census_building_type_resolution}_gebaeude_typ_groesse",
        ]
        format_params["input_schema"] = db.prepare_source_views(
            source_inputs + optional_inputs, ags, input_schema, optional=optional_inputs
        )
        format_params["citydb_schema"] = db.prepare_source_views(["feature", "property"], ags, "citydb")

        preflight_tool(infdb, ags, format_params, db=db,
                       schema_bindings={input_schema: format_params["input_schema"], "citydb": format_params["citydb_schema"]})

        # Execute BUILDINGS scripts
        # if you wish to fully reset buildings table, use the following line:
        # DELETE FROM public.databasechangelog WHERE labels like '%buildings%';
        start_time = time.time()
        log.info("Running BUILDINGS SQL scripts")
        # TEMPORARY: skip 16_logging_and_constraints_for_lizmap.sql 
        sql_files = [
            f for f in sorted(os.listdir(BUILDINGS_SQL_DIR))
            if f.endswith(".sql") and not f.startswith("16_")
        ]
        db.execute_sql_files(BUILDINGS_SQL_DIR, file_list=sql_files, format_params=format_params)
        end_time = time.time()
        log.info("BUILDINGS SQL scripts completed in %.2f seconds", end_time - start_time)


    log.info("Successfully finished %s tool", infdb.get_toolname())
    infdb.stop_logger()


if __name__ == "__main__":
    main()
