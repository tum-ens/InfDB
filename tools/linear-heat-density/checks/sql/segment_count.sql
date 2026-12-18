-- name: segment_count
-- tool: linear-heat-density
-- severity: error
-- description: The municipality has at least one street segment with a linear heat density.
-- threshold: 0
-- owner: simon
SELECT '{ags}' AS gemeindeschluessel, 'no_segments' AS problem
WHERE NOT EXISTS (
    SELECT 1
    FROM {output_schema}.{output_table}
    WHERE gemeindeschluessel = '{ags}'
);
