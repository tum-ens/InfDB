CREATE SCHEMA IF NOT EXISTS remote_compute;

CREATE TABLE IF NOT EXISTS remote_compute.capabilities (
    name text PRIMARY KEY,
    description text NOT NULL,
    stable boolean NOT NULL DEFAULT false
);

INSERT INTO remote_compute.capabilities (name, description, stable)
VALUES (
    'linear_profile_snapshot',
    'Read-only compact source-side snapshot for one AGS',
    false
)
ON CONFLICT (name) DO UPDATE
SET description = EXCLUDED.description,
    stable = EXCLUDED.stable;

CREATE OR REPLACE FUNCTION remote_compute.linear_profile_snapshot(p_ags text)
RETURNS jsonb
LANGUAGE plpgsql
STABLE
AS $$
DECLARE
    result jsonb := jsonb_build_object('ags', p_ags);
    relation_count bigint;
BEGIN
    IF to_regclass('basedata.buildings') IS NOT NULL THEN
        EXECUTE
            'SELECT count(*) FROM basedata.buildings '
            'WHERE gemeindeschluessel = $1'
        INTO relation_count
        USING p_ags;
        result := jsonb_set(result, '{building_count}', to_jsonb(relation_count), true);
    ELSE
        result := jsonb_set(result, '{building_count}', 'null'::jsonb, true);
    END IF;

    IF to_regclass('basedata.building_surface_area') IS NOT NULL THEN
        EXECUTE
            'SELECT count(*) FROM basedata.building_surface_area b '
            'JOIN basedata.buildings l '
            'ON l.objectid = b.building_objectid '
            'WHERE l.gemeindeschluessel = $1'
        INTO relation_count
        USING p_ags;
        result := jsonb_set(result, '{building_surface_count}', to_jsonb(relation_count), true);
    ELSE
        result := jsonb_set(result, '{building_surface_count}', 'null'::jsonb, true);
    END IF;

    IF to_regclass('ro_heat.annual_heating_demand') IS NOT NULL THEN
        EXECUTE 'SELECT count(*) FROM ro_heat.annual_heating_demand'
        INTO relation_count;
        result := jsonb_set(result, '{annual_heat_demand_count}', to_jsonb(relation_count), true);
    ELSE
        IF to_regclass('ro_heat_local.annual_heating_demand') IS NOT NULL THEN
            EXECUTE 'SELECT count(*) FROM ro_heat_local.annual_heating_demand'
            INTO relation_count;
            result := jsonb_set(result, '{annual_heat_demand_count}', to_jsonb(relation_count), true);
        ELSE
            IF to_regclass('ro_heat_fdw.annual_heating_demand') IS NOT NULL THEN
                EXECUTE 'SELECT count(*) FROM ro_heat_fdw.annual_heating_demand'
                INTO relation_count;
                result := jsonb_set(result, '{annual_heat_demand_count}', to_jsonb(relation_count), true);
            ELSE
                result := jsonb_set(result, '{annual_heat_demand_count}', 'null'::jsonb, true);
            END IF;
        END IF;
    END IF;

    IF to_regclass('linear_heat_density.linear_heat_density') IS NOT NULL THEN
        EXECUTE 'SELECT count(*) FROM linear_heat_density.linear_heat_density'
        INTO relation_count;
        result := jsonb_set(result, '{linear_density_count}', to_jsonb(relation_count), true);
    ELSE
        IF to_regclass('linear_heat_density_local.linear_heat_density') IS NOT NULL THEN
            EXECUTE 'SELECT count(*) FROM linear_heat_density_local.linear_heat_density'
            INTO relation_count;
            result := jsonb_set(result, '{linear_density_count}', to_jsonb(relation_count), true);
        ELSE
            IF to_regclass('linear_heat_density_fdw.linear_heat_density') IS NOT NULL THEN
                EXECUTE 'SELECT count(*) FROM linear_heat_density_fdw.linear_heat_density'
                INTO relation_count;
                result := jsonb_set(result, '{linear_density_count}', to_jsonb(relation_count), true);
            ELSE
                result := jsonb_set(result, '{linear_density_count}', 'null'::jsonb, true);
            END IF;
        END IF;
    END IF;

    RETURN result;
END;
$$;
