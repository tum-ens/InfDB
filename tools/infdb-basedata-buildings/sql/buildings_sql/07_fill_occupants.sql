-- Redistribute each known census cell population over its residential volume.
-- Residential and Mixed use the residential share of the building volume.
-- Largest-remainder rounding preserves the integer census total per cell.
-- Zero population stays zero; missing population or unusable volume stays
-- unassigned. Borrowing a neighbour's population would count residents twice.

DROP TABLE IF EXISTS temp_building_weights;
CREATE TEMP TABLE temp_building_weights AS
SELECT b.id AS building_id,
       b.objectid,
       b.height * b.floor_area
         * (b.residential_floor_area / NULLIF(b.floor_area * b.floor_number, 0)) AS weight,
       g.id AS bevoelkerungszahl_id,
       g.einwohner
FROM temp_buildings b
JOIN temp_buildings_grid_100m g
  ON b.centroid && g.geom AND ST_Contains(g.geom, b.centroid)
WHERE b.residential_floor_area > 0
  AND b.floor_area > 0 AND b.floor_number > 0 AND b.height > 0
  AND g.einwohner >= 0;

CREATE INDEX ON temp_building_weights (bevoelkerungszahl_id);

DROP TABLE IF EXISTS temp_cell_weights;
CREATE TEMP TABLE temp_cell_weights AS
SELECT bevoelkerungszahl_id, SUM(weight::numeric) AS total_weight
FROM temp_building_weights
GROUP BY bevoelkerungszahl_id;

CREATE INDEX ON temp_cell_weights (bevoelkerungszahl_id);

DROP TABLE IF EXISTS temp_building_occupants;
CREATE TEMP TABLE temp_building_occupants AS
WITH exact_shares AS (
    SELECT bw.*,
           cw.total_weight,
           bw.weight::numeric / cw.total_weight * bw.einwohner AS exact_occupants
    FROM temp_building_weights bw
    JOIN temp_cell_weights cw USING (bevoelkerungszahl_id)
    WHERE cw.total_weight > 0
), ranked AS (
    SELECT e.*,
           FLOOR(exact_occupants)::int AS base_occupants,
           SUM(FLOOR(exact_occupants)::int) OVER (PARTITION BY bevoelkerungszahl_id) AS base_total,
           ROW_NUMBER() OVER (
               PARTITION BY bevoelkerungszahl_id
               ORDER BY exact_occupants - FLOOR(exact_occupants) DESC, objectid, building_id
           ) AS remainder_rank
    FROM exact_shares e
)
SELECT building_id, weight, bevoelkerungszahl_id, einwohner, total_weight,
       base_occupants + CASE WHEN remainder_rank <= einwohner - base_total THEN 1 ELSE 0 END AS assigned_occupants
FROM ranked;

CREATE INDEX ON temp_building_occupants (building_id);

UPDATE temp_buildings b
SET occupants = bo.assigned_occupants
FROM temp_building_occupants bo
WHERE b.id = bo.building_id;

-- Keep an inspectable per-cell balance in the current AGS session. Cells
-- without eligible residential volume are reported, never filled by guessing.
DROP TABLE IF EXISTS temp_building_population_balance;
CREATE TEMP TABLE temp_building_population_balance AS
SELECT g.id AS grid_id,
       g.einwohner AS census_occupants,
       COALESCE(SUM(bo.assigned_occupants), 0) AS assigned_occupants,
       COUNT(bo.building_id) AS residential_candidates,
       CASE
           WHEN g.einwohner IS NULL OR g.einwohner < 0 THEN 'missing_population'
           WHEN g.einwohner > 0 AND COUNT(bo.building_id) = 0 THEN 'no_eligible_residential_area'
           WHEN COALESCE(SUM(bo.assigned_occupants), 0) = g.einwohner THEN 'balanced'
           ELSE 'mismatch'
       END AS status
FROM temp_buildings_grid_100m g
LEFT JOIN temp_building_occupants bo ON bo.bevoelkerungszahl_id = g.id
GROUP BY g.id, g.einwohner;

DO $$
DECLARE
    unresolved_cells bigint;
    unresolved_population bigint;
BEGIN
    IF EXISTS (SELECT 1 FROM temp_building_population_balance WHERE status = 'mismatch') THEN
        RAISE EXCEPTION '[Occupants] Census population balance failed';
    END IF;
    SELECT COUNT(*), COALESCE(SUM(census_occupants), 0)
      INTO unresolved_cells, unresolved_population
    FROM temp_building_population_balance
    WHERE status = 'no_eligible_residential_area';
    RAISE NOTICE '[Occupants] % cells / % residents without eligible residential area',
                 unresolved_cells, unresolved_population;
END $$;

DROP TABLE IF EXISTS temp_building_weights;
-- The two allocation tables are released by 08_fill_households.sql.
