#!/usr/bin/env python3
"""Benchmark direct source access vs. FDW pushdown and no-pushdown.

This script compares three execution modes for the same spatial filter workload:
1. source-direct: query the existing PostGIS source database directly
2. fdw-no-pushdown: foreign table without remote PostGIS pushdown metadata
3. fdw-pushdown: foreign table with the server configured for PostGIS pushdown

The workload is a synthetic-but-representative geometry predicate that forces a
PostGIS evaluation on the geometry column while restricting to a municipality.
The direct-source baseline avoids duplicating source data into InfDB, though its
network path differs from the FDW cases.

Examples:
    python scripts/fdw_pushdown_benchmark.py --ags 091620000000 --runs 3
    python scripts/fdw_pushdown_benchmark.py --ags 091620000000 --relation basedata.buildings
"""

from __future__ import annotations

import argparse
import inspect
import os
import statistics
import time
import uuid
from typing import Iterable, Tuple

from pyinfdb import InfDB
from pyinfdb.redaction import redact


def _quote_identifier(identifier: str) -> str:
    return '"' + str(identifier).replace('"', '""') + '"'


def _quote_literal(value: object) -> str:
    return "'" + str(value).replace("'", "''") + "'"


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


def _find_spatial_table(
    db, preferred_relation: str | None = None, schemas: Iterable[str] = ("basedata", "opendata")
) -> Tuple[str, str, str, str]:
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
    raise RuntimeError(
        "No spatial table with a municipality key and geometry column found in basedata/opendata schemas"
    )


def _ensure_fdw_server(
    db, server_name: str, host: str, port: int, dbname: str, username: str, password: str, enable_pushdown: bool
) -> bool:
    quoted_server = _quote_identifier(server_name)
    db.execute_query(
        f"CREATE SERVER IF NOT EXISTS {quoted_server} FOREIGN DATA WRAPPER postgres_fdw "
        f"OPTIONS (host {_quote_literal(host)}, port {_quote_literal(port)}, dbname {_quote_literal(dbname)});"
    )
    mapping_sql = (
        f"CREATE USER MAPPING IF NOT EXISTS FOR CURRENT_USER SERVER {quoted_server} "
        f"OPTIONS (user {_quote_literal(username)}, password {_quote_literal(password)});"
    )
    conn = getattr(db, "conn", None)
    params = inspect.signature(db.execute_query).parameters
    has_log_query = "log_query" in params or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
    if conn is not None and hasattr(conn, "autocommit") and hasattr(conn, "commit"):
        prev_autocommit = conn.autocommit
        sampling_disabled = False
        try:
            if not prev_autocommit:
                conn.autocommit = True
            db.execute_query("SET log_transaction_sample_rate = 0;")
            sampling_disabled = True
            conn.autocommit = False
            try:
                db.execute_query("SAVEPOINT bench_log_suppress;")
                db.execute_query("SET LOCAL log_statement = 'none';")
                db.execute_query("SET LOCAL log_min_error_statement = 'panic';")
                db.execute_query("SET LOCAL log_min_duration_statement = -1;")
                db.execute_query("SET LOCAL log_min_duration_sample = -1;")
                db.execute_query("SET LOCAL log_transaction_sample_rate = 0;")
                db.execute_query("RELEASE SAVEPOINT bench_log_suppress;")
            except Exception as exc:
                db.execute_query("ROLLBACK TO SAVEPOINT bench_log_suppress;")
                db.execute_query("RELEASE SAVEPOINT bench_log_suppress;")
                raise RuntimeError(f"Could not suppress PostgreSQL credential logging: {exc}") from None
            if has_log_query:
                db.execute_query(mapping_sql, log_query=False)
            else:
                db.execute_query(mapping_sql)
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.autocommit = prev_autocommit
            if sampling_disabled:
                try:
                    db.execute_query("RESET log_transaction_sample_rate;")
                except Exception:
                    pass
    elif has_log_query:
        db.execute_query(mapping_sql, log_query=False)
    else:
        db.execute_query(mapping_sql)
    if enable_pushdown:
        try:
            rows = db.execute_query(
                "SELECT srvoptions FROM pg_foreign_server WHERE srvname = %s;",
                (server_name,),
            )
            current_options = rows[0][0] if rows else []
            extensions_option_exists = False
            if current_options:
                for option in current_options:
                    normalized = str(option).strip().lower()
                    if normalized.startswith("extensions="):
                        extensions_option_exists = True
                        value = normalized.split("=", 1)[1].strip().strip("'")
                        if value == "postgis":
                            print(f"✓ FDW server '{server_name}' already has PostGIS pushdown enabled.")
                            return True
            operation = "SET" if extensions_option_exists else "ADD"
            db.execute_query(f"ALTER SERVER {quoted_server} OPTIONS ({operation} extensions 'postgis');")
            print(f"✓ {operation.title()} PostGIS pushdown option for FDW server '{server_name}'")
            return True
        except Exception as exc:
            msg = str(exc).lower()
            if "invalid option" in msg or "not a valid option" in msg or "unrecognized option" in msg:
                print(
                    f"⚠ This postgres_fdw installation rejected the 'extensions' option ({exc}); "
                    "PostGIS pushdown is unavailable and the benchmark will skip it."
                )
                return False
            raise
    return True


def _import_fdw_schema(db, server_name: str, remote_schema: str, local_schema: str) -> None:
    db.execute_query(f"DROP SCHEMA IF EXISTS {_quote_identifier(local_schema)} CASCADE;")
    db.execute_query(f"CREATE SCHEMA {_quote_identifier(local_schema)};")
    db.execute_query(
        f"IMPORT FOREIGN SCHEMA {_quote_identifier(remote_schema)} "
        f"FROM SERVER {_quote_identifier(server_name)} INTO {_quote_identifier(local_schema)};"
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


class _PsycopgAdapter:
    """Expose psycopg cursors through the execute_query interface used below."""

    def __init__(self, connection):
        self.connection = connection

    def execute_query(self, query: str, params=None):
        with self.connection.cursor() as cursor:
            cursor.execute(query, params)
            return cursor.fetchall()


def benchmark_case(
    db, label: str, table_name: str, scope_col: str, geom_col: str, ags: str, runs: int, warmup: int = 0
) -> dict:
    results: list[float] = []
    result_count: int | None = None
    query = f"""
        SELECT COUNT(*)
        FROM {table_name}
        WHERE {scope_col} = %s
          AND ST_DWithin({geom_col}, ST_Centroid({geom_col}), 1)
    """
    for _ in range(warmup):
        db.execute_query(query, (ags,))
    for _ in range(runs):
        start = time.perf_counter()
        row = db.execute_query(query, (ags,))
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


def _print_remote_plan(db, label: str, table_name: str, scope_col: str, geom_col: str, ags: str) -> None:
    """Show the planner's remote SQL, which is the direct pushdown check."""
    rows = db.execute_query(
        f"""EXPLAIN (VERBOSE, COSTS OFF)
            SELECT COUNT(*) FROM {table_name}
            WHERE {scope_col} = %s
              AND ST_DWithin({geom_col}, ST_Centroid({geom_col}), 1)
        """,
        (ags,),
    )
    plan = [str(row[0]) for row in rows]
    remote_sql = [line.strip() for line in plan if "Remote SQL:" in line]
    print(f"\n{label} plan:")
    for line in remote_sql or plan:
        print(f"  {line}")


def _schema_targets_from_config(
    fdw_cfg: dict, preferred_relations: list[str] | None = None
) -> list[tuple[str, str | None, str | None]]:
    if preferred_relations:
        preferred_targets: list[tuple[str, str | None, str | None]] = []
        for preferred_relation in preferred_relations:
            schema, relation = _parse_relation_name(preferred_relation)
            preferred_targets.append((schema, relation, schema))
        return preferred_targets

    schema_entries = (
        fdw_cfg.get("schemas") if isinstance(fdw_cfg, dict) and isinstance(fdw_cfg.get("schemas"), list) else []
    )
    if schema_entries:
        targets: list[tuple[str, str | None, str | None]] = []
        seen: set[str] = set()
        for entry in schema_entries:
            if not isinstance(entry, dict):
                continue
            remote_schema = entry.get("foreign_schema")
            local_schema = entry.get("local_schema")
            if remote_schema and remote_schema not in seen:
                seen.add(remote_schema)
                targets.append((remote_schema, None, local_schema))
        if targets:
            return targets

    return [
        ("basedata", None, "basedata"),
        ("opendata", None, "opendata"),
        ("citydb", None, "citydb"),
    ]


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Benchmark direct source queries vs FDW with and without PostGIS pushdown."
    )
    parser.add_argument(
        "--ags", default=None, help="Municipality AGS to benchmark (default: auto-detect from source database)"
    )
    parser.add_argument("--runs", type=int, default=3, help="Number of repeats per benchmark (default: 3)")
    parser.add_argument("--warmup", type=int, default=1, help="Unmeasured warm-up queries per mode (default: 1)")
    parser.add_argument(
        "--relation",
        action="append",
        default=None,
        help=(
            "Schema-qualified relation to benchmark; repeat for multiple relations, "
            "e.g. --relation basedata.buildings --relation basedata.roads"
        ),
    )
    parser.add_argument(
        "--skip-no-pushdown",
        action="store_true",
        help="Skip the FDW benchmark without PostGIS pushdown and run only direct plus pushdown modes",
    )
    parser.add_argument(
        "--direct-host",
        default=None,
        help="Host used by this script for direct-source queries (defaults to localhost for host.docker.internal)",
    )
    parser.add_argument(
        "--direct-port",
        type=int,
        default=None,
        help="Port used by direct-source queries (defaults to the FDW source port)",
    )
    parser.add_argument("--list-ags", action="store_true", help="List available AGS codes and exit")
    args = parser.parse_args()

    infdb = InfDB(tool_name="infdb-import", config_path="configs/config-infdb-import.yml")

    fdw_cfg = infdb.get_config_value([infdb.get_toolname(), "fdw"]) or {}
    central_cfg = fdw_cfg.get("central_db") or {}

    def _resolve_fdw(key: str, env_name: str, *, strip_whitespace: bool = True) -> str:
        env_val = os.getenv(env_name)
        if env_val is not None:
            if strip_whitespace:
                if env_val.strip():
                    return env_val.strip()
            elif env_val != "":
                return env_val
        raw = central_cfg.get(key)
        if raw is None or str(raw).strip().lower() in {"", "none", "null"}:
            raise RuntimeError(f"Missing FDW central DB setting: set {env_name} or fdw.central_db.{key}")
        return str(raw).strip() if strip_whitespace else str(raw)

    remote_host = _resolve_fdw("host", "INFDB_FDW_CENTRAL_HOST")
    remote_port = int(_resolve_fdw("port", "INFDB_FDW_CENTRAL_PORT"))
    remote_db = _resolve_fdw("db", "INFDB_FDW_CENTRAL_DB")
    remote_user = _resolve_fdw("user", "INFDB_FDW_CENTRAL_USER")
    remote_password = _resolve_fdw("password", "INFDB_FDW_CENTRAL_PASSWORD", strip_whitespace=False)

    # The FDW host is normally host.docker.internal because PostgreSQL runs in
    # Docker. The Python benchmark runs on the host, where localhost reaches it.
    direct_host = args.direct_host or ("localhost" if remote_host == "host.docker.internal" else remote_host)
    direct_port = args.direct_port or remote_port
    schema_targets = _schema_targets_from_config(fdw_cfg, args.relation)
    print(f"Direct source: {direct_host}:{direct_port}/{remote_db}")
    print(f"FDW source configured as: {remote_host}:{remote_port}/{remote_db}")

    import psycopg2

    try:
        remote_conn = psycopg2.connect(
            host=direct_host,
            port=direct_port,
            dbname=remote_db,
            user=remote_user,
            password=remote_password,
            connect_timeout=5,
        )
    except Exception as exc:
        raise RuntimeError(
            f"Cannot connect directly to the source at {direct_host}:{direct_port}/{remote_db}. "
            "Set fdw.central_db to the source database and ensure it is reachable from the host."
        ) from exc

    try:
        source = _PsycopgAdapter(remote_conn)
        try:
            postgis = source.execute_query("SELECT 1 FROM pg_extension WHERE extname = 'postgis';")
            if not postgis:
                print("⚠ PostGIS is not installed in the source database.")
        except Exception as exc:
            print(f"⚠ Could not verify source PostGIS ({exc}).")

        if args.list_ags:
            try:
                scope_col, _ = _get_table_info(source, "basedata", "buildings")
                rows = source.execute_query(
                    f"SELECT {scope_col}, COUNT(*) FROM basedata.buildings GROUP BY {scope_col} ORDER BY COUNT(*) DESC;"
                )
            except Exception as exc:
                raise RuntimeError(f"Could not list AGS values from source basedata.buildings: {exc}") from exc
            print("AGS values in source basedata.buildings:")
            for ags, count in rows:
                print(f"  {ags}: {count} buildings")
            return

        all_results = []
        run_id = uuid.uuid4().hex[:8]
        with infdb.connect() as db:
            for remote_schema, preferred_relation, _local_schema in schema_targets:
                try:
                    if preferred_relation:
                        schema, relation = remote_schema, preferred_relation
                    else:
                        schema, relation, _, _ = _find_spatial_table(source, schemas=(remote_schema,))
                except Exception as exc:
                    print(f"⚠ No usable spatial table found in schema '{remote_schema}' ({exc}); skipping.")
                    continue

                source_table = f"{_quote_identifier(schema)}.{_quote_identifier(relation)}"
                try:
                    source_scope_col, source_geom_col = _get_table_info(source, schema, relation)
                except ValueError as exc:
                    print(f"⚠ Skipping {schema}.{relation}: {exc}")
                    continue
                if args.ags:
                    ags_to_benchmark = args.ags
                else:
                    rows = source.execute_query(
                        f"SELECT {source_scope_col}, COUNT(*) FROM {source_table} "
                        f"GROUP BY {source_scope_col} ORDER BY COUNT(*) DESC LIMIT 1;"
                    )
                    if not rows:
                        print(f"⚠ No AGS values found in {schema}.{relation}; skipping.")
                        continue
                    ags_to_benchmark = rows[0][0]
                    print(f"ℹ Using AGS {ags_to_benchmark} ({rows[0][1]} rows in source {schema}.{relation}).")

                source_scope_count = source.execute_query(
                    f"SELECT COUNT(*) FROM {source_table} WHERE {source_scope_col}::text = %s;",
                    (str(ags_to_benchmark),),
                )[0][0]
                if not source_scope_count:
                    similar_codes = source.execute_query(
                        f"""SELECT {source_scope_col}::text, COUNT(*)
                            FROM {source_table}
                            WHERE {source_scope_col}::text LIKE %s
                            GROUP BY {source_scope_col}
                            ORDER BY COUNT(*) DESC
                            LIMIT 10;""",
                        (f"%{ags_to_benchmark}%",),
                    )
                    suggestion = "; ".join(f"{code} ({count} rows)" for code, count in similar_codes)
                    details = (
                        f" Similar stored codes: {suggestion}."
                        if suggestion
                        else " No similar stored codes were found."
                    )
                    raise ValueError(
                        f"AGS {ags_to_benchmark!r} has no rows in source {schema}.{relation}. "
                        f"Check the exact value with --list-ags or query the source database.{details}"
                    )

                schema_results = []
                relation_label = f"{remote_schema}.{relation}"
                source_result = benchmark_case(
                    source,
                    f"source_direct::{relation_label}",
                    source_table,
                    source_scope_col,
                    source_geom_col,
                    ags_to_benchmark,
                    args.runs,
                    args.warmup,
                )
                schema_results.append(source_result)

                # Put run_id before remote_schema and cap to PostgreSQL's 63-byte identifier limit
                # so long schema names cannot truncate run_id and collide across concurrent runs.
                no_pushdown_server = f"fdw_no_{run_id}_{remote_schema}"[:63]
                pushdown_server = f"fdw_yes_{run_id}_{remote_schema}"[:63]
                # Keep benchmark imports isolated from configured application schemas.
                no_pushdown_schema = f"bench_no_{run_id}_{remote_schema}"[:63]
                pushdown_schema = f"bench_yes_{run_id}_{remote_schema}"[:63]
                created_schemas: list[str] = []
                created_servers: list[str] = []
                try:
                    if args.skip_no_pushdown:
                        print("ℹ Skipping FDW without pushdown (--skip-no-pushdown).")
                    else:
                        try:
                            _ensure_fdw_server(
                                db,
                                no_pushdown_server,
                                remote_host,
                                remote_port,
                                remote_db,
                                remote_user,
                                remote_password,
                                enable_pushdown=False,
                            )
                            created_servers.append(no_pushdown_server)
                            _import_fdw_schema(db, no_pushdown_server, remote_schema, no_pushdown_schema)
                            created_schemas.append(no_pushdown_schema)
                            no_pushdown_table = f"{_quote_identifier(no_pushdown_schema)}.{_quote_identifier(relation)}"
                            remote_scope_col, remote_geom_col = _get_table_info(db, no_pushdown_schema, relation)
                            _print_remote_plan(
                                db,
                                f"fdw_no_pushdown::{relation_label}",
                                no_pushdown_table,
                                remote_scope_col,
                                remote_geom_col,
                                ags_to_benchmark,
                            )
                            no_pushdown_result = benchmark_case(
                                db,
                                f"fdw_no_pushdown::{relation_label}",
                                no_pushdown_table,
                                remote_scope_col,
                                remote_geom_col,
                                ags_to_benchmark,
                                args.runs,
                                args.warmup,
                            )
                            schema_results.append(no_pushdown_result)
                        except Exception as e:
                            safe_err = redact(str(e), [remote_password])
                            print(
                                f"⚠ FDW without pushdown not available for schema '{remote_schema}' "
                                f"({safe_err}); skipping."
                            )

                    # Pushdown is independent of the no-pushdown case. This allows
                    # a pushdown-only run when geometry transfer is prohibitively slow.
                    try:
                        pushdown_supported = _ensure_fdw_server(
                            db,
                            pushdown_server,
                            remote_host,
                            remote_port,
                            remote_db,
                            remote_user,
                            remote_password,
                            enable_pushdown=True,
                        )
                        created_servers.append(pushdown_server)
                        if not pushdown_supported:
                            print(
                                "ℹ FDW pushdown is unsupported on this server; "
                                f"skipping pushdown benchmark for schema '{remote_schema}'."
                            )
                        else:
                            # Import through this server so its extensions option is tested.
                            _import_fdw_schema(db, pushdown_server, remote_schema, pushdown_schema)
                            created_schemas.append(pushdown_schema)
                            pushdown_table = f"{_quote_identifier(pushdown_schema)}.{_quote_identifier(relation)}"
                            pushdown_scope_col, pushdown_geom_col = _get_table_info(db, pushdown_schema, relation)
                            _print_remote_plan(
                                db,
                                f"fdw_pushdown::{relation_label}",
                                pushdown_table,
                                pushdown_scope_col,
                                pushdown_geom_col,
                                ags_to_benchmark,
                            )
                            pushdown_result = benchmark_case(
                                db,
                                f"fdw_pushdown::{relation_label}",
                                pushdown_table,
                                pushdown_scope_col,
                                pushdown_geom_col,
                                ags_to_benchmark,
                                args.runs,
                                args.warmup,
                            )
                            schema_results.append(pushdown_result)
                    except Exception as e:
                        safe_err = redact(str(e), [remote_password])
                        print(f"⚠ FDW with pushdown not available for schema '{remote_schema}' ({safe_err}); skipping.")
                finally:
                    # Clean up only disposable schemas and servers created by this run.
                    for tmp_schema in created_schemas:
                        try:
                            db.execute_query(f"DROP SCHEMA IF EXISTS {_quote_identifier(tmp_schema)} CASCADE;")
                        except Exception:
                            pass
                    for tmp_server in created_servers:
                        try:
                            db.execute_query(f"DROP SERVER IF EXISTS {_quote_identifier(tmp_server)} CASCADE;")
                        except Exception:
                            pass

                print(f"\nSchema: {remote_schema}; relation: {relation}; AGS: {ags_to_benchmark}; runs={args.runs}")
                for item in schema_results:
                    print(
                        f"- {item['label']}: median={item['median_seconds']:.4f}s, "
                        f"samples={item['samples_seconds']}, count={item['count']}"
                    )
                all_results.extend(schema_results)

        print("\n=== Overall summary ===")
        if all_results:
            for item in all_results:
                print(
                    f"{item['label']} | {item['table']} | median={item['median_seconds']:.4f}s | count={item['count']}"
                )

            source_by_relation = {
                item["label"].split("::", 1)[1]: item
                for item in all_results
                if item["label"].startswith("source_direct::")
            }
            no_by_relation = {
                item["label"].split("::", 1)[1]: item
                for item in all_results
                if item["label"].startswith("fdw_no_pushdown::")
            }
            push_by_relation = {
                item["label"].split("::", 1)[1]: item
                for item in all_results
                if item["label"].startswith("fdw_pushdown::")
            }
            comparable = sorted(set(source_by_relation) & (set(no_by_relation) | set(push_by_relation)))
            if comparable:
                print("\nFDW / direct source runtime (same data, includes an extra database hop):")
                for relation_label in comparable:
                    baseline = source_by_relation[relation_label]["median_seconds"]
                    baseline_count = source_by_relation[relation_label]["count"]
                    print(f"{relation_label}:")
                    if relation_label in no_by_relation:
                        no_count = no_by_relation[relation_label]["count"]
                        if no_count != baseline_count:
                            print(
                                f"- ⚠ FDW without pushdown row count mismatch "
                                f"(fdw={no_count}, direct={baseline_count}); skipping ratio"
                            )
                        else:
                            ratio = no_by_relation[relation_label]["median_seconds"] / baseline
                            print(f"- FDW without pushdown: {ratio:.2f}x direct-source runtime")
                    if relation_label in push_by_relation:
                        push_count = push_by_relation[relation_label]["count"]
                        if push_count != baseline_count:
                            print(
                                f"- ⚠ FDW with pushdown row count mismatch "
                                f"(fdw={push_count}, direct={baseline_count}); skipping ratio"
                            )
                        else:
                            ratio = push_by_relation[relation_label]["median_seconds"] / baseline
                            print(f"- FDW with pushdown: {ratio:.2f}x direct-source runtime")
    finally:
        remote_conn.close()


if __name__ == "__main__":
    import importlib.util

    if importlib.util.find_spec("psycopg2") is None:
        raise SystemExit("This script requires psycopg2; install it with `pip install psycopg2-binary`.")
    main()
