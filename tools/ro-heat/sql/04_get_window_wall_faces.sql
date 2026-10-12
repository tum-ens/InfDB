-- Optional LoD2 input for facade windows. Dump before transformation so faces
-- with different normals are kept separate. EPSG:25832 has metre coordinates;
-- orientation is relative to its grid north, not corrected to true north.
SELECT s.building_objectid,
       ST_AsGeoJSON(ST_Transform(face.geom, 25832), 9, 0) AS geometry
FROM {opendata_schema}.building_surface s
CROSS JOIN LATERAL ST_Dump(s.geometry) face
WHERE s.surface_type = 'WallSurface'
  AND s.gemeindeschluessel LIKE '{ags}'
ORDER BY s.building_objectid, s.surface_gmlid, face.path;
