-- Optional logins for FDW consumers and tools (#166). Run by 030_init-roles.sh as the
-- administrator (SERVICES_POSTGRES_USER), whose own rights stay unchanged.
--   FDW login:  read-only access to opendata, citydb/citydb_pkg (when present), and
--               optional read-only schemas in SERVICES_POSTGRES_FDW_SCHEMAS
--   tool login: reads opendata and citydb/citydb_pkg (when present), creates its own
--               output schemas, reads and writes SERVICES_POSTGRES_TOOL_SCHEMAS, and
--               logs to public.changelog
-- Repeatable: rerun after changing .env or upgrading an existing database.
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

-- Disable statement, duration, transaction-sampling, and error-statement logging on this
-- session before opening the credential transaction so passwords never reach PostgreSQL logs.
-- With ON_ERROR_STOP=1, failing to establish suppression aborts before sending credentials.
SET log_statement = 'none';
SET log_min_error_statement = 'panic';
SET log_min_duration_statement = -1;
SET log_min_duration_sample = -1;
SET log_transaction_sample_rate = 0;

BEGIN;
SET LOCAL log_statement = 'none';
SET LOCAL log_min_error_statement = 'panic';
SET LOCAL log_min_duration_statement = -1;
SET LOCAL log_min_duration_sample = -1;
SET LOCAL log_transaction_sample_rate = 0;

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
    writable_rel text;
    pgrouting_schema text;
    tool_schema_list text[] := ARRAY[]::text[];
    raw_tool_schema text;
BEGIN
    PERFORM pg_advisory_xact_lock(99999166);

    IF fdw_user <> '' AND fdw_user = tool_user THEN
        RAISE EXCEPTION 'FDW and tool login must be different roles';
    END IF;
    IF fdw_user = 'infdb_changelog_owner' OR tool_user = 'infdb_changelog_owner' THEN
        RAISE EXCEPTION 'Role name infdb_changelog_owner is reserved for internal changelog ownership';
    END IF;

    -- Parse and validate configured tool schemas up front so FDW schema creation knows
    -- which schemas are shared with tool_user.
    FOREACH raw_tool_schema IN ARRAY string_to_array(current_setting('infdb.tool_schemas'), ',') LOOP
        raw_tool_schema := btrim(raw_tool_schema, E' \t\r\n');
        CONTINUE WHEN raw_tool_schema = '';
        tool_schema_list := array_append(tool_schema_list, raw_tool_schema);
    END LOOP;

    -- Ensure pgRouting is installed in public (not citydb, which 3DCityDB prepends to search_path)
    -- when available on this server so non-superuser tool_user can run basedata-buildings.
    SELECT n.nspname INTO pgrouting_schema
    FROM pg_extension e
    JOIN pg_namespace n ON n.oid = e.extnamespace
    WHERE e.extname = 'pgrouting';
    IF pgrouting_schema IS NULL THEN
        BEGIN
            CREATE EXTENSION IF NOT EXISTS pgrouting SCHEMA public CASCADE;
        EXCEPTION WHEN undefined_file OR feature_not_supported THEN
            NULL;
        END;
    ELSIF pgrouting_schema <> 'public' THEN
        BEGIN
            EXECUTE 'ALTER EXTENSION pgrouting SET SCHEMA public';
        EXCEPTION WHEN feature_not_supported THEN
            RAISE EXCEPTION
                'Extension pgrouting is installed in schema % instead of public and cannot be relocated automatically; reinstall it in public (DROP EXTENSION pgrouting; CREATE EXTENSION pgrouting SCHEMA public CASCADE;)',
                pgrouting_schema;
        END;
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
        -- Disable server-side out-of-DB raster and GDAL driver access for restricted logins
        -- so table ACLs cannot be bypassed via PostGIS raster file functions.
        EXECUTE format('ALTER ROLE %I SET postgis.enable_outdb_rasters = off', login_name);
        EXECUTE format('ALTER ROLE %I SET postgis.gdal_enabled_drivers = %L', login_name, 'DISABLE_ALL');
        EXECUTE format('GRANT CONNECT ON DATABASE %I TO %I', current_database(), login_name);
    END LOOP;

    CREATE SCHEMA IF NOT EXISTS opendata;

    IF fdw_user <> '' THEN
        EXECUTE format('REVOKE CREATE ON DATABASE %I FROM %I', current_database(), fdw_user);
        EXECUTE format('REVOKE CREATE ON SCHEMA opendata FROM %I', fdw_user);
        EXECUTE format('GRANT USAGE ON SCHEMA opendata TO %I', fdw_user);
        EXECUTE format('GRANT SELECT ON ALL TABLES IN SCHEMA opendata TO %I', fdw_user);
        EXECUTE format('ALTER DEFAULT PRIVILEGES IN SCHEMA opendata GRANT SELECT ON TABLES TO %I', fdw_user);
        IF to_regnamespace('citydb') IS NOT NULL THEN
            EXECUTE format('REVOKE CREATE ON SCHEMA citydb FROM %I', fdw_user);
            EXECUTE format('GRANT USAGE ON SCHEMA citydb TO %I', fdw_user);
            EXECUTE format('GRANT SELECT ON ALL TABLES IN SCHEMA citydb TO %I', fdw_user);
            EXECUTE format('ALTER DEFAULT PRIVILEGES IN SCHEMA citydb GRANT SELECT ON TABLES TO %I', fdw_user);
        END IF;
        IF to_regnamespace('citydb_pkg') IS NOT NULL THEN
            EXECUTE format('REVOKE CREATE ON SCHEMA citydb_pkg FROM %I', fdw_user);
            EXECUTE format('GRANT USAGE ON SCHEMA citydb_pkg TO %I', fdw_user);
            EXECUTE format('GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA citydb_pkg TO %I', fdw_user);
        END IF;

        FOREACH schema_name IN ARRAY string_to_array(current_setting('infdb.fdw_schemas'), ',') LOOP
            schema_name := btrim(schema_name, E' \t\r\n');
            CONTINUE WHEN schema_name = '';
            IF strpos(schema_name, '"') > 0
               OR schema_name IN ('public', 'information_schema', current_user, 'postgres', fdw_user, 'infdb_changelog_owner')
               OR (tool_user <> '' AND schema_name = tool_user)
               OR schema_name LIKE 'pg\_%' THEN
                RAISE EXCEPTION 'Schema % cannot be an FDW schema', schema_name;
            END IF;
            IF tool_user <> '' AND schema_name = ANY(tool_schema_list) THEN
                EXECUTE format('CREATE SCHEMA IF NOT EXISTS %I AUTHORIZATION %I', schema_name, tool_user);
            ELSE
                EXECUTE format('CREATE SCHEMA IF NOT EXISTS %I', schema_name);
            END IF;
            EXECUTE format('REVOKE CREATE ON SCHEMA %I FROM %I', schema_name, fdw_user);
            EXECUTE format('GRANT USAGE ON SCHEMA %I TO %I', schema_name, fdw_user);
            EXECUTE format('GRANT SELECT ON ALL TABLES IN SCHEMA %I TO %I', schema_name, fdw_user);
            EXECUTE format('ALTER DEFAULT PRIVILEGES IN SCHEMA %I GRANT SELECT ON TABLES TO %I',
                           schema_name, fdw_user);
            IF tool_user <> '' THEN
                EXECUTE format('ALTER DEFAULT PRIVILEGES FOR ROLE %I IN SCHEMA %I GRANT SELECT ON TABLES TO %I',
                               tool_user, schema_name, fdw_user);
            END IF;
        END LOOP;

        -- Verify FDW login has no effective CREATE on the database, protected/read-only schemas,
        -- or configured extra FDW schemas, and no table/column write privileges on exposed relations
        -- (catches legacy PUBLIC or reused-role grants).
        IF has_database_privilege(fdw_user, current_database(), 'CREATE') THEN
            RAISE EXCEPTION
                'FDW login % still has effective CREATE privilege on database % (check PUBLIC or legacy grants)',
                fdw_user, current_database();
        END IF;
        FOREACH protected_schema IN ARRAY ARRAY['public', 'opendata', 'citydb', 'citydb_pkg', current_user, 'postgres', fdw_user] LOOP
            CONTINUE WHEN protected_schema = '' OR to_regnamespace(format('%I', protected_schema)) IS NULL;
            IF has_schema_privilege(fdw_user, protected_schema, 'CREATE') THEN
                RAISE EXCEPTION
                    'FDW login % still has effective CREATE privilege on schema % (check PUBLIC or legacy grants, e.g. REVOKE CREATE ON SCHEMA %I FROM PUBLIC)',
                    fdw_user, protected_schema, protected_schema;
            END IF;
        END LOOP;
        FOREACH schema_name IN ARRAY string_to_array(current_setting('infdb.fdw_schemas'), ',') LOOP
            schema_name := btrim(schema_name, E' \t\r\n');
            CONTINUE WHEN schema_name = '' OR to_regnamespace(format('%I', schema_name)) IS NULL;
            IF has_schema_privilege(fdw_user, schema_name, 'CREATE') THEN
                RAISE EXCEPTION
                    'FDW login % still has effective CREATE privilege on configured FDW schema % (run REVOKE CREATE ON SCHEMA %I FROM PUBLIC first)',
                    fdw_user, schema_name, schema_name;
            END IF;
        END LOOP;
        SELECT format('%I.%I', n.nspname, c.relname) INTO writable_rel
        FROM pg_class c
        JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE c.relkind IN ('r', 'p', 'f', 'v', 'm')
          AND (
              n.nspname IN ('opendata', 'citydb', 'citydb_pkg')
              OR n.nspname = ANY(
                  SELECT btrim(s, E' \t\r\n')
                  FROM unnest(string_to_array(current_setting('infdb.fdw_schemas'), ',')) AS s
                  WHERE btrim(s, E' \t\r\n') <> ''
              )
          )
          AND (
              has_any_column_privilege(fdw_user, c.oid, 'INSERT')
              OR has_any_column_privilege(fdw_user, c.oid, 'UPDATE')
              OR has_table_privilege(fdw_user, c.oid, 'DELETE')
              OR has_table_privilege(fdw_user, c.oid, 'TRUNCATE')
              OR has_table_privilege(fdw_user, c.oid, 'TRIGGER')
          )
        LIMIT 1;
        IF writable_rel IS NOT NULL THEN
            RAISE EXCEPTION 'FDW login % retains write or trigger privileges on relation %; revoke legacy grants first',
                fdw_user, writable_rel;
        END IF;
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
            IF has_schema_privilege(tool_user, protected_schema, 'CREATE') THEN
                RAISE EXCEPTION
                    'Tool login % still has effective CREATE privilege on protected schema % (revoke PUBLIC CREATE first)',
                    tool_user, protected_schema;
            END IF;
        END LOOP;
        -- Also verify tool_user cannot create shadowing objects in public, opendata, citydb, or citydb_pkg
        -- or retain legacy write/trigger privileges on read-only input schemas.
        FOREACH protected_schema IN ARRAY ARRAY['public', 'opendata', 'citydb', 'citydb_pkg'] LOOP
            CONTINUE WHEN to_regnamespace(format('%I', protected_schema)) IS NULL;
            EXECUTE format('REVOKE CREATE ON SCHEMA %I FROM %I', protected_schema, tool_user);
            IF has_schema_privilege(tool_user, protected_schema, 'CREATE') THEN
                RAISE EXCEPTION
                    'Tool login % still has effective CREATE privilege on schema % (run REVOKE CREATE ON SCHEMA %I FROM PUBLIC first)',
                    tool_user, protected_schema, protected_schema;
            END IF;
        END LOOP;
        writable_rel := NULL;
        SELECT format('%I.%I', n.nspname, c.relname) INTO writable_rel
        FROM pg_class c
        JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE c.relkind IN ('r', 'p', 'f', 'v', 'm')
          AND n.nspname IN ('opendata', 'citydb', 'citydb_pkg')
          AND (
              has_any_column_privilege(tool_user, c.oid, 'INSERT')
              OR has_any_column_privilege(tool_user, c.oid, 'UPDATE')
              OR has_table_privilege(tool_user, c.oid, 'DELETE')
              OR has_table_privilege(tool_user, c.oid, 'TRUNCATE')
              OR has_table_privilege(tool_user, c.oid, 'TRIGGER')
          )
        LIMIT 1;
        IF writable_rel IS NOT NULL THEN
            RAISE EXCEPTION
                'Tool login % retains write or trigger privileges on read-only relation %; revoke legacy grants first',
                tool_user, writable_rel;
        END IF;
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

        FOREACH schema_name IN ARRAY tool_schema_list LOOP
            IF strpos(schema_name, '"') > 0
               OR schema_name IN (
                   'opendata', 'public', 'citydb', 'citydb_pkg', 'information_schema',
                   current_user, 'postgres', 'infdb_changelog_owner'
               )
               OR (fdw_user <> '' AND schema_name = fdw_user)
               OR schema_name LIKE 'pg\_%' THEN
                RAISE EXCEPTION 'Schema % cannot be a tool schema', schema_name;
            END IF;
            EXECUTE format('CREATE SCHEMA IF NOT EXISTS %I AUTHORIZATION %I', schema_name, tool_user);
            EXECUTE format('GRANT USAGE, CREATE ON SCHEMA %I TO %I', schema_name, tool_user);
            EXECUTE format('GRANT SELECT, INSERT, UPDATE, DELETE, TRUNCATE, REFERENCES '
                           'ON ALL TABLES IN SCHEMA %I TO %I', schema_name, tool_user);
            EXECUTE format('GRANT USAGE, SELECT, UPDATE ON ALL SEQUENCES IN SCHEMA %I TO %I', schema_name, tool_user);
            EXECUTE format('ALTER DEFAULT PRIVILEGES IN SCHEMA %I GRANT SELECT, INSERT, UPDATE, DELETE, TRUNCATE, '
                           'REFERENCES ON TABLES TO %I', schema_name, tool_user);
            EXECUTE format('ALTER DEFAULT PRIVILEGES IN SCHEMA %I GRANT USAGE, SELECT, UPDATE ON SEQUENCES TO %I',
                           schema_name, tool_user);
        END LOOP;

        -- Ensure public.changelog and fn_begin_changelog() exist so tool_user can log runs
        -- immediately even before the first import runs.
        IF to_regclass('public.changelog') IS NULL THEN
            CREATE TABLE public.changelog (
                id          BIGSERIAL PRIMARY KEY,
                tool        TEXT,
                modified_at TIMESTAMPTZ DEFAULT NOW(),
                comment     TEXT,
                modified_by TEXT,
                ags         TEXT,
                process_id  BIGINT
            );
        END IF;
        IF to_regprocedure('public.fn_begin_changelog(text,text,text,text,bigint)') IS NULL THEN
            CREATE FUNCTION public.fn_begin_changelog(
                p_tool TEXT,
                p_comment TEXT DEFAULT NULL,
                p_modified_by TEXT DEFAULT NULL,
                p_ags TEXT DEFAULT NULL,
                p_process_id BIGINT DEFAULT NULL
            )
            RETURNS BIGINT AS $fn$
            DECLARE
                v_changelog_id BIGINT;
            BEGIN
                INSERT INTO public.changelog (tool, modified_at, comment, modified_by, ags, process_id)
                VALUES (p_tool, NOW(), p_comment, p_modified_by, p_ags, p_process_id)
                RETURNING id INTO v_changelog_id;
                RETURN v_changelog_id;
            END;
            $fn$ LANGUAGE plpgsql;
        END IF;
        -- Assign public.changelog to an unprivileged NOLOGIN owner so it is not directly
        -- superuser-owned while tool DDL still requires REFERENCES on public.changelog(id).
        IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'infdb_changelog_owner') THEN
            CREATE ROLE infdb_changelog_owner NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
        ELSIF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'infdb_changelog_owner'
                      AND (rolsuper OR rolcreatedb OR rolcreaterole OR rolreplication OR rolbypassrls OR rolcanlogin)) THEN
            RAISE EXCEPTION 'Existing role infdb_changelog_owner has elevated rights and is left unchanged';
        ELSIF EXISTS (SELECT 1 FROM pg_auth_members m JOIN pg_roles r ON r.oid = m.member
                      WHERE r.rolname = 'infdb_changelog_owner') THEN
            RAISE EXCEPTION 'Existing role infdb_changelog_owner is a member of other roles and is left unchanged';
        END IF;
        ALTER TABLE public.changelog OWNER TO infdb_changelog_owner;
        -- Tools log their runs with public.fn_begin_changelog() and reference public.changelog(id).
        EXECUTE format('GRANT SELECT, INSERT, REFERENCES ON public.changelog TO %I', tool_user);
        EXECUTE format(
            'GRANT EXECUTE ON FUNCTION public.fn_begin_changelog(text, text, text, text, bigint) TO %I',
            tool_user
        );
        changelog_seq := pg_get_serial_sequence('public.changelog', 'id');
        IF changelog_seq IS NOT NULL THEN
            EXECUTE format('ALTER SEQUENCE %s OWNER TO infdb_changelog_owner', changelog_seq);
            EXECUTE format('GRANT USAGE ON SEQUENCE %s TO %I', changelog_seq, tool_user);
        END IF;
    END IF;
END
$$;
COMMIT;
