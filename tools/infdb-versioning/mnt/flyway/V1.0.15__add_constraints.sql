ALTER TABLE basedata.buildings
    ALTER COLUMN objectid SET NOT NULL;

ALTER TABLE basedata.buildings
    ALTER COLUMN building_use SET NOT NULL;

ALTER TABLE basedata.buildings
    ALTER COLUMN building_use_id SET NOT NULL;

-- ALTER TABLE basedata.buildings ALTER COLUMN height SET NOT NULL;
-- ALTER TABLE basedata.buildings ALTER COLUMN geom SET NOT NULL;
-- ALTER TABLE basedata.buildings ALTER COLUMN floor_area SET NOT NULL;
-- ALTER TABLE basedata.buildings ALTER COLUMN floor_number SET NOT NULL;
-- ALTER TABLE basedata.buildings ALTER COLUMN postcode SET NOT NULL;


-- only add constraints if all constraints are missing. Otherwise
DO
$$
    DECLARE
        constraint_count         INT;
        total_constraints INT := 6;
    BEGIN
        -- Count how many of the indexes exist
        SELECT COUNT(*)
        INTO constraint_count
        FROM pg_constraint c
        JOIN pg_class t ON c.conrelid = t.oid
        WHERE t.relname = 'buildings'
          AND t.relnamespace = 'basedata'::regnamespace
          AND c.conname IN (
                            'objectid_unique',
                            'building_use_check',
                            'occupants_check',
                            'households_check',
                            'construction_year_check',
                            'building_type_check'
            );

        -- Execute this section only if none of them exist
        IF constraint_count = 0 THEN
            ALTER TABLE basedata.buildings
                ADD CONSTRAINT objectid_unique UNIQUE (objectid);


            ALTER TABLE basedata.buildings
                ADD CONSTRAINT building_use_check CHECK (building_use IN
                                                         ('Residential', 'Industrial', 'Commercial', 'Public',
                                                          'Transformer'));

            ALTER TABLE basedata.buildings
                ADD CONSTRAINT occupants_check CHECK (occupants >= 0);

            ALTER TABLE basedata.buildings
                ADD CONSTRAINT households_check CHECK (households >= 0);

            ALTER TABLE basedata.buildings
                ADD CONSTRAINT construction_year_check CHECK (construction_year IN
                                                              ('-1919', '1919-1948', '1949-1978', '1979-1990',
                                                               '1991-2000',
                                                               '2001-2010', '2011-2019', '2020-'));

            ALTER TABLE basedata.buildings
                ADD CONSTRAINT building_type_check CHECK (building_type IN
                                                          ('AB', 'MFH', 'TH', 'SFH'));

            -- ALTER TABLE basedata.buildings ADD CONSTRAINT height_check CHECK (height > 0);
            -- ALTER TABLE basedata.buildings ADD CONSTRAINT floor_area_check CHECK (floor_area > 0);
            -- ALTER TABLE basedata.buildings ADD CONSTRAINT floor_number_check CHECK (floor_number > 0);

        ELSEIF constraint_count < total_constraints THEN

            RAISE EXCEPTION 'Some, but not all, constraints/indexes already exist on basedata.buildings. constraint_count: % of total_constraints: %', constraint_count, total_constraints;
        ELSE
            RAISE NOTICE 'All indexes exist. Skipping creation.';
        END IF;
    END;
$$;
