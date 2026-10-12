#!/usr/bin/env bash
# Run from the repository root after activating the shared uv environment.
set -eu

python -m pytest tests -m "not integration and not e2e" "$@"

# Each project owns its imports (in particular its own src package).
for test_dir in services/*/tests services/infdb-api/*/tests \
    services/infdb-api/*/workspaces/*/tests tools/*/tests; do
    if [ -d "$test_dir" ]; then
        (
            cd "${test_dir%/tests}"
            python -m pytest tests -m "not integration and not e2e"
        )
    fi
done
