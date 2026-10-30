#!/usr/bin/env bash
# Helpers for CI tests that run several infDB installations side by side on one Docker host.
# Each installation is a copy of the committed tree with its own .env (BASE_NAME, port), while
# all of them share one import data volume named by IMPORT_DATA_VOLUME.
#
# Callers set: REPO (repository root), WORK (scratch directory), RUN_ID, VOLUME.

free_port() {
    python3 -c 'import socket; s = socket.socket(); s.bind(("", 0)); print(s.getsockname()[1])'
}

set_env() {  # file key value
    local file=$1 key=$2 value=$3
    if grep -q "^${key}=" "$file"; then
        sed -i.bak "s|^${key}=.*|${key}=${value}|" "$file" && rm -f "$file.bak"
    else
        echo "${key}=${value}" >> "$file"
    fi
}

# Create installation <name> in $WORK/<name> from the committed tree.
setup_instance() {  # name
    local name=$1 dir="$WORK/$1" port
    port=$(free_port)
    mkdir -p "$dir"
    git -C "$REPO" archive HEAD | tar -x -C "$dir"
    cp "$dir/.env.template" "$dir/.env"
    set_env "$dir/.env" BASE_NAME "ci-${RUN_ID}-${name}"
    set_env "$dir/.env" COMPOSE_PROFILES db
    set_env "$dir/.env" SERVICES_POSTGRES_EXPOSED_PORT "$port"
    set_env "$dir/.env" IMPORT_DATA_VOLUME "$VOLUME"
}

instance() {  # name command... : run a command inside installation <name>
    local name=$1; shift
    (cd "$WORK/$name" && "$@")
}

psql_instance() {  # name sql
    instance "$1" bash -c 'set -a; source .env; set +a; docker compose exec -T postgres \
        psql -U "$SERVICES_POSTGRES_USER" -d "$SERVICES_POSTGRES_DB" -At -c "$0"' "$2"
}

wait_healthy() {  # name
    local cid
    cid=$(instance "$1" docker compose ps -q postgres)
    for _ in $(seq 1 60); do
        [ "$(docker inspect -f '{{.State.Health.Status}}' "$cid")" = "healthy" ] && return 0
        sleep 5
    done
    echo "postgres of installation $1 did not become healthy" >&2
    return 1
}

remove_instances() {  # Reload each instance .env; inherited CI variables must not select another project.
    for name in "$@"; do
        [ -d "$WORK/$name" ] && instance "$name" bash infdb.sh remove db >/dev/null 2>&1 || true
        # A regenerated DB-only model can omit exited importer containers.
        # Select all containers by this disposable CI project's exact label.
        local project="ci-${RUN_ID}-${name}"
        local -a ids=()
        local id
        # read loop instead of mapfile: macOS ships bash 3.2, which has no mapfile.
        while IFS= read -r id; do
            [ -n "$id" ] && ids+=("$id")
        done < <(docker ps -aq --filter "label=com.docker.compose.project=$project")
        if [ "${#ids[@]}" -gt 0 ]; then
            docker rm -f "${ids[@]}" >/dev/null 2>&1 || true
        fi
    done
}

remove_workdir() {  # the import container writes root-owned files into its bind mounts
    docker run --rm -v "$WORK:/work" alpine sh -c 'rm -rf /work/* /work/.[!.]*' >/dev/null 2>&1 || true
    rm -rf "$WORK" || true
}

print_versions() {
    echo "Docker engine $(docker version --format '{{.Server.Version}}'), $(docker compose version)"
}
