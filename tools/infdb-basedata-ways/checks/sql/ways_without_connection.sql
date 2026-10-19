-- name: ways_without_connection
-- tool: infdb-basedata-ways
-- severity: warn
-- description: Every way should be connected to at least one building through a connection line.
-- threshold: 0
-- owner: kadir
SELECT
    w.id,
    w.ags,
    w.klasse,
    w.objektart,
    w.length_geo
FROM {output_schema}.ways_per_junction w
WHERE w.ags = '{ags}'
  AND NOT EXISTS (
      SELECT 1
      FROM {output_schema}.connection_lines cl
      WHERE cl.ags = w.ags
        AND cl.connected_way_id = w.id
  );
