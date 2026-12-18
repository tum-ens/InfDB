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
