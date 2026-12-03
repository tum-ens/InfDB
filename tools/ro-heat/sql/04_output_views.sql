-- ============================================================
-- Rounded output views (#137)
--
-- The tables keep full calculation precision; consumers that show values
-- (Lizmap, API, exports) read the *_rounded views instead:
--   areas                     m²     1 decimal
--   annual heat demand        kWh/a  0 decimals
--   EnTiSe demand             Wh/a   0 decimals
--   loads (pmax, load_max)    W      0 decimals
-- buildings_rc is not rounded: R and C are small model parameters whose
-- precision feeds later calculations.
--
-- Only views for tables of the configured method are created. The
-- transaction lock serializes parallel AGS workers.
-- ============================================================

DO $$
BEGIN
    PERFORM pg_advisory_xact_lock(99999987);

    CREATE OR REPLACE VIEW {output_schema}.buildings_refurbished_status_rounded AS
    SELECT
        building_objectid,
        ROUND(floor_area::numeric, 1) AS floor_area,
        floor_number,
        building_type,
        construction_year,
        ROUND(wall_area::numeric, 1) AS wall_area,
        ROUND(roof_area::numeric, 1) AS roof_area,
        ROUND(window_area::numeric, 1) AS window_area,
        outer_wall,
        rooftop,
        "window",
        changelog_id
    FROM {output_schema}.buildings_refurbished_status;

    IF to_regclass('{output_schema}.annual_heating_demand') IS NOT NULL THEN
        CREATE OR REPLACE VIEW {output_schema}.annual_heating_demand_rounded AS
        SELECT
            building_objectid,
            ROUND("heating:demand[kWh]"::numeric, 0) AS "heating:demand[kWh]",
            ROUND(pmax::numeric, 0) AS pmax,
            changelog_id
        FROM {output_schema}.annual_heating_demand;
    END IF;

    IF to_regclass('{output_schema}.entise_summary') IS NOT NULL THEN
        CREATE OR REPLACE VIEW {output_schema}.entise_summary_rounded AS
        SELECT
            building_objectid,
            ROUND("heating:demand[Wh]"::numeric, 0) AS "heating:demand[Wh]",
            ROUND("heating:load_max[W]"::numeric, 0) AS "heating:load_max[W]",
            ROUND("cooling:demand[Wh]"::numeric, 0) AS "cooling:demand[Wh]",
            ROUND("cooling:load_max[W]"::numeric, 0) AS "cooling:load_max[W]"
        FROM {output_schema}.entise_summary;
    END IF;
END $$;
