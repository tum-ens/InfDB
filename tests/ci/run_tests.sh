#!/usr/bin/env bash
# Execute each real project with its locked dependencies on the Proxmox runner.
set -euo pipefail

repo="$PWD"
# Generated compose models must also parse with the runner's real CLI.
export INFDB_TEST_COMPOSE_CLI=true
python -m pytest tests -m "not integration and not e2e" "$@"
mkdir -p test-results
image="${INFDB_CI_TEST_IMAGE:-infdb/ci-tests:${CI_COMMIT_SHORT_SHA:-debug}}"
image_ready=false

for test_dir in services/*/tests services/infdb-api/*/tests \
    services/infdb-api/*/workspaces/*/tests tools/*/tests; do
    [ -d "$test_dir" ] || continue
    project="${test_dir%/tests}"
    if [ ! -f "$project/pyproject.toml" ]; then
        (cd "$project" && python -m pytest tests -m "not integration and not e2e")
        continue
    fi
    if [ "$image_ready" = false ]; then
        if [ -z "${INFDB_CI_TEST_IMAGE:-}" ]; then
            docker build -f tests/ci/Dockerfile -t "$image" .
        fi
        mkdir -p "${UV_CACHE_DIR:-$repo/.cache/uv}"
        image_ready=true
    fi
    test_groups=()
    if [ "$project" = services/infdb-mcp ]; then
        test_groups=(--group test)
    fi
    report="${project//\//-}.xml"
    docker run --rm --user "$(id -u):$(id -g)" \
        -e UV_CACHE_DIR=/tmp/uv -e UV_PROJECT_ENVIRONMENT=/tmp/test-venv \
        -e INFDB_MCP_REQUIRE_SDK_TESTS=1 \
        -v "${UV_CACHE_DIR:-$repo/.cache/uv}:/tmp/uv" \
        -v "$repo:/repo" \
        -v "$repo/src/infdb_package:/workspaces/infdb_package:ro" \
        -v "$repo/src/infdb_package:/app/mnt/infdb_package:ro" \
        -w "/repo/$project" "$image" \
        uv run --locked "${test_groups[@]}" \
        --with pytest==9.1.1 --with pytest-cov==7.1.0 \
        python -m pytest tests -m "not integration and not e2e" \
        --junitxml="/repo/test-results/$report" -p no:cacheprovider
done
