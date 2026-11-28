#!/usr/bin/env python3
"""Smoke-test scope-aware provider resolution for basedata.buildings.

Run from the repository root with one or more real AGS codes:

    uv run python scripts/provider_resolver_smoke.py --ags 09162 09185
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from dotenv import load_dotenv
from pyinfdb import InfDB


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Resolve and query basedata.buildings across local and FDW providers."
    )
    parser.add_argument(
        "--ags",
        nargs="+",
        required=True,
        help="One or more real municipality AGS values to test.",
    )
    parser.add_argument(
        "--host",
        default=None,
        help="Database host override (defaults to SERVICES_POSTGRES_HOST, mapping host.docker.internal to localhost).",
    )
    args = parser.parse_args()
    ags_values = list(dict.fromkeys(args.ags))

    repository_root = Path(__file__).resolve().parent.parent
    load_dotenv(repository_root / ".env", override=False)
    db_host = args.host or os.environ.get("SERVICES_POSTGRES_HOST")
    if args.host is None and db_host == "host.docker.internal":
        db_host = "localhost"

    infdb = InfDB(
        tool_name="infdb-import",
        config_path=str(repository_root / "configs" / "config-infdb-import.yml"),
        host=db_host,
    )
    try:
        with infdb.connect() as db:
            candidate_schemas = ["basedata", "basedata_fdw"]
            plan = db.resolve_providers(
                "buildings",
                {"ags": ags_values},
                candidate_schemas,
            )
            print("Provider plan:")
            for ags in ags_values:
                provider = (plan.get("per_ags") or {}).get(ags)
                print(f"  {ags}: {provider or 'NO PROVIDER'}")

            missing = [
                ags for ags in ags_values
                if not (plan.get("per_ags") or {}).get(ags)
            ]
            if missing:
                print(
                    "ERROR: No configured provider covers: " + ", ".join(missing),
                    file=sys.stderr,
                )
                return 1

            sql = db._format_sql(
                """
                SELECT gemeindeschluessel, COUNT(*) AS building_count
                FROM {input_schema}.buildings
                WHERE gemeindeschluessel = ANY(%s)
                GROUP BY gemeindeschluessel
                ORDER BY gemeindeschluessel
                """,
                {
                    "input_schemas": candidate_schemas,
                    "scope": {"ags": ags_values},
                },
            )
            if "__infdb_input_schema__" in sql:
                print("ERROR: SQL contains an unresolved provider marker.", file=sys.stderr)
                return 1

            print("\nFormatted SQL:")
            print(sql.strip())
            rows = db.execute_query(sql, (ags_values,))
            print("\nQuery results:")
            for ags, count in rows:
                print(f"  {ags}: {count} buildings")

            returned_ags = {str(row[0]) for row in rows}
            absent = [ags for ags in ags_values if ags not in returned_ags]
            if absent:
                print(
                    "WARNING: Provider coverage was reported, but no building rows "
                    "were returned for: " + ", ".join(absent),
                    file=sys.stderr,
                )
                return 1

        return 0
    finally:
        infdb.stop_logger()


if __name__ == "__main__":
    raise SystemExit(main())
