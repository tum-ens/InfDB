#!/usr/bin/env bash
# Fail-fast guard for incompatible PostgreSQL major versions before delegating
# to the upstream TimescaleDB/PostgreSQL entrypoint.
set -Eeuo pipefail

UPSTREAM_ENTRYPOINT="${INFDB_UPSTREAM_ENTRYPOINT:-/docker-entrypoint.sh}"

is_postgres_server_start() {
    if [ "$#" -eq 0 ]; then
        return 0
    fi
    case "$1" in
        postgres|docker-entrypoint.sh|-*)
            ;;
        *)
            return 1
            ;;
    esac
    local arg
    for arg in "$@"; do
        case "$arg" in
            --version|-V|--help|-\?)
                return 1
                ;;
        esac
    done
    return 0
}

resolve_pgdata() {
    local pgdata="${PGDATA:-/home/postgres/pgdata/data}"
    local expect_dir=0
    local arg
    for arg in "$@"; do
        if [ "$expect_dir" -eq 1 ]; then
            pgdata="$arg"
            expect_dir=0
            continue
        fi
        case "$arg" in
            -D)
                expect_dir=1
                ;;
            -D*)
                pgdata="${arg#-D}"
                ;;
        esac
    done
    printf '%s\n' "$pgdata"
}

detect_server_major() {
    local raw
    raw="$(postgres --version 2>/dev/null || psql --version 2>/dev/null || true)"
    if [[ "$raw" =~ ([0-9]+)(\.[0-9]+|beta|rc|devel) ]]; then
        printf '%s\n' "${BASH_REMATCH[1]}"
        return 0
    fi
    return 1
}

check_pgdata_major_version() {
    local pgdata
    pgdata="$(resolve_pgdata "$@")"
    local version_file="${pgdata}/PG_VERSION"

    if [ ! -f "$version_file" ]; then
        return 0
    fi

    local data_major
    data_major="$(tr -d '[:space:]' < "$version_file")"
    if ! [[ "$data_major" =~ ^[0-9]+$ ]]; then
        cat >&2 <<EOF
========================================================================
ERROR: Corrupt or empty PG_VERSION file in ${pgdata}
  File: ${version_file}

Refusing to start PostgreSQL against an unreadable PG_VERSION file.
Your existing data was NOT modified.
========================================================================
EOF
        exit 64
    fi

    local server_major
    if ! server_major="$(detect_server_major)"; then
        return 0
    fi

    if [ "$data_major" != "$server_major" ]; then
        cat >&2 <<EOF
========================================================================
ERROR: Incompatible PostgreSQL data volume detected in ${pgdata}
  Volume PG_VERSION : PostgreSQL ${data_major}
  Container image   : PostgreSQL ${server_major}

PostgreSQL cannot start directly on a data directory initialized by a
different major version. Your existing data was NOT modified.

To migrate from PostgreSQL ${data_major} to PostgreSQL ${server_major}:
  1. Stop the container (bash infdb.sh stop) to prevent restart loops.
  2. Back up the existing database while running the PostgreSQL ${data_major} image
     (if you already pulled PG${server_major}, temporarily start PG${data_major} via
      INFDB_DB_IMAGE=infdb/db:latest bash infdb.sh start if still cached, or check out
      the previous commit, then run pg_dump / pg_dumpall).
  3. Start PostgreSQL ${server_major} on a fresh volume (e.g. via a new BASE_NAME
     in .env, keeping the PostgreSQL ${data_major} volume untouched as a rollback).
  4. Restore and verify the backup before retiring the old volume.

See docs/mkdocs/docs/usage/services/infdb-db.md for full migration steps.
========================================================================
EOF
        exit 64
    fi
}

if is_postgres_server_start "$@"; then
    check_pgdata_major_version "$@"
fi

exec "$UPSTREAM_ENTRYPOINT" "$@"
