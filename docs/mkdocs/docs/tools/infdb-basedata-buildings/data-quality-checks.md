# Data Quality Checks

This page lists the data-quality checks for the `infdb-basedata-buildings` tool. Each check is a read-only, AGS-scoped SQL statement that runs after the tool's pipeline has finished and returns the rows that violate an expectation. `Threshold` is the share of violations still accepted, in percent: with 0 % any returned row fails the check.

The checks run only when the environment variable `SILENT_CHECKS` is `on` (default `off`); the weekly CI pipeline sets it. A check with severity `warn` is only logged. If a check with severity `error` is not passed, or a check cannot be executed, the tool run fails. In a CI job such a run also writes a JUnit XML report, which GitLab shows in the pipeline's test results.

This page is generated from the check files under `checks/sql`; do not edit it by hand. Regenerate it with `uv run python -m pyinfdb.checks.docs infdb-basedata-buildings`.

## Overview

| Check | Severity | Threshold | Owner | Description |
|-------|----------|-----------|-------|-------------|
| `area_plausibility` | error | 0 % | kadir | Building footprint area must be physically plausible (0 < area <= 100000 m²), and every building must have a surface record with a positive area. |
| `building_count` | error | 0 % | simon | The municipality has at least one building. |
| `building_geometry_implausible_shape` | warn | 0 % | simon | Valid footprints still look like buildings: not a sliver (compactness 4*pi*area/perimeter^2 below 0.05) and not parts scattered far apart (convex hull more than 5 times the area). Heuristic hint for manual review (#136). |
| `building_geometry_invalid` | warn | 0 % | simon | Every building has a non-empty, valid footprint and centroid (#136). |
| `building_geometry_srid` | warn | 0 % | simon | Building footprints and centroids use the configured EPSG; a mismatch (e.g. table created under an older EPSG setting) breaks distances and areas (#136). |
| `building_use_vs_floor_area` | warn | 0 % | kadir | The residential and non-residential floor area of a building must match its building_use. Mixed buildings have both components and a mix_rule, Residential buildings have no non-residential area, and every other use has no residential area. |
| `mixed_residential_share_range` | warn | 0 % | kadir | The residential share of a Mixed building's floor area must lie within the configured band (min_residential_share to max_residential_share). |

## `area_plausibility`

- **Tool:** `infdb-basedata-buildings`
- **Severity:** error
- **Threshold:** 0 %
- **Owner:** kadir
- **Source:** `checks/sql/area_plausibility.sql`

Building footprint area must be physically plausible (0 < area <= 100000 m²), and every building must have a surface record with a positive area.

```sql
-- name: area_plausibility
-- tool: infdb-basedata-buildings
-- severity: error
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

## `building_count`

- **Tool:** `infdb-basedata-buildings`
- **Severity:** error
- **Threshold:** 0 %
- **Owner:** simon
- **Source:** `checks/sql/building_count.sql`

The municipality has at least one building.

```sql
-- name: building_count
-- tool: infdb-basedata-buildings
-- severity: error
-- description: The municipality has at least one building.
-- threshold: 0
-- owner: simon
SELECT '{ags}' AS gemeindeschluessel, 'no_buildings' AS problem
WHERE NOT EXISTS (
    SELECT 1
    FROM {output_schema}.buildings
    WHERE gemeindeschluessel = '{ags}'
);
```

## `building_geometry_implausible_shape`

- **Tool:** `infdb-basedata-buildings`
- **Severity:** warn
- **Threshold:** 0 %
- **Owner:** simon
- **Source:** `checks/sql/building_geometry_implausible_shape.sql`

Valid footprints still look like buildings: not a sliver (compactness 4*pi*area/perimeter^2 below 0.05) and not parts scattered far apart (convex hull more than 5 times the area). Heuristic hint for manual review (#136).

```sql
-- name: building_geometry_implausible_shape
-- tool: infdb-basedata-buildings
-- severity: warn
-- description: Valid footprints still look like buildings: not a sliver (compactness 4*pi*area/perimeter^2 below 0.05) and not parts scattered far apart (convex hull more than 5 times the area). Heuristic hint for manual review (#136).
-- threshold: 0
-- owner: simon
WITH shapes AS (
    SELECT
        b.objectid,
        b.gemeindeschluessel,
        4 * pi() * ST_Area(b.geom) / ST_Perimeter(b.geom) ^ 2 AS compactness,
        ST_Area(ST_ConvexHull(b.geom)) / ST_Area(b.geom) AS hull_ratio,
        ST_NumGeometries(b.geom) AS parts
    FROM {output_schema}.buildings b
    WHERE b.gemeindeschluessel = '{ags}'
      AND b.geom IS NOT NULL
      AND NOT ST_IsEmpty(b.geom)
      AND ST_IsValid(b.geom)
      AND ST_Area(b.geom) > 0
)
SELECT
    objectid,
    gemeindeschluessel,
    round(compactness::numeric, 3) AS compactness,
    round(hull_ratio::numeric, 1) AS hull_ratio,
    parts
FROM shapes
WHERE compactness < 0.05 OR hull_ratio > 5;
```

## `building_geometry_invalid`

- **Tool:** `infdb-basedata-buildings`
- **Severity:** warn
- **Threshold:** 0 %
- **Owner:** simon
- **Source:** `checks/sql/building_geometry_invalid.sql`

Every building has a non-empty, valid footprint and centroid (#136).

```sql
-- name: building_geometry_invalid
-- tool: infdb-basedata-buildings
-- severity: warn
-- description: Every building has a non-empty, valid footprint and centroid (#136).
-- threshold: 0
-- owner: simon
SELECT
    b.objectid,
    b.gemeindeschluessel,
    CASE
        WHEN b.geom IS NULL THEN 'geom missing'
        WHEN ST_IsEmpty(b.geom) THEN 'geom empty'
        WHEN NOT ST_IsValid(b.geom) THEN 'geom invalid: ' || ST_IsValidReason(b.geom)
        WHEN b.centroid IS NULL THEN 'centroid missing'
        WHEN ST_IsEmpty(b.centroid) THEN 'centroid empty'
        ELSE 'centroid invalid: ' || ST_IsValidReason(b.centroid)
    END AS problem
FROM {output_schema}.buildings b
WHERE b.gemeindeschluessel = '{ags}'
  AND (b.geom IS NULL OR ST_IsEmpty(b.geom) OR NOT ST_IsValid(b.geom)
       OR b.centroid IS NULL OR ST_IsEmpty(b.centroid) OR NOT ST_IsValid(b.centroid));
```

## `building_geometry_srid`

- **Tool:** `infdb-basedata-buildings`
- **Severity:** warn
- **Threshold:** 0 %
- **Owner:** simon
- **Source:** `checks/sql/building_geometry_srid.sql`

Building footprints and centroids use the configured EPSG; a mismatch (e.g. table created under an older EPSG setting) breaks distances and areas (#136).

```sql
-- name: building_geometry_srid
-- tool: infdb-basedata-buildings
-- severity: warn
-- description: Building footprints and centroids use the configured EPSG; a mismatch (e.g. table created under an older EPSG setting) breaks distances and areas (#136).
-- threshold: 0
-- owner: simon
SELECT
    b.objectid,
    b.gemeindeschluessel,
    ST_SRID(b.geom) AS geom_srid,
    ST_SRID(b.centroid) AS centroid_srid,
    {EPSG} AS expected_srid
FROM {output_schema}.buildings b
WHERE b.gemeindeschluessel = '{ags}'
  AND (ST_SRID(b.geom) <> {EPSG} OR ST_SRID(b.centroid) <> {EPSG});
```

## `building_use_vs_floor_area`

- **Tool:** `infdb-basedata-buildings`
- **Severity:** warn
- **Threshold:** 0 %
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
- **Threshold:** 0 %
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
