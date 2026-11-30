-- Optional logins for FDW consumers and tools (#166). Run by 030_init-roles.sh as the
-- administrator (SERVICES_POSTGRES_USER), whose own rights stay unchanged.
--   FDW login:  read-only access to opendata, citydb/citydb_pkg (when present), and
--               optional read-only schemas in SERVICES_POSTGRES_FDW_SCHEMAS
--   tool login: reads opendata and citydb/citydb_pkg (when present), creates its own
--               output schemas, reads and writes SERVICES_POSTGRES_TOOL_SCHEMAS, and
--               logs to public.changelog
-- Repeatable: rerun after changing .env or after the first import creates public.changelog.
\set QUIET on
\set fdw_user ''
\set fdw_password ''
\set fdw_schemas ''
\set tool_user ''
\set tool_password ''
\set tool_schemas ''
\getenv fdw_user SERVICES_POSTGRES_FDW_USER
\getenv fdw_password SERVICES_POSTGRES_FDW_PASSWORD
\getenv fdw_schemas SERVICES_POSTGRES_FDW_SCHEMAS
\getenv tool_user SERVICES_POSTGRES_TOOL_USER
\getenv tool_password SERVICES_POSTGRES_TOOL_PASSWORD
\getenv tool_schemas SERVICES_POSTGRES_TOOL_SCHEMAS

BEGIN;
-- psql does not substitute variables inside DO bodies; pass them as transaction-local settings.
SELECT set_config('infdb.fdw_user', :'fdw_user', true),
       set_config('infdb.fdw_password', :'fdw_password', true),
       set_config('infdb.fdw_schemas', :'fdw_schemas', true),
       set_config('infdb.tool_user', :'tool_user', true),
       set_config('infdb.tool_password', :'tool_password', true),
       set_config('infdb.tool_schemas', :'tool_schemas', true)
\g /dev/null

DO $$
DECLARE
    fdw_user text := current_setting('infdb.fdw_user');
    tool_user text := current_setting('infdb.tool_user');
    login_name text;
    login_password text;
    schema_name text;
    protected_schema text;
    schema_owner text;
    changelog_seq text;
BEGIN
    PERFORM pg_advisory_xact_lock(99999166);

    IF fdw_user <> '' AND fdw_user = tool_user THEN
        RAISE EXCEPTION 'FDW and tool login must be different roles';
    END IF;

    FOR login_name, login_password IN
        VALUES (fdw_user, current_setting('infdb.fdw_password')),
               (tool_user, current_setting('infdb.tool_password'))
    LOOP
        CONTINUE WHEN login_name = '';
        IF login_password = '' THEN
            RAISE EXCEPTION 'Set a password for database login %', login_name;
        END IF;
        IF login_name = current_user THEN
            RAISE EXCEPTION 'Database login % is the administrator; choose another name', login_name;
        END IF;
        IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = login_name) THEN
            EXECUTE format('CREATE ROLE %I LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS',
                           login_name);
        ELSIF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = login_name
                      AND (rolsuper OR rolcreatedb OR rolcreaterole OR rolreplication OR rolbypassrls)) THEN
            RAISE EXCEPTION 'Existing role % has elevated rights and is left unchanged', login_name;
        ELSIF EXISTS (SELECT 1 FROM pg_auth_members m JOIN pg_roles r ON r.oid = m.member
                      WHERE r.rolname = login_name) THEN
            -- A membership could grant SET ROLE to the administrator or other powerful roles.
            RAISE EXCEPTION 'Existing role % is a member of other roles and is left unchanged', login_name;
        END IF;
        EXECUTE format('ALTER ROLE %I LOGIN PASSWORD %L', login_name, login_password);
        EXECUTE format('GRANT CONNECT ON DATABASE %I TO %I', current_database(), login_name);
    END LOOP;

    CREATE SCHEMA IF NOT EXISTS opendata;

    IF fdw_user <> '' THEN
        EXECUTE format('REVOKE CREATE ON DATABASE %I FROM %I', current_database(), fdw_user);
        EXECUTE format('GRANT USAGE ON SCHEMA opendata TO %I', fdw_user);
        EXECUTE format('GRANT SELECT ON ALL TABLES IN SCHEMA opendata TO %I', fdw_user);
        EXECUTE format('ALTER DEFAULT PRIVILEGES IN SCHEMA opendata GRANT SELECT ON TABLES TO %I', fdw_user);
        IF to_regnamespace('citydb') IS NOT NULL THEN
            EXECUTE format('GRANT USAGE ON SCHEMA citydb TO %I', fdw_user);
            EXECUTE format('GRANT SELECT ON ALL TABLES IN SCHEMA citydb TO %I', fdw_user);
            EXECUTE format('ALTER DEFAULT PRIVILEGES IN SCHEMA citydb GRANT SELECT ON TABLES TO %I', fdw_user);
        END IF;
        IF to_regnamespace('citydb_pkg') IS NOT NULL THEN
            EXECUTE format('GRANT USAGE ON SCHEMA citydb_pkg TO %I', fdw_user);
            EXECUTE format('GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA citydb_pkg TO %I', fdw_user);
        END IF;

        FOREACH schema_name IN ARRAY string_to_array(current_setting('infdb.fdw_schemas'), ',') LOOP
            schema_name := btrim(schema_name, E' \t\r\n');
            CONTINUE WHEN schema_name = '';
            IF strpos(schema_name, '"') > 0
               OR schema_name IN ('public', 'information_schema', current_user, 'postgres', fdw_user)
               OR (tool_user <> '' AND schema_name = tool_user)
               OR schema_name LIKE 'pg\_%' THEN
                RAISE EXCEPTION 'Schema % cannot be an FDW schema', schema_name;
            END IF;
            EXECUTE format('CREATE SCHEMA IF NOT EXISTS %I', schema_name);
            EXECUTE format('GRANT USAGE ON SCHEMA %I TO %I', schema_name, fdw_user);
            EXECUTE format('GRANT SELECT ON ALL TABLES IN SCHEMA %I TO %I', schema_name, fdw_user);
            EXECUTE format('ALTER DEFAULT PRIVILEGES IN SCHEMA %I GRANT SELECT ON TABLES TO %I',
                           schema_name, fdw_user);
            IF tool_user <> '' THEN
                EXECUTE format('ALTER DEFAULT PRIVILEGES FOR ROLE %I IN SCHEMA %I GRANT SELECT ON TABLES TO %I',
                               tool_user, schema_name, fdw_user);
            END IF;
        END LOOP;
    END IF;

    IF tool_user <> '' THEN
        -- Pre-create the administrator's and FDW role's "$user" schema(s) before granting CREATE ON DATABASE
        -- so the tool role cannot claim them to shadow public objects via search_path (CVE-2018-1058).
        EXECUTE format('CREATE SCHEMA IF NOT EXISTS %I AUTHORIZATION %I', current_user, current_user);
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'postgres') THEN
            EXECUTE 'CREATE SCHEMA IF NOT EXISTS postgres AUTHORIZATION postgres';
        END IF;
        IF fdw_user <> '' THEN
            EXECUTE format('CREATE SCHEMA IF NOT EXISTS %I AUTHORIZATION %I', fdw_user, current_user);
        END IF;
        -- Verify existing protected "$user" schemas are not owned by or writable by tool_user on upgrades.
        FOREACH protected_schema IN ARRAY ARRAY[current_user, 'postgres', fdw_user] LOOP
            CONTINUE WHEN protected_schema = '' OR to_regnamespace(format('%I', protected_schema)) IS NULL;
            SELECT pg_get_userbyid(nspowner) INTO schema_owner
            FROM pg_namespace
            WHERE nspname = protected_schema;
            IF schema_owner NOT IN (current_user, 'postgres') THEN
                RAISE EXCEPTION 'Protected schema % is owned by untrusted role %', protected_schema, schema_owner;
            END IF;
            EXECUTE format('REVOKE CREATE ON SCHEMA %I FROM %I', protected_schema, tool_user);
        END LOOP;
        -- Tools run CREATE SCHEMA IF NOT EXISTS for their outputs and own what they create.
        EXECUTE format('GRANT CREATE ON DATABASE %I TO %I', current_database(), tool_user);
        EXECUTE format('GRANT USAGE ON SCHEMA opendata TO %I', tool_user);
        EXECUTE format('GRANT SELECT ON ALL TABLES IN SCHEMA opendata TO %I', tool_user);
        EXECUTE format('ALTER DEFAULT PRIVILEGES IN SCHEMA opendata GRANT SELECT ON TABLES TO %I', tool_user);
        IF to_regnamespace('citydb') IS NOT NULL THEN
            EXECUTE format('GRANT USAGE ON SCHEMA citydb TO %I', tool_user);
            EXECUTE format('GRANT SELECT ON ALL TABLES IN SCHEMA citydb TO %I', tool_user);
            EXECUTE format('ALTER DEFAULT PRIVILEGES IN SCHEMA citydb GRANT SELECT ON TABLES TO %I', tool_user);
        END IF;
        IF to_regnamespace('citydb_pkg') IS NOT NULL THEN
            EXECUTE format('GRANT USAGE ON SCHEMA citydb_pkg TO %I', tool_user);
            EXECUTE format('GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA citydb_pkg TO %I', tool_user);
        END IF;

        FOREACH schema_name IN ARRAY string_to_array(current_setting('infdb.tool_schemas'), ',') LOOP
            schema_name := btrim(schema_name, E' \t\r\n');
            CONTINUE WHEN schema_name = '';
            IF strpos(schema_name, '"') > 0
               OR schema_name IN ('opendata', 'public', 'citydb', 'citydb_pkg', 'information_schema', current_user, 'postgres')
               OR (fdw_user <> '' AND schema_name = fdw_user)
               OR schema_name LIKE 'pg\_%' THEN
                RAISE EXCEPTION 'Schema % cannot be a tool schema', schema_name;
            END IF;
            EXECUTE format('CREATE SCHEMA IF NOT EXISTS %I', schema_name);
            EXECUTE format('GRANT USAGE, CREATE ON SCHEMA %I TO %I', schema_name, tool_user);
            EXECUTE format('GRANT SELECT, INSERT, UPDATE, DELETE, TRUNCATE, REFERENCES '
                           'ON ALL TABLES IN SCHEMA %I TO %I', schema_name, tool_user);
            EXECUTE format('GRANT USAGE, SELECT, UPDATE ON ALL SEQUENCES IN SCHEMA %I TO %I', schema_name, tool_user);
            EXECUTE format('ALTER DEFAULT PRIVILEGES IN SCHEMA %I GRANT SELECT, INSERT, UPDATE, DELETE, TRUNCATE, '
                           'REFERENCES ON TABLES TO %I', schema_name, tool_user);
            EXECUTE format('ALTER DEFAULT PRIVILEGES IN SCHEMA %I GRANT USAGE, SELECT, UPDATE ON SEQUENCES TO %I',
                           schema_name, tool_user);
        END LOOP;

        -- Tools log their runs with public.fn_begin_changelog().
        IF to_regclass('public.changelog') IS NOT NULL THEN
            EXECUTE format('GRANT SELECT, INSERT, REFERENCES ON public.changelog TO %I', tool_user);
            changelog_seq := pg_get_serial_sequence('public.changelog', 'id');
            IF changelog_seq IS NOT NULL THEN
                EXECUTE format('GRANT USAGE ON SEQUENCE %s TO %I', changelog_seq, tool_user);
            END IF;
        END IF;
    END IF;
END
$$;
COMMIT;
