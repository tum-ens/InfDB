-- Read-only diagnosis for #136; run manually, never as an import migration.
-- psql "$DATABASE_URL" -X -v ON_ERROR_STOP=1 -v source_schema=opendata \
--   -v basedata_schema=basedata -f services/infdb-import/validation/building_geometry_136.sql
-- Requires 3DCityDB v5 and the current building_view/building_surface schema.
-- Schema variables are quoted as identifiers. No data is repaired or written.
\set ON_ERROR_STOP on
\if :{?source_schema}
\else
\set source_schema opendata
\endif
\if :{?basedata_schema}
\else
\set basedata_schema basedata
\endif

BEGIN TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY;
SET LOCAL statement_timeout = '60s';
SET LOCAL max_parallel_workers_per_gather = 0;

\echo '1. DB CRS and requested buildings (missing IDs remain visible)'
SELECT version(), PostGIS_Full_Version();
SELECT srid, srs_name FROM citydb.database_srs;
WITH requested(objectid) AS (
    VALUES ('DEBY_LOD2_5568838'), ('DEBY_LOD2_5568839')
)
SELECT r.objectid, f.id AS feature_id, f.objectclass_id,
       (SELECT count(*) FROM :"source_schema".building_view v
        WHERE v.objectid = r.objectid) AS view_rows,
       b.gemeindeschluessel, b.floor_area,
       ST_SRID(b.geom) AS footprint_srid, ST_GeometryType(b.geom) AS footprint_type,
       ST_IsEmpty(b.geom) AS footprint_empty, ST_IsValidReason(b.geom) AS footprint_validity,
       Box3D(b.geom) AS footprint_extent, ST_AsEWKT(b.geom) AS stored_footprint
FROM requested r
LEFT JOIN citydb.feature f ON f.objectid = r.objectid AND f.objectclass_id = 901
LEFT JOIN :"basedata_schema".buildings b ON b.objectid = r.objectid
ORDER BY r.objectid, f.id;

\echo '2. Part hierarchy, parent surfaces and lod2Solid candidates'
-- Follow every buildingPart level, retaining a cycle row but not recursing through it.
-- A depth > 1 node must be checked against the direct-only export in building_view.
WITH RECURSIVE owners AS (
    SELECT f.objectid AS root_objectid, f.id AS feature_id,
           NULL::bigint AS parent_id, 0 AS depth, ARRAY[f.id] AS path, false AS cycle
    FROM citydb.feature f
    WHERE f.objectid IN ('DEBY_LOD2_5568838', 'DEBY_LOD2_5568839')
      AND f.objectclass_id = 901
    UNION ALL
    SELECT o.root_objectid, p.val_feature_id, o.feature_id, o.depth + 1,
           o.path || p.val_feature_id, p.val_feature_id = ANY(o.path)
    FROM owners o
    JOIN citydb.property p ON p.feature_id = o.feature_id AND p.name = 'buildingPart'
    WHERE p.val_feature_id IS NOT NULL AND NOT o.cycle
)
SELECT o.root_objectid, o.feature_id, f.objectid AS node_objectid,
       f.objectclass_id, o.parent_id, o.depth, o.cycle,
       EXISTS (SELECT 1 FROM :"source_schema".building_view v
               WHERE v.objectid = o.root_objectid AND v.feature_id = o.feature_id) AS in_view,
       (SELECT ST_AsEWKT(v.geometry) FROM :"source_schema".building_view v
        WHERE v.objectid = o.root_objectid AND v.feature_id = o.feature_id
        ORDER BY v.id LIMIT 1) AS exported_solid,
       (SELECT count(*) FROM citydb.property p
        JOIN citydb.feature sf ON sf.id = p.val_feature_id AND sf.objectclass_id = 710
        WHERE p.feature_id = o.feature_id AND p.name = 'boundary') AS direct_ground_links,
       p.id AS solid_property_id, gd.id AS solid_geometry_id,
       ST_GeometryType(gd.geometry) AS solid_type,
       ST_SRID(gd.geometry) AS solid_srid, ST_NDims(gd.geometry) AS solid_dimensions,
       Box3D(gd.geometry) AS solid_extent,
       CASE WHEN ST_GeometryType(gd.geometry) IN ('ST_Polygon', 'ST_MultiPolygon')
            THEN ST_Area(gd.geometry) END AS solid_xy_area
FROM owners o
LEFT JOIN citydb.feature f ON f.id = o.feature_id
LEFT JOIN citydb.property p ON p.feature_id = o.feature_id AND p.name = 'lod2Solid'
LEFT JOIN citydb.geometry_data gd ON gd.id = p.val_geometry_id
ORDER BY o.root_objectid, o.path, gd.id;

\echo '3. Raw boundary geometry, LoD properties and flat export membership'
-- Deliberately inspect every geometry_data row owned by the surface, like the
-- exporter; geometry_properties lists its actual property/LoD references.
WITH RECURSIVE owners AS (
    SELECT f.objectid AS root_objectid, f.id AS feature_id,
           ARRAY[f.id] AS path, false AS cycle
    FROM citydb.feature f
    WHERE f.objectid IN ('DEBY_LOD2_5568838', 'DEBY_LOD2_5568839')
      AND f.objectclass_id = 901
    UNION ALL
    SELECT o.root_objectid, p.val_feature_id, o.path || p.val_feature_id,
           p.val_feature_id = ANY(o.path)
    FROM owners o
    JOIN citydb.property p ON p.feature_id = o.feature_id AND p.name = 'buildingPart'
    WHERE p.val_feature_id IS NOT NULL AND NOT o.cycle
)
SELECT o.root_objectid, o.feature_id AS boundary_owner_id, o.path,
       sf.objectid AS surface_gmlid, sf.objectclass_id, gd.id AS geometry_id,
       (SELECT string_agg(p.name || ' [LoD=' || COALESCE(p.val_lod, 'NULL') || ']', ', ' ORDER BY p.id)
        FROM citydb.property p
        WHERE p.feature_id = sf.id AND p.val_geometry_id = gd.id) AS geometry_properties,
       EXISTS (SELECT 1 FROM :"source_schema".building_surface bs
               WHERE bs.building_objectid = o.root_objectid
                 AND bs.surface_gmlid = sf.objectid
                 AND ST_AsEWKB(bs.geometry) = ST_AsEWKB(gd.geometry)) AS in_flat_export,
       ST_GeometryType(gd.geometry) AS geometry_type, ST_SRID(gd.geometry) AS srid,
       ST_NDims(gd.geometry) AS dimensions, Box3D(gd.geometry) AS extent,
       ST_ZMin(Box3D(gd.geometry)) AS z_min, ST_ZMax(Box3D(gd.geometry)) AS z_max,
       CASE WHEN ST_GeometryType(gd.geometry) IN ('ST_Polygon', 'ST_MultiPolygon')
            THEN ST_IsValidReason(ST_Force2D(gd.geometry)) END AS xy_validity,
       CASE WHEN sf.objectclass_id = 710 THEN ST_AsEWKT(gd.geometry) END AS raw_ground
FROM owners o
JOIN citydb.property sh ON sh.feature_id = o.feature_id AND sh.name = 'boundary'
JOIN citydb.feature sf ON sf.id = sh.val_feature_id AND sf.objectclass_id IN (709, 710, 712)
LEFT JOIN citydb.geometry_data gd ON gd.feature_id = sf.id
WHERE NOT o.cycle
ORDER BY o.root_objectid, o.path, sf.objectclass_id, sf.id, gd.id;

\echo '4. Exported surface inventory and ground validity before/after repair'
-- Only polygon types are passed to 2D validity/repair checks. Other types are
-- reported, not silently interpreted as footprints. A wall flattened to XY can
-- be degenerate; its 2D validity says nothing about validity as a 3D wall.
SELECT bs.building_objectid, bs.surface_gmlid, bs.objectclass_id,
       bs.gemeindeschluessel, ST_GeometryType(bs.geometry) AS geometry_type,
       ST_SRID(bs.geometry) AS srid, ST_IsEmpty(bs.geometry) AS empty,
       CASE WHEN bs.objectclass_id = 710
                 AND ST_GeometryType(bs.geometry) IN ('ST_Polygon', 'ST_MultiPolygon')
            THEN ST_IsValidReason(ST_Force2D(bs.geometry)) END AS ground_xy_validity,
       CASE WHEN bs.objectclass_id = 710
                 AND ST_GeometryType(bs.geometry) IN ('ST_Polygon', 'ST_MultiPolygon')
            THEN ST_AsEWKT(ST_CollectionExtract(ST_MakeValid(ST_Force2D(bs.geometry)), 3))
            END AS repaired_ground,
       count(*) OVER (PARTITION BY bs.building_objectid, bs.surface_gmlid) AS rows_per_surface
FROM :"source_schema".building_surface bs
WHERE bs.building_objectid IN ('DEBY_LOD2_5568838', 'DEBY_LOD2_5568839')
ORDER BY bs.building_objectid, bs.objectclass_id, bs.surface_gmlid;

\echo '5. Recomputed ground footprint versus stored basedata geometry'
-- Reproduce 04_fill_floor_area_geom.sql for supported ground geometries. Split
-- by AGS/SRID so corrupt mixed-SRID data is visible without aborting the union.
-- Multiple groups or excluded inputs make this diagnostic incomplete.
WITH requested(objectid) AS (
    VALUES ('DEBY_LOD2_5568838'), ('DEBY_LOD2_5568839')
), inventory AS (
    SELECT bs.building_objectid, count(*) AS ground_rows,
           count(*) FILTER (WHERE bs.geometry IS NULL
               OR ST_GeometryType(bs.geometry) NOT IN ('ST_Polygon', 'ST_MultiPolygon')) AS excluded_rows
    FROM :"source_schema".building_surface bs
    WHERE bs.building_objectid IN ('DEBY_LOD2_5568838', 'DEBY_LOD2_5568839')
      AND bs.objectclass_id = 710
    GROUP BY bs.building_objectid
), footprints AS (
    SELECT bs.building_objectid, bs.gemeindeschluessel, ST_SRID(bs.geometry) AS source_srid,
           ST_CollectionExtract(ST_Union(ST_MakeValid(ST_Force2D(bs.geometry))), 3) AS geom
    FROM :"source_schema".building_surface bs
    WHERE bs.building_objectid IN ('DEBY_LOD2_5568838', 'DEBY_LOD2_5568839')
      AND bs.objectclass_id = 710
      AND ST_GeometryType(bs.geometry) IN ('ST_Polygon', 'ST_MultiPolygon')
    GROUP BY bs.building_objectid, bs.gemeindeschluessel, ST_SRID(bs.geometry)
), grouped AS (
    SELECT f.*, count(*) OVER (PARTITION BY building_objectid) AS footprint_groups
    FROM footprints f
), compared AS (
    SELECT r.objectid, i.ground_rows, i.excluded_rows, f.footprint_groups,
           f.gemeindeschluessel AS source_ags, b.gemeindeschluessel AS stored_ags,
           f.source_srid, ST_SRID(b.geom) AS stored_srid, f.geom AS source_geom,
           b.geom AS stored_geom,
           CASE WHEN f.source_srid > 0 AND ST_SRID(b.geom) > 0
                THEN ST_Transform(f.geom, ST_SRID(b.geom)) END AS expected_geom
    FROM requested r
    LEFT JOIN inventory i ON i.building_objectid = r.objectid
    LEFT JOIN grouped f ON f.building_objectid = r.objectid
    LEFT JOIN :"basedata_schema".buildings b ON b.objectid = r.objectid
)
SELECT objectid, ground_rows, excluded_rows, footprint_groups, source_ags, stored_ags,
       source_srid, stored_srid, ST_IsEmpty(source_geom) AS recomputed_empty,
       ST_IsValidReason(source_geom) AS recomputed_validity,
       CASE WHEN excluded_rows = 0 AND footprint_groups = 1
                 AND source_ags = stored_ags AND ST_IsValid(expected_geom) AND ST_IsValid(stored_geom)
            THEN ST_Equals(expected_geom, stored_geom) END AS matches_current_pipeline,
       CASE WHEN excluded_rows = 0 AND footprint_groups = 1
                 AND source_ags = stored_ags AND ST_IsValid(expected_geom) AND ST_IsValid(stored_geom)
            THEN ST_Area(ST_SymDifference(expected_geom, stored_geom)) END AS difference_area_in_stored_crs,
       ST_AsEWKT(source_geom) AS recomputed_footprint,
       ST_AsEWKT(expected_geom) AS transformed_footprint
FROM compared
ORDER BY objectid, source_ags, source_srid;

-- Area values above use CRS units squared, NOT necessarily square metres.
-- A valid/matching geometry can still be unrealistic: inspect raw_ground and
-- the EWKT footprints in GIS against the original CityGML and authoritative map.
ROLLBACK;
