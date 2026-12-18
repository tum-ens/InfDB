# Data Quality Checks

This page lists the data-quality checks for the `ro-heat` tool. Each check is a read-only, AGS-scoped SQL statement that runs after the tool's pipeline has finished and returns the rows that violate an expectation. `Threshold` is the share of violations still accepted, in percent: with 0 % any returned row fails the check.

The checks run only when the environment variable `SILENT_CHECKS` is `on` (default `off`); the weekly CI pipeline sets it. A check with severity `warn` is only logged. If a check with severity `error` is not passed, or a check cannot be executed, the tool run fails. In a CI job such a run also writes a JUnit XML report, which GitLab shows in the pipeline's test results.

This page is generated from the check files under `checks/sql`; do not edit it by hand. Regenerate it with `uv run python -m pyinfdb.checks.docs ro-heat`.

## Overview

| Check | Severity | Threshold | Owner | Description |
|-------|----------|-----------|-------|-------------|
| `demand_coverage` | error | 10 % | simon | Heating demand is calculated for the buildings with a building type (ro-heat skips the others). One row per such building without a demand. |
| `demand_values_valid` | error | 0 % | simon | No heating demand is missing, negative or not finite. |
| `floor_area_and_number_positive` | error | 0 % | simon | Every building with a refurbishment status has a positive, finite floor area and a positive floor number. |
| `median_specific_heat_range` | error | 0 % | simon | The median specific heating demand of the municipality is between 20 and 500 kWh/(m2*a). |

## `demand_coverage`

- **Tool:** `ro-heat`
- **Severity:** error
- **Threshold:** 10 %
- **Owner:** simon
- **Source:** `checks/sql/demand_coverage.sql`

Heating demand is calculated for the buildings with a building type (ro-heat skips the others). One row per such building without a demand.

```sql
-- name: demand_coverage
-- tool: ro-heat
-- severity: error
-- description: Heating demand is calculated for the buildings with a building type (ro-heat skips the others). One row per such building without a demand.
-- threshold: 10
-- owner: simon
SELECT s.building_objectid, s.total
FROM (
    SELECT
        b.objectid AS building_objectid,
        count(*) OVER () AS total,
        EXISTS (
            SELECT 1
            FROM {output_schema}.annual_heating_demand d
            JOIN {output_schema}.buildings_refurbished_status r
              ON r.building_objectid = d.building_objectid
            WHERE d.building_objectid = b.objectid
        ) AS has_demand
    FROM {input_schema}.buildings b
    WHERE b.gemeindeschluessel = '{ags}'
      AND b.building_type IS NOT NULL
) s
WHERE NOT s.has_demand;
```

## `demand_values_valid`

- **Tool:** `ro-heat`
- **Severity:** error
- **Threshold:** 0 %
- **Owner:** simon
- **Source:** `checks/sql/demand_values_valid.sql`

No heating demand is missing, negative or not finite.

```sql
-- name: demand_values_valid
-- tool: ro-heat
-- severity: error
-- description: No heating demand is missing, negative or not finite.
-- threshold: 0
-- owner: simon
SELECT d.building_objectid, d."heating:demand[kWh]" AS demand_kwh
FROM {output_schema}.annual_heating_demand d
JOIN {output_schema}.buildings_refurbished_status s
  ON s.building_objectid = d.building_objectid
JOIN {input_schema}.buildings b
  ON b.objectid = s.building_objectid
WHERE b.gemeindeschluessel = '{ags}'
  AND (d."heating:demand[kWh]" IS NULL
       OR d."heating:demand[kWh]" = 'NaN'::double precision
       OR NOT (d."heating:demand[kWh]" BETWEEN 0 AND 1e15));
```

## `floor_area_and_number_positive`

- **Tool:** `ro-heat`
- **Severity:** error
- **Threshold:** 0 %
- **Owner:** simon
- **Source:** `checks/sql/floor_area_and_number_positive.sql`

Every building with a refurbishment status has a positive, finite floor area and a positive floor number.

```sql
-- name: floor_area_and_number_positive
-- tool: ro-heat
-- severity: error
-- description: Every building with a refurbishment status has a positive, finite floor area and a positive floor number.
-- threshold: 0
-- owner: simon
SELECT s.building_objectid, s.floor_area, s.floor_number
FROM {output_schema}.buildings_refurbished_status s
JOIN {input_schema}.buildings b
  ON b.objectid = s.building_objectid
WHERE b.gemeindeschluessel = '{ags}'
  AND (s.floor_area IS NULL
       OR s.floor_area <= 0
       OR s.floor_area = 'NaN'::double precision
       OR s.floor_area = 'Infinity'::double precision
       OR s.floor_number IS NULL
       OR s.floor_number <= 0);
```

## `median_specific_heat_range`

- **Tool:** `ro-heat`
- **Severity:** error
- **Threshold:** 0 %
- **Owner:** simon
- **Source:** `checks/sql/median_specific_heat_range.sql`

The median specific heating demand of the municipality is between 20 and 500 kWh/(m2*a).

```sql
-- name: median_specific_heat_range
-- tool: ro-heat
-- severity: error
-- description: The median specific heating demand of the municipality is between 20 and 500 kWh/(m2*a).
-- threshold: 0
-- owner: simon
WITH specific AS (
    SELECT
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
        ) AS median_kwh_m2_a
    FROM {output_schema}.annual_heating_demand d
    JOIN {output_schema}.buildings_refurbished_status s
      ON s.building_objectid = d.building_objectid
    JOIN {input_schema}.buildings b
      ON b.objectid = s.building_objectid
    WHERE b.gemeindeschluessel = '{ags}'
)
SELECT median_kwh_m2_a
FROM specific
WHERE NOT (median_kwh_m2_a BETWEEN 20 AND 500);
```
