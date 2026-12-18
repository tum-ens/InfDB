-- name: demand_coverage
-- tool: ro-heat
-- severity: error
-- description: Heating demand is calculated for the buildings with a building type (ro-heat skips the others). One row per such building without a demand.
-- threshold: 10
-- owner: simon
SELECT s.building_objectid, s.total
FROM (
    SELECT
        b.objectid AS building_objectid,
        count(*) OVER () AS total,
        EXISTS (
            SELECT 1
            FROM {output_schema}.annual_heating_demand d
            JOIN {output_schema}.buildings_refurbished_status r
              ON r.building_objectid = d.building_objectid
            WHERE d.building_objectid = b.objectid
        ) AS has_demand
    FROM {input_schema}.buildings b
    WHERE b.gemeindeschluessel = '{ags}'
      AND b.building_type IS NOT NULL
) s
WHERE NOT s.has_demand;
