#!/usr/bin/env bash
# Run from the repository root after activating the shared uv environment.
set -eu

config="$PWD/pyproject.toml"
status=0
shared="$PWD/src/infdb_package"
root_tests="$PWD/tests/unit:$PWD/tests/ci"
repo="$PWD"
image="${INFDB_CI_TEST_IMAGE:-infdb/ci-tests:${CI_COMMIT_SHORT_SHA:-debug}}"
image_ready=false

# Sunpot still imports tools.sunpot.* and therefore needs the repository base.
if ! MYPYPATH="$shared:$root_tests" python -m mypy --config-file "$config" src tests tools/tools.py tools/sunpot "$@"; then
    status=1
fi

# Separate invocations give each project its own src/main/utils module names.
for project_file in services/*/pyproject.toml services/infdb-api/*/pyproject.toml \
    services/infdb-api/*/workspaces/*/pyproject.toml tools/*/pyproject.toml; do
    if [ -f "$project_file" ]; then
        project="${project_file%/pyproject.toml}"
        printf '\nChecking %s\n' "$project"
        if [ -f "$project/uv.lock" ]; then
            if [ "$image_ready" = false ]; then
                if [ -z "${INFDB_CI_TEST_IMAGE:-}" ]; then
                    docker build -f tests/ci/Dockerfile -t "$image" .
                fi
                mkdir -p "${UV_CACHE_DIR:-$repo/.cache/uv}"
                image_ready=true
            fi
            groups=()
            if [ "$project" = services/infdb-mcp ]; then groups=(--group test); fi
            if ! docker run --rm --user "$(id -u):$(id -g)"                 -e UV_CACHE_DIR=/tmp/uv -e UV_PROJECT_ENVIRONMENT=/tmp/type-venv                 -e MYPYPATH="/workspaces/infdb_package:/repo/$project/tests:/repo/$project"                 -v "${UV_CACHE_DIR:-$repo/.cache/uv}:/tmp/uv"                 -v "$repo:/repo"                 -v "$shared:/workspaces/infdb_package:ro"                 -v "$shared:/app/mnt/infdb_package:ro"                 -w "/repo/$project" "$image"                 uv run --locked "${groups[@]}" --with mypy==2.4.0                 --with pandas-stubs --with types-psycopg2 --with types-PyYAML                 --with types-shapely --with types-requests --with types-openpyxl                 --with pytest==9.1.1                 python -m mypy --config-file /repo/pyproject.toml . "$@"; then
                status=1
            fi
        elif ! (
            cd "$project"
            MYPYPATH="$shared:$PWD/tests:$PWD" python -m mypy --config-file "$config" . "$@"
        ); then
            status=1
        fi
    fi
done

# Report all projects before failing; the CI job remains allow_failure: true.
exit "$status"
