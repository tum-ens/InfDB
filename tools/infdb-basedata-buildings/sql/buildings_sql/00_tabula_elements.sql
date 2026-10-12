-- Shared TABULA catalogue: no AGS filter and no conversion of raw TABULA units.
-- The transaction lock serializes parallel workers, including the existence check.
DO $$
BEGIN
    PERFORM pg_advisory_xact_lock(hashtext('{output_schema}.tabula_elements'));

    IF to_regclass('{output_schema}.tabula_elements') IS NULL THEN
        IF to_regclass('{input_schema}.tabula_type_elements') IS NULL
           OR to_regclass('{input_schema}.tabula_layers') IS NULL
           OR to_regclass('{input_schema}.tabula_materials') IS NULL THEN
            RAISE NOTICE 'TABULA sources missing; skipping central catalogue creation';
            RETURN;
        END IF;

        CREATE TABLE {output_schema}.tabula_elements AS
        SELECT regexp_replace(t.construction_data, '^.*_', '') AS building_type,
               t.element_name,
               t.construction_data,
               t.start_year,
               t.end_year,
               l.material_name,
               l.layer_index,
               l.thickness,
               m.thermal_conduc,
               m.heat_capac,
               m.density
        FROM {input_schema}.tabula_type_elements t
                 JOIN {input_schema}.tabula_layers l on l.element_id = t.element_id
                 JOIN {input_schema}.tabula_materials m on l.material_id = m.material_id
        WHERE t.element_name != 'Door';

        COMMENT ON COLUMN {output_schema}.tabula_elements.heat_capac IS
            'Raw TABULA specific heat capacity in kJ/(kg K); convert at the EUReCA adapter boundary.';
    END IF;
END $$;
