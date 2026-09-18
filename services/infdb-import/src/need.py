import os
from pathlib import Path
from typing import Dict

from pyinfdb import InfDB

from . import utils
from .import_state import ImportMode, ImportStage, ImportState


LOADER_NAME = "need"


def _get_config(infdb: InfDB) -> dict:
    """Resolve NEED-specific configuration."""
    tool_name = infdb.get_toolname()

    path_dump = Path(
        infdb.get_config_path([tool_name, "sources", LOADER_NAME, "path_dump"], type="loader")
    )

    return {
        "source_host": infdb.get_config_value([tool_name, "sources", LOADER_NAME, "host"]),
        "source_port": infdb.get_config_value([tool_name, "sources", LOADER_NAME, "port"]),
        "source_db": infdb.get_config_value([tool_name, "sources", LOADER_NAME, "database"]),
        "source_user": infdb.get_config_value([tool_name, "sources", LOADER_NAME, "user"]),
        "source_password": infdb.get_config_value([tool_name, "sources", LOADER_NAME, "password"]),
        "schema": infdb.get_config_value([tool_name, "sources", LOADER_NAME, "schema_input"]),
        "path_dump": path_dump,
        "file_dump": path_dump / "need.dump",
        "state_file": path_dump / "import_state.json",
    }


def _setup(config: dict) -> None:
    """Prepare local directories required by the loader."""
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

    env = os.environ.copy()
    env["PGPASSWORD"] = str(config["source_password"])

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

    return_code = utils.do_cmd(
        infdb,
        cmd,
        env=env,
    )

    if return_code != 0:
        raise RuntimeError(
            f"pg_dump failed with return code {return_code}"
        )

    if not file_dump.exists() or file_dump.stat().st_size == 0:
        raise RuntimeError(
            f"pg_dump completed without creating a valid dump: {file_dump}"
        )


def _cleanup_download(config: dict) -> None:
    """Remove an incomplete/non-resumable pg_dump result."""
    file_dump = config["file_dump"]

    if file_dump.exists():
        file_dump.unlink()


def _clean_database_target(infdb: InfDB, config: dict) -> None:
    """Remove the schema owned by the NEED loader."""
    utils.clean_target(
        infdb,
        schema=config["schema"],
        target_type="schema",
    )


def _import(infdb: InfDB, config: dict) -> None:
    """Restore NEED dump into the target PostgreSQL database."""
    log = infdb.get_worker_logger()
    file_dump = config["file_dump"]

    if not file_dump.exists():
        raise FileNotFoundError(
            f"NEED dump does not exist: {file_dump}"
        )

    params: Dict[str, str] = infdb.get_db_parameters_dict()

    # The import stage owns the target database objects.
    # Always begin the stage with a clean target so that restarting an
    # interrupted import is deterministic.
    _clean_database_target(infdb, config)

    log.info(
        "Restoring NEED dump %s into target database...",
        file_dump,
    )

    env = os.environ.copy()
    env["PGPASSWORD"] = str(params["password"])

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

    # Database output
    _clean_database_target(infdb, config)

    # Local dump
    _cleanup_download(config)

    # Progress state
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
            Delete NEED-owned schemata and tables, local dump and import state, then stop.

        OVERWRITE
            Delete all NEED-owned schemata and tables, then perform a fresh import.

        RESUME
            Skip completed stages. Interrupted non-resumable stages are cleaned
            and restarted from the beginning.
    """
    log = infdb.get_worker_logger()

    if not utils.if_active(LOADER_NAME, infdb):
        return True

    config = _get_config(infdb)

    # Setup directory before constructing ImportState, because the state file
    # itself lives inside this loader-owned directory.
    config["path_dump"].mkdir(parents=True, exist_ok=True)

    options = utils.get_import_options(infdb,LOADER_NAME)
    state = ImportState(path=config["state_file"], loader=LOADER_NAME)

    log.info("Starting NEED loader with mode '%s'", options.mode)

    # CLEAN means clean and stop.
    if options.mode == ImportMode.CLEAN:
        _clean_all(infdb, config, state)
        return True

    # OVERWRITE means clean everything and then start from scratch.
    if options.mode == ImportMode.OVERWRITE:
        _clean_all(infdb, config, state)

        # _clean_all removes the state file. Recreate the in-memory state object
        state = ImportState(path=config["state_file"], loader=LOADER_NAME)

    # SETUP
    utils.execute_stage(
        stage=ImportStage.SETUP,
        state=state,
        options=options,
        infdb=infdb,
        fn=lambda: _setup(config),
        resumable=False,
    )

    # DOWNLOAD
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

    # MODIFY
    # NEED has no data-modification stage.

    # IMPORT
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
