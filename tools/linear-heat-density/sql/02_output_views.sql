-- ============================================================
-- Rounded output view (#137)
--
-- The table keeps full calculation precision; consumers that show values
-- (Lizmap, API, exports) read {output_table}_rounded instead:
--   total_heat_demand   kWh/a       0 decimals
--   street_length       m           1 decimal
--   linear_heat_density_residential kWh/(m*a)   1 decimal
--   (also as linear_heat_density for existing readers, #138)
--
-- The transaction lock serializes parallel AGS workers, so concurrent
-- CREATE OR REPLACE VIEW statements cannot collide.
-- ============================================================

DO $$
BEGIN
    PERFORM pg_advisory_xact_lock(99999986);

    CREATE OR REPLACE VIEW {output_schema}.{output_table}_rounded AS
    SELECT
        street_id,
        geom,
        ROUND(total_heat_demand, 0) AS total_heat_demand,
        ROUND(street_length, 1) AS street_length,
        ROUND(linear_heat_density_residential, 1) AS linear_heat_density,
        gemeindeschluessel,
        changelog_id,
        -- appended last, so CREATE OR REPLACE VIEW also upgrades views from before #138
        ROUND(linear_heat_density_residential, 1) AS linear_heat_density_residential
    FROM {output_schema}.{output_table};
END $$;
