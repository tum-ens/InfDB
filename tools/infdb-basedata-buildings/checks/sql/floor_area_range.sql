-- name: floor_area_range
-- tool: infdb-basedata-buildings
-- severity: warn
-- description: Building footprint area must be physically plausible (0 < area <= 100000 m²).
-- threshold: 0
-- owner: kadir
SELECT
    b.id,
    b.gemeindeschluessel,
    b.floor_area
FROM {output_schema}.buildings b
WHERE b.gemeindeschluessel = '{ags}'
  AND (b.floor_area IS NULL OR b.floor_area <= 0 OR b.floor_area > 100000);
