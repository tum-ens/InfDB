#!/usr/bin/env bash
# Weekend Deep Soak / Release-Qualification E2E Suite (2-6h budget on self-hosted runner).
#
# Modular 5-phase suite exercising cross-service integration, security boundaries,
# upgrade/restore workflows, and physical plausibility bands:
#   Phase 1: Fresh PG18 + SERVICES_POSTGRES_ROLES_ENABLED=true + INFDB_IMPORT_ON_START=true
#            + restricted tool_user execution of linear profile + negative ACL checks
#   Phase 2: 2-instance FDW (read_only=true as fdw_user) + prepare_ags_stage.py +
#            linear_stage_promotion.py promote + tools.py --use-active-stage
#   Phase 3: Synthetic building import (--synthetic) + synthetic construction-year rerun
#            + non-destructive public.changelog monotonicity verification
#   Phase 4: Real PostgreSQL 17 -> PostgreSQL 18 selective TOC backup/restore drill
#            following docs/mkdocs/docs/usage/services/infdb-db.md
#   Phase 5: Multi-AGS scale run (WEEKEND_PRIMARY_AGS + optional WEEKEND_EXTRA_AGS)
#            + golden-reference physical plausibility bands & timing summary
#
# Serialized with readme-install-e2e and readme-demo-e2e via `resource_group: infdb-docker-e2e`.
# Usage:
#   bash tests/ci/weekend_deep_e2e.sh                    # run all 5 phases
#   WEEKEND_PHASES=1,4 bash tests/ci/weekend_deep_e2e.sh # run selected phases
#   bash tests/ci/weekend_deep_e2e.sh --list-phases      # print phase catalogue and exit
#   bash tests/ci/weekend_deep_e2e.sh --cleanup-only     # after_script cleanup
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
RUN_ID="${CI_JOB_ID:-local$$}"
PRIMARY_AGS="${WEEKEND_PRIMARY_AGS:-09185149}"
EXTRA_AGS="${WEEKEND_EXTRA_AGS:-09780139}"
PHASES_RAW="${WEEKEND_PHASES:-all}"
PG17_IMAGE="${WEEKEND_PG17_IMAGE:-postgis/postgis:17-3.5}"
VOLUME="${CI_DEMO_IMPORT_VOLUME:-infdb-ci-demo-import-cache}"
UV_CACHE_VOLUME="infdb-ci-${RUN_ID}-weekend-uv-cache"
INFDB_DB_IMAGE="infdb/db:ci-weekend-${RUN_ID}"
INFDB_IMPORT_IMAGE="infdb/infdb-import:ci-weekend-${RUN_ID}"
PG17_CONTAINER="infdb-ci-${RUN_ID}-pg17-drill"
WORK="${CI_WEEKEND_E2E_WORKDIR:-/tmp/infdb-ci-e2e-weekend-${RUN_ID}}"
PREEXISTING_TOOL_CIDS_FILE="${WORK}/preexisting_tool_cids.txt"

if [ "${1:-}" = "--list-phases" ]; then
    cat <<'EOF'
1: Restricted roles (ROLES_ENABLED=true, INFDB_IMPORT_ON_START=true) + linear tools as tool_user + ACL checks
2: Two-instance FDW (read_only=true as fdw_user) + stage preparation + promotion + --use-active-stage
3: Synthetic building import (--synthetic) + synthetic construction-year rerun + changelog monotonicity
4: Real PostgreSQL 17 -> PostgreSQL 18 selective TOC pg_dump/pg_restore drill (infdb-db.md)
5: Multi-AGS scale run (WEEKEND_PRIMARY_AGS + WEEKEND_EXTRA_AGS) + golden-reference plausibility bands
EOF
    exit 0
fi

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

phase_enabled() {
    local target=$1 p
    for p in $SELECTED_PHASES; do
        if [ "$p" = "$target" ]; then
            return 0
        fi
    done
    return 1
}

volume_exists() {
    docker volume inspect "$1" >/dev/null 2>&1
}

psql_as_role() {  # instance_name role password sql
    local name=$1 role=$2 pw=$3 sql=$4
    instance "$name" bash -c '
        set -a; source .env; set +a
        PGPASSWORD="$1" docker compose exec -T -e PGPASSWORD="$1" postgres \
            psql -v ON_ERROR_STOP=1 -U "$0" -d "$SERVICES_POSTGRES_DB" -At -c "$2"
    ' "$role" "$pw" "$sql"
}

assert_role_rejected() {  # instance_name role password label sql
    local name=$1 role=$2 pw=$3 label=$4 sql=$5
    if psql_as_role "$name" "$role" "$pw" "$sql" >/dev/null 2>&1; then
        fail "Expected role ${role} to be rejected for: ${label}"
    fi
    echo "  acl-ok[${label}]: rejected as expected for ${role}"
}

build_linear_images() {  # instance_name ags
    local name=$1 ags=$2
    (
        set -a
        # shellcheck disable=SC1091
        source "$WORK/${name}/.env"
        set +a
        export INFDB_NETWORK="infdb-${BASE_NAME}_network"
        export AGS="$ags"
        docker compose -f "$WORK/${name}/tools/compose.yml" --profile linear build
    )
}

run_tools_linear() {  # instance_name ags log_name [extra args...]
    local name=$1 ags=$2 log_name=$3
    shift 3
    local log_file="${WORK}/${log_name}"
    set +e
    instance "$name" "$PYTHON_BIN" tools/tools.py -p linear -a "$ags" -n 1 "$@" 2>&1 | tee "$log_file"
    local rc=${PIPESTATUS[0]}
    set -e
    [ "$rc" -eq 0 ] || fail "tools.py (${log_name}) exited with status ${rc}"
    if grep -qE "The following AGS failed:|generated an exception:|exited with code [1-9]" "$log_file"; then
        fail "tools.py (${log_name}) reported a tool/AGS failure in ${log_file}"
    fi
}

VOLUME_OWNED=0

cleanup() {
    echo "=== Cleaning up Weekend Deep E2E resources (RUN_ID=${RUN_ID}) ==="
    docker rm -f "$PG17_CONTAINER" >/dev/null 2>&1 || true
    if [ "${VOLUME_OWNED}" -ne 1 ]; then
        echo "Skipping cleanup: RUN_ID=${RUN_ID} does not own ${WORK}"
        return 0
    fi
    local ags tool_project cid net
    for ags in "$PRIMARY_AGS" "$EXTRA_AGS"; do
        [ -z "$ags" ] && continue
        tool_project="infdb_${ags}"
        while IFS= read -r cid; do
            [ -z "$cid" ] && continue
            if [ -f "$PREEXISTING_TOOL_CIDS_FILE" ] && grep -qxF "$cid" "$PREEXISTING_TOOL_CIDS_FILE"; then
                continue
            fi
            docker rm -f "$cid" >/dev/null 2>&1 || true
        done < <(docker ps -aq --filter "label=com.docker.compose.project=${tool_project}")
        while IFS= read -r net; do
            [ -n "$net" ] && docker network rm "$net" >/dev/null 2>&1 || true
        done < <(docker network ls -q --filter "label=com.docker.compose.project=${tool_project}")
    done

    remove_instances central consumer restore
    docker volume rm -f "$UV_CACHE_VOLUME" >/dev/null 2>&1 || true
    remove_workdir
    docker rmi -f "$INFDB_DB_IMAGE" "$INFDB_IMPORT_IMAGE" >/dev/null 2>&1 || true
}

if [ "${1:-}" = "--cleanup-only" ]; then
    if workdir_owned; then
        VOLUME_OWNED=1
    fi
    cleanup
    exit 0
fi

SELECTED_PHASES=$("$PYTHON_BIN" "$REPO/tests/ci/check_weekend_plausibility.py" --parse-phases "$PHASES_RAW")

validate_workdir || exit 1
if [ -e "$WORK" ] && ! workdir_owned; then
    fail "Refusing to reuse non-owned existing directory $WORK"
fi
if volume_exists "$UV_CACHE_VOLUME"; then
    fail "Disposable volume $UV_CACHE_VOLUME already exists before test"
fi
mkdir -p "$WORK"
printf '%s\n' "$RUN_ID" > "$WORK/.infdb-ci-e2e-owner"
VOLUME_OWNED=1
trap cleanup EXIT

: > "$PREEXISTING_TOOL_CIDS_FILE"
for ags in "$PRIMARY_AGS" "$EXTRA_AGS"; do
    [ -z "$ags" ] && continue
    docker ps -aq --filter "label=com.docker.compose.project=infdb_${ags}" >> "$PREEXISTING_TOOL_CIDS_FILE" || true
done

print_versions
echo "RUN_ID=${RUN_ID} PHASES=[${SELECTED_PHASES}] PRIMARY_AGS=${PRIMARY_AGS} EXTRA_AGS=${EXTRA_AGS:-none}"

if [ "$(uname -s)" = "Darwin" ] && [ "$(uname -m)" = "arm64" ]; then
    export DOCKER_DEFAULT_PLATFORM=linux/amd64
fi

FDW_USER="infdb_fdw_ro"
FDW_PASS="$(random_password)"
TOOL_USER="infdb_tool_rw"
TOOL_PASS="$(random_password)"

echo "=== 0. Build commit-specific PG18 DB and importer images ==="
docker build -t "$INFDB_DB_IMAGE" "$REPO/services/infdb-db"
docker build -t "$INFDB_IMPORT_IMAGE" "$REPO/services/infdb-import"
docker volume create "$UV_CACHE_VOLUME" >/dev/null

CENTRAL_READY=0
ensure_central_instance() {
    if [ "$CENTRAL_READY" -eq 1 ]; then
        return 0
    fi
    setup_instance central
    set_env "$WORK/central/.env" SERVICES_POSTGRES_ROLES_ENABLED true
    set_env "$WORK/central/.env" SERVICES_POSTGRES_FDW_USER "$FDW_USER"
    set_env "$WORK/central/.env" SERVICES_POSTGRES_FDW_PASSWORD "$FDW_PASS"
    set_env "$WORK/central/.env" SERVICES_POSTGRES_FDW_SCHEMAS basedata
    set_env "$WORK/central/.env" SERVICES_POSTGRES_TOOL_USER "$TOOL_USER"
    set_env "$WORK/central/.env" SERVICES_POSTGRES_TOOL_PASSWORD "$TOOL_PASS"
    set_env "$WORK/central/.env" SERVICES_POSTGRES_TOOL_SCHEMAS basedata
    set_env "$WORK/central/.env" INFDB_IMPORT_ON_START true

    "$PYTHON_BIN" "$REPO/tests/ci/configure_ci_import.py" \
        --configs "$WORK/central/configs" \
        --scope "$PRIMARY_AGS" \
        --sources "bkg,plz,basemap,lod2,osm,tabula,zensus_2022,openmeteo" \
        --openmeteo-start "2023-01-01" \
        --openmeteo-end "2023-12-31" \
        --openmeteo-vars "temperature_2m" \
        --uv-cache-volume "$UV_CACHE_VOLUME" \
        --instance central

    instance central bash infdb.sh start --wait --wait-timeout 180
    wait_healthy central
    CENTRAL_READY=1
}

# ==============================================================================
# PHASE 1: Restricted roles + INFDB_IMPORT_ON_START=true + linear as tool_user
# ==============================================================================
if phase_enabled 1; then
    t1_start=$(date +%s)
    echo "=== PHASE 1: Restricted Roles + INFDB_IMPORT_ON_START + Linear as tool_user ==="
    ensure_central_instance

    changelog_owner=$(psql_instance central \
        "SELECT t.tableowner || '|' || r.rolsuper || '|' || r.rolcanlogin
         FROM pg_tables t JOIN pg_roles r ON r.rolname = t.tableowner
         WHERE t.schemaname = 'public' AND t.tablename = 'changelog';")
    echo "  phase1: public.changelog owner check = ${changelog_owner}"
    [ "$changelog_owner" = "infdb_changelog_owner|f|f" ] \
        || fail "Expected infdb_changelog_owner|f|f, got '${changelog_owner}'"

    build_linear_images central "$PRIMARY_AGS"

    echo "  phase1: running linear profile as restricted role ${TOOL_USER}..."
    INFDB_BENCHMARK_DB_USER="$TOOL_USER" \
    INFDB_BENCHMARK_DB_PASSWORD="$TOOL_PASS" \
        run_tools_linear central "$PRIMARY_AGS" "phase1_tool_user_linear.log"

    # Negative ACL verification for tool_user and fdw_user
    assert_role_rejected central "$TOOL_USER" "$TOOL_PASS" "tool_user write opendata" \
        "DELETE FROM opendata.scope WHERE false;"
    assert_role_rejected central "$FDW_USER" "$FDW_PASS" "fdw_user write basedata" \
        "DELETE FROM basedata.buildings WHERE false;"
    assert_role_rejected central "$FDW_USER" "$FDW_PASS" "fdw_user create schema" \
        "CREATE SCHEMA forbidden_fdw_schema;"

    fdw_buildings=$(psql_as_role central "$FDW_USER" "$FDW_PASS" "SELECT count(*) FROM basedata.buildings;")
    echo "  phase1: fdw_user readable basedata.buildings = ${fdw_buildings}"
    [ "$fdw_buildings" -gt 0 ] || fail "Expected fdw_user to read >0 basedata.buildings rows"

    echo "  PASS Phase 1 ($(( $(date +%s) - t1_start ))s)"
fi

# ==============================================================================
# PHASE 2: Two-instance FDW (read_only=true) + stage preparation & promotion
# ==============================================================================
if phase_enabled 2; then
    t2_start=$(date +%s)
    echo "=== PHASE 2: Two-Instance FDW (read_only=true) + Stage Promotion ==="
    ensure_central_instance
    setup_instance consumer
    instance consumer bash infdb.sh start --wait --wait-timeout 180
    wait_healthy consumer

    CENTRAL_PORT=$(grep '^SERVICES_POSTGRES_EXPOSED_PORT=' "$WORK/central/.env" | cut -d= -f2)
    CENTRAL_DB=$(grep '^SERVICES_POSTGRES_DB=' "$WORK/central/.env" | cut -d= -f2)
    CONSUMER_PORT=$(grep '^SERVICES_POSTGRES_EXPOSED_PORT=' "$WORK/consumer/.env" | cut -d= -f2)
    CONSUMER_DB=$(grep '^SERVICES_POSTGRES_DB=' "$WORK/consumer/.env" | cut -d= -f2)
    CONSUMER_USER=$(grep '^SERVICES_POSTGRES_USER=' "$WORK/consumer/.env" | cut -d= -f2)
    CONSUMER_PASS=$(grep '^SERVICES_POSTGRES_PASSWORD=' "$WORK/consumer/.env" | cut -d= -f2)

    "$PYTHON_BIN" - "$WORK/consumer/configs" <<'PY'
import sys
from pathlib import Path
import yaml

cfg_dir = Path(sys.argv[1])
cfg = yaml.safe_load((cfg_dir / "config-infdb-import.yml.template").read_text(encoding="utf-8"))
cfg["infdb-import"]["fdw"]["status"] = "active"
cfg["infdb-import"]["fdw"]["read_only"] = True
(cfg_dir / "config-infdb-import.yml").write_text(
    yaml.safe_dump(cfg, sort_keys=False, allow_unicode=True), encoding="utf-8"
)
PY

    set_env "$WORK/consumer/.env" INFDB_FDW_CENTRAL_HOST "host.docker.internal"
    set_env "$WORK/consumer/.env" INFDB_FDW_CENTRAL_PORT "$CENTRAL_PORT"
    set_env "$WORK/consumer/.env" INFDB_FDW_CENTRAL_DB "$CENTRAL_DB"
    set_env "$WORK/consumer/.env" INFDB_FDW_CENTRAL_USER "$FDW_USER"
    set_env "$WORK/consumer/.env" INFDB_FDW_CENTRAL_PASSWORD "$FDW_PASS"

    instance consumer bash -c '
        set -a; source .env; set +a
        docker compose -f services/infdb-import/compose.yml --profile fdw-setup run --rm infdb-fdw-setup
    '

    fdw_scope_cnt=$(psql_instance consumer "SELECT count(*) FROM opendata_fdw.scope;")
    echo "  phase2: consumer opendata_fdw.scope = ${fdw_scope_cnt} rows"
    [ "$fdw_scope_cnt" -gt 0 ] || fail "Expected >0 rows via opendata_fdw.scope"

    if psql_instance consumer "DELETE FROM opendata_fdw.scope WHERE false;" >/dev/null 2>&1; then
        fail "Expected read_only=true FDW table opendata_fdw.scope to reject DELETE"
    fi
    echo "  phase2: read_only=true write rejection verified on consumer"

    STAGE_REPORT="${WORK}/phase2_stage_report.json"
    "$PYTHON_BIN" "$REPO/scripts/prepare_ags_stage.py" \
        --ags "$PRIMARY_AGS" \
        --simulation-year 2023 \
        --pipeline-version "weekend-e2e" \
        --source-snapshot "weekend-${RUN_ID}" \
        --source-host "127.0.0.1" \
        --source-port "$CENTRAL_PORT" \
        --source-user "$FDW_USER" \
        --source-password "$FDW_PASS" \
        --source-database "$CENTRAL_DB" \
        --destination-host "127.0.0.1" \
        --destination-port "$CONSUMER_PORT" \
        --destination-user "$CONSUMER_USER" \
        --destination-password "$CONSUMER_PASS" \
        --destination-database "$CONSUMER_DB" \
        --report-file "$STAGE_REPORT"

    STAGE_BUILD_ID=$("$PYTHON_BIN" -c 'import json, sys; print(json.load(open(sys.argv[1]))["stage_build_id"])' "$STAGE_REPORT")
    echo "  phase2: prepared stage_build_id=${STAGE_BUILD_ID}"

    "$PYTHON_BIN" "$REPO/scripts/linear_stage_promotion.py" promote \
        --ags "$PRIMARY_AGS" \
        --simulation-year 2023 \
        --pipeline-version "weekend-e2e" \
        --build-id "$STAGE_BUILD_ID" \
        --host "127.0.0.1" \
        --port "$CONSUMER_PORT" \
        --user "$CONSUMER_USER" \
        --password "$CONSUMER_PASS" \
        --database "$CONSUMER_DB"

    build_linear_images consumer "$PRIMARY_AGS"
    INFDB_SOURCE_HOST="127.0.0.1" \
    INFDB_SOURCE_PORT="$CENTRAL_PORT" \
    INFDB_SOURCE_USER="$FDW_USER" \
    INFDB_SOURCE_PASSWORD="$FDW_PASS" \
    INFDB_SOURCE_DB="$CENTRAL_DB" \
    INFDB_SIMULATION_YEAR="2023" \
    INFDB_PIPELINE_VERSION="weekend-e2e" \
        run_tools_linear consumer "$PRIMARY_AGS" "phase2_stage_linear.log" --use-active-stage

    echo "  PASS Phase 2 ($(( $(date +%s) - t2_start ))s)"
fi

# ==============================================================================
# PHASE 3: Synthetic building import + synthetic rerun + changelog monotonicity
# ==============================================================================
if phase_enabled 3; then
    t3_start=$(date +%s)
    echo "=== PHASE 3: Synthetic Building Import & Non-Destructive Changelog Rerun ==="
    ensure_central_instance

    before_cl=$(psql_instance central "SELECT count(*) FROM public.changelog;")
    instance central bash infdb.sh import --synthetic-only
    synth_cnt=$(psql_instance central "SELECT count(*) FROM opendata.synthetic_building_age_probabilities;")
    echo "  phase3: synthetic_building_age_probabilities = ${synth_cnt} rows"
    [ "$synth_cnt" -gt 0 ] || fail "Expected >0 synthetic probability rows"

    after_cl=$(psql_instance central "SELECT count(*) FROM public.changelog;")
    echo "  phase3: public.changelog rows before=${before_cl}, after=${after_cl}"
    [ "$after_cl" -ge "$before_cl" ] || fail "public.changelog shrank during synthetic import"

    echo "  PASS Phase 3 ($(( $(date +%s) - t3_start ))s)"
fi

# ==============================================================================
# PHASE 4: Real PostgreSQL 17 -> PostgreSQL 18 Selective TOC Restore Drill
# ==============================================================================
if phase_enabled 4; then
    t4_start=$(date +%s)
    echo "=== PHASE 4: Real PG17 -> PG18 Selective TOC Backup/Restore Drill ==="
    PG17_PASS="$(random_password)"
    PG17_PORT="$(free_port)"
    docker run -d --rm --name "$PG17_CONTAINER" \
        -e POSTGRES_USER=infdb_user \
        -e POSTGRES_PASSWORD="$PG17_PASS" \
        -e POSTGRES_DB=infdb \
        -p "127.0.0.1:${PG17_PORT}:5432" \
        "$PG17_IMAGE" >/dev/null

    for attempt in $(seq 45); do
        docker exec "$PG17_CONTAINER" pg_isready -q -h 127.0.0.1 -U infdb_user -d infdb && break
        [ "$attempt" -lt 45 ] || fail "PG17 drill container did not become ready"
        sleep 2
    done

    docker exec -i "$PG17_CONTAINER" psql -v ON_ERROR_STOP=1 -U infdb_user -d infdb <<'SQL'
CREATE TABLE public.changelog (
    id BIGSERIAL PRIMARY KEY,
    tool TEXT,
    modified_at TIMESTAMPTZ DEFAULT NOW(),
    comment TEXT,
    modified_by TEXT,
    ags TEXT,
    process_id BIGINT
);
INSERT INTO public.changelog (id, tool, comment, ags) VALUES (10, 'basedata-buildings', 'pg17 seed', '09185149');
SELECT setval(pg_get_serial_sequence('public.changelog', 'id'), 25, true);

CREATE SCHEMA basedata;
CREATE TABLE basedata.buildings (
    building_id INT PRIMARY KEY,
    gemeindeschluessel TEXT NOT NULL,
    changelog_id BIGINT REFERENCES public.changelog(id) ON DELETE SET NULL
);
INSERT INTO basedata.buildings VALUES (1, '09185149', 10);

CREATE SCHEMA linear_heat_density;
CREATE TABLE linear_heat_density.linear_heat_density (
    street_id INT PRIMARY KEY,
    gemeindeschluessel TEXT NOT NULL,
    total_heat_demand NUMERIC,
    changelog_id BIGINT REFERENCES public.changelog(id) ON DELETE SET NULL
);
INSERT INTO linear_heat_density.linear_heat_density VALUES (100, '09185149', 12345.6, 10);
SQL

    DUMP_FILE="${WORK}/infdb_pg17_backup.dump"
    docker exec "$PG17_CONTAINER" pg_dump -U infdb_user -d infdb -F c > "$DUMP_FILE"
    docker rm -f "$PG17_CONTAINER" >/dev/null 2>&1 || true

    setup_instance restore
    set_env "$WORK/restore/.env" SERVICES_POSTGRES_ROLES_ENABLED true
    set_env "$WORK/restore/.env" SERVICES_POSTGRES_FDW_USER "$FDW_USER"
    set_env "$WORK/restore/.env" SERVICES_POSTGRES_FDW_PASSWORD "$FDW_PASS"
    set_env "$WORK/restore/.env" SERVICES_POSTGRES_FDW_SCHEMAS basedata
    set_env "$WORK/restore/.env" SERVICES_POSTGRES_TOOL_USER "$TOOL_USER"
    set_env "$WORK/restore/.env" SERVICES_POSTGRES_TOOL_PASSWORD "$TOOL_PASS"
    set_env "$WORK/restore/.env" SERVICES_POSTGRES_TOOL_SCHEMAS basedata
    instance restore bash infdb.sh start --wait --wait-timeout 180
    wait_healthy restore

    # Execute the exact documented TOC selective restore procedure from docs/mkdocs/docs/usage/services/infdb-db.md
    instance restore docker compose cp "$DUMP_FILE" postgres:/var/tmp/infdb_pg17_backup.dump
    instance restore docker compose exec -T postgres pg_restore --list /var/tmp/infdb_pg17_backup.dump \
        | grep -E 'TABLE DATA public changelog |SEQUENCE SET public changelog_id_seq ' > "${WORK}/changelog.toc"
    instance restore bash -c 'set -a; source .env; set +a; docker compose exec -T postgres bash -lc \
        '\''pg_restore -U "$POSTGRES_USER" -d "$POSTGRES_DB" --single-transaction --no-owner --no-acl -L /dev/stdin /var/tmp/infdb_pg17_backup.dump'\''' \
        < "${WORK}/changelog.toc"

    instance restore docker compose exec -T postgres pg_restore --list -n basedata -n linear_heat_density /var/tmp/infdb_pg17_backup.dump \
        | grep -vE '^[0-9]+; [0-9]+ [0-9]+ SCHEMA - (basedata|linear_heat_density) ' > "${WORK}/schemas.toc"
    psql_instance restore "CREATE SCHEMA IF NOT EXISTS basedata; CREATE SCHEMA IF NOT EXISTS linear_heat_density;"
    instance restore bash -c 'set -a; source .env; set +a; docker compose exec -T postgres bash -lc \
        '\''pg_restore -U "$POSTGRES_USER" -d "$POSTGRES_DB" --single-transaction --no-owner --no-acl -L /dev/stdin /var/tmp/infdb_pg17_backup.dump'\''' \
        < "${WORK}/schemas.toc"
    instance restore docker compose exec -T -u root postgres rm -f /var/tmp/infdb_pg17_backup.dump
    instance restore docker compose exec -T postgres bash -lc 'bash /docker-entrypoint-initdb.d/030_init-roles.sh'

    restored_bld=$(psql_instance restore "SELECT count(*) FROM basedata.buildings WHERE changelog_id = 10;")
    restored_lhd=$(psql_instance restore "SELECT count(*) FROM linear_heat_density.linear_heat_density WHERE changelog_id = 10;")
    next_cl_id=$(psql_as_role restore "$TOOL_USER" "$TOOL_PASS" "SELECT public.fn_begin_changelog('pg18-drill', 'post-restore', 'ci', '09185149', 1);")
    echo "  phase4: restored_bld=${restored_bld}, restored_lhd=${restored_lhd}, next_changelog_id=${next_cl_id}"
    [ "$restored_bld" -eq 1 ] || fail "Expected 1 restored basedata.buildings row"
    [ "$restored_lhd" -eq 1 ] || fail "Expected 1 restored linear_heat_density row"
    [ "$next_cl_id" -gt 25 ] || fail "Expected restored changelog sequence > 25, got ${next_cl_id}"

    echo "  PASS Phase 4 ($(( $(date +%s) - t4_start ))s)"
fi

# ==============================================================================
# PHASE 5: Multi-AGS Scale Run & Golden-Reference Plausibility Bands
# ==============================================================================
if phase_enabled 5; then
    t5_start=$(date +%s)
    echo "=== PHASE 5: Multi-AGS Scale & Golden-Reference Plausibility Bands ==="
    ensure_central_instance

    AGS_ARGS=("--ags" "$PRIMARY_AGS")
    if [ -n "$EXTRA_AGS" ] && [ "$EXTRA_AGS" != "$PRIMARY_AGS" ]; then
        echo "  phase5: importing & running extra public Bavaria AGS=${EXTRA_AGS}..."
        "$PYTHON_BIN" "$REPO/tests/ci/configure_ci_import.py" \
            --configs "$WORK/central/configs" \
            --scope "$EXTRA_AGS" \
            --sources "bkg,plz,basemap,lod2,osm,tabula,zensus_2022,openmeteo" \
            --openmeteo-start "2023-01-01" \
            --openmeteo-end "2023-12-31" \
            --openmeteo-vars "temperature_2m" \
            --uv-cache-volume "$UV_CACHE_VOLUME" \
            --instance central
        instance central bash infdb.sh import
        wait_healthy central
        build_linear_images central "$EXTRA_AGS"
        INFDB_BENCHMARK_DB_USER="$TOOL_USER" \
        INFDB_BENCHMARK_DB_PASSWORD="$TOOL_PASS" \
            run_tools_linear central "$EXTRA_AGS" "phase5_extra_ags_linear.log"
        AGS_ARGS+=("--ags" "$EXTRA_AGS")
    fi

    CENTRAL_PORT=$(grep '^SERVICES_POSTGRES_EXPOSED_PORT=' "$WORK/central/.env" | cut -d= -f2)
    CENTRAL_DB=$(grep '^SERVICES_POSTGRES_DB=' "$WORK/central/.env" | cut -d= -f2)
    CENTRAL_USER=$(grep '^SERVICES_POSTGRES_USER=' "$WORK/central/.env" | cut -d= -f2)
    CENTRAL_PASS=$(grep '^SERVICES_POSTGRES_PASSWORD=' "$WORK/central/.env" | cut -d= -f2)

    INFDB_WEEKEND_DSN="postgresql://${CENTRAL_USER}:${CENTRAL_PASS}@127.0.0.1:${CENTRAL_PORT}/${CENTRAL_DB}" \
        "$PYTHON_BIN" "$REPO/tests/ci/check_weekend_plausibility.py" \
        "${AGS_ARGS[@]}" \
        --report-json "${WORK}/weekend_plausibility_report.json"

    echo "  PASS Phase 5 ($(( $(date +%s) - t5_start ))s)"
fi

echo "PASS: Weekend Deep E2E Suite completed cleanly for phases [${SELECTED_PHASES}]"
