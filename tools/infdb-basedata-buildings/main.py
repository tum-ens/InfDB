import os
import time
from typing import Any, Dict

from pyinfdb import InfDB
from src.construction_year import prepare_predictions, resolve_settings


def main() -> None:
    """Build municipality base data with configurable construction-period probabilities."""
    # Load InfDB facade (config + logging)
    infdb = InfDB(tool_name="infdb-basedata-buildings", config_path="configs/config-infdb-basedata-buildings.yml")

    # Logger
    log = infdb.get_logger()
    ags = infdb.get_env_variable("AGS")
    if ags is None:
        raise ValueError("AGS environment variable is required")
    log.info("Starting %s tool", infdb.get_toolname())
    log.info("AGS environment variable: %s", ags)

    # Config
    input_schema = infdb.get_config_value([infdb.get_toolname(), "data", "input_schema"])
    output_schema = infdb.get_config_value([infdb.get_toolname(), "data", "output_schema"])
    census_building_type_resolution = infdb.get_config_value(
        [infdb.get_toolname(), "data", "census_building_type_resolution"]
    )
    construction_source, prediction_schema = resolve_settings(
        infdb.get_config_value([infdb.get_toolname(), "data", "construction_year_source"]),
        infdb.get_config_value([infdb.get_toolname(), "data", "synthetic_schema"]),
    )
    random_seed = infdb.get_config_value([infdb.get_toolname(), "data", "random_seed"])
    epsg = infdb.get_db_parameters_dict().get("epsg")

    # Mixed-use parameters consumed by 06_z_fill_mixed_use.sql
    mixed_use = infdb.get_config_value([infdb.get_toolname(), "mixed_use"])
    mu_share = mixed_use["share"]

    format_params: Dict[str, Any] = {
        "ags": ags,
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
        prediction_count, dataset_versions = prepare_predictions(db.conn, construction_source, prediction_schema, ags)
        format_params.update(
            {
                "construction_year_source": construction_source,
                "construction_year_schema": prediction_schema,
                "construction_year_dataset_versions": ",".join(map(str, dataset_versions)) or "none",
            }
        )
        log.info(
            "Construction-period source: %s; prepared predictions: %d; dataset versions: %s",
            construction_source,
            prediction_count,
            dataset_versions,
        )

        # Execute BUILDINGS scripts
        # if you wish to fully reset buildings table, use the following line:
        # DELETE FROM public.databasechangelog WHERE labels like '%buildings%';
        start_time = time.time()
        log.info("Running BUILDINGS SQL scripts")
        # TEMPORARY: skip 16_logging_and_constraints_for_lizmap.sql
        sql_files = [f for f in sorted(os.listdir(BUILDINGS_SQL_DIR)) if f.endswith(".sql") and not f.startswith("16_")]
        db.execute_sql_files(BUILDINGS_SQL_DIR, file_list=sql_files, format_params=format_params)
        summary = db.execute_query(
            "SELECT synthetic_count, census_count, unresolved_count FROM temp_construction_year_assignment_summary"
        )[0]
        log.info("Construction periods assigned: synthetic=%d, census=%d, unresolved=%d", *summary)
        end_time = time.time()
        log.info("BUILDINGS SQL scripts completed in %.2f seconds", end_time - start_time)

    log.info("Successfully finished %s tool", infdb.get_toolname())
    infdb.stop_logger()


if __name__ == "__main__":
    main()
