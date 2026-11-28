#!/usr/bin/env bash
# Rebuild and restart the compose stack for the current checkout, then check /health.
# Called by the post-merge hook (see scripts/install_deploy_hook.sh); can also be run by hand.
# Does not touch data/, .env or results_demo/. Logs to .deploy.log (override with DEPLOY_LOG).
set -uo pipefail
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"; cd "$REPO"
HEALTH_URL="${DEPLOY_HEALTH_URL:-http://localhost:5000/health}"
exec >>"${DEPLOY_LOG:-$REPO/.deploy.log}" 2>&1
exec 9>"$REPO/.deploy.lock"; flock -n 9 || { echo "[$(date '+%F %T')] deploy already running"; exit 0; }
echo "[$(date '+%F %T')] deploying $(git rev-parse --short HEAD)"
docker compose up -d --build || { echo "[$(date '+%F %T')] BUILD FAILED"; exit 1; }
for _ in $(seq 1 30); do
  if curl -fs -o /dev/null "$HEALTH_URL"; then echo "[$(date '+%F %T')] healthy"; exit 0; fi
  sleep 4
done
echo "[$(date '+%F %T')] UNHEALTHY after deploy; previous commit is $(git rev-parse --short ORIG_HEAD 2>/dev/null || echo unknown)"
exit 1
