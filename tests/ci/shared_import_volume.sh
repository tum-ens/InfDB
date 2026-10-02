#!/usr/bin/env bash
# Two infDB installations on one host share one import data volume.
#
# Checks that
#   1. infdb.sh creates the volume on demand and no compose project owns it (external),
#   2. both installations read the same data from it,
#   3. `./infdb.sh remove db` (docker compose down -v) of one installation keeps the volume and its
#      data, also when no container references the volume any more. Without `external: true`, compose
#      would delete the volume at this point; a running container of the other installation would hide
#      that, so installation B is stopped first.
#
# Uses a volume name unique to the pipeline, so the import data of real installations on the
# runner are never touched. Run from the repository root: tests/ci/shared_import_volume.sh
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
RUN_ID="${CI_JOB_ID:-local$$}"  # unique per CI job: names of installations and volumes
VOLUME="infdb-ci-${RUN_ID}-import-data"
WORK="$(mktemp -d)"
# shellcheck source=tests/ci/lib_instances.sh
source "$REPO/tests/ci/lib_instances.sh"

volume_exists() { docker volume inspect "$1" >/dev/null 2>&1; }
if volume_exists "$VOLUME"; then
    echo "FAIL: volume $VOLUME exists before the test" >&2
    exit 1
fi

cleanup() {
    remove_instances a b
    docker volume rm -f "$VOLUME" >/dev/null 2>&1 || true
    remove_workdir
}
trap cleanup EXIT

fail() { echo "FAIL: $*" >&2; exit 1; }
read_marker() {  # name
    instance "$1" docker compose exec -T postgres cat /workspaces/data/ci-marker
}

print_versions

setup_instance a
setup_instance b

echo "=== Start installation A: creates the shared volume ==="
instance a bash infdb.sh start
volume_exists "$VOLUME" || fail "infdb.sh start did not create $VOLUME"
owner=$(docker volume inspect -f '{{ index .Labels "com.docker.compose.project" }}' "$VOLUME")
[ -z "$owner" ] || fail "volume is owned by compose project '$owner', expected external"

docker run --rm -v "$VOLUME:/data" alpine sh -c "echo $RUN_ID > /data/ci-marker"

echo "=== Start installation B: reuses the volume ==="
instance b bash infdb.sh start
[ "$(read_marker a)" = "$RUN_ID" ] || fail "installation A does not see the marker"
[ "$(read_marker b)" = "$RUN_ID" ] || fail "installation B does not see the marker"

echo "=== Stop B (containers removed, its DB volume kept), then remove A including data ==="
instance b bash infdb.sh stop
instance a bash infdb.sh remove db
volume_exists "ci-${RUN_ID}-a-db-data" && fail "remove did not delete the DB volume of A (down -v did not run)"
volume_exists "ci-${RUN_ID}-b-db-data" || fail "stop deleted the DB volume of B"
volume_exists "$VOLUME" || fail "remove of A deleted the shared import data volume"

echo "=== Restart B: the shared data is still there ==="
instance b bash infdb.sh start
[ "$(read_marker b)" = "$RUN_ID" ] || fail "marker lost after removing A"

echo "PASS: shared import data volume survives removal of one installation"
