-- name: area_plausibility
-- tool: infdb-basedata-buildings
-- severity: error
-- description: Building footprint area must be physically plausible (0 < area <= 100000 m²), and every building must have a surface record with a positive area.
-- threshold: 0
-- owner: kadir
SELECT
    b.id,
    b.gemeindeschluessel,
    'floor_area' AS issue,
    b.floor_area AS value
FROM {output_schema}.buildings b
WHERE b.gemeindeschluessel = '{ags}'
  AND (b.floor_area IS NULL OR b.floor_area <= 0 OR b.floor_area > 100000)

UNION ALL

SELECT
    b.id,
    b.gemeindeschluessel,
    'no_surface_record' AS issue,
    NULL AS value
FROM {output_schema}.buildings b
WHERE b.gemeindeschluessel = '{ags}'
  AND NOT EXISTS (
      SELECT 1
      FROM {output_schema}.building_surface_area s
      WHERE s.building_objectid = b.objectid
  )

UNION ALL

SELECT
    b.id,
    b.gemeindeschluessel,
    'surface_area_not_positive' AS issue,
    s.area AS value
FROM {output_schema}.buildings b
JOIN {output_schema}.building_surface_area s
  ON s.building_objectid = b.objectid
WHERE b.gemeindeschluessel = '{ags}'
  AND (s.area IS NULL OR s.area <= 0);
