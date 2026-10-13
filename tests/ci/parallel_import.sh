#!/usr/bin/env bash
# Supported mode: one instance populates the shared cache, then two independent
# fresh databases import the completed files concurrently.
# Concurrent downloads/cache refreshes by multiple instances are not supported.
# This manual job checks both importer exit codes, opendata row counts and that
# the shared cache file contents remain unchanged during the parallel phase.
#
# Settings (environment):
#   PARALLEL_SCOPE    AGS to import (default 09185149, Neuburg a. d. Donau)
#   PARALLEL_SOURCES  comma-separated import sources to enable (default plz,bkg,lod2)
#   PARALLEL_VOLUME   import data volume to use (default: a new volume unique to this run; set an
#                     existing name to test with a warm cache - that volume is then kept)
# Logs and results are written to parallel-import/ in the repository root (CI artifact).
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
RUN_ID="${CI_JOB_ID:-local$$}"  # unique per CI job: names of installations and volumes
SCOPE="${PARALLEL_SCOPE:-09185149}"
SOURCES="${PARALLEL_SOURCES:-plz,bkg,lod2}"
VOLUME="${PARALLEL_VOLUME:-infdb-ci-${RUN_ID}-parallel-import-data}"
UV_CACHE_VOLUME="infdb-ci-${RUN_ID}-uv-cache"
WORK="$(mktemp -d)"
OUT="$REPO/parallel-import"
# shellcheck source=tests/ci/lib_instances.sh
source "$REPO/tests/ci/lib_instances.sh"

cleanup() {
    remove_instances a b
    docker volume rm -f "$UV_CACHE_VOLUME" >/dev/null 2>&1 || true
    if [ -z "${PARALLEL_VOLUME:-}" ]; then
        docker volume rm -f "$VOLUME" >/dev/null 2>&1 || true
    fi
    remove_workdir
}
trap cleanup EXIT

python_with_yaml() {
    if python3 -c "import yaml" 2>/dev/null; then python3 "$@"; else uv run --no-project --with pyyaml python "$@"; fi
}

configure_import() {
    python_with_yaml "$REPO/tests/ci/configure_parallel_instance.py" \
        --configs "$WORK/$1/configs" --scope "$SCOPE" --sources "$SOURCES" \
        --uv-cache-volume "$UV_CACHE_VOLUME" --instance "$1"
}

table_counts() {  # name: "schema.table count" per line for all opendata tables
    psql_instance "$1" "SELECT table_schema || '.' || table_name || ' ' ||
        (xpath('/row/c/text()', query_to_xml(format('SELECT count(*) AS c FROM %I.%I', table_schema, table_name),
                                            false, true, '')))[1]::text
        FROM information_schema.tables
        WHERE table_schema = 'opendata' AND table_type = 'BASE TABLE' ORDER BY 1"
}

mkdir -p "$OUT"
print_versions | tee "$OUT/summary.txt"
echo "scope $SCOPE, sources $SOURCES, volume $VOLUME" | tee -a "$OUT/summary.txt"

docker volume create "$UV_CACHE_VOLUME" >/dev/null
echo "dependency cache $UV_CACHE_VOLUME, separate hardlinked environments A/B" | tee -a "$OUT/summary.txt"

for name in a b; do
    setup_instance "$name"
    configure_import "$name"
    instance "$name" bash infdb.sh start
done
wait_healthy a
wait_healthy b

echo "=== Populate shared cache once in A ==="
warm_exit=0
instance a bash infdb.sh import > "$OUT/cache-fill.log" 2>&1 || warm_exit=$?
echo "cache fill exit code: $warm_exit" | tee -a "$OUT/summary.txt"
if [ "$warm_exit" -ne 0 ]; then
    echo "FAIL: shared cache preparation failed; parallel readers were not started" | tee -a "$OUT/summary.txt"
    exit 1
fi

# Recreate only A's disposable DB; the external shared data volume is retained.
remove_instances a
instance a bash infdb.sh start
wait_healthy a

cache_manifest() {
    docker run --rm -v "$VOLUME:/data:ro" alpine sh -c         'cd /data && find . -type f -print0 | sort -z | xargs -0 sha256sum'
}
cache_manifest > "$OUT/cache-before.sha256"

echo "=== Import completed shared files in A and B at the same time ==="
instance a bash infdb.sh import > "$OUT/import-a.log" 2>&1 & pid_a=$!
instance b bash infdb.sh import > "$OUT/import-b.log" 2>&1 & pid_b=$!
exit_a=0; wait "$pid_a" || exit_a=$?
exit_b=0; wait "$pid_b" || exit_b=$?
echo "import exit codes: A=$exit_a B=$exit_b" | tee -a "$OUT/summary.txt"

table_counts a > "$OUT/counts-a.txt"
table_counts b > "$OUT/counts-b.txt"
if diff -u "$OUT/counts-a.txt" "$OUT/counts-b.txt" > "$OUT/counts.diff"; then
    echo "row counts: identical ($(wc -l < "$OUT/counts-a.txt") tables)" | tee -a "$OUT/summary.txt"
    same=1
else
    echo "row counts: DIFFERENT, see counts.diff" | tee -a "$OUT/summary.txt"
    same=0
fi

cache_manifest > "$OUT/cache-after.sha256"
if diff -u "$OUT/cache-before.sha256" "$OUT/cache-after.sha256" > "$OUT/cache.diff"; then
    echo "shared cache content: unchanged" | tee -a "$OUT/summary.txt"
    cache_same=1
else
    echo "shared cache content: CHANGED, see cache.diff" | tee -a "$OUT/summary.txt"
    cache_same=0
fi

# Row counts only: equal counts do not prove equal attributes or geometries.
has_postcodes() { grep -Eq '^opendata\.postcodes_germany [1-9]' "$OUT/counts-$1.txt"; }
if [ "$exit_a" -eq 0 ] && [ "$exit_b" -eq 0 ] && [ "$same" -eq 1 ] && [ "$cache_same" -eq 1 ] && has_postcodes a && has_postcodes b; then
    echo "PASS: both parallel readers succeeded with equal row counts and unchanged shared cache" | tee -a "$OUT/summary.txt"
    exit 0
fi
echo "FAIL: parallel readers, row counts or unchanged-cache check failed" | tee -a "$OUT/summary.txt"
exit 1
