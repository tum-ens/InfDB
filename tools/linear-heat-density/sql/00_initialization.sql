-- ============================================================
-- Creates shared schema, table and indexes for parallel AGS processing
--
-- Purpose:
--   - Creates the global output table used by all AGS workers
--   - Upgrades tables from before #138: the result column is called
--     linear_heat_density_residential, because the default heat demand
--     input (RO-Heat/TABULA) only covers residential-model demand
--
-- Compatibility (#138):
--   - linear_heat_density stays readable as a generated column that mirrors
--     linear_heat_density_residential, so existing readers (Lizmap, API,
--     web-urbs, own SQL) keep working. It cannot be written.
--
-- Safety:
--   - pg_advisory_xact_lock() serializes all workers: a worker waits until
--     a concurrent initializer has committed, then sees its table
--   - The lock is released when this statement's transaction ends
--   - All statements are idempotent, so every worker can run them
-- ============================================================

DO $$
DECLARE
    has_legacy boolean;
    legacy_is_generated boolean;
    has_residential boolean;
    migrated boolean := false;
    reader oid;
BEGIN
    PERFORM pg_advisory_xact_lock(99999996);

    CREATE SCHEMA IF NOT EXISTS {output_schema};

    -- Linear heat density per street segment
    CREATE TABLE IF NOT EXISTS {output_schema}.{output_table} (
        street_id TEXT PRIMARY KEY,
        geom GEOMETRY,
        total_heat_demand NUMERIC,
        street_length NUMERIC,
        linear_heat_density_residential NUMERIC,
        gemeindeschluessel TEXT,
        changelog_id      BIGINT REFERENCES public.changelog(id) ON DELETE SET NULL
    );

    SELECT
        COALESCE(bool_or(column_name = 'linear_heat_density'), false),
        COALESCE(bool_or(column_name = 'linear_heat_density' AND is_generated = 'ALWAYS'), false),
        COALESCE(bool_or(column_name = 'linear_heat_density_residential'), false)
    INTO has_legacy, legacy_is_generated, has_residential
    FROM information_schema.columns
    WHERE table_schema = '{output_schema}' AND table_name = '{output_table}';

    IF has_legacy AND NOT legacy_is_generated AND has_residential THEN
        RAISE EXCEPTION '[Init] {output_schema}.{output_table} has both linear_heat_density and linear_heat_density_residential as data columns. Reconcile them before rerunning.';
    ELSIF has_legacy AND NOT legacy_is_generated THEN
        -- Table from before #138: the rename keeps values, indexes and dependent views
        ALTER TABLE {output_schema}.{output_table}
            RENAME COLUMN linear_heat_density TO linear_heat_density_residential;
        has_legacy := false;
        migrated := true;
    ELSIF NOT has_residential THEN
        RAISE EXCEPTION '[Init] {output_schema}.{output_table} has no linear_heat_density_residential column.';
    END IF;

    IF NOT has_legacy THEN
        ALTER TABLE {output_schema}.{output_table}
            ADD COLUMN linear_heat_density NUMERIC
            GENERATED ALWAYS AS (linear_heat_density_residential) STORED;
    END IF;

    IF migrated THEN
        -- Column grants moved with the rename; readers of the old name keep their access to the alias.
        FOR reader IN
            SELECT acl.grantee
            FROM pg_attribute att, aclexplode(att.attacl) acl
            WHERE att.attrelid = '{output_schema}.{output_table}'::regclass
              AND att.attname = 'linear_heat_density_residential'
              AND acl.privilege_type = 'SELECT'
        LOOP
            EXECUTE format('GRANT SELECT (linear_heat_density) ON {output_schema}.{output_table} TO %s',
                           CASE WHEN reader = 0 THEN 'PUBLIC' ELSE reader::regrole::text END);  -- regrole output is quoted
        END LOOP;
    END IF;

    COMMENT ON COLUMN {output_schema}.{output_table}.linear_heat_density_residential IS
        'Annual residential-model heat demand per street length [kWh/(m a)]. Demand outside the configured heat demand input (e.g. commercial, industrial) is not included.';
    COMMENT ON COLUMN {output_schema}.{output_table}.linear_heat_density IS
        'Deprecated read-only alias of linear_heat_density_residential (#138).';

    -- Spatial predicates and AGS scoped reads
    CREATE INDEX IF NOT EXISTS idx_{output_table}_geom
        ON {output_schema}.{output_table} USING GIST (geom);

    CREATE INDEX IF NOT EXISTS idx_{output_table}_gemeindeschluessel
        ON {output_schema}.{output_table} (gemeindeschluessel);
END $$;
