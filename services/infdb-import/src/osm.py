"""Stateful OpenStreetMap loader using pgosm-flex and scope clipping."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any

from pyinfdb import InfDB
from sqlalchemy import text

from . import utils
from .import_state import ImportMode, ImportStage, ImportState


LOADER_NAME = "osm"
PGOSM_IMAGE = "rustprooflabs/pgosm-flex"
PGOSM_CONTAINER = "infdb_pgosm"
PGOSM_VOLUME = "pgosm-data"
IDENTIFIER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
STAGE_ORDER = (
    ImportStage.SETUP,
    ImportStage.DOWNLOAD,
    ImportStage.MODIFY,
    ImportStage.IMPORT,
)


# Generic helpers
def _identifier(value: str, label: str) -> str:
    """Validate an SQL identifier before interpolating it into a query."""
    if not IDENTIFIER_RE.fullmatch(value):
        raise ValueError(f"Invalid PostgreSQL {label}: {value!r}")
    return value


def _quote_identifier(value: str) -> str:
    """Quote an SQL identifier for PostgreSQL."""
    return '"' + value.replace('"', '""') + '"'


def _write_json(path: Path, value: Any) -> None:
    """Write JSON atomically to avoid leaving a partial manifest."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    with temporary.open("w", encoding="utf-8") as stream:
        json.dump(value, stream, indent=2, sort_keys=True)
    os.replace(temporary, path)


def _read_json(path: Path) -> Any:
    with path.open("r", encoding="utf-8") as stream:
        return json.load(stream)


def _fingerprint(value: Any) -> str:
    """Hash normalized JSON to detect configuration changes."""
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _invalidate_from(
    state: ImportState,
    stage: ImportStage,
    infdb: InfDB,
    reason: str,
) -> None:
    """Invalidate a stage and every later stage that depends on it."""
    stages = state.state.setdefault("stages", {})
    changed = False
    for candidate in STAGE_ORDER[STAGE_ORDER.index(stage) :]:
        if stages.pop(str(candidate), None) is not None:
            changed = True
    if changed:
        state.state["last_completed_stage"] = None
        state.save()
        infdb.get_worker_logger().warning(
            "OSM: invalidated state from '%s': %s", stage, reason
        )


def _get_config(infdb: InfDB) -> dict[str, Any]:
    """Read loader settings and validate schema/table identifiers."""
    tool = infdb.get_toolname()
    source = [tool, "sources", LOADER_NAME]
    state_dir = Path(
        infdb.get_config_path([tool, "path", "opendata"], type="loader")
    ) / LOADER_NAME

    cfg: dict[str, Any] = {
        "staging_schema": str(
            infdb.get_config_value(source + ["staging_schema"]) or "osm"
        ),
        "target_schema": str(
            infdb.get_config_value(source + ["schema"]) or "opendata"
        ),
        "prefix": str(infdb.get_config_value(source + ["prefix"]) or "osm"),
        "srid": int(infdb.get_config_value(source + ["srid"]) or 25832),
        "region": str(
            infdb.get_config_value(source + ["region"]) or "europe/germany"
        ),
        "subregion": str(
            infdb.get_config_value(source + ["subregion"]) or "bayern"
        ),
        "layerset": str(
            infdb.get_config_value(source + ["layerset"]) or "everything"
        ),
        "ram": infdb.get_config_value(source + ["ram"]) or 8,
        "scope": infdb.get_config_value([tool, "scope"]) or [],
        "state_dir": state_dir,
        "state_file": state_dir / "import_state.json",
        "staging_manifest": state_dir / "staging_manifest.json",
        "clip_manifest": state_dir / "clip_manifest.json",
    }

    _identifier(cfg["staging_schema"], "staging schema")
    _identifier(cfg["target_schema"], "target schema")
    _identifier(cfg["prefix"], "table prefix")
    if cfg["staging_schema"] == cfg["target_schema"]:
        raise ValueError("OSM staging_schema and schema must be different")
    if cfg["staging_schema"] in {"public", "pg_catalog", "information_schema"}:
        raise ValueError(f"Unsafe OSM staging schema: {cfg['staging_schema']!r}")
    return cfg


def _staging_signature(cfg: dict[str, Any]) -> dict[str, Any]:
    """Settings that determine the downloaded and staged OSM dataset."""
    return {
        "staging_schema": cfg["staging_schema"],
        "srid": cfg["srid"],
        "region": cfg["region"],
        "subregion": cfg["subregion"],
        "layerset": cfg["layerset"],
    }


def _clip_signature(cfg: dict[str, Any]) -> dict[str, Any]:
    """Settings that determine the scope-clipped target tables."""
    return {
        "staging": _staging_signature(cfg),
        "target_schema": cfg["target_schema"],
        "prefix": cfg["prefix"],
        "srid": cfg["srid"],
        "scope": cfg["scope"],
    }


# pgosm-flex staging import
def _staging_is_populated(connection, schema: str) -> bool:
    """Check for the metadata table that identifies a completed staging import."""
    return bool(
        connection.execute(
            text(
                """
                SELECT 1
                FROM information_schema.tables
                WHERE table_schema = :schema
                  AND table_name = 'pgosm_flex'
                """
            ),
            {"schema": schema},
        ).scalar()
    )


def _wait_for_internal_postgres(
    container: str,
    logger,
    *,
    tries: int = 45,
    delay_seconds: int = 2,
) -> None:
    """Wait until PostgreSQL inside the helper container accepts connections."""
    for _ in range(tries):
        result = subprocess.run(
            ["docker", "exec", container, "pg_isready", "-q"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        if result.returncode == 0:
            return
        time.sleep(delay_seconds)
    raise TimeoutError(
        f"OSM: pgosm internal PostgreSQL was not ready after "
        f"{tries * delay_seconds} seconds"
    )


def _remove_helper_container() -> None:
    """Remove the known helper container, ignoring harmless cleanup errors."""
    subprocess.run(
        ["docker", "rm", "-f", PGOSM_CONTAINER],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def _write_docker_env_file(work_dir: Path, db_parameters: dict[str, Any]) -> Path:
    """Create a private temporary file for the container's database settings."""
    values = {
        "POSTGRES_HOST": db_parameters["host"],
        "POSTGRES_PORT": db_parameters["exposed_port"],
        "POSTGRES_DB": db_parameters["db"],
        "POSTGRES_USER": db_parameters["user"],
        "POSTGRES_PASSWORD": db_parameters["password"],
    }
    for key, value in values.items():
        if "\n" in str(value) or "\r" in str(value):
            raise ValueError(f"OSM: database value {key} contains a newline")

    handle = tempfile.NamedTemporaryFile(
        mode="w",
        encoding="utf-8",
        prefix="pgosm-env-",
        suffix=".tmp",
        dir=work_dir,
        delete=False,
    )
    try:
        for key, value in values.items():
            handle.write(f"{key}={value}\n")
    finally:
        handle.close()
    path = Path(handle.name)
    path.chmod(0o600)
    return path


def _run_pgosm_import(infdb: InfDB, cfg: dict[str, Any]) -> None:
    """Download/cache the PBF and import the full subregion into staging."""
    logger = infdb.get_worker_logger()
    env_file = _write_docker_env_file(
        cfg["state_dir"], infdb.get_db_parameters_dict()
    )
    _remove_helper_container()

    try:
        run_cmd = [
            "docker", "run", "-d", "--name", PGOSM_CONTAINER,
            "--add-host", "host.docker.internal:host-gateway",
            "--env-file", str(env_file),
            "-v", f"{PGOSM_VOLUME}:/app/output",
            PGOSM_IMAGE,
        ]
        if utils.do_cmd(infdb, run_cmd) != 0:
            raise RuntimeError("OSM: failed to start the pgosm-flex container")

        _wait_for_internal_postgres(PGOSM_CONTAINER, logger)
        logger.info(
            "OSM: importing the complete %s/%s subregion into staging schema '%s'.",
            cfg["region"],
            cfg["subregion"],
            cfg["staging_schema"],
        )
        exec_cmd = [
            "docker",
            "exec",
            _PGOSM_CONTAINER,
            "python3",
            "docker/pgosm_flex.py",
            f"--ram={cfg['ram']}",
            f"--region={cfg['region']}",
            f"--subregion={cfg['subregion']}",
            f"--layerset={cfg['layerset']}",
            f"--schema-name={cfg['staging_schema']}",
            f"--srid={cfg['srid']}",
        ]
        if utils.do_cmd(infdb, exec_cmd) != 0:
            raise RuntimeError("OSM: pgosm_flex.py import failed")
    finally:
        # Always remove the helper container and temporary credentials.
        _remove_helper_container()
        env_file.unlink(missing_ok=True)


def _clean_staging_schema(infdb: InfDB, schema: str) -> None:
    schema = _identifier(schema, "staging schema")
    with infdb.connect() as db:
        db.execute_query(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE;')


def _setup(infdb: InfDB, cfg: dict[str, Any]) -> None:
    cfg["state_dir"].mkdir(parents=True, exist_ok=True)
    with infdb.connect() as db:
        db.execute_query(
            f'CREATE SCHEMA IF NOT EXISTS "{cfg["target_schema"]}";'
        )


def _download_and_stage(infdb: InfDB, cfg: dict[str, Any]) -> None:
    """Run the inseparable pgosm download and staging-database import."""
    logger = infdb.get_worker_logger()
    engine = infdb.get_db_engine()
    signature = _staging_signature(cfg)
    signature_hash = _fingerprint(signature)

    with engine.connect() as connection:
        populated = _staging_is_populated(connection, cfg["staging_schema"])

    if populated:
        if cfg["staging_manifest"].is_file():
            saved = _read_json(cfg["staging_manifest"])
            if saved.get("fingerprint") != signature_hash:
                raise RuntimeError(
                    "OSM staging configuration changed. Run in overwrite mode "
                    "to rebuild the staging schema and cached download."
                )
        else:
            logger.warning(
                "OSM: adopting an existing staging schema created before state tracking."
            )
        _write_json(
            cfg["staging_manifest"],
            {"fingerprint": signature_hash, "configuration": signature},
        )
        return

    # Treat an incomplete staging schema as invalid and rebuild it.
    _clean_staging_schema(infdb, cfg["staging_schema"])
    _run_pgosm_import(infdb, cfg)

    with engine.connect() as connection:
        if not _staging_is_populated(connection, cfg["staging_schema"]):
            raise RuntimeError("OSM staging import completed without pgosm_flex metadata")

    _write_json(
        cfg["staging_manifest"],
        {"fingerprint": signature_hash, "configuration": signature},
    )


# Scope selection manifest
def _list_base_tables(connection, schema: str) -> list[str]:
    """List physical tables, excluding views and other relation types."""
    return list(
        connection.execute(
            text(
                """
                SELECT table_name
                FROM information_schema.tables
                WHERE table_schema = :schema
                  AND table_type = 'BASE TABLE'
                ORDER BY table_name
                """
            ),
            {"schema": schema},
        ).scalars().all()
    )


def _spatial_columns(connection, schema: str) -> dict[str, tuple[str, int]]:
    """Map each spatial table to its geometry column and declared SRID."""
    rows = connection.execute(
        text(
            """
            SELECT f_table_name, f_geometry_column, srid
            FROM geometry_columns
            WHERE f_table_schema = :schema
            """
        ),
        {"schema": schema},
    ).all()
    return {row[0]: (row[1], int(row[2])) for row in rows}


def _build_clip_manifest(infdb: InfDB, cfg: dict[str, Any]) -> None:
    """Record source-to-target mappings and the current scope geometry."""
    engine = infdb.get_db_engine()
    with engine.connect() as connection:
        if not _staging_is_populated(connection, cfg["staging_schema"]):
            raise RuntimeError("OSM staging schema is unavailable")
        tables = _list_base_tables(connection, cfg["staging_schema"])
        spatial = _spatial_columns(connection, cfg["staging_schema"])

    if not tables:
        raise RuntimeError("OSM staging schema contains no base tables")

    clip_wkt, _, _ = utils.get_clip_geometry(
        target_crs=cfg["srid"],
        infdb=infdb,
    )
    if not clip_wkt:
        raise RuntimeError("OSM scope geometry could not be resolved")

    mappings = []
    for table in tables:
        geometry = spatial.get(table)
        mappings.append(
            {
                "source": table,
                "destination": f"{cfg['prefix']}_{table}",
                "geometry_column": geometry[0] if geometry else None,
                "geometry_srid": geometry[1] if geometry else None,
            }
        )

    _write_json(
        cfg["clip_manifest"],
        {
            "fingerprint": _fingerprint(_clip_signature(cfg)),
            "staging_schema": cfg["staging_schema"],
            "target_schema": cfg["target_schema"],
            "prefix": cfg["prefix"],
            "srid": cfg["srid"],
            "scope_wkt": clip_wkt,
            "tables": mappings,
        },
    )


def _cleanup_modify(cfg: dict[str, Any]) -> None:
    cfg["clip_manifest"].unlink(missing_ok=True)


# Scoped target import
def _owned_targets_from_manifest(cfg: dict[str, Any]) -> tuple[str, list[str]]:
    """Return the target tables recorded by the previous clipping run."""
    if not cfg["clip_manifest"].is_file():
        return cfg["target_schema"], []
    manifest = _read_json(cfg["clip_manifest"])
    schema = str(manifest.get("target_schema") or cfg["target_schema"])
    targets = [
        str(item["destination"])
        for item in manifest.get("tables", [])
        if item.get("destination")
    ]
    return schema, targets


def _clean_scoped_targets(infdb: InfDB, cfg: dict[str, Any]) -> None:
    """Drop manifested targets and existing tables matching the current prefix."""
    engine = infdb.get_db_engine()
    schemas_and_tables: dict[str, set[str]] = {}

    manifest_schema, manifest_tables = _owned_targets_from_manifest(cfg)
    schemas_and_tables.setdefault(manifest_schema, set()).update(manifest_tables)

    current_schema = cfg["target_schema"]
    # Escape LIKE metacharacters so the prefix is matched literally.
    escaped_prefix = (
        cfg["prefix"].replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    )
    with engine.connect() as connection:
        current = connection.execute(
            text(
                """
                SELECT table_name
                FROM information_schema.tables
                WHERE table_schema = :schema
                  AND table_type = 'BASE TABLE'
                  AND table_name LIKE :pattern ESCAPE '\\'
                """
            ),
            {
                "schema": current_schema,
                "pattern": escaped_prefix + "\\_%",
            },
        ).scalars().all()
    schemas_and_tables.setdefault(current_schema, set()).update(current)

    for schema, tables in schemas_and_tables.items():
        _identifier(schema, "target schema")
        if not tables:
            continue
        with engine.begin() as connection:
            for table in sorted(tables):
                connection.exec_driver_sql(
                    f"DROP TABLE IF EXISTS {_quote_identifier(schema)}."
                    f"{_quote_identifier(table)} CASCADE"
                )

    scope_table = f"_{cfg['prefix']}_scope"
    with engine.begin() as connection:
        connection.exec_driver_sql(
            f"DROP TABLE IF EXISTS {_quote_identifier(current_schema)}."
            f"{_quote_identifier(scope_table)} CASCADE"
        )


def _import_scoped_tables(infdb: InfDB, cfg: dict[str, Any]) -> None:
    """Copy spatial tables clipped to scope and copy non-spatial tables in full."""
    logger = infdb.get_worker_logger()
    if not cfg["clip_manifest"].is_file():
        raise FileNotFoundError(f"OSM clip manifest is missing: {cfg['clip_manifest']}")
    manifest = _read_json(cfg["clip_manifest"])
    if manifest.get("fingerprint") != _fingerprint(_clip_signature(cfg)):
        raise RuntimeError("OSM clip manifest does not match the current configuration")

    staging_schema = _identifier(manifest["staging_schema"], "staging schema")
    target_schema = _identifier(manifest["target_schema"], "target schema")
    srid = int(manifest["srid"])
    mappings = manifest["tables"]
    scope_table = f"_{cfg['prefix']}_scope"
    engine = infdb.get_db_engine()

    with engine.connect() as connection:
        if not _staging_is_populated(connection, staging_schema):
            raise RuntimeError("OSM staging schema disappeared before scoped import")

    _clean_scoped_targets(infdb, cfg)

    with engine.begin() as connection:
        connection.exec_driver_sql(
            f"CREATE SCHEMA IF NOT EXISTS {_quote_identifier(target_schema)}"
        )
        # A temporary-in-purpose scope table supports spatial filtering.
        connection.exec_driver_sql(
            f"CREATE TABLE {_quote_identifier(target_schema)}."
            f"{_quote_identifier(scope_table)} (geom geometry(Geometry, {srid}))"
        )
        connection.execute(
            text(
                f"INSERT INTO {_quote_identifier(target_schema)}."
                f"{_quote_identifier(scope_table)} (geom) "
                f"VALUES (ST_GeomFromText(:wkt, {srid}))"
            ),
            {"wkt": manifest["scope_wkt"]},
        )
        connection.exec_driver_sql(
            f"CREATE INDEX ON {_quote_identifier(target_schema)}."
            f"{_quote_identifier(scope_table)} USING GIST (geom)"
        )

    clipped = 0
    copied = 0
    try:
        for item in mappings:
            source = item["source"]
            destination = item["destination"]
            geom_col = item.get("geometry_column")
            geom_srid = item.get("geometry_srid")

            source_ref = (
                f"{_quote_identifier(staging_schema)}.{_quote_identifier(source)}"
            )
            destination_ref = (
                f"{_quote_identifier(target_schema)}.{_quote_identifier(destination)}"
            )
            scope_ref = (
                f"{_quote_identifier(target_schema)}.{_quote_identifier(scope_table)}"
            )

            with engine.begin() as connection:
                if geom_col:
                    quoted_geom = _quote_identifier(geom_col)
                    # Transform the scope when source and target SRIDs differ.
                    if geom_srid and int(geom_srid) > 0 and int(geom_srid) != srid:
                        target_geom = f"t.{quoted_geom}"
                        scope_geom = f"ST_Transform(s.geom, {int(geom_srid)})"
                    else:
                        target_geom = f"ST_SetSRID(t.{quoted_geom}, {srid})"
                        scope_geom = "s.geom"
                    connection.exec_driver_sql(
                        f"CREATE TABLE {destination_ref} AS "
                        f"SELECT t.* FROM {source_ref} AS t "
                        f"JOIN {scope_ref} AS s "
                        f"ON ST_Intersects({target_geom}, {scope_geom})"
                    )
                    connection.exec_driver_sql(
                        f"CREATE INDEX ON {destination_ref} USING GIST ({quoted_geom})"
                    )
                    clipped += 1
                else:
                    connection.exec_driver_sql(
                        f"CREATE TABLE {destination_ref} AS SELECT * FROM {source_ref}"
                    )
                    copied += 1
    finally:
        # Remove the scope table even if a table copy fails.
        with engine.begin() as connection:
            connection.exec_driver_sql(
                f"DROP TABLE IF EXISTS {_quote_identifier(target_schema)}."
                f"{_quote_identifier(scope_table)}"
            )

    with infdb.connect() as db:
        db.execute_query("DROP SCHEMA IF EXISTS pgosm CASCADE;")

    logger.info(
        "OSM: %d spatial tables clipped and %d non-spatial tables copied into '%s'.",
        clipped,
        copied,
        target_schema,
    )


def _target_import_is_complete(infdb: InfDB, cfg: dict[str, Any]) -> bool:
    """Check whether every target table recorded in the manifest still exists."""
    if not cfg["clip_manifest"].is_file():
        return False
    manifest = _read_json(cfg["clip_manifest"])
    expected = {item["destination"] for item in manifest.get("tables", [])}
    if not expected:
        return False
    engine = infdb.get_db_engine()
    with engine.connect() as connection:
        actual = set(_list_base_tables(connection, manifest["target_schema"]))
    return expected.issubset(actual)


# Mode handling and entry point
def _repair_state(infdb: InfDB, cfg: dict[str, Any], state: ImportState) -> None:
    """Invalidate completed stages if their required database artifacts are missing."""
    engine = infdb.get_db_engine()
    if state.is_complete(ImportStage.DOWNLOAD):
        with engine.connect() as connection:
            staging_ok = _staging_is_populated(connection, cfg["staging_schema"])
        if not staging_ok or not cfg["staging_manifest"].is_file():
            _invalidate_from(
                state,
                ImportStage.DOWNLOAD,
                infdb,
                "staging schema or staging manifest is missing",
            )
        else:
            saved = _read_json(cfg["staging_manifest"])
            if saved.get("fingerprint") != _fingerprint(_staging_signature(cfg)):
                raise RuntimeError(
                    "OSM staging configuration changed. Use overwrite mode to rebuild it."
                )

    if state.is_complete(ImportStage.MODIFY):
        valid_manifest = cfg["clip_manifest"].is_file()
        if valid_manifest:
            saved = _read_json(cfg["clip_manifest"])
            valid_manifest = saved.get("fingerprint") == _fingerprint(
                _clip_signature(cfg)
            )
        if not valid_manifest:
            _invalidate_from(
                state,
                ImportStage.MODIFY,
                infdb,
                "scope/configuration changed or clip manifest is missing",
            )

    if state.is_complete(ImportStage.IMPORT) and not _target_import_is_complete(
        infdb, cfg
    ):
        _invalidate_from(
            state,
            ImportStage.IMPORT,
            infdb,
            "one or more scoped target tables are missing",
        )


def _clean_all(infdb: InfDB, cfg: dict[str, Any], state: ImportState) -> None:
    """Remove loader-owned database objects, cache files, and import state."""
    logger = infdb.get_worker_logger()
    logger.info("OSM: cleaning database targets, staging data, cache, and state.")

    _remove_helper_container()
    _clean_scoped_targets(infdb, cfg)

    staging_schemas = {cfg["staging_schema"]}
    if cfg["staging_manifest"].is_file():
        old = _read_json(cfg["staging_manifest"]).get("configuration", {})
        if old.get("staging_schema"):
            staging_schemas.add(str(old["staging_schema"]))
    for schema in staging_schemas:
        _clean_staging_schema(infdb, schema)

    with infdb.connect() as db:
        db.execute_query("DROP SCHEMA IF EXISTS pgosm CASCADE;")

    # This loader owns the volume containing the cached .osm.pbf download.
    subprocess.run(
        ["docker", "volume", "rm", "-f", PGOSM_VOLUME],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

    state.reset(remove_file=True)
    if cfg["state_dir"].exists():
        shutil.rmtree(cfg["state_dir"])
    logger.info("OSM: cleanup completed.")


def load(infdb: InfDB) -> bool:
    """Load OSM through SETUP, DOWNLOAD, MODIFY, and IMPORT stages.

    RESUME is the default mode; OVERWRITE rebuilds loader data, and CLEAN
    removes it. DOWNLOAD combines the PBF download with staging import, so the
    database stage is non-resumable, while its Docker cache survives failures.
    """
    logger = infdb.get_worker_logger()
    if not utils.if_active(LOADER_NAME, infdb):
        return True

    try:
        cfg = _get_config(infdb)
        cfg["state_dir"].mkdir(parents=True, exist_ok=True)
        options = utils.get_import_options(infdb, LOADER_NAME)
        state = ImportState(path=cfg["state_file"], loader=LOADER_NAME)
        logger.info("Starting OSM loader with mode '%s'.", options.mode)

        if options.mode == ImportMode.CLEAN:
            _clean_all(infdb, cfg, state)
            return True

        if options.mode == ImportMode.OVERWRITE:
            _clean_all(infdb, cfg, state)
            cfg["state_dir"].mkdir(parents=True, exist_ok=True)
            state = ImportState(path=cfg["state_file"], loader=LOADER_NAME)
        else:
            _repair_state(infdb, cfg, state)

        # Run each lifecycle stage through the shared import-state machinery.
        utils.execute_stage(
            stage=ImportStage.SETUP,
            state=state,
            options=options,
            infdb=infdb,
            fn=lambda: _setup(infdb, cfg),
            resumable=False,
        )
        utils.execute_stage(
            stage=ImportStage.DOWNLOAD,
            state=state,
            options=options,
            infdb=infdb,
            fn=lambda: _download_and_stage(infdb, cfg),
            cleanup_fn=lambda: _clean_staging_schema(
                infdb, cfg["staging_schema"]
            ),
            resumable=False,
        )
        utils.execute_stage(
            stage=ImportStage.MODIFY,
            state=state,
            options=options,
            infdb=infdb,
            fn=lambda: _build_clip_manifest(infdb, cfg),
            cleanup_fn=lambda: _cleanup_modify(cfg),
            resumable=False,
        )
        utils.execute_stage(
            stage=ImportStage.IMPORT,
            state=state,
            options=options,
            infdb=infdb,
            fn=lambda: _import_scoped_tables(infdb, cfg),
            cleanup_fn=lambda: _clean_scoped_targets(infdb, cfg),
            resumable=False,
        )

        logger.info("OSM data loaded successfully.")
        return True
    except Exception as err:
        logger.exception("An error occurred while processing OSM data: %s", err)
        raise