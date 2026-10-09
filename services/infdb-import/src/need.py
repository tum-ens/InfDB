import os
from pathlib import Path
from typing import Dict

from pyinfdb import InfDB

from . import utils
from .import_state import ImportMode, ImportStage, ImportState


# Identifies this loader in the configuration and import-state system.
LOADER_NAME = "need"


def _get_config(infdb: InfDB) -> dict:
    """Resolve NEED-specific configuration."""
    tool_name = infdb.get_toolname()

    # Resolve the loader's configured working directory.
    # All temporary files and progress state are stored here.
    path_dump = Path(
        infdb.get_config_path([tool_name, "sources", LOADER_NAME, "path_dump"], type="loader")
    )

    return {
        # Connection details for the source PostgreSQL database.
        "source_host": infdb.get_config_value([tool_name, "sources", LOADER_NAME, "host"]),
        "source_port": infdb.get_config_value([tool_name, "sources", LOADER_NAME, "port"]),
        "source_db": infdb.get_config_value([tool_name, "sources", LOADER_NAME, "database"]),
        "source_user": infdb.get_config_value([tool_name, "sources", LOADER_NAME, "user"]),
        "source_password": infdb.get_config_value([tool_name, "sources", LOADER_NAME, "password"]),

        # Schema exported from the source and restored into the target.
        "schema": infdb.get_config_value([tool_name, "sources", LOADER_NAME, "schema_input"]),

        # Local dump and state file are owned by this loader.
        "path_dump": path_dump,
        "file_dump": path_dump / "need.dump",
        "state_file": path_dump / "import_state.json",
    }


def _setup(config: dict) -> None:
    """Prepare local directories required by the loader."""
    # Ensure the working directory exists before downloading data
    # or writing the import-state file.
    config["path_dump"].mkdir(parents=True, exist_ok=True)


def _download(infdb: InfDB, config: dict) -> None:
    """Dump the configured NEED schema from the source PostgreSQL database.

    pg_dump itself is not resumable. If this stage was interrupted, its partial
    dump is removed before execute_stage() invokes this function again.
    """
    log = infdb.get_worker_logger()
    file_dump = config["file_dump"]

    log.info(
        "Dumping NEED schema '%s' from %s/%s to %s",
        config["schema"],
        config["source_host"],
        config["source_db"],
        file_dump,
    )

    # Pass the source password through the environment instead of putting
    # it directly into the command-line arguments.
    env = os.environ.copy()
    env["PGPASSWORD"] = str(config["source_password"])

    # Export only the configured schema, using PostgreSQL's custom archive
    # format. This format can subsequently be restored with pg_restore.
    cmd = [
        "pg_dump",
        "-h",
        str(config["source_host"]),
        "-p",
        str(config["source_port"]),
        "-U",
        str(config["source_user"]),
        "-d",
        str(config["source_db"]),
        "-n",
        str(config["schema"]),
        "-F",
        "c",
        "-f",
        str(file_dump),
    ]

    # Execute through the shared utility so command execution and logging
    # follow the project's common conventions.
    return_code = utils.do_cmd(
        infdb,
        cmd,
        env=env,
    )

    # A failed external command must fail the stage; otherwise the pipeline
    # could attempt to restore an incomplete dump.
    if return_code != 0:
        raise RuntimeError(
            f"pg_dump failed with return code {return_code}"
        )

    # A successful return code alone is not sufficient: verify that the
    # expected output exists and is not empty.
    if not file_dump.exists() or file_dump.stat().st_size == 0:
        raise RuntimeError(
            f"pg_dump completed without creating a valid dump: {file_dump}"
        )


def _cleanup_download(config: dict) -> None:
    """Remove an incomplete/non-resumable pg_dump result."""
    file_dump = config["file_dump"]

    # A partial dump cannot safely be treated as a completed download.
    # Delete it so the next attempt creates a fresh archive.
    if file_dump.exists():
        file_dump.unlink()


def _clean_database_target(infdb: InfDB, config: dict) -> None:
    """Remove the schema owned by the NEED loader."""
    # Restrict cleanup to the configured schema rather than dropping
    # unrelated objects from the target database.
    utils.clean_target(
        infdb,
        schema=config["schema"],
        target_type="schema",
    )


def _import(infdb: InfDB, config: dict) -> None:
    """Restore NEED dump into the target PostgreSQL database."""
    log = infdb.get_worker_logger()
    file_dump = config["file_dump"]

    # Import cannot proceed without the completed download artifact.
    if not file_dump.exists():
        raise FileNotFoundError(
            f"NEED dump does not exist: {file_dump}"
        )

    # Obtain the target database connection parameters separately from
    # the source connection configuration.
    params: Dict[str, str] = infdb.get_db_parameters_dict()

    # The import stage owns the target database objects.
    # Clean the schema first to make a retry deterministic and avoid
    # conflicts with objects left by an interrupted restore.
    _clean_database_target(infdb, config)

    log.info(
        "Restoring NEED dump %s into target database...",
        file_dump,
    )

    # Supply the target password through the process environment.
    env = os.environ.copy()
    env["PGPASSWORD"] = str(params["password"])

    # Restore the custom-format archive. Parallel restore uses four jobs;
    # --no-owner avoids restoring source ownership metadata, while --role
    # specifies the role under which target objects should be created.
    cmd = [
        "pg_restore",
        "-h",
        str(params["host"]),
        "-p",
        str(params["exposed_port"]),
        "-U",
        str(params["user"]),
        "-d",
        str(params["db"]),
        "-j",
        "4",
        "--no-owner",
        f"--role={params['user']}",
        str(file_dump),
    ]

    return_code = utils.do_cmd(
        infdb,
        cmd,
        env=env,
    )

    # Propagate restore failures so the stage is not recorded as successful.
    if return_code != 0:
        raise RuntimeError(
            f"pg_restore failed with return code {return_code}"
        )


def _clean_all(
    infdb: InfDB,
    config: dict,
    state: ImportState,
) -> None:
    """Remove everything owned by this loader."""
    log = infdb.get_worker_logger()

    log.info("Cleaning all NEED loader state and outputs...")

    # Remove the database objects managed by this loader.
    _clean_database_target(infdb, config)

    # Remove the downloaded archive, if present.
    _cleanup_download(config)

    # Remove recorded stage progress so the next run starts without
    # previously persisted completion information.
    state.reset(remove_file=True)

    log.info("NEED loader cleanup completed.")


def load(infdb: InfDB) -> bool:
    """Load NEED data using the staged import lifecycle.

    Stages:
        SETUP
            Resolve/create local loader infrastructure.

        DOWNLOAD
            Export the source NEED schema using pg_dump.
            This stage is non-resumable internally; an interrupted dump is
            deleted and recreated.

        MODIFY
            Not required for NEED.

        IMPORT
            Clean the NEED-owned target schema and restore the dump.

    Modes:
        NORMAL
            Run all stages regardless of recorded progress, without initial
            full cleanup. Recreate the dump, then clean and restore the schema.

        CLEAN
            Delete NEED-owned schema, local dump and import state, then stop.

        OVERWRITE
            Delete NEED-owned data and local state, then perform a fresh import.

        RESUME
            Skip completed stages. Interrupted non-resumable stages are cleaned
            and restarted from the beginning.
    """
    log = infdb.get_worker_logger()

    # Allow the shared loader activation mechanism to disable NEED imports.
    if not utils.if_active(LOADER_NAME, infdb):
        return True

    config = _get_config(infdb)

    # Create the state-file parent directory before constructing ImportState,
    # because the state file is stored inside the loader's working directory.
    config["path_dump"].mkdir(parents=True, exist_ok=True)

    # Resolve the selected import mode and load persisted stage progress.
    # execute_stage() uses these objects to decide whether a stage should run.
    options = utils.get_import_options(infdb, LOADER_NAME)
    state = ImportState(path=config["state_file"], loader=LOADER_NAME)

    log.info("Starting NEED loader with mode '%s'", options.mode)

    # CLEAN is a maintenance operation: remove loader-owned outputs and
    # progress, then exit without downloading or restoring anything.
    if options.mode == ImportMode.CLEAN:
        _clean_all(infdb, config, state)
        return True

    # OVERWRITE removes existing loader-owned outputs before the import.
    # Recreate ImportState because cleanup removed the persisted state file.
    if options.mode == ImportMode.OVERWRITE:
        _clean_all(infdb, config, state)
        state = ImportState(path=config["state_file"], loader=LOADER_NAME)

    # SETUP: prepare the loader's working directory.
    # Mark this stage non-resumable so an interrupted attempt is rerun.
    utils.execute_stage(
        stage=ImportStage.SETUP,
        state=state,
        options=options,
        infdb=infdb,
        fn=lambda: _setup(config),
        resumable=False,
    )

    # DOWNLOAD: create a fresh PostgreSQL archive of the source schema.
    # If the stage needs to be retried, remove the previous partial archive
    # before calling pg_dump again.
    utils.execute_stage(
        stage=ImportStage.DOWNLOAD,
        state=state,
        options=options,
        infdb=infdb,
        fn=lambda: _download(
            infdb,
            config,
        ),
        cleanup_fn=lambda: _cleanup_download(config),
        resumable=False,
    )

    # MODIFY: intentionally omitted because NEED's dump is restored directly
    # without an intermediate data-transformation step.

    # IMPORT: restore the downloaded archive into the target database.
    # Cleanup removes the target schema if an interrupted restore must retry.
    utils.execute_stage(
        stage=ImportStage.IMPORT,
        state=state,
        options=options,
        infdb=infdb,
        fn=lambda: _import(
            infdb,
            config,
        ),
        cleanup_fn=lambda: _clean_database_target(
            infdb,
            config,
        ),
        resumable=False,
    )

    log.info("NEED data loaded successfully.")
    return True
