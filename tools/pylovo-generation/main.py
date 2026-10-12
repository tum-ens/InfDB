#!/usr/bin/env python3
"""
Pylovo Generation Tool
Generates synthetic low-voltage grid topologies for German municipalities.
AGS selection is handled externally via the AGS environment variable (set by tools.sh / run_ags.py)
or via the config file (configs/config-pylovo-generation.yml).
"""

import os
import subprocess  # nosec B404 - Pylovo exposes setup and generation as CLI commands.
import sys

from pyinfdb import InfDB


def run_pylovo_setup(infdb: InfDB) -> None:
    """Run pylovo-setup to initialize the database schema."""
    log = infdb.get_logger()
    log.info("Setting up pylovo database...")
    result = subprocess.run(["uv", "run", "pylovo-setup"], check=False, cwd="/app/src/pylovo")  # nosec B603, B607 - Fixed uv setup argv; deployment PATH supplies uv, no shell.
    if result.returncode != 0:
        log.error("pylovo-setup failed")
        sys.exit(1)


def run_pylovo_generate(infdb: InfDB, ags_list: str) -> None:
    """Run pylovo-generate for the selected AGS codes."""
    log = infdb.get_logger()
    log.info(f"Generating synthetic grids for AGS: {ags_list}")
    result = subprocess.run(["uv", "run", "pylovo-generate", "--ags", ags_list], check=False, cwd="/app/src/pylovo")  # nosec B603, B607 - Fixed uv generation argv; AGS is one argument, no shell.
    if result.returncode == 0:
        log.info("Grid generation completed successfully")
    else:
        log.error("Grid generation failed")
    sys.exit(result.returncode)


def main() -> None:
    """Main entry point for pylovo-generation tool."""
    # Load InfDB facade (config + logging)
    infdb = InfDB(tool_name="pylovo-generation", config_path="configs/config-pylovo-generation.yml")
    # Logger
    log = infdb.get_logger()
    log.info("Starting %s tool", infdb.get_toolname())
    # Get schemas from config
    input_schema = infdb.get_config_value([infdb.get_toolname(), "data", "input_schema"])
    output_schema = infdb.get_config_value([infdb.get_toolname(), "data", "output_schema"])
    log.info("Configuration:")
    log.info("  Input schema: %s", input_schema)
    log.info("  Output schema: %s", output_schema)
    # Set environment variables for pylovo (it doesn't use InfDB directly)
    os.environ["TARGET_SCHEMA"] = output_schema
    os.environ["INFDB_SOURCE_SCHEMA"] = input_schema

    # Check AGS selection: env var -> config file
    env_ags = os.environ.get("AGS")
    config_ags = infdb.get_config_value([infdb.get_toolname(), "data", "ags_list"])

    if env_ags:
        # Use AGS from environment variable (set by tools.sh / run_ags.py)
        log.info("Using AGS from environment variable: %s", env_ags)
        ags_selection = env_ags
    elif config_ags and config_ags != "None":
        # Use AGS from config file
        log.info("Using AGS from config file: %s", config_ags)
        ags_selection = config_ags
    else:
        log.error("No AGS defined. Set the AGS environment variable or configure 'data.ags_list' in the config file.")
        sys.exit(1)

    # Run pylovo-setup only if the output schema doesn't exist yet
    with infdb.connect() as db:
        rows = db.execute_query(
            "SELECT EXISTS(SELECT 1 FROM information_schema.schemata WHERE schema_name = %s)",
            (output_schema,),
        )
        schema_exists = rows[0][0] if rows else False

    if schema_exists:
        log.info("Schema '%s' already exists, skipping pylovo-setup", output_schema)
    else:
        log.info("Schema '%s' not found, running pylovo-setup", output_schema)
        run_pylovo_setup(infdb)

    run_pylovo_generate(infdb, ags_selection)
    log.info("Successfully finished %s tool", infdb.get_toolname())
    infdb.stop_logger()


if __name__ == "__main__":
    main()
