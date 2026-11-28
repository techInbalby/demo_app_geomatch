#!/usr/bin/env bash
# Installs a post-merge hook: after a merge/pull that lands on main in this checkout, redeploy in the background.
set -euo pipefail
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
HOOK="$(git -C "$REPO" rev-parse --git-path hooks)/post-merge"
cat > "$HOOK" <<'H'
#!/usr/bin/env bash
[ "$(git rev-parse --abbrev-ref HEAD)" = "main" ] || exit 0
ROOT="$(git rev-parse --show-toplevel)"
nohup "$ROOT/scripts/deploy_local.sh" >/dev/null 2>&1 &
H
chmod +x "$HOOK"; echo "installed $HOOK"
