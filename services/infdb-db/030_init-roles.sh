#!/bin/bash
# Optional database logins for FDW consumers and tools (#166).
# Runs automatically on a new database volume via docker-entrypoint-initdb.d and does
# nothing unless SERVICES_POSTGRES_ROLES_ENABLED=true. On an existing database, rerun it:
#   docker compose exec postgres bash /docker-entrypoint-initdb.d/030_init-roles.sh

set -eu

if [ "${SERVICES_POSTGRES_ROLES_ENABLED:-false}" != "true" ]; then
    echo "Optional database roles disabled (SERVICES_POSTGRES_ROLES_ENABLED is not true)"
    exit 0
fi

# psql reads the values with \getenv, so passwords never appear on a command line.
export SERVICES_POSTGRES_FDW_USER="${SERVICES_POSTGRES_FDW_USER:-}"
export SERVICES_POSTGRES_FDW_PASSWORD="${SERVICES_POSTGRES_FDW_PASSWORD:-}"
export SERVICES_POSTGRES_FDW_SCHEMAS="${SERVICES_POSTGRES_FDW_SCHEMAS:-}"
export SERVICES_POSTGRES_TOOL_USER="${SERVICES_POSTGRES_TOOL_USER:-}"
export SERVICES_POSTGRES_TOOL_PASSWORD="${SERVICES_POSTGRES_TOOL_PASSWORD:-}"
export SERVICES_POSTGRES_TOOL_SCHEMAS="${SERVICES_POSTGRES_TOOL_SCHEMAS:-}"

echo "Setting up optional database roles"
psql -X -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" \
    -f "$(dirname "$0")/sql/roles.sql"
