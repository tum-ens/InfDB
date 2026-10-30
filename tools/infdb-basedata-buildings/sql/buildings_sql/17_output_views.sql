-- ============================================================
-- Rounded output view (#137)
--
-- The buildings table keeps full calculation precision (RO-Heat and other
-- tools read it); consumers that show values (Lizmap, API, exports) read
-- buildings_rounded instead:
--   height                                        m    1 decimal
--   floor_area, residential/nonresidential area   m²   1 decimal
--
-- The transaction lock serializes parallel AGS workers.
-- ============================================================

DO $$
BEGIN
    PERFORM pg_advisory_xact_lock(99999989);

    CREATE OR REPLACE VIEW {output_schema}.buildings_rounded AS
    SELECT
        id,
        feature_id,
        objectid,
        ROUND(height::numeric, 1) AS height,
        ROUND(floor_area::numeric, 1) AS floor_area,
        floor_number,
        building_use,
        building_use_id,
        building_type,
        ROUND(residential_floor_area::numeric, 1) AS residential_floor_area,
        ROUND(nonresidential_floor_area::numeric, 1) AS nonresidential_floor_area,
        mix_rule,
        mix_exclusion_reason,
        occupants,
        households,
        construction_year,
        postcode,
        address_street_id,
        street,
        house_number,
        geom,
        centroid,
        gemeindeschluessel,
        changelog_id
    FROM {output_schema}.buildings;
END $$;
