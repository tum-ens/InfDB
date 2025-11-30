-- Create building to grid cell mapping
CREATE TABLE IF NOT EXISTS basedata.bld2grid (
	objectid text NULL,
	id text NULL,
	resolution_meters int4 NULL
);

-- Find nearest time series for each building
CREATE TABLE IF NOT EXISTS basedata.bld2ts
(
	bld_objectid text NULL,
	ts_metadata_id int4 NULL,
	ts_metadata_name text NULL,
	dist float8 NULL,
	geom public.geometry NULL
);

-- Add geometry column for visualization
ALTER TABLE basedata.bld2ts
    ADD COLUMN IF NOT EXISTS geom geometry;