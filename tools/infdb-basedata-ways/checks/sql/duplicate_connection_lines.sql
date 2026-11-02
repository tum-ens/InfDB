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
