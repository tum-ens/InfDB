#!/usr/bin/env python3
"""Compare local and FDW linear heat-density outputs across two databases."""

from __future__ import annotations

import argparse
import hashlib
import json
from typing import Any


def _geometry_key(wkb: bytes) -> str:
    return hashlib.sha256(wkb).hexdigest()


def _sort_key(row: tuple) -> tuple:
    street_id, heat, length, density, srid = row
    numeric = tuple(
        (value is not None, float(value) if value is not None else 0.0) for value in (heat, length, density)
    )
    return (*numeric, str(srid), str(street_id))


def compare_rows(local_rows: list[tuple], fdw_rows: list[tuple], tolerance: float) -> dict:
    def group_by_geometry(rows: list[tuple]) -> dict[str, list[tuple]]:
        grouped: dict[str, list[tuple]] = {}
        for street_id, wkb, heat, length, density, srid in rows:
            if wkb is None:
                raise ValueError(f"Output row {street_id!r} has NULL geometry")
            grouped.setdefault(_geometry_key(bytes(wkb)), []).append((street_id, heat, length, density, srid))
        for group in grouped.values():
            group.sort(key=_sort_key)
        return grouped

    local_by_geometry = group_by_geometry(local_rows)
    fdw_by_geometry = group_by_geometry(fdw_rows)
    missing_rows = 0
    missing_ids: list[Any] = []
    missing_geometry_hashes = []
    mismatches = []
    id_mismatches = 0

    for geometry_key in sorted(local_by_geometry.keys() | fdw_by_geometry.keys()):
        local_group = local_by_geometry.get(geometry_key, [])
        fdw_group = fdw_by_geometry.get(geometry_key, [])
        paired_count = min(len(local_group), len(fdw_group))
        if len(local_group) != len(fdw_group):
            missing_rows += abs(len(local_group) - len(fdw_group))
            missing_geometry_hashes.append(geometry_key)
            missing_ids.extend(row[0] for row in (local_group[paired_count:] or fdw_group[paired_count:]))

        for local, fdw in zip(local_group, fdw_group, strict=False):
            id_mismatches += local[0] != fdw[0]
            values_match = all(
                (a is None and b is None) or (a is not None and b is not None and abs(float(a) - float(b)) <= tolerance)
                for a, b in zip(local[1:4], fdw[1:4], strict=True)
            )
            if not values_match or local[4] != fdw[4]:
                mismatches.append((local[0], fdw[0]))

    return {
        "missing_rows": missing_rows,
        "missing_geometries": len(missing_geometry_hashes),
        "mismatched_rows": len(mismatches),
        "id_mismatched_rows": id_mismatches,
        "sample_missing_ids": sorted(missing_ids)[:10],
        "sample_missing_geometry_hashes": missing_geometry_hashes[:10],
        "sample_mismatched_ids": mismatches[:10],
        "passed": missing_rows == 0 and not mismatches and len(local_rows) == len(fdw_rows),
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--local-dsn", help="Connection string for the local baseline database")
    parser.add_argument("--fdw-dsn", help="Connection string for the FDW destination database")
    parser.add_argument("--dsn", help="Legacy single-database DSN, for same-database comparisons")
    parser.add_argument("--local-schema", default="linear_heat_density")
    parser.add_argument("--fdw-schema", default="linear_heat_density")
    parser.add_argument("--table", default="linear_heat_density")
    parser.add_argument("--tolerance", type=float, default=1e-6)
    args = parser.parse_args()
    try:
        import psycopg2
    except ImportError as exc:
        raise SystemExit("Install psycopg2-binary to run validation") from exc

    if args.dsn:
        local_dsn = fdw_dsn = args.dsn
    else:
        local_dsn, fdw_dsn = args.local_dsn, args.fdw_dsn
    if not local_dsn or not fdw_dsn:
        parser.error("provide both --local-dsn and --fdw-dsn, or use --dsn for a single database")

    def quote_ident(value: str) -> str:
        return '"' + value.replace('"', '""') + '"'

    def load_rows(dsn: str, schema: str) -> tuple[list[tuple], dict]:
        relation = f"{quote_ident(schema)}.{quote_ident(args.table)}"
        with psycopg2.connect(dsn) as conn, conn.cursor() as cur:
            cur.execute(
                f"SELECT street_id, ST_AsEWKB(ST_Normalize(geom)), total_heat_demand, "
                f"street_length, linear_heat_density, ST_SRID(geom) FROM {relation}"
            )
            rows = cur.fetchall()
            cur.execute(f"SELECT COUNT(*), COALESCE(SUM(total_heat_demand), 0) FROM {relation}")
            summary_row = cur.fetchone()
            if summary_row is None:
                raise RuntimeError(f"Could not aggregate summary for {relation}")
            count, heat_total = summary_row
            return rows, {"rows": count, "total_heat_demand": float(heat_total)}

    local_rows, local_stats = load_rows(local_dsn, args.local_schema)
    fdw_rows, fdw_stats = load_rows(fdw_dsn, args.fdw_schema)
    comparison = compare_rows(local_rows, fdw_rows, args.tolerance)
    report = {
        "total_streets": max(len(local_rows), len(fdw_rows)),
        **comparison,
        "local": local_stats,
        "fdw": fdw_stats,
        "tolerance": args.tolerance,
        "passed": comparison["passed"] and local_stats["rows"] == fdw_stats["rows"],
    }
    print(json.dumps(report, indent=2))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
