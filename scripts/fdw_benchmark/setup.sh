#!/usr/bin/env bash
# Two PostGIS containers (source = central InfDB, target = local InfDB) on their own Docker
# network, plus a helper image that runs `tc` inside their network namespaces.
#
# The test data is copied read-only from a running InfDB database container:
#   SOURCE_CONTAINER (default: infdb-demo-postgres-1), SOURCE_USER, SOURCE_DB.
set -euo pipefail
cd "$(dirname "$0")"

# Multi-arch PostGIS image (runs natively on arm64 and amd64); override with BENCH_IMAGE.
IMG=${BENCH_IMAGE:-imresamu/postgis:17-3.5}
SOURCE_CONTAINER=${SOURCE_CONTAINER:-infdb-demo-postgres-1}
SOURCE_USER=${SOURCE_USER:-infdb_user}
SOURCE_DB=${SOURCE_DB:-infdb}
CPUS=${BENCH_CPUS:-2}

docker build -q -t fdwb-tc:local -f tc.Dockerfile . >/dev/null
docker network create fdwbench >/dev/null 2>&1 || true
for n in src tgt; do
  docker rm -f "fdwb-$n" >/dev/null 2>&1 || true
  docker run -d --name "fdwb-$n" --network fdwbench --cpus "$CPUS" --memory 3g --shm-size 1g \
    -e POSTGRES_PASSWORD=bench -e POSTGRES_DB=bench "$IMG" \
    -c shared_buffers=512MB -c work_mem=64MB -c max_parallel_workers_per_gather=0 -c jit=off >/dev/null
done
for n in src tgt; do
  until docker exec "fdwb-$n" pg_isready -U postgres -d bench >/dev/null 2>&1; do sleep 1; done
done
sleep 3
for n in src tgt; do
  docker exec "fdwb-$n" psql -U postgres -d bench -qc \
    "CREATE EXTENSION IF NOT EXISTS postgis; CREATE EXTENSION IF NOT EXISTS postgres_fdw;"
done

# Same data in the source and, as the local baseline, in the target.
docker exec "$SOURCE_CONTAINER" pg_dump -U "$SOURCE_USER" -d "$SOURCE_DB" -Fc -O -x \
  -t opendata.building_view -t opendata.grid_cells -t opendata.bkg_vg5000_gem > data.dump
for n in src tgt; do
  docker exec "fdwb-$n" psql -U postgres -d bench -qc "CREATE SCHEMA opendata;"
  docker exec -i "fdwb-$n" pg_restore -U postgres -d bench --no-owner < data.dump
  docker exec "fdwb-$n" psql -U postgres -d bench -qc "VACUUM ANALYZE;"
done
rm -f data.dump

# One foreign server per variant on the target, all pointing to the source.
docker exec -i fdwb-tgt psql -U postgres -d bench -q -v ON_ERROR_STOP=1 < servers.sql
echo "setup ok"
