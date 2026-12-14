-- name: median_specific_heat_range
-- tool: ro-heat
-- severity: error
-- description: The median specific heating demand of the municipality is between 20 and 500 kWh/(m2*a).
-- threshold: 0
-- owner: simon
WITH specific AS (
    SELECT
        COALESCE(
            percentile_cont(0.5) WITHIN GROUP (
                ORDER BY d."heating:demand[kWh]" / NULLIF(s.floor_area * s.floor_number, 0)
            ) FILTER (
                WHERE d."heating:demand[kWh]" > 0
                  AND d."heating:demand[kWh]" <> 'NaN'::double precision
                  AND d."heating:demand[kWh]" <> 'Infinity'::double precision
                  AND s.floor_area > 0
                  AND s.floor_area <> 'NaN'::double precision
                  AND s.floor_area <> 'Infinity'::double precision
                  AND s.floor_number > 0
            ),
            0.0
        ) AS median_kwh_m2_a
    FROM {output_schema}.annual_heating_demand d
    JOIN {output_schema}.buildings_refurbished_status s
      ON s.building_objectid = d.building_objectid
    JOIN {input_schema}.buildings b
      ON b.objectid = s.building_objectid
    WHERE b.gemeindeschluessel = '{ags}'
)
SELECT median_kwh_m2_a
FROM specific
WHERE NOT (median_kwh_m2_a BETWEEN 20 AND 500);
