import logging
import multiprocessing as mp
import os
import re
from typing import Callable, List

from pyinfdb import InfDB
from pyinfdb.dependencies import DependencyError
from pyinfdb.source_views import configure_source_resolver

from src import (
    basemap,
    bkg,
    census2022_regional,
    dependencies,
    dwd,
    dwd_cdc,
    gebaeude_neuburg,
    import_state,
    infdb_fdw_setup,
    kwp_nrw,
    kwp_nrw_oberhausen,
    lod2,
    need,
    nrw_opencloud,
    opendata_bavaria,
    openmastr,
    openmeteo,
    osm,
    plz,
    tabula,
    utils,
    waermeatlas_hessen_bensheim,
    # wetterdienst,
)
from src import (
    census2022_2011 as census2022,
)

# Source names must match the YAML keys, not the Python module names.
LOADERS = [
    ("need", need.load),
    ("tabula", tabula.load),
    ("plz", plz.load),
    ("basemap", basemap.load),
    ("zensus_2022", census2022.load),
    ("zensus_2022_regional", census2022_regional.load),
    ("openmeteo", openmeteo.load),
    ("openmastr", openmastr.load),
    ("kwp-nrw", kwp_nrw.load),
    ("kwp-nrw-oberhausen", kwp_nrw_oberhausen.load),
    ("gebaeude-neuburg", gebaeude_neuburg.load),
    ("waermeatlas-hessen-bensheim", waermeatlas_hessen_bensheim.load),
    ("dwd", dwd.load),
    ("dwd-cdc", dwd_cdc.load),
    ("nrw-opencloud", nrw_opencloud.load),
    ("opendata_bavaria", opendata_bavaria.load),
    ("osm", osm.load),
    ("lod2", lod2.load),
]


def _load_source(infdb, source, load_fn, mode):
    config = infdb.get_config_value([infdb.get_toolname()])
    digest = import_state.config_hash(config, source, infdb.get_db_parameters_dict().get("epsg"))
    checkpoint = import_state.get_checkpoint(infdb, source)
    current_targets = import_state.source_targets(source, config)
    targets = import_state.merge_targets(checkpoint["targets"] if checkpoint else [], current_targets)
    import_state.mark_started(infdb, source, digest, targets)
    try:
        if mode == "update":
            # Remove partial/old outputs before loaders that append to existing tables.
            cleanup_targets = import_state.update_cleanup_targets(source, config, targets, load_fn)
            if cleanup_targets:
                import_state.drop_outputs(infdb, cleanup_targets)
        dependencies.preflight_import(infdb, source)
        try:
            result = load_fn(infdb)
        except SystemExit as exc:
            # Several existing loaders use sys.exit(0) instead of returning.
            if exc.code not in (None, 0):
                raise
            result = True
        if result is False:
            raise RuntimeError(f"Source {source} reported failure")
        if source == "lod2":
            # These derived tables must succeed before LoD2 can be skipped on resume.
            dependencies.preflight_lod2_derivation(infdb)
            dependencies.check_lod2_output_schema(infdb)
            utils.create_building_tables(infdb=infdb)
            dependencies.check_lod2_outputs(infdb)
        import_state.mark_finished(infdb, source, digest, True, current_targets)
    except BaseException:
        import_state.mark_finished(infdb, source, digest, False)
        raise


def _run_loader(source: str, load_fn: Callable[[InfDB], None], mode: str = "update") -> None:
    infdb = InfDB(tool_name="infdb-import", config_path="../configs/config-infdb-import.yml")
    try:
        _load_source(infdb, source, load_fn, mode)
    except BaseException:
        infdb.get_logger().exception("Error loading source %s", source)
        raise
    finally:
        try:
            infdb.stop_logger()
        finally:
            import gc

            gc.collect()


def _ensure_building_schema(infdb: InfDB, schema) -> None:
    if not isinstance(schema, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_$]*", schema):
        raise ValueError("sources.lod2.schema must be a non-empty unquoted SQL schema identifier")
    with infdb.connect() as db:
        db.execute_query(f'CREATE SCHEMA IF NOT EXISTS "{schema.lower()}";')


def _existing_citydb_has_buildings(infdb: InfDB) -> bool:
    # Match the actual helpers' dependencies and search_path resolution. An
    # absent/empty database is different from a partial or inaccessible CityDB.
    with infdb.connect() as db:
        rows = db.execute_query("""
            SELECT to_regclass('citydb.feature') IS NOT NULL,
                   to_regclass('citydb.property') IS NOT NULL,
                   to_regclass('citydb.geometry_data') IS NOT NULL,
                   to_regclass('citydb.address') IS NOT NULL,
                   COALESCE(to_regclass('feature') = to_regclass('citydb.feature')
                        AND to_regclass('property') = to_regclass('citydb.property')
                        AND to_regclass('geometry_data') = to_regclass('citydb.geometry_data'), FALSE);
        """)
        present = rows[0][:4]
        if not any(present):
            return False
        if not all(present):
            raise RuntimeError("Existing CityDB dependencies are incomplete or not resolved by search_path")
        has_buildings = db.execute_query(
            "SELECT EXISTS (SELECT 1 FROM citydb.feature WHERE objectclass_id IN (901, 902));"
        )[0][0]
        if has_buildings and not rows[0][4]:
            raise RuntimeError("Existing CityDB dependencies are incomplete or not resolved by search_path")
        return has_buildings


def _validate_import_config(config, mode):
    """Reject invalid/destructive combinations before opening a database session."""
    if mode == "remove":
        return
    sources = config.get("sources", {})
    building_schema = sources.get("lod2", {}).get("schema")
    lod2_active = sources.get("lod2", {}).get("status") == "active"
    if lod2_active and (
        not isinstance(building_schema, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_$]*", building_schema)
    ):
        raise ValueError("sources.lod2.schema must be a non-empty unquoted SQL schema identifier")
    if (
        mode == "clean"
        and sources.get("bkg", {}).get("status") != "active"
        and config.get("fdw", {}).get("status") != "active"
    ):
        scoped_active = [
            name for name in dependencies.SCOPED_SOURCES if sources.get(name, {}).get("status") == "active"
        ]
        dwd_scope = sources.get("dwd", {}).get("scope")
        if sources.get("dwd", {}).get("status") == "active" and (dwd_scope is None or bool(dwd_scope)):
            scoped_active.append("dwd")
        if lod2_active and any(
            sources.get("lod2", {}).get(region, {}).get("status") == "active"
            for region in ("nrw", "bavaria", "baden_wuerttemberg")
        ):
            scoped_active.append("lod2")
        if scoped_active:
            raise DependencyError(
                "clean requires active BKG or FDW boundaries for: " + ", ".join(sorted(scoped_active))
            )


def _run_import(infdb, db, mode, remove_source, config):
    _validate_import_config(config, mode)
    log = infdb.get_logger()
    sources = config.get("sources", {})
    epsg = infdb.get_db_parameters_dict().get("epsg")
    import_state.ensure_state(infdb)

    if mode == "remove":
        checkpoint = import_state.get_checkpoint(infdb, remove_source)
        targets = import_state.merge_targets(
            checkpoint["targets"] if checkpoint else [], import_state.source_targets(remove_source, config)
        )
        import_state.drop_outputs(infdb, targets, remove_source=remove_source)
        log.info("Removed source %s outputs and checkpoint", remove_source)
        return

    building_schema = sources.get("lod2", {}).get("schema")
    lod2_active = sources.get("lod2", {}).get("status") == "active"
    if mode == "clean":
        # Invalidate completion before destructive work, even if cleanup is interrupted.
        import_state.reset_checkpoints(infdb)
        log.info("Terminating other connections before schema cleanup...")
        db.execute_query("""SELECT pg_terminate_backend(pid)
                            FROM pg_stat_activity
                            WHERE pid <> pg_backend_pid() ;""")
        db.execute_query("DROP SCHEMA IF EXISTS opendata CASCADE;")
        db.execute_query("DROP SCHEMA IF EXISTS tmp_bld CASCADE;")
        db.execute_query("DROP TABLE IF EXISTS public.changelog CASCADE;")

    db.execute_query("CREATE SCHEMA IF NOT EXISTS opendata;")
    if lod2_active:
        _ensure_building_schema(infdb, building_schema)

    # Update must preserve changelog entries referenced by existing data.
    db.execute_sql_file("sql/changelog.sql")

    if infdb.get_config_value([infdb.get_toolname(), "fdw", "status"]) == "active":
        infdb_fdw_setup.setup_fdw(infdb)
    else:
        configure_source_resolver(db)

    def pending(source):
        digest = import_state.config_hash(config, source, epsg)
        checkpoint = import_state.get_checkpoint(infdb, source)
        active = sources.get(source, {}).get("status") == "active"
        run = import_state.should_run(mode, active, digest, checkpoint)
        if not active:
            log.info("Source %s: SKIPPED (inactive)", source)
        if active and not run:
            log.info("Skipping completed source %s (unchanged configuration)", source)
        return run

    # BKG supplies scope geometry to the other loaders and must finish first.
    if pending("bkg"):
        _load_source(infdb, "bkg", bkg.load, mode)

    mp.freeze_support()
    processes: List[mp.Process] = []
    process_results = []
    max_cores = infdb.get_config_value([infdb.get_toolname(), "multiproccesing", "max_cores"]) or 2
    limit = max(1, int(max_cores)) if utils.if_multiprocesing(infdb) else 1

    def finish_batch():
        for process in processes:
            process.join()
            process_results.append((process.name, process.exitcode))
            log.info(
                "Process %s done - status: %s, exit code: %s",
                process.name,
                "COMPLETED" if process.exitcode == 0 else "FAILED",
                process.exitcode,
            )
            process.close()
        processes.clear()

    try:
        for source, load_fn in LOADERS:
            if not pending(source):
                continue
            try:
                dependencies.preflight_import(infdb, source)
            except DependencyError as exc:
                log.error("Source %s blocked: %s", source, exc)
                process_results.append((source, 1))
                continue
            process = mp.Process(target=_run_loader, args=(source, load_fn, mode), name=source)
            process.start()
            processes.append(process)
            if len(processes) >= limit:
                finish_batch()
    finally:
        finish_batch()

    completed = [name for name, exitcode in process_results if exitcode == 0]
    log.info("Completed processes (%s/%s): %s", len(completed), len(process_results), ", ".join(completed))
    failed = [name for name, exitcode in process_results if exitcode != 0]
    if failed:
        raise RuntimeError("Failed sources: " + ", ".join(failed))

    if mode == "clean" and sources.get("lod2", {}).get("status") != "active":
        if building_schema and _existing_citydb_has_buildings(infdb):
            _ensure_building_schema(infdb, building_schema)
            utils.create_building_tables(infdb=infdb)
    log.info("Import mode %s finished", mode)
    log.info("Import completed without reported errors")


def main() -> None:
    # Preserve #111: no configuration or database access without this explicit opt-in.
    if os.environ.get("INFDB_IMPORT_REPLACE", "false").strip().lower() != "true":
        logging.basicConfig(level=logging.INFO)
        logging.getLogger(__name__).info(
            "Skipping infdb-import: INFDB_IMPORT_REPLACE is not true; existing data is preserved."
        )
        return

    infdb = InfDB(tool_name="infdb-import", config_path="../configs/config-infdb-import.yml")
    try:
        config = infdb.get_config_value([infdb.get_toolname()]) or {}
        mode, remove_source = import_state.resolve_mode(os.environ.get("INFDB_IMPORT_MODE"), config.get("mode"))
        if remove_source and remove_source not in {"bkg", *(source for source, _ in LOADERS)}:
            raise ValueError(f"Unknown import source: {remove_source}")
        _validate_import_config(config, mode)
        # A session lock protects checkpoints and outputs from simultaneous importer runs.
        # Clean uses this same session so its connection termination preserves the lock.
        with infdb.connect() as db:
            if not db.execute_query("SELECT pg_try_advisory_lock(168, 0);")[0][0]:
                raise RuntimeError("Another infdb-import is already running")
            try:
                _run_import(infdb, db, mode, remove_source, config)
            finally:
                db.execute_query("SELECT pg_advisory_unlock(168, 0);")
    finally:
        infdb.stop_logger()


if __name__ == "__main__":
    mp.set_start_method("spawn", force=True)
    mp.freeze_support()
    main()
