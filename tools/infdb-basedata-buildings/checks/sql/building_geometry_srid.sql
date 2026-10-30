-- name: building_geometry_srid
-- tool: infdb-basedata-buildings
-- severity: warn
-- description: Building footprints and centroids use the configured EPSG; a mismatch (e.g. table created under an older EPSG setting) breaks distances and areas (#136).
-- threshold: 0
-- owner: simon
SELECT
    b.objectid,
    b.gemeindeschluessel,
    ST_SRID(b.geom) AS geom_srid,
    ST_SRID(b.centroid) AS centroid_srid,
    {EPSG} AS expected_srid
FROM {output_schema}.buildings b
WHERE b.gemeindeschluessel = '{ags}'
  AND (ST_SRID(b.geom) <> {EPSG} OR ST_SRID(b.centroid) <> {EPSG});
