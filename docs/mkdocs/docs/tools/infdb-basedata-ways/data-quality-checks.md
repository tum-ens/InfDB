# Data Quality Checks

This page lists the data-quality checks for the `infdb-basedata-ways` tool. Each check is a read-only, AGS-scoped SQL statement that runs after the tool's pipeline has finished and returns the rows that violate an expectation. `Threshold` is the share of violations still accepted, in percent: with 0 % any returned row fails the check.

The checks run only when the environment variable `SILENT_CHECKS` is `on` (default `off`); the weekly CI pipeline sets it. A check with severity `warn` is only logged. If a check with severity `error` is not passed, or a check cannot be executed, the tool run fails. In a CI job such a run also writes a JUnit XML report, which GitLab shows in the pipeline's test results.

This page is generated from the check files under `checks/sql`; do not edit it by hand. Regenerate it with `uv run python -m pyinfdb.checks.docs infdb-basedata-ways`.

## Overview

| Check | Severity | Threshold | Owner | Description |
|-------|----------|-----------|-------|-------------|
| `buildings_without_connection_line` | warn | 0 % | kadir | Every building should have a connection line to its assigned way. A line belongs to a building when it starts at the building centroid. |
| `duplicate_connection_lines` | warn | 0 % | kadir | Every building should have exactly one connection line. A line belongs to a building when it starts at the building centroid. |
| `isolated_ways_remaining` | warn | 0 % | kadir | When apply_isolated_filter is enabled, every way must have another way within 10 m of one of its end points (the snap tolerance of the filter). The check is skipped when the filter is disabled. |
| `loops_remaining` | warn | 0 % | kadir | When apply_loop_filter is enabled, no way whose start point equals its end point may remain in the output. The check is skipped when the filter is disabled. |
| `nodes_way_ids_consistency` | warn | 0 % | kadir | Every way id referenced by a node must exist in the matching ways table, every way must be referenced by at least one node, and no node may have an empty way_ids list. |
| `unsplit_intersections` | warn | 0 % | kadir | After segmentation no two ways should cross each other without being split at the crossing. Legitimate bridges and underpasses also appear here because the way data carries no level information. |
| `way_geometry_integrity` | warn | 0 % | kadir | Ways must have a valid, non-empty geometry and no two ways may share the same geometry. |
| `ways_below_min_length` | warn | 0 % | kadir | When apply_length_filter is enabled, no way shorter than min_length_meter may remain, except loops and short bridges whose two end points both lie on other ways (the same exemptions as the filter). The check is skipped when the filter is disabled. |

## `buildings_without_connection_line`

- **Tool:** `infdb-basedata-ways`
- **Severity:** warn
- **Threshold:** 0 %
- **Owner:** kadir
- **Source:** `checks/sql/buildings_without_connection_line.sql`

Every building should have a connection line to its assigned way. A line belongs to a building when it starts at the building centroid.

```sql
-- name: buildings_without_connection_line
-- tool: infdb-basedata-ways
-- severity: warn
-- description: Every building should have a connection line to its assigned way. A line belongs to a building when it starts at the building centroid.
-- threshold: 0
-- owner: kadir
SELECT
    b.id,
    b.gemeindeschluessel,
    b.assigned_way_id
FROM {output_schema}.buildings b
WHERE b.gemeindeschluessel = '{ags}'
  AND (
      b.assigned_way_id IS NULL
      OR b.centroid IS NULL
      OR NOT EXISTS (
          SELECT 1
          FROM {output_schema}.connection_lines cl
          WHERE cl.ags = b.gemeindeschluessel
            AND cl.geom && ST_Expand(b.centroid, 0.01)
            AND ST_DWithin(b.centroid, ST_StartPoint(cl.geom), 0.01)
      )
  );
```

## `duplicate_connection_lines`

- **Tool:** `infdb-basedata-ways`
- **Severity:** warn
- **Threshold:** 0 %
- **Owner:** kadir
- **Source:** `checks/sql/duplicate_connection_lines.sql`

Every building should have exactly one connection line. A line belongs to a building when it starts at the building centroid.

```sql
-- name: duplicate_connection_lines
-- tool: infdb-basedata-ways
-- severity: warn
-- description: Every building should have exactly one connection line. A line belongs to a building when it starts at the building centroid.
-- threshold: 0
-- owner: kadir
SELECT
    b.id,
    b.gemeindeschluessel,
    COUNT(*) AS connection_line_count
FROM {output_schema}.buildings b
JOIN {output_schema}.connection_lines cl
  ON cl.ags = b.gemeindeschluessel
 AND cl.geom && ST_Expand(b.centroid, 0.01)
 AND ST_DWithin(b.centroid, ST_StartPoint(cl.geom), 0.01)
WHERE b.gemeindeschluessel = '{ags}'
GROUP BY b.id, b.gemeindeschluessel
HAVING COUNT(*) > 1;
```

## `isolated_ways_remaining`

- **Tool:** `infdb-basedata-ways`
- **Severity:** warn
- **Threshold:** 0 %
- **Owner:** kadir
- **Source:** `checks/sql/isolated_ways_remaining.sql`

When apply_isolated_filter is enabled, every way must have another way within 10 m of one of its end points (the snap tolerance of the filter). The check is skipped when the filter is disabled.

```sql
-- name: isolated_ways_remaining
-- tool: infdb-basedata-ways
-- severity: warn
-- description: When apply_isolated_filter is enabled, every way must have another way within 10 m of one of its end points (the snap tolerance of the filter). The check is skipped when the filter is disabled.
-- threshold: 0
-- owner: kadir
SELECT
    w.id,
    w.ags,
    w.klasse,
    w.length_geo
FROM {output_schema}.ways_per_junction w
WHERE w.ags = '{ags}'
  AND {apply_isolated_filter}::boolean
  AND NOT EXISTS (
      SELECT 1
      FROM {output_schema}.ways_per_junction w2
      WHERE w2.ags = w.ags
        AND w2.id <> w.id
        AND (ST_DWithin(w2.geom, ST_StartPoint(w.geom), 10.0)
             OR ST_DWithin(w2.geom, ST_EndPoint(w.geom), 10.0))
  );
```

## `loops_remaining`

- **Tool:** `infdb-basedata-ways`
- **Severity:** warn
- **Threshold:** 0 %
- **Owner:** kadir
- **Source:** `checks/sql/loops_remaining.sql`

When apply_loop_filter is enabled, no way whose start point equals its end point may remain in the output. The check is skipped when the filter is disabled.

```sql
-- name: loops_remaining
-- tool: infdb-basedata-ways
-- severity: warn
-- description: When apply_loop_filter is enabled, no way whose start point equals its end point may remain in the output. The check is skipped when the filter is disabled.
-- threshold: 0
-- owner: kadir
SELECT
    w.id,
    w.ags,
    w.klasse,
    w.length_geo
FROM {output_schema}.ways_per_junction w
WHERE w.ags = '{ags}'
  AND {apply_loop_filter}::boolean
  AND ST_Equals(ST_StartPoint(w.geom), ST_EndPoint(w.geom));
```

## `nodes_way_ids_consistency`

- **Tool:** `infdb-basedata-ways`
- **Severity:** warn
- **Threshold:** 0 %
- **Owner:** kadir
- **Source:** `checks/sql/nodes_way_ids_consistency.sql`

Every way id referenced by a node must exist in the matching ways table, every way must be referenced by at least one node, and no node may have an empty way_ids list.

```sql
-- name: nodes_way_ids_consistency
-- tool: infdb-basedata-ways
-- severity: warn
-- description: Every way id referenced by a node must exist in the matching ways table, every way must be referenced by at least one node, and no node may have an empty way_ids list.
-- threshold: 0
-- owner: kadir
SELECT
    n.id AS node_id,
    w.way_id,
    'nodes_per_junction: unknown way' AS issue
FROM {output_schema}.nodes_per_junction n
CROSS JOIN LATERAL unnest(n.way_ids) AS w(way_id)
WHERE n.ags = '{ags}'
  AND NOT EXISTS (
      SELECT 1
      FROM {output_schema}.ways_per_junction j
      WHERE j.ags = n.ags AND j.id = w.way_id
  )

UNION ALL

SELECT
    n.id AS node_id,
    w.way_id,
    'nodes_per_connection: unknown way' AS issue
FROM {output_schema}.nodes_per_connection n
CROSS JOIN LATERAL unnest(n.way_ids) AS w(way_id)
WHERE n.ags = '{ags}'
  AND NOT EXISTS (
      SELECT 1
      FROM {output_schema}.ways_per_connection c
      WHERE c.ags = n.ags AND c.id = w.way_id
  )

UNION ALL

SELECT
    NULL AS node_id,
    j.id AS way_id,
    'ways_per_junction: way without node' AS issue
FROM {output_schema}.ways_per_junction j
LEFT JOIN (
    SELECT DISTINCT n.ags, w.way_id
    FROM {output_schema}.nodes_per_junction n
    CROSS JOIN LATERAL unnest(n.way_ids) AS w(way_id)
    WHERE n.ags = '{ags}'
) ref ON ref.ags = j.ags AND ref.way_id = j.id
WHERE j.ags = '{ags}'
  AND ref.way_id IS NULL

UNION ALL

SELECT
    NULL AS node_id,
    c.id AS way_id,
    'ways_per_connection: way without node' AS issue
FROM {output_schema}.ways_per_connection c
LEFT JOIN (
    SELECT DISTINCT n.ags, w.way_id
    FROM {output_schema}.nodes_per_connection n
    CROSS JOIN LATERAL unnest(n.way_ids) AS w(way_id)
    WHERE n.ags = '{ags}'
) ref ON ref.ags = c.ags AND ref.way_id = c.id
WHERE c.ags = '{ags}'
  AND ref.way_id IS NULL

UNION ALL

SELECT
    n.id AS node_id,
    NULL AS way_id,
    'node with empty way_ids' AS issue
FROM (
    SELECT ags, id, way_ids FROM {output_schema}.nodes_per_junction
    UNION ALL
    SELECT ags, id, way_ids FROM {output_schema}.nodes_per_connection
) n
WHERE n.ags = '{ags}'
  AND cardinality(n.way_ids) = 0;
```

## `unsplit_intersections`

- **Tool:** `infdb-basedata-ways`
- **Severity:** warn
- **Threshold:** 0 %
- **Owner:** kadir
- **Source:** `checks/sql/unsplit_intersections.sql`

After segmentation no two ways should cross each other without being split at the crossing. Legitimate bridges and underpasses also appear here because the way data carries no level information.

```sql
-- name: unsplit_intersections
-- tool: infdb-basedata-ways
-- severity: warn
-- description: After segmentation no two ways should cross each other without being split at the crossing. Legitimate bridges and underpasses also appear here because the way data carries no level information.
-- threshold: 0
-- owner: kadir
SELECT
    a.id AS way_id_a,
    b.id AS way_id_b,
    a.klasse AS klasse_a,
    b.klasse AS klasse_b
FROM {output_schema}.ways_per_junction a
JOIN {output_schema}.ways_per_junction b
  ON a.ags = b.ags
 AND a.id < b.id
 AND a.geom && b.geom
WHERE a.ags = '{ags}'
  AND ST_Crosses(a.geom, b.geom);
```

## `way_geometry_integrity`

- **Tool:** `infdb-basedata-ways`
- **Severity:** warn
- **Threshold:** 0 %
- **Owner:** kadir
- **Source:** `checks/sql/way_geometry_integrity.sql`

Ways must have a valid, non-empty geometry and no two ways may share the same geometry.

```sql
-- name: way_geometry_integrity
-- tool: infdb-basedata-ways
-- severity: warn
-- description: Ways must have a valid, non-empty geometry and no two ways may share the same geometry.
-- threshold: 0
-- owner: kadir
SELECT
    w.id,
    w.ags,
    'invalid_or_empty_geometry' AS issue
FROM {output_schema}.ways_per_junction w
WHERE w.ags = '{ags}'
  AND (w.geom IS NULL OR ST_IsEmpty(w.geom) OR NOT ST_IsValid(w.geom))

UNION ALL

SELECT
    w.id,
    w.ags,
    'invalid_or_empty_geometry_connection' AS issue
FROM {output_schema}.ways_per_connection w
WHERE w.ags = '{ags}'
  AND (w.geom IS NULL OR ST_IsEmpty(w.geom) OR NOT ST_IsValid(w.geom))

UNION ALL

SELECT
    a.id,
    a.ags,
    'duplicate_geometry' AS issue
FROM {output_schema}.ways_per_junction a
JOIN {output_schema}.ways_per_junction b
  ON a.ags = b.ags
 AND a.id < b.id
 AND a.geom && b.geom
WHERE a.ags = '{ags}'
  AND ST_Equals(a.geom, b.geom);
```

## `ways_below_min_length`

- **Tool:** `infdb-basedata-ways`
- **Severity:** warn
- **Threshold:** 0 %
- **Owner:** kadir
- **Source:** `checks/sql/ways_below_min_length.sql`

When apply_length_filter is enabled, no way shorter than min_length_meter may remain, except loops and short bridges whose two end points both lie on other ways (the same exemptions as the filter). The check is skipped when the filter is disabled.

```sql
-- name: ways_below_min_length
-- tool: infdb-basedata-ways
-- severity: warn
-- description: When apply_length_filter is enabled, no way shorter than min_length_meter may remain, except loops and short bridges whose two end points both lie on other ways (the same exemptions as the filter). The check is skipped when the filter is disabled.
-- threshold: 0
-- owner: kadir
SELECT
    w.id,
    w.ags,
    w.klasse,
    ST_Length(w.geom) AS length_m
FROM {output_schema}.ways_per_junction w
WHERE w.ags = '{ags}'
  AND {apply_length_filter}::boolean
  AND ST_Length(w.geom) < {min_length_meter}
  AND NOT ST_Equals(ST_StartPoint(w.geom), ST_EndPoint(w.geom))
  AND NOT (
      EXISTS (SELECT 1 FROM {output_schema}.ways_per_junction w2
              WHERE w2.ags = w.ags AND w2.id <> w.id
                AND ST_DWithin(w2.geom, ST_StartPoint(w.geom), 0.5))
      AND EXISTS (SELECT 1 FROM {output_schema}.ways_per_junction w2
                  WHERE w2.ags = w.ags AND w2.id <> w.id
                    AND ST_DWithin(w2.geom, ST_EndPoint(w.geom), 0.5))
  );
```
