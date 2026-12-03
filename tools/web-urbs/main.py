"""Main entry point for the web-urbs tool.

Handles InfDB initialization, logging, and generation of the urbs JSON input
file for the municipality given by the AGS environment variable.
"""

from __future__ import annotations

from pyinfdb import InfDB

from src import web_urbs


def main() -> None:
    """Initialize InfDB, generate the urbs JSON input file, and clean up logging."""
    infdb = InfDB(tool_name="web-urbs", config_path="configs/config-web-urbs.yml")
    log = infdb.get_logger()

    ags: str | None = "<unset>"
    try:
        ags = infdb.get_env_variable("AGS")
        log.info("Starting %s tool", infdb.get_toolname())
        log.info("AGS environment variable: %s", ags)
        log.info("Generating urbs JSON input ...")
        web_urbs.generate_urbs_input(infdb)
    except Exception:
        log.exception("Failed to generate web-urbs input for AGS %s", ags)
        raise
    finally:
        infdb.stop_logger()


if __name__ == "__main__":
    main()
