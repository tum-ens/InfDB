"""
Main entry point for the linear-heat-density tool.
Handles InfDB initialization, database connection, logging, and demo execution.
"""

# Import packages
import os

from pyinfdb import InfDB
from pyinfdb.checks import run_checks


def main():
    """
    Initializes InfDB handler, sets up logging, connects to the database,
    and runs the demo function. Handles exceptions and logs errors.
    """

    # Initialize InfDB handler
    infdb = InfDB(tool_name="linear-heat-density", config_path="configs/config-linear-heat-density.yml")
    log = infdb.get_logger()
    ags = infdb.get_env_variable("AGS")

    # Start message
    log.info(f"Starting {infdb.get_toolname()} tool")
    log.info("AGS environment variable: %s", ags)

    streets_id = infdb.get_config_value([infdb.get_toolname(), "data", "input", "streets", "id-column"])
    heat_demand_id = infdb.get_config_value([infdb.get_toolname(), "data", "input", "heat-demand", "id-column"])

    # Define ID expressions: Use column if exists, else generate stable hash from geometry
    if streets_id == "None" or streets_id is None:
        streets_geom = infdb.get_config_value([infdb.get_toolname(), "data", "input", "streets", "geom-column"])
        streets_id_expr = f"md5(ST_AsBinary(s.{streets_geom}))"
    else:
        streets_id_expr = f"s.{streets_id}::text"

    if heat_demand_id == "None" or heat_demand_id is None:
        heat_demand_geom = infdb.get_config_value([infdb.get_toolname(), "data", "input", "heat-demand", "geom-column"])
        heat_demand_id_expr = f"md5(ST_AsBinary(h.{heat_demand_geom}))"
    else:
        heat_demand_id_expr = f"h.{heat_demand_id}::text"

    try:
        # ===========================================================
        # Start your added sql scripts in folder "sql"
        # ===========================================================
        log.info("Running SQL scripts ...")
        buildings_schema = (
            os.getenv("INFDB_BUILDINGS_TO_STREETS_SCHEMA")
            or os.getenv("INFDB_BUILDINGS_SCHEMA")
            or infdb.get_config_value([infdb.get_toolname(), "data", "input", "buildings-to-streets", "schema"])
        )
        heat_schema = os.getenv("INFDB_HEAT_DEMAND_SCHEMA") or infdb.get_config_value(
            [infdb.get_toolname(), "data", "input", "heat-demand", "schema"]
        )
        output_schema = os.getenv("INFDB_LINEAR_HEAT_SCHEMA") or infdb.get_config_value(
            [infdb.get_toolname(), "data", "output", "schema"]
        )
        format_params = {
            "ags": ags,
            "buildings_to_streets_schema": buildings_schema,
            "buildings_to_streets_table": infdb.get_config_value(
                [infdb.get_toolname(), "data", "input", "buildings-to-streets", "table"]
            ),
            "buildings_to_streets_building_id_column": infdb.get_config_value(
                [infdb.get_toolname(), "data", "input", "buildings-to-streets", "id-building-column"]
            ),
            "buildings_to_streets_ways_id_column": infdb.get_config_value(
                [infdb.get_toolname(), "data", "input", "buildings-to-streets", "id-ways-column"]
            ),
            "streets_schema": infdb.get_config_value([infdb.get_toolname(), "data", "input", "streets", "schema"]),
            "streets_table": infdb.get_config_value([infdb.get_toolname(), "data", "input", "streets", "table"]),
            "streets_id_expr": streets_id_expr,
            "streets_geom": infdb.get_config_value([infdb.get_toolname(), "data", "input", "streets", "geom-column"]),
            "heat_demand_schema": heat_schema,
            "heat_demand_table": infdb.get_config_value(
                [infdb.get_toolname(), "data", "input", "heat-demand", "table"]
            ),
            "heat_demand_id_expr": heat_demand_id_expr,
            "heat_demand_geom": infdb.get_config_value(
                [infdb.get_toolname(), "data", "input", "heat-demand", "geom-column"]
            ),
            "heat_demand_column": f'"{
                infdb.get_config_value([infdb.get_toolname(), "data", "input", "heat-demand", "heat-demand-column"])
            }"',
            "output_schema": output_schema,
            "output_table": infdb.get_config_value([infdb.get_toolname(), "data", "output", "table"]),
            "tool_name": infdb.get_toolname(),
            "process_id": os.getpid(),
        }
        SQL_DIR = os.path.join("sql")  # add subfolders here if needed ("sql/subfolder")
        db = infdb.connect()
        db.execute_sql_files(SQL_DIR, format_params=format_params)

        # Read-only data-quality checks, only when SILENT_CHECKS=on
        run_checks(db, format_params, log)
        infdb.stop_logger()

    except Exception as e:
        log.error(f"Something went wrong: {str(e)}")
        infdb.stop_logger()
        raise e


if __name__ == "__main__":
    main()
