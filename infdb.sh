#!/usr/bin/env bash
# ----------------------------------------------------------------------
# InfDB User Interface
#
# Purpose:
#   Provides a small command-line wrapper around the project's Docker
#   Compose setup so users can start, import, stop, and remove infDB
#   services from a single entrypoint without needing to know the underlying Docker Compose commands.
#
# Usage:
#   ./infdb.sh start
#   ./infdb.sh import [--synthetic | --synthetic-only]
#   ./infdb.sh stop
#   ./infdb.sh remove [service_name] or "*" for all services
#
# This script also initializes template-based configuration files, loads
# values from .env when present, and performs Lizmap setup when that
# profile is enabled.
# ----------------------------------------------------------------------
set -e

# Ensure relative path works
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

print_usage() {
    cat <<'EOF'
Usage:
  ./infdb.sh start
  ./infdb.sh import [--synthetic | --synthetic-only]
  ./infdb.sh stop
  ./infdb.sh remove [service_name] or "*" for all services
EOF
}

ensure_from_template() {
    local target_file="$1"
    local template_file="$2"

    if [ ! -f "$target_file" ]; then
        echo "=== Creating $target_file from template ==="
        cp "$template_file" "$target_file"
        echo "=== $target_file file created. Please review and customize it as needed. ==="
    fi
}

# The import data volume is shared by all infDB installations on this host and declared
# `external: true` in the compose files, so no compose project owns it and `remove` (down -v)
# of one installation cannot delete the data of the others. `docker volume create` is idempotent.
ensure_import_data_volume() {
    docker volume create "${IMPORT_DATA_VOLUME:-infdb-import-data}" >/dev/null
}

cmd_start() {
    ensure_import_data_volume
    read -r -a selected_profiles <<< "$(read_profiles)"
    echo "Selected profiles: ${selected_profiles[*]}"

    setup_services "${selected_profiles[@]}"
    generate_compose "${selected_profiles[@]}"

    echo "=== Pull latest docker images ==="
    docker compose pull --ignore-buildable

    echo "=== Starting infDB ==="
    if [ $# -eq 0 ] && [ "${INFDB_IMPORT_ON_START:-false}" = "true" ]; then
        # Optional import on start (#111): like `infdb.sh import`, this starts the other services
        # in the background and runs the importer once in the foreground; its failure fails `start`.
        cmd_import
    elif [ $# -eq 0 ]; then
        docker compose up --pull never -d
    elif [ "$1" = "" ]; then
        docker compose up --pull never
    else
        docker compose up --pull never "$@"
    fi

    echo "=== Successfully started InfDB. ==="
    if [ $# -gt 0 ] && [ "${INFDB_IMPORT_ON_START:-false}" = "true" ]; then
        echo "INFDB_IMPORT_ON_START applies to a plain './infdb.sh start' only; run './infdb.sh import' instead."
    fi
}

cmd_import() {
    local synthetic=false
    local synthetic_only=false
    local compose_args=()
    for arg in "$@"; do
        case "$arg" in
            --synthetic) synthetic=true ;;
            --synthetic-only) synthetic=true; synthetic_only=true ;;
            *) compose_args+=("$arg") ;;
        esac
    done
    if [[ "$synthetic" == true && ${#compose_args[@]} -gt 0 ]]; then
        echo "Synthetic import flags cannot be combined with Docker Compose arguments." >&2
        return 1
    fi
    ensure_from_template "configs/config-infdb-import.yml" "configs/config-infdb-import.yml.template"
    ensure_import_data_volume

    read -r -a selected_profiles <<< "$(read_profiles)"
    if [[ "$synthetic" == false ]]; then
        generate_compose "${selected_profiles[@]}" "import"
    else
        generate_compose "${selected_profiles[@]}" "import" "synthetic"
    fi

    # Start any non-running background services (e.g. postgres) and wait until healthy without
    # recreating already-running services, then run the importer in the foreground so its
    # exit code is propagated and compose.yml is always restored afterwards.
    local background_profiles exit_code=0
    background_profiles=$(printf '%s\n' "${selected_profiles[@]}" | { grep -vxE "import|synthetic" || true; } | paste -sd, -)
    if [[ -n "$background_profiles" ]]; then
        COMPOSE_PROFILES="$background_profiles" docker compose pull --ignore-buildable || exit_code=$?
    fi
    if [ "$exit_code" -eq 0 ] && [[ -n "$background_profiles" ]]; then
        COMPOSE_PROFILES="$background_profiles" docker compose up --pull never --no-recreate -d --wait --remove-orphans || exit_code=$?
    fi

    if [[ "$synthetic" == false ]]; then
        echo "=== Importing data ==="
        if [ "$exit_code" -eq 0 ]; then
            docker compose --profile "import" up --pull never --exit-code-from infdb-import "${compose_args[@]}" infdb-import || exit_code=$?
        fi
    else
        if [ "$exit_code" -eq 0 ] && [[ "$synthetic_only" == false ]]; then
            echo "=== Importing source data before synthetic predictions ==="
            docker compose --profile import run --rm --build infdb-import || exit_code=$?
        fi
        if [ "$exit_code" -eq 0 ]; then
            echo "=== Importing synthetic predictions for configured scope ==="
            docker compose --profile synthetic run --rm --build synthetic-building-import || exit_code=$?
        fi
    fi

    generate_compose "${selected_profiles[@]}"
    return "$exit_code"
}

cmd_stop() {
    echo "=== Stopping infDB ==="
    docker compose down --remove-orphans
    echo "Successfully stopped all InfDB services."
}

cmd_remove() {
    echo "=== Removing service $1 including data  ==="
    docker compose --profile "$1" down -v --remove-orphans
    if { [[ "$1" == *"lizmap"* ]] || [[ "$1" == *"*"* ]]; }; then
        cd services/infdb-lizmap
        ./configure.sh clean
        cd "$SCRIPT_DIR"
    fi
}

read_profiles() {
    if [[ -z "${COMPOSE_PROFILES:-}" ]]; then
        echo "Error: COMPOSE_PROFILES is not set in .env" >&2
        exit 1
    fi

    # Remove spaces, convert comma separated values to array
    local normalized
    normalized=$(echo "$COMPOSE_PROFILES" | tr -d '[:space:]')

    IFS=',' read -r -a profiles <<< "$normalized"

    if [[ ${#profiles[@]} -eq 0 ]]; then
        echo "Error: No valid profiles in COMPOSE_PROFILES" >&2
        exit 1
    fi

    echo "${profiles[@]}"
}

get_profile_paths() {
    case "$1" in
        db)
            echo "services/infdb-db/compose.yml"
            ;;
        admin)
            echo "services/pgadmin/compose.yml"
            ;;
        api)
            cat <<EOF
services/infdb-api/fastapi/compose.yml
services/infdb-api/pygeoapi/compose.yml
services/infdb-api/postgrest/compose.yml
EOF
            ;;
        notebook)
            echo "services/jupyter/compose.yml"
            ;;
        qwc)
            echo "services/infdb-qwc/compose.yml"
            ;;
        lizmap)
            echo "services/infdb-lizmap/docker-compose.yml"
            ;;
        import)
            echo  "services/infdb-import/compose.yml"
            ;;
        synthetic)
            echo "tools/synthetic-building-import/compose.yml"
            ;;
        opencloud)
            echo "services/infdb-opencloud/docker-compose.yml"
            ;;
        *)
            echo "Error: Unknown profile '$1'" >&2
            exit 1
            ;;
    esac
}

# Setup before initialization of services that require it.
setup_services() {
    local profiles=("$@")

    for profile in "${profiles[@]}"; do
        case "$profile" in
            lizmap)
                configure_lizmap
                ;;
            # You can easily add other services that require configurations here:
            # opencloud) configure_opencloud ;;
            # qwc) configure_qwc ;;
            # ...
        esac
    done
}

generate_compose() {
    local output_file="compose.yml"

    # Explicitly remove existing compose file
    if [[ -f "$output_file" || -L "$output_file" ]]; then
        echo "=== Removing existing $output_file ==="
        rm -f "$output_file"
    fi

    local profiles=("$@")

    echo "=== Generating $output_file from COMPOSE_PROFILES: $COMPOSE_PROFILES ==="

    declare -A seen
    local paths=()

    for profile in "${profiles[@]}"; do

        while IFS= read -r path; do
            [[ -z "$path" ]] && continue

            if [[ -z "${seen[$path]}" ]]; then
                if [[ ! -f "$path" ]]; then
                    echo "Error: Missing compose file: $path" >&2
                    exit 1
                fi

                paths+=("$path")
                seen["$path"]=1
            fi
        done < <(get_profile_paths "$profile")
    done

    {
        echo "name: \${BASE_NAME}"
        echo
        echo "include:"
        for p in "${paths[@]}"; do
            echo "  - path: $p"
        done
        echo
        echo "networks:"
        echo "  infdb_network:"
        echo "    name: infdb-\${BASE_NAME}_network"
        echo "    driver: bridge"
    } > "$output_file"

    echo "=== Generated $output_file with ${#paths[@]} includes ==="
}

configure_lizmap() {
    if [ ! -d "services/infdb-lizmap/lizmap" ]; then
        echo "=== Configuring lizmap ==="
        cd services/infdb-lizmap
        ./configure.sh configure
        chmod +x lizmap/etc/postgres.init.d/init-lizmap-db.sh
        cd "$SCRIPT_DIR"
    fi
}

if [ $# -lt 1 ]; then
    print_usage
    exit 1
fi

ensure_from_template ".env" ".env.template"

# Load environment variables from .env if it exists
if [ -f "$SCRIPT_DIR/.env" ]; then
    set -o allexport
    source "$SCRIPT_DIR/.env"
    set +o allexport
fi

export UID GID="$(id -g)"

# Set default platform for Docker to linux/amd64 only on Apple Silicon
if [[ "$(uname -s)" == "Darwin" ]] && [[ "$(uname -m)" == "arm64" ]]; then
    export DOCKER_DEFAULT_PLATFORM=linux/amd64
fi

COMMAND="$1"
shift
case "$COMMAND" in
    start)
        cmd_start "$@"
        ;;
    import)
        cmd_import "$@"
        ;;
    stop)
        cmd_stop "$@"
        ;;
    remove)
        cmd_remove "$@"
        ;;
    -h|--help|help)
        print_usage
        ;;
    *)
        echo "Unknown command: $COMMAND"
        echo
        print_usage
        exit 1
        ;;
esac
