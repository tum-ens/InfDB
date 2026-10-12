-- ============================================================
-- Assign `address_street_id` for buildings by matching their parsed address street
-- to nearby named road centerlines (ways) within a given municipality (AGS).
--
-- Goal:
-- - For each building in `{output_schema}.buildings` for a specific `{ags}`,
--   find the closest matching way (by street name) and write its id into
--   `address_street_id`.
--
-- Approach (high level):
-- 1) Build a temp table of candidate ways (names + geometry) restricted to the AGS area.
-- 2) Build a temp table of building street names parsed from CityDB addresses (restricted to AGS).
-- 3) Python generates comparison keys, then 01_a_match_building_address.sql performs the update.
--
-- Notes:
-- - Exact matches against `name` and `name_kurz` precede normalized fallback matches.
-- - Temporary input tables remain available for Python key generation and the matching script.
-- - Temporary tables are indexed to keep matching and spatial filtering fast.
-- ============================================================


-- ============================================================
-- Step 1: Collect candidate way names (roads) within the buffered AGS boundary
--
-- Purpose:
-- - Restrict the road/way dataset to the municipality defined by `{ags}` to reduce
--   join cardinality and improve performance.
--
-- Input:
-- - `{input_schema}.basemap_verkehrslinie` (ways / road centerlines)
-- - `{input_schema}.bkg_vg5000_gem` (municipality polygons, provides `ags` + `geom`)
--
-- Output:
-- - `temp_way_names` contains:
--   - `way_id`: unique id (cast to bigint to match `buildings.address_street_id`)
--   - `geom`: way geometry
--   - `name`, `name_kurz`: long/short street names used for matching
-- ============================================================
CREATE TEMP TABLE temp_way_names AS
SELECT
    v.ogc_fid::bigint AS way_id,  -- cast to bigint to match address_street_id column type
    v.geom,
    v.name,
    v.name_kurz
FROM {input_schema}.basemap_verkehrslinie v
JOIN {input_schema}.bkg_vg5000_gem g
    ON g.ags = '{ags}'                      -- restrict to the target municipality
    AND ST_Intersects(v.geom, ST_Transform(
          ST_Buffer(ST_Transform(g.geom, 3035), {boundary_buffer_m}), ST_SRID(g.geom)));

-- Performance indexes:
-- - B-tree indexes for fast equality matching on names and ID
-- - GiST index for spatial predicates / nearest-neighbor ordering
CREATE INDEX ON temp_way_names(name);
CREATE INDEX ON temp_way_names(name_kurz);
CREATE INDEX ON temp_way_names(way_id);
CREATE INDEX ON temp_way_names USING GIST (geom);


-- ============================================================
-- Step 2: Extract / normalize exported building street names
--
-- Purpose:
-- - Produce a per-building street-name field used to match to way names.
-- - Basedata joins exported street arrays with ', '; raw entries may also contain ';'.
--   Split both separators without looking up provider-local CityDB feature IDs.
--
-- Parsing logic:
-- - `unnest(string_to_array(replace(b.street, ';', ', '), ', '))` splits multiple street strings
-- - `trim(...)` removes leading/trailing whitespace
-- - Exported street names already have separate house numbers; preserve numeric street suffixes.
--
-- Scope restriction:
-- - Only buildings where `gemeindeschluessel = '{ags}'`
--
-- Output:
-- - `temp_building_addresses` contains:
--   - `building_id`: building PK from `{output_schema}.buildings`
--   - `geom`: building geometry (used for distance / nearest-way selection)
--   - `street`: parsed street string used for matching
-- ============================================================
CREATE TEMP TABLE temp_building_addresses AS
SELECT
    b.id AS building_id,
    b.geom,
    b.centroid,                                                               -- add centroid for distance calculations
    trim(individual_street) AS street
FROM {output_schema}.buildings b
CROSS JOIN LATERAL unnest(string_to_array(replace(b.street, ';', ', '), ', ')) AS individual_street
WHERE b.gemeindeschluessel = '{ags}';

CREATE INDEX ON temp_building_addresses(street);
CREATE INDEX ON temp_building_addresses USING GIST (geom);
CREATE INDEX ON temp_building_addresses USING GIST (centroid);              -- index centroid for spatial ops
