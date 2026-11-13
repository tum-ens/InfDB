#!/usr/bin/env bash
set -Eeuo pipefail

echo "=== Creating InfDB PostgreSQL users ==="

# Ensure all required environment variables are available.
: "${POSTGRES_USER:?POSTGRES_USER is required}"
: "${POSTGRES_DB:?POSTGRES_DB is required}"
: "${INFDB_TOOLS_USER:?INFDB_TOOLS_USER is required}"
: "${INFDB_TOOLS_PASSWORD:?INFDB_TOOLS_PASSWORD is required}"
: "${INFDB_SERVICES_USER:?INFDB_SERVICES_USER is required}"
: "${INFDB_SERVICES_PASSWORD:?INFDB_SERVICES_PASSWORD is required}"

# Prevent accidental use of the same role for both purposes.
if [[ "$INFDB_TOOLS_USER" == "$INFDB_SERVICES_USER" ]]; then
    echo "ERROR: Tools and service users must be different." >&2
    exit 1
fi

psql \
    --username "$POSTGRES_USER" \
    --dbname "$POSTGRES_DB" \
    --set ON_ERROR_STOP=1 \
    --set admin_user="$POSTGRES_USER" \
    --set db_name="$POSTGRES_DB" \
    --set tools_user="$INFDB_TOOLS_USER" \
    --set tools_password="$INFDB_TOOLS_PASSWORD" \
    --set service_user="$INFDB_SERVICES_USER" \
    --set service_password="$INFDB_SERVICES_PASSWORD" <<'EOSQL'

-- Create tools user if it does not exist.
SELECT format(
    'CREATE ROLE %I LOGIN PASSWORD %L NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS',
    :'tools_user',
    :'tools_password'
)
WHERE NOT EXISTS (
    SELECT 1 FROM pg_roles WHERE rolname = :'tools_user'
)
\gexec

-- Create service user if it does not exist.
SELECT format(
    'CREATE ROLE %I LOGIN PASSWORD %L NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS',
    :'service_user',
    :'service_password'
)
WHERE NOT EXISTS (
    SELECT 1 FROM pg_roles WHERE rolname = :'service_user'
)
\gexec

-- Database-level: both users may connect and create their own schemata.
GRANT CONNECT ON DATABASE :"db_name" TO :"tools_user", :"service_user";
GRANT CREATE  ON DATABASE :"db_name" TO :"tools_user", :"service_user";

-- ---------------------------------------------------------------
-- Helper: grants the tools user read-only access to ONE import schema.
-- Hard-coded to the two allowed names, so it can't be abused.
-- ---------------------------------------------------------------
SELECT replace(replace($tpl$
CREATE OR REPLACE FUNCTION public.infdb_grant_import_schema(schema_name text)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $fn$
DECLARE owner_role name;
BEGIN
    IF schema_name NOT IN ('opendata', 'need_intern') THEN RETURN; END IF;

    SELECT pg_get_userbyid(nspowner) INTO owner_role
    FROM pg_namespace WHERE nspname = schema_name;

    -- Only act on admin-owned schemata (ignore look-alikes created by others)
    IF owner_role IS NULL OR owner_role::text <> @ADMIN@ THEN RETURN; END IF;

    EXECUTE format('GRANT USAGE ON SCHEMA %I TO %I', schema_name, @TOOLS@);
    EXECUTE format('GRANT SELECT ON ALL TABLES IN SCHEMA %I TO %I', schema_name, @TOOLS@);
    EXECUTE format('ALTER DEFAULT PRIVILEGES FOR ROLE %I IN SCHEMA %I GRANT SELECT ON TABLES TO %I',
                   owner_role, schema_name, @TOOLS@);
END
$fn$
$tpl$, '@ADMIN@', quote_literal(:'admin_user')), '@TOOLS@', quote_literal(:'tools_user'))
\gexec

REVOKE ALL ON FUNCTION public.infdb_grant_import_schema(text) FROM PUBLIC;

-- ---------------------------------------------------------------
-- Event trigger: re-apply on every CREATE SCHEMA (covers drop + recreate)
-- ---------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.infdb_on_create_schema()
RETURNS event_trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
DECLARE r record;
BEGIN
    FOR r IN
        SELECT n.nspname
        FROM pg_event_trigger_ddl_commands() c
        JOIN pg_namespace n ON n.oid = c.objid
        WHERE c.object_type = 'schema'
    LOOP
        PERFORM public.infdb_grant_import_schema(r.nspname);
    END LOOP;
END
$$;

REVOKE ALL ON FUNCTION public.infdb_on_create_schema() FROM PUBLIC;

DROP EVENT TRIGGER IF EXISTS infdb_schema_grants;
CREATE EVENT TRIGGER infdb_schema_grants
    ON ddl_command_end WHEN TAG IN ('CREATE SCHEMA')
    EXECUTE FUNCTION public.infdb_on_create_schema();

-- Pre-create the import schemata and apply grants now
-- (explicit call also covers the case where they already exist)
CREATE SCHEMA IF NOT EXISTS opendata;
CREATE SCHEMA IF NOT EXISTS need_intern;
SELECT public.infdb_grant_import_schema('opendata');
SELECT public.infdb_grant_import_schema('need_intern');

-- ---------------------------------------------------------------
-- SERVICES USER: read-write on all existing non-system schemata
-- ---------------------------------------------------------------
SELECT format('GRANT USAGE ON SCHEMA %I TO %I', nspname, :'service_user')
FROM pg_namespace
WHERE nspname !~ '^pg_' AND nspname <> 'information_schema' AND nspname !~ '^_?timescaledb' AND nspname <> 'toolkit_experimental'
\gexec

SELECT format('GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA %I TO %I', nspname, :'service_user')
FROM pg_namespace
WHERE nspname !~ '^pg_' AND nspname <> 'information_schema' AND nspname !~ '^_?timescaledb' AND nspname <> 'toolkit_experimental'
\gexec

SELECT format('GRANT USAGE, SELECT, UPDATE ON ALL SEQUENCES IN SCHEMA %I TO %I', nspname, :'service_user')
FROM pg_namespace
WHERE nspname !~ '^pg_' AND nspname <> 'information_schema' AND nspname !~ '^_?timescaledb' AND nspname <> 'toolkit_experimental'
\gexec

-- SERVICES USER: everything created in the future by admin or tools user
-- (global defaults, so they survive schema drops)
ALTER DEFAULT PRIVILEGES FOR ROLE :"admin_user", :"tools_user"
    GRANT USAGE ON SCHEMAS TO :"service_user";
ALTER DEFAULT PRIVILEGES FOR ROLE :"admin_user", :"tools_user"
    GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO :"service_user";
ALTER DEFAULT PRIVILEGES FOR ROLE :"admin_user", :"tools_user"
    GRANT USAGE, SELECT, UPDATE ON SEQUENCES TO :"service_user";

EOSQL

echo "=== InfDB PostgreSQL users created successfully ==="