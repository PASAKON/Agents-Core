#!/usr/bin/env bash
# Run scripts/install-cgo-daily.sh --apply from the live Agents-Core checkout (not run-tmp),
# show org-cgo-daily* timer schedules, and run the read-only 2-field Claude login expiry check.
set -euo pipefail

CORE_DIR="${CORE_DIR:-/opt/MoonieXHQ/Agents/Core}"
REPO_ROOT="$CORE_DIR" bash "$CORE_DIR/scripts/install-cgo-daily.sh" --apply

echo "[timers]"
systemctl list-timers 'org-cgo-daily*' --no-pager

echo "[claude-login-watch dry-run]"
cd "$CORE_DIR"
bash "$CORE_DIR/scripts/hub/org-python.sh" -m tools.claude_login_watch check --dry-run --json
