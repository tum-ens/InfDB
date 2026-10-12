-- Create/upgrade the shared result table before parallel AGS calculations.
-- The transaction-scoped advisory lock also serializes the legacy column
-- migration. Other workers wait for completion; rollback releases the lock.
DO $$
DECLARE
    lock_key bigint := 99999996;
    has_legacy_column boolean;
    has_residential_column boolean;
BEGIN
    PERFORM pg_advisory_xact_lock(lock_key);
    CREATE SCHEMA IF NOT EXISTS {output_schema};

    CREATE TABLE IF NOT EXISTS {output_schema}.{output_table} (
        street_id TEXT PRIMARY KEY,
        geom GEOMETRY,
        total_heat_demand NUMERIC,
        street_length NUMERIC,
        linear_heat_density_residential NUMERIC,
        gemeindeschluessel TEXT,
        changelog_id BIGINT REFERENCES public.changelog(id) ON DELETE SET NULL
    );

    SELECT EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_schema = '{output_schema}' AND table_name = '{output_table}'
          AND column_name = 'linear_heat_density'
    ), EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_schema = '{output_schema}' AND table_name = '{output_table}'
          AND column_name = 'linear_heat_density_residential'
    ) INTO has_legacy_column, has_residential_column;

    IF has_legacy_column AND has_residential_column THEN
        RAISE EXCEPTION '[Init] {output_schema}.{output_table} contains both linear_heat_density and linear_heat_density_residential. Reconcile the columns before continuing.';
    ELSIF has_legacy_column THEN
        -- Rename preserves existing values and PostgreSQL-tracked dependencies.
        ALTER TABLE {output_schema}.{output_table}
            RENAME COLUMN linear_heat_density TO linear_heat_density_residential;
    ELSIF NOT has_residential_column THEN
        RAISE EXCEPTION '[Init] {output_schema}.{output_table} has no residential heat density column.';
    END IF;

    COMMENT ON COLUMN {output_schema}.{output_table}.linear_heat_density_residential IS
        'Annual residential-model heat demand per street length [kWh/(m a)]. Default source: RO-Heat. Demand outside this model is not included.';
    COMMENT ON COLUMN {output_schema}.{output_table}.total_heat_demand IS
        'Annual heat demand from the configured residential-model input [kWh/a].';

    CREATE INDEX IF NOT EXISTS idx_{output_table}_geom
        ON {output_schema}.{output_table} USING GIST (geom);
    CREATE INDEX IF NOT EXISTS idx_{output_table}_gemeindeschluessel
        ON {output_schema}.{output_table} (gemeindeschluessel);
END $$;
