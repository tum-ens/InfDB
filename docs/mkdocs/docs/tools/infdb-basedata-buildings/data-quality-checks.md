# Data Quality Checks

This page lists the data-quality checks for the `infdb-basedata-buildings` tool. Each check is a read-only, AGS-scoped SQL statement that runs after the tool's pipeline has finished and returns the rows that violate an expectation. A check passes when the number of returned rows is at most its `threshold`.

This page is generated from the check files under `checks/sql`; do not edit it by hand. Regenerate it with `uv run python3 tools/infdb-basedata-buildings/checks/gen_check_docs.py`.

## Overview

| Check | Severity | Threshold | Owner | Description |
|-------|----------|-----------|-------|-------------|
| `area_plausibility` | warn | 0 | kadir | Building footprint area must be physically plausible (0 < area <= 100000 m²), and every building must have a surface record with a positive area. |
| `building_use_vs_floor_area` | warn | 0 | kadir | The residential and non-residential floor area of a building must match its building_use. Mixed buildings have both components and a mix_rule, Residential buildings have no non-residential area, and every other use has no residential area. |
| `mixed_residential_share_range` | warn | 0 | kadir | The residential share of a Mixed building's floor area must lie within the configured band (min_residential_share to max_residential_share). |

## `area_plausibility`

- **Tool:** `infdb-basedata-buildings`
- **Severity:** warn
- **Threshold:** 0
- **Owner:** kadir
- **Source:** `checks/sql/area_plausibility.sql`

Building footprint area must be physically plausible (0 < area <= 100000 m²), and every building must have a surface record with a positive area.

```sql
-- name: area_plausibility
-- tool: infdb-basedata-buildings
-- severity: warn
-- description: Building footprint area must be physically plausible (0 < area <= 100000 m²), and every building must have a surface record with a positive area.
-- threshold: 0
-- owner: kadir
SELECT
    b.id,
    b.gemeindeschluessel,
    'floor_area' AS issue,
    b.floor_area AS value
FROM {output_schema}.buildings b
WHERE b.gemeindeschluessel = '{ags}'
  AND (b.floor_area IS NULL OR b.floor_area <= 0 OR b.floor_area > 100000)

UNION ALL

SELECT
    b.id,
    b.gemeindeschluessel,
    'no_surface_record' AS issue,
    NULL AS value
FROM {output_schema}.buildings b
WHERE b.gemeindeschluessel = '{ags}'
  AND NOT EXISTS (
      SELECT 1
      FROM {output_schema}.building_surface_area s
      WHERE s.building_objectid = b.objectid
  )

UNION ALL

SELECT
    b.id,
    b.gemeindeschluessel,
    'surface_area_not_positive' AS issue,
    s.area AS value
FROM {output_schema}.buildings b
JOIN {output_schema}.building_surface_area s
  ON s.building_objectid = b.objectid
WHERE b.gemeindeschluessel = '{ags}'
  AND (s.area IS NULL OR s.area <= 0);
```

## `building_use_vs_floor_area`

- **Tool:** `infdb-basedata-buildings`
- **Severity:** warn
- **Threshold:** 0
- **Owner:** kadir
- **Source:** `checks/sql/building_use_vs_floor_area.sql`

The residential and non-residential floor area of a building must match its building_use. Mixed buildings have both components and a mix_rule, Residential buildings have no non-residential area, and every other use has no residential area.

```sql
-- name: building_use_vs_floor_area
-- tool: infdb-basedata-buildings
-- severity: warn
-- description: The residential and non-residential floor area of a building must match its building_use. Mixed buildings have both components and a mix_rule, Residential buildings have no non-residential area, and every other use has no residential area.
-- threshold: 0
-- owner: kadir
SELECT
    b.id,
    b.gemeindeschluessel,
    b.building_use,
    b.residential_floor_area,
    b.nonresidential_floor_area,
    b.mix_rule
FROM {output_schema}.buildings b
WHERE b.gemeindeschluessel = '{ags}'
  AND (
      (b.building_use = 'Mixed'
          AND (COALESCE(b.residential_floor_area, 0) <= 0
               OR COALESCE(b.nonresidential_floor_area, 0) <= 0
               OR b.mix_rule IS NULL))
      OR (b.building_use = 'Residential'
          AND COALESCE(b.nonresidential_floor_area, 0) > 0)
      OR (b.building_use NOT IN ('Residential', 'Mixed')
          AND COALESCE(b.residential_floor_area, 0) > 0)
  );
```

## `mixed_residential_share_range`

- **Tool:** `infdb-basedata-buildings`
- **Severity:** warn
- **Threshold:** 0
- **Owner:** kadir
- **Source:** `checks/sql/mixed_residential_share_range.sql`

The residential share of a Mixed building's floor area must lie within the configured band (min_residential_share to max_residential_share).

```sql
-- name: mixed_residential_share_range
-- tool: infdb-basedata-buildings
-- severity: warn
-- description: The residential share of a Mixed building's floor area must lie within the configured band (min_residential_share to max_residential_share).
-- threshold: 0
-- owner: kadir
SELECT
    b.id,
    b.gemeindeschluessel,
    b.residential_floor_area,
    b.nonresidential_floor_area,
    b.residential_floor_area
        / NULLIF(b.residential_floor_area + b.nonresidential_floor_area, 0) AS residential_share
FROM {output_schema}.buildings b
WHERE b.gemeindeschluessel = '{ags}'
  AND b.building_use = 'Mixed'
  AND (
      b.residential_floor_area
          / NULLIF(b.residential_floor_area + b.nonresidential_floor_area, 0)
          NOT BETWEEN {mu_min_residential_share} - 0.000001 AND {mu_max_residential_share} + 0.000001
  );
```
