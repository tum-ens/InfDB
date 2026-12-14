-- name: total_heat_demand_positive
-- tool: linear-heat-density
-- severity: error
-- description: The total heat demand of all segments is positive and finite.
-- threshold: 0
-- owner: simon
WITH total AS (
    SELECT COALESCE(sum(total_heat_demand), 0)::double precision AS total_kwh_a
    FROM {output_schema}.{output_table}
    WHERE gemeindeschluessel = '{ags}'
)
SELECT total_kwh_a
FROM total
WHERE NOT (total_kwh_a > 0 AND total_kwh_a < 'Infinity'::double precision);
