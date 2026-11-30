-- ============================================================
-- Creates shared schema, table and indexes for parallel AGS processing
--
-- Purpose:
--   - Creates the global output table used by all AGS workers
--
-- Safety:
--   - pg_advisory_xact_lock() serializes all workers: a worker waits until
--     a concurrent initializer has committed, then sees its table
--   - The lock is released when this statement's transaction ends
--   - All statements are idempotent, so every worker can run them
-- ============================================================

DO $$
BEGIN
    PERFORM pg_advisory_xact_lock(99999996);

    CREATE SCHEMA IF NOT EXISTS {output_schema};

    -- Linear heat density per street segment
    CREATE TABLE IF NOT EXISTS {output_schema}.{output_table} (
        street_id TEXT PRIMARY KEY,
        geom GEOMETRY,
        total_heat_demand NUMERIC,
        street_length NUMERIC,
        linear_heat_density NUMERIC,
        gemeindeschluessel TEXT,
        changelog_id      BIGINT REFERENCES public.changelog(id) ON DELETE SET NULL
    );

    -- Spatial predicates and AGS scoped reads
    CREATE INDEX IF NOT EXISTS idx_{output_table}_geom
        ON {output_schema}.{output_table} USING GIST (geom);

    CREATE INDEX IF NOT EXISTS idx_{output_table}_gemeindeschluessel
        ON {output_schema}.{output_table} (gemeindeschluessel);
END $$;
