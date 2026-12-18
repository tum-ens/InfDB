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
