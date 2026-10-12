#!/usr/bin/env bash
set -euo pipefail

case "${CI_COMMIT_BRANCH:-}" in
    main|develop) ;;
    *) echo "Deployment is only supported for main and develop." >&2; exit 1 ;;
esac
case "${CI_PIPELINE_SOURCE:-}" in
    push|web) ;;
    *) echo "Deployment requires a push or manually started web pipeline." >&2; exit 1 ;;
esac

remove_volumes="${INFDB_REMOVE_VOLUMES:-false}"
case "$remove_volumes" in
    false) ;;
    true)
        if [[ "$CI_PIPELINE_SOURCE" != "web" ]]; then
            echo "Volume removal requires a manually started web pipeline." >&2
            exit 1
        fi
        ;;
    *) echo "INFDB_REMOVE_VOLUMES must be true or false." >&2; exit 1 ;;
esac

# Keep bind mounts outside the runner checkout, which GitLab cleans between jobs.
deploy_root="${INFDB_DEPLOY_ROOT:-/srv/infdb}"
if [[ "$deploy_root" != /* || "$deploy_root" == / ]]; then
    echo "INFDB_DEPLOY_ROOT must be an absolute deployment directory, not /." >&2
    exit 1
fi
deploy_dir="$deploy_root/$CI_COMMIT_BRANCH"
: "${CI_PROJECT_DIR:?CI_PROJECT_DIR must point to the runner checkout}"
if [[ ! -f "$deploy_dir/.env" ]]; then
    echo "Provision $deploy_dir/.env on the VM before deployment." >&2
    exit 1
fi

checkout_dir="$(cd "$CI_PROJECT_DIR" && pwd -P)"
cd "$deploy_dir"
deploy_dir="$(pwd -P)"
if [[ "$deploy_dir/" == "$checkout_dir/"* || "$checkout_dir/" == "$deploy_dir/"* ]]; then
    echo "Deployment directory and runner checkout must not overlap." >&2
    exit 1
fi
unset COMPOSE_PROFILES BASE_NAME
set -a
source .env
set +a

# The old issue's core/services groups are now db/api/admin in infdb.sh.
if [[ "${COMPOSE_PROFILES:-}" != "api,db,admin" ]]; then
    echo "Set COMPOSE_PROFILES=api,db,admin in the VM's .env." >&2
    exit 1
fi
: "${BASE_NAME:?Set BASE_NAME for the existing deployment in .env}"
export COMPOSE_PROJECT_NAME="$BASE_NAME"
export UID GID="$(id -g)"

# Keep existing configuration at the paths used by tools and Compose mounts.
# Missing files still receive repository defaults on their first deployment.
config_excludes=()
for config in configs/*.yml \
    services/infdb-api/*/env_*.list \
    services/infdb-api/*/workspaces/*/config-*.yml \
    services/pgadmin/servers.json; do
    if [[ -e "$config" || -L "$config" ]]; then
        # Rsync only interprets backslash escapes in patterns with wildcards.
        config_pattern="$config"
        if [[ "$config" == *[\*\?\[]* ]]; then
            config_pattern="${config_pattern//\\/\\\\}"
            config_pattern="${config_pattern//\*/\\*}"
            config_pattern="${config_pattern//\?/\\?}"
            config_pattern="${config_pattern//\[/\\[}"
        fi
        config_excludes+=("--exclude=/$config_pattern")
    fi
done

rsync -a --delete \
    --exclude='.git' --exclude='.venv' --exclude='.cache' \
    --exclude='__pycache__' --exclude='uv.lock' \
    --exclude='/.env' --exclude='/compose.yml' \
    --exclude='/configs/config-infdb-import.yml' \
    "${config_excludes[@]}" \
    "$checkout_dir/" "$deploy_dir/"

# Build before any destructive reset, and rebuild local images for this revision.
bash infdb.sh start --build --remove-orphans -d
if [[ "$remove_volumes" == true ]]; then
    docker compose down --volumes --remove-orphans
    bash infdb.sh start --remove-orphans -d
fi
python3 scripts/ci/check_compose_health.py
