#!/usr/bin/env bash
# End-to-end README installation, PostgreSQL 18 stack, multi-package import, and shared-volume
# regression test for the self-hosted CI runner (or local Docker).
#
# Pass `--cleanup-only` (used by GitLab `after_script`) to tear down all disposable Docker
# resources and the deterministic scratch directory for the current CI_JOB_ID even after a timeout.
#
# Scenarios covered:
#   1. Fresh README install (`infdb.sh start --wait`) with no pre-existing volume or DB container;
#      verifies on-demand creation of the external shared import volume.
#   2. Live PostgreSQL 18 + PostGIS + pgRouting + TimescaleDB + 3DCityDB 5.1.4 pytest suite and
#      fail-fast PG17 data-directory upgrade guard (exit 64).
#   3. First `infdb.sh import` (Package 1: bkg + tabula for Neuburg a. d. Donau, AGS 09185149)
#      against the running DB; verifies exit code 0, postgres stays running, and tables populated.
#   4. Second `infdb.sh import` against the ALREADY-RUNNING DB & warm cache, adding another data
#      package (openmeteo 2-day window -> TimescaleDB hypertable); verifies same DB container stays
#      running and all expected tables contain rows.
#   5. Multi-instance shared import volume survival: instance B attaches to the same shared volume,
#      stops (`down`), and instance A runs `infdb.sh remove db` (`down -v`); verifies A's DB volume
#      is deleted while B's DB volume AND the shared import cache volume survive intact.
#   6. Cold-start `infdb.sh import` on stopped instance B (no DB container running beforehand);
#      verifies `cmd_import` starts DB (`--wait`), imports cleanly from the warm shared cache,
#      exits 0, and populates B's DB identically.
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
RUN_ID="${CI_JOB_ID:-local$$}"
SCOPE="${E2E_SCOPE:-09185149}"
VOLUME="infdb-ci-${RUN_ID}-import-data"
UV_CACHE_VOLUME="infdb-ci-${RUN_ID}-uv-cache"
INFDB_DB_IMAGE="infdb/db:ci-${RUN_ID}"
INFDB_IMPORT_IMAGE="infdb/infdb-import:ci-${RUN_ID}"
WORK="${CI_E2E_WORKDIR:-/tmp/infdb-ci-e2e-${RUN_ID}}"

# shellcheck source=tests/ci/lib_instances.sh
source "$REPO/tests/ci/lib_instances.sh"

# Use the repository's venv python if available, otherwise fall back to python3.
PYTHON_BIN="python3"
if [ -x "$REPO/.venv/bin/python" ]; then
    PYTHON_BIN="$REPO/.venv/bin/python"
fi

fail() {
    echo "FAIL: $*" >&2
    exit 1
}

volume_exists() {
    docker volume inspect "$1" >/dev/null 2>&1
}

assert_positive_count() {  # instance schema.table
    local inst=$1 tbl=$2 cnt
    cnt=$(psql_instance "$inst" "SELECT count(*) FROM ${tbl};")
    echo "  ${inst}: ${tbl} = ${cnt} rows"
    if ! [[ "$cnt" =~ ^[0-9]+$ ]] || [ "$cnt" -le 0 ]; then
        fail "Expected >0 rows in ${tbl} on instance ${inst}, got '${cnt}'"
    fi
}

VOLUME_OWNED=0

cleanup() {
    echo "=== Cleaning up CI E2E resources (RUN_ID=${RUN_ID}) ==="
    if [ "${VOLUME_OWNED}" -ne 1 ]; then
        echo "Skipping cleanup: RUN_ID=${RUN_ID} does not own ${WORK}"
        return 0
    fi
    remove_instances a b
    remove_workdir
    docker volume rm -f "$VOLUME" "$UV_CACHE_VOLUME" >/dev/null 2>&1 || true
    docker rmi -f "$INFDB_DB_IMAGE" "$INFDB_IMPORT_IMAGE" >/dev/null 2>&1 || true
}

if [ "${1:-}" = "--cleanup-only" ]; then
    if workdir_owned; then
        VOLUME_OWNED=1
    fi
    cleanup
    exit 0
fi

validate_workdir || exit 1
if [ -e "$WORK" ] && ! workdir_owned; then
    fail "Refusing to reuse non-owned existing directory $WORK"
fi
if volume_exists "$VOLUME"; then
    fail "Disposable volume $VOLUME already exists before test"
fi
if volume_exists "$UV_CACHE_VOLUME"; then
    fail "Disposable volume $UV_CACHE_VOLUME already exists before test"
fi
mkdir -p "$WORK"
printf '%s\n' "$RUN_ID" > "$WORK/.infdb-ci-e2e-owner"
VOLUME_OWNED=1
trap cleanup EXIT

print_versions
echo "RUN_ID=${RUN_ID} SCOPE=${SCOPE} VOLUME=${VOLUME}"

# Align host architecture on Apple Silicon with infdb.sh so built images match runtime platform.
if [ "$(uname -s)" = "Darwin" ] && [ "$(uname -m)" = "arm64" ]; then
    export DOCKER_DEFAULT_PLATFORM=linux/amd64
fi

echo "=== 0. Build commit-specific PG18 DB and importer images ==="
docker build -t "$INFDB_DB_IMAGE" "$REPO/services/infdb-db"
docker build -t "$INFDB_IMPORT_IMAGE" "$REPO/services/infdb-import"
docker volume create "$UV_CACHE_VOLUME" >/dev/null

echo "=== 1. Fresh README install on instance A (no pre-existing volume or DB) ==="
setup_instance a
instance a bash infdb.sh start --wait --wait-timeout 180
volume_exists "$VOLUME" || fail "infdb.sh start did not create shared volume $VOLUME"
owner=$(docker volume inspect -f '{{ index .Labels "com.docker.compose.project" }}' "$VOLUME")
[ -z "$owner" ] || fail "Shared volume is owned by compose project '$owner', expected external"
wait_healthy a

CID_A_BEFORE=$(instance a docker compose ps -q postgres)
[ -n "$CID_A_BEFORE" ] || fail "Instance A postgres container ID is empty"

echo "=== 2. Live PostgreSQL 18 + 3DCityDB 5.1.4 pytest & PG17 upgrade guard ==="
(
    set -a
    # shellcheck disable=SC1091
    source "$WORK/a/.env"
    set +a
    INFDB_REQUIRE_PG18_STACK_TESTS=1 \
    SERVICES_POSTGRES_HOST=127.0.0.1 \
    "$PYTHON_BIN" -m pytest -q "$REPO/tests/integration/test_pg18_stack.py"
)

PG17_GUARD_DIR="$WORK/pg17-guard"
mkdir -p "$PG17_GUARD_DIR"
printf '17\n' > "$PG17_GUARD_DIR/PG_VERSION"
guard_rc=0
docker run --rm -e PGDATA=/pg17 -v "$PG17_GUARD_DIR:/pg17:ro" "$INFDB_DB_IMAGE" postgres >/dev/null 2>&1 || guard_rc=$?
[ "$guard_rc" -eq 64 ] || fail "Expected PG17 entrypoint guard exit 64, got $guard_rc"
docker run --rm -e PGDATA=/pg17 -v "$PG17_GUARD_DIR:/pg17:ro" "$INFDB_DB_IMAGE" postgres --version >/dev/null \
    || fail "Expected 'postgres --version' to succeed even on a PG17 volume"

echo "=== 3. README import #1 on running instance A (Package 1: bkg + tabula) ==="
"$PYTHON_BIN" "$REPO/tests/ci/configure_ci_import.py" \
    --configs "$WORK/a/configs" \
    --scope "$SCOPE" \
    --sources "bkg,tabula" \
    --uv-cache-volume "$UV_CACHE_VOLUME" \
    --instance a
instance a bash infdb.sh import
wait_healthy a
assert_positive_count a "opendata.bkg_vg5000_gem"
assert_positive_count a "opendata.scope"
assert_positive_count a "opendata.tabula_type_elements"
assert_positive_count a "opendata.tabula_materials"
assert_positive_count a "opendata.tabula_layers"
psql_instance a "SELECT to_regclass('opendata.building_view') IS NOT NULL;" | grep -qx "t" \
    || fail "Expected opendata.building_view to exist after import #1"

echo "=== 4. Multi-package import #2 on ALREADY-RUNNING instance A (+openmeteo hypertable) ==="
"$PYTHON_BIN" "$REPO/tests/ci/configure_ci_import.py" \
    --configs "$WORK/a/configs" \
    --scope "$SCOPE" \
    --sources "bkg,tabula,openmeteo" \
    --openmeteo-start "2024-01-01" \
    --openmeteo-end "2024-01-02" \
    --openmeteo-vars "temperature_2m" \
    --uv-cache-volume "$UV_CACHE_VOLUME" \
    --instance a
instance a bash infdb.sh import
wait_healthy a
CID_A_AFTER=$(instance a docker compose ps -q postgres)
[ "$CID_A_BEFORE" = "$CID_A_AFTER" ] || fail "Instance A postgres container was recreated during imports"
assert_positive_count a "opendata.bkg_vg5000_gem"
assert_positive_count a "opendata.tabula_type_elements"
assert_positive_count a "opendata.openmeteo_ts_metadata"
assert_positive_count a "opendata.openmeteo_ts_data"
psql_instance a "SELECT count(*) FROM timescaledb_information.hypertables WHERE hypertable_schema = 'opendata' AND hypertable_name = 'openmeteo_ts_data';" | grep -qx "1" \
    || fail "Expected opendata.openmeteo_ts_data to be a TimescaleDB hypertable"

echo "=== 5. Shared import volume survives removal of instance A (multi-instance regression) ==="
setup_instance b
"$PYTHON_BIN" "$REPO/tests/ci/configure_ci_import.py" \
    --configs "$WORK/b/configs" \
    --scope "$SCOPE" \
    --sources "bkg,tabula" \
    --uv-cache-volume "$UV_CACHE_VOLUME" \
    --instance b
instance b bash infdb.sh start --wait --wait-timeout 180
wait_healthy b

# Verify B sees cached files downloaded by A inside the shared external volume.
instance b docker compose exec -T postgres test -d /workspaces/data/opendata/tabula \
    || fail "Instance B does not see cached tabula directory in shared volume"

# Stop B (`down`) so no container references $VOLUME, then remove A including volumes (`down -v`).
instance b bash infdb.sh stop
instance a bash infdb.sh remove db
volume_exists "ci-${RUN_ID}-a-db-data" && fail "infdb.sh remove db did not delete instance A's DB volume"
volume_exists "ci-${RUN_ID}-b-db-data" || fail "infdb.sh stop deleted instance B's DB volume"
volume_exists "$VOLUME" || fail "Removing instance A deleted the shared import volume $VOLUME"

echo "=== 6. Cold-start infdb.sh import on stopped instance B (no running DB, warm shared cache) ==="
[ -z "$(instance b docker compose ps -q postgres)" ] || fail "Expected instance B postgres to be stopped before cold-start import"
instance b bash infdb.sh import
wait_healthy b
assert_positive_count b "opendata.bkg_vg5000_gem"
assert_positive_count b "opendata.scope"
assert_positive_count b "opendata.tabula_type_elements"
assert_positive_count b "opendata.tabula_materials"

echo "PASS: PG18 README install, multi-package import, and shared import volume E2E succeeded"
