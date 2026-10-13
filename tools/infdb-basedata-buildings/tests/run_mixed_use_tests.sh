#!/usr/bin/env bash
# Real SQL regression tests on a disposable local Proxmox Docker database.
set -euo pipefail
repo="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)"
cd "$repo"
image="${INFDB_SQL_TEST_IMAGE:-postgis/postgis:17-3.5}"
container="infdb-mixed-use-${CI_JOB_ID:-$$}"
docker run --detach --rm --name "$container" --network none \
    --tmpfs /var/lib/postgresql/data \
    -e POSTGRES_PASSWORD=infdb-synthetic-ci-only \
    -e POSTGRES_DB=mixed_ci "$image" >/dev/null
trap 'docker stop "$container" >/dev/null 2>&1 || true' EXIT
ready=false
for ((attempt=0; attempt<150; attempt++)); do
    if docker exec "$container" pg_isready -h 127.0.0.1 -U postgres >/dev/null 2>&1; then
        ready=true
        break
    fi
    sleep 0.2
done
if [ "$ready" = false ]; then
    echo "Disposable mixed-use database did not become ready" >&2
    exit 1
fi
INFDB_MIXED_USE_TEST_CONTAINER="$container" \
    PYTHONPATH="$repo/src/infdb_package${PYTHONPATH:+:$PYTHONPATH}" \
    python -m pytest tools/infdb-basedata-buildings/tests -o addopts= "$@"
