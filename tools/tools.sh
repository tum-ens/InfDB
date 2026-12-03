#!/bin/bash

# ----------------------------------------------------------------------
# InfDB Tools User Interface for Single AGS
# Purpose:
#   Runs InfDB tools defined in tools/compose.yml either linked by Docker
#   Compose profile or as a single named service for single AGS. This gives
#   users a single entrypoint for executing processing tools against in the
#   InfDB tool framework without needing to know the underlying infrastructure behind.
#
# Usage:
#   bash tools.sh -p <profile> <ags>
#   bash tools.sh -t <tool> <ags>
#
# Examples:
#   bash tools.sh -p linear 09780139    # Run the "linear" profile for the AGS 09780139
#   bash tools.sh -t ro-heat 09780139   # Run the "ro-heat" tool for the AGS 09780139
#
# The script loads variables from the repository .env file and the local
# tools.env file before starting the requested Compose workload.
# ----------------------------------------------------------------------

echo "Loading environment variables from infDB .env file..."
BENCHMARK_DB_PORT="${INFDB_BENCHMARK_DB_PORT:-}"
BENCHMARK_DB_NAME="${INFDB_BENCHMARK_DB_NAME:-}"
BENCHMARK_DB_USER="${INFDB_BENCHMARK_DB_USER:-}"
BENCHMARK_DB_PASSWORD="${INFDB_BENCHMARK_DB_PASSWORD:-}"
CONTAINER_DB_HOST="${SERVICES_POSTGRES_HOST:-}"
CONTAINER_DB_PORT="${SERVICES_POSTGRES_EXPOSED_PORT:-}"
CONTAINER_DB_NAME="${SERVICES_POSTGRES_DB:-}"
CONTAINER_DB_USER="${SERVICES_POSTGRES_USER:-}"
CONTAINER_DB_PASSWORD="${SERVICES_POSTGRES_PASSWORD:-}"
CONTAINER_DB_EPSG="${SERVICES_POSTGRES_EPSG:-}"
PINNED_STAGE_BUILD_ID="${INFDB_STAGE_BUILD_ID:-}"
PINNED_INPUT_SCHEMA="${INFDB_INPUT_SCHEMA:-}"
PINNED_INPUT_SCHEMAS="${INFDB_INPUT_SCHEMAS:-}"
PINNED_CITYDB_SCHEMA="${INFDB_CITYDB_SCHEMA:-}"
PINNED_OPENDATA_SCHEMA="${INFDB_OPENDATA_SCHEMA:-}"
PINNED_SIMULATION_YEAR="${INFDB_SIMULATION_YEAR:-}"
PINNED_PIPELINE_VERSION="${INFDB_PIPELINE_VERSION:-}"
set -a
[ -f $(dirname "$0")/../.env ] && . $(dirname "$0")/../.env
set +a

echo "Loading environment variables from local tools.env file..."
set -a
[ -f $(dirname "$0")/tools.env ] && . $(dirname "$0")/tools.env
set +a
if [[ -n "$CONTAINER_DB_HOST" ]]; then
    export SERVICES_POSTGRES_HOST="$CONTAINER_DB_HOST"
fi
if [[ -n "$CONTAINER_DB_PORT" ]]; then
    export SERVICES_POSTGRES_EXPOSED_PORT="$CONTAINER_DB_PORT"
fi
if [[ -n "$CONTAINER_DB_NAME" ]]; then
    export SERVICES_POSTGRES_DB="$CONTAINER_DB_NAME"
fi
if [[ -n "$CONTAINER_DB_USER" ]]; then
    export SERVICES_POSTGRES_USER="$CONTAINER_DB_USER"
fi
if [[ -n "$CONTAINER_DB_PASSWORD" ]]; then
    export SERVICES_POSTGRES_PASSWORD="$CONTAINER_DB_PASSWORD"
fi
if [[ -n "$CONTAINER_DB_EPSG" ]]; then
    export SERVICES_POSTGRES_EPSG="$CONTAINER_DB_EPSG"
fi
if [[ -n "$BENCHMARK_DB_PORT" ]]; then
    export INFDB_BENCHMARK_DB_PORT="$BENCHMARK_DB_PORT"
    export SERVICES_POSTGRES_EXPOSED_PORT="$BENCHMARK_DB_PORT"
fi
if [[ -n "$BENCHMARK_DB_NAME" ]]; then
    export INFDB_BENCHMARK_DB_NAME="$BENCHMARK_DB_NAME"
    export SERVICES_POSTGRES_DB="$BENCHMARK_DB_NAME"
fi
if [[ -n "$BENCHMARK_DB_USER" ]]; then
    export INFDB_BENCHMARK_DB_USER="$BENCHMARK_DB_USER"
    export SERVICES_POSTGRES_USER="$BENCHMARK_DB_USER"
fi
if [[ -n "$BENCHMARK_DB_PASSWORD" ]]; then
    export INFDB_BENCHMARK_DB_PASSWORD="$BENCHMARK_DB_PASSWORD"
    export SERVICES_POSTGRES_PASSWORD="$BENCHMARK_DB_PASSWORD"
fi
if [[ -n "$PINNED_STAGE_BUILD_ID" ]]; then export INFDB_STAGE_BUILD_ID="$PINNED_STAGE_BUILD_ID"; fi
if [[ -n "$PINNED_INPUT_SCHEMA" ]]; then export INFDB_INPUT_SCHEMA="$PINNED_INPUT_SCHEMA"; fi
if [[ -n "$PINNED_INPUT_SCHEMAS" ]]; then export INFDB_INPUT_SCHEMAS="$PINNED_INPUT_SCHEMAS"; fi
if [[ -n "$PINNED_CITYDB_SCHEMA" ]]; then export INFDB_CITYDB_SCHEMA="$PINNED_CITYDB_SCHEMA"; fi
if [[ -n "$PINNED_OPENDATA_SCHEMA" ]]; then export INFDB_OPENDATA_SCHEMA="$PINNED_OPENDATA_SCHEMA"; fi
if [[ -n "$PINNED_SIMULATION_YEAR" ]]; then export INFDB_SIMULATION_YEAR="$PINNED_SIMULATION_YEAR"; fi
if [[ -n "$PINNED_PIPELINE_VERSION" ]]; then export INFDB_PIPELINE_VERSION="$PINNED_PIPELINE_VERSION"; fi

usage() {
    echo "Usage: $0 (-p <profile> | -t <tool>) <ags>"
    echo "  -p <profile> <ags>  Run a profile (e.g., linear) for one AGS"
    echo "  -t <tool> <ags>     Run a single tool (e.g., ro-heat) for one AGS"
    exit 1
}

# Check for required parameters
if [[ $# -ne 3 ]]; then
    usage
fi

# Extract NAME and AGS
NAME="$2"
AGS="$3"

# Use the shared infdb network for all tool runs
export INFDB_NETWORK="${INFDB_NETWORK:-infdb-${BASE_NAME}_network}"

# Get (allow CI/parallel runs to isolate the Compose project per run while preserving per-AGS uniqueness)
PROJECT="${INFDB_TOOLS_COMPOSE_PROJECT_PREFIX:-infdb}_${AGS}"
export AGS="$AGS"

case "$1" in
    -p)
        echo "Running profile: $NAME"

        # Start the specified profile
        docker compose -f "$(dirname "$0")/compose.yml" \
            -p "$PROJECT" \
            --profile "$NAME" up \
            --remove-orphans --abort-on-container-failure
        UP_STATUS=$?

        # Stop and remove containers, networks, images, and volumes created by up
        docker compose -f "$(dirname "$0")/compose.yml" \
            -p "$PROJECT" \
            --profile "$NAME" down \
            --volumes --remove-orphans  # --rmi all
        exit "$UP_STATUS"
        ;;
    -t)
        echo "Running tool: $NAME"

        # Start the specified tool without dependencies
        docker compose -f "$(dirname "$0")/compose.yml" -p "$PROJECT" up --no-deps --remove-orphans --exit-code-from "$NAME" "$NAME"
        UP_STATUS=$?

        # Stop and remove containers, networks, images, and volumes created by up
        docker compose -f "$(dirname "$0")/compose.yml" -p "$PROJECT" down --volumes --remove-orphans "$NAME"
        exit "$UP_STATUS"
        ;;
    *)
        # Explanin usage if the first argument is not -p or -t
        usage
        ;;
esac
