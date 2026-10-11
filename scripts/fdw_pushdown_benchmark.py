#!/usr/bin/env python3
"""Benchmark FDW pushdown vs. no-pushdown vs. no-FDW for a single AGS.

This script compares three execution modes for the same spatial filter workload:
1. local/no-FDW: the table lives in the local database
2. fdw-no-pushdown: foreign table without remote PostGIS pushdown metadata
3. fdw-pushdown: foreign table with the server configured for PostGIS pushdown

The workload is a synthetic-but-representative geometry predicate that forces a
PostGIS evaluation on the geometry column while restricting to a municipality.
This is meant as a repeatable benchmark for AGS 091620000000 (Munich).

Examples:
    python scripts/fdw_pushdown_benchmark.py --ags 091620000000 --runs 3
    python scripts/fdw_pushdown_benchmark.py --ags 091620000000 --relation basedata.buildings
"""

from __future__ import annotations

import argparse
import statistics
import time
from typing import Iterable, Tuple

from pyinfdb import InfDB


def _quote_identifier(identifier: str) -> str:
    return '"' + str(identifier).replace('"', '""') + '"'


def _parse_relation_name(value: str) -> Tuple[str, str]:
    if "." not in value:
        raise ValueError("Relation must be schema-qualified, e.g. basedata.buildings")
    schema, relation = value.split(".", 1)
    return schema, relation


def _get_table_info(db, schema: str, relation: str) -> Tuple[str, str]:
    rows = db.execute_query(
        """
        SELECT column_name
        FROM information_schema.columns
        WHERE table_schema = %s AND table_name = %s
        """,
        (schema, relation),
    )
    columns = {row[0] for row in rows}
    if "gemeindeschluessel" in columns:
        scope_col = "gemeindeschluessel"
    elif "ags" in columns:
        scope_col = "ags"
    else:
        raise ValueError(f"No supported AGS column found in {schema}.{relation}")
    if "geom" in columns:
        geom_col = "geom"
    elif "geometry" in columns:
        geom_col = "geometry"
    else:
        raise ValueError(f"No geometry column found in {schema}.{relation}")
    return scope_col, geom_col


def _find_spatial_table(db, preferred_relation: str | None = None, schemas: Iterable[str] = ("basedata", "opendata")) -> Tuple[str, str, str, str]:
    candidate_relations = []
    if preferred_relation:
        candidate_relations.append(preferred_relation)

    # Search in specified schemas
    for schema in schemas:
        rows = db.execute_query(
            """
            SELECT table_name
            FROM information_schema.columns
            WHERE table_schema = %s
              AND column_name IN ('geom', 'geometry')
              AND table_name IN ('buildings', 'building', 'ways', 'way')
            GROUP BY table_name
            ORDER BY table_name;
            """,
            (schema,),
        )
        for row in rows:
            candidate_relations.append(f"{schema}.{row[0]}")

    seen = set()
    for qualified_name in candidate_relations:
        if qualified_name in seen:
            continue
        seen.add(qualified_name)
        schema, relation = _parse_relation_name(qualified_name)
        try:
            scope_col, geom_col = _get_table_info(db, schema, relation)
            return schema, relation, scope_col, geom_col
        except Exception:
            continue
    raise RuntimeError("No spatial table with a municipality key and geometry column found in basedata/opendata schemas")


def _ensure_fdw_server(db, server_name: str, host: str, port: int, dbname: str, username: str, password: str, enable_pushdown: bool) -> None:
    db.execute_query(
        f"CREATE SERVER IF NOT EXISTS {server_name} FOREIGN DATA WRAPPER postgres_fdw OPTIONS (host '{host}', port '{port}', dbname '{dbname}');"
    )
    db.execute_query(
        f"CREATE USER MAPPING IF NOT EXISTS FOR CURRENT_USER SERVER {server_name} OPTIONS (user '{username}', password '{password}');"
    )
    if enable_pushdown:
        try:
            db.execute_query(f"ALTER SERVER {server_name} OPTIONS (ADD extensions 'postgis');")
            print(f"✓ Set PostGIS pushdown for FDW server '{server_name}'")
        except Exception as exc:
            msg = str(exc).lower()
            if "extensions" in msg or "option" in msg or "not found" in msg:
                print(f"⚠ PostgreSQL does not support the FDW 'extensions' option; PostGIS pushdown is unavailable on this server and the benchmark will skip FDW pushdown.")
            else:
                raise


def _import_fdw_schema(db, server_name: str, remote_schema: str, local_schema: str) -> None:
    db.execute_query(f"DROP SCHEMA IF EXISTS {_quote_identifier(local_schema)} CASCADE;")
    db.execute_query(f"CREATE SCHEMA {_quote_identifier(local_schema)};")
    db.execute_query(
        f"IMPORT FOREIGN SCHEMA {_quote_identifier(remote_schema)} FROM SERVER {server_name} INTO {_quote_identifier(local_schema)};"
    )


def _count_rows(db, table_name: str, scope_col: str, geom_col: str, ags: str) -> int:
    sql = f"""
        SELECT COUNT(*)
        FROM {table_name}
        WHERE {scope_col} = %s
          AND ST_DWithin({geom_col}, ST_Centroid({geom_col}), 1)
    """
    row = db.execute_query(sql, (ags,))
    return int(row[0][0])


def benchmark_case(db, label: str, table_name: str, scope_col: str, geom_col: str, ags: str, runs: int) -> dict:
    results: list[float] = []
    result_count: int | None = None
    for _ in range(runs):
        start = time.perf_counter()
        row = db.execute_query(
            f"""
                SELECT COUNT(*)
                FROM {table_name}
                WHERE {scope_col} = %s
                  AND ST_DWithin({geom_col}, ST_Centroid({geom_col}), 1)
            """,
            (ags,),
        )
        elapsed = time.perf_counter() - start
        results.append(elapsed)
        result_count = int(row[0][0])
    median = statistics.median(results)
    return {
        "label": label,
        "table": table_name,
        "count": result_count,
        "median_seconds": median,
        "runs": runs,
        "samples_seconds": results,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Benchmark local vs FDW no-pushdown vs FDW PostGIS pushdown.")
    parser.add_argument("--ags", default=None, help="Municipality AGS to benchmark (default: auto-detect from database)")
    parser.add_argument("--runs", type=int, default=3, help="Number of repeats per benchmark (default: 3)")
    parser.add_argument("--relation", default=None, help="Optional schema-qualified relation, e.g. basedata.buildings")
    parser.add_argument("--list-ags", action="store_true", help="List available AGS codes and exit")
    args = parser.parse_args()

    infdb = InfDB(tool_name="infdb-import", config_path="configs/config-infdb-import.yml")

    with infdb.connect() as db:
        # Discover available AGS codes
        try:
            rows = db.execute_query(
                "SELECT gemeindeschluessel, COUNT(*) as cnt FROM basedata.buildings GROUP BY gemeindeschluessel ORDER BY cnt DESC;"
            )
            available_ags = [(r[0], r[1]) for r in rows]
        except Exception:
            available_ags = []

        if args.list_ags:
            if available_ags:
                print("Available AGS codes in database:")
                for ags, count in available_ags:
                    print(f"  {ags}: {count} buildings")
            else:
                print("No AGS data found in basedata.buildings")
            return

        # Determine which AGS to benchmark
        if args.ags:
            ags_to_benchmark = args.ags
        elif available_ags:
            ags_to_benchmark = available_ags[0][0]  # Use AGS with most buildings
            print(f"ℹ No AGS specified; using {ags_to_benchmark} ({available_ags[0][1]} buildings)")
        else:
            raise RuntimeError("No AGS data found in database. Please load data first.")

    # Re-connect for actual benchmarking
    fdw_cfg = infdb.get_config_value([infdb.get_toolname(), "fdw"])
    remote_host = fdw_cfg["central_db"]["host"]
    remote_port = int(fdw_cfg["central_db"]["port"])
    remote_db = fdw_cfg["central_db"]["db"]
    remote_user = fdw_cfg["central_db"]["user"]
    remote_password = fdw_cfg["central_db"]["password"]

    with infdb.connect() as db:
        schema, relation, scope_col, geom_col = _find_spatial_table(db, preferred_relation=args.relation)
        local_table = f"{_quote_identifier(schema)}.{_quote_identifier(relation)}"
        results = []

        local_result = benchmark_case(db, "local_no_fdw", local_table, scope_col, geom_col, ags_to_benchmark, args.runs)
        results.append(local_result)

        no_pushdown_server = "fdw_no_pushdown_test"
        pushdown_server = "infdb_central_server"

        # Optional: verify remote PostGIS availability if reachable.
        # Skip if remote_host is Docker-internal (host.docker.internal).
        print(f"Remote server configured as: {remote_host}:{remote_port}/{remote_db}")
        if remote_host not in ("host.docker.internal", "127.0.0.1", "localhost"):
            try:
                import psycopg2
                with psycopg2.connect(
                    host=remote_host,
                    port=remote_port,
                    dbname=remote_db,
                    user=remote_user,
                    password=remote_password,
                    connect_timeout=3,
                ) as remote_conn:
                    with remote_conn.cursor() as remote_cur:
                        remote_cur.execute("SELECT 1 FROM pg_extension WHERE extname = 'postgis';")
                        if remote_cur.fetchone():
                            print(f"✓ Confirmed: remote has PostGIS installed.")
                        else:
                            print("⚠ Warning: Remote PostGIS extension not found.")
            except Exception as exc:
                print(f"⚠ Warning: Could not verify remote PostGIS ({exc}); proceeding anyway.")
        else:
            print(f"ℹ Skipping remote PostGIS verification (host is {remote_host}).")

        # Try to set up FDW benchmarks, but gracefully degrade to local-only if remote isn't available
        fdw_available = False
        try:
            _ensure_fdw_server(db, no_pushdown_server, remote_host, remote_port, remote_db, remote_user, remote_password, enable_pushdown=False)
            _import_fdw_schema(db, no_pushdown_server, fdw_cfg["foreign_schema"], "fdw_no_pushdown")
            no_pushdown_table = f"{_quote_identifier('fdw_no_pushdown')}.{_quote_identifier(relation)}"

            remote_scope_col, remote_geom_col = _get_table_info(db, "fdw_no_pushdown", relation)
            no_pushdown_result = benchmark_case(db, "fdw_no_pushdown", no_pushdown_table, remote_scope_col, remote_geom_col, ags_to_benchmark, args.runs)
            results.append(no_pushdown_result)
            fdw_available = True
        except Exception as e:
            print(f"⚠ FDW without pushdown not available ({e}); skipping.")

        # Only attempt pushdown FDW if no-pushdown succeeded
        if fdw_available:
            try:
                _ensure_fdw_server(db, pushdown_server, remote_host, remote_port, remote_db, remote_user, remote_password, enable_pushdown=True)
                pushdown_table = f"{_quote_identifier(fdw_cfg['local_schema'])}.{_quote_identifier(relation)}"
                try:
                    pushdown_scope_col, pushdown_geom_col = _get_table_info(db, fdw_cfg["local_schema"], relation)
                except Exception:
                    _import_fdw_schema(db, pushdown_server, fdw_cfg["foreign_schema"], fdw_cfg["local_schema"])
                    pushdown_scope_col, pushdown_geom_col = _get_table_info(db, fdw_cfg["local_schema"], relation)
                pushdown_result = benchmark_case(db, "fdw_pushdown", pushdown_table, pushdown_scope_col, pushdown_geom_col, ags_to_benchmark, args.runs)
                results.append(pushdown_result)
            except Exception as e:
                print(f"⚠ FDW with pushdown not available ({e}); skipping.")
        else:
            print("ℹ Skipping FDW with pushdown since FDW without pushdown is unavailable.")

    # Print a compact summary
    print(f"\nAGS: {ags_to_benchmark}; benchmark table: {results[0]['table']}; runs={args.runs}")
    for item in results:
        print(
            f"- {item['label']}: median={item['median_seconds']:.4f}s, "
            f"samples={item['samples_seconds']}, count={item['count']}"
        )

    if len(results) >= 3:
        no_fdw = results[0]["median_seconds"]
        no_pushdown = results[1]["median_seconds"]
        pushdown = results[2]["median_seconds"]
        print("\nRelative speedup (vs. no-FDW baseline):")
        print(f"- FDW without pushdown: {no_pushdown / no_fdw:.2f}x baseline")
        print(f"- FDW with pushdown: {pushdown / no_fdw:.2f}x baseline")


if __name__ == "__main__":
    try:
        import psycopg2
    except ImportError as exc:
        raise SystemExit("This script requires psycopg2; install it with `pip install psycopg2-binary`.") from exc
    main()
