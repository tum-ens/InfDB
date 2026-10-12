-- Optional, read-only detection on the geometry-bearing LoD2 import table.
-- All geometries must use the same projected CRS with metre units and have Z.
-- Only actual contacts larger than min_overlap_area with a face of a DIFFERENT
-- building are shared; overlapping neighbor contacts are unioned. Only neighbors
-- confirmed to have the modeled heating temperature are treated as adiabatic.
-- They need not be in the requested AGS. Building parts already carry
-- their parent's building_objectid in the importer, so they are not neighbors.
WITH faces AS (
    SELECT bs.building_objectid,
           bs.surface_gmlid,
           -- Multiple source geometry rows may share the same surface and path.
           ROW_NUMBER() OVER () AS face_id,
           fd.path AS face_path,
           fd.geom AS face
    FROM {surface_schema}.building_surface bs
    CROSS JOIN LATERAL ST_Dump(bs.geometry) AS fd
    WHERE bs.surface_type = 'WallSurface'
      AND bs.gemeindeschluessel LIKE '{ags}'
      AND ST_GeometryType(fd.geom) = 'ST_Polygon'
),
edges AS (
    SELECT f.building_objectid,
           f.surface_gmlid,
           f.face_id,
           f.face_path,
           dp.geom AS pg,
           LEAD(dp.geom) OVER (
               PARTITION BY f.face_id
               ORDER BY dp.path
           ) AS npt
    FROM faces f
    -- Use only the exterior ring for the normal; holes are preserved for area.
    CROSS JOIN LATERAL ST_DumpPoints(ST_ExteriorRing(f.face)) AS dp
),
normals AS (
    SELECT face_id,
           -- BEGIN normal
           SUM((ST_Y(pg) - ST_Y(npt)) * (ST_Z(pg) + ST_Z(npt))) AS nx,
           SUM((ST_Z(pg) - ST_Z(npt)) * (ST_X(pg) + ST_X(npt))) AS ny,
           SUM((ST_X(pg) - ST_X(npt)) * (ST_Y(pg) + ST_Y(npt))) AS nz
           -- END normal
    FROM edges
    WHERE npt IS NOT NULL
    GROUP BY face_id
),
face_data AS (
    SELECT f.*, n.nx, n.ny, n.nz,
           ST_PointN(ST_ExteriorRing(f.face), 1) AS origin
    FROM faces f
    JOIN normals n USING (face_id)
    WHERE n.nx*n.nx + n.ny*n.ny + n.nz*n.nz > 1e-20
),
face_flags AS (
    SELECT a.building_objectid, a.surface_gmlid,
           ST_Area(ST_Force2D(ap.projected)) AS area,
           COALESCE((
               SELECT
                   -- BEGIN shared area
                   ST_Area(ST_UnaryUnion(ST_Collect(
                       CASE WHEN ST_IsValid(ST_Force2D(ap.projected))
                                  AND ST_IsValid(ST_Force2D(bp.projected))
                            THEN ST_Intersection(ST_Force2D(ap.projected), ST_Force2D(bp.projected))
                            ELSE NULL END
                   )))
                   -- END shared area
               FROM {surface_schema}.building_surface b
               CROSS JOIN LATERAL ST_Dump(b.geometry) AS bf
               CROSS JOIN LATERAL (
                   WITH neighbor_edges AS (
                       SELECT dp.geom AS pg,
                              LEAD(dp.geom) OVER (ORDER BY dp.path) AS npt
                       FROM ST_DumpPoints(ST_ExteriorRing(bf.geom)) AS dp
                   )
                   SELECT
                       -- BEGIN neighbor normal
                       SUM((ST_Y(pg) - ST_Y(npt)) * (ST_Z(pg) + ST_Z(npt))) AS nx,
                       SUM((ST_Z(pg) - ST_Z(npt)) * (ST_X(pg) + ST_X(npt))) AS ny,
                       SUM((ST_X(pg) - ST_X(npt)) * (ST_Y(pg) + ST_Y(npt))) AS nz
                       -- END neighbor normal
                   FROM neighbor_edges
                   WHERE npt IS NOT NULL
               ) AS bn
               CROSS JOIN LATERAL (
                   SELECT
                       -- Rotate the neighbor into the SAME local plane as a.
                       -- BEGIN neighbor projection
                       ST_RotateY(
                           ST_RotateX(
                               ST_Translate(bf.geom, -ST_X(a.origin), -ST_Y(a.origin), -ST_Z(a.origin)),
                               atan2(a.ny, a.nz)
                           ), -atan2(a.nx, sqrt(a.ny*a.ny + a.nz*a.nz))
                       )
                       -- END neighbor projection
                       AS projected
               ) AS bp
               CROSS JOIN LATERAL (
                   SELECT
                       -- Check a against the neighbor's plane as well.
                       -- BEGIN reverse projection
                       ST_RotateY(
                           ST_RotateX(
                               ST_Translate(a.face, -ST_X(ST_PointN(ST_ExteriorRing(bf.geom), 1)),
                                   -ST_Y(ST_PointN(ST_ExteriorRing(bf.geom), 1)),
                                   -ST_Z(ST_PointN(ST_ExteriorRing(bf.geom), 1))),
                               atan2(bn.ny, bn.nz)
                           ), -atan2(bn.nx, sqrt(bn.ny*bn.ny + bn.nz*bn.nz))
                       )
                       -- END reverse projection
                       AS projected
               ) AS ba
               WHERE b.surface_type = 'WallSurface'
                 AND b.building_objectid <> a.building_objectid
                 AND b.building_objectid IN ({adiabatic_neighbor_ids})
                 -- Use the import table's GiST index to restrict candidates.
                 AND b.geometry && ST_Expand(a.face, {distance_tolerance})
                 AND ST_GeometryType(bf.geom) = 'ST_Polygon'
                 -- BEGIN overlap predicate
                 AND ABS(a.nx*bn.nx + a.ny*bn.ny + a.nz*bn.nz)
                     / NULLIF(sqrt((a.nx*a.nx + a.ny*a.ny + a.nz*a.nz)
                                   * (bn.nx*bn.nx + bn.ny*bn.ny + bn.nz*bn.nz)), 0)
                     >= cos(radians({angle_tolerance_degrees}))
                 -- Checking the complete Z range also rejects non-planar faces.
                 AND ST_ZMin(Box3D(ap.projected)) >= -{distance_tolerance}
                 AND ST_ZMax(Box3D(ap.projected)) <= {distance_tolerance}
                 AND ST_ZMin(Box3D(bp.projected)) >= -{distance_tolerance}
                 AND ST_ZMax(Box3D(bp.projected)) <= {distance_tolerance}
                 AND ST_ZMin(Box3D(ba.projected)) >= -{distance_tolerance}
                 AND ST_ZMax(Box3D(ba.projected)) <= {distance_tolerance}
                 -- CASE guards GEOS intersection against invalid projected faces.
                 AND CASE WHEN ST_IsValid(ST_Force2D(ap.projected))
                                AND ST_IsValid(ST_Force2D(bp.projected))
                          THEN ST_Area(ST_Intersection(ST_Force2D(ap.projected), ST_Force2D(bp.projected)))
                          ELSE 0 END > {min_overlap_area}
                 -- END overlap predicate
           ), 0.0) AS shared_area
    FROM face_data a
    CROSS JOIN LATERAL (
        SELECT
            -- Translate before rotating to avoid large map-coordinate offsets.
            -- BEGIN reference projection
            ST_RotateY(
                ST_RotateX(
                    ST_Translate(a.face, -ST_X(a.origin), -ST_Y(a.origin), -ST_Z(a.origin)),
                    atan2(a.ny, a.nz)
                ), -atan2(a.nx, sqrt(a.ny*a.ny + a.nz*a.nz))
            )
            -- END reference projection
            AS projected
    ) AS ap
)
SELECT building_objectid,
       surface_gmlid,
       BOOL_OR(shared_area > 0) AS is_shared,
       SUM(area) AS area,
       SUM(shared_area) AS shared_area
FROM face_flags
GROUP BY building_objectid, surface_gmlid;
