#!/usr/bin/env bash
# Weekend Deep Soak / Release-Qualification E2E Suite (up to 60h with the whole-state Phase 5, on self-hosted runner).
#
# Modular 5-phase suite exercising cross-service integration, security boundaries,
# upgrade/restore workflows, and multi-AGS runs with the data-quality checks on:
#   Phase 1: Fresh PG18 + SERVICES_POSTGRES_ROLES_ENABLED=true + INFDB_IMPORT_ON_START=true
#            + restricted tool_user execution of linear profile + TCP ACL checks (SQLSTATE 42501)
#   Phase 2: 2-instance FDW (read_only=true as fdw_user) + prepare_ags_stage.py +
#            linear_stage_promotion.py promote + tools.py --use-active-stage
#   Phase 3: Synthetic building import (--synthetic-only) + synthetic construction-year rerun
#            + non-destructive public.changelog monotonicity & sentinel survival verification
#   Phase 4: Real PostgreSQL 17 -> PostgreSQL 18 selective TOC backup/restore drill
#            following docs/mkdocs/docs/usage/services/infdb-db.md
#   Phase 5: Multi-AGS scale run (all AGS of WEEKEND_STATE, default 09 = Bavaria; with WEEKEND_STATE=""
#            WEEKEND_PRIMARY_AGS + optional WEEKEND_EXTRA_AGS)
#            with the data-quality checks switched on & evidence report
#
# Serialized with readme-install-e2e and readme-demo-e2e via `resource_group: infdb-docker-e2e`.
# Usage:
#   bash tests/ci/weekend_deep_e2e.sh                    # run all 5 phases
#   WEEKEND_PHASES=1,4 bash tests/ci/weekend_deep_e2e.sh # run selected phases
#   WEEKEND_STATE="" bash tests/ci/weekend_deep_e2e.sh   # Phase 5: only PRIMARY/EXTRA AGS, not the whole state
#   CI_DEMO_IMPORT_VOLUME=infdb-ci-my-cache bash tests/ci/weekend_deep_e2e.sh # manual cache override (disallowed on schedule)
#   bash tests/ci/weekend_deep_e2e.sh --list-phases      # print phase catalogue and exit
#   bash tests/ci/weekend_deep_e2e.sh --cleanup-only     # after_script cleanup
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
RUN_ID="${CI_JOB_ID:-local$$}"
PRIMARY_AGS="${WEEKEND_PRIMARY_AGS:-09185149}"
# Preserve an explicitly empty WEEKEND_EXTRA_AGS="" opt-out (do not use `:-`).
EXTRA_AGS="${WEEKEND_EXTRA_AGS-09780139}"
# Phase 5 runs every AGS of this federal state (09 = Bavaria). Set WEEKEND_STATE="" to run only
# PRIMARY_AGS + EXTRA_AGS instead (much faster).
STATE_PREFIX="${WEEKEND_STATE-09}"
PHASES_RAW="${WEEKEND_PHASES:-all}"
PG17_IMAGE="${WEEKEND_PG17_IMAGE:-postgis/postgis:17-3.5}"
if [ -n "${CI_DEMO_IMPORT_VOLUME:-}" ]; then
    VOLUME="$CI_DEMO_IMPORT_VOLUME"
    IMPORT_VOLUME_DISPOSABLE=0
else
    VOLUME="infdb-ci-${RUN_ID}-weekend-import-data"
    IMPORT_VOLUME_DISPOSABLE=1
fi
PGOSM_VOLUME="infdb-ci-${RUN_ID}-weekend-pgosm-data"
PGOSM_CONTAINER="infdb-ci-${RUN_ID}-pgosm"
UV_CACHE_VOLUME="infdb-ci-${RUN_ID}-weekend-uv-cache"
INFDB_DB_IMAGE="infdb/db:ci-weekend-${RUN_ID}"
INFDB_IMPORT_IMAGE="infdb/infdb-import:ci-weekend-${RUN_ID}"
PG17_CONTAINER="infdb-ci-${RUN_ID}-pg17-drill"
WORK="${CI_WEEKEND_E2E_WORKDIR:-/tmp/infdb-ci-e2e-weekend-${RUN_ID}}"
REPORT_PATH="${CI_WEEKEND_E2E_REPORT:-${REPO}/weekend-e2e-report.json}"

if [ "${1:-}" = "--list-phases" ]; then
    cat <<'EOF'
1: Restricted roles (ROLES_ENABLED=true, INFDB_IMPORT_ON_START=true) + linear tools as tool_user + TCP ACL checks
2: Two-instance FDW (read_only=true as fdw_user) + stage preparation + promotion + --use-active-stage
3: Synthetic building import (--synthetic-only) + synthetic construction-year rerun + changelog monotonicity
4: Real PostgreSQL 17 -> PostgreSQL 18 selective TOC pg_dump/pg_restore drill (infdb-db.md)
5: Multi-AGS scale run (all AGS of WEEKEND_STATE, default 09 = Bavaria; or PRIMARY/EXTRA AGS) with the data-quality checks on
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

env_get() {  # env_file key
    local file=$1 key=$2
    grep -m1 "^${key}=" "$file" | cut -d= -f2-
}

tool_project_prefix() {  # instance_name
    printf 'infdb_ci_%s_%s\n' "$RUN_ID" "$1"
}

tool_project_name() {  # instance_name ags
    printf '%s_%s\n' "$(tool_project_prefix "$1")" "$2"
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

volume_owned_by_run() {
    local label
    label=$(docker volume inspect -f '{{index .Labels "infdb.ci.run_id"}}' "$1" 2>/dev/null || true)
    [ "$label" = "$RUN_ID" ]
}

create_disposable_volume() {
    docker volume create --label "infdb.ci.weekend=1" --label "infdb.ci.run_id=${RUN_ID}" "$1" >/dev/null
}

remove_owned_volume() {
    local vol=$1
    if ! volume_exists "$vol"; then
        return 0
    fi
    if ! volume_owned_by_run "$vol"; then
        echo "Skipping volume removal for ${vol}: not owned by RUN_ID=${RUN_ID}" >&2
        return 0
    fi
    if ! docker volume rm -f "$vol" >/dev/null 2>&1 || volume_exists "$vol"; then
        echo "WARN: failed to remove disposable volume ${vol} (RUN_ID=${RUN_ID})" >&2
        return 1
    fi
    return 0
}

# Execute SQL over the container's bridge IP (not 127.0.0.1 trust) so scram-sha-256 password auth is enforced.
psql_as_role() {  # instance_name role password sql
    local name=$1 role=$2 pw=$3 sql=$4
    instance "$name" bash -c '
        set -a; source .env; set +a
        docker compose exec -T -e PGPASSWORD="$1" postgres bash -lc '\''
            pg_ip=$(hostname -i | awk "{print \$1}")
            exec psql -h "$pg_ip" -v ON_ERROR_STOP=1 -v VERBOSITY=verbose \
                -U "$1" -d "$2" -At -c "$3"
        '\'' _ "$0" "$SERVICES_POSTGRES_DB" "$2"
    ' "$role" "$pw" "$sql"
}

assert_role_login() {  # instance_name role password
    local name=$1 role=$2 pw=$3 actual bad_out bad_rc
    actual=$(psql_as_role "$name" "$role" "$pw" "SELECT current_user;")
    if [ "$actual" != "$role" ]; then
        fail "Expected TCP login as '${role}' on ${name}, got '${actual}'"
    fi
    # Negative password control: verify TCP auth is enforced (not pg_hba trust).
    set +e
    bad_out=$(psql_as_role "$name" "$role" "wrong-${pw}" "SELECT 1;" 2>&1)
    bad_rc=$?
    set -e
    if [ "$bad_rc" -eq 0 ] || ! printf '%s\n' "$bad_out" | grep -qE "28P01|password authentication failed"; then
        fail "Expected wrong password for '${role}' on ${name} to fail with 28P01, got rc=${bad_rc}: ${bad_out}"
    fi
    echo "  acl-login-ok[${name}]: verified TCP password auth for ${role}"
}

# Require both a non-zero exit code AND an expected PostgreSQL SQLSTATE (e.g. 42501 or 25006).
assert_role_rejected() {  # instance_name role password label expected_sqlstate_regex sql
    local name=$1 role=$2 pw=$3 label=$4 expected_regex=$5 sql=$6
    local out rc
    set +e
    out=$(psql_as_role "$name" "$role" "$pw" "$sql" 2>&1)
    rc=$?
    set -e
    if [ "$rc" -eq 0 ]; then
        fail "Expected role ${role} to be rejected for: ${label}"
    fi
    if ! printf '%s\n' "$out" | grep -qE "$expected_regex"; then
        fail "Role ${role} failed for unexpected reason on '${label}' (expected /${expected_regex}/): ${out}"
    fi
    echo "  acl-ok[${label}]: rejected with expected SQLSTATE for ${role}"
}

build_linear_images() {  # instance_name ags
    local name=$1 ags=$2 proj
    proj=$(tool_project_name "$name" "$ags")
    (
        set -a
        # shellcheck disable=SC1091
        source "$WORK/${name}/.env"
        set +a
        export INFDB_NETWORK="infdb-${BASE_NAME}_network"
        export AGS="$ags"
        docker compose -f "$WORK/${name}/tools/compose.yml" -p "$proj" --profile linear build
    )
}

run_tools_cmd() {  # instance_name ags log_name [tools.py args...]
    local name=$1 ags=$2 log_name=$3 prefix
    shift 3
    prefix=$(tool_project_prefix "$name")
    local log_file="${WORK}/${log_name}"
    set +e
    INFDB_TOOLS_COMPOSE_PROJECT_PREFIX="$prefix" \
        instance "$name" "$PYTHON_BIN" tools/tools.py "$@" 2>&1 | tee "$log_file"
    local rc=${PIPESTATUS[0]}
    set -e
    [ "$rc" -eq 0 ] || fail "tools.py (${log_name}) exited with status ${rc}"
    if grep -qE "The following AGS failed:|generated an exception:|exited with code [1-9]" "$log_file"; then
        fail "tools.py (${log_name}) reported a tool/AGS failure in ${log_file}"
    fi
}

run_tools_linear() {  # instance_name ags log_name [extra args...]
    local name=$1 ags=$2 log_name=$3
    shift 3
    run_tools_cmd "$name" "$ags" "$log_name" -p linear -a "$ags" -n 1 "$@"
}

run_tools_linear_keep_going() {  # same arguments as run_tools_linear; returns 1 instead of stopping the suite
    # run_tools_cmd ends with `fail` (exit); in a subshell that only ends the subshell.
    # The failure stays in the log and the caller reports it at the end, so the other AGS still run.
    ( run_tools_linear "$@" )
}

EVIDENCE_FILE="${WORK}/evidence.jsonl"
CHECKS_FILE="${WORK}/checks.jsonl"
COMPLETED_PHASES=()
record_check() {  # check_id phase_num
    local check_id=$1 phase_num=$2
    "$PYTHON_BIN" - "$CHECKS_FILE" "$check_id" "$phase_num" <<'PY'
import json, sys
path, check_id, phase_num = sys.argv[1:4]
with open(path, "a", encoding="utf-8") as handle:
    handle.write(json.dumps({"id": check_id, "phase": int(phase_num), "passed": True}) + "\n")
PY
}

record_phase_evidence() {  # phase_num duration_s json_details
    local phase_num=$1 duration_s=$2 details_json=$3
    COMPLETED_PHASES+=("$phase_num")
    "$PYTHON_BIN" - "$EVIDENCE_FILE" "$phase_num" "$duration_s" "$details_json" <<'PY'
import json, sys
path, phase_num, duration_s, details_raw = sys.argv[1:5]
entry = {
    "phase": int(phase_num),
    "status": "pass",
    "duration_s": int(duration_s),
    "details": json.loads(details_raw),
}
with open(path, "a", encoding="utf-8") as handle:
    handle.write(json.dumps(entry) + "\n")
PY
}

write_final_report() {  # status
    local overall_status=$1
    [ -d "$WORK" ] || return 0
    "$PYTHON_BIN" - "$REPORT_PATH" "$RUN_ID" "$overall_status" "$SELECTED_PHASES" "$EVIDENCE_FILE" "$CHECKS_FILE" "${CI_COMMIT_SHA:-local}" "${DB_IMAGE_ID:-}" "${IMPORT_IMAGE_ID:-}" "$VOLUME" "$IMPORT_VOLUME_DISPOSABLE" "$PGOSM_VOLUME" "${CI_PIPELINE_SOURCE:-local}" <<'PY'
import json, sys
from pathlib import Path

(
    report_path,
    run_id,
    overall_status,
    selected_raw,
    evidence_path,
    checks_path,
    commit_sha,
    db_image_id,
    import_image_id,
    import_volume,
    import_volume_disposable,
    pgosm_volume,
    pipeline_source,
) = sys.argv[1:14]
selected = [int(x) for x in selected_raw.split() if x.strip()]
phases = []
ev = Path(evidence_path)
if ev.exists():
    for line in ev.read_text(encoding="utf-8").splitlines():
        if line.strip():
            phases.append(json.loads(line))
checks = []
ch = Path(checks_path)
if ch.exists():
    for line in ch.read_text(encoding="utf-8").splitlines():
        if line.strip():
            checks.append(json.loads(line))
completed = [p["phase"] for p in phases if p.get("status") == "pass"]
report = {
    "run_id": run_id,
    "commit_sha": commit_sha,
    "db_image_id": db_image_id,
    "import_image_id": import_image_id,
    "pipeline_source": pipeline_source,
    "import_volume": import_volume,
    "import_volume_disposable": import_volume_disposable == "1",
    "pgosm_volume": pgosm_volume,
    "status": overall_status,
    "selected_phases": selected,
    "completed_phases": completed,
    "checks": checks,
    "phases": phases,
}
Path(report_path).write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
PY
}

VOLUME_OWNED=0
SUITE_PASSED=0

prune_unused_ci_networks() {
    # Only run daemon-wide network prune inside CI (where weekend-deep-e2e holds
    # exclusive resource_group: infdb-docker-e2e) so manual local runs never remove
    # unrelated empty networks on a developer workstation.
    if [ "${CI:-}" = "true" ]; then
        docker network prune -f >/dev/null 2>&1 || true
    fi
}

ensure_host_psql() {
    if command -v psql >/dev/null 2>&1; then
        return 0
    fi
    local inst pg_cid="" pg_image=""
    for inst in consumer central; do
        if [ -d "$WORK/$inst" ]; then
            pg_cid=$(instance "$inst" docker compose ps -q postgres 2>/dev/null || true)
            if [ -n "$pg_cid" ]; then
                pg_image=$(docker inspect -f '{{.Config.Image}}' "$pg_cid" 2>/dev/null || true)
                [ -n "$pg_image" ] && break
            fi
        fi
    done
    pg_image=${pg_image:-postgres:18}
    mkdir -p "$WORK/bin"
    cat > "$WORK/bin/psql" <<EOF
#!/usr/bin/env bash
set -euo pipefail
exec docker run --rm -i --network host -e PGPASSWORD -e PGSSLMODE -e PGOPTIONS "${pg_image}" psql "\$@"
EOF
    chmod +x "$WORK/bin/psql"
    export PATH="$WORK/bin:$PATH"
    echo "  psql-shim: installed Docker fallback (${pg_image}) at ${WORK}/bin/psql"
}

# Exit code for "everything passed, but a warn-level data-quality check flagged rows".
# .gitlab-ci.yml lists it under allow_failure:exit_codes, so GitLab shows the job orange instead of green.
WARN_EXIT_CODE=42

count_warn_findings() {
    # Count warn-level data-quality checks that flagged rows in the given JUnit reports.
    "$PYTHON_BIN" -I - "$@" <<'PY'
import re
import sys
from pathlib import Path

flagged = re.compile(r'<testcase [^>]*name="\[warn\][^"]*">\s*<failure')
print(sum(len(flagged.findall(Path(p).read_text(encoding="utf-8"))) for p in sys.argv[1:]))
PY
}

cleanup() {
    set +e
    echo "=== Cleaning up Weekend Deep E2E resources (RUN_ID=${RUN_ID}) ==="
    if [ "${VOLUME_OWNED}" -ne 1 ]; then
        echo "Skipping cleanup: RUN_ID=${RUN_ID} does not own ${WORK}"
        return 0
    fi
    if [ "${SUITE_PASSED}" -ne 1 ]; then
        if [ -n "${SELECTED_PHASES:-}" ]; then
            write_final_report "failed" >/dev/null 2>&1 || true
        elif [ ! -f "$REPORT_PATH" ]; then
            "$PYTHON_BIN" -c 'import json, sys; from pathlib import Path; Path(sys.argv[1]).write_text(json.dumps({"run_id": sys.argv[2], "status": "aborted"}, indent=2) + "\n", encoding="utf-8")' "$REPORT_PATH" "$RUN_ID" >/dev/null 2>&1 || true
        fi
    fi

    docker rm -f "$PG17_CONTAINER" "$PGOSM_CONTAINER" >/dev/null 2>&1 || true

    local inst ags tool_project cid net cleanup_failed=0
    for inst in central consumer; do
        for ags in "$PRIMARY_AGS" "$EXTRA_AGS"; do
            [ -z "$ags" ] && continue
            tool_project=$(tool_project_name "$inst" "$ags")
            while IFS= read -r cid; do
                [ -n "$cid" ] && docker rm -f "$cid" >/dev/null 2>&1 || true
            done < <(docker ps -aq --filter "label=com.docker.compose.project=${tool_project}")
            while IFS= read -r net; do
                [ -n "$net" ] && docker network rm "$net" >/dev/null 2>&1 || true
            done < <(docker network ls -q --filter "label=com.docker.compose.project=${tool_project}")
        done
    done

    # Keep the data-quality reports for CI; the instance copies they are written to are removed below.
    local reports=("$WORK"/*/tools/*/checks/reports/*.xml)
    local warn_findings=0
    if [ -e "${reports[0]}" ]; then
        mkdir -p "$REPO/silent-checks-reports"
        cp "${reports[@]}" "$REPO/silent-checks-reports/"
        warn_findings=$(count_warn_findings "${reports[@]}" 2>/dev/null || echo 0)
    fi

    remove_instances central consumer restore
    # Remove any leftover Phase-2 fdw-setup compose network and (in CI) reclaim unused
    # Docker bridge subnets so repeated E2E runs do not hit Docker's address-pool ceiling.
    while IFS= read -r net; do
        [ -n "$net" ] && docker network rm "$net" >/dev/null 2>&1 || true
    done < <(docker network ls -q --filter "label=com.docker.compose.project=ci-${RUN_ID}-consumer-fdw")
    prune_unused_ci_networks
    if [ "$IMPORT_VOLUME_DISPOSABLE" -eq 1 ]; then
        remove_owned_volume "$VOLUME" || cleanup_failed=1
    fi
    remove_owned_volume "$PGOSM_VOLUME" || cleanup_failed=1
    remove_owned_volume "$UV_CACHE_VOLUME" || cleanup_failed=1
    if [ "$cleanup_failed" -eq 0 ]; then
        remove_workdir
    else
        echo "WARN: retaining ${WORK} ownership marker so after_script --cleanup-only can retry volume cleanup" >&2
    fi
    docker rmi -f "$INFDB_DB_IMAGE" "$INFDB_IMPORT_IMAGE" >/dev/null 2>&1 || true
    if [ "$cleanup_failed" -ne 0 ] && [ "${SUITE_PASSED}" -eq 1 ]; then
        exit 1
    fi
    # Only a clean run can end orange: a real failure keeps its own exit code.
    if [ "${SUITE_PASSED}" -eq 1 ] && [ "${warn_findings}" -gt 0 ]; then
        echo "WARN: ${warn_findings} warn-level data-quality check(s) flagged rows; exiting ${WARN_EXIT_CODE} (job shows a warning)"
        exit "${WARN_EXIT_CODE}"
    fi
    return "$cleanup_failed"
}

if [ "${1:-}" = "--cleanup-only" ]; then
    if workdir_owned; then
        VOLUME_OWNED=1
    fi
    cleanup
    exit $?
fi

SELECTED_PHASES=$("$PYTHON_BIN" "$REPO/tests/ci/weekend_phases.py" --parse-phases "$PHASES_RAW")

# Validate AGS identifiers strictly to prevent SQL injection or misconfigured lists.
[[ "$PRIMARY_AGS" =~ ^[0-9]{8}$ ]] || fail "WEEKEND_PRIMARY_AGS must be an 8-digit AGS, got '${PRIMARY_AGS}'"
if [ -n "$EXTRA_AGS" ]; then
    [[ "$EXTRA_AGS" =~ ^[0-9]{8}$ ]] || fail "WEEKEND_EXTRA_AGS must be an 8-digit AGS or empty, got '${EXTRA_AGS}'"
fi

if [ -n "$STATE_PREFIX" ]; then
    [[ "$STATE_PREFIX" =~ ^[0-9]{2}$ ]] || fail "WEEKEND_STATE must be a 2-digit federal-state prefix or empty, got '${STATE_PREFIX}'"
fi

# Scheduled release-qualification runs MUST execute all 5 phases and a whole state (or 2 distinct municipalities).
if [ "${CI_PIPELINE_SOURCE:-}" = "schedule" ]; then
    [ "$SELECTED_PHASES" = "1 2 3 4 5" ] \
        || fail "Scheduled weekend qualification requires all phases (1 2 3 4 5), got '${SELECTED_PHASES}'"
    [ -n "$STATE_PREFIX" ] || { [ -n "$EXTRA_AGS" ] && [ "$EXTRA_AGS" != "$PRIMARY_AGS" ]; } \
        || fail "Scheduled weekend qualification requires two distinct AGSs (PRIMARY=${PRIMARY_AGS}, EXTRA=${EXTRA_AGS:-empty})"
    [ "$IMPORT_VOLUME_DISPOSABLE" -eq 1 ] \
        || fail "Scheduled weekend qualification requires a fresh disposable import volume (unset CI_DEMO_IMPORT_VOLUME)"
fi
if [ "$IMPORT_VOLUME_DISPOSABLE" -eq 0 ]; then
    [[ "$VOLUME" =~ ^infdb-ci-[A-Za-z0-9_.-]+$ ]] \
        || fail "Manual CI_DEMO_IMPORT_VOLUME override must start with 'infdb-ci-', got '${VOLUME}'"
fi

validate_workdir || exit 1
if [ -e "$WORK" ] && ! workdir_owned; then
    fail "Refusing to reuse non-owned existing directory $WORK"
fi
if [ "$IMPORT_VOLUME_DISPOSABLE" -eq 1 ] && volume_exists "$VOLUME"; then
    fail "Disposable import volume $VOLUME already exists before test"
fi
if volume_exists "$PGOSM_VOLUME"; then
    fail "Disposable pgosm volume $PGOSM_VOLUME already exists before test"
fi
if volume_exists "$UV_CACHE_VOLUME"; then
    fail "Disposable volume $UV_CACHE_VOLUME already exists before test"
fi
rm -f "$REPORT_PATH"
mkdir -p "$WORK"
printf '%s\n' "$RUN_ID" > "$WORK/.infdb-ci-e2e-owner"
: > "$EVIDENCE_FILE"
: > "$CHECKS_FILE"
VOLUME_OWNED=1
trap cleanup EXIT

print_versions
echo "RUN_ID=${RUN_ID} PHASES=[${SELECTED_PHASES}] PRIMARY_AGS=${PRIMARY_AGS} EXTRA_AGS=${EXTRA_AGS:-none} IMPORT_VOLUME=${VOLUME} (disposable=${IMPORT_VOLUME_DISPOSABLE})"

# Reclaim unused Docker bridge networks in CI before creating per-run instance/tool networks.
prune_unused_ci_networks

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
DB_IMAGE_ID=$(docker image inspect -f '{{.Id}}' "$INFDB_DB_IMAGE")
IMPORT_IMAGE_ID=$(docker image inspect -f '{{.Id}}' "$INFDB_IMPORT_IMAGE")
if [ "$IMPORT_VOLUME_DISPOSABLE" -eq 1 ]; then
    create_disposable_volume "$VOLUME"
fi
create_disposable_volume "$PGOSM_VOLUME"
create_disposable_volume "$UV_CACHE_VOLUME"

CENTRAL_READY=0
PRIMARY_LINEAR_DONE=0
ensure_central_instance() {
    if [ "$CENTRAL_READY" -eq 1 ]; then
        return 0
    fi
    setup_instance central
    set_env "$WORK/central/.env" SERVICES_POSTGRES_ROLES_ENABLED true
    set_env "$WORK/central/.env" SERVICES_POSTGRES_FDW_USER "$FDW_USER"
    set_env "$WORK/central/.env" SERVICES_POSTGRES_FDW_PASSWORD "$FDW_PASS"
    set_env "$WORK/central/.env" SERVICES_POSTGRES_FDW_SCHEMAS "basedata,infdb_metadata"
    set_env "$WORK/central/.env" SERVICES_POSTGRES_TOOL_USER "$TOOL_USER"
    set_env "$WORK/central/.env" SERVICES_POSTGRES_TOOL_PASSWORD "$TOOL_PASS"
    set_env "$WORK/central/.env" SERVICES_POSTGRES_TOOL_SCHEMAS basedata
    set_env "$WORK/central/.env" INFDB_IMPORT_ON_START true
    set_env "$WORK/central/.env" OSM_PGOSM_VOLUME "$PGOSM_VOLUME"
    set_env "$WORK/central/.env" OSM_PGOSM_CONTAINER "$PGOSM_CONTAINER"

    "$PYTHON_BIN" "$REPO/tests/ci/configure_ci_import.py" \
        --configs "$WORK/central/configs" \
        --scope "$PRIMARY_AGS" \
        --sources "bkg,plz,basemap,lod2,osm,tabula,zensus_2022,openmeteo" \
        --openmeteo-start "2023-01-01" \
        --openmeteo-end "2023-12-31" \
        --openmeteo-vars "temperature_2m" \
        --uv-cache-volume "$UV_CACHE_VOLUME" \
        --instance central

    # Plain `infdb.sh start` (no extra args) is required so INFDB_IMPORT_ON_START=true triggers cmd_import.
    instance central bash infdb.sh start
    wait_healthy central

    # Anti-false-green checks: verify commit-built PG18 image & that startup import actually populated opendata.scope.
    local central_cid actual_image scope_cnt
    central_cid=$(instance central docker compose ps -q postgres)
    actual_image=$(docker inspect -f '{{.Config.Image}}' "$central_cid")
    [ "$actual_image" = "$INFDB_DB_IMAGE" ] \
        || fail "Central postgres is running '${actual_image}', expected commit-built '${INFDB_DB_IMAGE}'"
    scope_cnt=$(psql_instance central "SELECT count(*) FROM opendata.scope;")
    echo "  central: image=${actual_image}, opendata.scope=${scope_cnt} rows"
    [ "$scope_cnt" -gt 0 ] || fail "INFDB_IMPORT_ON_START=true did not populate opendata.scope"

    CENTRAL_READY=1
}

# ==============================================================================
# PHASE 1: Restricted roles + INFDB_IMPORT_ON_START=true + linear as tool_user
# ==============================================================================
if phase_enabled 1; then
    t1_start=$(date +%s)
    echo "=== PHASE 1: Restricted Roles + INFDB_IMPORT_ON_START + Linear as tool_user ==="
    ensure_central_instance

    changelog_owner_ok=$(psql_instance central \
        "SELECT count(*)
         FROM pg_tables t
         JOIN pg_roles r ON r.rolname = t.tableowner
         WHERE t.schemaname = 'public'
           AND t.tablename = 'changelog'
           AND t.tableowner = 'infdb_changelog_owner'
           AND NOT r.rolsuper
           AND NOT r.rolcanlogin;")
    echo "  phase1: public.changelog owner predicate match = ${changelog_owner_ok}"
    [ "$changelog_owner_ok" -eq 1 ] \
        || fail "Expected public.changelog to be owned by non-super, nologin infdb_changelog_owner"

    # Positive TCP login checks before negative ACL assertions so broken logins cannot false-pass.
    assert_role_login central "$TOOL_USER" "$TOOL_PASS"
    assert_role_login central "$FDW_USER" "$FDW_PASS"

    build_linear_images central "$PRIMARY_AGS"

    echo "  phase1: running linear profile as restricted role ${TOOL_USER}..."
    INFDB_BENCHMARK_DB_USER="$TOOL_USER" \
    INFDB_BENCHMARK_DB_PASSWORD="$TOOL_PASS" \
        run_tools_linear central "$PRIMARY_AGS" "phase1_tool_user_linear.log"
    PRIMARY_LINEAR_DONE=1

    # Anti-false-green check: prove the linear tools actually ran and logged as TOOL_USER.
    tool_cl_cnt=$(psql_instance central \
        "SELECT count(*) FROM public.changelog WHERE modified_by = '${TOOL_USER}' AND ags = '${PRIMARY_AGS}';")
    echo "  phase1: public.changelog rows logged by ${TOOL_USER} for ${PRIMARY_AGS} = ${tool_cl_cnt}"
    [ "$tool_cl_cnt" -gt 0 ] \
        || fail "Expected >0 public.changelog rows with modified_by='${TOOL_USER}' (tools may have used superuser)"

    # Negative TCP ACL verification requiring exact SQLSTATE 42501 (insufficient_privilege).
    assert_role_rejected central "$TOOL_USER" "$TOOL_PASS" "tool_user write opendata" \
        "ERROR: +42501:" "DELETE FROM opendata.scope WHERE false;"
    assert_role_rejected central "$TOOL_USER" "$TOOL_PASS" "tool_user update changelog" \
        "ERROR: +42501:" "UPDATE public.changelog SET comment = 'tamper' WHERE false;"
    assert_role_rejected central "$FDW_USER" "$FDW_PASS" "fdw_user write basedata" \
        "ERROR: +42501:" "DELETE FROM basedata.buildings WHERE false;"
    assert_role_rejected central "$FDW_USER" "$FDW_PASS" "fdw_user create schema" \
        "ERROR: +42501:" "CREATE SCHEMA forbidden_fdw_schema;"

    # Negative read check: fdw_user must not read schemas outside its configured grants.
    psql_instance central "CREATE SCHEMA IF NOT EXISTS private_acl_check; CREATE TABLE IF NOT EXISTS private_acl_check.secret (id int);"
    assert_role_rejected central "$FDW_USER" "$FDW_PASS" "fdw_user read ungranted schema" \
        "ERROR: +42501:" "SELECT count(*) FROM private_acl_check.secret;"
    psql_instance central "DROP SCHEMA IF EXISTS private_acl_check CASCADE;"

    fdw_buildings=$(psql_as_role central "$FDW_USER" "$FDW_PASS" "SELECT count(*) FROM basedata.buildings;")
    echo "  phase1: fdw_user readable basedata.buildings = ${fdw_buildings}"
    [ "$fdw_buildings" -gt 0 ] || fail "Expected fdw_user to read >0 basedata.buildings rows"

    record_check "p1.changelog_owner" 1
    record_check "p1.tcp_password_auth" 1
    record_check "p1.tool_user_linear" 1
    record_check "p1.negative_acl_42501" 1
    t1_dur=$(( $(date +%s) - t1_start ))
    record_phase_evidence 1 "$t1_dur" \
        "{\"tool_user_changelog_rows\": ${tool_cl_cnt}, \"fdw_buildings_readable\": ${fdw_buildings}}"
    echo "  PASS Phase 1 (${t1_dur}s)"
fi

# ==============================================================================
# PHASE 2: Two-instance FDW (read_only=true) + stage preparation & promotion
# ==============================================================================
if phase_enabled 2; then
    t2_start=$(date +%s)
    echo "=== PHASE 2: Two-Instance FDW (read_only=true) + Stage Promotion ==="
    ensure_central_instance
    setup_instance consumer
    # Add host-gateway mapping to consumer's PostgreSQL container so FDW resolves host.docker.internal
    # on stock Linux Docker Engine while matching prepare_ags_stage.py's host-endpoint verification.
    "$PYTHON_BIN" - "$WORK/consumer/services/infdb-db/compose.yml" <<'PY'
import sys
from pathlib import Path
import yaml

compose_path = Path(sys.argv[1])
cfg = yaml.safe_load(compose_path.read_text(encoding="utf-8"))
pg = cfg["services"]["postgres"]
hosts = list(pg.get("extra_hosts", []))
entry = "host.docker.internal:host-gateway"
if entry not in hosts:
    hosts.append(entry)
pg["extra_hosts"] = hosts
compose_path.write_text(yaml.safe_dump(cfg, sort_keys=False), encoding="utf-8")
PY
    instance consumer bash infdb.sh start --wait --wait-timeout 180
    wait_healthy consumer

    CENTRAL_PORT=$(env_get "$WORK/central/.env" SERVICES_POSTGRES_EXPOSED_PORT)
    CENTRAL_DB=$(env_get "$WORK/central/.env" SERVICES_POSTGRES_DB)
    CONSUMER_PORT=$(env_get "$WORK/consumer/.env" SERVICES_POSTGRES_EXPOSED_PORT)
    CONSUMER_DB=$(env_get "$WORK/consumer/.env" SERVICES_POSTGRES_DB)
    CONSUMER_USER=$(env_get "$WORK/consumer/.env" SERVICES_POSTGRES_USER)
    CONSUMER_PASS=$(env_get "$WORK/consumer/.env" SERVICES_POSTGRES_PASSWORD)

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
        fdw_proj="${BASE_NAME}-fdw"
        trap "docker compose -p \"${fdw_proj}\" -f services/infdb-import/compose.yml --profile fdw-setup down --remove-orphans >/dev/null 2>&1 || true" EXIT
        docker compose -p "${fdw_proj}" -f services/infdb-import/compose.yml --profile fdw-setup run --rm infdb-fdw-setup
    '

    fdw_scope_cnt=$(psql_instance consumer "SELECT count(*) FROM opendata_fdw.scope;")
    echo "  phase2: consumer opendata_fdw.scope = ${fdw_scope_cnt} rows"
    [ "$fdw_scope_cnt" -gt 0 ] || fail "Expected >0 rows via opendata_fdw.scope"

    # Verify postgres_fdw updatable=false write rejection with exact PostgreSQL 18 SQLSTATE 55000 (wrapped in ROLLBACK).
    assert_role_rejected consumer "$CONSUMER_USER" "$CONSUMER_PASS" "consumer FDW read_only DELETE" \
        "ERROR: +55000:" "BEGIN; DELETE FROM opendata_fdw.scope WHERE false; ROLLBACK;"

    ensure_host_psql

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
        --output "$STAGE_REPORT"

    STAGE_BUILD_ID=$("$PYTHON_BIN" -c 'import json, sys; print(json.load(open(sys.argv[1]))["stage_build_id"])' "$STAGE_REPORT")
    echo "  phase2: prepared stage_build_id=${STAGE_BUILD_ID}"

    # Anti-false-green negative control: promoting an unvalidated build MUST fail (also bootstraps promotion tables).
    if "$PYTHON_BIN" "$REPO/scripts/linear_stage_promotion.py" promote \
        --ags "$PRIMARY_AGS" \
        --simulation-year 2023 \
        --pipeline-version "weekend-e2e" \
        --build-id "$STAGE_BUILD_ID" \
        --host "127.0.0.1" \
        --port "$CONSUMER_PORT" \
        --user "$CONSUMER_USER" \
        --password "$CONSUMER_PASS" \
        --database "$CONSUMER_DB" >/dev/null 2>&1; then
        fail "Expected linear_stage_promotion.py promote to reject unvalidated build ${STAGE_BUILD_ID}"
    fi
    echo "  phase2: negative control passed (unvalidated stage promotion rejected)"

    # Verify non-empty staged relations and record stage validation before atomic promotion.
    staged_rels=$(psql_instance consumer \
        "SELECT count(*) FROM infdb_metadata.linear_stage_relations
         WHERE stage_build_id = '${STAGE_BUILD_ID}'::uuid AND row_count > 0;")
    echo "  phase2: non-empty staged relations = ${staged_rels}"
    [ "$staged_rels" -gt 0 ] || fail "Expected >0 non-empty staged relations for ${STAGE_BUILD_ID}"
    psql_instance consumer "
        INSERT INTO infdb_metadata.linear_stage_validations (stage_build_id, validator, passed, report)
        VALUES ('${STAGE_BUILD_ID}'::uuid, 'weekend-e2e', true, jsonb_build_object('non_empty_relations', ${staged_rels}))
        ON CONFLICT (stage_build_id, validator) DO UPDATE SET passed = EXCLUDED.passed, validated_at = now();
    " >/dev/null
    updated_builds=$(psql_instance consumer "
        WITH upd AS (
            UPDATE infdb_metadata.linear_stage_builds
            SET status = 'validated', validated_at = now()
            WHERE stage_build_id = '${STAGE_BUILD_ID}'::uuid AND status = 'materialized'
            RETURNING stage_build_id
        )
        SELECT count(*) FROM upd;
    ")
    [ "$updated_builds" -eq 1 ] || fail "Expected exactly 1 stage build marked validated, got ${updated_builds}"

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

    active_build=$(psql_instance consumer \
        "SELECT stage_build_id::text FROM infdb_metadata.linear_stage_active_builds
         WHERE ags = '${PRIMARY_AGS}' AND simulation_year = 2023 AND pipeline_version = 'weekend-e2e';")
    [ "$active_build" = "$STAGE_BUILD_ID" ] \
        || fail "Expected active stage build '${STAGE_BUILD_ID}', got '${active_build}'"

    build_linear_images consumer "$PRIMARY_AGS"
    INFDB_SOURCE_HOST="127.0.0.1" \
    INFDB_SOURCE_PORT="$CENTRAL_PORT" \
    INFDB_SOURCE_USER="$FDW_USER" \
    INFDB_SOURCE_PASSWORD="$FDW_PASS" \
    INFDB_SOURCE_DB="$CENTRAL_DB" \
    INFDB_SIMULATION_YEAR="2023" \
    INFDB_PIPELINE_VERSION="weekend-e2e" \
        run_tools_linear consumer "$PRIMARY_AGS" "phase2_stage_linear.log" --use-active-stage

    consumer_lhd=$(psql_instance consumer \
        "SELECT count(*) FROM linear_heat_density.linear_heat_density WHERE gemeindeschluessel = '${PRIMARY_AGS}';")
    echo "  phase2: consumer linear_heat_density (${PRIMARY_AGS}) = ${consumer_lhd} rows"
    [ "$consumer_lhd" -gt 0 ] || fail "Expected >0 consumer linear_heat_density rows after --use-active-stage"

    record_check "p2.fdw_readonly_55000" 2
    record_check "p2.unvalidated_promote_rejected" 2
    record_check "p2.active_stage_promoted" 2
    record_check "p2.consumer_lhd_output" 2
    t2_dur=$(( $(date +%s) - t2_start ))
    record_phase_evidence 2 "$t2_dur" \
        "{\"fdw_scope_rows\": ${fdw_scope_cnt}, \"stage_build_id\": \"${STAGE_BUILD_ID}\", \"consumer_lhd_rows\": ${consumer_lhd}}"
    echo "  PASS Phase 2 (${t2_dur}s)"
fi

# ==============================================================================
# PHASE 3: Synthetic building import + synthetic rerun + changelog monotonicity
# ==============================================================================
if phase_enabled 3; then
    t3_start=$(date +%s)
    echo "=== PHASE 3: Synthetic Building Import & Non-Destructive Changelog Rerun ==="
    ensure_central_instance

    # If Phase 1 did not run, seed a baseline census buildings run first so Phase 3 exercises a true rerun.
    if [ "$PRIMARY_LINEAR_DONE" -ne 1 ]; then
        build_linear_images central "$PRIMARY_AGS"
        INFDB_BENCHMARK_DB_USER="$TOOL_USER" \
        INFDB_BENCHMARK_DB_PASSWORD="$TOOL_PASS" \
            run_tools_cmd central "$PRIMARY_AGS" "phase3_baseline_buildings.log" \
            -t infdb-basedata-buildings -a "$PRIMARY_AGS" -n 1
    fi

    sentinel_id=$(psql_instance central \
        "SELECT public.fn_begin_changelog('weekend-phase3-sentinel', 'pre-synthetic', 'ci', '${PRIMARY_AGS}', 1);")
    before_cl_hash=$(psql_instance central \
        "SELECT md5(COALESCE(string_agg(row(c.*)::text, '|' ORDER BY id), ''))
         FROM public.changelog c WHERE id <= ${sentinel_id};")

    instance central bash infdb.sh import --synthetic-only
    # Grant restricted tool_user read access to the newly created synthetic_building_energy schema.
    psql_instance central \
        "GRANT USAGE ON SCHEMA synthetic_building_energy TO \"${TOOL_USER}\";
         GRANT SELECT ON ALL TABLES IN SCHEMA synthetic_building_energy TO \"${TOOL_USER}\";"
    synth_cnt=$(psql_as_role central "$TOOL_USER" "$TOOL_PASS" \
        "SELECT count(*) FROM synthetic_building_energy.building_probabilities WHERE ags = '${PRIMARY_AGS}';")
    echo "  phase3: tool_user readable synthetic_building_energy.building_probabilities (${PRIMARY_AGS}) = ${synth_cnt} rows"
    [ "$synth_cnt" -gt 0 ] || fail "Expected >0 synthetic_building_energy.building_probabilities rows for ${PRIMARY_AGS}"

    after_import_max_id=$(psql_instance central "SELECT COALESCE(max(id), 0) FROM public.changelog;")

    # Forward BUILDINGS_CONSTRUCTION_YEAR_SOURCE=synthetic via central/.env (loaded by tool compose env_file).
    build_linear_images central "$PRIMARY_AGS"
    set_env "$WORK/central/.env" BUILDINGS_CONSTRUCTION_YEAR_SOURCE synthetic
    INFDB_BENCHMARK_DB_USER="$TOOL_USER" \
    INFDB_BENCHMARK_DB_PASSWORD="$TOOL_PASS" \
        run_tools_cmd central "$PRIMARY_AGS" "phase3_synthetic_buildings.log" \
        -t infdb-basedata-buildings -a "$PRIMARY_AGS" -n 1
    set_env "$WORK/central/.env" BUILDINGS_CONSTRUCTION_YEAR_SOURCE census

    after_cl_hash=$(psql_instance central \
        "SELECT md5(COALESCE(string_agg(row(c.*)::text, '|' ORDER BY id), ''))
         FROM public.changelog c WHERE id <= ${sentinel_id};")
    rerun_cl_rows=$(psql_instance central \
        "SELECT count(*) FROM public.changelog
         WHERE id > ${after_import_max_id}
           AND ags = '${PRIMARY_AGS}'
           AND modified_by = '${TOOL_USER}';")
    echo "  phase3: prior_changelog_hash=${before_cl_hash}->${after_cl_hash}, rerun_cl_rows=${rerun_cl_rows}"
    [ "$after_cl_hash" = "$before_cl_hash" ] \
        || fail "Pre-existing changelog rows <= ${sentinel_id} were modified or deleted (hash mismatch)"
    [ "$rerun_cl_rows" -gt 0 ] \
        || fail "Expected synthetic rerun to append at least 1 new public.changelog row as ${TOOL_USER}"
    grep -qE "synthetic=[1-9]" "${WORK}/phase3_synthetic_buildings.log" \
        || fail "Expected strictly positive synthetic assignment count (synthetic=[1-9]) in phase3_synthetic_buildings.log"

    # Mark primary linear outputs stale so Phase 5 recomputes a coherent linear pass after synthetic buildings.
    PRIMARY_LINEAR_DONE=0
    record_check "p3.synthetic_prob_readable" 3
    record_check "p3.changelog_immutable_hash" 3
    record_check "p3.synthetic_assignments_positive" 3
    t3_dur=$(( $(date +%s) - t3_start ))
    record_phase_evidence 3 "$t3_dur" \
        "{\"synthetic_prob_rows\": ${synth_cnt}, \"sentinel_id\": ${sentinel_id}, \"rerun_changelog_rows\": ${rerun_cl_rows}}"
    echo "  PASS Phase 3 (${t3_dur}s)"
fi

# ==============================================================================
# PHASE 4: Real PostgreSQL 17 -> PostgreSQL 18 Selective TOC Restore Drill
# ==============================================================================
if phase_enabled 4; then
    t4_start=$(date +%s)
    echo "=== PHASE 4: Real PG17 -> PG18 Selective TOC Backup/Restore Drill ==="
    PG17_PASS="$(random_password)"
    docker run -d --rm --name "$PG17_CONTAINER" \
        -e POSTGRES_USER=infdb_user \
        -e POSTGRES_PASSWORD="$PG17_PASS" \
        -e POSTGRES_DB=infdb \
        "$PG17_IMAGE" >/dev/null

    for attempt in $(seq 45); do
        docker exec "$PG17_CONTAINER" pg_isready -q -h 127.0.0.1 -U infdb_user -d infdb && break
        [ "$attempt" -lt 45 ] || fail "PG17 drill container did not become ready"
        sleep 2
    done

    pg17_major=$(docker exec "$PG17_CONTAINER" psql -U infdb_user -d infdb -At -c "SELECT current_setting('server_version_num')::int / 10000;")
    [ "$pg17_major" -eq 17 ] || fail "Expected PG17 source major version 17, got ${pg17_major}"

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

    restore_major=$(psql_instance restore "SELECT current_setting('server_version_num')::int / 10000;")
    [ "$restore_major" -ge 18 ] || fail "Expected PG18+ restore target major version, got ${restore_major}"

    restored_bld=$(psql_instance restore "SELECT count(*) FROM basedata.buildings WHERE changelog_id = 10;")
    restored_lhd=$(psql_instance restore "SELECT count(*) FROM linear_heat_density.linear_heat_density WHERE changelog_id = 10;")
    bld_fk=$(psql_instance restore \
        "SELECT count(*) FROM pg_constraint
         WHERE contype = 'f' AND convalidated
           AND conrelid = 'basedata.buildings'::regclass
           AND confrelid = 'public.changelog'::regclass;")
    lhd_fk=$(psql_instance restore \
        "SELECT count(*) FROM pg_constraint
         WHERE contype = 'f' AND convalidated
           AND conrelid = 'linear_heat_density.linear_heat_density'::regclass
           AND confrelid = 'public.changelog'::regclass;")
    assert_role_login restore "$TOOL_USER" "$TOOL_PASS"
    assert_role_login restore "$FDW_USER" "$FDW_PASS"
    # Verify 030_init-roles.sh rerun actually granted read-only access on restored tables to fdw_user.
    fdw_restored_bld=$(psql_as_role restore "$FDW_USER" "$FDW_PASS" "SELECT count(*) FROM basedata.buildings;")
    [ "$fdw_restored_bld" -eq 1 ] || fail "Expected fdw_user to read 1 restored basedata.buildings row, got ${fdw_restored_bld}"
    assert_role_rejected restore "$FDW_USER" "$FDW_PASS" "restore fdw_user write basedata" \
        "ERROR: +42501:" "DELETE FROM basedata.buildings WHERE false;"
    # Verify restored FK enforces referential integrity (orphan changelog_id must fail with 23503).
    assert_role_rejected restore "$TOOL_USER" "$TOOL_PASS" "restore orphan FK insert" \
        "ERROR: +23503:" "BEGIN; INSERT INTO basedata.buildings VALUES (999, '09185149', 999999); ROLLBACK;"

    next_cl_id=$(psql_as_role restore "$TOOL_USER" "$TOOL_PASS" "SELECT public.fn_begin_changelog('pg18-drill', 'post-restore', 'ci', '09185149', 1);")
    echo "  phase4: pg${pg17_major}->pg${restore_major}, restored_bld=${restored_bld}, restored_lhd=${restored_lhd}, bld_fk=${bld_fk}, lhd_fk=${lhd_fk}, next_changelog_id=${next_cl_id}"
    [ "$restored_bld" -eq 1 ] || fail "Expected 1 restored basedata.buildings row"
    [ "$restored_lhd" -eq 1 ] || fail "Expected 1 restored linear_heat_density row"
    [ "$bld_fk" -eq 1 ] || fail "Expected 1 validated FK from basedata.buildings to public.changelog, got ${bld_fk}"
    [ "$lhd_fk" -eq 1 ] || fail "Expected 1 validated FK from linear_heat_density to public.changelog, got ${lhd_fk}"
    [ "$next_cl_id" -eq 26 ] || fail "Expected exact restored changelog sequence next ID 26, got ${next_cl_id}"

    record_check "p4.pg17_to_pg18_majors" 4
    record_check "p4.validated_fks_and_23503" 4
    record_check "p4.roles_rerun_acl" 4
    record_check "p4.exact_sequence_26" 4
    t4_dur=$(( $(date +%s) - t4_start ))
    record_phase_evidence 4 "$t4_dur" \
        "{\"source_pg_major\": ${pg17_major}, \"target_pg_major\": ${restore_major}, \"restored_buildings\": ${restored_bld}, \"restored_lhd\": ${restored_lhd}, \"validated_fks\": $((bld_fk + lhd_fk)), \"next_changelog_id\": ${next_cl_id}}"
    echo "  PASS Phase 4 (${t4_dur}s)"
fi

# ==============================================================================
# PHASE 5: Multi-AGS Scale Run & Golden-Reference Plausibility Bands
# ==============================================================================
if phase_enabled 5; then
    t5_start=$(date +%s)
    echo "=== PHASE 5: Multi-AGS Scale & Golden-Reference Plausibility Bands ==="
    ensure_central_instance

    # Run the data-quality checks inside the tools (off by default, so the daily runs skip them).
    export SILENT_CHECKS=on

    # Always run the primary AGS here, also when Phase 1 did: its run had the checks off.
    # An AGS that fails (a failed error check, a broken tool) must not stop the other AGS:
    # remember it, run the other AGS too and fail once at the end.
    PHASE5_PROBLEMS=()

    echo "  phase5: running linear profile for primary AGS=${PRIMARY_AGS} with the data-quality checks on..."
    build_linear_images central "$PRIMARY_AGS"
    if ! INFDB_BENCHMARK_DB_USER="$TOOL_USER" \
        INFDB_BENCHMARK_DB_PASSWORD="$TOOL_PASS" \
        run_tools_linear_keep_going central "$PRIMARY_AGS" "phase5_primary_ags_linear.log"; then
        PHASE5_PROBLEMS+=("tools failed for AGS ${PRIMARY_AGS}")
    fi
    PRIMARY_LINEAR_DONE=1

    if [ -n "$STATE_PREFIX" ]; then
        echo "  phase5: importing & running all AGS of state ${STATE_PREFIX}..."
        "$PYTHON_BIN" "$REPO/tests/ci/configure_ci_import.py" \
            --configs "$WORK/central/configs" \
            --scope "${STATE_PREFIX}%" \
            --sources "bkg,plz,basemap,lod2,osm,tabula,zensus_2022,openmeteo" \
            --openmeteo-start "2023-01-01" \
            --openmeteo-end "2023-12-31" \
            --openmeteo-vars "temperature_2m" \
            --uv-cache-volume "$UV_CACHE_VOLUME" \
            --instance central
        instance central bash infdb.sh import
        wait_healthy central
        build_linear_images central "$PRIMARY_AGS"
        # A subshell, like run_tools_linear_keep_going: a failing run must not stop the suite here.
        if ! (
            export INFDB_BENCHMARK_DB_USER="$TOOL_USER" INFDB_BENCHMARK_DB_PASSWORD="$TOOL_PASS"
            run_tools_cmd central "$STATE_PREFIX" "phase5_state_linear.log" -p linear -s "$STATE_PREFIX" -n 1
        ); then
            PHASE5_PROBLEMS+=("tools failed for state ${STATE_PREFIX}")
        fi
    elif [ -n "$EXTRA_AGS" ] && [ "$EXTRA_AGS" != "$PRIMARY_AGS" ]; then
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
        if ! INFDB_BENCHMARK_DB_USER="$TOOL_USER" \
            INFDB_BENCHMARK_DB_PASSWORD="$TOOL_PASS" \
            run_tools_linear_keep_going central "$EXTRA_AGS" "phase5_extra_ags_linear.log"; then
            PHASE5_PROBLEMS+=("tools failed for AGS ${EXTRA_AGS}")
        fi
    fi

    if [ "${#PHASE5_PROBLEMS[@]}" -gt 0 ]; then
        fail "Phase 5 finished with problems: $(IFS='; '; echo "${PHASE5_PROBLEMS[*]}")"
    fi

    record_check "p5.linear_tools_with_data_quality_checks" 5
    t5_dur=$(( $(date +%s) - t5_start ))
    record_phase_evidence 5 "$t5_dur" \
        "{\"primary_ags\": \"${PRIMARY_AGS}\", \"extra_ags\": \"${EXTRA_AGS}\", \"state_prefix\": \"${STATE_PREFIX}\"}"
    echo "  PASS Phase 5 (${t5_dur}s)"
fi

# Anti-false-green completeness & check-ID manifest gate on the published artifact.
FINAL_STATUS="pass"
if [ "$SELECTED_PHASES" != "1 2 3 4 5" ] \
    || { [ -z "$STATE_PREFIX" ] && { [ -z "$EXTRA_AGS" ] || [ "$EXTRA_AGS" = "$PRIMARY_AGS" ]; }; }; then
    FINAL_STATUS="partial"
fi
write_final_report "$FINAL_STATUS"
"$PYTHON_BIN" - "$REPORT_PATH" <<'PY'
import json, sys
from pathlib import Path

REQUIRED_CHECKS_BY_PHASE = {
    1: {"p1.changelog_owner", "p1.tcp_password_auth", "p1.tool_user_linear", "p1.negative_acl_42501"},
    2: {"p2.fdw_readonly_55000", "p2.unvalidated_promote_rejected", "p2.active_stage_promoted", "p2.consumer_lhd_output"},
    3: {"p3.synthetic_prob_readable", "p3.changelog_immutable_hash", "p3.synthetic_assignments_positive"},
    4: {"p4.pg17_to_pg18_majors", "p4.validated_fks_and_23503", "p4.roles_rerun_acl", "p4.exact_sequence_26"},
    5: {"p5.linear_tools_with_data_quality_checks"},
}

report = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
selected = report.get("selected_phases")
completed = report.get("completed_phases")
if sorted(completed) != sorted(selected) or len(completed) != len(set(completed)):
    raise SystemExit(
        f"FAIL: Published report completeness mismatch: selected={selected}, completed={completed}"
    )
recorded_ids = {c["id"] for c in report.get("checks", []) if c.get("passed")}
expected_ids = set().union(*(REQUIRED_CHECKS_BY_PHASE[p] for p in selected))
missing = sorted(expected_ids - recorded_ids)
if missing:
    raise SystemExit(f"FAIL: Missing required check IDs in published report: {missing}")
PY
SUITE_PASSED=1
echo "PASS (${FINAL_STATUS}): Weekend Deep E2E Suite completed cleanly for phases [${SELECTED_PHASES}] (report: ${REPORT_PATH})"
