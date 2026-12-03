#!/usr/bin/env python3
"""Collect read-only network and query diagnostics for a PostgreSQL FDW source.

Example:
    python scripts/fdw_network_diagnostics.py \
      --host central-db.example.invalid --port 5432 --database infdb_central --user infdb_fdw \
      --relation basedata.buildings --ags 09185149

The password is requested interactively and is never included in argv or output.
"""

from __future__ import annotations

import argparse
import getpass
import json
import platform
import socket
import statistics
import time
from typing import Any

import psycopg2


def median_ms(values: list[float]) -> float:
    return statistics.median(values) * 1000


def timed_connect(host: str, port: int, timeout: float) -> float:
    started = time.perf_counter()
    with socket.create_connection((host, port), timeout=timeout):
        return time.perf_counter() - started


def run_query(conn, sql: str, params: tuple[Any, ...] = ()) -> tuple[list[tuple], float]:
    started = time.perf_counter()
    with conn.cursor() as cur:
        cur.execute(sql, params)
        rows = cur.fetchall() if cur.description else []
    return rows, time.perf_counter() - started


def main() -> None:
    parser = argparse.ArgumentParser(description="Diagnose network and PostgreSQL query latency to an FDW source.")
    parser.add_argument("--host", required=True, help="Remote PostgreSQL or PgBouncer hostname")
    parser.add_argument("--port", required=True, type=int, help="Remote PostgreSQL/PgBouncer port")
    parser.add_argument("--database", required=True, help="Database name")
    parser.add_argument("--user", required=True, help="Database username")
    parser.add_argument("--relation", default="basedata.buildings", help="Schema-qualified spatial relation")
    parser.add_argument("--ags", required=True, help="AGS value to inspect")
    parser.add_argument("--runs", type=int, default=7, help="Repeated timing samples (default: 7)")
    parser.add_argument("--timeout", type=float, default=8, help="Connect timeout in seconds")
    args = parser.parse_args()
    if args.runs < 1:
        parser.error("--runs must be at least 1")
    if "." not in args.relation:
        parser.error("--relation must be schema-qualified, e.g. basedata.buildings")
    schema, relation = args.relation.split(".", 1)
    for value, label in ((schema, "schema"), (relation, "relation")):
        if not value.replace("_", "").isalnum():
            parser.error(f"Invalid {label} identifier: {value!r}")
    qtable = f'"{schema}"."{relation}"'
    password = getpass.getpass(f"Password for {args.user}@{args.host}: ")

    print("=== Client/network context ===")
    print(f"Client: {platform.platform()}")
    print(f"Target: {args.host}:{args.port}/{args.database}")
    try:
        addresses = sorted(
            {str(item[4][0]) for item in socket.getaddrinfo(args.host, args.port, type=socket.SOCK_STREAM)}
        )
        print("Resolved addresses:", ", ".join(addresses))
        handshakes = [timed_connect(args.host, args.port, args.timeout) for _ in range(args.runs)]
        print(
            f"TCP connect median: {median_ms(handshakes):.2f} ms; samples: {[round(x * 1000, 2) for x in handshakes]}"
        )
    except Exception as exc:
        print(f"TCP/DNS diagnostic failed: {type(exc).__name__}: {exc}")
        raise SystemExit(2) from exc

    connect_started = time.perf_counter()
    try:
        conn = psycopg2.connect(
            host=args.host,
            port=args.port,
            dbname=args.database,
            user=args.user,
            password=password,
            connect_timeout=max(2, int(args.timeout)),
            application_name="infdb-fdw-network-diagnostic",
        )
    except Exception as exc:
        print(f"PostgreSQL login failed: {type(exc).__name__}: {exc}")
        raise SystemExit(3) from exc
    connect_seconds = time.perf_counter() - connect_started
    print(f"PostgreSQL connect+authentication: {connect_seconds * 1000:.2f} ms")

    try:
        print("\n=== Server/session identity ===")
        identity, _ = run_query(
            conn,
            """SELECT version(), current_database(), current_user,
                      inet_server_addr()::text, inet_server_port(),
                      pg_backend_pid(), current_setting('transaction_read_only'),
                      current_setting('ssl', true)""",
        )
        print(json.dumps(identity[0], indent=2, default=str))
        print("Note: a proxy/pooler cannot be reliably confirmed from the SQL endpoint alone.")
        extensions, _ = run_query(
            conn,
            "SELECT extname, extversion FROM pg_extension "
            "WHERE extname IN ('postgis', 'postgres_fdw') ORDER BY extname",
        )
        print("Installed relevant extensions:", extensions or "none visible")

        columns, _ = run_query(
            conn,
            """SELECT column_name FROM information_schema.columns
               WHERE table_schema = %s AND table_name = %s""",
            (schema, relation),
        )
        column_names = {column for (column,) in columns}
        scope_col = (
            "gemeindeschluessel" if "gemeindeschluessel" in column_names else "ags" if "ags" in column_names else None
        )
        geom_col = "geom" if "geom" in column_names else "geometry" if "geometry" in column_names else None
        if scope_col is None or geom_col is None:
            missing = []
            if scope_col is None:
                missing.append("AGS column (gemeindeschluessel or ags)")
            if geom_col is None:
                missing.append("geometry column (geom or geometry)")
            raise SystemExit(f"{args.relation} is missing required {' and '.join(missing)}")
        qscope = f'"{scope_col}"'
        qgeom = f'"{geom_col}"'

        print("\n=== Round-trip and database workload timings ===")
        for label, sql, params in (
            ("SELECT 1", "SELECT 1", ()),
            ("AGS count", f"SELECT count(*) FROM {qtable} WHERE {qscope}::text = %s", (args.ags,)),
            (
                "Spatial aggregate",
                f"""SELECT count(*) FROM {qtable}
                    WHERE {qscope}::text = %s
                      AND ST_DWithin({qgeom}, ST_Centroid({qgeom}), 1)""",
                (args.ags,),
            ),
        ):
            samples: list[float] = []
            result = None
            for _ in range(args.runs):
                rows, elapsed = run_query(conn, sql, params)
                samples.append(elapsed)
                result = rows[0][0] if rows else None
            sample_ms = [round(x * 1000, 2) for x in samples]
            print(f"{label}: result={result}; median={median_ms(samples):.2f} ms; samples={sample_ms}")

        print("\n=== Geometry transfer estimate (read only) ===")
        rows, _ = run_query(
            conn,
            f"""SELECT count(*), coalesce(sum(pg_column_size({qgeom})), 0)
                FROM {qtable} WHERE {qscope}::text = %s""",
            (args.ags,),
        )
        row_count, geom_bytes = rows[0]
        geom_mib = geom_bytes / (1024 * 1024)
        print(f"Matching rows: {row_count}; stored geometry payload estimate: {geom_bytes} bytes ({geom_mib:.2f} MiB)")
        if row_count:
            print(f"Approx. geometry bytes per row: {geom_bytes / row_count:.1f}")

        print("\n=== Source plan ===")
        plan, _ = run_query(
            conn,
            f"""EXPLAIN (ANALYZE, BUFFERS, VERBOSE, FORMAT TEXT)
                SELECT count(*) FROM {qtable}
                WHERE {qscope}::text = %s
                  AND ST_DWithin({qgeom}, ST_Centroid({qgeom}), 1)""",
            (args.ags,),
        )
        for (line,) in plan:
            print(line)

        print("\n=== Relevant indexes ===")
        indexes, _ = run_query(
            conn,
            """SELECT indexname, indexdef FROM pg_indexes
               WHERE schemaname = %s AND tablename = %s
               ORDER BY indexname""",
            (schema, relation),
        )
        if indexes:
            for name, definition in indexes:
                print(f"{name}: {definition}")
        else:
            print("No visible indexes found (permissions can limit catalog visibility).")

        print("\n=== How to read this ===")
        print("• High TCP connect time points to DNS, route, VPN, firewall, or proxy connection setup.")
        print("• Low TCP time but high SELECT 1 time points to PostgreSQL/proxy round-trip or server load.")
        print("• Fast aggregates but a slow FDW benchmark usually means geometry/result transfer or FDW network path.")
        print(
            "• A sequential scan or large row estimate in the source plan suggests "
            "checking AGS indexes and ANALYZE statistics."
        )
        print("• EXPLAIN ANALYZE excludes sending result rows to the client; compare it with client-observed timings.")
        print(
            "• If PgBouncer admin access is available, inspect SHOW POOLS and SHOW STATS "
            "on its pgbouncer admin database."
        )
        print(
            "• Run this from the same machine/network as the benchmark; compare VPN off/on "
            "and repeat at different times."
        )
    finally:
        conn.close()


if __name__ == "__main__":
    main()
