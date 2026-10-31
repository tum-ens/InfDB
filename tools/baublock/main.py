"""Main entry point for the baublock tool.

Creates Baublöcke for one municipality (AGS) by polygonizing the road
network, labels them with settlement land use and aggregates the
building heat demand per block (WPG Anlage 2).
"""

import os

from pyinfdb import InfDB

from src import baublock

TOOL_NAME = "baublock"
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(BASE_DIR, "configs", "config-baublock.yml")
SQL_DIR = os.path.join(BASE_DIR, "sql")


def main() -> None:
    """Run the SQL scripts of the tool for the AGS given in the environment.

    Raises:
        Exception: Any error is logged and re-raised.
    """
    infdb = InfDB(tool_name=TOOL_NAME, config_path=CONFIG_PATH)
    log = infdb.get_logger()
    ags = infdb.get_env_variable("AGS")
    log.info("Starting %s tool for AGS %s", infdb.get_toolname(), ags)

    try:
        format_params = baublock.build_format_params(infdb, ags)

        log.info("Running SQL scripts ...")
        infdb.connect().execute_sql_files(SQL_DIR, format_params=format_params)

        warnings = baublock.log_summary(infdb, format_params["output_schema"], ags)
        if warnings:
            log.warning("Finished with %d warning(s)", len(warnings))
        else:
            log.info("Finished, all checks passed")
        infdb.stop_logger()

    except Exception as e:
        log.error(f"Something went wrong: {str(e)}")
        infdb.stop_logger()
        raise e


if __name__ == "__main__":
    main()
