#!/usr/bin/env bash
# Nightly / manual end-to-end README Quick Start + Linear Heat Density Demo test.
#
# Executes the exact user-facing README workflow in a fresh, isolated checkout with a fresh
# PostgreSQL 18 database volume:
#   1. Fresh `bash infdb.sh start --wait` (no pre-existing .env or DB volume)
#   2. Full public demo `bash infdb.sh import` for Neuburg a. d. Donau (AGS 09185149)
#      (bkg, basemap, lod2, osm, tabula, zensus_2022, openmeteo for simulation_year 2023)
#   3. Build current commit's linear-profile tool images & run `uv run python3 tools/tools.py -p linear`
#   4. Assert non-empty, physically plausible SQL outputs in `basedata`, `ro_heat`, and `linear_heat_density`
#
# Uses a persistent runner download cache volume (`CI_DEMO_IMPORT_VOLUME`, default
# `infdb-ci-demo-import-cache`) so nightly runs do not re-download multi-GB open-data
# archives every night, while always starting from a brand-new empty DB volume.
#
# Pass `--cleanup-only` (used by GitLab `after_script`) to clean up disposable containers,
# networks, DB volume, and scratch directory even after a timeout.
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
RUN_ID="${CI_JOB_ID:-local$$}"
DEMO_SCOPE="${DEMO_E2E_SCOPE:-09185149}"
VOLUME="${CI_DEMO_IMPORT_VOLUME:-infdb-ci-demo-import-cache}"
UV_CACHE_VOLUME="infdb-ci-${RUN_ID}-demo-uv-cache"
INFDB_DB_IMAGE="infdb/db:ci-demo-${RUN_ID}"
INFDB_IMPORT_IMAGE="infdb/infdb-import:ci-demo-${RUN_ID}"
WORK="${CI_DEMO_E2E_WORKDIR:-/tmp/infdb-ci-demo-${RUN_ID}}"

# shellcheck source=tests/ci/lib_instances.sh
source "$REPO/tests/ci/lib_instances.sh"

PYTHON_BIN="python3"
if [ -x "$REPO/.venv/bin/python" ]; then
    PYTHON_BIN="$REPO/.venv/bin/python"
fi

fail() {
    echo "FAIL: $*" >&2
    exit 1
}

assert_positive_count() {  # schema.table
    local tbl=$1 cnt
    cnt=$(psql_instance demo "SELECT count(*) FROM ${tbl};")
    echo "  demo: ${tbl} = ${cnt} rows"
    if ! [[ "$cnt" =~ ^[0-9]+$ ]] || [ "$cnt" -le 0 ]; then
        fail "Expected >0 rows in ${tbl}, got '${cnt}'"
    fi
}

assert_zero_violations() {  # label sql_returning_count
    local label=$1 sql=$2 cnt
    cnt=$(psql_instance demo "$sql")
    echo "  check[${label}]: ${cnt} violations"
    if ! [[ "$cnt" =~ ^[0-9]+$ ]] || [ "$cnt" -ne 0 ]; then
        fail "Plausibility invariant failed (${label}): ${cnt} violating rows"
    fi
}

cleanup() {
    echo "=== Cleaning up README Demo E2E resources (RUN_ID=${RUN_ID}) ==="
    # Remove any leftover tool compose containers/networks for this demo scope.
    local tool_project="infdb_${DEMO_SCOPE}"
    local cid net
    while IFS= read -r cid; do
        [ -n "$cid" ] && docker rm -f "$cid" >/dev/null 2>&1 || true
    done < <(docker ps -aq --filter "label=com.docker.compose.project=${tool_project}")
    while IFS= read -r net; do
        [ -n "$net" ] && docker network rm "$net" >/dev/null 2>&1 || true
    done < <(docker network ls -q --filter "label=com.docker.compose.project=${tool_project}")

    remove_instances demo
    remove_workdir
    # Keep the reusable open-data download cache $VOLUME; delete only per-job UV cache & images.
    docker volume rm -f "$UV_CACHE_VOLUME" >/dev/null 2>&1 || true
    docker rmi -f "$INFDB_DB_IMAGE" "$INFDB_IMPORT_IMAGE" >/dev/null 2>&1 || true
}

if [ "${1:-}" = "--cleanup-only" ]; then
    cleanup
    exit 0
fi

trap cleanup EXIT

mkdir -p "$WORK"
print_versions
echo "RUN_ID=${RUN_ID} DEMO_SCOPE=${DEMO_SCOPE} CACHE_VOLUME=${VOLUME}"

if [ "$(uname -s)" = "Darwin" ] && [ "$(uname -m)" = "arm64" ]; then
    export DOCKER_DEFAULT_PLATFORM=linux/amd64
fi

echo "=== 0. Verify default import template requires no internal credentials ==="
"$PYTHON_BIN" - "$REPO/configs/config-infdb-import.yml.template" <<'PY'
import sys
from pathlib import Path
import yaml

cfg = yaml.safe_load(Path(sys.argv[1]).read_text(encoding="utf-8"))
sources = cfg["infdb-import"]["sources"]
dwd_status = sources.get("dwd", {}).get("status")
if dwd_status == "active":
    raise SystemExit("README breaker: dwd.status is 'active' in config-infdb-import.yml.template (needs internal WebDAV token)")
print(f"Default template check OK (dwd.status={dwd_status!r})")
PY

echo "=== 1. Build commit-specific PG18 DB and importer images ==="
docker build -t "$INFDB_DB_IMAGE" "$REPO/services/infdb-db"
docker build -t "$INFDB_IMPORT_IMAGE" "$REPO/services/infdb-import"
docker volume create "$UV_CACHE_VOLUME" >/dev/null

echo "=== 2. Fresh README start (infdb.sh start --wait) ==="
setup_instance demo
instance demo bash infdb.sh start --wait --wait-timeout 180
wait_healthy demo

echo "=== 3. Full README public import for demo municipality (${DEMO_SCOPE}) ==="
"$PYTHON_BIN" "$REPO/tests/ci/configure_ci_import.py" \
    --configs "$WORK/demo/configs" \
    --scope "$DEMO_SCOPE" \
    --sources "bkg,basemap,lod2,osm,tabula,zensus_2022,openmeteo" \
    --openmeteo-start "2023-01-01" \
    --openmeteo-end "2023-12-31" \
    --openmeteo-vars "temperature_2m" \
    --uv-cache-volume "$UV_CACHE_VOLUME" \
    --instance demo
instance demo bash infdb.sh import
wait_healthy demo

assert_positive_count "opendata.bkg_vg5000_gem"
assert_positive_count "opendata.scope"
assert_positive_count "opendata.building_view"
assert_positive_count "opendata.tabula_type_elements"
assert_positive_count "opendata.openmeteo_ts_data"

echo "=== 4. Build current commit linear-profile tool images ==="
(
    set -a
    # shellcheck disable=SC1091
    source "$WORK/demo/.env"
    set +a
    export INFDB_NETWORK="infdb-${BASE_NAME}_network"
    export AGS="$DEMO_SCOPE"
    docker compose -f "$WORK/demo/tools/compose.yml" --profile linear build
)

echo "=== 5. Run README Linear Heat Density Demo (tools.py -p linear) ==="
# Run tools.py using the repo venv so all pyinfdb/dotenv dependencies match uv.lock.
instance demo "$PYTHON_BIN" tools/tools.py -p linear -a "$DEMO_SCOPE" -n 1

echo "=== 6. Verify SQL outputs & physical plausibility invariants ==="
assert_positive_count "basedata.buildings"
assert_positive_count "basedata.ways_per_junction"
assert_positive_count "ro_heat.buildings_refurbished_status"
assert_positive_count "ro_heat.annual_heating_demand"
assert_positive_count "linear_heat_density.linear_heat_density"

assert_zero_violations "ro_heat wall/roof/floor non-negative finite" \
    "SELECT count(*) FROM ro_heat.buildings_refurbished_status
     WHERE wall_area < 0 OR roof_area <= 0 OR floor_area <= 0
        OR wall_area = 'NaN'::double precision OR roof_area = 'NaN'::double precision OR floor_area = 'NaN'::double precision
        OR wall_area = 'Infinity'::double precision OR roof_area = 'Infinity'::double precision;"

assert_zero_violations "ro_heat annual heating demand non-negative finite" \
    "SELECT count(*) FROM ro_heat.annual_heating_demand
     WHERE \"heating:demand[kWh]\" IS NULL OR \"heating:demand[kWh]\" < 0
        OR \"heating:demand[kWh]\" = 'NaN'::double precision
        OR \"heating:demand[kWh]\" = 'Infinity'::double precision;"

assert_zero_violations "linear_heat_density non-negative finite" \
    "SELECT count(*) FROM linear_heat_density.linear_heat_density
     WHERE gemeindeschluessel = '${DEMO_SCOPE}'
       AND (total_heat_demand IS NULL OR total_heat_demand < 0
         OR street_length IS NULL OR street_length <= 0
         OR linear_heat_density IS NULL OR linear_heat_density < 0
         OR linear_heat_density = 'NaN'::numeric);"

total_heat=$(psql_instance demo \
    "SELECT round(coalesce(sum(total_heat_demand), 0)::numeric, 2)
     FROM linear_heat_density.linear_heat_density
     WHERE gemeindeschluessel = '${DEMO_SCOPE}';")
echo "  demo: total linear heat demand (${DEMO_SCOPE}) = ${total_heat} kWh/a"
"$PYTHON_BIN" - "$total_heat" <<'PY'
import sys
val = float(sys.argv[1])
if val <= 0:
    raise SystemExit(f"Expected positive total linear heat demand, got {val}")
PY

echo "PASS: README Quick Start + Linear Heat Density Demo E2E succeeded for AGS ${DEMO_SCOPE}"
