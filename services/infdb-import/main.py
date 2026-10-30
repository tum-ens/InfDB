import multiprocessing as mp
import sys
from typing import Callable, List

from pyinfdb import InfDB, mask_db_params

from src import (
    basemap,
    bkg,
    census2022_2011,
    dwd,
    gebaeude_neuburg,
    infdb_fdw_setup,
    kwp_nrw,
    kwp_nrw_oberhausen,
    lod2,
    need,
    nrw_opencloud,
    opendata_bavaria,
    openmeteo,
    osm,
    plz,
    tabula,
    utils,
    waermeatlas_hessen_bensheim,
    # wetterdienst,
)

# ============================== Entry Point ============================


def _run_loader(load_fn: Callable[[InfDB], None]) -> None:
    infdb = InfDB(tool_name="infdb-import", config_path="../configs/config-infdb-import.yml")
    try:
        load_fn(infdb)
    except Exception as e:
        # Log the exception before cleanup
        try:
            log = infdb.get_logger()
            log.error(f"Error in {load_fn.__name__}: {e}", exc_info=True)
        except Exception:
            pass
        raise
    finally:
        # Ensure proper cleanup to prevent semaphore leaks
        try:
            infdb.stop_logger()
        except Exception:
            pass
        # Force garbage collection to clean up any remaining references
        import gc

        gc.collect()


def _run_step(name: str, step: Callable[[InfDB], None], infdb: InfDB) -> tuple[str, int]:
    """Runs an import step in the main process and returns (name, exit code) for the summary.

    A failed step is logged and reported as failed; the import continues with the remaining steps.
    """
    try:
        step(infdb)
    except Exception:
        infdb.get_logger().error("Step %s failed (see error above); continuing with the remaining steps", name)
        return name, 1
    return name, 0


def main() -> None:
    """Bootstraps loader and spawns data-loading processes.

    Behavior preserved:
    - Uses InfDB for config and centralized logging (queue listener).
    - Optionally downloads the 'opendata' package when active.
    - Keeps schema 'opendata'; each loader replaces its own tables.
    - Launches the original set of processes; respects utils.if_multiprocesing() to serialize.
    - Stops the queue listener at the end.
    """

    # Bootstrap InfDB (provides package config + central logging)
    infdb = InfDB(tool_name="infdb-import", config_path="../configs/config-infdb-import.yml")

    # Root logger and the running QueueListener (started by InfdbLogger internally)
    log = infdb.get_logger()

    log.info("Starting loader.............................................")
    log.info("-------------------------------------------------------------")
    log.info("-------------------------------------------------------------")

    # Download opendata package for development directly (original guard)
    # if utils.if_active("package", infdb):00
    #     package.load(infdb)

    # Check whether the database is available before continuing.
    log.info(f"Database parameters: {mask_db_params(infdb.get_db_parameters_dict())}")
    log.info("Checking database availability...")
    utils.wait_for_database(infdb)

    # Set up Foreign Data Wrapper (FDW) if active; configured at infdb-import.fdw, beside the sources
    if infdb.get_config_value([infdb.get_toolname(), "fdw", "status"]) == "active":
        log.info("Setting up Foreign Data Wrapper (FDW)...")
        try:
            infdb_fdw_setup.setup_fdw(infdb)
            log.info("FDW setup completed successfully")
        except Exception as e:
            log.error(f"FDW setup failed: {str(e)}")
            raise

    log.info("Terminating other connections to avoid deadlocks during table replacement...")
    with infdb.connect() as db:
        db.execute_query("""SELECT pg_terminate_backend(pid)
                            FROM pg_stat_activity
                            WHERE pid <> pg_backend_pid() ;""")

    # "opendata" is not dropped up front: loaders replace their own tables, so a
    # failed download or loader keeps the previous data. "tmp_bld" is obsolete.
    log.info("Dropping obsolete schema tmp_bld...")
    with infdb.connect() as db:  # InfdbClient context
        db.execute_query("DROP SCHEMA IF EXISTS tmp_bld CASCADE;")

    # Run sql script to create changelog table and function
    log.info("Setting up changelog table and function...")
    with infdb.connect() as db:
        db.execute_sql_file("sql/changelog.sql")

    # Loaders write into these schemas; without bkg nothing else created "opendata" (#174).
    utils.ensure_source_schemas(infdb)

    # Ensure that administrative areas are loaded for scope. A failure is reported in the
    # summary; the loaders still run with the boundaries already in the database.
    bkg_result = _run_step("bkg", bkg.load, infdb)

    # Launch data loading in parallel
    mp.freeze_support()
    processes: List[mp.Process] = []
    processes.append(mp.Process(target=_run_loader, args=(need.load,), name="need"))
    processes.append(mp.Process(target=_run_loader, args=(tabula.load,), name="tabula"))
    processes.append(mp.Process(target=_run_loader, args=(plz.load,), name="plz"))
    processes.append(mp.Process(target=_run_loader, args=(basemap.load,), name="basemap"))
    processes.append(mp.Process(target=_run_loader, args=(census2022_2011.load,), name="census2022_2011"))
    processes.append(mp.Process(target=_run_loader, args=(openmeteo.load,), name="openmeteo"))
    processes.append(mp.Process(target=_run_loader, args=(kwp_nrw.load,), name="kwp_nrw"))
    processes.append(mp.Process(target=_run_loader, args=(kwp_nrw_oberhausen.load,), name="kwp_nrw_oberhausen"))
    processes.append(mp.Process(target=_run_loader, args=(gebaeude_neuburg.load,), name="gebaeude-neuburg"))
    processes.append(
        mp.Process(target=_run_loader, args=(waermeatlas_hessen_bensheim.load,), name="waermeatlas_hessen_bensheim")
    )
    processes.append(mp.Process(target=_run_loader, args=(dwd.load,), name="dwd"))
    # processes.append(mp.Process(target=_run_loader, args=(wetterdienst.load,), name="wetterdienst"))
    processes.append(mp.Process(target=_run_loader, args=(nrw_opencloud.load,), name="nrw_opencloud"))
    processes.append(mp.Process(target=_run_loader, args=(opendata_bavaria.load,), name="opendata_bavaria"))
    processes.append(mp.Process(target=_run_loader, args=(osm.load,), name="osm"))
    processes.append(mp.Process(target=_run_loader, args=(lod2.load,), name="lod2"))

    for process in processes:
        process.start()
        if not utils.if_multiprocesing(infdb):
            process.join()
            log.info("Process %s done", process.name)
    log.info("Processes started")

    # Wait for all processes to finish and collect status
    process_results = []
    for cnt, process in enumerate(processes, 1):
        process.join()
        exitcode = process.exitcode
        status = "OK" if exitcode == 0 else "FAILED"
        log.info("Process %s done (%d out of %d) - status: %s", process.name, cnt, len(processes), status)
        process_results.append((process.name, exitcode))
        # Explicitly close the process to release resources
        process.close()

    # Create flat building tables (building_view + building_surface) directly
    # from citydb using the fortiss method.
    building_tables_result = _run_step("building_tables", utils.create_building_tables, infdb)

    # Summarize successes and failures using stored results
    results = [bkg_result, *process_results, building_tables_result]
    successful = [name for name, exitcode in results if exitcode == 0]
    failed = [name for name, exitcode in results if exitcode != 0]

    if successful:
        log.info("Successful processes (%d/%d): %s", len(successful), len(results), ", ".join(successful))
    else:
        log.warning("No processes completed successfully.")

    if failed:
        log.error("Failed processes (%d/%d): %s", len(failed), len(results), ", ".join(failed))
    else:
        log.info("No processes failed.")

    # Stop the central listener explicitly
    log.info("Processes done")
    infdb.stop_logger()

    # Clean up remaining multiprocessing resources
    import gc

    gc.collect()

    # Give time for cleanup to complete
    import time

    time.sleep(0.1)

    # Exit non-zero so docker compose and CI can detect failed loaders
    if failed:
        sys.exit(1)


if __name__ == "__main__":
    mp.set_start_method("spawn", force=True)
    mp.freeze_support()
    main()
