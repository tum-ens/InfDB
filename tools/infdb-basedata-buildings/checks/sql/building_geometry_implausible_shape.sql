-- name: building_geometry_implausible_shape
-- tool: infdb-basedata-buildings
-- severity: warn
-- description: Valid footprints still look like buildings: not a sliver (compactness 4*pi*area/perimeter^2 below 0.05) and not parts scattered far apart (convex hull more than 5 times the area). Heuristic hint for manual review (#136).
-- threshold: 0
-- owner: simon
WITH shapes AS (
    SELECT
        b.objectid,
        b.gemeindeschluessel,
        4 * pi() * ST_Area(b.geom) / ST_Perimeter(b.geom) ^ 2 AS compactness,
        ST_Area(ST_ConvexHull(b.geom)) / ST_Area(b.geom) AS hull_ratio,
        ST_NumGeometries(b.geom) AS parts
    FROM {output_schema}.buildings b
    WHERE b.gemeindeschluessel = '{ags}'
      AND b.geom IS NOT NULL
      AND NOT ST_IsEmpty(b.geom)
      AND ST_IsValid(b.geom)
      AND ST_Area(b.geom) > 0
)
SELECT
    objectid,
    gemeindeschluessel,
    round(compactness::numeric, 3) AS compactness,
    round(hull_ratio::numeric, 1) AS hull_ratio,
    parts
FROM shapes
WHERE compactness < 0.05 OR hull_ratio > 5;
