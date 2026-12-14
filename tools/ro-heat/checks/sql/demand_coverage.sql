-- name: demand_coverage
-- tool: ro-heat
-- severity: error
-- description: Heating demand is calculated for at least 90 % of the buildings with a building type (ro-heat skips the others).
-- threshold: 0
-- owner: simon
WITH buildings AS (
    SELECT count(*) AS n
    FROM {input_schema}.buildings
    WHERE gemeindeschluessel = '{ags}'
      AND building_type IS NOT NULL
),
demand AS (
    SELECT count(*) AS n
    FROM {output_schema}.annual_heating_demand d
    JOIN {output_schema}.buildings_refurbished_status s
      ON s.building_objectid = d.building_objectid
    JOIN {input_schema}.buildings b
      ON b.objectid = s.building_objectid
    WHERE b.gemeindeschluessel = '{ags}'
)
SELECT demand.n AS demand_rows, buildings.n AS building_rows
FROM demand, buildings
WHERE demand.n = 0
   OR demand.n < 0.9 * buildings.n;
