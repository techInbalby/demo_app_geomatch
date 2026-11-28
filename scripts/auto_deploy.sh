#!/usr/bin/env bash
# Pull-based deploy: fast-forward the checkout to origin/main; if it moved, rebuild and
# restart the compose stack, check /health, and roll back to the previous commit on failure.
# Does not touch data/, .env or results_demo/. Run from cron (see docs in this file's header).
# Usage: scripts/auto_deploy.sh [--dry-run]
set -euo pipefail
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BRANCH="${DEPLOY_BRANCH:-main}"
HEALTH_URL="${DEPLOY_HEALTH_URL:-http://localhost:5000/health}"
cd "$REPO"
exec 9>"$REPO/.deploy.lock"; flock -n 9 || { echo "deploy already running"; exit 0; }
log(){ echo "[$(date '+%F %T')] $*"; }

[ "$(git rev-parse --abbrev-ref HEAD)" = "$BRANCH" ] || { log "not on $BRANCH, skipping"; exit 0; }
[ -z "$(git status --porcelain --untracked-files=no)" ] || { log "tracked files modified locally, skipping"; exit 0; }
git fetch -q origin "$BRANCH"
OLD=$(git rev-parse HEAD); NEW=$(git rev-parse "origin/$BRANCH")
[ "$OLD" != "$NEW" ] || { log "up to date ($OLD)"; exit 0; }
git merge-base --is-ancestor "$OLD" "$NEW" || { log "origin/$BRANCH is not a fast-forward of HEAD, skipping"; exit 1; }
log "update $OLD -> $NEW"
[ "${1:-}" = "--dry-run" ] && { log "dry run, nothing changed"; exit 0; }

deploy(){ docker compose up -d --build; }
healthy(){ for _ in $(seq 1 30); do curl -fs -o /dev/null "$HEALTH_URL" && return 0; sleep 4; done; return 1; }

git merge --ff-only "origin/$BRANCH"
if deploy && healthy; then log "deployed $NEW"; exit 0; fi
log "FAILED, rolling back to $OLD"
git reset --hard "$OLD"; deploy && healthy && log "rolled back to $OLD" || log "ROLLBACK ALSO FAILED"
exit 1
