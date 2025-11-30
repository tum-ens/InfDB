-- Fill id, objectid and building use columns

-- calculate hash of source data see if there is any change compared to last run
DO $$
DECLARE
    v_current_data_hash TEXT;
    v_stored_data_hash TEXT;
BEGIN

    -- Step 1: Calculate the current hash of the data in the source table

    SELECT md5(
            string_agg(
                COALESCE(b.id::text, '') || '' ||
                COALESCE(b.feature_id::text, '') || '' ||
                COALESCE(b.objectid::text, '') || '' ||
                COALESCE(b.building_function_code, '') || '' ||
                COALESCE(b.street, '') || '' ||
                COALESCE(b.house_number, ''),
                '|'
            )
    ) INTO v_current_data_hash
    FROM {input_schema}.buildings_lod2 b
    WHERE b.building_function_code LIKE '31001_%'
      AND b.building_function_code <> '31001_2463'
      AND b.building_function_code <> '31001_2513';


    -- Step 2: Get the stored hash from the metadata table

    SELECT data_hash
    FROM infdb_metadata.data_hash
    WHERE table_name = 'buildings_lod2'
    INTO v_stored_data_hash;

     -- If no data_hash is found, we use '' (empty string)
    IF v_stored_data_hash IS NULL THEN
        v_stored_data_hash := '';
    END IF;

    -- Step 4: Compare hashes
    IF v_current_data_hash != v_stored_data_hash THEN

        -- The data has changed, so proceed with the insert/update logic
        INSERT INTO {output_schema}.buildings (
            id, feature_id, objectid, building_use, building_use_id, street, house_number
        )
        SELECT
            b.id,
            b.feature_id,
            b.objectid,
            {output_schema}.classify_building_use(b.building_function_code) AS building_use,
            b.building_function_code AS building_use_id,
            b.street,
            b.house_number
        FROM {input_schema}.buildings_lod2 b
        WHERE b.building_function_code LIKE '31001_%'  -- Only allow buildings
            AND b.building_function_code <> '31001_2463' -- Exclude garages
            AND b.building_function_code <> '31001_2513' -- Exclude water containers
        ORDER BY b.id
        ON CONFLICT (objectid)
        DO UPDATE
            SET
                id = EXCLUDED.id,
                feature_id = EXCLUDED.feature_id,
                building_use = EXCLUDED.building_use,
                building_use_id = EXCLUDED.building_use_id,
                street = EXCLUDED.street,
                house_number = EXCLUDED.house_number;

        -- Step 5: Update the hash in the metadata table since the data has changed
        INSERT INTO infdb_metadata.data_hash(table_name, data_hash, last_updated)
        VALUES ('buildings_lod2', v_current_data_hash, CURRENT_TIMESTAMP)
        ON CONFLICT (table_name)
        DO UPDATE SET data_hash = excluded.data_hash, last_updated = CURRENT_TIMESTAMP;
    ELSE
        -- The data has not changed, so do nothing
        RAISE NOTICE 'No changes detected, skipping data update.';
    END IF;

END $$;
