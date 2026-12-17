-- name: segment_values_valid
-- tool: linear-heat-density
-- severity: error
-- description: No segment has a missing, negative or not finite heat demand or density, or a length that is not positive.
-- threshold: 0
-- owner: simon
SELECT
    street_id,
    gemeindeschluessel,
    total_heat_demand,
    street_length,
    linear_heat_density_residential
FROM {output_schema}.{output_table}
WHERE gemeindeschluessel = '{ags}'
  AND (total_heat_demand IS NULL
       OR total_heat_demand < 0
       OR total_heat_demand = 'NaN'::numeric
       OR total_heat_demand = 'Infinity'::numeric
       OR street_length IS NULL
       OR street_length <= 0
       OR street_length = 'NaN'::numeric
       OR street_length = 'Infinity'::numeric
       OR linear_heat_density_residential IS NULL
       OR linear_heat_density_residential < 0
       OR linear_heat_density_residential = 'NaN'::numeric
       OR linear_heat_density_residential = 'Infinity'::numeric);
