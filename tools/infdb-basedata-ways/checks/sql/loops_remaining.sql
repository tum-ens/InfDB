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
