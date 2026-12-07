import os
import time
from typing import Any, Dict

from checks.run_checks import run_checks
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
    input_schema = os.getenv("INFDB_INPUT_SCHEMA") or infdb.get_config_value(
        [infdb.get_toolname(), "data", "input_schema"]
    )
    output_schema = infdb.get_config_value([infdb.get_toolname(), "data", "output_schema"])
    census_building_type_resolution_label = infdb.get_config_value(
        [infdb.get_toolname(), "data", "census_building_type_resolution_label"]
    )
    census_building_type_resolution_meters = infdb.get_config_value(
        [infdb.get_toolname(), "data", "census_building_type_resolution_meters"]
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

    input_schemas_env = os.getenv("INFDB_INPUT_SCHEMAS")
    input_schemas = (
        [item.strip() for item in input_schemas_env.split(",") if item.strip()]
        if input_schemas_env
        else infdb.get_config_value([infdb.get_toolname(), "data", "input_schemas"])
    )
    if not input_schemas:
        input_schemas = [input_schema]
    elif isinstance(input_schemas, str):
        input_schemas = [input_schemas]

    citydb_schema = os.getenv("INFDB_CITYDB_SCHEMA", "citydb")
    format_params: Dict[str, Any] = {
        "ags": ags,
        "scope": {"ags": [ags]} if ags else None,
        "input_schema": input_schema,
        "citydb_schema": citydb_schema,
        "input_schemas": input_schemas,
        "output_schema": output_schema,
        "list_gemeindeschluessel": ags,
        "EPSG": epsg,
        "census_building_type_resolution_label": census_building_type_resolution_label,
        "census_building_type_resolution_meters": census_building_type_resolution_meters,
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
    log.info("Input schema priority: %s", input_schemas)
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

        # Refresh coverage metadata for input_schemas to speed up resolver probes
        try:
            from pyinfdb import provider_resolver

            provider_resolver.create_coverage_table(db)
            for schema in input_schemas:
                # Only refresh relations known for this tool by scanning schema tables
                provider_resolver.refresh_coverage_for_schema(schema, None, db)
            log.info("Refreshed coverage metadata for schemas: %s", input_schemas)
        except Exception as e:
            log.warning("Failed to refresh coverage metadata: %s", e)

        # Run read-only data-quality checks for this AGS and log the outcome.
        # Read-only; runs only with SILENT_CHECKS=on and then fails the run on an error check.
        run_checks(db, format_params, log)

    log.info("Successfully finished %s tool", infdb.get_toolname())
    infdb.stop_logger()


if __name__ == "__main__":
    main()
