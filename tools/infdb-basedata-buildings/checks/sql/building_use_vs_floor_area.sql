-- name: building_use_vs_floor_area
-- tool: infdb-basedata-buildings
-- severity: warn
-- description: The residential and non-residential floor area of a building must match its building_use. Mixed buildings have both components and a mix_rule, Residential buildings have no non-residential area, and every other use has no residential area.
-- threshold: 0
-- owner: kadir
SELECT
    b.id,
    b.gemeindeschluessel,
    b.building_use,
    b.residential_floor_area,
    b.nonresidential_floor_area,
    b.mix_rule
FROM {output_schema}.buildings b
WHERE b.gemeindeschluessel = '{ags}'
  AND (
      (b.building_use = 'Mixed'
          AND (COALESCE(b.residential_floor_area, 0) <= 0
               OR COALESCE(b.nonresidential_floor_area, 0) <= 0
               OR b.mix_rule IS NULL))
      OR (b.building_use = 'Residential'
          AND COALESCE(b.nonresidential_floor_area, 0) > 0)
      OR (b.building_use NOT IN ('Residential', 'Mixed')
          AND COALESCE(b.residential_floor_area, 0) > 0)
  );
