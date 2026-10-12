#!/usr/bin/env bash
# Run from the repository root after activating the shared uv environment.
set -eu

config="$PWD/pyproject.toml"
status=0

# Sunpot still imports tools.sunpot.* and therefore needs the repository base.
if ! python -m mypy --config-file "$config" src tests tools/tools.py tools/sunpot "$@"; then
    status=1
fi

# Separate invocations give each project its own src/main/utils module names.
for project_file in services/*/pyproject.toml services/infdb-api/*/pyproject.toml \
    services/infdb-api/*/workspaces/*/pyproject.toml tools/*/pyproject.toml; do
    if [ -f "$project_file" ]; then
        project="${project_file%/pyproject.toml}"
        printf '\nChecking %s\n' "$project"
        if ! (
            cd "$project"
            python -m mypy --config-file "$config" . "$@"
        ); then
            status=1
        fi
    fi
done

# Report all projects before failing; the CI job remains allow_failure: true.
exit "$status"
