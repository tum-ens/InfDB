-- name: building_geometry_invalid
-- tool: infdb-basedata-buildings
-- severity: warn
-- description: Every building has a non-empty, valid footprint and centroid (#136).
-- threshold: 0
-- owner: simon
SELECT
    b.objectid,
    b.gemeindeschluessel,
    CASE
        WHEN b.geom IS NULL THEN 'geom missing'
        WHEN ST_IsEmpty(b.geom) THEN 'geom empty'
        WHEN NOT ST_IsValid(b.geom) THEN 'geom invalid: ' || ST_IsValidReason(b.geom)
        WHEN b.centroid IS NULL THEN 'centroid missing'
        WHEN ST_IsEmpty(b.centroid) THEN 'centroid empty'
        ELSE 'centroid invalid: ' || ST_IsValidReason(b.centroid)
    END AS problem
FROM {output_schema}.buildings b
WHERE b.gemeindeschluessel = '{ags}'
  AND (b.geom IS NULL OR ST_IsEmpty(b.geom) OR NOT ST_IsValid(b.geom)
       OR b.centroid IS NULL OR ST_IsEmpty(b.centroid) OR NOT ST_IsValid(b.centroid));
