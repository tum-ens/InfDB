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
