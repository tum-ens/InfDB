#!/usr/bin/env bash
# Two infDB installations import the same small region at the same time into one shared,
# initially empty import data volume.
#
# This is an exploratory test (manual CI job, allowed to fail): the importers use fixed file
# paths in the volume (downloads, unpacked files, LoD2 tiles, aria2 URL list), so concurrent
# imports are expected to race. The test reports the exit code of each import and compares the
# row counts of all opendata tables between both databases.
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
WORK="$(mktemp -d)"
OUT="$REPO/parallel-import"
# shellcheck source=tests/ci/lib_instances.sh
source "$REPO/tests/ci/lib_instances.sh"

cleanup() {
    remove_instances a b
    if [ -z "${PARALLEL_VOLUME:-}" ]; then
        docker volume rm -f "$VOLUME" >/dev/null 2>&1 || true
    fi
    remove_workdir
}
trap cleanup EXIT

python_with_yaml() {
    if python3 -c "import yaml" 2>/dev/null; then python3 "$@"; else uv run --no-project --with pyyaml python "$@"; fi
}

configure_import() {  # name: one AGS, only the selected sources
    python_with_yaml - "$WORK/$1/configs" "$SCOPE" "$SOURCES" <<'EOF'
import sys
import yaml

configs, scope, sources = sys.argv[1], sys.argv[2], sys.argv[3].split(",")
with open(f"{configs}/config-infdb-import.yml.template") as f:
    config = yaml.safe_load(f)
importer = config["infdb-import"]
importer["scope"] = [scope]
for name, source in importer["sources"].items():
    source["status"] = "active" if name in sources else "not-active"
with open(f"{configs}/config-infdb-import.yml", "w") as f:
    yaml.safe_dump(config, f, sort_keys=False, allow_unicode=True)
EOF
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

for name in a b; do
    setup_instance "$name"
    configure_import "$name"
    instance "$name" bash infdb.sh start
done
wait_healthy a
wait_healthy b

echo "=== Import in A and B at the same time ==="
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

# Row counts only: equal counts do not prove equal attributes or geometries.
has_postcodes() { grep -Eq '^opendata\.postcodes_germany [1-9]' "$OUT/counts-$1.txt"; }
if [ "$exit_a" -eq 0 ] && [ "$exit_b" -eq 0 ] && [ "$same" -eq 1 ] && has_postcodes a && has_postcodes b; then
    echo "PASS: both parallel imports succeeded with equal row counts" | tee -a "$OUT/summary.txt"
    exit 0
fi
echo "FAIL: the parallel imports did not both succeed with equal row counts" | tee -a "$OUT/summary.txt"
exit 1
