-- Run through 030_init-roles.sh as the existing PostgreSQL administrator.
\getenv fdw_user SERVICES_POSTGRES_FDW_USER
\getenv fdw_password SERVICES_POSTGRES_FDW_PASSWORD
\getenv tool_user SERVICES_POSTGRES_TOOL_USER
\getenv tool_password SERVICES_POSTGRES_TOOL_PASSWORD
\getenv tool_schemas SERVICES_POSTGRES_TOOL_SCHEMAS

BEGIN;
-- psql does not substitute variables inside DO bodies. Pass quoted literals
-- through transaction-local settings; do not print the password values.
SELECT set_config('infdb.fdw_user', :'fdw_user', true) IS NOT NULL AS fdw_user_set,
       set_config('infdb.fdw_password', :'fdw_password', true) IS NOT NULL AS fdw_password_set,
       set_config('infdb.tool_user', :'tool_user', true) IS NOT NULL AS tool_user_set,
       set_config('infdb.tool_password', :'tool_password', true) IS NOT NULL AS tool_password_set,
       set_config('infdb.tool_schemas', :'tool_schemas', true) IS NOT NULL AS tool_schemas_set
\gset

DO $$
DECLARE
    group_name text;
    login_name text;
    login_password text;
    schema_name text;
    creator_name text;
    tool_user text := current_setting('infdb.tool_user');
    fdw_user text := current_setting('infdb.fdw_user');
    tool_schemas text[] := ARRAY['opendata'];
    creators text[] := ARRAY[current_user::text, 'infdb_tool'];
    role_info record;
BEGIN
    -- Serialize repeated setup calls, including first-time role creation.
    PERFORM pg_advisory_xact_lock(166030);
    IF current_user IN ('infdb_fdw', 'infdb_tool') THEN
        RAISE EXCEPTION 'The administrator must not use a reserved group name';
    END IF;
    IF fdw_user <> '' AND fdw_user = tool_user THEN
        RAISE EXCEPTION 'FDW and tool login users must be different';
    END IF;

    FOREACH group_name IN ARRAY ARRAY['infdb_fdw', 'infdb_tool'] LOOP
        IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = group_name) THEN
            EXECUTE format('CREATE ROLE %I NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS',
                           group_name);
        END IF;
        SELECT * INTO role_info FROM pg_roles WHERE rolname = group_name;
        IF role_info.rolcanlogin OR role_info.rolsuper OR role_info.rolcreatedb
           OR role_info.rolcreaterole OR role_info.rolreplication OR role_info.rolbypassrls
           OR EXISTS (SELECT 1 FROM pg_auth_members WHERE member = role_info.oid) THEN
            RAISE EXCEPTION 'Reserved group % has incompatible attributes or memberships', group_name;
        END IF;

        IF group_name = 'infdb_fdw' THEN
            login_name := fdw_user;
            login_password := current_setting('infdb.fdw_password');
        ELSE
            login_name := tool_user;
            login_password := current_setting('infdb.tool_password');
        END IF;
        IF login_name = '' THEN
            IF login_password <> '' THEN
                RAISE EXCEPTION 'A password requires a login user for %', group_name;
            END IF;
            CONTINUE;
        END IF;
        IF login_password = '' THEN
            RAISE EXCEPTION 'A nonempty password is required for %', group_name;
        END IF;
        IF login_name = current_user OR login_name IN ('infdb_fdw', 'infdb_tool')
           OR login_name LIKE 'pg\_%' ESCAPE '\' OR octet_length(login_name) > 63 THEN
            RAISE EXCEPTION 'Invalid or reserved login user for %', group_name;
        END IF;

        IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = login_name) THEN
            EXECUTE format('CREATE ROLE %I LOGIN INHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS',
                           login_name);
            EXECUTE format('GRANT %I TO %I', group_name, login_name);
        ELSE
            -- Never repurpose the admin or an unrelated existing account.
            SELECT * INTO role_info FROM pg_roles WHERE rolname = login_name;
            IF NOT role_info.rolcanlogin OR NOT role_info.rolinherit OR role_info.rolsuper
               OR role_info.rolcreatedb OR role_info.rolcreaterole OR role_info.rolreplication
               OR role_info.rolbypassrls
               OR NOT EXISTS (SELECT 1 FROM pg_auth_members m JOIN pg_roles r ON r.oid = m.roleid
                              WHERE m.member = role_info.oid AND r.rolname = group_name
                                AND m.inherit_option AND NOT m.admin_option)
               OR EXISTS (SELECT 1 FROM pg_auth_members m JOIN pg_roles r ON r.oid = m.roleid
                          WHERE m.member = role_info.oid AND r.rolname <> group_name) THEN
                RAISE EXCEPTION 'Existing login % is not a compatible % account', login_name, group_name;
            END IF;
        END IF;
        EXECUTE format('ALTER ROLE %I PASSWORD %L', login_name, login_password);
    END LOOP;

    IF tool_user <> '' THEN
        creators := array_append(creators, tool_user);
    END IF;
    IF current_setting('infdb.tool_schemas') <> '' THEN
        FOREACH schema_name IN ARRAY string_to_array(current_setting('infdb.tool_schemas'), ',') LOOP
            schema_name := btrim(schema_name);
            -- Tool output schemas are an explicit allowlist, never system schemas.
            IF schema_name !~ '^[a-z_][a-z0-9_]*$' OR octet_length(schema_name) > 63
               OR schema_name IN ('public', 'information_schema', 'citydb', 'citydb_pkg')
               OR schema_name LIKE 'pg\_%' ESCAPE '\' THEN
                RAISE EXCEPTION 'Invalid or protected tool schema: %', schema_name;
            END IF;
            tool_schemas := array_append(tool_schemas, schema_name);
        END LOOP;
    END IF;

    EXECUTE format('GRANT CONNECT ON DATABASE %I TO infdb_fdw, infdb_tool', current_database());
    FOREACH schema_name IN ARRAY tool_schemas LOOP
        EXECUTE format('CREATE SCHEMA IF NOT EXISTS %I', schema_name);
        EXECUTE format('GRANT USAGE, CREATE ON SCHEMA %I TO infdb_tool', schema_name);
        EXECUTE format('GRANT SELECT, INSERT, UPDATE, DELETE, TRUNCATE, REFERENCES, TRIGGER
                        ON ALL TABLES IN SCHEMA %I TO infdb_tool', schema_name);
        EXECUTE format('GRANT USAGE, SELECT, UPDATE ON ALL SEQUENCES IN SCHEMA %I TO infdb_tool', schema_name);
        IF schema_name = 'opendata' THEN
            GRANT USAGE ON SCHEMA opendata TO infdb_fdw;
            GRANT SELECT ON ALL TABLES IN SCHEMA opendata TO infdb_fdw;
        END IF;
        -- Defaults belong to the actual object creator, not inherited groups.
        FOREACH creator_name IN ARRAY creators LOOP
            EXECUTE format('ALTER DEFAULT PRIVILEGES FOR ROLE %I IN SCHEMA %I
                            GRANT SELECT, INSERT, UPDATE, DELETE, TRUNCATE, REFERENCES, TRIGGER
                            ON TABLES TO infdb_tool', creator_name, schema_name);
            EXECUTE format('ALTER DEFAULT PRIVILEGES FOR ROLE %I IN SCHEMA %I
                            GRANT USAGE, SELECT, UPDATE ON SEQUENCES TO infdb_tool', creator_name, schema_name);
            IF schema_name = 'opendata' THEN
                EXECUTE format('ALTER DEFAULT PRIVILEGES FOR ROLE %I IN SCHEMA opendata
                                GRANT SELECT ON TABLES TO infdb_fdw', creator_name);
            END IF;
        END LOOP;
    END LOOP;

    -- Existing tools log in public; grant only that shared object, not all of public.
    -- Rerun setup after imports that recreate changelog and its sequence.
    IF to_regclass('public.changelog') IS NOT NULL THEN
        GRANT SELECT, INSERT, REFERENCES ON TABLE public.changelog TO infdb_tool;
        IF to_regclass('public.changelog_id_seq') IS NOT NULL THEN
            GRANT USAGE ON SEQUENCE public.changelog_id_seq TO infdb_tool;
        END IF;
    END IF;
END
$$;
COMMIT;
