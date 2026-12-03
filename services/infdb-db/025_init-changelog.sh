#!/bin/bash
# Pre-create public.changelog and public.fn_begin_changelog() during DB initialization
# so optional tool roles (030_init-roles.sh) receive changelog grants on fresh volumes
# and selective pg_restore runs with changelog foreign keys succeed immediately.

set -eu

psql -X -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" \
    -f "$(dirname "$0")/sql/changelog.sql"
