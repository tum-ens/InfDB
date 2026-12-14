-- name: median_linear_heat_density_range
-- tool: linear-heat-density
-- severity: error
-- description: The median linear heat density of the municipality is between 1 and 100000 kWh/(m*a).
-- threshold: 0
-- owner: simon
WITH density AS (
    SELECT
        COALESCE(
            percentile_cont(0.5) WITHIN GROUP (ORDER BY linear_heat_density_residential)
            FILTER (WHERE linear_heat_density_residential > 0),
            0.0
        )::double precision AS median_kwh_m_a
    FROM {output_schema}.{output_table}
    WHERE gemeindeschluessel = '{ags}'
)
SELECT median_kwh_m_a
FROM density
WHERE NOT (median_kwh_m_a BETWEEN 1 AND 100000);
