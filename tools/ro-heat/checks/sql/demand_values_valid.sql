-- name: demand_values_valid
-- tool: ro-heat
-- severity: error
-- description: No heating demand is missing, negative or not finite.
-- threshold: 0
-- owner: simon
SELECT d.building_objectid, d."heating:demand[kWh]" AS demand_kwh
FROM {output_schema}.annual_heating_demand d
JOIN {output_schema}.buildings_refurbished_status s
  ON s.building_objectid = d.building_objectid
JOIN {input_schema}.buildings b
  ON b.objectid = s.building_objectid
WHERE b.gemeindeschluessel = '{ags}'
  AND (d."heating:demand[kWh]" IS NULL
       OR d."heating:demand[kWh]" = 'NaN'::double precision
       OR NOT (d."heating:demand[kWh]" BETWEEN 0 AND 1e15));
