#!/usr/bin/env bash
# Push exactly the consolidated review branch, without tags or force.
set -euo pipefail
repo_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"
cd "$repo_dir"
branch='codex/consolidated-fixes-2026-10-12'
target='git@git-ce.rwth-aachen.de:need/NEED-infdb.git'
[[ "$(git branch --show-current)" == "$branch" ]] || { echo "Expected branch: $branch" >&2; exit 1; }
[[ -z "$(git status --porcelain)" ]] || { echo 'Commit or resolve local changes before pushing.' >&2; exit 1; }
[[ "$(git remote get-url --push origin)" == "$target" ]] || { echo "Unexpected origin; expected $target" >&2; exit 1; }
exec git -c push.followTags=false -c remote.origin.mirror=false push --set-upstream origin "HEAD:refs/heads/$branch"
