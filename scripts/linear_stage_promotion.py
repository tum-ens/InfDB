#!/usr/bin/env python3
"""Atomically promote or roll back a validated linear heat stage build."""

import argparse
import os
import subprocess


def quote(value):
    return "'" + str(value).replace("'", "''") + "'"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("promote", "rollback"))
    parser.add_argument("--ags", required=True)
    parser.add_argument("--simulation-year", type=int, required=True)
    parser.add_argument("--pipeline-version", required=True)
    parser.add_argument("--build-id", help="Required for promote; rollback selects the most recent prior build")
    parser.add_argument("--host", default=os.getenv("INFDB_DEST_HOST") or os.getenv("SERVICES_POSTGRES_HOST"))
    parser.add_argument(
        "--port", type=int, default=os.getenv("INFDB_DEST_PORT") or os.getenv("SERVICES_POSTGRES_EXPOSED_PORT")
    )
    parser.add_argument("--user", default=os.getenv("INFDB_DEST_USER") or os.getenv("SERVICES_POSTGRES_USER"))
    parser.add_argument("--database", default=os.getenv("INFDB_DEST_DB") or os.getenv("SERVICES_POSTGRES_DB"))
    parser.add_argument("--password", default=os.getenv("INFDB_DEST_PASSWORD"))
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
    if args.action == "promote" and not args.build_id:
        parser.error("promote requires --build-id")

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
        "-F",
        "|",
    ]
    setup = """
CREATE SCHEMA IF NOT EXISTS infdb_metadata;
CREATE TABLE IF NOT EXISTS infdb_metadata.linear_stage_active_builds (
  ags text NOT NULL, simulation_year integer NOT NULL, pipeline_version text NOT NULL,
  stage_build_id uuid NOT NULL REFERENCES infdb_metadata.linear_stage_builds(stage_build_id),
  previous_build_id uuid REFERENCES infdb_metadata.linear_stage_builds(stage_build_id),
  promoted_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (ags, simulation_year, pipeline_version)
);
CREATE TABLE IF NOT EXISTS infdb_metadata.linear_stage_promotions (
  promotion_id bigserial PRIMARY KEY, ags text NOT NULL, simulation_year integer NOT NULL,
  pipeline_version text NOT NULL, stage_build_id uuid NOT NULL,
  previous_build_id uuid, action text NOT NULL CHECK (action IN ('promote','rollback')),
  changed_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS infdb_metadata.linear_stage_validations (
  stage_build_id uuid NOT NULL REFERENCES infdb_metadata.linear_stage_builds(stage_build_id),
  validator text NOT NULL, validated_at timestamptz NOT NULL DEFAULT now(),
  passed boolean NOT NULL, report jsonb NOT NULL DEFAULT '{}'::jsonb,
  PRIMARY KEY (stage_build_id, validator)
);
"""
    proc = subprocess.run(psql + ["-c", setup], text=True, capture_output=True, env=env)
    if proc.returncode:
        raise SystemExit(proc.stderr.strip())

    # A single transaction locks the key, validates the complete manifest and
    # physical relations, writes history, then swaps the pointer.
    key = f"ags={args.ags}, year={args.simulation_year}, pipeline={args.pipeline_version}"
    if args.action == "promote":
        target = quote(args.build_id)
        action = "promote"
        eligibility = f"b.stage_build_id={target}::uuid"
    else:
        action = "rollback"
        eligibility = "b.stage_build_id=a.previous_build_id"
    eligible_query = f"""SELECT 1
FROM infdb_metadata.linear_stage_builds b
WHERE {eligibility} AND b.ags={quote(args.ags)}
  AND b.simulation_year={args.simulation_year}
  AND b.pipeline_version={quote(args.pipeline_version)}
  AND b.status='validated' AND b.validated_at IS NOT NULL
  AND EXISTS (SELECT 1 FROM infdb_metadata.linear_stage_validations v
              WHERE v.stage_build_id=b.stage_build_id AND v.passed)
  AND EXISTS (SELECT 1 FROM infdb_metadata.linear_stage_relations r WHERE r.stage_build_id=b.stage_build_id)
  AND NOT EXISTS (
    SELECT 1 FROM infdb_metadata.linear_stage_relations r
    WHERE r.stage_build_id=b.stage_build_id
      AND to_regclass(format('%I.%I',r.schema_name,r.relation_name)) IS NULL)
  AND NOT EXISTS (
    SELECT 1 FROM infdb_metadata.linear_stage_relations r,
         jsonb_array_elements(r.indexes) idx
    WHERE r.stage_build_id=b.stage_build_id
      AND NOT EXISTS (SELECT 1 FROM pg_indexes i WHERE i.schemaname=r.schema_name
        AND i.tablename=r.relation_name AND i.indexname=idx->>'name'))"""
    sql = f"""
BEGIN;
SELECT pg_advisory_xact_lock(hashtextextended({quote(key)}, 0));
"""
    if args.action == "rollback":
        sql += f"""SELECT 1 FROM infdb_metadata.linear_stage_active_builds
WHERE ags={quote(args.ags)} AND simulation_year={args.simulation_year}
  AND pipeline_version={quote(args.pipeline_version)} FOR UPDATE;
"""
        eligible_query = f"""SELECT 1 FROM infdb_metadata.linear_stage_builds b
JOIN infdb_metadata.linear_stage_active_builds a ON a.ags=b.ags
 AND a.simulation_year=b.simulation_year AND a.pipeline_version=b.pipeline_version
WHERE {eligibility} AND a.ags={quote(args.ags)} AND a.simulation_year={args.simulation_year}
AND a.pipeline_version={quote(args.pipeline_version)}
AND b.status='validated' AND b.validated_at IS NOT NULL
AND EXISTS (SELECT 1 FROM infdb_metadata.linear_stage_validations v
            WHERE v.stage_build_id=b.stage_build_id AND v.passed)
AND EXISTS (SELECT 1 FROM infdb_metadata.linear_stage_relations r WHERE r.stage_build_id=b.stage_build_id)
AND NOT EXISTS (SELECT 1 FROM infdb_metadata.linear_stage_relations r WHERE r.stage_build_id=b.stage_build_id
 AND to_regclass(format('%I.%I',r.schema_name,r.relation_name)) IS NULL)
AND NOT EXISTS (SELECT 1 FROM infdb_metadata.linear_stage_relations r,jsonb_array_elements(r.indexes) idx
 WHERE r.stage_build_id=b.stage_build_id AND NOT EXISTS (SELECT 1 FROM pg_indexes i
   WHERE i.schemaname=r.schema_name AND i.tablename=r.relation_name AND i.indexname=idx->>'name'))"""
    sql += f"""
DO $$ BEGIN
  IF NOT EXISTS ({eligible_query}) THEN
    RAISE EXCEPTION 'No eligible complete validated build for requested AGS/year/pipeline';
  END IF;
END $$;
"""
    if args.action == "promote":
        new_build = f"{quote(args.build_id)}::uuid"
    else:
        new_build = (
            "(SELECT previous_build_id FROM infdb_metadata.linear_stage_active_builds "
            f"WHERE ags={quote(args.ags)} AND simulation_year={args.simulation_year} "
            f"AND pipeline_version={quote(args.pipeline_version)})"
        )
    sql += f"""
INSERT INTO infdb_metadata.linear_stage_promotions
  (ags,simulation_year,pipeline_version,stage_build_id,previous_build_id,action)
VALUES ({quote(args.ags)},{args.simulation_year},{quote(args.pipeline_version)},{new_build},
  (SELECT stage_build_id FROM infdb_metadata.linear_stage_active_builds
   WHERE ags={quote(args.ags)} AND simulation_year={args.simulation_year}
     AND pipeline_version={quote(args.pipeline_version)}),{quote(action)});
INSERT INTO infdb_metadata.linear_stage_active_builds
  (ags,simulation_year,pipeline_version,stage_build_id,previous_build_id,promoted_at)
VALUES ({quote(args.ags)},{args.simulation_year},{quote(args.pipeline_version)},{new_build},
  (SELECT stage_build_id FROM infdb_metadata.linear_stage_active_builds WHERE ags={quote(args.ags)}
   AND simulation_year={args.simulation_year} AND pipeline_version={quote(args.pipeline_version)}),now())
ON CONFLICT (ags,simulation_year,pipeline_version) DO UPDATE SET
  previous_build_id=linear_stage_active_builds.stage_build_id,
  stage_build_id=EXCLUDED.stage_build_id,promoted_at=now();
COMMIT;
SELECT stage_build_id FROM infdb_metadata.linear_stage_active_builds
WHERE ags={quote(args.ags)} AND simulation_year={args.simulation_year}
  AND pipeline_version={quote(args.pipeline_version)};
"""
    proc = subprocess.run(psql + ["-c", sql], text=True, capture_output=True, env=env)
    if proc.returncode:
        raise SystemExit(proc.stderr.strip())
    print(f"{args.action} complete for {key}: {proc.stdout.strip().splitlines()[-1]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
