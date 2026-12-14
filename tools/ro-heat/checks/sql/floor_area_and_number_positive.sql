-- name: floor_area_and_number_positive
-- tool: ro-heat
-- severity: error
-- description: Every building with a refurbishment status has a positive, finite floor area and a positive floor number.
-- threshold: 0
-- owner: simon
SELECT s.building_objectid, s.floor_area, s.floor_number
FROM {output_schema}.buildings_refurbished_status s
JOIN {input_schema}.buildings b
  ON b.objectid = s.building_objectid
WHERE b.gemeindeschluessel = '{ags}'
  AND (s.floor_area IS NULL
       OR s.floor_area <= 0
       OR s.floor_area = 'NaN'::double precision
       OR s.floor_area = 'Infinity'::double precision
       OR s.floor_number IS NULL
       OR s.floor_number <= 0);
