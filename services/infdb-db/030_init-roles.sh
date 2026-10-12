#!/bin/bash
# Runs after 3DCityDB initialization; may also be rerun on an existing database.
set -eu

# Export empty defaults so psql can read optional credentials without putting
# passwords in command-line arguments or interpolating them through the shell.
export SERVICES_POSTGRES_FDW_USER="${SERVICES_POSTGRES_FDW_USER:-}"
export SERVICES_POSTGRES_FDW_PASSWORD="${SERVICES_POSTGRES_FDW_PASSWORD:-}"
export SERVICES_POSTGRES_TOOL_USER="${SERVICES_POSTGRES_TOOL_USER:-}"
export SERVICES_POSTGRES_TOOL_PASSWORD="${SERVICES_POSTGRES_TOOL_PASSWORD:-}"
export SERVICES_POSTGRES_TOOL_SCHEMAS="${SERVICES_POSTGRES_TOOL_SCHEMAS:-}"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
psql -X -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" \
    -f "$SCRIPT_DIR/sql/roles.sql"
