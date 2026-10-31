-- ============================================================
-- 01_create_blocks.sql
-- Creates Baublöcke for one municipality by polygonizing the road
-- network together with the municipality boundary (ST_Polygonize).
-- Every closed face inside the municipality is one block
-- (WPG paragraph 3 (1) No. 1: area enclosed by streets, rails or other
-- natural or built boundaries).
--
-- Input : streets, municipality boundary, buildings (for checks only)
-- Output: blocks, debug_line_stats, debug_input_lines,
--         debug_gap_closers, debug_bld_unassigned, debug_bld_split,
--         summary (block metrics)
--
-- All tolerances are in metres: every input geometry is transformed
-- to the configured EPSG (projected CRS).
-- Temporary tables live until the end of the tool run (one session).
-- ============================================================

-- ------------------------------------------------------------
-- Step 0: municipality boundary and streets crossing it
-- ------------------------------------------------------------
DROP TABLE IF EXISTS tmp_gem;
CREATE TEMP TABLE tmp_gem AS
SELECT ST_Multi(ST_Union(ST_Transform(g."{gemeinde_geom_column}", {epsg}))) AS geom
FROM {gemeinde_table} g
WHERE g."{gemeinde_ags_column}" = '{ags}';

-- Streets that INTERSECT the municipality (not only those with the centre
-- inside): streets along the boundary are needed to close edge blocks.
-- Faces outside the municipality are dropped in step 4.
DROP TABLE IF EXISTS tmp_lines;
CREATE TEMP TABLE tmp_lines AS
WITH src AS (
    SELECT v."{streets_id_column}"::text        AS src_id,
           v."{streets_klasse_column}"::text    AS klasse,
           v."{streets_objektart_column}"::text AS objektart,
           ST_Transform(v."{streets_geom_column}", {epsg}) AS geom
    FROM {streets_table} v
)
SELECT row_number() OVER () AS lid,
       s.src_id, s.klasse, s.objektart,
       ST_Force2D((ST_Dump(s.geom)).geom) AS geom
FROM src s, tmp_gem gem
WHERE s.geom && gem.geom
  AND ST_Intersects(s.geom, gem.geom);

ALTER TABLE tmp_lines ADD COLUMN used text;
UPDATE tmp_lines
SET used = CASE
    WHEN objektart = ANY ({rail_objektart}) AND NOT {use_rail} THEN 'skip_rail'
    WHEN objektart = ANY ({rail_objektart})                    THEN 'rail'
    WHEN objektart = ANY ({skip_objektart})                    THEN 'skip_objektart'
    WHEN klasse    = ANY ({road_klasse})                       THEN 'road'
    ELSE 'skip_klasse'
END;

CREATE INDEX ON tmp_lines USING gist (geom);

INSERT INTO {output_schema}.debug_line_stats (gemeindeschluessel, klasse, objektart, used, n, km)
SELECT '{ags}', klasse, objektart, used,
       COUNT(*),
       round(SUM(ST_Length(geom))::numeric / 1000, 1)
FROM tmp_lines
GROUP BY klasse, objektart, used;

-- ------------------------------------------------------------
-- Step 1: lines used as block boundaries
-- ------------------------------------------------------------
DROP TABLE IF EXISTS tmp_input_lines;
CREATE TEMP TABLE tmp_input_lines AS
SELECT row_number() OVER () AS line_id,
       src_id, klasse, objektart, used,
       ST_SnapToGrid(geom, {snap_grid_m}) AS geom
FROM tmp_lines
WHERE used IN ('road', 'rail')
  AND ST_Length(geom) > 0;

CREATE INDEX ON tmp_input_lines USING gist (geom);
ANALYZE tmp_input_lines;

INSERT INTO {output_schema}.debug_input_lines (gemeindeschluessel, line_id, src_id, klasse, objektart, used, geom)
SELECT '{ags}', line_id, src_id, klasse, objektart, used, geom
FROM tmp_input_lines;

-- ------------------------------------------------------------
-- Step 2: close gaps
-- An endpoint that touches no other line but lies closer than
-- gap_tol_m to another line gets a short connector to the nearest
-- point of that line. Otherwise polygonize treats the gap as open and
-- merges two blocks. Real dead ends (no line within the tolerance)
-- stay unchanged: a dead end does not split a block.
-- ------------------------------------------------------------
DROP TABLE IF EXISTS tmp_gap_closers;
CREATE TEMP TABLE tmp_gap_closers AS
WITH ends AS (
    SELECT line_id, ST_StartPoint(geom) AS pt FROM tmp_input_lines
    UNION ALL
    SELECT line_id, ST_EndPoint(geom)        FROM tmp_input_lines
),
open_ends AS (
    SELECT e.*
    FROM ends e
    WHERE NOT EXISTS (
        SELECT 1 FROM tmp_input_lines o
        WHERE o.line_id <> e.line_id
          AND ST_DWithin(o.geom, e.pt, 0.001)
    )
),
nearest AS (
    SELECT oe.line_id, oe.pt, n.line_id AS target_id,
           ST_ClosestPoint(n.geom, oe.pt) AS target_pt,
           ST_Distance(n.geom, oe.pt)     AS gap_m
    FROM open_ends oe
    CROSS JOIN LATERAL (
        SELECT o.line_id, o.geom
        FROM tmp_input_lines o
        WHERE o.line_id <> oe.line_id
          AND ST_DWithin(o.geom, oe.pt, {gap_tol_m})
        ORDER BY o.geom <-> oe.pt
        LIMIT 1
    ) n
)
SELECT line_id, target_id, round(gap_m::numeric, 2) AS gap_m,
       ST_MakeLine(pt, target_pt) AS geom
FROM nearest
WHERE gap_m > 0.001;

INSERT INTO {output_schema}.debug_gap_closers (gemeindeschluessel, line_id, target_id, gap_m, geom)
SELECT '{ags}', line_id, target_id, gap_m, geom
FROM tmp_gap_closers;

-- ------------------------------------------------------------
-- Step 3: polygonize
-- ST_Union nodes all lines at every intersection, ST_Polygonize returns
-- every closed face. The municipality boundary closes the edge blocks.
-- ------------------------------------------------------------
DROP TABLE IF EXISTS tmp_faces;
CREATE TEMP TABLE tmp_faces AS
WITH all_lines AS (
    SELECT geom FROM tmp_input_lines
    UNION ALL
    SELECT geom FROM tmp_gap_closers
    UNION ALL
    SELECT ST_SnapToGrid(ST_Boundary(gem.geom), {snap_grid_m}) FROM tmp_gem gem
),
noded AS (
    SELECT ST_Union(geom) AS geom FROM all_lines
)
SELECT (ST_Dump(ST_Polygonize(geom))).geom AS geom
FROM noded;

ALTER TABLE tmp_faces ADD COLUMN inside_gemeinde boolean;
UPDATE tmp_faces f
SET inside_gemeinde = ST_Within(ST_PointOnSurface(f.geom), gem.geom)
FROM tmp_gem gem;

-- ------------------------------------------------------------
-- Step 4: blocks with metrics
-- ------------------------------------------------------------
INSERT INTO {output_schema}.blocks
    (gemeindeschluessel, block_id, area_m2, perimeter_m, compactness, geom)
SELECT '{ags}',
       row_number() OVER (ORDER BY ST_XMin(f.geom), ST_YMin(f.geom)),
       ST_Area(f.geom),
       ST_Perimeter(f.geom),
       4 * pi() * ST_Area(f.geom) / NULLIF(ST_Perimeter(f.geom) ^ 2, 0),
       f.geom
FROM tmp_faces f
WHERE f.inside_gemeinde;

-- Buildings: one representative point and a valid 2D footprint.
-- ST_MakeValid: footprints merged from several GroundSurfaces may
-- self-intersect (GEOS TopologyException in ST_Intersection otherwise).
-- If geom is not a polygon, the centroid column is used and there is
-- no footprint.
DROP TABLE IF EXISTS tmp_bld;
CREATE TEMP TABLE tmp_bld AS
SELECT b.objectid::text AS objectid,
       b.building_use,
       CASE WHEN ST_GeometryType(b.geom) IN ('ST_Polygon', 'ST_MultiPolygon')
            THEN ST_Multi(ST_CollectionExtract(ST_MakeValid(ST_Transform(b.geom, {epsg})), 3)) END AS footprint,
       CASE WHEN ST_GeometryType(b.geom) IN ('ST_Polygon', 'ST_MultiPolygon')
            THEN ST_PointOnSurface(ST_CollectionExtract(ST_MakeValid(ST_Transform(b.geom, {epsg})), 3))
            ELSE ST_Transform(b.centroid, {epsg}) END                                            AS pt
FROM {buildings_table} b
WHERE b.gemeindeschluessel = '{ags}'
  AND (b.geom IS NOT NULL OR b.centroid IS NOT NULL);

CREATE INDEX ON tmp_bld USING gist (pt);
CREATE INDEX ON tmp_bld USING gist (footprint);
ANALYZE tmp_bld;

-- Count buildings per block by a point on the building surface
-- (unlike the centroid, it always lies inside an L-shaped building)
UPDATE {output_schema}.blocks bl
SET n_buildings = sub.n
FROM (
    SELECT bl2.block_id, COUNT(b.objectid) AS n
    FROM {output_schema}.blocks bl2
    LEFT JOIN tmp_bld b ON ST_Within(b.pt, bl2.geom)
    WHERE bl2.gemeindeschluessel = '{ags}'
    GROUP BY bl2.block_id
) sub
WHERE bl.gemeindeschluessel = '{ags}'
  AND sub.block_id = bl.block_id;

UPDATE {output_schema}.blocks
SET flag_small  = area_m2     < {min_area_m2},
    flag_sliver = compactness < {min_compactness}
WHERE gemeindeschluessel = '{ags}';

-- ------------------------------------------------------------
-- Step 5: building checks
-- ------------------------------------------------------------
INSERT INTO {output_schema}.debug_bld_unassigned (gemeindeschluessel, objectid, building_use, geom)
SELECT '{ags}', b.objectid, b.building_use, COALESCE(b.footprint, b.pt)
FROM tmp_bld b
WHERE NOT EXISTS (
    SELECT 1 FROM {output_schema}.blocks bl
    WHERE bl.gemeindeschluessel = '{ags}'
      AND ST_Within(b.pt, bl.geom)
);

-- Buildings cut by a street: second part larger than 5 m2.
-- Usually a street through a courtyard or passage, or an offset
-- between LoD2 and the street data.
INSERT INTO {output_schema}.debug_bld_split (gemeindeschluessel, objectid, n_blocks, block_ids, min_part_m2, geom)
SELECT '{ags}',
       b.objectid,
       COUNT(*),
       array_agg(bl.block_id ORDER BY bl.block_id),
       round(MIN(ST_Area(ST_Intersection(b.footprint, bl.geom)))::numeric, 1),
       b.footprint
FROM tmp_bld b
JOIN {output_schema}.blocks bl
  ON bl.gemeindeschluessel = '{ags}'
 AND ST_Intersects(b.footprint, bl.geom)
 AND ST_Area(ST_Intersection(b.footprint, bl.geom)) > 5
WHERE b.footprint IS NOT NULL
GROUP BY b.objectid, b.footprint
HAVING COUNT(*) > 1;

-- ------------------------------------------------------------
-- Step 6: summary
-- ------------------------------------------------------------
INSERT INTO {output_schema}.summary (gemeindeschluessel, ord, metric, value)
SELECT '{ags}', ord, metric, value FROM (
    SELECT 1 AS ord, 'lines_in_gemeinde' AS metric, (SELECT COUNT(*) FROM tmp_lines)::numeric AS value
    UNION ALL SELECT 2,  'lines_used_road',        (SELECT COUNT(*) FROM tmp_lines WHERE used = 'road')
    UNION ALL SELECT 3,  'lines_used_rail',        (SELECT COUNT(*) FROM tmp_lines WHERE used = 'rail')
    UNION ALL SELECT 4,  'lines_skip_rail',        (SELECT COUNT(*) FROM tmp_lines WHERE used = 'skip_rail')
    UNION ALL SELECT 5,  'gap_closers',            (SELECT COUNT(*) FROM tmp_gap_closers)
    UNION ALL SELECT 6,  'faces_raw',              (SELECT COUNT(*) FROM tmp_faces)
    UNION ALL SELECT 7,  'blocks',                 (SELECT COUNT(*) FROM {output_schema}.blocks WHERE gemeindeschluessel = '{ags}')
    UNION ALL SELECT 8,  'blocks_area_km2',        (SELECT round(SUM(area_m2)::numeric / 1e6, 2) FROM {output_schema}.blocks WHERE gemeindeschluessel = '{ags}')
    UNION ALL SELECT 9,  'gemeinde_area_km2',      (SELECT round(ST_Area(geom)::numeric / 1e6, 2) FROM tmp_gem)
    UNION ALL SELECT 10, 'blocks_flag_small',      (SELECT COUNT(*) FROM {output_schema}.blocks WHERE gemeindeschluessel = '{ags}' AND flag_small)
    UNION ALL SELECT 11, 'blocks_flag_sliver',     (SELECT COUNT(*) FROM {output_schema}.blocks WHERE gemeindeschluessel = '{ags}' AND flag_sliver)
    UNION ALL SELECT 12, 'buildings_total',        (SELECT COUNT(*) FROM tmp_bld)
    UNION ALL SELECT 13, 'buildings_unassigned',   (SELECT COUNT(*) FROM {output_schema}.debug_bld_unassigned WHERE gemeindeschluessel = '{ags}')
    UNION ALL SELECT 14, 'buildings_split',        (SELECT COUNT(*) FROM {output_schema}.debug_bld_split WHERE gemeindeschluessel = '{ags}')
    UNION ALL SELECT 15, 'buildings_no_footprint', (SELECT COUNT(*) FROM tmp_bld WHERE footprint IS NULL)
) s;
