-- Midpoints are the original CSV coordinates in LAEA (EPSG:3035).
-- Construct the square in metres BEFORE transforming to the configured DB CRS.
CREATE MATERIALIZED VIEW IF NOT EXISTS {view} AS
SELECT
    {columns},
    ST_Transform(
        ST_MakeEnvelope(
            {x_col} - {half_size}, {y_col} - {half_size},
            {x_col} + {half_size}, {y_col} + {half_size},
            3035
        ),
        {epsg}
    )::geometry(Polygon, {epsg}) AS geom
FROM {source}
WITH NO DATA;

CREATE INDEX IF NOT EXISTS {index} ON {view} USING GIST (geom);
REFRESH MATERIALIZED VIEW {view};
