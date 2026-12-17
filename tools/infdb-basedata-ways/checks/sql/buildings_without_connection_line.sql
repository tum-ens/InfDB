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
