-- ============================================================
-- 02_label_landuse.sql
-- Labels every block with the settlement land use it contains and
-- decides which blocks are kept (blocks with heated land use).
--
-- Land-use classes come from the configured land-use table
-- (ATKIS Basis-DLM SIE02 or basemap.de siedlungsflaeche):
--   group 'wohnen'  : residential, mixed use, special functional use
--   group 'gewerbe' : industrial and commercial
--   group 'other'   : everything else (sport, cemetery, dump, mining ...)
-- A block is kept if its 'wohnen' + 'gewerbe' area is at least
-- min_heated_area_m2. An absolute threshold (not a share) is used on
-- purpose: large forest blocks may still contain real houses. The
-- threshold only removes overlaps of a few m2 caused by land-use
-- boundaries (street edge) differing from block boundaries (street axis).
--
-- Block geometry is NOT changed.
-- Input : blocks (file 01), land-use table
-- Output: blocks (updated: land-use areas, keep, removal_reason)
-- ============================================================

-- ------------------------------------------------------------
-- Step 1: land-use polygons with group
-- ------------------------------------------------------------
DROP TABLE IF EXISTS tmp_landuse;
CREATE TEMP TABLE tmp_landuse AS
SELECT s."{landuse_class_column}"::text AS landuse,
       CASE WHEN s."{landuse_class_column}"::text = ANY ({landuse_wohnen})  THEN 'wohnen'
            WHEN s."{landuse_class_column}"::text = ANY ({landuse_gewerbe}) THEN 'gewerbe'
            ELSE 'other' END                AS grp,
       ST_MakeValid(ST_Transform(s."{landuse_geom_column}", {epsg})) AS geom
FROM {landuse_table} s, tmp_gem gem
WHERE ST_Transform(s."{landuse_geom_column}", {epsg}) && gem.geom;

CREATE INDEX ON tmp_landuse USING gist (geom);
ANALYZE tmp_landuse;

-- ------------------------------------------------------------
-- Step 2: intersection area per block and land-use class
-- ------------------------------------------------------------
DROP TABLE IF EXISTS tmp_blk_lu;
CREATE TEMP TABLE tmp_blk_lu AS
SELECT b.block_id, s.landuse, s.grp,
       SUM(ST_Area(ST_Intersection(b.geom, s.geom))) AS area_m2
FROM {output_schema}.blocks b
JOIN tmp_landuse s ON ST_Intersects(b.geom, s.geom)
WHERE b.gemeindeschluessel = '{ags}'
GROUP BY b.block_id, s.landuse, s.grp;

-- ------------------------------------------------------------
-- Step 3: aggregate per block
-- ------------------------------------------------------------
DROP TABLE IF EXISTS tmp_blk_lbl;
CREATE TEMP TABLE tmp_blk_lbl AS
WITH sums AS (
    SELECT block_id,
           SUM(area_m2) FILTER (WHERE grp = 'wohnen')  AS area_wohnen_m2,
           SUM(area_m2) FILTER (WHERE grp = 'gewerbe') AS area_gewerbe_m2,
           SUM(area_m2) FILTER (WHERE grp = 'other')   AS area_other_m2
    FROM tmp_blk_lu
    GROUP BY block_id
),
dom_heated AS (          -- heated land-use class with the largest area
    SELECT DISTINCT ON (block_id) block_id, landuse, grp
    FROM tmp_blk_lu
    WHERE grp IN ('wohnen', 'gewerbe')
    ORDER BY block_id, area_m2 DESC
),
dom_any AS (             -- largest land-use class of any kind (removal reason)
    SELECT DISTINCT ON (block_id) block_id, landuse
    FROM tmp_blk_lu
    ORDER BY block_id, area_m2 DESC
)
SELECT b.block_id,
       COALESCE(s.area_wohnen_m2, 0)  AS area_wohnen_m2,
       COALESCE(s.area_gewerbe_m2, 0) AS area_gewerbe_m2,
       COALESCE(s.area_other_m2, 0)   AS area_other_m2,
       dh.landuse                     AS dominant_landuse,
       dh.grp                         AS dominant_group,
       da.landuse                     AS dominant_any
FROM {output_schema}.blocks b
LEFT JOIN sums       s  USING (block_id)
LEFT JOIN dom_heated dh USING (block_id)
LEFT JOIN dom_any    da USING (block_id)
WHERE b.gemeindeschluessel = '{ags}';

-- ------------------------------------------------------------
-- Step 4: write labels and keep/remove decision
-- ------------------------------------------------------------
UPDATE {output_schema}.blocks b
SET area_wohnen_m2        = l.area_wohnen_m2,
    area_gewerbe_m2       = l.area_gewerbe_m2,
    area_other_landuse_m2 = l.area_other_m2,
    area_heated_m2        = l.area_wohnen_m2 + l.area_gewerbe_m2,
    dominant_landuse      = l.dominant_landuse,
    dominant_group        = l.dominant_group,
    keep                  = (l.area_wohnen_m2 + l.area_gewerbe_m2) >= {min_heated_area_m2},
    removal_reason        = CASE
        WHEN (l.area_wohnen_m2 + l.area_gewerbe_m2) >= {min_heated_area_m2} THEN NULL
        WHEN l.dominant_any IS NULL                                          THEN 'no_landuse'
        WHEN (l.area_wohnen_m2 + l.area_gewerbe_m2) > 0                      THEN 'heated_area_too_small'
        ELSE 'only_' || l.dominant_any
    END
FROM tmp_blk_lbl l
WHERE b.gemeindeschluessel = '{ags}'
  AND b.block_id = l.block_id;

-- ------------------------------------------------------------
-- Step 5: summary
-- ------------------------------------------------------------
INSERT INTO {output_schema}.summary (gemeindeschluessel, ord, metric, value)
SELECT '{ags}', ord, metric, value FROM (
    SELECT 20 AS ord, 'blocks_kept' AS metric,
           (SELECT COUNT(*) FROM {output_schema}.blocks WHERE gemeindeschluessel = '{ags}' AND keep)::numeric AS value
    UNION ALL SELECT 21, 'blocks_removed',
           (SELECT COUNT(*) FROM {output_schema}.blocks WHERE gemeindeschluessel = '{ags}' AND NOT keep)
    UNION ALL SELECT 22, 'blocks_kept_area_km2',
           (SELECT round(SUM(area_m2)::numeric / 1e6, 2) FROM {output_schema}.blocks WHERE gemeindeschluessel = '{ags}' AND keep)
    UNION ALL SELECT 23, 'heated_area_km2',
           (SELECT round(SUM(area_heated_m2)::numeric / 1e6, 2) FROM {output_schema}.blocks WHERE gemeindeschluessel = '{ags}' AND keep)
    UNION ALL SELECT 24, 'buildings_in_removed_blocks',
           (SELECT COALESCE(SUM(n_buildings), 0) FROM {output_schema}.blocks WHERE gemeindeschluessel = '{ags}' AND NOT keep)
) s;
