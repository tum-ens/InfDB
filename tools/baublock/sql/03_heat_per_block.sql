-- ============================================================
-- 03_heat_per_block.sql
-- Assigns the building heat demand (ro-heat) to the kept blocks and
-- computes the block indicators of WPG Anlage 2:
--   - each building is assigned by ONE point on its surface
--     (ST_PointOnSurface), so it belongs to exactly one block
--   - all buildings with a heat demand result are used
--     (residential and mixed use in the current ro-heat version)
--   - heat density in MWh/(ha a), denominator = heated land-use area
--     of the block (area_heated_m2), not the whole block area
--   - predominant building type (SFH/TH/MFH/AB) weighted by heat demand,
--     plus its share and the number of buildings per type
--
-- Input : blocks (files 01/02), buildings, heat demand table
-- Output: blocks_heat, debug_bld_no_block, summary (heat check)
-- Check : heat in blocks + heat outside blocks = total heat of the AGS
-- ============================================================

-- ------------------------------------------------------------
-- Step 1: buildings with heat demand and a representative point
-- ------------------------------------------------------------
DROP TABLE IF EXISTS tmp_bh;
CREATE TEMP TABLE tmp_bh AS
SELECT b.objectid::text AS objectid,
       b.building_type,
       h."{heat_value_column}"::float8 AS heat_kwh,
       CASE WHEN ST_GeometryType(b.geom) IN ('ST_Polygon', 'ST_MultiPolygon')
            THEN ST_PointOnSurface(ST_CollectionExtract(ST_MakeValid(ST_Transform(b.geom, {epsg})), 3))
            ELSE ST_Transform(b.centroid, {epsg}) END AS pt,
       ST_Transform(b.geom, {epsg}) AS geom
FROM {buildings_table} b
JOIN {heat_table} h ON h."{heat_id_column}"::text = b.objectid::text
WHERE b.gemeindeschluessel = '{ags}';

CREATE INDEX ON tmp_bh USING gist (pt);
ANALYZE tmp_bh;

-- ------------------------------------------------------------
-- Step 2: assign to kept blocks
-- ------------------------------------------------------------
DROP TABLE IF EXISTS tmp_bh_blk;
CREATE TEMP TABLE tmp_bh_blk AS
SELECT bh.objectid, bh.building_type, bh.heat_kwh, bl.block_id
FROM tmp_bh bh
JOIN {output_schema}.blocks bl
  ON bl.gemeindeschluessel = '{ags}'
 AND bl.keep
 AND ST_Within(bh.pt, bl.geom);

CREATE INDEX ON tmp_bh_blk (block_id);
ANALYZE tmp_bh_blk;

-- ------------------------------------------------------------
-- Step 3: aggregate per block
-- ------------------------------------------------------------
DROP TABLE IF EXISTS tmp_blk_agg;
CREATE TEMP TABLE tmp_blk_agg AS
SELECT block_id,
       COUNT(*)                                      AS n_buildings_heated,
       COUNT(*) FILTER (WHERE building_type = 'SFH') AS n_sfh,
       COUNT(*) FILTER (WHERE building_type = 'TH')  AS n_th,
       COUNT(*) FILTER (WHERE building_type = 'MFH') AS n_mfh,
       COUNT(*) FILTER (WHERE building_type = 'AB')  AS n_ab,
       SUM(heat_kwh) / 1000.0                        AS heat_mwh
FROM tmp_bh_blk
GROUP BY block_id;

-- Predominant building type weighted by heat demand, with its share
DROP TABLE IF EXISTS tmp_blk_dom;
CREATE TEMP TABLE tmp_blk_dom AS
WITH by_type AS (
    SELECT block_id, building_type, SUM(heat_kwh) AS heat_kwh
    FROM tmp_bh_blk
    WHERE building_type IS NOT NULL
    GROUP BY block_id, building_type
)
SELECT DISTINCT ON (t.block_id)
       t.block_id,
       t.building_type AS dominant_building_type,
       t.heat_kwh / NULLIF(SUM(t.heat_kwh) OVER (PARTITION BY t.block_id), 0) AS dominant_type_share
FROM by_type t
ORDER BY t.block_id, t.heat_kwh DESC, t.building_type;

INSERT INTO {output_schema}.blocks_heat
    (gemeindeschluessel, block_id, area_m2, area_heated_m2, dominant_landuse, dominant_group,
     n_buildings_heated, n_sfh, n_th, n_mfh, n_ab, heat_mwh, heat_density_mwh_ha,
     dominant_building_type, dominant_type_share, geom)
SELECT bl.gemeindeschluessel,
       bl.block_id,
       bl.area_m2,
       bl.area_heated_m2,
       bl.dominant_landuse,
       bl.dominant_group,
       COALESCE(a.n_buildings_heated, 0),
       COALESCE(a.n_sfh, 0),
       COALESCE(a.n_th, 0),
       COALESCE(a.n_mfh, 0),
       COALESCE(a.n_ab, 0),
       COALESCE(a.heat_mwh, 0),
       -- area_heated_m2 >= min_heated_area_m2 > 0 for kept blocks (file 02)
       COALESCE(a.heat_mwh, 0) / NULLIF(bl.area_heated_m2 / 10000.0, 0),
       d.dominant_building_type,
       d.dominant_type_share,
       bl.geom
FROM {output_schema}.blocks bl
LEFT JOIN tmp_blk_agg a USING (block_id)
LEFT JOIN tmp_blk_dom d USING (block_id)
WHERE bl.gemeindeschluessel = '{ags}'
  AND bl.keep;

-- ------------------------------------------------------------
-- Step 4: buildings with heat demand outside every kept block
-- ------------------------------------------------------------
INSERT INTO {output_schema}.debug_bld_no_block (gemeindeschluessel, objectid, building_type, heat_kwh, geom)
SELECT '{ags}', bh.objectid, bh.building_type, bh.heat_kwh, bh.geom
FROM tmp_bh bh
WHERE NOT EXISTS (SELECT 1 FROM tmp_bh_blk x WHERE x.objectid = bh.objectid);

-- ------------------------------------------------------------
-- Step 5: summary and heat balance check
-- ------------------------------------------------------------
INSERT INTO {output_schema}.summary (gemeindeschluessel, ord, metric, value)
SELECT '{ags}', ord, metric, value FROM (
    SELECT 30 AS ord, 'buildings_heated' AS metric, (SELECT COUNT(*) FROM tmp_bh)::numeric AS value
    UNION ALL SELECT 31, 'buildings_heated_in_blocks',  (SELECT COUNT(*) FROM tmp_bh_blk)
    UNION ALL SELECT 32, 'buildings_heated_outside',    (SELECT COUNT(*) FROM {output_schema}.debug_bld_no_block WHERE gemeindeschluessel = '{ags}')
    UNION ALL SELECT 33, 'heat_total_gwh',              (SELECT round(SUM(heat_kwh)::numeric / 1e6, 1) FROM tmp_bh)
    UNION ALL SELECT 34, 'heat_in_blocks_gwh',          (SELECT round(SUM(heat_mwh)::numeric / 1e3, 1) FROM {output_schema}.blocks_heat WHERE gemeindeschluessel = '{ags}')
    UNION ALL SELECT 35, 'heat_outside_gwh',            (SELECT round(COALESCE(SUM(heat_kwh), 0)::numeric / 1e6, 1) FROM {output_schema}.debug_bld_no_block WHERE gemeindeschluessel = '{ags}')
) s;
