-- name: mixed_residential_share_range
-- tool: infdb-basedata-buildings
-- severity: warn
-- description: The residential share of a Mixed building's floor area must lie within the configured band (min_residential_share to max_residential_share).
-- threshold: 0
-- owner: kadir
SELECT
    b.id,
    b.gemeindeschluessel,
    b.residential_floor_area,
    b.nonresidential_floor_area,
    b.residential_floor_area
        / NULLIF(b.residential_floor_area + b.nonresidential_floor_area, 0) AS residential_share
FROM {output_schema}.buildings b
WHERE b.gemeindeschluessel = '{ags}'
  AND b.building_use = 'Mixed'
  AND (
      b.residential_floor_area
          / NULLIF(b.residential_floor_area + b.nonresidential_floor_area, 0)
          NOT BETWEEN {mu_min_residential_share} - 0.000001 AND {mu_max_residential_share} + 0.000001
  );
