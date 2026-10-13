-- Summary: Calculates the number of households for residential buildings.
-- It derives this count from the estimated number of occupants and the average
-- household size from the corresponding grid cell. Empty buildings have no
-- households; absent or zero household size leaves an occupied building's
-- household estimate unknown rather than crashing or inventing a value.

-- Step 1: Create temp table linking buildings to avg household size grid
DROP TABLE IF EXISTS temp_building_hh_grid;
CREATE TEMP TABLE temp_building_hh_grid AS
SELECT b.id AS building_id,
       b.occupants,
       d.id as haushaltsgroesse_id,
       d.durchschnhhgroesse
FROM temp_buildings b
         JOIN temp_buildings_grid_100m d
             ON d.geom && b.geom AND
             ST_Contains(d.geom, ST_Centroid(b.geom))
WHERE b.occupants IS NOT NULL
  AND b.residential_floor_area > 0; -- already ensured by above clause

CREATE INDEX ON temp_building_hh_grid (building_id);

-- Step 2: Compute households per building
DROP TABLE IF EXISTS temp_building_households;
CREATE TEMP TABLE temp_building_households AS
SELECT building_id,
       CASE
           WHEN occupants = 0 THEN 0
           WHEN durchschnhhgroesse > 0 THEN GREATEST(ROUND(occupants / durchschnhhgroesse)::int, 1)
           ELSE NULL
       END AS estimated_households
FROM temp_building_hh_grid;

CREATE INDEX ON temp_building_households (building_id);

-- Step 3: Update original building table
UPDATE temp_buildings b
SET households = bh.estimated_households
FROM temp_building_households bh
WHERE b.id = bh.building_id;

-- The previous nearest-neighbour block calculated occupants rather than
-- households and never updated any building. Missing household-size evidence
-- remains NULL; assigning a nearest-cell estimate needs an explicit policy.

-- release memory
DROP TABLE IF EXISTS temp_building_hh_grid;
DROP TABLE IF EXISTS temp_building_households;

-- from 07_fill_occupants.sql
DROP TABLE IF EXISTS temp_cell_weights;
DROP TABLE IF EXISTS temp_building_occupants;
