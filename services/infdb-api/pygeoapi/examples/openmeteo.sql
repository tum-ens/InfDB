-- Optional API views; run after the Open-Meteo import.
-- Prerequisite: (ts_metadata_id, time) is unique and neither column is NULL.
-- Adapt schema/metadata prefix if the importer uses different settings.

CREATE OR REPLACE VIEW opendata.openmeteo_observations AS
SELECT
    d.ts_metadata_id::text || '_' ||
        to_char(d.time AT TIME ZONE 'UTC', 'YYYYMMDDHH24MISSUS') AS id,
    d.ts_metadata_id,
    d.time,
    d.value,
    m.name,
    m.type,
    m.unit,
    m.geom::geometry(Point, 4326) AS geom
FROM opendata.openmeteo_ts_data d
JOIN opendata.openmeteo_ts_metadata m ON m.id = d.ts_metadata_id;

-- Relational alternative: no invented location, GeoJSON geometry is null.
CREATE OR REPLACE VIEW opendata.openmeteo_values AS
SELECT
    d.ts_metadata_id::text || '_' ||
        to_char(d.time AT TIME ZONE 'UTC', 'YYYYMMDDHH24MISSUS') AS id,
    d.ts_metadata_id,
    d.time,
    d.value,
    NULL::geometry(Point, 4326) AS geom
FROM opendata.openmeteo_ts_data d;
