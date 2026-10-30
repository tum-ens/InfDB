-- name: buildings_without_connection_line
-- tool: infdb-basedata-ways
-- severity: warn
-- description: Every building should have a connection line to its assigned way.
-- threshold: 0
-- owner: kadir
SELECT
    b.id,
    b.gemeindeschluessel,
    b.assigned_way_id
FROM {output_schema}.buildings b
WHERE b.gemeindeschluessel = '{ags}'
  AND NOT EXISTS (
      SELECT 1
      FROM {output_schema}.connection_lines cl
      WHERE cl.ags = b.gemeindeschluessel
        AND cl.connected_way_id = b.assigned_way_id
  );
