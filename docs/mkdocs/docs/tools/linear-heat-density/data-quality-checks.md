# Data Quality Checks

This page lists the data-quality checks for the `linear-heat-density` tool. Each check is a read-only, AGS-scoped SQL statement that runs after the tool's pipeline has finished and returns the rows that violate an expectation. `Threshold` is the share of violations still accepted, in percent: with 0 % any returned row fails the check.

The checks run only when the environment variable `SILENT_CHECKS` is `on` (default `off`); the weekly CI pipeline sets it. A check with severity `warn` is only logged. If a check with severity `error` is not passed, or a check cannot be executed, the tool run fails. In a CI job such a run also writes a JUnit XML report, which GitLab shows in the pipeline's test results.

This page is generated from the check files under `checks/sql`; do not edit it by hand. Regenerate it with `uv run python -m pyinfdb.checks.docs linear-heat-density`.

## Overview

| Check | Severity | Threshold | Owner | Description |
|-------|----------|-----------|-------|-------------|
| `median_linear_heat_density_range` | error | 0 % | simon | The median linear heat density of the municipality is between 1 and 100000 kWh/(m*a). |
| `segment_count` | error | 0 % | simon | The municipality has at least one street segment with a linear heat density. |
| `segment_values_valid` | error | 0 % | simon | No segment has a missing, negative or not finite heat demand or density, or a length that is not positive. |
| `total_heat_demand_positive` | error | 0 % | simon | The total heat demand of all segments is positive and finite. |

## `median_linear_heat_density_range`

- **Tool:** `linear-heat-density`
- **Severity:** error
- **Threshold:** 0 %
- **Owner:** simon
- **Source:** `checks/sql/median_linear_heat_density_range.sql`

The median linear heat density of the municipality is between 1 and 100000 kWh/(m*a).

```sql
-- name: median_linear_heat_density_range
-- tool: linear-heat-density
-- severity: error
-- description: The median linear heat density of the municipality is between 1 and 100000 kWh/(m*a).
-- threshold: 0
-- owner: simon
WITH density AS (
    SELECT
        COALESCE(
            percentile_cont(0.5) WITHIN GROUP (ORDER BY linear_heat_density_residential)
            FILTER (WHERE linear_heat_density_residential > 0),
            0.0
        )::double precision AS median_kwh_m_a
    FROM {output_schema}.{output_table}
    WHERE gemeindeschluessel = '{ags}'
)
SELECT median_kwh_m_a
FROM density
WHERE NOT (median_kwh_m_a BETWEEN 1 AND 100000);
```

## `segment_count`

- **Tool:** `linear-heat-density`
- **Severity:** error
- **Threshold:** 0 %
- **Owner:** simon
- **Source:** `checks/sql/segment_count.sql`

The municipality has at least one street segment with a linear heat density.

```sql
-- name: segment_count
-- tool: linear-heat-density
-- severity: error
-- description: The municipality has at least one street segment with a linear heat density.
-- threshold: 0
-- owner: simon
SELECT '{ags}' AS gemeindeschluessel, 'no_segments' AS problem
WHERE NOT EXISTS (
    SELECT 1
    FROM {output_schema}.{output_table}
    WHERE gemeindeschluessel = '{ags}'
);
```

## `segment_values_valid`

- **Tool:** `linear-heat-density`
- **Severity:** error
- **Threshold:** 0 %
- **Owner:** simon
- **Source:** `checks/sql/segment_values_valid.sql`

No segment has a missing, negative or not finite heat demand or density, or a length that is not positive.

```sql
-- name: segment_values_valid
-- tool: linear-heat-density
-- severity: error
-- description: No segment has a missing, negative or not finite heat demand or density, or a length that is not positive.
-- threshold: 0
-- owner: simon
SELECT *
FROM {output_schema}.{output_table}
WHERE gemeindeschluessel = '{ags}'
  AND (total_heat_demand IS NULL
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
       OR linear_heat_density_residential = 'Infinity'::numeric);
```

## `total_heat_demand_positive`

- **Tool:** `linear-heat-density`
- **Severity:** error
- **Threshold:** 0 %
- **Owner:** simon
- **Source:** `checks/sql/total_heat_demand_positive.sql`

The total heat demand of all segments is positive and finite.

```sql
-- name: total_heat_demand_positive
-- tool: linear-heat-density
-- severity: error
-- description: The total heat demand of all segments is positive and finite.
-- threshold: 0
-- owner: simon
WITH total AS (
    SELECT COALESCE(sum(total_heat_demand), 0)::double precision AS total_kwh_a
    FROM {output_schema}.{output_table}
    WHERE gemeindeschluessel = '{ags}'
)
SELECT total_kwh_a
FROM total
WHERE NOT (total_kwh_a > 0 AND total_kwh_a < 'Infinity'::double precision);
```
