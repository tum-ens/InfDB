#!/usr/bin/env python3
"""Phase selection and golden-reference physical plausibility checks for weekend deep E2E runs."""

from __future__ import annotations

import argparse
import contextlib
import dataclasses
import json
import math
import os
import sys
from typing import Any, Sequence

ALL_PHASES: tuple[int, ...] = (1, 2, 3, 4, 5)


@dataclasses.dataclass(frozen=True)
class PlausibilityBounds:
    """Physically plausible aggregate bounds for German residential municipality demo outputs."""

    min_buildings: int = 1
    min_street_segments: int = 1
    min_typed_building_ratio: float = 0.25
    min_demand_coverage_ratio: float = 0.9
    min_specific_heat_kwh_m2_a: float = 20.0
    max_specific_heat_kwh_m2_a: float = 500.0
    min_lhd_kwh_m_a: float = 1.0
    max_lhd_kwh_m_a: float = 100_000.0


DEFAULT_BOUNDS = PlausibilityBounds()


@dataclasses.dataclass(frozen=True)
class AgsMetrics:
    """Aggregate SQL metrics collected for a single municipality (AGS)."""

    ags: str
    building_count: int
    invalid_building_geoms: int
    nonpositive_floor_area_rows: int
    demand_row_count: int
    invalid_demand_rows: int
    median_specific_heat_kwh_m2_a: float
    lhd_segment_count: int
    invalid_lhd_rows: int
    total_heat_demand_kwh_a: float
    median_lhd_kwh_m_a: float
    typed_building_count: int | None = None


def parse_phases(raw: str) -> list[int]:
    """Parse a comma-separated phase list (e.g. ``'1,2,4'`` or ``'all'``) into sorted unique phase IDs."""
    cleaned = raw.strip().lower()
    if not cleaned or cleaned == "all":
        return list(ALL_PHASES)
    selected: list[int] = []
    for token in cleaned.split(","):
        item = token.strip()
        if not item:
            continue
        if not item.isdigit():
            raise ValueError(f"Invalid weekend phase {item!r}; expected integers from 1..5 or 'all'")
        num = int(item)
        if num not in ALL_PHASES:
            raise ValueError(f"Unknown weekend phase {num}; expected values from {list(ALL_PHASES)}")
        if num not in selected:
            selected.append(num)
    if not selected:
        raise ValueError("At least one weekend E2E phase must be selected")
    return sorted(selected)


def _is_finite_number(value: float) -> bool:
    return isinstance(value, (int, float)) and math.isfinite(float(value))


def evaluate_ags_metrics(
    metrics: AgsMetrics,
    bounds: PlausibilityBounds = DEFAULT_BOUNDS,
) -> list[str]:
    """Return a list of plausibility violations for ``metrics`` (empty list means PASS)."""
    errors: list[str] = []
    prefix = f"AGS {metrics.ags}"

    if metrics.building_count < bounds.min_buildings:
        errors.append(f"{prefix}: expected >= {bounds.min_buildings} buildings, got {metrics.building_count}")
    if metrics.typed_building_count is not None and metrics.typed_building_count < bounds.min_buildings:
        errors.append(
            f"{prefix}: expected >= {bounds.min_buildings} typed buildings (building_type IS NOT NULL), "
            f"got {metrics.typed_building_count}"
        )
    if metrics.typed_building_count is not None and metrics.building_count > 0:
        typed_ratio = metrics.typed_building_count / metrics.building_count
        if typed_ratio < bounds.min_typed_building_ratio:
            errors.append(
                f"{prefix}: typed building ratio {typed_ratio:.3f} "
                f"({metrics.typed_building_count}/{metrics.building_count}) "
                f"below minimum {bounds.min_typed_building_ratio:.2f}"
            )
    if metrics.invalid_building_geoms != 0:
        errors.append(f"{prefix}: found {metrics.invalid_building_geoms} invalid building geometries")
    if metrics.nonpositive_floor_area_rows != 0:
        errors.append(f"{prefix}: found {metrics.nonpositive_floor_area_rows} buildings with non-positive floor area")
    if metrics.demand_row_count < bounds.min_buildings:
        errors.append(f"{prefix}: expected >= {bounds.min_buildings} demand rows, got {metrics.demand_row_count}")
    eligible_buildings = (
        metrics.building_count if metrics.typed_building_count is None else metrics.typed_building_count
    )
    if eligible_buildings > 0:
        coverage = metrics.demand_row_count / eligible_buildings
        if coverage < bounds.min_demand_coverage_ratio:
            errors.append(
                f"{prefix}: demand coverage ratio {coverage:.3f} ({metrics.demand_row_count}/{eligible_buildings}) "
                f"below minimum {bounds.min_demand_coverage_ratio:.2f}"
            )
    if metrics.invalid_demand_rows != 0:
        errors.append(f"{prefix}: found {metrics.invalid_demand_rows} null/negative/non-finite demand rows")

    spec_heat = metrics.median_specific_heat_kwh_m2_a
    if not _is_finite_number(spec_heat) or not (
        bounds.min_specific_heat_kwh_m2_a <= spec_heat <= bounds.max_specific_heat_kwh_m2_a
    ):
        errors.append(
            f"{prefix}: median specific heating demand {spec_heat!r} kWh/(m2*a) outside "
            f"[{bounds.min_specific_heat_kwh_m2_a}, {bounds.max_specific_heat_kwh_m2_a}]"
        )

    if metrics.lhd_segment_count < bounds.min_street_segments:
        errors.append(
            f"{prefix}: expected >= {bounds.min_street_segments} LHD street segments, got {metrics.lhd_segment_count}"
        )
    if metrics.invalid_lhd_rows != 0:
        errors.append(f"{prefix}: found {metrics.invalid_lhd_rows} null/negative/non-finite LHD rows")

    total_heat = metrics.total_heat_demand_kwh_a
    if not _is_finite_number(total_heat) or total_heat <= 0:
        errors.append(f"{prefix}: expected finite positive total heat demand, got {total_heat!r}")

    med_lhd = metrics.median_lhd_kwh_m_a
    if not _is_finite_number(med_lhd) or not (bounds.min_lhd_kwh_m_a <= med_lhd <= bounds.max_lhd_kwh_m_a):
        errors.append(
            f"{prefix}: median linear heat density {med_lhd!r} kWh/(m*a) outside "
            f"[{bounds.min_lhd_kwh_m_a}, {bounds.max_lhd_kwh_m_a}]"
        )

    return errors


def query_ags_metrics(conn: Any, ags: str) -> AgsMetrics:
    """Query aggregate plausibility metrics for ``ags`` from a live InfDB PostgreSQL connection."""
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT
                count(DISTINCT d.building_objectid)::bigint,
                count(*) FILTER (WHERE geom IS NULL OR NOT ST_IsValid(geom))::bigint,
                count(*) FILTER (WHERE building_type IS NOT NULL)::bigint
            FROM basedata.buildings
            WHERE gemeindeschluessel = %s;
            """,
            (ags,),
        )
        building_count, invalid_geoms, typed_building_count = cur.fetchone()

        cur.execute(
            """
            SELECT
                count(*) FILTER (
                    WHERE s.floor_area IS NULL
                       OR s.floor_area <= 0
                       OR s.floor_area = 'NaN'::double precision
                       OR s.floor_area = 'Infinity'::double precision
                       OR s.floor_number IS NULL
                       OR s.floor_number <= 0
                )::bigint
            FROM ro_heat.buildings_refurbished_status s
            JOIN basedata.buildings b
              ON b.objectid = s.building_objectid
            WHERE b.gemeindeschluessel = %s;
            """,
            (ags,),
        )
        (nonpositive_floor_area,) = cur.fetchone()

        cur.execute(
            """
            SELECT
                count(DISTINCT d.building_objectid)::bigint,
                count(*) FILTER (
                    WHERE d."heating:demand[kWh]" IS NULL
                       OR d."heating:demand[kWh]" < 0
                       OR d."heating:demand[kWh]" = 'NaN'::double precision
                       OR d."heating:demand[kWh]" = 'Infinity'::double precision
                       OR NOT (d."heating:demand[kWh]" BETWEEN 0 AND 1e15)
                )::bigint,
                COALESCE(
                    percentile_cont(0.5) WITHIN GROUP (
                        ORDER BY d."heating:demand[kWh]" / NULLIF(s.floor_area * s.floor_number, 0)
                    ) FILTER (
                        WHERE d."heating:demand[kWh]" > 0
                          AND d."heating:demand[kWh]" <> 'NaN'::double precision
                          AND d."heating:demand[kWh]" <> 'Infinity'::double precision
                          AND s.floor_area > 0
                          AND s.floor_area <> 'NaN'::double precision
                          AND s.floor_area <> 'Infinity'::double precision
                          AND s.floor_number > 0
                    ),
                    0.0
                )::double precision
            FROM ro_heat.annual_heating_demand d
            JOIN ro_heat.buildings_refurbished_status s
              ON s.building_objectid = d.building_objectid
            JOIN basedata.buildings b
              ON b.objectid = s.building_objectid
            WHERE b.gemeindeschluessel = %s
              AND b.building_type IS NOT NULL;
            """,
            (ags,),
        )
        demand_count, invalid_demand, median_spec_heat = cur.fetchone()

        cur.execute(
            """
            SELECT
                count(DISTINCT d.building_objectid)::bigint,
                count(*) FILTER (
                    WHERE total_heat_demand IS NULL
                       OR total_heat_demand < 0
                       OR total_heat_demand = 'NaN'::numeric
                       OR total_heat_demand = 'Infinity'::numeric
                       OR street_length IS NULL
                       OR street_length <= 0
                       OR street_length = 'NaN'::numeric
                       OR street_length = 'Infinity'::numeric
                       OR linear_heat_density_residential IS NULL
                       OR linear_heat_density_residential < 0
                       OR linear_heat_density_residential = 'NaN'::numeric
                       OR linear_heat_density_residential = 'Infinity'::numeric
                )::bigint,
                COALESCE(sum(total_heat_demand), 0)::double precision,
                COALESCE(
                    percentile_cont(0.5) WITHIN GROUP (ORDER BY linear_heat_density_residential)
                    FILTER (WHERE linear_heat_density_residential > 0),
                    0.0
                )::double precision
            FROM linear_heat_density.linear_heat_density
            WHERE gemeindeschluessel = %s;
            """,
            (ags,),
        )
        lhd_count, invalid_lhd, total_heat, median_lhd = cur.fetchone()

    return AgsMetrics(
        ags=ags,
        building_count=int(building_count),
        invalid_building_geoms=int(invalid_geoms),
        nonpositive_floor_area_rows=int(nonpositive_floor_area),
        demand_row_count=int(demand_count),
        invalid_demand_rows=int(invalid_demand),
        median_specific_heat_kwh_m2_a=float(median_spec_heat),
        lhd_segment_count=int(lhd_count),
        invalid_lhd_rows=int(invalid_lhd),
        total_heat_demand_kwh_a=float(total_heat),
        median_lhd_kwh_m_a=float(median_lhd),
        typed_building_count=int(typed_building_count),
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ags", action="append", default=[], help="Municipality AGS to validate (repeatable)")
    parser.add_argument("--dsn", default=os.environ.get("INFDB_WEEKEND_DSN", ""), help="PostgreSQL DSN")
    parser.add_argument("--parse-phases", default=None, help="Parse/validate comma-separated phases and print them")
    parser.add_argument("--report-json", default=None, help="Optional file path to write JSON metrics summary")
    args = parser.parse_args(argv)

    if args.parse_phases is not None:
        try:
            phases = parse_phases(args.parse_phases)
        except ValueError as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 2
        print(" ".join(str(p) for p in phases))
        return 0

    ags_list = [item.strip() for item in args.ags if item.strip()]
    if not ags_list:
        print("ERROR: At least one --ags argument is required", file=sys.stderr)
        return 2
    if not args.dsn:
        print("ERROR: Set --dsn or INFDB_WEEKEND_DSN", file=sys.stderr)
        return 2

    all_metrics: list[dict[str, Any]] = []
    all_errors: list[str] = []
    fatal_error: str | None = None
    try:
        import psycopg2

        with contextlib.closing(psycopg2.connect(args.dsn)) as conn:
            for ags in ags_list:
                metrics = query_ags_metrics(conn, ags)
                errors = evaluate_ags_metrics(metrics)
                all_metrics.append(dataclasses.asdict(metrics))
                all_errors.extend(errors)
                status = "PASS" if not errors else "FAIL"
                print(
                    f"  [{status}] AGS {metrics.ags}: buildings={metrics.building_count}, "
                    f"typed_buildings={metrics.typed_building_count}, "
                    f"demand_rows={metrics.demand_row_count}, "
                    f"median_spec_heat={metrics.median_specific_heat_kwh_m2_a:.1f} kWh/(m2*a), "
                    f"lhd_segments={metrics.lhd_segment_count}, "
                    f"median_lhd={metrics.median_lhd_kwh_m_a:.1f} kWh/(m*a), "
                    f"total_heat={metrics.total_heat_demand_kwh_a:.1f} kWh/a"
                )
    except Exception as exc:
        fatal_error = f"{type(exc).__name__}: {exc}"
        all_errors.append(f"Database query error: {fatal_error}")
    finally:
        if args.report_json:
            with open(args.report_json, "w", encoding="utf-8") as handle:
                json.dump(
                    {"metrics": all_metrics, "errors": all_errors, "fatal_error": fatal_error},
                    handle,
                    indent=2,
                )

    if all_errors:
        for err in all_errors:
            print(f"PLAUSIBILITY FAIL: {err}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
