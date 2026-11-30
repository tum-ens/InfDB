#!/usr/bin/env python3
"""Prepare AGS-scoped local staging tables for the InfDB linear pipeline.

The source remains authoritative. This script uses the configured destination
FDW server to create small local staging tables and then adds indexes and
ANALYZE metadata. It does not drop source schemas or recreate FDW servers.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import time
import uuid
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class StageRelation:
    source_schema: str
    source_relation: str
    destination_relation: str
    destination_schema: str
    ags_column: str | None = None
    custom_sql: str | None = None
    indexes: tuple[str, ...] = ()


def _quote_literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _index_name(relation: str, relation_number: int, index_number: int) -> str:
    return f"{relation}_{relation_number:02d}_{index_number:02d}_idx"


def _versioned_stage_schemas(stage_build_id: str) -> tuple[str, str]:
    suffix = stage_build_id.replace("-", "")
    return f"opendata_stage_{suffix}", f"citydb_stage_{suffix}"


def _reuse_check_sql(
    ags: str,
    snapshot: str,
    pipeline: str,
    simulation_year: int,
    relation_count: int,
    source_import_run_id: str | None = None,
) -> str:
    import_filter = f"AND source_import_run_id={_quote_literal(source_import_run_id)} " if source_import_run_id else ""
    return (
        f"SELECT (SELECT count(*)={relation_count} "
        "AND count(DISTINCT stage_build_id)=1 FROM infdb_metadata.provider_coverage "
        f"WHERE ags={_quote_literal(ags)} "
        f"AND source_snapshot={_quote_literal(snapshot)} "
        f"AND pipeline_version={_quote_literal(pipeline)} "
        f"AND simulation_year={simulation_year} {import_filter})"
    )


def _build_linear_relations(ags: str, simulation_year: int = 2023) -> list[StageRelation]:
    ags_literal = _quote_literal(ags)
    weather_start = f"{simulation_year}-01-01"
    weather_end = f"{simulation_year + 1}-01-01"
    census = (
        "zensus_2022_bevoelkerungszahl",
        "zensus_2022_durchschn_haushaltsgroesse",
        "zensus_2022_gebaeude_baujahr_mikrozensus",
        "zensus_2022_gebaeude_typ_groesse",
    )
    relations = [
        StageRelation(
            "opendata_fdw",
            "grid_cells",
            "grid_cells",
            "opendata_stage",
            indexes=("USING GIST (geom)", "(name)", "(x_mp)", "(y_mp)"),
        ),
        StageRelation(
            "opendata_fdw", "bkg_vg5000_gem", "bkg_vg5000_gem", "opendata_stage", indexes=("USING GIST (geom)", "(ags)")
        ),
        StageRelation(
            "opendata_fdw",
            "building_view",
            "building_view",
            "opendata_stage",
            ags_column="gemeindeschluessel",
            indexes=("(objectid)", "(gemeindeschluessel)", "USING GIST (geometry)"),
        ),
        StageRelation(
            "opendata_fdw",
            "building_surface",
            "building_surface",
            "opendata_stage",
            ags_column="gemeindeschluessel",
            indexes=("USING GIST (geometry)", "(building_objectid)", "(gemeindeschluessel)"),
        ),
        StageRelation(
            "opendata_fdw", "postcodes_germany", "postcodes_germany", "opendata_stage", indexes=("USING GIST (geom)",)
        ),
        StageRelation(
            "opendata_fdw",
            "basemap_verkehrslinie",
            "basemap_verkehrslinie",
            "opendata_stage",
            custom_sql=(
                "SELECT v.* FROM opendata_fdw.basemap_verkehrslinie v "
                "JOIN opendata_fdw.bkg_vg5000_gem g "
                "ON ST_Intersects(v.geom, g.geom) "
                f"WHERE g.ags = {ags_literal}"
            ),
            indexes=("USING GIST (geom)",),
        ),
        StageRelation("opendata_fdw", "openmeteo_ts_metadata", "openmeteo_ts_metadata", "opendata_stage"),
        StageRelation(
            "opendata_fdw",
            "openmeteo_ts_data",
            "openmeteo_ts_data",
            "opendata_stage",
            custom_sql=(
                "SELECT d.* FROM opendata_fdw.openmeteo_ts_data d "
                "JOIN opendata_fdw.openmeteo_ts_metadata m "
                "ON m.id = d.ts_metadata_id "
                "WHERE m.name = 'openmeteo_hourly_temperature_2m' "
                f"AND d.time >= TIMESTAMP '{weather_start}' "
                f"AND d.time < TIMESTAMP '{weather_end}'"
            ),
            indexes=("(ts_metadata_id, time)",),
        ),
        StageRelation(
            "opendata_fdw", "tabula_type_elements", "tabula_type_elements", "opendata_stage", indexes=("(element_id)",)
        ),
        StageRelation(
            "opendata_fdw",
            "tabula_layers",
            "tabula_layers",
            "opendata_stage",
            indexes=("(element_id)", "(material_id)"),
        ),
        StageRelation(
            "opendata_fdw", "tabula_materials", "tabula_materials", "opendata_stage", indexes=("(material_id)",)
        ),
    ]
    for relation in census:
        relations.append(
            StageRelation(
                "opendata_fdw",
                relation,
                relation,
                "opendata_stage",
                indexes=("(x_mp, y_mp, resolution_meters)", "USING GIST (geom)"),
            )
        )

    relations.append(
        StageRelation(
            "citydb_fdw",
            "feature",
            "feature",
            "citydb_stage",
            custom_sql=(
                "SELECT f.* FROM citydb_fdw.feature f "
                "JOIN opendata_fdw.building_view bv ON bv.feature_id = f.id "
                f"WHERE bv.gemeindeschluessel = {ags_literal} "
                "UNION "
                "SELECT f.* FROM citydb_fdw.feature f "
                "JOIN opendata_fdw.building_surface bs ON bs.surface_gmlid = f.objectid "
                f"WHERE bs.gemeindeschluessel = {ags_literal}"
            ),
            indexes=("(id)", "(objectid)", "USING GIST (envelope)"),
        )
    )
    relations.append(
        StageRelation(
            "citydb_fdw",
            "property",
            "property",
            "citydb_stage",
            custom_sql=(
                "SELECT p.* FROM citydb_fdw.property p "
                "JOIN opendata_fdw.building_view bv ON bv.feature_id = p.feature_id "
                f"WHERE bv.gemeindeschluessel = {ags_literal} "
                "AND p.val_address_id IS NOT NULL "
                "UNION "
                "SELECT p.* FROM citydb_fdw.property p "
                "JOIN citydb_fdw.feature f ON f.id = p.feature_id "
                "JOIN opendata_fdw.building_surface bs ON bs.surface_gmlid = f.objectid "
                f"WHERE bs.gemeindeschluessel = {ags_literal} "
                "AND p.name = 'Flaeche'"
            ),
            indexes=("(feature_id)", "(val_address_id)", "(val_feature_id)"),
        )
    )
    relations.append(
        StageRelation(
            "citydb_fdw",
            "address",
            "address",
            "citydb_stage",
            custom_sql=(
                "SELECT a.* FROM citydb_fdw.address a "
                "WHERE a.id IN ("
                "SELECT p.val_address_id FROM citydb_fdw.property p "
                "JOIN opendata_fdw.building_view bv ON bv.feature_id = p.feature_id "
                f"WHERE bv.gemeindeschluessel = {ags_literal} "
                "AND p.val_address_id IS NOT NULL)"
            ),
            indexes=("(id)", "(street)", "(house_number)", "(zip_code)"),
        )
    )
    return relations


def _psql(prefix: list[str], sql: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(prefix + ["-v", "ON_ERROR_STOP=1", "-c", sql], text=True, capture_output=True)


def _relation_select_sql(spec: StageRelation, ags: str) -> str:
    select_sql = spec.custom_sql
    if select_sql is None:
        select_sql = f"SELECT * FROM {spec.source_schema}.{spec.source_relation}"
        if spec.ags_column:
            select_sql += f" WHERE {spec.ags_column} = {_quote_literal(ags)}"
    return select_sql


def _preflight(
    prefix: list[str], env: dict[str, str], args: argparse.Namespace, relations: list[StageRelation]
) -> dict:
    """Measure scoped source rows without copying them to the destination."""
    estimates: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for spec in relations:
        key = (spec.destination_schema, spec.destination_relation)
        if key in seen:
            continue
        seen.add(key)
        source_sql = _relation_select_sql(spec, args.ags)
        source_sql = source_sql.replace("opendata_fdw.", "opendata.").replace("citydb_fdw.", "citydb.")
        query = f"SELECT count(*), COALESCE(sum(pg_column_size(q)), 0) FROM ({source_sql}) AS q;"
        proc = subprocess.run(
            prefix + ["-v", "ON_ERROR_STOP=1", "-At", "-F", "|", "-c", query], text=True, capture_output=True, env=env
        )
        if proc.returncode:
            raise RuntimeError(f"Preflight failed for {spec.source_relation}: {proc.stderr.strip()}")
        try:
            rows, measured_bytes = (int(value) for value in proc.stdout.strip().split("|", 1))
        except (ValueError, TypeError) as exc:
            raise RuntimeError(f"Could not parse preflight result for {spec.source_relation}") from exc
        estimates.append(
            {
                "destination_relation": f"{spec.destination_schema}.{spec.destination_relation}",
                "source_relation": f"{spec.source_schema}.{spec.source_relation}",
                "selected_by_ags": (
                    spec.ags_column is not None
                    or "gemeindeschluessel" in (spec.custom_sql or "").lower()
                    or "g.ags" in (spec.custom_sql or "").lower()
                ),
                "estimated_rows": rows,
                "measured_tuple_bytes": measured_bytes,
            }
        )
    raw_bytes = sum(item["measured_tuple_bytes"] for item in estimates)
    return {
        "measured_tuple_bytes": raw_bytes,
        "budget_with_3x_headroom": raw_bytes * 3,
        "relations": estimates,
        "note": (
            "Tuple bytes are measured at the source; destination indexes, TOAST, WAL, "
            "and storage overhead may increase actual disk use."
        ),
    }


def _create_metadata_table(prefix: list[str], env: dict[str, str]) -> None:
    sql = """
CREATE SCHEMA IF NOT EXISTS infdb_metadata;
CREATE TABLE IF NOT EXISTS infdb_metadata.provider_coverage (
    provider_schema text NOT NULL,
    relation_name text NOT NULL,
    ags text NOT NULL,
    updated_at timestamp NOT NULL,
    provider_type text NOT NULL DEFAULT 'local_materialized',
    source_snapshot text,
    pipeline_version text,
    simulation_year integer,
    estimated_bytes bigint,
    checksum text,
    expires_at timestamp,
    stage_build_id uuid,
    source_import_run_id uuid
);
ALTER TABLE infdb_metadata.provider_coverage
    ADD COLUMN IF NOT EXISTS provider_type text NOT NULL DEFAULT 'local_materialized',
    ADD COLUMN IF NOT EXISTS source_snapshot text,
    ADD COLUMN IF NOT EXISTS pipeline_version text,
    ADD COLUMN IF NOT EXISTS simulation_year integer,
    ADD COLUMN IF NOT EXISTS estimated_bytes bigint,
    ADD COLUMN IF NOT EXISTS checksum text,
    ADD COLUMN IF NOT EXISTS expires_at timestamp,
    ADD COLUMN IF NOT EXISTS stage_build_id uuid,
    ADD COLUMN IF NOT EXISTS source_import_run_id uuid;
CREATE UNIQUE INDEX IF NOT EXISTS provider_coverage_unique
ON infdb_metadata.provider_coverage
(provider_schema, relation_name, ags, source_snapshot, pipeline_version);
CREATE TABLE IF NOT EXISTS infdb_metadata.linear_stage_builds (
    stage_build_id uuid PRIMARY KEY,
    ags text NOT NULL,
    simulation_year integer NOT NULL,
    pipeline_version text NOT NULL,
    source_snapshot text NOT NULL,
    source_import_run_id uuid,
    source_baseline_id uuid,
    source_revision_kind text NOT NULL DEFAULT 'import_run',
    opendata_schema text NOT NULL,
    citydb_schema text NOT NULL,
    status text NOT NULL CHECK (status IN ('building', 'materialized', 'validated', 'failed', 'retired')),
    started_at timestamptz NOT NULL DEFAULT now(),
    completed_at timestamptz,
    validated_at timestamptz,
    error text
);
ALTER TABLE infdb_metadata.linear_stage_builds
    ALTER COLUMN source_import_run_id DROP NOT NULL,
    ADD COLUMN IF NOT EXISTS source_baseline_id uuid,
    ADD COLUMN IF NOT EXISTS source_revision_kind text NOT NULL DEFAULT 'import_run';
CREATE INDEX IF NOT EXISTS linear_stage_builds_lookup
ON infdb_metadata.linear_stage_builds
(ags, simulation_year, pipeline_version, source_revision_kind, status);
ALTER TABLE infdb_metadata.provider_coverage
    ADD COLUMN IF NOT EXISTS source_baseline_id uuid;
CREATE TABLE IF NOT EXISTS infdb_metadata.linear_stage_relations (
    stage_build_id uuid NOT NULL REFERENCES infdb_metadata.linear_stage_builds(stage_build_id) ON DELETE CASCADE,
    schema_name text NOT NULL,
    relation_name text NOT NULL,
    source_relation text NOT NULL,
    row_count bigint NOT NULL,
    total_bytes bigint NOT NULL,
    indexes jsonb NOT NULL DEFAULT '[]'::jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (stage_build_id, schema_name, relation_name)
);
"""
    result = subprocess.run(prefix + ["-v", "ON_ERROR_STOP=1", "-c", sql], text=True, capture_output=True, env=env)
    if result.returncode:
        raise RuntimeError(result.stderr.strip())


def _latest_source_import(args: argparse.Namespace) -> str:
    """Read the source database's latest import revision and require success."""
    prefix = [
        "psql",
        "-h",
        args.source_host,
        "-p",
        str(args.source_port),
        "-U",
        args.source_user,
        "-d",
        args.source_database,
    ]
    env = os.environ.copy()
    if args.source_password:
        env["PGPASSWORD"] = args.source_password
    else:
        env.pop("PGPASSWORD", None)
    sql = (
        "SELECT import_run_id::text || '|' || status "
        "FROM infdb_metadata.import_runs ORDER BY started_at DESC, import_run_id DESC LIMIT 1;"
    )
    proc = subprocess.run(prefix + ["-v", "ON_ERROR_STOP=1", "-At", "-c", sql], text=True, capture_output=True, env=env)
    if proc.returncode:
        raise RuntimeError("Could not read source import revision: " + proc.stderr.strip())
    latest = proc.stdout.strip()
    if "|" not in latest:
        raise RuntimeError("No source import revision is recorded; run the updated infdb-import first")
    revision, status = latest.rsplit("|", 1)
    if status != "succeeded":
        raise RuntimeError(f"Latest source import revision {revision} is {status}; refusing to stage partial data")
    if args.source_import_run_id and args.source_import_run_id != revision:
        raise RuntimeError(f"Requested source import revision {args.source_import_run_id} is not latest ({revision})")
    return revision


def _source_prefix_env(args: argparse.Namespace) -> tuple[list[str], dict[str, str]]:
    prefix = [
        "psql",
        "-h",
        args.source_host,
        "-p",
        str(args.source_port),
        "-U",
        args.source_user,
        "-d",
        args.source_database,
    ]
    env = os.environ.copy()
    if args.source_password:
        env["PGPASSWORD"] = args.source_password
    else:
        env.pop("PGPASSWORD", None)
    return prefix, env


def _register_source_baseline(args: argparse.Namespace) -> str:
    """Register the already-loaded source as a legacy baseline, not an import run."""
    baseline_id = str(uuid.uuid4())
    prefix, env = _source_prefix_env(args)
    sql = f"""
CREATE SCHEMA IF NOT EXISTS infdb_metadata;
CREATE TABLE IF NOT EXISTS infdb_metadata.source_baselines (
    baseline_id uuid PRIMARY KEY,
    source_database text NOT NULL,
    source_snapshot text NOT NULL UNIQUE,
    registered_at timestamptz NOT NULL DEFAULT now(),
    original_import_date date,
    description text NOT NULL,
    status text NOT NULL CHECK (status IN ('active', 'retired'))
);
INSERT INTO infdb_metadata.source_baselines
    (baseline_id, source_database, source_snapshot, original_import_date, description, status)
VALUES
    ({_quote_literal(baseline_id)}, {_quote_literal(args.source_database)},
     {_quote_literal(args.source_snapshot)}, NULL,
     {_quote_literal(args.legacy_baseline_description)}, 'active');
"""
    proc = subprocess.run(prefix + ["-v", "ON_ERROR_STOP=1", "-c", sql], text=True, capture_output=True, env=env)
    if proc.returncode:
        raise RuntimeError("Could not register legacy source baseline: " + proc.stderr.strip())
    return baseline_id


def _verify_source_baseline(args: argparse.Namespace, baseline_id: str) -> None:
    prefix, env = _source_prefix_env(args)
    sql = (
        "SELECT count(*) FROM infdb_metadata.source_baselines "
        f"WHERE baseline_id={_quote_literal(baseline_id)} AND status='active';"
    )
    proc = subprocess.run(prefix + ["-v", "ON_ERROR_STOP=1", "-At", "-c", sql], text=True, capture_output=True, env=env)
    if proc.returncode or proc.stdout.strip() != "1":
        raise RuntimeError("Legacy source baseline is missing or no longer active")


def _resolve_source_revision(args: argparse.Namespace) -> tuple[str, str]:
    if args.register_legacy_baseline:
        if args.source_import_run_id or args.source_baseline_id:
            raise RuntimeError("Baseline registration cannot be combined with a pinned revision ID")
        return "legacy_baseline", _register_source_baseline(args)
    if args.source_baseline_id:
        _verify_source_baseline(args, args.source_baseline_id)
        return "legacy_baseline", args.source_baseline_id
    return "import_run", _latest_source_import(args)


def _verify_destination_fdw_sources(
    prefix: list[str],
    env: dict[str, str],
    args: argparse.Namespace,
    relations: list[StageRelation],
) -> None:
    """Verify destination FDW relations exist, are readable, and target the expected source database."""
    unique_sources = sorted({(spec.source_schema, spec.source_relation) for spec in relations})
    missing_sources: list[str] = []
    for schema, relation in unique_sources:
        fq = f'"{schema}"."{relation}"'
        check_sql = (
            "SELECT COALESCE(("
            "  SELECT s.srvname || '|' || COALESCE(array_to_string(s.srvoptions, E'\\x1f'), '')"
            "  FROM pg_class c"
            "  JOIN pg_namespace n ON n.oid = c.relnamespace"
            "  LEFT JOIN pg_foreign_table ft ON ft.ftrelid = c.oid"
            "  LEFT JOIN pg_foreign_server s ON s.oid = ft.ftserver"
            f"  WHERE n.nspname = {_quote_literal(schema)} AND c.relname = {_quote_literal(relation)}"
            "  LIMIT 1"
            "), '');"
        )
        proc = subprocess.run(
            prefix + ["-v", "ON_ERROR_STOP=1", "-At", "-c", check_sql],
            text=True,
            capture_output=True,
            env=env,
        )
        if proc.returncode:
            raise RuntimeError(f"Could not inspect destination source relation {fq}: {proc.stderr.strip()}")
        info = proc.stdout.strip()
        if not info:
            missing_sources.append(f"{schema}.{relation}")
            continue
        srvname, raw_opts = (info.split("|", 1) + [""])[:2]
        if srvname:
            opts = dict(item.split("=", 1) for item in raw_opts.split("\x1f") if "=" in item)
            fdw_dbname = opts.get("dbname")
            fdw_port = opts.get("port")
            fdw_host = opts.get("host")
            fdw_hostaddr = opts.get("hostaddr")
            loopback_hosts = {"localhost", "127.0.0.1", "::1"}
            docker_local_aliases = loopback_hosts | {"host.docker.internal"}
            if fdw_hostaddr:
                if fdw_hostaddr != args.source_host and not (
                    fdw_hostaddr in loopback_hosts and args.source_host in loopback_hosts
                ):
                    raise RuntimeError(
                        f"Destination FDW server {srvname!r} for {schema}.{relation} sets hostaddr "
                        f"{fdw_hostaddr!r}, which does not match --source-host {args.source_host!r}; "
                        "refusing to stage data under a mismatched source revision"
                    )
            if not fdw_dbname or fdw_dbname != args.source_database:
                raise RuntimeError(
                    f"Destination FDW server {srvname!r} for {schema}.{relation} targets database "
                    f"{fdw_dbname!r}, which does not match --source-database {args.source_database!r}; "
                    "refusing to stage data under a mismatched source revision"
                )
            if not fdw_port or str(fdw_port) != str(args.source_port):
                raise RuntimeError(
                    f"Destination FDW server {srvname!r} for {schema}.{relation} targets port "
                    f"{fdw_port!r}, which does not match --source-port {args.source_port!r}; "
                    "refusing to stage data under a mismatched source revision"
                )
            if not fdw_host or (
                fdw_host != args.source_host
                and not (fdw_host in docker_local_aliases and args.source_host in docker_local_aliases)
            ):
                raise RuntimeError(
                    f"Destination FDW server {srvname!r} for {schema}.{relation} targets host "
                    f"{fdw_host!r}, which does not match --source-host {args.source_host!r}; "
                    "refusing to stage data under a mismatched source revision"
                )
        probe = subprocess.run(
            prefix + ["-v", "ON_ERROR_STOP=1", "-At", "-c", f"SELECT 1 FROM {fq} LIMIT 1;"],
            text=True,
            capture_output=True,
            env=env,
        )
        if probe.returncode:
            raise RuntimeError(
                f"Destination source relation {fq} is not readable before staging: {probe.stderr.strip()}"
            )
    if missing_sources:
        raise RuntimeError(
            "Destination is missing required source relations before staging: " + ", ".join(missing_sources)
        )


def prepare(args: argparse.Namespace) -> dict:
    prefix = [
        "psql",
        "-h",
        args.destination_host,
        "-p",
        str(args.destination_port),
        "-U",
        args.destination_user,
        "-d",
        args.destination_database,
    ]
    env = os.environ.copy()
    if args.destination_password:
        env["PGPASSWORD"] = args.destination_password
    timeout_ms = args.statement_timeout_seconds * 1000
    if timeout_ms:
        env["PGOPTIONS"] = " ".join(
            item for item in (env.get("PGOPTIONS", ""), f"-c statement_timeout={timeout_ms}") if item
        )

    relations = _build_linear_relations(args.ags, args.simulation_year)
    if args.dry_run:
        dry_run_relations = [
            {
                "table": f"{relation.destination_schema}.{relation.destination_relation}",
                "source_relation": f"{relation.source_schema}.{relation.source_relation}",
                "selected_by_ags": relation.ags_column is not None,
            }
            for relation in relations
        ]
        report = {
            "created_at": datetime.now(timezone.utc).isoformat(),
            "ags": args.ags,
            "simulation_year": args.simulation_year,
            "source_snapshot": args.source_snapshot,
            "pipeline_version": args.pipeline_version,
            "dry_run": True,
            "relations": dry_run_relations,
        }
        if args.output:
            Path(args.output).write_text(json.dumps(report, indent=2) + "\n")
        return report

    source_revision_kind, source_revision_id = _resolve_source_revision(args)
    args.source_revision_kind = source_revision_kind
    args.source_revision_id = source_revision_id
    revision_column = "source_import_run_id" if source_revision_kind == "import_run" else "source_baseline_id"
    source_prefix, source_env = _source_prefix_env(args)
    preflight = _preflight(source_prefix, source_env, args, relations)
    print("Stage preflight: " + json.dumps(preflight), flush=True)
    if args.max_stage_bytes is not None and preflight["budget_with_3x_headroom"] > args.max_stage_bytes:
        raise RuntimeError(
            "Preflight estimate exceeds --max-stage-bytes with 3x headroom; no stage tables were created"
        )
    _verify_destination_fdw_sources(prefix, env, args, relations)

    def run(sql: str) -> subprocess.CompletedProcess[str]:
        proc = subprocess.run(prefix + ["-v", "ON_ERROR_STOP=1", "-c", sql], text=True, capture_output=True, env=env)
        return proc

    setup = run("CREATE SCHEMA IF NOT EXISTS infdb_metadata;")
    if setup.returncode:
        raise RuntimeError(setup.stderr.strip())

    _create_metadata_table(prefix, env)
    if args.reuse and not args.force:
        expected_relations = len({(r.destination_schema, r.destination_relation) for r in relations})
        reuse_sql = f"""
SELECT b.stage_build_id::text || '|' || b.opendata_schema || '|' || b.citydb_schema || '|' ||
       COALESCE((
           SELECT jsonb_agg(jsonb_build_object(
               'table', r.schema_name || '.' || r.relation_name,
               'source_relation', r.source_relation,
               'rows', r.row_count,
               'bytes', r.total_bytes,
               'indexes', r.indexes
           ) ORDER BY r.schema_name, r.relation_name)::text
           FROM infdb_metadata.linear_stage_relations r
           WHERE r.stage_build_id = b.stage_build_id
       ), '[]')
FROM infdb_metadata.linear_stage_builds b
WHERE b.ags={_quote_literal(args.ags)}
  AND b.simulation_year={args.simulation_year}
  AND b.pipeline_version={_quote_literal(args.pipeline_version)}
  AND b.source_snapshot={_quote_literal(args.source_snapshot)}
  AND b.source_revision_kind={_quote_literal(source_revision_kind)}
  AND b.{revision_column}={_quote_literal(source_revision_id)}
  AND b.status IN ('materialized', 'validated')
  AND (SELECT count(*) FROM infdb_metadata.linear_stage_relations r
       WHERE r.stage_build_id=b.stage_build_id)={expected_relations}
  AND NOT EXISTS (
      SELECT 1 FROM infdb_metadata.linear_stage_relations r
      WHERE r.stage_build_id=b.stage_build_id
        AND to_regclass(format('%I.%I', r.schema_name, r.relation_name)) IS NULL
  )
  AND NOT EXISTS (
      SELECT 1
      FROM infdb_metadata.linear_stage_relations r,
           jsonb_array_elements(r.indexes) idx
      WHERE r.stage_build_id=b.stage_build_id
        AND NOT EXISTS (
            SELECT 1 FROM pg_indexes i
            WHERE i.schemaname=r.schema_name
              AND i.tablename=r.relation_name
              AND i.indexname=idx->>'name'
        )
  )
ORDER BY b.completed_at DESC
LIMIT 1;
"""
        reusable = subprocess.run(
            prefix + ["-v", "ON_ERROR_STOP=1", "-At", "-c", reuse_sql], text=True, capture_output=True, env=env
        )
        if reusable.returncode:
            raise RuntimeError("Could not check reusable stage builds: " + reusable.stderr.strip())
        if reusable.stdout.strip():
            stage_build_id, opendata_schema, citydb_schema, manifest_json = reusable.stdout.strip().split("|", 3)
            manifest = json.loads(manifest_json)
            report = {
                "created_at": datetime.now(timezone.utc).isoformat(),
                "ags": args.ags,
                "simulation_year": args.simulation_year,
                "source_snapshot": args.source_snapshot,
                "pipeline_version": args.pipeline_version,
                "source_revision_kind": source_revision_kind,
                "source_revision_id": source_revision_id,
                "stage_build_id": stage_build_id,
                "schemas": {"opendata": opendata_schema, "citydb": citydb_schema},
                "destination": {
                    "host": args.destination_host,
                    "port": args.destination_port,
                    "database": args.destination_database,
                },
                "reused": True,
                "relations": manifest,
            }
            if args.output:
                Path(args.output).write_text(json.dumps(report, indent=2) + "\n")
            return report

    stage_build_id = str(uuid.uuid4())
    opendata_schema, citydb_schema = _versioned_stage_schemas(stage_build_id)
    args.stage_build_id = stage_build_id
    args.stage_schemas = {"opendata": opendata_schema, "citydb": citydb_schema}
    schema_map = {"opendata_stage": opendata_schema, "citydb_stage": citydb_schema}
    relations = [replace(r, destination_schema=schema_map[r.destination_schema]) for r in relations]
    setup = run(
        f'CREATE SCHEMA "{opendata_schema}"; CREATE SCHEMA "{citydb_schema}"; '
        f"INSERT INTO infdb_metadata.linear_stage_builds "
        "(stage_build_id, ags, simulation_year, pipeline_version, source_snapshot, "
        "source_import_run_id, source_baseline_id, source_revision_kind, "
        "opendata_schema, citydb_schema, status) VALUES "
        f"({_quote_literal(stage_build_id)}, {_quote_literal(args.ags)}, {args.simulation_year}, "
        f"{_quote_literal(args.pipeline_version)}, {_quote_literal(args.source_snapshot)}, "
        f"{_quote_literal(source_revision_id) if source_revision_kind == 'import_run' else 'NULL'}, "
        f"{_quote_literal(source_revision_id) if source_revision_kind == 'legacy_baseline' else 'NULL'}, "
        f"{_quote_literal(source_revision_kind)}, {_quote_literal(opendata_schema)}, "
        f"{_quote_literal(citydb_schema)}, 'building');"
    )
    if setup.returncode:
        raise RuntimeError("Could not start versioned stage build: " + setup.stderr.strip())

    prepared: list[dict] = []
    prepared_keys: set[tuple[str, str]] = set()

    for spec in relations:
        key = (spec.destination_schema, spec.destination_relation)
        if key in prepared_keys:
            continue
        prepared_keys.add(key)
        select_sql = _relation_select_sql(spec, args.ags)

        table = f'"{spec.destination_schema}"."{spec.destination_relation}"'
        combined = f"CREATE TABLE {table} AS {select_sql};"
        for index_number, index_definition in enumerate(spec.indexes, start=1):
            index_name = _index_name(spec.destination_relation, len(prepared), index_number)
            combined += f'CREATE INDEX "{index_name}" ON {table} {index_definition};'
        combined += f"ANALYZE {table};"

        print(f"Staging {table} from {spec.source_schema}.{spec.source_relation}...", flush=True)
        started = time.perf_counter()
        proc = run(combined)
        if proc.returncode:
            raise RuntimeError(f"Failed to prepare {table}: {proc.stderr.strip()}")

        stats_sql = (
            f"SELECT count(*), pg_total_relation_size({_quote_literal(table)}::regclass), "
            "COALESCE((SELECT jsonb_agg(jsonb_build_object('name', indexname, 'definition', indexdef) "
            "ORDER BY indexname)::text FROM pg_indexes "
            f"WHERE schemaname={_quote_literal(spec.destination_schema)} "
            f"AND tablename={_quote_literal(spec.destination_relation)}), '[]') "
            f"FROM {table};"
        )
        stats = subprocess.run(
            prefix + ["-v", "ON_ERROR_STOP=1", "-At", "-F", "|", "-c", stats_sql],
            text=True,
            capture_output=True,
            env=env,
        )
        if stats.returncode:
            raise RuntimeError(f"Failed to collect manifest for {table}: {stats.stderr.strip()}")
        fields = stats.stdout.strip().split("|", 2)
        if len(fields) != 3:
            raise RuntimeError(f"Unexpected manifest output for {table}: {stats.stdout.strip()}")
        count, total_bytes, indexes_json = fields
        elapsed = time.perf_counter() - started
        relation_manifest = {
            "table": f"{spec.destination_schema}.{spec.destination_relation}",
            "source_relation": f"{spec.source_schema}.{spec.source_relation}",
            "rows": int(count),
            "bytes": int(total_bytes),
            "indexes": json.loads(indexes_json),
            "seconds": elapsed,
        }
        prepared.append(relation_manifest)
        print(f"Staged {table}: {count} rows in {elapsed:.1f}s", flush=True)

        insert_manifest = (
            "INSERT INTO infdb_metadata.linear_stage_relations "
            "(stage_build_id, schema_name, relation_name, source_relation, row_count, total_bytes, indexes) "
            f"VALUES ({_quote_literal(stage_build_id)}, {_quote_literal(spec.destination_schema)}, "
            f"{_quote_literal(spec.destination_relation)}, "
            f"{_quote_literal(spec.source_schema + '.' + spec.source_relation)}, {count}, {total_bytes}, "
            f"{_quote_literal(indexes_json)}::jsonb);"
        )
        proc = run(insert_manifest)
        if proc.returncode:
            raise RuntimeError(f"Failed to record manifest for {table}: {proc.stderr.strip()}")

    if source_revision_kind == "import_run":
        if _latest_source_import(args) != source_revision_id:
            raise RuntimeError("Source import revision changed during staging; refusing to accept the stage")
    else:
        _verify_source_baseline(args, source_revision_id)

    publish_metadata = (
        "BEGIN; "
        "UPDATE infdb_metadata.linear_stage_builds "
        "SET status='materialized', completed_at=now() "
        f"WHERE stage_build_id={_quote_literal(stage_build_id)} AND status='building'; "
        "INSERT INTO infdb_metadata.provider_coverage "
        "(provider_schema, relation_name, ags, updated_at, provider_type, source_snapshot, "
        "pipeline_version, simulation_year, stage_build_id, source_import_run_id, source_baseline_id) "
        "SELECT r.schema_name, r.relation_name, b.ags, now(), 'local_materialized', b.source_snapshot, "
        "b.pipeline_version, b.simulation_year, b.stage_build_id, b.source_import_run_id, b.source_baseline_id "
        "FROM infdb_metadata.linear_stage_builds b "
        "JOIN infdb_metadata.linear_stage_relations r USING (stage_build_id) "
        f"WHERE b.stage_build_id={_quote_literal(stage_build_id)} "
        "ON CONFLICT (provider_schema, relation_name, ags, source_snapshot, pipeline_version) DO UPDATE SET "
        "updated_at=EXCLUDED.updated_at, stage_build_id=EXCLUDED.stage_build_id; "
        "COMMIT;"
    )
    proc = run(publish_metadata)
    if proc.returncode:
        raise RuntimeError(f"Failed to publish materialized stage manifest: {proc.stderr.strip()}")

    report = {
        "created_at": datetime.now(timezone.utc).isoformat(),
        "ags": args.ags,
        "simulation_year": args.simulation_year,
        "source_snapshot": args.source_snapshot,
        "pipeline_version": args.pipeline_version,
        "source_revision_kind": source_revision_kind,
        "source_revision_id": source_revision_id,
        "preflight": preflight,
        "stage_build_id": stage_build_id,
        "schemas": args.stage_schemas,
        "status": "materialized",
        "destination": {
            "host": args.destination_host,
            "port": args.destination_port,
            "database": args.destination_database,
        },
        "dry_run": args.dry_run,
        "relations": prepared,
    }
    if args.output:
        Path(args.output).write_text(json.dumps(report, indent=2) + "\n")
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ags", required=True)
    parser.add_argument("--source-snapshot", default="latest")
    parser.add_argument("--pipeline-version", default="linear-v3")
    parser.add_argument("--simulation-year", type=int, default=2023)
    parser.add_argument("--source-import-run-id", help="Require this latest successful source import revision")
    parser.add_argument("--source-baseline-id", help="Use an explicitly registered legacy source baseline")
    parser.add_argument(
        "--register-legacy-baseline",
        action="store_true",
        help="Register existing source data as legacy baseline, then stage it",
    )
    parser.add_argument(
        "--legacy-baseline-description", default="Existing local InfDB data; original import date unknown"
    )
    parser.add_argument(
        "--max-stage-bytes",
        type=int,
        help="Abort unless the measured tuple bytes with 3x headroom fit this byte budget",
    )
    parser.add_argument("--source-host", default=os.getenv("INFDB_SOURCE_HOST") or os.getenv("SERVICES_POSTGRES_HOST"))
    parser.add_argument(
        "--source-port", type=int, default=os.getenv("INFDB_SOURCE_PORT") or os.getenv("SERVICES_POSTGRES_EXPOSED_PORT")
    )
    parser.add_argument("--source-user", default=os.getenv("INFDB_SOURCE_USER") or os.getenv("SERVICES_POSTGRES_USER"))
    parser.add_argument("--source-database", default=os.getenv("INFDB_SOURCE_DB") or os.getenv("SERVICES_POSTGRES_DB"))
    parser.add_argument("--source-password", default=os.getenv("INFDB_SOURCE_PASSWORD"))
    parser.add_argument(
        "--destination-host",
        default=os.getenv("INFDB_DEST_HOST")
        or os.getenv("INFDB_BENCHMARK_DB_HOST")
        or os.getenv("SERVICES_POSTGRES_HOST"),
    )
    parser.add_argument(
        "--destination-port",
        type=int,
        default=os.getenv("INFDB_DEST_PORT")
        or os.getenv("INFDB_BENCHMARK_DB_PORT")
        or os.getenv("SERVICES_POSTGRES_EXPOSED_PORT"),
    )
    parser.add_argument(
        "--destination-user",
        default=os.getenv("INFDB_DEST_USER")
        or os.getenv("INFDB_BENCHMARK_DB_USER")
        or os.getenv("SERVICES_POSTGRES_USER"),
    )
    parser.add_argument(
        "--destination-database",
        default=os.getenv("INFDB_DEST_DB") or os.getenv("INFDB_BENCHMARK_DB_NAME") or os.getenv("SERVICES_POSTGRES_DB"),
    )
    parser.add_argument(
        "--destination-password", default=os.getenv("INFDB_DEST_PASSWORD") or os.getenv("INFDB_BENCHMARK_DB_PASSWORD")
    )
    parser.add_argument(
        "--statement-timeout-seconds",
        type=int,
        default=900,
        help="Cancel any individual staging SQL statement after this many seconds",
    )
    parser.add_argument("--output", help="Optional JSON report path")
    parser.add_argument("--dry-run", action="store_true")
    reuse_group = parser.add_mutually_exclusive_group()
    reuse_group.add_argument(
        "--reuse", action="store_true", help="Reuse matching staged tables and metadata instead of rebuilding"
    )
    reuse_group.add_argument("--force", action="store_true", help="Rebuild even if a matching staged cache exists")
    args = parser.parse_args()
    missing_connection = [
        name
        for name, value in (
            ("--source-host", args.source_host),
            ("--source-port", args.source_port),
            ("--source-user", args.source_user),
            ("--source-database", args.source_database),
            ("--destination-host", args.destination_host),
            ("--destination-port", args.destination_port),
            ("--destination-user", args.destination_user),
            ("--destination-database", args.destination_database),
        )
        if value is None or value == ""
    ]
    if missing_connection:
        parser.error(
            "database connection settings required (flags or INFDB_SOURCE_/INFDB_DEST_ environment): "
            + ", ".join(missing_connection)
        )
    if args.statement_timeout_seconds < 0:
        parser.error("--statement-timeout-seconds must not be negative")

    try:
        report = prepare(args)
        print(json.dumps(report, indent=2))
        return 0
    except RuntimeError as exc:
        stage_build_id = getattr(args, "stage_build_id", None)
        if stage_build_id:
            destination = [
                "psql",
                "-h",
                args.destination_host,
                "-p",
                str(args.destination_port),
                "-U",
                args.destination_user,
                "-d",
                args.destination_database,
            ]
            env = os.environ.copy()
            if args.destination_password:
                env["PGPASSWORD"] = args.destination_password
            failure_sql = (
                "UPDATE infdb_metadata.linear_stage_builds "
                f"SET status='failed', completed_at=now(), error={_quote_literal(str(exc)[:4000])} "
                f"WHERE stage_build_id={_quote_literal(stage_build_id)} AND status='building';"
            )
            subprocess.run(
                destination + ["-v", "ON_ERROR_STOP=1", "-c", failure_sql], text=True, capture_output=True, env=env
            )
        print(json.dumps({"error": str(exc)}), file=__import__("sys").stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
