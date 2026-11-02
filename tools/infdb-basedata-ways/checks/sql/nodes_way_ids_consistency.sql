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
