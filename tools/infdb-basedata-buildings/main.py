import math
import os
import time
from typing import Any, Dict

from pyinfdb import InfDB
from pyinfdb.output_precision import OUTPUT_DECIMAL_PLACES
from pyinfdb.tool_dependencies import preflight_tool


def mixed_use_format_params(config: Dict[str, Any]) -> Dict[str, Any]:
    """Validate configurable exclusions and area assumptions before any SQL writes."""
    known_indicators = (
        "in_industrial_area",
        "in_cemetery",
        "in_sport_leisure_area",
        "in_mining_area",
        "institutional_strict",
        "health_spa_area",
        "osm_nonresidential",
        "osm_institutional_technical",
        "osm_accommodation",
        "osm_campus_amenity",
        "osm_construction",
        "osm_parking_transport",
        "osm_service_building",
        "osm_education_site",
        "osm_culture_entertainment",
        "osm_utility",
    )
    indicators = config.get("non_residential_indicators", list(known_indicators))
    if not isinstance(indicators, list) or any(
        not isinstance(flag, str) or flag not in known_indicators for flag in indicators
    ):
        raise ValueError("mixed_use.non_residential_indicators must contain only supported indicator names")

    share = config["share"]
    params: Dict[str, Any] = {
        "mu_status": "active" if config["status"] == "active" else "inactive",
        # Only allowlisted names reach the SQL array literal; an empty list disables exclusions.
        "mu_non_residential_indicators": ", ".join("'" + flag + "'" for flag in sorted(set(indicators))),
    }
    values = {"max_false_positive_rate": config["max_false_positive_rate"], **share}
    for name in (
        "max_false_positive_rate",
        "pedestrian_buffer_m",
        "commercial_floors_pedestrian",
        "commercial_floors_default",
        "min_residential_share",
        "max_residential_share",
    ):
        value = values[name]
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            raise ValueError(f"mixed_use.{name} must be a finite number")
        params[f"mu_{name}"] = value
    if not 0 <= values["max_false_positive_rate"] <= 1:
        raise ValueError("mixed_use.max_false_positive_rate must be between 0 and 1")
    if values["pedestrian_buffer_m"] < 0:
        raise ValueError("mixed_use.pedestrian_buffer_m must be nonnegative")
    if any(values[key] < 0 for key in ("commercial_floors_default", "commercial_floors_pedestrian")):
        raise ValueError("mixed_use commercial floor counts must be nonnegative")
    if not 0 < values["min_residential_share"] <= values["max_residential_share"] < 1:
        raise ValueError("mixed_use residential shares must satisfy 0 < min <= max < 1")
    return params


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

    try:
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
        }

        format_params.update(mixed_use_format_params(mixed_use))

        log.info("Input schema: %s", input_schema)
        log.info("Output schema: %s", output_schema)
        BUILDINGS_SQL_DIR: str = os.path.join("sql", "buildings_sql")
        # Database work (context-managed)
        with infdb.connect() as db:
            optional_inputs = [
                "tabula_type_elements",
                "tabula_layers",
                "tabula_materials",
                "osm_building_polygon",
                "osm_poi_point",
                "osm_poi_polygon",
                "basemap_siedlungsflaeche",
                "basemap_verkehrslinie",
                "osm_amenity_polygon",
                "osm_landuse_polygon",
                "osm_infrastructure_polygon",
                "osm_amenity_point",
                "osm_leisure_point",
                "osm_infrastructure_point",
                "zensus_2011_100m_gebaeude_art",
            ]
            source_inputs = [
                "building_view",
                "building_surface",
                "bkg_vg5000_gem",
                "grid_cells",
                "postcodes_germany",
                "openmeteo_ts_metadata",
                "zensus_2022_100m_bevoelkerungszahl",
                "zensus_2022_100m_durchschn_haushaltsgroesse",
                "zensus_2022_100m_gebaeude_baujahr_mikrozensus",
                "zensus_2022_100m_gebaeude_typ_groesse",
                f"zensus_2022_{census_building_type_resolution}_gebaeude_typ_groesse",
            ]
            format_params["input_schema"] = db.prepare_source_views(
                source_inputs + optional_inputs, ags, input_schema, optional=optional_inputs
            )
            format_params["citydb_schema"] = db.prepare_source_views(["feature", "property"], ags, "citydb")

            preflight_tool(
                infdb,
                ags,
                format_params,
                db=db,
                schema_bindings={input_schema: format_params["input_schema"], "citydb": format_params["citydb_schema"]},
            )

            # Execute BUILDINGS scripts
            # if you wish to fully reset buildings table, use the following line:
            # DELETE FROM public.databasechangelog WHERE labels like '%buildings%';
            start_time = time.time()
            log.info("Running BUILDINGS SQL scripts")
            # TEMPORARY: skip 16_logging_and_constraints_for_lizmap.sql
            sql_files = [
                f for f in sorted(os.listdir(BUILDINGS_SQL_DIR)) if f.endswith(".sql") and not f.startswith("16_")
            ]
            db.execute_sql_files(BUILDINGS_SQL_DIR, file_list=sql_files, format_params=format_params)
            end_time = time.time()
            log.info("BUILDINGS SQL scripts completed in %.2f seconds", end_time - start_time)

        log.info("Successfully finished %s tool", infdb.get_toolname())
    finally:
        infdb.stop_logger()


if __name__ == "__main__":
    main()
