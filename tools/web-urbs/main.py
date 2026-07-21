"""
Main entry point for the web-urbs tool.
Handles InfDB initialization, database connection, logging, and generation of
the urbs JSON input file for the municipality given by the AGS env variable.
"""

# Import packages
import os

from pyinfdb import InfDB

from src import web_urbs


def main():
    """
    Initializes InfDB handler, sets up logging, connects to the database,
    and generates the urbs JSON input file. Handles exceptions and logs errors.
    """

    # Initialize InfDB handler
    infdb = InfDB(tool_name="web-urbs", config_path="configs/config-web-urbs.yml")
    ags = infdb.get_env_variable("AGS")

    # Start message
    log = infdb.get_logger()
    log.info(f"Starting {infdb.get_toolname()} tool")
    log.info("AGS environment variable: %s", ags)

    try:
        # ===========================================================
        # Start your added sql scripts in folder "sql"
        # ===========================================================
        log.info("Running SQL scripts ...")
        format_params = {
            "input_schema": infdb.get_config_value([infdb.get_toolname(), "data", "input_schema"]),
            "output_schema": infdb.get_config_value([infdb.get_toolname(), "data", "output_schema"]),
        }
        SQL_DIR = os.path.join("sql")  # add subfolders here if needed ("sql/subfolder")
        infdb.connect().execute_sql_files(SQL_DIR, format_params=format_params)

        # ===========================================================
        # Generate the urbs JSON input file for the site (AGS)
        # ===========================================================
        log.info("Generating urbs JSON input ...")
        web_urbs.generate_urbs_input(infdb)

        infdb.stop_logger()

    except Exception as e:
        log.error(f"Something went wrong: {str(e)}")
        infdb.stop_logger()
        raise e


if __name__ == "__main__":
    main()
