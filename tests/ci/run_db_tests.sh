#!/usr/bin/env bash
# Disposable databases on the Proxmox runner; never connect to an existing DB.
set -euo pipefail
image="${INFDB_SQL_TEST_IMAGE:-postgis/postgis:17-3.5}"
container="infdb-mixed-ci-${CI_JOB_ID:-$$}"
mkdir -p test-results
if ! docker image inspect "$image" >/dev/null 2>&1; then
    docker pull "$image"
fi
docker run --detach --rm --name "$container" --network none \
    --tmpfs /var/lib/postgresql/data \
    -e POSTGRES_PASSWORD=infdb-synthetic-ci-only \
    -e POSTGRES_DB=mixed_ci "$image" >/dev/null
trap 'docker stop "$container" >/dev/null' EXIT
ready=false
for ((attempt=0; attempt<150; attempt++)); do
    if docker exec "$container" pg_isready -h 127.0.0.1 -U postgres >/dev/null 2>&1; then
        ready=true
        break
    fi
    sleep 0.2
done
if [ "$ready" = false ]; then
    docker logs "$container"
    exit 1
fi
INFDB_MIXED_USE_TEST_CONTAINER="$container" python -m pytest \
    tests/integration/test_mixed_use_postgis.py --junitxml=test-results/mixed-use-db.xml
INFDB_SQL_TEST_IMAGE="$image" python -m pytest \
    tools/ro-heat/tests/test_entise_lhd_sql.py \
    tools/ro-heat/tests/test_main_year_runtime.py \
    --junitxml=test-results/heat-lhd-db.xml
