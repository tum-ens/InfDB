#!/usr/bin/env python3
"""Report or remove expired, inactive linear stage schemas safely.

The default is a read-only dry run. Pass --apply to drop schemas. Active and
previous builds are protected, and each deletion rechecks the pointer while
holding the same per-AGS/year/pipeline advisory lock used by promotion.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import uuid


def quote_literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def quote_identifier(value: str) -> str:
    return '"' + value.replace('"', '""') + '"'


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default=os.getenv("INFDB_DEST_HOST") or os.getenv("SERVICES_POSTGRES_HOST"))
    parser.add_argument(
        "--port", type=int, default=os.getenv("INFDB_DEST_PORT") or os.getenv("SERVICES_POSTGRES_EXPOSED_PORT")
    )
    parser.add_argument("--user", default=os.getenv("INFDB_DEST_USER") or os.getenv("SERVICES_POSTGRES_USER"))
    parser.add_argument("--database", default=os.getenv("INFDB_DEST_DB") or os.getenv("SERVICES_POSTGRES_DB"))
    parser.add_argument("--password", default=os.getenv("INFDB_DEST_PASSWORD"))
    parser.add_argument(
        "--retention-days",
        type=int,
        default=30,
        help="Retain inactive materialized/validated builds for this many days (default: 30)",
    )
    parser.add_argument(
        "--incomplete-hours",
        type=int,
        default=24,
        help="Retain failed/abandoned partial builds for this many hours (default: 24)",
    )
    parser.add_argument("--apply", action="store_true", help="Apply the printed cleanup plan")
    args = parser.parse_args()
    missing = [
        name
        for name, value in (
            ("--host", args.host),
            ("--port", args.port),
            ("--user", args.user),
            ("--database", args.database),
        )
        if value is None or value == ""
    ]
    if missing:
        parser.error(
            "destination connection settings required (flags or INFDB_DEST_/SERVICES_POSTGRES_ environment): "
            + ", ".join(missing)
        )
    if args.retention_days < 0 or args.incomplete_hours < 0:
        parser.error("retention values must not be negative")

    env = os.environ.copy()
    if args.password:
        env["PGPASSWORD"] = args.password
    psql = [
        "psql",
        "-X",
        "-h",
        args.host,
        "-p",
        str(args.port),
        "-U",
        args.user,
        "-d",
        args.database,
        "-v",
        "ON_ERROR_STOP=1",
        "-At",
    ]

    inventory_sql = """
SELECT COALESCE(jsonb_agg(jsonb_build_object(
  'stage_build_id',b.stage_build_id::text,'ags',b.ags,
  'simulation_year',b.simulation_year,'pipeline_version',b.pipeline_version,
  'status',b.status,'opendata_schema',b.opendata_schema,'citydb_schema',b.citydb_schema,
  'age_hours',round(extract(epoch FROM (now()-COALESCE(b.completed_at,b.started_at)))/3600.0,1),
  'bytes',COALESCE(r.bytes,0),
  'is_active',EXISTS(SELECT 1 FROM infdb_metadata.linear_stage_active_builds a
                     WHERE a.stage_build_id=b.stage_build_id),
  'is_previous',EXISTS(SELECT 1 FROM infdb_metadata.linear_stage_active_builds a
                       WHERE a.previous_build_id=b.stage_build_id)
) ORDER BY b.started_at), '[]'::jsonb)::text
FROM infdb_metadata.linear_stage_builds b
LEFT JOIN LATERAL (
  SELECT sum(total_bytes)::bigint AS bytes FROM infdb_metadata.linear_stage_relations
  WHERE stage_build_id=b.stage_build_id
) r ON true;
"""
    proc = subprocess.run(psql + ["-c", inventory_sql], text=True, capture_output=True, env=env)
    if proc.returncode:
        print(proc.stderr.strip(), file=sys.stderr)
        return 1
    try:
        builds = json.loads(proc.stdout.strip() or "[]")
    except json.JSONDecodeError as exc:
        print(f"Could not parse stage inventory: {exc}", file=sys.stderr)
        return 1

    candidates = []
    retained = []
    for build in builds:
        reason = None
        if build["is_active"] or build["is_previous"]:
            build["decision"] = "keep: active or rollback target"
            retained.append(build)
            continue
        status = build["status"]
        age = float(build["age_hours"] or 0)
        if status == "building" and age >= args.incomplete_hours:
            reason = "abandoned building record beyond incomplete retention"
        elif status == "failed" and age >= args.incomplete_hours:
            reason = "failed partial build beyond incomplete retention"
        elif status in {"materialized", "validated"} and age >= args.retention_days * 24:
            reason = "inactive build beyond validated-build retention"
        elif status == "retired":
            build["decision"] = "keep: already retired; audit metadata only"
            retained.append(build)
            continue
        else:
            build["decision"] = "keep: within retention window"
            retained.append(build)
            continue
        build["decision"] = "eligible: " + reason
        candidates.append(build)

    plan = {
        "database": {"host": args.host, "port": args.port, "name": args.database},
        "mode": "apply" if args.apply else "dry_run",
        "policy": {
            "retention_days": args.retention_days,
            "incomplete_hours": args.incomplete_hours,
            "active_and_previous_are_protected": True,
        },
        "candidates": candidates,
        "retained": retained,
    }
    print(json.dumps(plan, indent=2), flush=True)
    if not args.apply or not candidates:
        return 0

    # Only mutate the status constraint after displaying the complete deletion
    # plan and receiving the explicit --apply flag.
    migration = """
ALTER TABLE infdb_metadata.linear_stage_builds
  DROP CONSTRAINT IF EXISTS linear_stage_builds_status_check;
ALTER TABLE infdb_metadata.linear_stage_builds
  ADD CONSTRAINT linear_stage_builds_status_check
  CHECK (status IN ('building','materialized','validated','failed','retired'));
"""
    proc = subprocess.run(psql + ["-c", migration], text=True, capture_output=True, env=env)
    if proc.returncode:
        print(proc.stderr.strip(), file=sys.stderr)
        return 1

    deleted, skipped = [], []
    for build in candidates:
        build_id = str(uuid.UUID(build["stage_build_id"]))
        ags = str(build["ags"])
        year = int(build["simulation_year"])
        pipeline = str(build["pipeline_version"])
        opendata_schema = str(build["opendata_schema"])
        citydb_schema = str(build["citydb_schema"])
        # Refuse to DROP anything outside this preparer's UUID-named schemas.
        suffix = build_id.replace("-", "")
        if not (opendata_schema == f"opendata_stage_{suffix}" and citydb_schema == f"citydb_stage_{suffix}"):
            print(f"Refusing unexpected schema names for build {build_id}", file=sys.stderr)
            return 1
        key = f"ags={ags}, year={year}, pipeline={pipeline}"
        cutoff_condition = (
            f"((status IN ('building','failed') AND COALESCE(completed_at,started_at) "
            f"< now()-interval '{args.incomplete_hours} hours') OR "
            f"(status IN ('materialized','validated') AND COALESCE(completed_at,started_at) "
            f"< now()-interval '{args.retention_days} days'))"
        )
        delete_sql = f"""
BEGIN;
SELECT pg_advisory_xact_lock(hashtextextended({quote_literal(key)},0));
DO $cleanup$
DECLARE b infdb_metadata.linear_stage_builds%ROWTYPE;
BEGIN
  SELECT * INTO b FROM infdb_metadata.linear_stage_builds
  WHERE stage_build_id={quote_literal(build_id)}::uuid FOR UPDATE;
  IF b.stage_build_id IS NULL OR NOT ({cutoff_condition})
     OR EXISTS (SELECT 1 FROM infdb_metadata.linear_stage_active_builds a
                WHERE a.stage_build_id=b.stage_build_id OR a.previous_build_id=b.stage_build_id) THEN
    RAISE EXCEPTION 'Build is no longer eligible for cleanup';
  END IF;
  EXECUTE format('DROP SCHEMA IF EXISTS %I CASCADE',b.opendata_schema);
  EXECUTE format('DROP SCHEMA IF EXISTS %I CASCADE',b.citydb_schema);
  DELETE FROM infdb_metadata.provider_coverage WHERE stage_build_id=b.stage_build_id;
  UPDATE infdb_metadata.linear_stage_builds
  SET status=CASE WHEN status='building' THEN 'failed' ELSE 'retired' END,
      completed_at=COALESCE(completed_at,now()),
      error=CASE WHEN status='building' THEN COALESCE(error,'Marked abandoned by stage cleanup') ELSE error END
  WHERE stage_build_id=b.stage_build_id;
END $cleanup$;
COMMIT;
"""
        proc = subprocess.run(psql + ["-c", delete_sql], text=True, capture_output=True, env=env)
        if proc.returncode:
            skipped.append({"stage_build_id": build_id, "reason": proc.stderr.strip()})
        else:
            deleted.append({"stage_build_id": build_id, "schemas": [opendata_schema, citydb_schema]})

    print(json.dumps({"deleted": deleted, "skipped_after_recheck": skipped}, indent=2))
    return 1 if skipped else 0


if __name__ == "__main__":
    raise SystemExit(main())
