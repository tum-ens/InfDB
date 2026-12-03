#!/usr/bin/env bash
# Helpers for CI tests that run disposable infDB installations side by side on one Docker host.
# Each installation is an isolated copy with its own .env (BASE_NAME, port, password, CI image tags),
# while all instances in the same job share one disposable import volume named by IMPORT_DATA_VOLUME.
#
# Callers set: REPO (repository root), WORK (scratch directory), RUN_ID, VOLUME,
#              INFDB_DB_IMAGE, INFDB_IMPORT_IMAGE.

free_port() {
    python3 -c 'import socket; s = socket.socket(); s.bind(("0.0.0.0", 0)); print(s.getsockname()[1])'
}

random_password() {
    python3 -c 'import secrets; print(secrets.token_hex(16))'
}

set_env() {  # file key value
    local file=$1 key=$2 value=$3
    if grep -q "^${key}=" "$file"; then
        sed -i.bak "s|^${key}=.*|${key}=${value}|" "$file" && rm -f "$file.bak"
    else
        echo "${key}=${value}" >> "$file"
    fi
}

export_tree_to() {  # dest_dir
    local dest=$1
    mkdir -p "$dest"
    if [ "${CI_USE_WORKTREE:-0}" = "1" ]; then
        python3 - "$REPO" "$dest" <<'PY'
import os
import shutil
import subprocess
import sys
from pathlib import Path

repo = Path(sys.argv[1])
dest = Path(sys.argv[2])
out = subprocess.check_output(
    ["git", "-C", str(repo), "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
)
for raw in out.split(b"\0"):
    if not raw:
        continue
    rel = raw.decode("utf-8")
    src = repo / rel
    if not src.exists() or src.is_dir():
        continue
    dst = dest / rel
    dst.parent.mkdir(parents=True, exist_ok=True)
    if src.is_symlink():
        os.symlink(os.readlink(src), dst)
    else:
        shutil.copy2(src, dst)
PY
    else
        git -C "$REPO" archive HEAD | tar -x -C "$dest"
    fi
}

# Create installation <name> in $WORK/<name> with isolated project name, port, password, and volume.
setup_instance() {  # name
    local name=$1 dir="$WORK/$1" port pwd_val
    port=$(free_port)
    pwd_val=$(random_password)
    export_tree_to "$dir"
    cp "$dir/.env.template" "$dir/.env"
    set_env "$dir/.env" BASE_NAME "ci-${RUN_ID}-${name}"
    set_env "$dir/.env" COMPOSE_PROFILES db
    set_env "$dir/.env" SERVICES_POSTGRES_EXPOSED_PORT "$port"
    set_env "$dir/.env" SERVICES_POSTGRES_PASSWORD "$pwd_val"
    set_env "$dir/.env" IMPORT_DATA_VOLUME "$VOLUME"
    set_env "$dir/.env" INFDB_DB_IMAGE "$INFDB_DB_IMAGE"
    set_env "$dir/.env" INFDB_IMPORT_IMAGE "$INFDB_IMPORT_IMAGE"
}

instance() {  # name command... : run a command inside installation <name>
    local name=$1
    shift
    (cd "$WORK/$name" && "$@")
}

psql_instance() {  # name sql
    instance "$1" bash -c 'set -a; source .env; set +a; docker compose exec -T postgres \
        psql -v ON_ERROR_STOP=1 -U "$SERVICES_POSTGRES_USER" -d "$SERVICES_POSTGRES_DB" -At -c "$0"' "$2"
}

wait_healthy() {  # name
    local cid status
    cid=$(instance "$1" docker compose ps -q postgres)
    if [ -z "$cid" ]; then
        echo "postgres container of installation $1 not found" >&2
        return 1
    fi
    for _ in $(seq 60); do
        status=$(docker inspect -f '{{.State.Health.Status}}' "$cid" 2>/dev/null || echo "missing")
        [ "$status" = "healthy" ] && return 0
        sleep 3
    done
    echo "postgres of installation $1 did not become healthy (last status: $status)" >&2
    docker logs --tail 50 "$cid" >&2 || true
    return 1
}

workdir_owned() {
    validate_workdir 2>/dev/null \
        && [ ! -L "${WORK:-}" ] \
        && [ -d "${WORK:-}" ] \
        && [ -f "$WORK/.infdb-ci-e2e-owner" ] \
        && [ "$(cat "$WORK/.infdb-ci-e2e-owner" 2>/dev/null)" = "$RUN_ID" ]
}

remove_instances() {
    if ! workdir_owned; then
        return 0
    fi
    local name project cid net
    for name in "$@"; do
        if [ -d "$WORK/$name" ]; then
            instance "$name" bash infdb.sh remove db >/dev/null 2>&1 || true
        fi
        # A regenerated DB-only compose file can omit exited importer containers and the importer's
        # `<project>_default` network; remove all containers and networks owned by this project.
        project="ci-${RUN_ID}-${name}"
        while IFS= read -r cid; do
            [ -n "$cid" ] && docker rm -f "$cid" >/dev/null 2>&1 || true
        done < <(docker ps -aq --filter "label=com.docker.compose.project=$project")
        while IFS= read -r net; do
            [ -n "$net" ] && docker network rm "$net" >/dev/null 2>&1 || true
        done < <(docker network ls -q --filter "label=com.docker.compose.project=$project")
        docker volume rm -f "${project}-db-data" >/dev/null 2>&1 || true
        docker network rm "infdb-${project}_network" "${project}_default" >/dev/null 2>&1 || true
    done
}

validate_workdir() {
    case "${WORK:-}" in
        /tmp/infdb-ci-e2e-*)
            ;;
        *)
            echo "FAIL: Refusing unsafe WORK path '${WORK:-}' (must start with /tmp/infdb-ci-e2e-)" >&2
            return 1
            ;;
    esac
    case "$WORK" in
        *..*)
            echo "FAIL: Refusing WORK path containing '..': '$WORK'" >&2
            return 1
            ;;
    esac
}

remove_workdir() {
    # The import container runs as root and may create root-owned files in bind mounts.
    # Only delete a validated /tmp/infdb-ci-e2e-* directory whose ownership marker matches RUN_ID,
    # reusing the locally built DB image so cleanup never pulls external images.
    if workdir_owned; then
        if [ -n "${INFDB_DB_IMAGE:-}" ] && docker image inspect "$INFDB_DB_IMAGE" >/dev/null 2>&1; then
            docker run --rm --user 0 --entrypoint "" -v "$WORK:/work" "$INFDB_DB_IMAGE" \
                sh -c 'rm -rf /work/* /work/.[!.]*' >/dev/null 2>&1 || true
        fi
        rm -rf "$WORK" >/dev/null 2>&1 || true
    fi
}

print_versions() {
    echo "Docker engine $(docker version --format '{{.Server.Version}}'), $(docker compose version)"
}
