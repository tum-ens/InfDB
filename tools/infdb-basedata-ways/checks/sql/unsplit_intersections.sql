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
