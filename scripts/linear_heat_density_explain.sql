-- Set the schema/table names before running, or use psql variables:
--   psql ... -v buildings_schema=basedata_fdw -v ags=09162000 -f this-file
EXPLAIN (ANALYZE, BUFFERS, VERBOSE)
SELECT COUNT(*)
FROM :"buildings_schema".buildings
WHERE gemeindeschluessel LIKE :'ags';

EXPLAIN (ANALYZE, BUFFERS, VERBOSE)
SELECT b.objectid, w.id
FROM :"buildings_schema".buildings b
JOIN basedata.ways_per_junction w
  ON ST_DWithin(b.centroid, w.geom, 100)
WHERE b.gemeindeschluessel LIKE :'ags';
